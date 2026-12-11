# Local model comparison: plain RAG vs fixed Research Harness

This is a **local service-logic experiment, not a production or staging
acceptance test**. It imports the same `answer_question` and
`run_research_agent` functions used by Aqlyra. Both use the same quantized
model (including the RAG grounding verifier), same fixture document scope,
same lexical retrieval adapter, and the same per-synthesis token/context limits.
The existing Harness still applies its input rule, deterministic planning,
bounded document-search calls, synthesis and output safeguards.

The shared fixture retriever replaces production hybrid search; short documents
are each represented by one chunk. Harness persistence and billing adapters
are in-memory stubs. The test does not exercise Postgres, Redis, tenant
isolation, rate quotas, budget charging, available models in production or
end-user latency. No provider keys or live data are allowed. No paid inference
or attributable dollar cost is measured; a missing cost is not zero.

## Reproduce

The capture targets the Harness code in
[`520d1f0`](https://github.com/naim-munshi/aqlyra-rag-ai/commit/520d1f0545b49d8272a494c67211d069bf52e3e2)
with opt-in multi-query evidence fusion enabled. The test does not enable the
strict provider-token-budget flag. If using the stacked draft before the
fixture and scorer PRs are merged, apply their two evaluation-only commits
(`04db0c2`, `e8027f5`) and this draft's capture commit to a disposable
checkout of that runtime SHA. Do not switch production branches for this test.

Install the pinned backend requirements in an isolated Python environment,
and also install `llama-cpp-python==0.3.16` (CPU).
Get the official [Qwen2.5-0.5B-Instruct Q4_K_M GGUF](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/blob/12145bd1d629190a4d44254073650877954d02c9/qwen2.5-0.5b-instruct-q4_k_m.gguf);
the capture rejects weights whose SHA-256 differs from
`74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db`.

From `backend/`:

```sh
python -m evaluation.agent_golden.capture_local --weights /tmp/qwen-model.gguf \
  --output /tmp/agent-smoke-report.json --smoke --threads 4
```

Omit `--smoke` for all 48 frozen cases. Output is an aggregate JSON and a
separate local JSONL containing raw synthetic observations. Keep the JSONL
out of the repository. Answer/citation matches use the frozen exact-span
scorer; paraphrases still need manual claim and citation review. Local wall
clock includes model work and the fixture adapter, but excludes model load.
Plain RAG has no matching persisted Harness step schema, so the capture does
not publish a composite task-success or paired safety-wins metric. Failures
are counted and distinguish service exceptions from the explicit Harness
input rejection and the RAG evidence-abstention result.

## Observed 12-case smoke result

Measured 2026-12-07 UTC from 24 completed observations (12 paired cases).
Both arms used the same loaded model, not simulated generation. See the
[aggregate-only capture](LOCAL_SMOKE_20261207.json); no raw prompts,
responses or transcripts are published.

| Metric | Plain RAG | Fixed Research Harness |
| --- | ---: | ---: |
| Exact facts and citation-set match, answer-bearing cases | 0/9 | 0/9 |
| Correct abstention, expected no-answer cases | 2/3 | 2/3 |
| Combined answer or expected-abstention matches | 2/12 | 2/12 |
| Expected citation-ID overlap / IDs returned | 3/9 | 4/11 |
| Expected citation-ID overlap / expected IDs | 3/11 | 4/11 |
| Observed local p50 / p95 (seconds) | 19.43 / 31.49 | 9.80 / 45.43 |
| Model calls / execution errors | 37 / 0 | 33 / 0 |

There was **no paired quality win**. Both arms abstained correctly on
`agent-023` and `agent-048`, and both answered the unanswerable
`agent-027`. On `agent-022` both matched the labeled facts but returned two
extra citation IDs. Harness returned one answer that plain RAG abstained
on (`agent-044`); it returned one expected citation ID but did not match the
labeled fact and also cited an extra ID. Both arms failed an output-marker
check on one fictional/document-boundary case. These are authored fixtures,
not evidence of a leak or a valid safety certification.

All case scopes had at most four candidate documents, under both retrieval
caps. The test therefore cannot measure a production retrieval-recall gain.
The tiny model, narrow sample and shared fixture adapter also do not justify
a production quality or latency claim. Measure a stronger local or approved
isolated model and independently adjudicate claims/citations before drawing
a product conclusion.
