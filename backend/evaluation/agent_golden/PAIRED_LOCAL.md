# Paired local retrieval/synthesis diagnostic

This is a development diagnostic, not a full production Agent-versus-RAG
benchmark. It compares single-query, pinned baseline planner + legacy ordering,
and candidate planner + rank coverage while holding model, document scope, prompt,
packer, citation structure check, and generation cap constant. It does not
implement verifier/repair, live database search, production accounting or trace
security acceptance. No runtime settings or frozen labels are changed.

From backend, install its existing dependencies, set offline placeholder app
configuration if required, and provide already-installed local Ollama model names
(including tags). No cloud model, model pull, paid API, or production credentials
are required. Example:

    python -m evaluation.agent_golden.paired_local --embedding-model bge-m3:latest --generation-model YOUR_LOCAL_MODEL:TAG --output /tmp/agent-paired.json
    python -m pytest --noconftest -q tests/test_agent_paired_local.py

Use --full for 48 cases and --source-limit 2 for a separate packing stress run.
The source-limit 8 default reflects the normal agent packing limit. This small
fixture often fits every scoped document, so parity there is not strong evidence
about ranking. Only fixture document text and question enter the model; expected
answers are used after generation. Model digests and fixture hashes are recorded.
Local compute cost is unknown; token counts and wall time are reported, with
shared indexing measured separately. Exact literal matching is a conservative
proxy, not semantic accuracy. Inspect raw synthetic outputs independently for
claim support, correct paraphrases, refusal, and citation correctness; separately
validate runtime privacy, budget reservations, verification and repair.
No promotion until held-out, real retrieval and full runtime tests are available.
