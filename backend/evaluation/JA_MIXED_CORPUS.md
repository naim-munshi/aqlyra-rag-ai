# Japanese queries on a mixed-language corpus

Local offline evaluation, 2026-12-06 JST. All queries are Japanese. Twenty new synthetic passages (10 Japanese, 10 English) are ranked together for each of twenty labeled queries. Comparisons use the same pinned Bekko 384D encoder and pinned quantized OPUS-MT from the [English-corpus ablation](JA_TRANSLATION_AB.md).

| Method | Overall Hit@1 | Japanese-source Hit@1 | English-source Hit@1 | Overall Hit@3 | Overall Hit@5 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original Japanese | 15/20 (75%) | 9/10 (90%) | 6/10 (60%) | 95% | 100% |
| Replace with machine translation | 15/20 (75%) | 5/10 (50%) | 10/10 (100%) | 100% | 100% |
| Original + translation, reciprocal-rank fusion (k=60) | 15/20 (75%) | 8/10 (80%) | 7/10 (70%) | 100% | 100% |

**Decision:** Don't replace Japanese queries with English globally. The same overall Hit@1 hides a 40-percentage-point regression on Japanese sources. Rank fusion softened but did not eliminate that regression. The 75% result on this separate corpus is not the 70% target achieved on the original benchmark (the translated arm there was 60%). Before production, compare a language-aware approach against original Japanese in isolated staging and check citations and latency. No reranker, production API, or customer data was used.

[Fixture](ja_mixed_corpus.tsv) · [Raw results and exact model revisions](evidence/ja-mixed-corpus-20261206.json). Checked on two runs: all translations and ranks matched. With prerequisites and weights from the first ablation, run from repo root:

```bash
PYTHONPATH=backend python -m semantic_worker.benchmark_ja_mixed_corpus \
  --fixture backend/evaluation/ja_mixed_corpus.tsv \
  --weights /path/to/local/opus-mt-ja-en \
  --output /tmp/ja-mixed-corpus.json
```

One short passage per synthetic document, no production chunking, search fusion with lexical scores, answer generation or citation scoring. Ten questions per source language is directional evidence, not an estimate of production quality.
