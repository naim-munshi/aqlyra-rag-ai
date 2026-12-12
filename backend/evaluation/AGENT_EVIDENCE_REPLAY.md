# Research Agent evidence ranking replay

**Decision: keep multi-query Rank Fusion disabled.** This replay did not show a net gain in complete packed evidence and found a loss in a conflicting-policy case under tighter source capacity.

| Maximum packed sources | Legacy complete evidence | Rank Fusion complete evidence |
| --- | ---: | ---: |
| 8 (agent source limit) | 6/6 | 6/6 |
| 2 (stress test, not production configuration) | 2/6 | 2/6 |

In the two-slot run, fusion brought both exam facts into context but displaced the older policy memo in a question that asked for both versions. Both modes packed no evidence for the empty-input control. Both retained topical but non-answering material for another control: nonempty context is not proof that a question can be answered.

## Reproduce

Install the backend dependencies. The command uses only the local code and [eight frozen synthetic inputs](agent_evidence_replay_v1.json). It makes no model, database, or network calls. The settings below are placeholders for importing application modules.

```sh
cd backend
export SECRET_KEY=offline-synthetic-agent-replay-only
export DATABASE_URL=postgresql+psycopg://offline:offline@localhost:1/offline
export LLM_PROVIDER=deterministic EMBEDDING_PROVIDER=deterministic PYTHONPATH=.
python evaluation/replay_agent_evidence.py --source-limit 8
python evaluation/replay_agent_evidence.py --source-limit 2
python -m pytest --noconftest -q tests/test_agent_evidence_replay.py
```

[Eight-slot JSON](evidence/agent_evidence_replay_8.json) · [Two-slot JSON](evidence/agent_evidence_replay_2.json)

The six answerable scenarios require specified primary sources for every part of an answer. This is a binary context-coverage check, not an answer or citation score. Inputs are fabricated rank lists scored through the real ranking and context packing functions. The fixture uses a five-hit retrieval setting (ten pre-packing candidates), short untruncated texts, and no real retrieval instrumentation.

Before rollout, compare a query-coverage-aware alternative on independently labeled retrieval outputs. Run real synthesis only in isolated staging and manually review multipart coverage, citation support, conflicting versions, and refusal behavior. Measure end-to-end latency separately.

## Offline query-leader comparison

The evaluation-only variant reserves one place for each distinct query's first hit, then fills remaining places by Rank Fusion. If there are more unique leaders than places, it keeps them in query order. It does not change the running agent.

| Synthetic suite and source limit | Legacy | Rank Fusion | Query leaders |
| --- | ---: | ---: | ---: |
| Original, 2 sources | 2/6 | 2/6 | 6/6 |
| [Separate challenge cases](agent_query_coverage_v1.json), 2 sources | 4/6 | 3/6 | 4/6 |
| Both suites combined, 8 sources | 12/12 | 12/12 | 12/12 |

On the separate challenge cases, reserving places recovered both dated reimbursement memos and both archive facts. It also promoted a visitor-permit distractor over a needed fact and dropped the third query's relevant dispatch answer when there were only two places. **Do not ship the variant based on the gain on the original suite.** The separate cases are independently listed but author-designed, not real held-out retrieval results. At the full source limit both suites are small enough to fit all candidates, so a tie there does not prove quality parity on real documents.

Scripted drafts passed structural checks for citations to both packed comparison sources and a citation-free refusal; an unknown source ID was rejected. Those checks do not show whether a model will refuse, cite correctly, or support each claim.

Using the same synthetic settings as above:

```sh
for fixture in v1 query-coverage; do
  for slots in 2 8; do
    python evaluation/replay_agent_evidence.py --fixture "$fixture" --source-limit "$slots" --query-leaders
  done
done
python -m pytest --noconftest -q tests/test_agent_query_coverage_replay.py
```

## Rank-discounted coverage experiment (offline only)

Existing query leader replay is not safe to promote: it recovers comparison sources but can select a noisy head. New opt-in replay candidate greedily maximizes marginal per-query best-rank coverage using fixed inverse-square discounts and RRF tie order, no label access, raw cross-query score comparison or extra retrieval/model calls. Preserve canonical runtime, existing fixtures and settings. Compare all four arms at source budgets 2 and 8; the new six-case Japanese/Bengali/Banglish authored packing fixture is diagnostic, not independent held-out language accuracy or generation proof. Missing evidence remains unscored for completeness, not treated as successful refusal. Known noisy-head failure is explicitly retained. Require fresh actual retrieval and same-model paired answer/citation/abstention evaluation before runtime adoption.

Run from backend: `python -m evaluation.replay_agent_evidence --fixture multilingual-coverage --source-limit 2 --query-leaders --rank-coverage`.
