"""Score a candidate against the frozen Japanese retrieval rank records."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

EVIDENCE = Path(__file__).resolve().parent / "evidence"
TARGETS = {"original_english_source": (20, {"en": 20}), "mixed_holdout": (20, {"en": 10, "ja": 10})}
HISTORIC = {
    "english_slots_only": ("english_slots_only", "english_slots_only"),
    "translation_only": ("translate_only", "translation_only"),
}
KS = (1, 3, 5)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_fields(pairs):
    data = {}
    for key, value in pairs:
        require(key not in data, f"duplicate field: {key}")
        data[key] = value
    return data


def read_json(path):
    raw = path.read_bytes()
    return json.loads(raw, object_pairs_hook=unique_fields), sha256(raw).hexdigest()


def historic_rows(evidence):
    english, english_hash = read_json(evidence / "ja-protected-slots-20261206.json")
    mixed, mixed_hash = read_json(evidence / "ja-mixed-holdout-20261206.json")
    baseline = {}
    mapped_candidates = {method: {} for method in HISTORIC}
    raw = (
        ("original_english_source", english["english_corpus"]["per_query"], "query_id", "gold_source_language"),
        ("mixed_holdout", mixed["cases"], "id", "language"),
    )
    for i, (name, rows, id_key, language_key) in enumerate(raw):
        count, languages = TARGETS[name]
        require(len(rows) == count and Counter(row[language_key] for row in rows) == languages,
                f"{name}: incorrect reference coverage")
        require(len({row[id_key] for row in rows}) == count, f"{name}: duplicate reference case")
        baseline[name] = {row[id_key]: (row[language_key], row["original"]) for row in rows}
        for method, fields in HISTORIC.items():
            mapped_candidates[method][name] = {row[id_key]: row[fields[i]] for row in rows}
    return baseline, mapped_candidates, {
        "ja-protected-slots-20261206.json": english_hash,
        "ja-mixed-holdout-20261206.json": mixed_hash,
    }


def summarize(rows):
    return {
        str(k): {
            "baseline": sum(original <= k for _, original, _ in rows),
            "candidate": sum(candidate <= k for _, _, candidate in rows),
            "total": len(rows),
            "lost_ids": [case for case, original, candidate in rows if original <= k < candidate],
            "gained_ids": [case for case, original, candidate in rows if candidate <= k < original],
        }
        for k in KS
    }


def evaluate(baseline, candidate):
    require(isinstance(baseline, dict) and set(baseline) == set(TARGETS), "reference corpus sets do not match")
    require(isinstance(candidate, dict) and set(candidate) == set(TARGETS), "candidate corpus sets do not match")
    scores = {}
    for name, baseline_rows in baseline.items():
        expected_count, expected_languages = TARGETS[name]
        require(len(baseline_rows) == expected_count and Counter(lang for lang, _ in baseline_rows.values()) == expected_languages,
                f"{name}: incomplete reference")
        candidate_rows = candidate[name]
        require(isinstance(candidate_rows, dict) and set(candidate_rows) == set(baseline_rows),
                f"{name}: candidate case IDs do not match paired reference")
        for rank in [*candidate_rows.values(), *(rank for _, rank in baseline_rows.values())]:
            require(type(rank) is int and rank > 0, f"{name}: expected positive integer ranks")
        rows = [(case, lang, original, candidate_rows[case]) for case, (lang, original) in sorted(baseline_rows.items())]
        scores[name] = {
            group: summarize([(case, original, after) for case, lang, original, after in rows
                              if group == "all" or lang == group])
            for group in ("all", *sorted(expected_languages))
        }

    original = scores["original_english_source"]["all"]["1"]
    rules = {"original_english_source_hit_at_1_at_least_70_percent": original["candidate"] * 10 >= 7 * original["total"]}
    for language in ("ja", "en"):
        for k, row in scores["mixed_holdout"][language].items():
            rules[f"mixed_{language}_no_net_regression_at_{k}"] = row["candidate"] >= row["baseline"]
    english_top = scores["mixed_holdout"]["en"]["1"]
    rules["mixed_english_source_hit_at_1_improves"] = english_top["candidate"] > english_top["baseline"]
    return {
        "scope": "frozen offline rank replay, not staging or production",
        "offline_thresholds_met": all(rules.values()),
        "deployment_approval": False,
        "rules": rules,
        "scores": scores,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--candidate", type=Path, help="Paired per-query ranks in the documented two-corpus format")
    source.add_argument("--historical", choices=HISTORIC)
    parser.add_argument("--evidence-dir", type=Path, default=EVIDENCE)
    args = parser.parse_args()
    try:
        baseline, history, hashes = historic_rows(args.evidence_dir)
        if args.candidate:
            candidate, candidate_hash = read_json(args.candidate)
        else:
            candidate, candidate_hash = history[args.historical], None
        report = evaluate(baseline, candidate)
    except (KeyError, TypeError, OSError, ValueError) as exc:
        parser.exit(1, f"Invalid rank evidence: {exc}\n")
    report["baseline_evidence_sha256"] = hashes
    report["candidate_sha256"] = candidate_hash
    report["historical_arm"] = args.historical
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["offline_thresholds_met"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
