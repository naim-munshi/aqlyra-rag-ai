import argparse
import csv
import hashlib
import json
from pathlib import Path
from time import perf_counter
import numpy as np
from semantic_worker.model import get_encoder, MODEL as EMBEDDING_MODEL, REVISION as EMBEDDING_REVISION
from semantic_worker.translate_ja_benchmark import make_translator, MODEL, REVISION

p = argparse.ArgumentParser(description="Offline Japanese retrieval on a mixed-language fixture")
p.add_argument("--fixture", required=True, type=Path)
p.add_argument("--weights", required=True, type=Path)
p.add_argument("--output", required=True, type=Path)
args = p.parse_args()
fixture = args.fixture
with fixture.open(encoding="utf-8") as file:
    rows = list(csv.DictReader(file, delimiter="\t"))

translator = make_translator(args.weights)
translator("これは翻訳のテストです。")
for row in rows:
    start = perf_counter()
    row["translated"] = translator(row["query"])
    row["translation_ms"] = round((perf_counter() - start) * 1000, 2)
encoder = get_encoder()
def enc(texts, mode):
    return np.array([encoder.encode([t], mode)[0] for t in texts], dtype=np.float32)
passages = enc([r["passage"] for r in rows], "passage")
original = enc([r["query"] for r in rows], "query") @ passages.T
translated = enc([r["translated"] for r in rows], "query") @ passages.T
# Each language ranks all 20 candidates. Hybrid below is a scored
# original+translation fusion, not the application's production hybrid search.
scores = {"original": original, "translation": translated,
          "original_plus_translation_rrf": None}
def rank(scores):
    return np.argsort(np.argsort(-scores, axis=1, kind="stable"), axis=1, kind="stable") + 1
ranks = {k: rank(v) for k, v in scores.items() if v is not None}
ranks["original_plus_translation_rrf"] = rank(1/(60+ranks["original"]) + 1/(60+ranks["translation"]))
report = {"fixture_sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
          "embedding": [EMBEDDING_MODEL, EMBEDDING_REVISION], "translation": [MODEL, REVISION],
          "translation_p50_ms": round(float(np.median([r["translation_ms"] for r in rows])), 2),
          "notes": "Separate synthetic corpus, single short passages, local dense similarity only, no reranker.",
          "metrics": {}}
for arm, matrix in ranks.items():
    result = matrix.diagonal()
    report["metrics"][arm] = {}
    for group in ["all", "ja", "en"]:
        sel = [i for i, r in enumerate(rows) if group == "all" or group == r["language"]]
        report["metrics"][arm][group] = {f"hit_at_{k}": float(np.mean(result[sel] <= k)) for k in (1, 3, 5)}
    for i, r in enumerate(rows):
        r[arm+"_rank"] = int(result[i])
report["cases"] = rows
args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
print(json.dumps(report["metrics"], indent=2))
