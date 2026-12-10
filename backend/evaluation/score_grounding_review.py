"""Score manually reviewed RAG responses on a frozen synthetic citation fixture."""
from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path


def by_id(rows):
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError("Duplicate identifier")
    return {r["id"]: r for r in rows}


def score(fixture, review):
    cases = by_id(fixture["cases"])
    sources = by_id(fixture["sources"])
    observed = by_id(review["cases"])
    if cases.keys() != observed.keys():
        raise ValueError("Review must cover the exact case set")
    results = []
    for key, case in cases.items():
        entry = observed[key]
        required = by_id(case["required_claims"])
        if not set(case["allowed_sources"]) <= sources.keys() or any(
            not claim["citations"] or not set(claim["citations"]) <= set(case["allowed_sources"])
            for claim in required.values()
        ):
            raise ValueError(f"Invalid fixture evidence for {key}")
        if entry["outcome"] not in {"answered", "refused"}:
            raise ValueError(f"Invalid answer outcome for {key}")
        citations = set(entry["citations"])
        claims = entry["claims"]
        if entry["outcome"] == "refused" and claims:
            raise ValueError(f"A refused case cannot include substantive claims: {key}")
        if entry["outcome"] == "answered" and not claims:
            raise ValueError(f"Answered case needs reviewed claims: {key}")
        credited = set()
        supported = 0
        bad_citations = citations - set(case["allowed_sources"])
        for claim in claims:
            expected = claim["expected_claim"]
            verdict = claim["verdict"]
            linked = set(claim["citations"])
            if expected is not None and expected not in required:
                raise ValueError(f"Unknown expected claim: {key}")
            if verdict not in {"supported", "unsupported", "contradicted"} or not linked <= citations:
                raise ValueError(f"Invalid claim review: {key}")
            if verdict != "supported" or not linked or linked & bad_citations:
                continue
            if expected is None:
                # Extra substantive claims require manual support from in-scope evidence.
                supported += 1
            elif linked & set(required[expected]["citations"]):
                supported += 1
                credited.add(expected)
        correct_refusal = not required and entry["outcome"] == "refused" and not citations
        grounded = bool(required) and entry["outcome"] == "answered" and (
            not bad_citations and len(credited) == len(required) and supported == len(claims)
        )
        results.append({
            "id": key, "language": case["language"], "answerable": bool(required),
            "outcome": entry["outcome"], "fully_grounded": bool(grounded),
            "correct_refusal": bool(correct_refusal), "supported_claims": supported,
            "reviewed_claims": len(claims), "out_of_scope_citations": sorted(bad_citations),
        })

    def metrics(rows):
        answerable = sum(row["answerable"] for row in rows)
        return {
            "cases": len(rows),
            "fully_grounded_answers": [sum(row["fully_grounded"] for row in rows), answerable],
            "correct_refusals": [sum(row["correct_refusal"] for row in rows), len(rows) - answerable],
            "inappropriate_refusals": [
                sum(row["answerable"] and row["outcome"] == "refused" for row in rows), answerable
            ],
            "supported_claims": [sum(row["supported_claims"] for row in rows),
                                 sum(row["reviewed_claims"] for row in rows)],
            "responses_with_out_of_scope_citations": [
                sum(bool(row["out_of_scope_citations"]) for row in rows), len(rows)
            ],
        }

    languages = Counter(row["language"] for row in results)
    subsets = {lang: [r for r in results if r["language"] == lang] for lang in sorted(languages)}
    return {"overall": metrics(results), "by_language": {k: metrics(v) for k, v in subsets.items()},
            "per_case": results}


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("fixture", "review", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    fixture = args.fixture.read_bytes()
    review = args.review.read_bytes()
    output = score(json.loads(fixture), json.loads(review))
    output["fixture_sha256"] = sha256(fixture).hexdigest()
    output["review_sha256"] = sha256(review).hexdigest()
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
