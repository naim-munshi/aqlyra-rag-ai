"""Pinned real-encoder, corpus-wide DEVELOPMENT retrieval diagnostic.

No generation, paid API, DB, production credentials, or gold labels in model input.
"""
import argparse
import hashlib
import json
import math
import unicodedata
from collections import Counter
from pathlib import Path
from statistics import mean
from time import perf_counter
from evaluation.rag_phase0_candidate.dev_v2.validate import ROOT, load, project, validate
from app.retrieval.rank_fusion import reciprocal_rank_fusion
from evaluation.rag_phase0_candidate.paired_interval import paired_interval

MODEL = "ibm-granite/granite-embedding-97m-multilingual-r2"
REVISION = "835ad14087e140460703cf0fae09f97d469d65c2"
KS = (1, 3, 5, 10)

def rank(projected, embed, vectors):
    query = embed([projected["question"]])[0]
    hits = []
    for doc in projected["documents"]:
        vector = vectors[doc["id"]]
        if len(query) != len(vector) or not len(vector):
            raise ValueError("embedding dimension mismatch")
        score = math.fsum(float(a)*float(b) for a,b in zip(query, vector))
        if not math.isfinite(score):
            raise ValueError("nonfinite similarity")
        hits.append((doc["id"], score))
    return sorted(hits, key=lambda h: (-h[1], h[0]))

CHANNEL_LIMIT = 20

def grams(text):
    # Unicode letters/marks/numbers; preserve Bengali combining marks.
    normalized = unicodedata.normalize("NFKC", text).casefold()
    cleaned = "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in normalized)
    return {word[i:i+3] for word in cleaned.split() for i in range(max(1,len(word)-2))}

def lexical_index(documents):
    terms = {d["id"]:grams(d["text"]) for d in documents}
    df = Counter(g for group in terms.values() for g in group)
    weights = {g:math.log(1+(len(terms)-n+.5)/(n+.5)) for g,n in df.items()}
    return terms, weights

def lexical_rank(projected, index):
    terms, weights = index
    query = grams(projected["question"])
    scored = []
    for doc in projected["documents"]:
        matched = query & terms[doc["id"]]
        if matched:
            scored.append((doc["id"],math.fsum(weights[g] for g in sorted(matched))))
    return sorted(scored,key=lambda h:(-h[1],h[0]))

def hybrid_rank(dense, lexical):
    # Reuse production rank fusion, not a new RRF implementation.
    fused = reciprocal_rank_fusion(vector_chunk_ids=[d for d,_ in dense[:CHANNEL_LIMIT]],
                                  lexical_chunk_ids=[d for d,_ in lexical[:CHANNEL_LIMIT]])
    return [(f.chunk_id,f.score) for f in fused]

def score(ranking, groups):
    ids = [x[0] for x in ranking]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate ranking")
    if not groups:
        return None
    positions = []
    for group in groups:
        if not group:
            raise ValueError("empty evidence group")
        positions.append(min((i+1 for i, d in enumerate(ids) if d in group), default=math.inf))
    last = max(positions)
    first = min(positions)
    return {"first_evidence_rr": 1/first if math.isfinite(first) else 0.0,
            "complete_evidence_rr": 1/last if math.isfinite(last) else 0.0,
            **{f"all_groups_at_{k}": all(p <= k for p in positions) for k in KS},
            **{f"group_recall_at_{k}": sum(p <= k for p in positions)/len(positions) for k in KS}}

