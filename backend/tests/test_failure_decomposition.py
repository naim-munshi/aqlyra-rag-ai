import pytest

from app.rag.failure_decomposition import (
    ALL_LANGUAGES,
    FailureStage,
    PipelineObservation,
    diagnose,
    summarize_decomposition,
    wilson_interval,
)

# Synthetic labels exercise the scoring logic only. They are not evidence of
# real model, retriever or verifier quality.

GOLD = frozenset({"c1"})


def obs(case_id="case", language="en", **overrides):
    values = dict(
        case_id=case_id,
        language=language,
        answerable=True,
        gold_chunk_ids=GOLD,
        retrieved_chunk_ids=("c1", "c2"),
        final_answered=True,
        draft_correct=True,
        citations_supported=True,
        verifier_accepted=True,
        oracle_correct=True,
    )
    values.update(overrides)
    return PipelineObservation(**values)


def stage(**overrides):
    return diagnose(obs(**overrides), k=5).stage


def test_correct_supported_answer_is_success():
    assert stage() is FailureStage.SUCCESS


def test_correct_answer_with_unsupported_citation_is_citation_failure():
    assert stage(citations_supported=False) is FailureStage.CITATION_FAILURE


def test_unlabeled_citation_is_flagged_not_silently_trusted():
    diagnosis = diagnose(obs(citations_supported=None), k=5)
    assert diagnosis.stage is FailureStage.SUCCESS
    assert diagnosis.citations_unlabeled is True


def test_wrong_answer_when_gold_not_retrieved_is_retrieval_miss():
    result = stage(
        retrieved_chunk_ids=("c2", "c3"),
        draft_correct=False,
        verifier_accepted=False,
        final_answered=False,
    )
    assert result is FailureStage.RETRIEVAL_MISS


def test_gold_beyond_top_k_counts_as_retrieval_miss():
    result = diagnose(
        obs(
            retrieved_chunk_ids=("a", "b", "c1"),
            draft_correct=False,
        ),
        k=2,
    ).stage
    assert result is FailureStage.RETRIEVAL_MISS


def test_duplicates_do_not_push_gold_out_of_top_k():
    result = diagnose(
        obs(retrieved_chunk_ids=("a", "a", "a", "c1"), draft_correct=True),
        k=2,
    ).stage
    assert result is FailureStage.SUCCESS


def test_failure_even_with_gold_evidence_is_generation_failure():
    result = stage(draft_correct=False, oracle_correct=False)
    assert result is FailureStage.GENERATION_FAILURE


def test_oracle_ok_but_pipeline_wrong_is_context_failure():
    result = stage(draft_correct=False, oracle_correct=True)
    assert result is FailureStage.CONTEXT_FAILURE


def test_oracle_not_run_falls_back_to_context_failure():
    result = stage(draft_correct=False, oracle_correct=None)
    assert result is FailureStage.CONTEXT_FAILURE


def test_wrong_answer_accepted_by_verifier_is_marked_missed():
    diagnosis = diagnose(
        obs(draft_correct=False, verifier_accepted=True), k=5,
    )
    assert diagnosis.verifier_missed is True


def test_correct_draft_blocked_by_verifier_is_false_reject():
    result = stage(
        final_answered=False,
        draft_correct=True,
        verifier_accepted=False,
    )
    assert result is FailureStage.VERIFIER_FALSE_REJECT


def test_refusing_unanswerable_question_is_correct_refusal():
    result = stage(
        answerable=False,
        gold_chunk_ids=frozenset(),
        final_answered=False,
        draft_correct=None,
    )
    assert result is FailureStage.CORRECT_REFUSAL


def test_answering_unanswerable_question_is_flagged_with_verifier_miss():
    diagnosis = diagnose(
        obs(
            answerable=False,
            gold_chunk_ids=frozenset(),
            draft_correct=None,
            verifier_accepted=True,
        ),
        k=5,
    )
    assert diagnosis.stage is FailureStage.ANSWERED_UNANSWERABLE
    assert diagnosis.verifier_missed is True


def test_provider_error_is_never_scored_as_quality():
    diagnosis = diagnose(obs(error="HTTP 429", draft_correct=None), k=5)
    assert diagnosis.stage is FailureStage.PIPELINE_ERROR


def test_summary_is_per_language_with_aggregate_last_and_errors_excluded():
    rows = (
        obs("en-ok", "en"),
        obs("ja-ok", "ja"),
        obs("ja-miss", "ja", retrieved_chunk_ids=("x",), draft_correct=False),
        obs("ja-429", "ja", error="HTTP 429", draft_correct=None),
    )
    summary = summarize_decomposition(rows, k=5)
    assert [item.language for item in summary] == ["en", "ja", ALL_LANGUAGES]
    english, japanese, overall = summary
    assert english.task_success_rate == pytest.approx(1.0)
    assert japanese.cases == 2
    assert japanese.errors == 1
    assert japanese.task_success_rate == pytest.approx(0.5)
    assert japanese.count(FailureStage.RETRIEVAL_MISS) == 1
    assert overall.cases == 3
    assert overall.errors == 1
    assert overall.task_success_rate == pytest.approx(2 / 3)


def test_summary_counts_verifier_misses_per_language():
    rows = (
        obs("bn-1", "bn", draft_correct=False, verifier_accepted=True),
        obs("bn-2", "bn"),
    )
    bengali = summarize_decomposition(rows, k=5)[0]
    assert bengali.verifier_missed == 1


def test_wilson_interval_shows_wide_uncertainty_for_tiny_samples():
    low, high = wilson_interval(7, 20)
    assert 0.17 < low < 0.19
    assert 0.55 < high < 0.58
    assert wilson_interval(0, 0) == (0.0, 1.0)
    with pytest.raises(ValueError):
        wilson_interval(3, 2)


def test_validation_rejects_bad_inputs():
    with pytest.raises(ValueError, match="gold evidence"):
        obs(gold_chunk_ids=frozenset())
    with pytest.raises(ValueError, match="cannot have gold"):
        obs(answerable=False)
    with pytest.raises(ValueError, match="draft_correct"):
        obs(draft_correct=None)
    with pytest.raises(ValueError, match="boolean or None"):
        obs(verifier_accepted="yes")
    with pytest.raises(ValueError, match="Duplicate"):
        item = obs()
        summarize_decomposition((item, item), k=5)
    with pytest.raises(ValueError, match="At least one"):
        summarize_decomposition((), k=5)
    with pytest.raises(ValueError, match="at least 1"):
        diagnose(obs(), k=0)
