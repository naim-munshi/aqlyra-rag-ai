"""Family-weighted paired estimates for the prospective adjudicated dataset."""
from collections import defaultdict
from random import Random
from statistics import mean

LANGUAGES = {"en", "ja", "bn", "banglish"}

def paired_interval(rows, expected_ids, *, seed=42, draws=10000):
    """Rows contain case_id, family_id, language, baseline/candidate bool or None.

    None is missing adjudication/execution, not a successful refusal.
    No primary estimate if even one expected pair is incomplete.
    """
    rows = list(rows)
    expected_ids = list(expected_ids)
    ids = [r["case_id"] for r in rows]
    if not ids or len(ids) != len(set(ids)) or len(expected_ids) != len(set(expected_ids)) or set(ids) != set(expected_ids):
        raise ValueError("incomplete or duplicate case set")
    if type(draws) is not int or not 1000 <= draws <= 100000:
        raise ValueError("invalid bootstrap draws")
    family_language = set()
    for r in rows:
        key = (r["family_id"], r["language"])
        if not isinstance(key[0], str) or not key[0] or key[1] not in LANGUAGES or key in family_language:
            raise ValueError("invalid or duplicate family-language row")
        family_language.add(key)
        if any(r[k] is not None and type(r[k]) is not bool for k in ("baseline", "candidate")):
            raise ValueError("outcomes must be bool or None")

    def summarize(group):
        families = defaultdict(list)
        for r in group:
            families[r["family_id"]].append(r)
        missing = sum(r["baseline"] is None or r["candidate"] is None for r in group)
        completed = [r for r in group if r["baseline"] is not None and r["candidate"] is not None]
        values = [mean(int(r["candidate"] is True) - int(r["baseline"] is True) for r in family)
                  for _, family in sorted(families.items())]
        result = {"case_count": len(group), "family_count": len(families),
                  "missing_pairs": missing, "candidate_only": sum(r["candidate"] and not r["baseline"] for r in completed),
                  "baseline_only": sum(r["baseline"] and not r["candidate"] for r in completed),
                  "sensitivity_delta_missing_as_failure": mean(values),
                  "primary_delta": None, "ci95": None}
        if missing:
            return result
        result["primary_delta"] = mean(values)
        if len(values) < 10:
            return result
        rng = Random(seed)
        n = len(values)
        samples = sorted(mean(rng.choices(values, k=n)) for _ in range(draws))
        result["ci95"] = [samples[int(.025*(draws-1))], samples[int(.975*(draws-1))]]
        return result

    return {"method": "paired_equal_family_weight_percentile_bootstrap",
            "seed": seed, "draws": draws, "overall": summarize(rows),
            "by_language": {lang: summarize([r for r in rows if r["language"] == lang])
                            for lang in sorted({r["language"] for r in rows})},
            "scope": "adjudicated endpoint only; no inferential claim for authored templates"}
