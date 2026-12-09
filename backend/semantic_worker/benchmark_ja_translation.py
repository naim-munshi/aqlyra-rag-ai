"""Compare JA original, machine translation, and a labeled English reference.

Uses the same pinned production-weight encoder and 20 Japanese labels in all
arms. No production database, API calls, user data, or feature flags.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np

from semantic_worker.benchmark import build_cases, encode_in_batches
from semantic_worker.model import DIMENSION, MODEL, REPO, REVISION, get_encoder


def load_translations(path, query_ids):
    raw = path.read_bytes()
    data = json.loads(raw)
    model, revision = data["model"], data["revision"]
    if not isinstance(model, str) or not model.strip() or not isinstance(revision, str) or not revision.strip():
        raise ValueError("Record the exact translation model and revision")
    results = {}
    runtimes = []
    for row in data["results"]:
        key, query = row["query_id"], row["english"]
        if key not in query_ids or key in results or not isinstance(query, str) or not 1 <= len(query.strip()) <= 1_000:
            raise ValueError("Translation set has an unknown, duplicate, or invalid query")
        results[key] = query.strip()
        ms = row.get("ms")
        if type(ms) in (int, float) and np.isfinite(ms) and ms >= 0:
            runtimes.append(ms)
    if results.keys() != query_ids:
        raise ValueError("Machine translations must cover the exact Japanese evaluation set")
    return {
        "model": model, "revision": revision, "file_sha256": sha256(raw).hexdigest(),
        "translation_p50_ms": round(median(runtimes), 2) if len(runtimes) == len(results) else None,
        "p50_warm_measurement_only": True,
    }, results


def measure(query_vectors, passages, rows):
    neighbors = np.argsort(-(query_vectors @ passages.T), kind="stable")
    records = []
    for row, sorted_indexes in zip(rows, neighbors, strict=True):
        first = next((i for i, idx in enumerate(sorted_indexes, start=1) if int(idx) in row["gold"]), None)
        records.append({"query_id": row["query_id"], "first_relevant_rank": first})
    ranks = [r["first_relevant_rank"] for r in records]
    return {
        "cases": len(ranks),
        **{f"hit_at_{k}": round(sum(r is not None and r <= k for r in ranks) / len(ranks), 4)
           for k in (1, 3, 5)},
        "per_query": records,
    }


def run(root, translations_path):
    chunks, cases, sources = build_cases(root)
    ja = [r for r in cases if r["lang"] == "ja"]
    en = {r["query_id"]: r["query"] for r in cases if r["lang"] == "en"}
    metadata, machine = load_translations(translations_path, {r["query_id"] for r in ja})
    arms = {
        "ja_original": [r["query"] for r in ja],
        "ja_en_machine": [machine[r["query_id"]] for r in ja],
        "en_labeled_reference_not_machine": [en[r["query_id"]] for r in ja],
    }
    encoder = get_encoder()
    passages = encode_in_batches(encoder, [c.embedding_content for c in chunks], "passage")
    outputs = {}
    for label, queries in arms.items():
        start = perf_counter()
        vectors = encode_in_batches(encoder, queries, "query")
        outputs[label] = measure(vectors, passages, ja)
        outputs[label]["query_encoding_seconds"] = round(perf_counter() - start, 4)
    return {
        "encoder": {"model": MODEL, "repo": REPO, "revision": REVISION, "dimensions": DIMENSION},
        "translation": metadata,
        "source_file_sha256": sources,
        "dataset_sha256": {
            f: sha256((root / f).read_bytes()).hexdigest()
            for f in ("retrieval_cases.json", "retrieval_cases_cross_language.json")
        },
        "results": outputs,
        "limitations": [
            "Twenty paired Japanese queries on ten synthetic English-language documents.",
            "Offline dense cosine retrieval only. No reranker, hybrid search, production traffic or answer grading.",
            "The existing labeled English query reference is not a machine translation result.",
            "This fixture should be complemented by a separate held-out mixed-language corpus before activation.",
        ],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", default=Path("backend/evaluation"), type=Path)
    p.add_argument("--machine-translations", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    diff = run(args.root, args.machine_translations)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(diff, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({name: {k: row[k] for k in ("hit_at_1", "hit_at_3", "hit_at_5")}
                      for name, row in diff["results"].items()}, indent=2))


if __name__ == "__main__":
    main()
