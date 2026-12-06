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
