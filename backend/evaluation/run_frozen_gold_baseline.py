"""Frozen synthetic gold: isolated dense ranking only, not answer/refusal accuracy."""
import argparse
import hashlib
import json
from pathlib import Path
import numpy as np
from semantic_worker.model import DIMENSION, MODEL, REPO, REVISION, get_encoder

LANGS = ("en", "ja", "bn")
FROZEN_BLOB = "417934ab0a16e7888c1faae1a389f4db1d98e7fe"
BASELINE_COMMIT = "520d1f0545b49d8272a494c67211d069bf52e3e2"

def require(condition, message):
    if not condition:
        raise ValueError(message)

def load_frozen(path):
    raw = path.read_bytes()
    blob = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
    require(blob == FROZEN_BLOB, "Frozen fixture changed; version and rebaseline instead")
    data = json.loads(raw)
    docs, cases = data["documents"], data["cases"]
    require(len(docs) == 12 and len({d["id"] for d in docs}) == 12, "Invalid document count")
    passages = {}
    for lang in LANGS:
        require(sum(d["source_language"] == lang for d in docs) == 4, "Source language imbalance")
    for doc in docs:
        require(len(doc["passages"]) == 7, "Invalid passage count")
        for p in doc["passages"]:
            require(p["id"] not in passages and p["content"].strip(), "Duplicate or empty passage")
            passages[p["id"]] = (doc["source_language"], p["content"])
    require(len(cases) == 105 and len({c["id"] for c in cases}) == 105, "Invalid case count")
    require(sum(c["answerable"] is True for c in cases) == 84, "Expected 84 answerable")
    require(sum(c["answerable"] is False for c in cases) == 21, "Expected 21 unanswerable")
    for lang in LANGS:
        queries = [c["questions"][lang].strip() for c in cases]
        require(all(queries) and len(set(queries)) == 105, "Blank or duplicate query")
        require(sum(c["source_language"] == lang for c in cases) == 28, "Source labels unbalanced")
    for case in cases:
        require(set(case["questions"]) == set(LANGS), "Query languages mismatch")
        if case["answerable"]:
            lang, content = passages[case["gold_passage_id"]]
            require(case["source_language"] == lang, "Incorrect source label")
            require(case["answer_span"] and case["answer_span"] in content, "Missing answer anchor")
        else:
            require(all(case[k] is None for k in ("gold_passage_id","source_language","answer_span")), "Negative has positive label")
    require({c["gold_passage_id"] for c in cases if c["answerable"]} == set(passages), "Unlabeled passages")
    return passages, cases, hashlib.sha256(raw).hexdigest()

def encode(encoder, texts, mode):
    vectors = []
    for i in range(0, len(texts), 8):
        vectors.extend(encoder.encode(texts[i:i+8], mode))
    result = np.asarray(vectors, dtype=np.float32)
    require(result.shape == (len(texts), DIMENSION) and np.isfinite(result).all(), "Invalid real-model vectors")
    return result

def metrics(rows):
    ranks = [r["first_relevant_rank"] for r in rows if r["answerable"]]
    require(bool(ranks), "Empty metric denominator")
    return {"answerable_count": len(ranks),
            **{f"hit_at_{k}": sum(r is not None and r <= k for r in ranks)/len(ranks) for k in (1,3,5)},
            "mrr_at_5": sum(1/r for r in ranks if r is not None and r<=5)/len(ranks),
            "mrr_full": sum(1/r for r in ranks if r is not None)/len(ranks)}

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--fixture", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--source-commit", required=True)
    p.add_argument("--validate-only", action="store_true")
    args = p.parse_args()
    require(args.source_commit == BASELINE_COMMIT, "Baseline source revision mismatch")
    passages, cases, digest = load_frozen(args.fixture)
    if args.validate_only:
        print(json.dumps({"fixture_sha256": digest, "queries": len(cases)*3, "passages": len(passages)}))
        return
    ids = list(passages)
    encoder = get_encoder()
    pv = encode(encoder, [passages[i][1] for i in ids], "passage")
    questions = [(c, l) for c in cases for l in LANGS]
    qv = encode(encoder, [c["questions"][l] for c,l in questions], "query")
    similarities = qv @ pv.T
    rows = []
    for i, (case, lang) in enumerate(questions):
        ranking = np.argsort(-similarities[i], kind="stable")
        ranked = [ids[j] for j in ranking]
        gold = case["gold_passage_id"]
        rows.append({"case_id": case["id"], "language": lang, "source_language": case["source_language"],
                     "answerable": case["answerable"], "first_relevant_rank": ranked.index(gold)+1 if gold else None,
                     "top5": ranked[:5], "top1_similarity": float(similarities[i, ranking[0]])})
    report = {"status":"offline_dense_baseline_not_answer_quality", "source_commit":args.source_commit,
              "fixture_sha256":digest, "fixture_git_blob":FROZEN_BLOB,
              "model":MODEL,"model_repo":REPO,"model_revision":REVISION,"dimension":DIMENSION,
              "queries":len(rows),"passages":len(ids),
              "scores_by_language":{l:metrics([r for r in rows if r["language"]==l]) for l in LANGS},
              "scores_by_query_and_source_language":{l:{s:metrics([r for r in rows if r["language"]==l and r["source_language"]==s]) for s in LANGS} for l in LANGS},
              "unanswerable_queries":sum(not r["answerable"] for r in rows),
              "refusal_accuracy":None,"citation_accuracy":None,
              "limitations":["Author-labeled fictional corpus; independent bilingual/negative review pending.",
                             "Fixed passages, real encoder, cosine only; no production database, hybrid, answer generation or refusal scoring.",
                             "Unanswerable rows record ranks/scores, not evidence of successful refusal. Do not use gold labels for routing.",
                             "Do not tune on this holdout."],"per_query":rows}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(report["scores_by_language"],indent=2))

if __name__ == "__main__":
    main()
