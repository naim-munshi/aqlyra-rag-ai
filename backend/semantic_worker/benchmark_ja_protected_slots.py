"""Evaluate translation reranking only inside known English result slots.

Uses synthetic pre-labeled source languages, not a language detector or live API.
"""
import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from semantic_worker.benchmark import build_cases, encode_in_batches
from semantic_worker.benchmark_ja_translation import load_translations
from semantic_worker.model import MODEL, REVISION, get_encoder


def protect_slots(original_order, translated_order, source_languages):
    """Never change the rank of a non-English or unknown-language result."""
    if translated_order is None:
        return list(original_order)
    en = (i for i in translated_order if source_languages[i] == "en")
    return [next(en) if source_languages[i] == "en" else i for i in original_order]


def compare(passages, source_languages, rows, encoder):
    passage_vectors = encode_in_batches(encoder, passages, "passage")
    originals = encode_in_batches(encoder, [r["query"] for r in rows], "query")
    translations = encode_in_batches(encoder, [r["translated"] for r in rows], "query")
    a_orders = np.argsort(-(originals @ passage_vectors.T), kind="stable")
    b_orders = np.argsort(-(translations @ passage_vectors.T), kind="stable")
    evidence = []
    for a, b, r in zip(a_orders.tolist(), b_orders.tolist(), rows, strict=True):
        protected = protect_slots(a, b, source_languages)
        assert sorted(protected) == sorted(a)
        assert protect_slots(a, None, source_languages) == a
        assert all(new == old for old, new in zip(a, protected, strict=True)
                   if source_languages[old] != "en")
        item = {"query_id": r["query_id"], "gold_source_language": r["source_lang"]}
        for name, order in (("original", a), ("translate_only", b),
                            ("english_slots_only", protected)):
            item[name] = next(rank for rank, index in enumerate(order, 1) if index in r["gold"])
        evidence.append(item)
    out = {}
    for name in ("original", "translate_only", "english_slots_only"):
        groups = {"all": evidence}
        for lang in ("en", "ja"):
            subset = [r for r in evidence if r["gold_source_language"] == lang]
            if subset:
                groups[lang] = subset
        out[name] = {
            group: {str(k): [sum(r[name] <= k for r in subset), len(subset)] for k in (1, 3, 5)}
            for group, subset in groups.items()
        }
    return {"hits_over_queries_at_k": out, "per_query": evidence}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("backend/evaluation"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    mixed_fixture = args.root / "ja_mixed_corpus.tsv"
    mixed_evidence = args.root / "evidence/ja-mixed-corpus-20261206.json"
    first_fixture = args.root / "ja_machine_translations.json"
    with mixed_fixture.open(encoding="utf-8") as f:
        mixed = list(csv.DictReader(f, delimiter="\t"))
    frozen = json.loads(mixed_evidence.read_text(encoding="utf-8"))
    assert sha256(mixed_fixture.read_bytes()).hexdigest() == frozen["fixture_sha256"]
    mixed_rows = []
    for i, (r, old) in enumerate(zip(mixed, frozen["cases"], strict=True)):
        assert all(r[key] == old[key] for key in ("language", "passage", "query"))
        mixed_rows.append({"query_id": f"mixed-{i+1:02d}", "query": r["query"],
                           "translated": old["translated"], "gold": {i},
                           "source_lang": r["language"]})
    chunks, original_rows, corpus_digests = build_cases(args.root)
    ja = [r for r in original_rows if r["lang"] == "ja"]
    meta, translations = load_translations(first_fixture, {r["query_id"] for r in ja})
    ja = [{**r, "translated": translations[r["query_id"]], "source_lang": "en"} for r in ja]
    encoder = get_encoder()
    reports = {
        "encoder": {"model": MODEL, "revision": REVISION},
        "translation": {k: meta[k] for k in ("model", "revision")},
        "fixture_sha256": {f.name: sha256(f.read_bytes()).hexdigest()
                           for f in (mixed_fixture, mixed_evidence, first_fixture)},
        "english_corpus_sha256": corpus_digests,
        "english_corpus": compare([c.embedding_content for c in chunks], ["en"] * len(chunks),
                                  ja, encoder),
        "mixed_corpus": compare([r["passage"] for r in mixed], [r["language"] for r in mixed],
                                mixed_rows, encoder),
    }
    args.output.write_text(json.dumps(reports, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for dataset in ("english_corpus", "mixed_corpus"):
        print(dataset, json.dumps(reports[dataset]["hits_over_queries_at_k"]))


if __name__ == "__main__":
    main()
