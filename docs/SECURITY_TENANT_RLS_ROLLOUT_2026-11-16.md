# Aqlyra tenant RLS — staged production rollout

Reconciled with current main on 2026-12-10. **Status: STAGED / NOT ACTIVE IN PRODUCTION.**

## Verified live baseline
- Neon PostgreSQL 18.7; pgvector 0.8.7.
- 24 public tables, 0 RLS enabled on the audited production branch (2026-12-10).
- The connected `neondb_owner` has `rolbypassrls=true`. Postgres bypasses all RLS policies for this role, even with `FORCE ROW LEVEL SECURITY`. Merely enabling RLS while remaining connected as this role DOES NOT protect tenant data.
- The current API uses `SessionLocal` for authenticated requests, unauthenticated account lifecycle and the global document indexing worker. Changing all queries to tenant-scoped policies without separation would break legitimate background work.
- Public-table privileges are not granted to PUBLIC, and owner-filtering tests exist, but neither substitutes for database-enforced tenant isolation.

## Staged changes

1. `backend/security/rls/tenant_runtime_policies.sql`: explicit no-login/no-BYPASSRLS runtime role; table-specific SELECT/DML grants; fail-closed `USING` plus `WITH CHECK` policies across 20 private parent/child tables. Token secrets and migration tables remain out of the restricted role.
2. `TENANT_RLS_ENABLED` defaults to **false**. When enabled only after the SQL is applied, the verified JWT subject is bound to the SQLAlchemy session before its first query. Each PostgreSQL transaction runs `SET LOCAL ROLE aqlyra_tenant_runtime` followed by a transaction-local `set_config('aqlyra.tenant_user_id', subject, true)`. Rollback/commit closes the tenant context, including with Neon transaction pooling.
3. Admin-role reset happens only after the existing immutable user-ID allowlist passes. Background indexing and unauthenticated authentication workflows remain owner-scoped.
4. The real PostgreSQL 16 CI acceptance (18 remains a separate acceptance gate) test runs SQL policies and synthetic two-tenant reads/writes in one transaction, then rolls everything back.

## Mandatory gates BEFORE production activation

- CI: all backend tests; two-user HTTP/RAG tests; cross-user document, chunk, memory, conversation, message, project, study-abroad and cloud upload operations; administrator user management and background indexing.
- Neon: take/verify a recoverable snapshot and test the SQL against a disposable Neon branch. Check all 20 policies, the role has `rolbypassrls=false`, and row counts/embedding coverage are unchanged.
- Use `SELECT current_user, current_setting('aqlyra.tenant_user_id', true)` from a scoped transaction to verify that the effective role is **not** `neondb_owner`. An owner-only test is NOT evidence RLS works.
- Any tenant session that starts SQL before the JWT subject is bound must fail closed and be fixed in code before enabling the feature.
- Verify a separate **non-BYPASSRLS login role and connection URL for ordinary application requests**. The original design switched roles inside a privileged owner connection; the staged runtime now rejects privileged logins and is transitional defense-in-depth, not a complete least-privilege production separation. Full protection requires that compromised application SQL cannot `RESET ROLE` to an owner with `BYPASSRLS`.
- **SQL/GUC spoofing limitation:** PostgreSQL custom session settings set by `set_config('aqlyra.tenant_user_id', ..., true)` are writable by SQL running as the same role. A SQL injection or any feature executing untrusted SQL can replace the tenant ID even if the login role has no `BYPASSRLS`. The current approach must **not** be advertised as a standalone database isolation boundary against arbitrary SQL execution. Before commercial multi-tenant activation, remove arbitrary-SQL capabilities and use a reviewed DB-side trusted-identity binding that untrusted queries cannot impersonate; test attempts to alter the context or reset the role.
- **Fail-closed runtime precondition:** With the feature enabled, tenant-bound transactions now reject privileged/BYPASSRLS login roles before setting `aqlyra.tenant_user_id`. This intentionally causes requests to fail if the current owner DB credentials are reused; do not enable the flag until separate least-privilege credentials and staging E2E are proven.
- Keep a privileged role only for explicitly authorized admin and indexing operations. Do not reveal it to users, browsers, or arbitrary agent SQL. Audit what queries are allowed through privileged paths.
- The setting is explicitly rejected in production. Future production activation requires a separate reviewed implementation of non-bypass auth/runtime/admin/worker role separation and provider acceptance. Never run raw policy SQL against live Neon simply because static tests pass.
- Rollback: disable the opt-in application setting; restore the previous backend deployment. Do not drop policies or roles without separately verifying active connections and a data-preserving rollback.

## Why this is not called completed

The existing Render API still connects through a privileged database role and requires a staged, provider-backed role/credential rotation to make Postgres RLS a security boundary. No changes to production credentials, RLS policy state, tenant data or account ownership have been made by this PR.

## Current-main reconciliation

Adds the three owner-scoped agent trace/usage tables, optional project/document link checks and document-unit consistency. Agent usage integrity must be protected from arbitrary SQL in the final architecture. Refresh/session token tables remain inaccessible to the tenant role. The self-referencing chunk-parent relationship requires a separate integrity constraint or reviewed trigger; a self-referencing RLS subquery would recurse. The staged policy is a defense-in-depth experiment, not production isolation. The runtime still requires explicit auth/admin/worker role separation, cross-user API acceptance, trusted identity binding, and pool reset testing before activation. Do not execute this file against live Neon. The staging feature is default-off and production configuration rejects enabling it.

The disposable acceptance fixture now populates both tenants across all 20 policy tables, including 384D synthetic vectors, tests missing identity and per-tenant visibility, denies token table reads and checks forged cross-tenant links. This is test coverage, not a passed CI claim until the exact-head run succeeds.

## PostgreSQL 18 acceptance job

The existing Backend Tests workflow retains its PostgreSQL 16 required check unchanged and adds a separate disposable PostgreSQL 18 staged tenant RLS acceptance job. It verifies the server major version, applies the existing Alembic migration chain, and executes the policy and session-scope tests. A green job is required before source merge of this workstream; it is not Neon provider acceptance or authorization to enable RLS in production.
