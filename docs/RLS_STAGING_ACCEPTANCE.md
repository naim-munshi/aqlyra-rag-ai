# Tenant RLS: staging acceptance, not a launch claim

The [Harness staging proposal](https://github.com/naim-munshi/aqlyra-rag-ai/pull/263)
adds policies for Research Harness runs, steps and daily usage. The separate
historical `security/tenant-rls-20261116` branch supplies candidate policies for
17 other tables. Neither proposal activates RLS in the deployed application.

## Reproduce the Harness policy check

Start a **new, disposable** PostgreSQL/pgvector instance with an empty
`aqlyra_c1_test` database reachable only through loopback. Do not reuse a
production or staging URL, even if its database name ends in `_test`: the
backend test fixture drops and recreates schema objects before tests run.
Install the pinned dependencies in a fresh Python environment, then run:

```sh
cd backend
python -m pip install -r requirements.txt
TEST_DATABASE_URL=postgresql+psycopg://postgres:postgres@127.0.0.1:55479/aqlyra_c1_test \
  python -m pytest -o addopts='' -q \
    tests/test_staged_harness_tenant_policies.py \
    tests/test_agent_harness_api.py tests/test_auth.py
```

The policy test uses two synthetic owners, checks each can read only their
own runs, steps and usage, verifies owner-scoped usage upserts, and checks
that rolling back each tenant savepoint restores the no-identity state. It
rolls back all SQL it introduces. The separate API and auth tests exercise
application behavior; they do **not** prove the API is wired to an RLS role.

## Before any staging cutover

- Split the application request, account lifecycle, indexing, admin and
  migration database access into least-privilege roles. The current shared
  `SessionLocal` does not provide that separation. Require the web login
  to be non-owner with neither `BYPASSRLS` nor access to a privileged role.
- Review the historical policies and the Harness supplement together for
  the current schema. Classify refresh sessions, verification/reset codes
  and migration metadata separately rather than adding blanket policies.
  A transaction-local application setting only provides defense in depth;
  it is not a trusted identity boundary against arbitrary SQL.
- On disposable PostgreSQL 16 and 18, run two real synthetic sign-ins
  against the restricted API role. Verify each user's document upload and
  download, indexing, citation retrieval, history, memory and Harness
  counts; verify normal refresh/logout, account recovery, index-queue and
  admin workflows still work through their assigned roles. Confirm tenant
  state clears on connection reuse, commit and rollback.
- Require a recovery rehearsal and a data-preserving rollback plan that
  restores the previous app configuration. Do not paste or execute the
  staged policy SQL against a shared production database.

## Production proof inventory — 2026-12-11

Baseline main `82c9e786da0b06c417ccaeccaeba6ca87fcdac41`. Existing PG16/18 disposable tests green (Backend Tests run 48732470380). Read-only Neon production catalog: 24 public tables, 20 expected private, 0 enabled/forced/policies, 0 unclassified, two privileged reachable roles and 24 reachable owned tables for the connected audit login. Trusted verifier absent. The audit login has BYPASSRLS and public CREATE. No other client session was visible in the point-in-time activity check; actual deployed API login remains **unverified**, not inferred from the audit connection. Do not retrieve DATABASE_URL or secret values. Require an operator-run sanitized catalog report from the actual deployed connection (before SET ROLE), exact deployment SHA and explicit role attribution; no public diagnostic endpoint or assertion/key logging.

Layer 1: existing catalog audit extended in place with signed-verifier dependency and policy fingerprint inventory, reachable DDL/ownership/role privileges, views/definers and nonpublic data access. Candidate shape is not a semantic proof; fingerprints must be compared against a reviewed exact-definition manifest captured in disposable PG16/18 and provider clone. Until that manifest and actual API-login evidence are verified, reviewed_definition_match_proven and production_approved stay false. Single permissive-policy replacement regression demonstrates the old count-only check is insufficient. The structural checks are conservative and may reject otherwise valid objects; review rather than bypass. No policy or role DDL applied to Neon.

Layer 2: existing backup/restore scripts and disposable restore CI; missing production-shaped synthetic volume, actual role switch, p50/p95 baseline and timed rollback. Layer 3: reuse test_security_isolation_matrix.py, test_staged_tenant_rls.py, test_trusted_tenant_identity.py and test_tenant_rls_runtime_scope.py; missing restricted-login real HTTP/RAG, concurrent pool reuse, worker/service isolation, quota and deletion evidence. Layer 4: blocked; separate approval after layers 1–3 and backup/rollback proof. Layer 5: existing Backend Tests PG16/18 checks; missing reviewed production evidence publication, monthly read-only drift monitoring and exact production acceptance. No new parallel SQL or rollout document. Role separation and signed assertion runtime integration are staging-only next steps; preserve production configuration guard. All gates remain IN PROGRESS / NOT PROVEN.

The signed-identity fixture now checks catalog verifier dependency/fingerprints, restricted user security columns and service-owned metering, and rejects an injected `OR true` predicate before restoring the original policy within the disposable transaction. These are regression fixtures, not confirmed test results until the exact head CI passes. The trusted structural boolean also requires the original RLS/force/table/role checks; exact reviewed manifest remains a separate false gate.

PG16/18 first run on 536835e failed before the signed fixture could inspect catalog shape: `to_regprocedure` requires schema USAGE for the unswitched login. Resolve the exact verifier OID using pg_proc/pg_namespace instead, preserving the no-USAGE boundary. Regression checks the login has no direct schema USAGE before the audit. No privilege elevation or production change.

Staged signed transaction hook: existing connection.py after_begin hook and verified-JWT binding now support explicit default-off TENANT_RLS_SIGNED_ASSERTIONS with independent 32-byte hex SecretStr key. Production validation rejects it. Checks isolated login/role memberships/ownership, gets real xid/PID/DB timestamp, signs 90s transaction-bound assertion, sets LOCAL role/context and verifies DB result before tenant queries; nested savepoints revalidate without re-signing. No unsigned fallback, unscoped/admin SQL blocked in signed mode, no SQLAlchemy parameter logging in this mode. This is **not full API integration acceptance**: existing shared auth/admin/worker session paths and ORM projections/metering must be split and wired before staging login/upload/chat can pass. Key provisioning, actual service roles, read-only deployed-login proof and production-shaped clone remain unresolved. Do not enable on any deployed service. Existing staged unsigned mode retained for historical fixtures only. Added tests in existing runtime scope file; CI pending.

Existing trusted-identity test now reuses its canonical policy installer in an additional isolated CI-only, randomly named disposable PostgreSQL database. It creates a real restricted login with a random synthetic password, tests signed hook and restricted ORM user projection, sequential same-PID reuse after commit/rollback, prior-transaction assertion replay denial, and four concurrent A/B rounds with two pooled connections. The test drops only its own disposable database/roles; it refuses non-loopback or noncanonical CI test URLs and pre-existing Aqlyra roles. This is SQLAlchemy local pool acceptance, not Neon transaction-pool/provider acceptance. Auth/admin/worker/migration service credential separation, live API login evidence, full two-account HTTP/RAG, p95 performance and recovery remain pending; no production flags enabled. Exact-head CI required.

Disposable role-boundary rehearsal adds distinct NOINHERIT/NOBYPASSRLS auth/admin/worker/migration logins in the existing trusted identity SQL. Service roles remain deliberately grantless; real separate CI login tests verify own-role switching, no tenant-role/migration-role membership or unreviewed document/DDL privilege, and isolated migration ownership of test tables/schema. No service connection factory or route grants are enabled; production credential and service path separation is not proven. Existing catalog audit rejects tenant reachability to any of these roles. Fresh CI pending; no changes to deployed database.

Existing real-login rehearsal now seeds 40 synthetic documents and 1,000 chunks (two tenants; not a restored production backup), exercises actual document router and bearer-token dependency for own list/get and cross-account get/delete/forged tenant header denial, and records 30 warmed paired SQL samples per arm (owner-filtered baseline vs signed runtime including transaction setup). CI emits p50/p95 and >20% regression flag; do not interpret this as provider performance acceptance. Existing migration login rehearses transactional NO FORCE change followed by rollback without committing any relaxation, verifies force count, policy/verifier fingerprints, both tenant queries and unchanged row counts, and records elapsed seconds against <15 min target. This is transactional DDL rollback only, not production deployment/config rollback or backup restoration. Exact-head CI and observed evidence pending. Auth/admin/worker service grants and pools, real login lifecycle/RAG and provider clone restore remain separate blockers. No cloud clone created or production data copied.

### Local latency optimization — 2026-12-11

Exact predecessor 80361e7: 10/10 workflow success; PG16 1,646 passed, 1 skipped. PG18 job 149927220527 emitted baseline p50/p95 0.639/0.706 ms, signed p50/p95 2.221/2.582 ms, +265.72% p95 (FAIL >20%), transactional rollback 0.037 s. Staged optimization: wrap the existing signed verifier substitution in an uncorrelated scalar SELECT to permit statement InitPlans (no cross-statement caching); combine the per-transaction privilege check and signing coordinates query, preserving role switch, local assertion installation and explicit verifier check. Add prepared-statement A/B/A regression to ensure identity is reevaluated on execution, and retain replay, forgery, pooling, HTTP and rollback checks. Same 40-doc/1000-chunk, 30-sample end-to-end benchmark and 20% threshold; add phase diagnostics without excluding setup from gate. Candidate needs fresh exact-head PG16/18 evidence; no promise that local p95 meets target, no production changes or rollout. Policy fingerprints differ intentionally; reviewed manifest remains pending.

### Staged auth boundary and round-trip reduction

Predecessor fb33b6d: exact 10/10 CI, PG16/18 pass; local p95 baseline 0.808 ms vs signed 2.906 ms (+259.65%, FAIL), setup p95 1.535 ms and statement p95 1.166 ms; transactional rollback 0.045 s. New candidate combines LOCAL role and assertion assignment in one SQL statement, retaining real per-transaction privilege checks and a separate explicit verifier query (4→3 setup calls). No cached identity or weakened threshold. Adds dedicated optional secret auth URL and capped independent connection pool; verifies exact login, no extra role membership/ownership, SET LOCAL auth role, no fallback. Auth scope limited to existing-account login/refresh/logout: credential SELECT, auth_epoch/updated_at UPDATE, refresh SELECT/INSERT/consumed_at/revoked_at UPDATE only; no user DELETE/INSERT or password mutation, document or metering access. One explicit auth-only policy on users is catalog-classified only if unreachable to tenant and exact session_user predicate; still no reviewed manifest approval. Disposable real-login HTTP fixture now uses actual login/refresh/logout on separate DB credentials and verifies stale JWT denial and auth privilege boundary. Registration, email/Google/password recovery, admin/worker routes, provider clone and live login remain blocked. No production grants or changes. Fresh CI and measured benchmark required.


## Target production architecture and hard release gates — 2026-12-11

**Threat model:** hostile request parameters, stale/forged tokens, arbitrary SQL executed as the tenant login, pooled-session reuse, wrong-owner jobs, storage/citation/cache leaks, overprivileged service credentials, and schema/grant drift. RLS does not protect against a compromised signing service, privileged migration operator, provider administrator, or full API process compromise. Separate connection pools within one process are a database permission boundary, not process/secret isolation. Do not market it as protection against those threats.

| Boundary | Target least privilege | Evidence still required |
| --- | --- | --- |
| Tenant API | Verified JWT subject → transaction-bound HMAC assertion; exact login + explicit role only; ENABLE and FORCE on all 20; no owner, direct table grants, or arbitrary role membership; deny missing/expired assertions | Actual deployment login audit, independently reviewed exact definitions, all API/RAG/vector/citation/delete paths |
| Identity verifier | Dedicated NOLOGIN owner, fixed search path, no PUBLIC execute, protected key; no tenant key reads, no shared JWT key; expiry, transaction and backend binding | Reviewed function/dependency fingerprints, rotation/revocation procedure, provider pool tests |
| Authentication | Separate trusted auth pool (current login/refresh/logout tests); narrow credential and session privileges; registration/recovery/Google must use explicitly reviewed auth-only workflows, no document access | Complete auth lifecycle and separate process/secret isolation design; credential compromise blast radius and audit |
| Admin | Verified admin identity and separate read-only aggregate interface; never RESET ROLE to owner, raw private text, file keys or secrets | Separate admin credential, aggregate-only views/functions reviewed, denied normal tokens and audit |
| Worker/indexing/metering | Independent job credential, verified owner from server queue, per-job tenant scope; quota writes only through bounded atomic service operation; no blanket BYPASSRLS | Wrong-owner job, forged quota, retry/idempotency and worker pool tests |
| Migration | Offline explicit DDL role; no membership from application roles; backup/restore and changeset review | Actual provider role compatibility, migrations and timed deployment rollback |
| Storage/retrieval/cache | Owner-scoped keys, HMAC/signed access and safe expiry; filter vector/citation/history/export/share paths and cache keys; deletion cascade and retention | Two-account synthetic marker matrix including worker, share, guest, logs/errors and backup lifecycle |

**Relationship integrity review:** audit all cross-owner foreign keys as well as SELECT predicates. In particular document_chunks.parent_chunk_id is a self-reference; a plain foreign key checks existence, not tenant/document equality. Plan a reviewed same-document composite foreign key (including existing-row validation and index/constraint compatibility) rather than a self-recursive RLS policy or blanket definer bypass. Not implemented by this candidate. Test cross-owner links and cascades before activation.

**Release sequence (non-negotiable):** 1) exact SHA PG16/18 full regression and independently reviewed catalog/role definition manifest, actual unswitched deployed login evidence; 2) production-shaped disposable provider clone with synthetic A/B accounts and real pooling, backup restore and all service paths; 3) original p95 <=20% regression gate on comparable predeclared workload, report absolute and relative timing and all setup overhead (local 88f3724 was 0.830→2.835 ms, +241.57%, FAIL, rollback 0.048 s; 10/10 CI, 1646 tests passed/1 skipped); 4) owner-approved maintenance/cutover, immutable backup and rehearsed <15min full deployment/config rollback; 5) live synthetic smoke and 24h monitoring, abort immediately on cross-owner evidence, unexpected role/definition, errors or failed recovery. Rollback must not silently re-enable unsafe owner access to private workloads: fail closed/read-only maintenance until a reviewed compatible version is available. Existing production guard stays enabled until every gate is evidenced and owner approves exact release. No real user records, credentials or assertion values in reports.