def summarize(rows):
    result = {"cases":len(rows), "answerable":sum(r["metrics"] is not None for r in rows),
              "unanswerable_excluded_from_recall":sum(r["metrics"] is None for r in rows),
              "query_latency_ms_mean":mean(r["latency_ms"] for r in rows)}
    eligible = [r for r in rows if r["metrics"] is not None]
    families = {}
    for r in eligible:
        families.setdefault(r["family_id"], []).append(r["metrics"])
    result["answerable_families"] = len(families)
    result["family_weighted"] = {key:mean(mean(m[key] for m in group) for group in families.values())
                                 for key in eligible[0]["metrics"]} if eligible else None
    return result

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("refusing overwrite")
    cases, docs = load("cases.jsonl"), load("corpus.jsonl")
    validate(cases, docs)
    import torch
    from sentence_transformers import SentenceTransformer
    torch.set_num_threads(4)
    model = SentenceTransformer(MODEL, revision=REVISION, device="cpu", trust_remote_code=False)
    def embed(inputs):
        return model.encode(inputs, batch_size=16, normalize_embeddings=True, show_progress_bar=False)
    # All cases share the same synthetic tenant scope, validated above.
    permitted = project(cases[0], docs)["documents"]
    start = perf_counter()
    vectors = dict(zip([d["id"] for d in permitted], embed([d["text"] for d in permitted]), strict=True))
    indexing_ms = (perf_counter()-start)*1000
    start = perf_counter()
    lexical = lexical_index(permitted)
    lexical_indexing_ms = (perf_counter()-start)*1000
    by_id = {d["document_id"]: d for d in docs}
    rows = []
    hybrid_rows = []
    for case in cases:
        projected = project(case, docs)
        start = perf_counter()
        ranked = rank(projected, embed, vectors)
        latency = (perf_counter()-start)*1000
        # Only now access evaluator-only labels.
        metrics = score(ranked, case["required_evidence_groups"])
        cross = (case["language"] not in {by_id[d]["language"] for g in case["required_evidence_groups"] for d in g}) if metrics is not None else None
        identity = {"case_id":case["case_id"], "family_id":case["family_id"],
                    "language":case["language"], "category":case["category"], "cross_language":cross}
        rows.append({**identity,"latency_ms":latency,"ranking":[{"id":d,"score":s} for d,s in ranked],"metrics":metrics})
        start = perf_counter()
        lexical_hits = lexical_rank(projected,lexical)
        hybrid = hybrid_rank(ranked,lexical_hits)
        extra_ms = (perf_counter()-start)*1000
        hybrid_rows.append({**identity,"latency_ms":latency+extra_ms,"additional_latency_ms":extra_ms,
                            "ranking":[{"id":d,"score":s} for d,s in hybrid],
                            "metrics":score(hybrid,case["required_evidence_groups"])})
    summary = {"overall":summarize(rows),
               "by_language":{lang:summarize([r for r in rows if r["language"]==lang]) for lang in sorted({r["language"] for r in rows})},
               "by_category":{cat:summarize([r for r in rows if r["category"]==cat]) for cat in sorted({r["category"] for r in rows})},
               "by_evidence_language_match":{str(flag):summarize([r for r in rows if r["cross_language"] is flag]) for flag in (True,False) if any(r["cross_language"] is flag for r in rows)}}
    eligible = [c["case_id"] for c in cases if c["answerable"]]
    pairs = [{"case_id":b["case_id"],"family_id":b["family_id"],"language":b["language"],
              "baseline":b["metrics"]["all_groups_at_5"],"candidate":c["metrics"]["all_groups_at_5"]}
             for b,c in zip(rows,hybrid_rows,strict=True) if b["metrics"] is not None]
    hybrid_summary = {"overall":summarize(hybrid_rows), "by_language":{lang:summarize([r for r in hybrid_rows if r["language"]==lang]) for lang in sorted({r["language"] for r in hybrid_rows})}}
    comparison = paired_interval(pairs,eligible)
    report = {"classification":"development_only_real_dense_and_hybrid_diagnostic", "model":MODEL, "revision":REVISION,
              "hashes":{n:hashlib.sha256((ROOT/n).read_bytes()).hexdigest() for n in ("cases.jsonl","corpus.jsonl")},
              "document_count":len(docs), "indexing_ms":indexing_ms, "summary":summary, "rows":rows,
              "hybrid":{"channel_limit":CHANNEL_LIMIT,"lexical_indexing_ms":lexical_indexing_ms,
                        "summary":hybrid_summary,"rows":hybrid_rows,"paired_top5":comparison},
              "limitations":["authored labels not independently adjudicated","document-level cosine not production DB retrieval","no answer generation or refusal inference","no held-out claims",
                  "lexical trigram IDF is offline proxy, not PostgreSQL FTS", "hybrid latency shares dense pass; not separate hardware or runtime acceptance"]}
    with args.output.open("x",encoding="utf-8") as f:
        json.dump(report,f,ensure_ascii=False,indent=2,allow_nan=False)
    print(json.dumps({"dense":summary,"hybrid":hybrid_summary,"paired_top5":comparison},indent=2,allow_nan=False))

if __name__ == "__main__":
    main()
