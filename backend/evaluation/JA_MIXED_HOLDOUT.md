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

## Paired rank decision check

Use the dependency-free [rank checker](check_ja_retrieval_gates.py) to keep
the original English-source target separate from mixed-corpus regressions.
It recomputes counts from the individual frozen cases, checks every case ID,
and reports gained/lost IDs at K=1/3/5. Both published translation variants
fail: translation-only regresses Japanese sources; English-slots-only
has no mixed English-source Hit@1 gain. Both are 12/20 on the original
English-source target, below 14/20.

From the repository root:

```sh
python backend/evaluation/check_ja_retrieval_gates.py --historical translation_only
python backend/evaluation/check_ja_retrieval_gates.py --historical english_slots_only
(cd backend && python -m unittest evaluation.test_check_ja_retrieval_gates)
```

For a new candidate, freeze the configuration before measuring. Pass
`--candidate ranks.json`, whose only keys are `original_english_source`
and `mixed_holdout`. Each maps **every** frozen case ID to a positive
integer first-relevant rank. The reference IDs are in
`evidence/ja-protected-slots-20261206.json` under
`english_corpus.per_query[*].query_id` and in
`evidence/ja-mixed-holdout-20261206.json` under `cases[*].id`.
If the candidate does not retrieve the relevant source within the same
depth, record a rank beyond that depth, not an omitted row. A diagnostic
pass requires: original Hit@1 >=70%, no net regression at K=1/3/5
in either mixed source-language slice, and strictly higher mixed
English-source Hit@1. Check individual losses even if net slice counts
pass. Exit: 0 thresholds met, 1 invalid evidence, 2 thresholds missed.

These are already-inspected offline rank records. Passing the checker does
not approve a deploy, prove new-model accuracy, or make this corpus unseen
again. Independently freeze and compare fresh cases in a controlled hybrid
staging run, check citations and latency, and do not deploy based only on
this report.