Current candidate tightens runtime reachable-role allowlist (unknown predefined/custom roles denied), confirms no-inherit and explicit SET-capable tenant role, and adds catalog checks for direct unswitched table grants and non-allowlisted user-column grants. Existing disposable fixture deliberately injects/removes pg_read_all_data membership and extra column grants; verifies runtime/catalog rejection and prints candidate policy/verifier hashes from the actual synthetic login. These hashes are not a reviewed manifest, so production_approved and reviewed_definition_match_proven stay false. Fresh exact-head CI required. No production change.


## Public enterprise security research and additional RAG boundary — 2026-12-11

References reviewed (public controls, not claims about proprietary internal architectures):
- OpenAI security/privacy and business data: https://openai.com/security-and-privacy/ and https://openai.com/business-data/ — encryption, granular access, auditability, lifecycle controls.
- Anthropic agent containment and enterprise controls: https://www.anthropic.com/research/how-we-contain-claude and https://www.anthropic.com/transparency/voluntary-commitments — sandbox, constrained tool permissions, defense in depth, administrative access controls.
- Google BeyondProd: https://docs.cloud.google.com/docs/security/beyondprod — authenticated workload identity, compartmentalization, code provenance.
- AWS PostgreSQL multi-tenant guidance: https://docs.aws.amazon.com/prescriptive-guidance/latest/saas-multitenant-managed-postgresql/ — pooled RLS and separate isolation concerns.
- OWASP RAG and multi-tenant guidance: https://cheatsheetseries.owasp.org/cheatsheets/RAG_Security_Cheat_Sheet.html and https://cheatsheetseries.owasp.org/cheatsheets/Multi_Tenant_Security_Cheat_Sheet.html — authorization before retrieval/model, context and cache separation, poisoning defense, tenant-aware jobs/storage/deletion.

