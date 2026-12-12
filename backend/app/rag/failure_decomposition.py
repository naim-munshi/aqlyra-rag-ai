"""Stage attribution for grounded-answer failures (master spec item INT-01).

Scoring only. This module never calls an LLM, the network or a database. It
joins three kinds of independently produced evidence for each evaluation case:

* a retrieval-only run (which chunk IDs were returned),
* an optional oracle run (answer quality when given only the gold evidence),
* the full pipeline run (draft answer, verifier verdict, final outcome),

together with adjudicated human labels, and attributes each failure to the
earliest stage that explains it. Verifier-only scoring already exists in
``app.rag.grounding_evaluation``; this module adds the retrieval/generation
attribution that module does not cover.

Mock or replayed observations are contract tests, not accuracy evidence.
Provider errors are reported separately and never counted as quality results.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from enum import Enum

ALL_LANGUAGES = "ALL"


class FailureStage(str, Enum):
    SUCCESS = "success"
    CORRECT_REFUSAL = "correct_refusal"
    RETRIEVAL_MISS = "retrieval_miss"
    GENERATION_FAILURE = "generation_failure"
    CONTEXT_FAILURE = "context_failure"
    CITATION_FAILURE = "citation_failure"
    VERIFIER_FALSE_REJECT = "verifier_false_reject"
    ANSWERED_UNANSWERABLE = "answered_unanswerable"
    PIPELINE_ERROR = "pipeline_error"
    UNRESOLVED = "unresolved_attribution"


_SUCCESS_STAGES = frozenset(
    {FailureStage.SUCCESS, FailureStage.CORRECT_REFUSAL}
)


def _check_tristate(name: str, value: bool | None) -> None:
    if value is not None and not isinstance(value, bool):
        raise ValueError(f"{name} must be boolean or None")


@dataclass(frozen=True, slots=True)
class PipelineObservation:
    """One case with adjudicated labels and measured pipeline behaviour.

    ``draft_correct`` is the human judgement of the answer *before* the
    verifier acts, so a correct draft that the verifier blocks is visible.
    ``oracle_correct`` is the judgement of an answer generated from the gold
    evidence only (None when the oracle run was not executed).
    """

    case_id: str
    language: str
    answerable: bool
    gold_chunk_ids: frozenset[str]
    retrieved_chunk_ids: tuple[str, ...]
    final_answered: bool
    draft_correct: bool | None = None
    citations_supported: bool | None = None
    verifier_accepted: bool | None = None
    oracle_correct: bool | None = None
    error: str | None = None
    required_evidence_groups: tuple[frozenset[str], ...] = ()
    packed_chunk_ids: tuple[str, ...] | None = None
    final_correct: bool | None = None
    final_citations_supported: bool | None = None
    refusal_correct: bool | None = None

    def __post_init__(self) -> None:
        if not self.case_id.strip() or not self.language.strip():
            raise ValueError("Case identity and language are required")
        if not isinstance(self.answerable, bool):
            raise ValueError("answerable must be boolean")
        if not isinstance(self.final_answered, bool):
            raise ValueError("final_answered must be boolean")
        for name in (
            "draft_correct",
            "citations_supported",
            "verifier_accepted",
            "oracle_correct",
            "final_correct",
            "final_citations_supported",
            "refusal_correct",
        ):
            _check_tristate(name, getattr(self, name))
        if any(not chunk_id.strip() for chunk_id in self.gold_chunk_ids):
            raise ValueError("Gold chunk IDs cannot be empty")
        if self.answerable and not self.gold_chunk_ids:
            raise ValueError("An answerable case needs gold evidence")
        if not self.answerable and self.gold_chunk_ids:
            raise ValueError("An unanswerable case cannot have gold evidence")
        if self.required_evidence_groups and (
            any(not g for g in self.required_evidence_groups)
            or frozenset().union(*self.required_evidence_groups) != self.gold_chunk_ids
        ):
            raise ValueError("Required evidence groups must cover exactly the gold IDs")
        if self.packed_chunk_ids is not None and not set(self.packed_chunk_ids) <= set(self.retrieved_chunk_ids):
            raise ValueError("Packed IDs must be observed in retrieved candidates")
        if (
            self.error is None
            and self.answerable
            and self.final_answered
            and self.draft_correct is None
        ):
            raise ValueError(
                "An answered case needs an adjudicated draft_correct label"
            )


@dataclass(frozen=True, slots=True)
class Diagnosis:
    case_id: str
    language: str
    stage: FailureStage
    # True when the verifier accepted an answer that was wrong or unsupported.
    verifier_missed: bool = False
    # True when a correct, answered case has no adjudicated citation label.
    citations_unlabeled: bool = False


@dataclass(frozen=True, slots=True)
class StageSummary:
    language: str
    cases: int
    errors: int
    stage_counts: tuple[tuple[str, int], ...]
    task_success_rate: float
    task_success_ci95: tuple[float, float]
    verifier_missed: int
    citations_unlabeled: int

    def count(self, stage: FailureStage) -> int:
        return dict(self.stage_counts).get(stage.value, 0)


def wilson_interval(
    successes: int,
    total: int,
    z: float = 1.96,
) -> tuple[float, float]:
    """Wilson score interval; (0, 1) when there are no observations."""
    if total < 0 or successes < 0 or successes > total:
        raise ValueError("Invalid success/total counts")
    if total == 0:
        return (0.0, 1.0)
    p = successes / total
    denom = 1.0 + z * z / total
    centre = (p + z * z / (2.0 * total)) / denom
    half = (
        z
        * math.sqrt(p * (1.0 - p) / total + z * z / (4.0 * total * total))
        / denom
    )
    return (max(0.0, centre - half), min(1.0, centre + half))


def _top_k_unique(chunk_ids: tuple[str, ...], k: int) -> tuple[str, ...]:
    unique: list[str] = []
    seen: set[str] = set()
    for chunk_id in chunk_ids:
        cleaned = chunk_id.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            unique.append(cleaned)
    return tuple(unique[:k])


def _coverage(obs: PipelineObservation, ids) -> bool:
    # Default is conservative: every labeled ID is required. Alternative
    # sources must be explicitly grouped rather than assumed interchangeable.
    groups = obs.required_evidence_groups or tuple(
        frozenset({i}) for i in obs.gold_chunk_ids
    )
    seen = set(ids)
    return all(group & seen for group in groups)


def _upstream_stage(obs: PipelineObservation, retrieved_ok: bool) -> FailureStage:
    if not retrieved_ok:
        return FailureStage.RETRIEVAL_MISS
    if obs.packed_chunk_ids is not None and not _coverage(obs, obs.packed_chunk_ids):
        return FailureStage.CONTEXT_FAILURE
    if obs.oracle_correct is False:
        return FailureStage.GENERATION_FAILURE
    # Oracle success alone cannot isolate packing vs synthesis when all
    # evidence fits (or actual packed IDs are missing).
    return FailureStage.UNRESOLVED


def diagnose(obs: PipelineObservation, k: int) -> Diagnosis:
    """Attribute one case to the earliest stage that explains the outcome."""
    if k < 1:
        raise ValueError("k must be at least 1")

    def result(
        stage: FailureStage,
        *,
        verifier_missed: bool = False,
        citations_unlabeled: bool = False,
    ) -> Diagnosis:
        return Diagnosis(
            case_id=obs.case_id,
            language=obs.language,
            stage=stage,
            verifier_missed=verifier_missed,
            citations_unlabeled=citations_unlabeled,
        )

    if obs.error is not None:
        return result(FailureStage.PIPELINE_ERROR)

    if not obs.answerable:
        if obs.final_answered:
            return result(
                FailureStage.ANSWERED_UNANSWERABLE,
                verifier_missed=obs.verifier_accepted is True,
            )
        return result(FailureStage.CORRECT_REFUSAL if obs.refusal_correct is True
                      else FailureStage.UNRESOLVED)

    retrieved_ok = _coverage(obs, _top_k_unique(obs.retrieved_chunk_ids, k))

    if obs.final_answered:
        verifier_missed = obs.verifier_accepted is True and (
            obs.draft_correct is False or obs.citations_supported is False
        )
        if obs.final_correct is None:
            return result(FailureStage.UNRESOLVED, verifier_missed=verifier_missed,
                          citations_unlabeled=obs.final_citations_supported is None)
        if obs.final_correct:
            if obs.final_citations_supported is False:
                return result(FailureStage.CITATION_FAILURE, verifier_missed=verifier_missed)
            if obs.final_citations_supported is None:
                return result(FailureStage.UNRESOLVED, verifier_missed=verifier_missed,
                              citations_unlabeled=True)
            return result(FailureStage.SUCCESS, verifier_missed=verifier_missed)
        # A previously correct draft can be corrupted in repair or later
        # processing; do not blame retrieval for that downstream regression.
        if obs.draft_correct is True:
            return result(FailureStage.UNRESOLVED, verifier_missed=verifier_missed)
        return result(_upstream_stage(obs, retrieved_ok), verifier_missed=verifier_missed)

    if obs.draft_correct is True and obs.verifier_accepted is False:
        return result(FailureStage.VERIFIER_FALSE_REJECT)
    return result(_upstream_stage(obs, retrieved_ok))


def _summarize_group(
    language: str,
    diagnoses: list[Diagnosis],
) -> StageSummary:
    errors = sum(d.stage is FailureStage.PIPELINE_ERROR for d in diagnoses)
    scored = [d for d in diagnoses if d.stage is not FailureStage.PIPELINE_ERROR]
    counts = Counter(d.stage.value for d in scored)
    successes = sum(d.stage in _SUCCESS_STAGES for d in scored)
    total = len(scored)
    return StageSummary(
        language=language,
        cases=total,
        errors=errors,
        stage_counts=tuple(sorted(counts.items())),
        task_success_rate=successes / total if total else 0.0,
        task_success_ci95=wilson_interval(successes, total),
        verifier_missed=sum(d.verifier_missed for d in scored),
        citations_unlabeled=sum(d.citations_unlabeled for d in scored),
    )


def summarize_decomposition(
    observations: tuple[PipelineObservation, ...],
    k: int,
) -> tuple[StageSummary, ...]:
    """Per-language stage attribution plus a final ``ALL`` aggregate row.

    The aggregate must never be quoted alone: a regression in one language
    can hide inside a healthy overall number.
    """
    if not observations:
        raise ValueError("At least one observation is required")
    seen: set[tuple[str, str]] = set()
    by_language: dict[str, list[Diagnosis]] = {}
    for obs in observations:
        key = (obs.language, obs.case_id)
        if key in seen:
            raise ValueError("Duplicate language/case_id observation")
        seen.add(key)
        by_language.setdefault(obs.language, []).append(diagnose(obs, k))

    summaries = [
        _summarize_group(language, by_language[language])
        for language in sorted(by_language)
    ]
    everything = [d for rows in by_language.values() for d in rows]
    summaries.append(_summarize_group(ALL_LANGUAGES, everything))
    return tuple(summaries)
