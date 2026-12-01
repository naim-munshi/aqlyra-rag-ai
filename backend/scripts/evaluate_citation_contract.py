"""Measure Aqlyra's citation syntax/source-ID contract on a fixed synthetic set.

This does not score whether a cited source entails the associated claim. The
two deliberately contradictory cases document that limitation explicitly.
"""
import argparse
import json
from pathlib import Path
from typing import Any

from app.rag import (
    CitationValidationError,
    EvidenceSource,
    GroundedAnswerDraft,
    validate_grounded_answer_draft,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = ROOT / "evaluation" / "citation_contract_cases.json"


def _make_source(item: dict[str, Any]) -> EvidenceSource:
    source_id = item["source_id"]
    return EvidenceSource(
        source_id=source_id,
        chunk_id=f"synthetic-chunk-{source_id}",
        document_id=f"synthetic-document-{source_id}",
        original_filename=f"{source_id}.md",
        parent_chunk_id=None,
        chunk_role="content",
        chunk_level=0,
        chunk_index=0,
        source_label=f"Synthetic source {source_id}",
        section_path=("Synthetic evaluation",),
        start_page=1,
        end_page=1,
        similarity_score=1.0,
        content=item["content"],
        was_truncated=False,
    )


def evaluate_cases(path: Path = DEFAULT_CASES) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1:
        raise ValueError("Unsupported citation contract dataset version")
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("Citation contract dataset must contain cases")

    case_ids = [case.get("case_id") for case in cases]
    if any(not isinstance(value, str) or not value.strip() for value in case_ids):
        raise ValueError("Every case must have a nonempty case_id")
    if len(case_ids) != len(set(case_ids)):
        raise ValueError("Citation contract case IDs must be unique")

    results = []
    for case in cases:
        expected_valid = case.get("expected_valid")
        semantic_support = case.get("semantic_support")
        if not isinstance(expected_valid, bool):
            raise ValueError(f"Invalid expected_valid in {case['case_id']}")
        if semantic_support not in (True, False, None):
            raise ValueError(f"Invalid semantic_support in {case['case_id']}")

        draft = GroundedAnswerDraft(
            question=case["question"],
            answer_text=case["answer_text"],
            sources=tuple(_make_source(row) for row in case["sources"]),
            provider_name="synthetic-fixture",
            model_name="citation-contract-v1",
            response_id=case["case_id"],
            input_tokens=None,
            output_tokens=None,
            total_tokens=None,
            evidence_tokens=0,
            skipped_evidence_count=0,
            evidence_was_truncated=False,
        )
        try:
            validate_grounded_answer_draft(draft)
            actual_valid = True
            error_type = None
        except CitationValidationError as exc:
            actual_valid = False
            error_type = type(exc).__name__

        results.append({
            "case_id": case["case_id"],
            "expected_valid": expected_valid,
            "actual_valid": actual_valid,
            "contract_match": actual_valid is expected_valid,
            "semantic_support_label": semantic_support,
            "validator_error": error_type,
        })

    total = len(results)
    matched = sum(row["contract_match"] for row in results)
    accepted = sum(row["actual_valid"] for row in results)
    unsupported_accepted = sum(
        row["actual_valid"] and row["semantic_support_label"] is False
        for row in results
    )
    semantic_labeled = sum(
        row["semantic_support_label"] is not None for row in results
    )
    report = {
        "status": "passed" if matched == total else "failed",
        "benchmark_type": payload["benchmark_type"],
        "metric_name": "citation_contract_accuracy",
        "total_cases": total,
        "matched_cases": matched,
        "contract_accuracy": matched / total,
        "validator_accepts": accepted,
        "validator_rejections": total - accepted,
        "semantic_labeled_cases": semantic_labeled,
        "known_unsupported_claims_accepted_by_syntax_validator": unsupported_accepted,
        "claim_entailment_measured": False,
        "limitations": [
            "All examples use synthetic evidence and hand-authored expected outcomes.",
            "Accuracy measures syntax/source-ID acceptance behavior only.",
            "A valid source ID does not prove that the cited passage supports the claim.",
            "The deliberately contradictory cases are expected to pass syntax validation and remain outside semantic accuracy.",
            "Human adjudication and real answer/provider trials are still required for factual citation validity."
        ],
        "cases": results,
    }
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    report = evaluate_cases(args.cases)
    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    print(rendered)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\\n", encoding="utf-8")
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