Adopt existing shared-schema RLS for the current resource envelope; never confuse this with isolated processes or enterprise certification. Design layers and acceptance: (1) identity/token lifecycle and separate service credentials, (2) RLS and ownership constraints, (3) storage and export authorization, (4) provenance/hash verification and tenant-aware vector retrieval before LLM, (5) untrusted retrieved/web text treated as data, tool sandbox and server-side allowlists; sensitive writes require approval, (6) tenant-scoped cache, queues, quota and deletion/retention, (7) encrypted transport/storage and restricted secrets, (8) sanitized audit evidence, dependency/build provenance, independent review and incident/restore drills. Reuse current PRs and existing test suites; do not create parallel architectures. No paid infrastructure assumed.

Implemented in existing disposable SQL/fixture: same-document composite parent-chunk FK with validated existing rows and parent-only ON DELETE SET NULL, preserving the original single FK for compatibility pending reviewed Alembic migration. Catalog checks exact constrained columns, referent, validation and delete behavior; no production migration yet. Seed 40 identical synthetic 384D vectors across two tenants, deliberately query without application owner predicate, verify only own markers/IDs and foreign vector denial; same-document link succeeds, cross-document and cross-tenant links fail, parent deletion clears reference and rollback restores data. This is database-level vector evidence, not full RAG output, approximate-index side-channel, prompt-injection or sandbox proof. Fresh exact-head CI required.

