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

## Offline results (2026-12-06 JST)

| Method | Hit@1 overall | Hit@1 Japanese source | Hit@1 English source | Hit@3 overall | Hit@5 overall |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original Japanese | 12/20 | 9/10 | 3/10 | 19/20 | 19/20 |
| Translation only | 12/20 | 2/10 | 10/10 | 18/20 | 19/20 |
| Original + translation rank fusion | 14/20 | 7/10 | 7/10 | 20/20 | 20/20 |
| Reorder English slots only | 12/20 | 9/10 | 3/10 | 19/20 | 19/20 |

[Per-case ranks, translations and pinned models](evidence/ja-mixed-holdout-20261206.json).
The fourth arm uses [the existing protected-slots comparison](../semantic_worker/benchmark_ja_protected_slots.py)
on the same passages and translations emitted by the command above. It reuses
the fixture's source labels rather than detecting language. Every Japanese
gold rank was identical to the baseline in that arm.

Rank fusion reached 70% overall on this fixture, but reduced Japanese-source
Hit@1 from 90% to 70%; translation-only reduced it to 20%. Reordering English
slots avoided regression without improving Hit@1. Neither result justifies
enabling translation globally. The original English-only rollout benchmark
remains separate, and these numbers do not cover hybrid staging retrieval,
citation accuracy, or production latency.
