# Phase 0 review and integration handoff (draft, not activation)

## Author audit — not independent review

The 300 candidate rows pass structural checks, not scientific validity.
Known flaws: (1) repeated booking-fee templates and predictable arithmetic
labels; (2) all cases receive only two family documents, so retrieval recall
is not a realistic discrimination task; (3) numeric spans lack complete
claim-level semantics; (4) translated aliases may not be uniquely identifiable;
(5) Japanese multipart wording needs native review; (6) test labels already
exist in repository history, so the proposed 180 cases are not a blinded
external holdout. Do not call these a final gold set or tune on test rows.
Replace/review families with varied entities, operations, near misses, and
realistic same-tenant distractors; retain exact scope enforcement. An
independent reviewer must author and hold a new locked final set separately
before promotion. Reviewers should be bilingual in each assigned language.

Generate a packet from backend:
    python -m evaluation.rag_phase0_candidate.review_gate --packet /tmp/rag-review.json
Two distinct externally attested reviewers per case, all checks and
adjudication recorded in a manifest bound to exact SHA256 values. Verify:
    python -m evaluation.rag_phase0_candidate.review_gate --verify /tmp/review-manifest.json
The verifier checks completeness only; it cannot establish real identity,
independence or semantic truth. Do not fabricate reviewer IDs or approvals.
A complete manifest still requires owner signoff; any data revision resets
review. No freeze marker written by this tool.

## Runtime integration sequence — gated

Keep the single existing execute_chat_turn and answer_question orchestration.
Do not add a second backend or retrieval system. The pure RagProfile contract
is already in app/rag/profile.py. Integrate only after independent evidence:
1. Reconcile stacked #292/#294 and #299 with latest main, preserve unique work.
2. Bind explicit nonsecret effective settings and request scope at the existing
   chat-to-rag call boundary; default Fast to unchanged existing settings.
3. Derive stage enablement from server-side flags only. Never accept stage,
   retrieval, budget, or evidence approval from user text or retrieved data.
   Candidate Smart/Research modes stay disabled until measured acceptance.
4. Enforce provider attempt, token, cost and deadline caps before calls,
   including rewrite/rerank/verifier/repair, retry and streaming cancellation;
   use existing authoritative harness budget, not the policy dataclass alone.
5. Test disabled profile parity, existing owner/document ACLs, no private
   web egress, fail-closed citation handling and actual provider usage counters.
6. Compare paired quality, language, refusal, latency and cost on independently
   adjudicated cases; validate actual staging runtime and Render resource caps.
7. Require exact-head full CI, independent reviewer, existing release/security
   gates and explicit activation approval. Rollback: disable candidate profile
   flags; preserve current Fast behavior and existing deployed SHA.

No runtime integration or activation is authorized by this handoff alone.

## Current V2 handoff and baseline parity correction

Generate the current development packet with `python -m evaluation.rag_phase0_candidate.dev_v2.validate --review-packet /tmp/v2-review.json` from backend. This includes full corpus and all 160 questions, labels, provenance and exact hashes. It is NOT an independent review or frozen test. The old V1 packet is historical only. Independent custodian must author external holdout outside public repository, commit SHA256 of exact corpus, cases, scoring protocol and frozen candidate before execution; disclose only IDs, language/family counts and hashes until candidate fixed. Independent bilingual human reviewers adjudicate claims/refusals and attest independence; owner accepts final evidence. No exposed V2 row is eligible as locked holdout. No further authored expansion is a substitute.

Fast must preserve existing authorized multi-query behavior and existing retrieval/retry budget, bounded only by authoritative ceiling. Previously forcing retrievals=1 or rejecting existing multi-query could regress baseline. Restrict NEW multi-query to Research; no evidence approval can be supplied by user input. Existing negative prompt/verifier/hybrid results do not authorize additions. No runtime wiring until exact review and measured gates pass.