Predecessor 28994c1 PG18 passed; local p95 1.320→3.857 ms (+192.20%, FAIL), rollback 0.045s. Absolute latency worsened versus earlier run; relative change alone is not an optimization claim. Keep original 20% gate; provider clone, full service integration, reviewed manifest and all production gates remain blocked. No production writes/deployment or paid calls.

### Actual retrieval service boundary

Predecessor df7710f PG18 passed database vector and same-document parent relationship tests; p95 0.818→2.803 ms (+242.67%, FAIL), DDL rollback .039s. Candidate adds signed-mode service-level subject equality guard before embedding provider initialization/calls in both existing dense retrieval entrypoints. Tests actual search and explicit chunk scoring with synthetic vectors, foreign document/ID filters, wrong subject and unbound session denial before external provider, and cross-owner HTTP file content denial/no redirect. This is dense retrieval and document API evidence, not all hybrid/chat/worker/model/tool paths. Existing unsigned/default production behavior unchanged. Exact-head CI required. No production deployment while original latency, full service integration, provider clone, reviewed manifest and recovery gates remain unmet.

### Isolate mandatory DDL acceptance from asynchronous application tests

Exact head 30dda0e: PG18 passed signed retrieval and foreign content tests; local p95 0.787→2.782 ms (+253.49%, FAIL), rollback 0.046s. PG16 failed 1 test (1645 passed, 1 skipped) with PostgreSQL deadlock during CREATE POLICY on documents in test_catalog_acceptance_requires_real_non_bypass_login_and_no_extra_policies: AccessExclusiveLock vs a concurrent transaction ShareLock. The blocked peer's exact identity was not established from the CI log. Existing app tests can start background indexing workers on the shared database, making late transactional DDL unsafe. Candidate moves all five existing RLS acceptance files to a separate required pytest process BEFORE app test processes in PG16, excludes exactly those files from the remaining suite to prevent duplication, and includes historical Harness RLS in PG18. No skipped security assertions, retry-until-green, test removal, runtime production changes or bypass. Both steps must succeed; fresh exact-head evidence required. Full service integration, independent manifest, actual API login, provider clone/restore and performance gate remain blocked.

