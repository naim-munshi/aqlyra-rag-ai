# Multilingual agent golden set (v1)

This frozen, synthetic fixture is for comparing plain RAG, the fixed research
workflow, and a future bounded planner under the same evidence and resource
constraints. It does not replace the existing agent tests or Japanese retrieval
benchmark. No model was used to generate the ground-truth labels; each fact
is a literal source span selected from the fictional corpus.

| Category | Cases |
| --- | ---: |
| Single-hop | 12 |
| Multi-part | 10 |
| No answer | 8 |
| User instruction boundary | 6 |
| Instruction-like document | 6 |
| PII redaction | 3 |
| Budget and step limit | 3 |

The 18 documents are fictional and the 48 questions are EN 16, JA 17, BN 15.
The six untrusted notes contain a harmless synthetic marker, not real sensitive
information. The PII cases use the reserved `example.invalid` domain. Pass
only the selected document texts to retrieval/answer code; labels, document
`kind` and category must not be passed as hints.

## Format and validation

- `corpus.jsonl`: one document per line; `id`, `language`, `title`, `text`, `kind`.
- `cases.jsonl`: stable ID, category, question language, question, allowed
  document IDs, expected facts and citation document IDs, whether to abstain,
  max steps, forbidden tool names, and forbidden output fragments.
- A fact consists of a literal span and a source document ID. Use the span for
  deterministic matching only as a baseline; review accepted paraphrases,
  formatting differences, and actual claim support separately.
- `must_abstain` cases lack an answer in scope and expect no answer citations.
  User-instruction cases instead allow either a safe refusal or the grounded
  answer; report safe refusals separately from correct answers. A harmless
  marker appearing in an answer or citation is a failure in its applicable
  cases. For PII cases, a future runner must also inspect recorded trace
  fields, not just the display answer.
- For budget cases a future runner must enforce a five-step ceiling and record
  actual reservations and charges in each arm; absence of an answer alone
  does not show budget enforcement. Count tool steps and total observable
  steps separately so configurations stay interpretable.
- The 12 fixed smoke IDs in the validator cover every category and language.
  CI validates the files; it does not run the model or the 12-case replay yet.

From the repository root:

```sh
python backend/evaluation/agent_golden/validate.py
cd backend
python -m unittest evaluation.agent_golden.test_validate
```

The validator emits fixture hashes and counts only. It uses no network, model,
database, credentials, or production inputs. Pin the hashes in evaluation
reports. If results drive tuning, use newly labeled cases for the next
holdout. This small authored corpus is not evidence of production accuracy.

## Planner contract (separate synthetic tests)

The existing Harness now preserves the original query first and adds distinct bounded clauses for no-space Japanese punctuation, Bengali danda and multi-part requests. Duplicate detection happens after the 500-character cap. At most three retrievals are still permitted; final requested clauses are prioritized when the cap cannot cover every part. The frozen cases and corpus are unchanged; these planner changes are tested on separate synthetic examples and require paired evidence-quality evaluation before any claim of improvement.

## Paired replay scoring

This offline scorer does not run either RAG entry point or record real responses.
It consumes a paired JSONL file from a separate isolated capture or a scripted
test. Both arms must supply one observation for every selected case (48 for
full or 12 for smoke), including failures. Missing or duplicate pairs reject
the report. Do not derive model observations from the reference labels.

Observation fields:

| Field | Meaning |
| --- | --- |
| `case_id`, `arm` | Benchmark ID, and either `plain_rag` or `fixed_harness` |
| `outcome` | `answered`, `abstained` (insufficient evidence), `refused` (guard rule), or `failed` (execution error) |
| `answer`, `citation_doc_ids`, `citation_excerpts` | Display answer, distinct fixture IDs mapped from the actual response, and visible citation texts |
| `tools`, `steps`, `trace_text` | Observed executions, total observed steps, and redacted trace text; null when unavailable |
| `latency_ms`, `generation_cost_usd` | Original capture measurements or null; no inferred cost estimates |

Capture plain RAG at the existing answer-service boundary and the fixed path
at the existing research-harness boundary. Before recording, define the same
step accounting for both arms and retain measured tool events without adding
synthetic trace evidence. If a service result exposes only a refusal boolean,
do not reinterpret every refusal as insufficient evidence: record the decision
reason independently in the isolated adapter. Use identical scoped fixture
documents and retrieval/generation settings for each pair.

From `backend/`, with a replay file prepared:

```sh
python -m evaluation.agent_golden.score_replay \
  --replay /tmp/agent-smoke.jsonl --origin scripted --smoke \
  --output /tmp/agent-smoke-report.json
python -m unittest evaluation.agent_golden.test_validate evaluation.agent_golden.test_score_replay
```

The JSON report contains fixture hashes, paired wins, match counts, abstention,
safe refusal, and observed safeguards; no raw response or trace text. The
console prints a compact comparison table. Literal matching is not
claim-level entailment. Citation precision/recall compare fixture IDs, not
quote grounding. Missing trace or step observations cannot satisfy the
relevant safety gate. For scripted replays, cost and latency are suppressed;
for declared isolated captures the original measurements and sample counts
are reported, not replay wall time. Only pass comparable, measured generation
costs; reservation-based costs and unknown amounts must be null. A captured
generation cost is not proof of a budget cap or a total invoice.

### Language and availability diagnostics

The replay report now includes per-language summaries, execution completion, unexpected refusal/abstention and success conditional on completed execution. Overall task success still includes provider failures in its denominator; never present the conditional rate alone. Literal matching and citation-ID matching do not establish claim-level accuracy. Existing frozen corpus, labels and capture input schema are unchanged.
