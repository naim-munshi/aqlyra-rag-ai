# Security, tenancy, and durable-storage release plan

**Reconciled 2026-12-10.** This is a cross-workstream operator checklist, not production authorization. The earlier November snapshot is historical. Use the live exact SHA and provider evidence at every decision.

## Release evidence and ownership

- Main source merges #298 (exact-SHA release gate), #207 (staged tenant RLS with PostgreSQL 16/18 CI) and #82 (private artifact adapter) are not production approval. The current main audit found the existing active 11-context default-branch ruleset, with zero required approving reviews and latest-push approval disabled. Independent production approval and release ruleset protection remain external operator gates.
- The deployed Render branch `release/core-without-study-abroad-20261027` remains a separate, diverged deployment-linked ref. Do not rename, wholesale merge or deploy it as part of source cleanup. Verify its exact branch, head, protection and deployed SHA separately.
- [GitHub ruleset setup](GITHUB_RULESET.md), [release acceptance](RELEASE_ACCEPTANCE.md) and [staging](STAGING.md) are canonical for protection and CI contexts. #213 reconciles release workflow coverage separately. Do not duplicate rules or change required checks to get a green badge.
- Record the independently reviewed commit, exact-head CI, approvals, provider acceptance, release owner and rollback evidence before promotion. Source merge is permitted after the source merge gates; production acceptance is a separate decision.

## Tenant isolation — production activation blocked

- [Staged tenant RLS plan](SECURITY_TENANT_RLS_ROLLOUT_2026-11-16.md) is canonical. #207 implements 20 user-owned table policies and disposable PG16/18 acceptance; this does not alter production Neon. The 2026-12-10 read-only audit found 24 public tables, zero RLS-enabled, and a `neondb_owner` login with BYPASSRLS. The staged setting rejects production activation.
- Provision least-privilege runtime/auth/admin/worker roles, independent migration ownership, non-bypass connection credentials, and trusted transaction identity that cannot be spoofed with arbitrary SQL or a custom GUC. Do not expose administrative credentials to the tenant request path.
- Verify all user-owned relationships, including parent chunk integrity, tenant-owned agent usage, pool reuse/reset, auth/token tables, background indexing, voice, cleanup jobs, migrations and two-user HTTP/RAG isolation. Company-level tenancy is not yet implemented.
- Restore a verified backup in isolated infrastructure first. Do not enable RLS or FORCE RLS against the production owner connection, run staged SQL against live Neon, or remove the production guard without a reviewed replacement, provider acceptance and explicit rollout approval.

## Durable documents and generated artifacts

- Document uploads and generated artifacts are distinct ownership and storage contracts. The current main contains the private upload-intent/proxy and remote artifact implementations; neither source availability nor a configured setting proves production acceptance.
- Use [private artifact rollout](ARTIFACT_REMOTE_STORAGE_ROLLOUT.md) for the canonical HMAC-signed owner-scoped remote adapter. Keep default-off mode until the provider and two-account tests pass. Do not introduce a second direct-S3 adapter or silently switch from local artifact storage. Preserve legacy objects until migration, inventory and rollback are verified.
- Verify upload intent owner/key binding, byte size and checksum, transactional finalize, replay/idempotency, orphan reconciliation, private reads and expiration. Exercise failures, deletion/tombstone, restart persistence and restore against isolated synthetic accounts.
- Local production writes require verified durable volume configuration; temporary test mode is not durability evidence. Never enable flags merely to make a deployment appear ready.

## Multilingual RAG quality

- Keep retrieval changes within the existing evaluation workstreams. Use frozen, versioned EN/JA/BN gold evidence with cross-language and unanswerable cases; compare against a paired baseline.
- Report Recall@k, MRR/nDCG, citation/evidence precision, answer faithfulness, abstention, p50/p95 latency and cost; segment by query/source language, mixed language, document type and lexical/semantic fallback.
- Synthetic and offline tests are not proof of real-provider quality. Require reproducible evidence before enabling retriever or model changes by default.

## LiveKit and auth lifecycle acceptance

- Resolve exact target LiveKit project and deployment identity before worker deployment. Historical CLI-visible and backend-configured projects differed; re-verify current state without printing secrets. Never deploy to an unrelated project.
- Verify compatible API/BFF/worker revisions, refresh-session migration, old-cookie upgrade, concurrent refresh rotation and replay detection, logout/password reset, auth-epoch revocation, voice dispatch/join, bidirectional audio, transcript persistence, document scoping, reconnect, and cost/quota behavior.
- Keep production voice disabled until provider-backed end-to-end acceptance passes. Source CI is not live provider proof.

## Recovery and final promotion

1. Verify encrypted off-host DB, uploads and artifact backups, integrity, isolated restore and RPO/RTO. Preserve original data and recovery key custody.
2. Validate additive Alembic migration and old-session compatibility on a restored disposable database; exercise both PostgreSQL 16 and 18, separately confirm actual Neon provider acceptance.
3. Verify the exact release ref, strict checks, independent approval, compatible frontend/API/worker deployment identities, and staging smoke through real HTTPS and two independent accounts.
4. Record sanitized PASS/FAIL evidence, known blockers and rollback owner. Promote only the pinned reviewed commit after explicit release approval. Do not mutate production or delete objects as part of this checklist.

## Read-only catalog acceptance and identity boundary

Run `backend/security/rls/tenant_isolation_catalog_audit.sql` from the actual ordinary API login, before switching roles. It reports only catalog counts and fails the prerequisite boolean for bypass-capable or reachable privileged roles, ownership, missing/unenforced RLS, unclassified tables, sensitive-table access and unsafe grants. `production_approved` is deliberately always false. A green catalog is necessary, not sufficient: it cannot prove a policy expression is correct or that a request identity is trusted.

Proposed production architecture (not activated): isolate auth, tenant, admin, worker and migration credentials into separate connection factories and deployment privilege boundaries. Tenant SQL must not be able to acquire any other service role, own tables or edit identity state. Replace mutable custom-GUC identity with a reviewed, DB-verified short-lived signed assertion bound to the transaction, audience and tenant, whose signing capability is unavailable to tenant SQL; do not use a caller-supplied unsigned ID or a SECURITY DEFINER function that blindly trusts it. Restrict auth/worker operations to explicitly scoped interfaces and protect agent usage/budget writes from ordinary tenant DML. Validate adversarial context tampering, role reset, privilege inheritance, chunk-parent integrity and pooled connection reuse before rollout. The existing production guard stays intact.

## Trusted identity prototype (disposable PG16/18)

The prototype in `backend/security/rls/trusted_tenant_identity.sql` separates the API login, tenant group, no-login verifier, and placeholder auth/admin/worker roles. The verifier owns a private key table, validates a versioned HMAC assertion bound to tenant UUID, audience, authenticated login, full transaction ID, backend PID and a short expiry, and returns NULL on invalid identity. The mutable GUC is only transport, not authority. The synthetic test reuses the existing 20 policy definitions with only the identity expression changed, tests forged/expired/wrong-transaction assertions and role escape, and rolls back all DDL/data. The pure signing helper is not wired into requests and its key must never be exposed to tenant SQL. No actual production role grants, signer deployment, migrations, pool-reuse E2E or credential changes are authorized by this prototype. It is not production approval; production guard remains in force.

The prototype also narrows user-table column access (no password hash or provider subject reads, no auth-epoch/verification/active-state updates) and prohibits tenant DML on daily budget accounting. This intentionally requires a safe ORM user projection and service-owned metering before runtime wiring. No placeholder service role has broad grants.
