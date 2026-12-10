from pathlib import Path

from scripts.evaluate_citation_contract import evaluate_cases


def test_synthetic_citation_contract_cases_match_expected_behavior():
    cases_path = (
        Path(__file__).resolve().parents[1]
        / "evaluation"
        / "citation_contract_cases.json"
    )
    report = evaluate_cases(cases_path)

    assert report["status"] == "passed"
    assert report["total_cases"] == 12
    assert report["matched_cases"] == 12
    assert report["contract_accuracy"] == 1.0
    assert report["claim_entailment_measured"] is False
    assert report[
        "known_unsupported_claims_accepted_by_syntax_validator"
    ] == 2
