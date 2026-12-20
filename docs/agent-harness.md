# Knowledge Research Agent Harness

Status: feature branch implementation, disabled by default.

## Runtime boundary

The research agent is an opt-in mode inside Knowledge chat. It is a single bounded agent, not a multi-agent orchestrator. Its only tool is `knowledge.search_documents`, which calls the existing owner-scoped retrieval service with the authenticated user's ID and optional document allowlist.

The execution path is:

1. Validate question length and reject a small set of explicit prompt-override patterns.
2. Mask common email addresses and phone-number patterns before the request reaches retrieval, generation or persistent traces.
3. Build a deterministic plan of at most three short retrieval queries.
4. Retrieve owner-authorized chunks and keep only chunk IDs/counts in the trace.
5. Pass the exact collected hits to the existing RAG answer path for citation and grounding validation.
6. Return the answer only when the existing RAG validator accepts its citations; otherwise abstain.
7. Persist the run and step trace, and settle the reserved daily budget.

The agent does not accept arbitrary tool names, URLs, SQL, shell commands, browser actions or user-supplied model instructions. It cannot access other users' documents through the Knowledge retrieval tool.

## API

All routes are under `/api/v1/agent-harness` and require the normal Aqlyra access token.

Even when the global feature flag is enabled, every agent route also requires the authenticated immutable user UUID to appear in `AGENT_HARNESS_ALLOWED_USER_IDS`. The setting is a comma-separated UUID allowlist; an empty or non-matching list denies access with HTTP 403. This is the canary gate and applies to research, usage and trace reads.

- `POST /research`: run one bounded research request.
- `GET /runs?limit=20`: list the authenticated user's recent runs.
- `GET /runs/{run_id}`: fetch one of that user's traces.

The frontend uses cookie-authenticated Next.js route handlers as a private BFF. Mutating browser requests enforce same-origin provenance, bodies are bounded, responses use private no-store cache headers, and backend calls forward the existing bearer token.

The trace viewer is at `/agent-harness`. It shows recent runs, model, token counts, latency, estimated cost and a step timeline. The trace list and details are always filtered by `user_id`; a trace belonging to another account returns 404.

## Guardrails and trace privacy

- Input length: 1–2,000 characters.
- Retrieval calls: at most three.
- Total trace steps: at most seven by default (input guardrail, plan, retrieval calls, synthesis, output guardrail).
- Retrieved chunk content is not copied into trace rows; traces store chunk IDs, counts, tool names and redacted query summaries.
- Email and common phone patterns are masked. This is targeted masking, not a complete PII detector.
- The existing RAG citation validator remains authoritative; the agent does not replace it.
- No evidence or invalid citations result in a safe abstention.
- Failed runs are stored with an error class only; raw provider responses, secrets and exception text are not persisted.

Tables added by the feature migration:

- `agent_runs`: one owner-scoped record per run.
- `agent_steps`: ordered tool, guardrail, plan and synthesis steps.
- `agent_daily_usage`: daily per-user request, token and cost totals.

## Cost and daily budget

The agent fails closed unless both model rates are configured. The runtime reserves a maximum per-run estimate in Redis before any retrieval or generation. The reservation is atomic and keyed by a one-way hash of the user ID and UTC date. Redis unavailability blocks agent runs rather than bypassing the daily cap.

Completed token usage and cost are also written to PostgreSQL. If a provider does not report token usage, the trace uses the reserved upper bound instead of pretending the cost is zero.

Important accounting limitation: the current cost number covers measured language-model generation tokens only (or the conservative reservation when usage is unavailable). Embedding, query-rewrite, reranker and grounding-verifier provider costs are not itemized yet. The viewer labels the value as estimated and displays its cost basis; it must not be treated as a full invoice total.

### Required deployment settings

The feature stays off by default. Enable it only after applying the additive Alembic migration and confirming the active provider's published input/output price per one million tokens:

