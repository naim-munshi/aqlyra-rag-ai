# Japanese retrieval: separate mixed-language evaluation set

This frozen synthetic fixture contains 20 Japanese questions and 20 passages:
10 Japanese sources and 10 English sources. Ten topics each have two related
passages, only one of which answers a given question. Every passage competes
against all 19 others. There are no user documents, public policy claims, or
reused passages from the initial mixed set.

- [Fixture](ja_mixed_holdout.tsv): `case_id` is the stable label; `language`
  is the gold passage language; `expected_answer` is a literal span in that
  passage for manual answer and citation review, not a retrieval input.
- Keep the [initial mixed fixture](JA_MIXED_CORPUS.md) as the development set.
  Fix retrieval candidates and thresholds before looking at holdout ranks.
  If the holdout guides changes, use a fresh evaluation set for the next gate.
- Report numerator and denominator for Hit@1/3/5 overall and by gold-source
  language, plus per-case rank changes. With 10 cases per language, one changed
  rank can change that language’s Hit@1 by 10 percentage points.

## Run offline

Install the same pinned encoder and translation dependencies described in the
[original ablation](JA_TRANSLATION_AB.md). From the repository root:

```bash
PYTHONPATH=backend python -m semantic_worker.benchmark_ja_mixed_corpus \
  --fixture backend/evaluation/ja_mixed_holdout.tsv \
  --weights /path/to/local/opus-mt-ja-en \
  --output /tmp/aqlyra-ja-mixed-holdout.json
```

This command measures original Japanese, translation-only, and rank fusion
using dense retrieval. It does not measure the deployed hybrid search or
answer quality. Compare any language-aware candidate using the same corpus
and capture latency, exact models, source-language regressions, and citation
support in isolated staging before rollout. Do not substitute a score on
this separate fixture for the existing target on the original benchmark.
