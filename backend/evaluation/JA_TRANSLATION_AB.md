# Japanese retrieval: first machine-translation ablation

**Offline synthetic result, not a production accuracy claim.** Measured on
2026-12-06 JST against source commit `3272176a5213e9a3f15a6332f5b7879b8f614a09`.
The same pinned Bekko 384D encoder ranked the same 30 chunks from 10 synthetic
English documents for each variant. The Japanese arm has 20 paired questions.

| Retrieval query | Hit@1 | Hit@3 | Hit@5 |
| --- | ---: | ---: | ---: |
| Original Japanese | 35% (7/20) | 55% | 65% |
| Japanese → English, machine translation | 60% (12/20) | 65% | 85% |
| Existing labeled English reference, not machine translation | 70% (14/20) | 90% | 95% |

[Raw A/B results](evidence/ja-translation-ab-20261205.json) include per-query
ranks, frozen fixture and corpus checksums, and exact model revisions. The
[separate EN/JA/BN baseline](evidence/static-cross-language-20261205.json)
measured 70%, 35%, and 60% Hit@1 respectively (20 queries/language).

## Reproduce

From repo root, install `backend/semantic_worker/requirements.txt` into an
isolated environment, then run:

```bash
PYTHONPATH=backend python -m semantic_worker.benchmark_ja_translation \
  --machine-translations backend/evaluation/ja_machine_translations.json \
  --output /tmp/aqlyra-ja-translation-ab.json
```

The fixture was generated locally with the
[pinned OPUS-MT ONNX translation checkpoint](https://huggingface.co/onnx-community/opus-mt-ja-en/tree/05470cd69b62aa32e3ee64ccfd41279789ee4b1e)
using quantized encoder/decoder, SentencePiece, one CPU thread and greedy
decoding capped at 64 tokens. To regenerate it, download only the files in
`semantic_worker.translate_ja_benchmark.FILE_NAMES` at that revision into a
local directory (preserving the `onnx/` subdirectory), install
`sentencepiece==0.2.3` in the benchmark environment only, and run:

```bash
PYTHONPATH=backend python -m semantic_worker.translate_ja_benchmark \
  --weights /path/to/local/model --output /tmp/aqlyra-ja-machine.json
```

## Decision

Machine translation improved this fixture by 25 percentage points but did
not reach the 70% target. No production feature, setting, dependency, or
database was changed. This is dense retrieval only; it does not measure
hybrid retrieval or grounded answer quality. The English reference is not
an estimate of live model accuracy. Before any rollout, use an independent
mixed Japanese/English corpus and compare Japanese retrieval unchanged vs
translation in staging, with real end-to-end latency, citation quality,
and a safe fallback to the original query for translation failures.