- `AGENT_HARNESS_ENABLED=true`
- `AGENT_HARNESS_ALLOWED_USER_IDS=<comma-separated immutable user UUIDs>` (required for canary access; empty means deny all)
- `AGENT_INPUT_PRICE_PER_1M_USD=<current provider input price>`
- `AGENT_OUTPUT_PRICE_PER_1M_USD=<current provider output price>`
- `AGENT_DAILY_BUDGET_USD=0.25` (example daily ceiling)
- `AGENT_MAX_INPUT_TOKENS=12000`
- `AGENT_MAX_OUTPUT_TOKENS=2000`
- `AGENT_MAX_STEPS=7`
- `AGENT_MAX_RETRIEVALS=3`

Do not copy placeholder prices into production. Update the two price values whenever the configured LLM model changes. The feature is disabled if either value is missing, and Redis must be reachable. The migration is additive; it is not run automatically by this feature branch.

### Run time window (optional)

`AGENT_RUN_DEADLINE_SECONDS` is unset by default. When configured for a canary, a monotonic clock starts before the initial Redis reservation. Once that window expires, the Harness will not begin a new retrieval or synthesis stage. A denied stage returns a private HTTP 504 and attempts to write the error class and stage name without exception text. A failure before synthesis releases the initial estimate; after synthesis starts, the failure path keeps the reservation because a billable call may have been attempted.

For non-streaming OpenAI, Groq and Cloudflare synthesis attempts, the SDK uses the shorter of its configured timeout and the remaining window, with SDK retries disabled. Draft, verification, repair and fallback attempts consult the same clock; already expired attempts are not sent. The shared client and other API requests keep their usual transport policy.