### P0: separate password recovery credentials — 2026-12-11

Predecessor 7dbe489 exact 10/10 workflows, PG16 and PG18 success; PG16 local p95 1.119→3.150ms (+181.50%), PG18 0.825→2.608ms (+216.12%); both >20% FAIL. New candidate separates password reset from login pool with explicit recovery login/runtime, optional secret URL, capped one-connection pool, exact role and SET membership verification, no mixed tenant/auth scope, no fallback. Recovery reads only id/email/active/verified/epoch, writes password/epoch/timestamp, manages its own OTP table; no existing hash read, Google subject, refresh families or private documents. Auth refresh and recovery challenge tables now ENABLE+FORCE with explicit session-login policies; catalog verifies two policies and forced flags without changing 20 tenant-table count. Tests real reset request/OTP delivery stub, cross-account rejection, single use, stale access denial, old/new password and unaffected other account. No external email or paid calls. A compromised recovery credential could still directly reset accounts, so process/secret separation and bounded DB recovery interface remain required for strong production threat model; registration/email verification/Google/admin/worker/quota are not complete. Fresh exact-head CI required; no production mutations. No change to latency gate.

### Recovery permission regression correction

Exact d89497e PG16 job 150000415144 and PG18 job 150000415387 both fail at password_reset_service.issue_password_reset after db.commit(): reading user.email expires/reloads the full ORM User, including deliberately prohibited hashed_password and google_subject. Capture the authorized recipient before commit; do not grant additional SELECT or disable expiration globally. Extend existing real-login test with old refresh token rejection, actual forbidden SQL and swapped service credentials; test conflicting scopes and misconfigured recovery URLs. Fresh exact-head PG16/18 required before proceeding with signup/email/Google integration. No production changes, privilege expansion or paid email sends. Remaining recovery credential direct mutation risk and all other rollout gates unchanged.

