"""Dataset contract for four-language real-model retrieval benchmarks.

These fixtures are synthetic and public. This test validates label alignment;
it does not measure model quality or claim native-speaker validation.
"""
import json
from pathlib import Path


EVALUATION_ROOT = Path(__file__).resolve().parents[1] / "evaluation"


def test_cross_language_dataset_has_aligned_four_language_labels() -> None:
    baseline = json.loads(
        (EVALUATION_ROOT / "retrieval_cases.json").read_text(encoding="utf-8")
    )["cases"]
    translated = json.loads(
        (EVALUATION_ROOT / "retrieval_cases_cross_language.json").read_text(
            encoding="utf-8"
        )
    )["translations"]

    baseline_ids = [row["query_id"] for row in baseline]
    translated_ids = [row["query_id"] for row in translated]

    assert len(baseline_ids) == 20
    assert len(set(baseline_ids)) == 20
    assert len(translated_ids) == 20
    assert len(set(translated_ids)) == 20
    assert set(translated_ids) == set(baseline_ids)

    by_id = {row["query_id"]: row for row in translated}
    for query_id in baseline_ids:
        row = by_id[query_id]
        for language in ("ja", "bn", "banglish"):
            query = row.get(language)
            assert isinstance(query, str), (query_id, language)
            assert len(query.strip()) >= 8, (query_id, language)
            assert query == query.strip(), (query_id, language)

        # Banglish is written in Latin-script romanized Bangla with technical
        # English vocabulary; it must not accidentally become a copy of EN.
        banglish = row["banglish"]
        english = next(
            case["query"] for case in baseline
            if case["query_id"] == query_id
        )
        assert any("a" <= char.lower() <= "z" for char in banglish)
        assert banglish.casefold() != english.casefold()