For PostgreSQL, the Harness reduces the transaction-local statement timeout before the initial trace write and each retrieval. It never lengthens a stricter configured timeout. This caps individual statements, not the whole transaction, connection acquisition, or the elapsed time spent in an embedding call. Rollback or commit discards the cap. Failure cleanup can start a fresh transaction with its normal limits. See [PostgreSQL statement limits](https://www.postgresql.org/docs/17/runtime-config-client.html).

This is **stage admission with bounded SDK I/O, not a hard wall-clock timeout or guaranteed provider-side cancellation**. Redis, retrieval, database operations, a provider already processing a request, and failure cleanup can exceed the window. The SDK timeout is not a total run timer. Do not use an orphan worker thread to claim a timeout while requests continue. Total database transaction limits, embedding/reranker timeouts and Redis/socket waits still need separate bounds. Before activation, use isolated staging to check slow primary and fallback responses, delayed DB/Redis, and that pre-attempt versus post-attempt accounting stays conservative. Durable partial steps and stale-run recovery are separate work.

## Evaluation and CI gate

The golden fixture is `backend/evaluation/agent_harness_golden.json`. CI runs the guardrail and golden tests as a dedicated step before the full backend test suite. The API regression tests additionally exercise a deterministic grounded answer, citation presence, step limits, owner-only trace access and fail-closed disabled mode. Frontend static contract tests check the opt-in Knowledge toggle, BFF origin/session checks and trace viewer boundary.

These first CI metrics are deterministic regression gates (citation presence, abstention, guardrail rejection, step completeness and tenant isolation). RAGAS LLM-judge metrics such as faithfulness, answer relevancy and context precision/recall are not enabled in CI yet: they need a separately budgeted judge provider and calibrated reference contexts. They must not silently introduce paid model calls into every pull request.

## Not included

Multi-agent orchestration, autonomous browser/web tools, arbitrary function calling, automatic prompt optimisation, fine-tuning, user-facing approval workflows and production enablement are outside this first branch.


## Integrated experimental controls

- `AGENT_STRICT_GENERATION_BUDGET_ENABLED` shares a conservative generation allowance across primary and fallback attempts and disables SDK retries even with no deadline. Provider billing is not a contractual hard cap; retrieval-side LLM or embedding costs are outside this allowance.
- `AGENT_MULTI_QUERY_FUSION_ENABLED` uses cross-query reciprocal rank fusion. Default off: the synthetic replay showed mixed evidence-coverage results. See [evaluation](../backend/evaluation/AGENT_EVIDENCE_REPLAY.md).
- Deadline, budget, fusion, and OCR recovery remain independent opt-ins. Keep production flags unchanged until real synthetic canary acceptance and manual grounding review. No new tool permissions or cross-account access.


### Experimental adaptive evidence revision

The existing fixed Harness remains the default. In an isolated allowlisted canary, AGENT_ADAPTIVE_RESEARCH_ENABLED=true requires AGENT_STRICT_GENERATION_BUDGET_ENABLED=true, RAG_GROUNDING_VERIFIER_ENABLED=true and a finite AGENT_RUN_DEADLINE_SECONDS. Existing max steps defaults to 7; 8 is available for three retrievals plus one additional synthesis stage. No token, retrieval or daily budget increase is implied. On an initial safe refusal, the shared rank-coverage algorithm may change which already retrieved chunks are packed. Retry once only if the revised context includes a previously unpacked source with different normalized content. The revised answer must pass the existing citation and grounding gates and cite at least one newly packed source; otherwise retain the original safe refusal. Both rounds share the same provider allowance and usage meter. Provider failures and deadlines remain fail-closed. The trace reports the revision outcome and counts, not hidden reasoning or additional raw evidence. This is bounded synchronous reasoning, not persistent background execution. Actual model quality and isolated end-to-end acceptance are still required before enabling it.


### Durable task checkpoints (staging only)

Existing AgentRun control records now support owner-authenticated create, inspect, advance and cancel APIs at /agent-harness/tasks. AGENT_DURABLE_TASKS_ENABLED defaults false and is explicitly blocked in production. The immutable explicit document ID scope is checked at admission and before execution; no all-future-documents scope. A client UUID idempotency key is namespaced by owner and cannot be reused for different input. First advance stores a deterministic plan; second advance commits a one-time execution claim and child run ID before calling the existing adaptive Harness. The child uses the same strict budget, verifier and deadline. Terminal child results can be reconciled after a disconnected request or restart without another model call. Ambiguous running claims are never automatically replayed, and running cancellation is not promised. Queued/planned cancellation is durable. Parent control rows cost zero; only the child carries actual usage and answer. Existing owner-only trace endpoint can read the child. No new DB table, global queue login, background thread, paid call or production change. Current APIs are owner-driven and synchronous during execution; automatic worker dispatch, incremental retrieval/verification checkpoints, bounded recovery of ambiguous provider attempts, frontend and production RLS integration still require independent validation.

Advance requires an explicit expected_status (queued = plan, planned = execute, running = reconcile). A retransmission with an old expected stage returns the current status without advancing or dispatching a model call. This prevents a retried planning request from accidentally starting execution.

Queued task execution profiles freeze the configured model identifier, retrieval/step/token limits, deadline, daily cap and pricing at admission; changed settings require a fresh task. Only development/test/staging environments are eligible. No credentials are persisted in the profile. Real PostgreSQL regression exercises the actual existing Harness with a synthetic provider and budget adapter, checking owner-only child trace and single reservation.


### Shared automatic reasoning admission — 2026-12-16

Consolidate the existing #289 Converse implementation (exact head 519653d4444593c03bf32aa625679d27531815fc) into #291 (predecessor bc758846fca97124a5c7a429ddb0d3e111996a4c), retaining both parents and all prior privacy/knowledge-gap/official-source changes. Tree comparison with common main 82c9e786da0b06c417ccaeccaeba6ca87fcdac41 found no conflicting blobs; no PR merged into main and no production release. Shared reasoning_policy keeps existing quality-model classification and detects multiple goal families or explicit depth without a classifier model call. AGENT_AUTO_REASONING_ENABLED defaults false, restricted to development/test/staging and existing allowlisted immutable user IDs. Converse uses the existing approved public web router first; only previously selected Auto search/compare can become bounded Deep, no new disclosure, no forced-mode or officeholder override. JSON and SSE use the same promotion and never call the selector twice. Ordinary offline chat retains existing quality-model routing. Knowledge automatically selects the existing adaptive, strictly metered, deadline-bound verifier-enabled Harness only for standalone first turns with an explicit owner-validated document scope; followups retain history-aware RAG. No private query sent to public web, no new provider or tool permission, no autonomous paid background action, no new budget. Task controller remains separate owner-driven checkpoint API: automatic multi-hour dispatch, per-stage resume, cancellation of in-flight provider attempts, frontend task viewer and actual isolated provider quality gates are not yet proven. All exact-head tests and independent review required; production off.

Authenticated API integration tests exercise automatic public Deep in JSON and SSE with synthetic provider transport, persisted cited output, and actual Knowledge adaptive Harness with real database/retrieval, synthetic generation/verifier and shared budget adapter. Cross-owner document and conversation access must fail before provider use. These are isolated API E2E tests, not actual external model/provider or production deployment acceptance.

### Durable continuation authorization (non-production canary)

A newly created task freezes the authenticated account epoch and an explicit 60–21600 second execution window (default six hours). Creation and advance take the user lock before the task lock and compare the request's authenticated epoch with the current account epoch. Before planning or claiming a provider stage, require active/verified owner, unchanged epoch, unchanged execution profile, owned explicit document scope and enough remaining window for the entire configured run deadline. Old records without the authorization fields cannot start new execution; already running records may reconcile committed results only. Revocation or expiry before a claim terminates the task without a new provider call. Revocation after claim cannot guarantee interruption of an already dispatched call. No stored bearer token or new database identity.

POST /agent-harness/tasks/{id}/run is an authenticated rate-limited bounded driver: automatically advance queued to planned then claim one existing Harness execution; an existing running task only reconciles. Repeated/concurrent requests use the same durable child and cannot replay an ambiguous provider attempt. This is an HTTP request, not a server-side background scheduler. The execution window is an authorization lifetime, NOT a six-hour model timeout. Tests simulate a three-hour interruption by aging the persisted control record and resume via the real authenticated API with a synthetic provider, plus stale epoch and expiry checks. No real three-hour soak or paid model run is claimed.

Remaining architecture gate for genuine autonomous multi-hour research: independently review a scoped worker identity and RLS-safe claim mechanism before implementing unattended dispatch. Use bounded, durable multi-stage subtask state, aggregate task-wide token/cost/deadline quotas across midnight, explicit immutable evidence scope or version checks, revocation rechecks before each new tool call, fenced leases for deterministic read-only work, and no replay of ambiguous billable calls. Verify crash/restart, cancellation, concurrent workers, tenant isolation, budget settlement, real elapsed multi-hour soak, model quality, and deployment rollback before activation. Do not introduce a privileged global queue, owner bypass, persisted user JWT, automatic provider replay, or production enablement while RLS and release gates remain blocked.

### Independent review remediation: durable generation authorization

Claude's owner-relayed REQUEST CHANGES for 8eb4a96 is correct for the multi-hour objective; no unattended worker exists. This increment adds an optional generation-only USD ceiling to the task request. Omission authorizes exactly one existing configured Harness reservation; a larger explicit cap still authorizes only one child. Before dispatch, under the task lock, durably debit the full worst-case configured generation reservation and commit it with the deterministic child claim. A missing/corrupt ledger or insufficient authorization fails closed. The child independently checks the ceiling before Redis reservation. The task ledger is not a daily Redis key and is never reset at midnight; no automatic refund even on failure/ambiguity. Daily reservation/settlement and existing verifier remain mandatory. This is conservative authorization accounting, not actual invoiced spend, and does not cover embeddings or unreported provider attempts. Parent cost remains zero to avoid double-counting; the child owns measured usage. Older unclaimed records without the ledger cannot dispatch. No new background worker, paid call, production flag, schema migration or cross-tenant privilege. Tests use synthetic providers and failure injection; real task graph, stage-wide cumulative tokens and costs, scoped worker identity, cancellation between provider calls, and actual multi-hour soak still require implementation/review. RLS PR #306 remains a prerequisite for unattended tenant execution.

### Conditional two-stage research graph (owner-driven canary)

New explicit max_research_stages=2 requires an explicit generation ceiling covering two worst-case child reservations and top_k>6. Default remains one stage. Persist two dependent nodes, unique deterministic child IDs, distinct replanned/recovery_running states, cumulative nonrefundable generation authorization and status checkpoints. The recovery node is eligible only when the first child durably reports a passed guardrail, no generation attempt, zero tokens, no-generation cost basis and refusal. It widens per-query retrieval depth within the originally authorized top_k and uses rank coverage, preserving original question, document IDs, roles, verifier, daily budget, and deadline. No model/safety refusal, failed or ambiguous provider attempt is retried. Recheck epoch, ownership, deadline and execution profile for every new claim. Distinct states stop stale first-stage requests from dispatching recovery. A reconciler can observe another caller's progress without overwriting its newer claim. The owner-driven /run driver advances at most two stages; a missing running result is never replayed. Cancel before recovery blocks subsequent work. This is a fixed conditional DAG, not general model-generated planning or unattended worker. Tests exercise durable claims, two-child accounting, refusal/failed/completed routing and stale requests using synthetic child results; actual provider quality and elapsed soak remain unverified. Production is disabled pending signed worker tenant identity and RLS/release review.

### Explicit local continuation process

`python -m app.services.agent_task_worker TASK_UUID --port 8000 --window-seconds 21600` is a separate owner-authorized process for development/test only, using an existing access token supplied on secure stdin (never argv, logs, database, refresh or a persistent token file). The HTTP target is fixed to loopback, no redirects or proxies; all task claims go through existing authenticated, allowlisted endpoints and exact checkpoint states. A transport timeout, unexpected response, expired token, denied API, or no progress stops the process without replaying a potentially dispatched POST. It polls only claimed states for reconciliation, at a bounded cadence and lifetime. No task discovery, database access, global worker identity, service provisioning or paid calls are performed. Tests include a synthetic transport and real authenticated API/Harness with an injected empty initial retrieval followed by actual scoped retrieval and synthetic generation. It can continue independently of a browser on an explicitly running local process, but is NOT a deployed hosted worker, durable queue, automatic credential refresh, or proof of multi-hour elapsed execution. Do not pass real credentials to CI or launch against production. Real worker grants/leases, deployment, broader task DAG and quality evaluation remain gated by independent review and RLS.

### Scoped continuation grant (disabled by default)

A separate opt-in AGENT_TASK_WORKER_GRANTS_ENABLED gate permits owner-authenticated issuance of a short-lived, task-bound continuation grant in development/test/staging only. Domain-separated HMAC signing, distinct token type/audience, canonical task ID and account epoch; ordinary API access tokens and worker grants are not interchangeable. Grant metadata stores only the current random grant ID and expiry, never the bearer token. A new grant rotates the old one; owner DELETE revokes it. Worker endpoints expose only id/status and accept exactly the existing checkpoint transition, share the owner's RAG rate-limit bucket, bind the verified signed subject before tenant SQL, and recheck grant/epoch under user→task lock before dispatch, with deadline fit. A revoked grant cannot stop an already claimed provider attempt; reconciliation remains at-most-once. The local loopback worker supports --scoped-grant. No hosted queue/service, signing secret distribution, paid resource or production enablement. This application-layer grant is not the trusted PostgreSQL tenant assertion or production RLS proof; #306 must still pass and worker threat model must receive independent review before hosted deployment.

### Wall-clock checkpoint soak

Separate, bounded CI workflow runs a short preflight and a genuine 7200-second checkpoint persistence test on disposable PostgreSQL and Redis. PR execution is restricted to same-repository changes to the soak implementation in the exact head commit, or explicit manual dispatch; unrelated commits do not repeatedly consume two hours of runner time. Uses only synthetic generation, no provider keys, external research traffic, Render or production data. Fresh DB sessions per API call, a task-scoped grant retained in memory, repeated read-only checkpoint observations, real Redis rate/budget accounting, first-stage refusal without generation, two-hour pause, resumed second-stage claim, duplicate execution denial and actual child/usage records. Completion requires the explicit elapsed marker and passing pytest; a running or skipped workflow is not a pass. This validates elapsed checkpoint recovery, not hours of continuous reasoning, a durable hosted queue, or production RLS. The actual hosted worker and deployment remain gated.

### Revocation during a durable child

The controller now binds each ready document ID to its checksum and update time at creation. A missing snapshot or changed document requires a new task. Inside the authenticated READ COMMITTED session the controller checks the active child, subject, account epoch, grant, scope and settings before retrieval, each guarded generation attempt and final publication. Revocation is cooperative. An already dispatched request can finish, and the check and external network request are separate operations. There is no replay or refund of ambiguous generation. The grant mutation transaction uses a PostgreSQL NO KEY UPDATE user lock compatible with the child foreign key. No new unattended execution or production permission is granted.

The historical two-hour checkpoint run 49748028810 on 5acb34a recorded 7200.007 seconds, 120 observations and two synthetic generations. It predates these changes.