### P0: staged enrollment and mailbox proof separation

Predecessor 9d1fdae exact 10/10 workflows, PG16/18 recovery tests pass. Local p95 PG16 1.094→3.187ms (+191.32%), PG18 0.856→2.811ms (+228.39%), both FAIL. Candidate adds enrollment-only login/pool and distinct SELECT/INSERT/UPDATE policies: only pending unlinked active accounts can be inserted/updated, no verified account mutation or user DELETE; no document/recovery/refresh access. Enrollment must require email verification in signed staging; verification/claim issues refresh via separate auth pool, not enrollment grants. Email failure keeps an unverified record recoverable through existing resend and mailbox proof rather than granting cascading user DELETE. OTP table now ENABLE+FORCE, catalog validates three account challenge tables and exact enrollment policy candidates. Real synthetic HTTP register, pending login denial, wrong password proof, valid OTP and replay denial, new tenant empty documents, refresh, failed delivery/resend/claim and actual SQL permission checks added. Full user SELECT is still required by current ORM enrollment/password proof (including verified-account hashes); a narrower trusted credential interface and separate processes remain required. Compromised enrollment credentials can activate pending accounts directly, so application OTP verification alone is not a complete service compromise boundary. Google, admin, worker/quota, provider restore/latency, independent manifest and deployment login remain unresolved. No production changes or paid email/model calls; fresh exact-head CI required.
