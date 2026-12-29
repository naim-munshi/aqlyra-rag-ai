# Neon trusted tenant identity and least-privilege RLS rollout

**Status: implementation candidate; staging-only; not production-approved.**

This document describes branch `security/neon-session-jwt-tenant-identity`. It is not an instruction to run the SQL files against the live Aqlyra database. The bootstrap and policy SQL remain disposable acceptance scripts until an independently reviewed, data-preserving Alembic rollout and rollback are prepared.

## Architecture

Authenticated browser/API access tokens keep Aqlyra's existing issuer and algorithm. After FastAPI verifies a token, the database dependency binds its canonical UUID subject to a separate, short-lived Ed25519 JWT used only by Neon PostgreSQL.

The restricted API login is `aqlyra_api_login`. It is NOINHERIT, non-owner, non-superuser, non-CREATEROLE, non-CREATEDB and NOBYPASSRLS. It can SET only `aqlyra_tenant_runtime`. Before each top-level tenant transaction, the runtime guard checks the actual session login, current role, role membership, privileged flags and public-table ownership, then switches to the tenant role inside the transaction. No tenant authorization decision is read from an application-writable custom GUC.

The Ed25519 private seed stays in the backend secret store. The app derives a public-only Ed25519 JWK and supplies it as the direct PostgreSQL connection startup option `pg_session_jwt.jwk`. `auth.init()` loads the configured JWK into each physical PostgreSQL backend. Each transaction receives a new JWT with `sub`, `iat`, `exp`, and an integer, strictly increasing `jti`. RLS policies call `aqlyra_identity.current_tenant()`, which delegates to Neon `auth.user_id()`. The SQL helper is SECURITY INVOKER and its schema/function owner is a separate NOLOGIN role.

The API SQLAlchemy pool is client-side pooling over **direct, unpooled Neon endpoints**. A connection-checkin hook executes `RESET pg_session_jwt.jwt`. If that reset fails, the DBAPI connection is closed rather than returned for reuse. The direct-provider acceptance test uses one backend and verifies that a second checkout starts without the previous subject.

## Service credentials

Every URL below must be a separate login/secret on the same Neon branch and direct endpoint. Never put passwords or the Ed25519 private seed in SQL files or Git.

| Environment variable | Login | Authority |
|---|---|---|
| `DATABASE_URL` | `aqlyra_api_login` | Tenant-scoped application reads/writes after signed identity |
| `TENANT_RLS_AUTH_DATABASE_URL` | `aqlyra_auth_login` | Login and refresh-session lifecycle |
| `TENANT_RLS_RECOVERY_DATABASE_URL` | `aqlyra_recovery_login` | Password recovery only |
| `TENANT_RLS_ENROLLMENT_DATABASE_URL` | `aqlyra_enrollment_login` | Account enrollment and email verification |
| `TENANT_RLS_GOOGLE_DATABASE_URL` | `aqlyra_google_login` | Google identity lifecycle |
| `TENANT_RLS_ADMIN_DATABASE_URL` | `aqlyra_admin_login` | Aggregate-only admin reporting functions |
| `TENANT_RLS_WORKER_DATABASE_URL` | `aqlyra_worker_login` | Metadata-only queue claim/reclaim functions |
| `TENANT_RLS_QUOTA_DATABASE_URL` | `aqlyra_quota_login` | Idempotent usage-settlement function |
| `TENANT_RLS_MIGRATION_DATABASE_URL` | `aqlyra_migration_login` | Alembic; explicitly SET ROLE to `aqlyra_migration_owner` |

Service logins are NOINHERIT and receive SET permission only to their matching NOLOGIN runtime role. Admin metrics, worker queue operations and quota settlement are implemented as narrow, separately owned database functions. The queue login cannot read document contents: document processing returns to the tenant API identity path. The worker process therefore also needs the tenant API connection and the backend signing secret while it processes private document content.

The auth service can read password-verification fields across accounts for login; this is a deliberately privileged, isolated account-lifecycle service. The tenant API role cannot select password hashes or Google subject fields and cannot write metering rows. The quota login can only execute the usage-settlement interface.

The migration login is not a general owner or superuser. The bootstrap grants schema USAGE/CREATE to its NOLOGIN owner role and Alembic explicitly SET ROLEs to it. **That does not transfer ownership of existing tables, sequences, types or functions.** Existing-object ownership must be planned and validated on a disposable clone before migrations are run with this login. Do not work around missing ownership by granting CREATEROLE, BYPASSRLS, superuser or broad table privileges.

## Neon prerequisites

1. Create a new disposable Neon branch from the current schema. Do not use production data for the first pass.
2. Enable Neon Data API on that branch. Neon documentation says this automatically installs `pg_session_jwt`; do not manually run `CREATE EXTENSION`.
3. Use the direct branch endpoint, not its pooler endpoint. Neon rejects the `pg_session_jwt.jwk` startup option on pooled endpoints.
4. Generate a distinct random 32-byte Ed25519 private seed in the secret-management environment (for example `openssl rand -hex 32`). Store it only as `TENANT_RLS_NEON_JWT_PRIVATE_KEY_HEX`. Never store it in Git, SQL, logs or a browser environment variable.
5. Configure the direct API and eight dedicated service/migration URLs above. Verify each URL has its exact role login, the same database, same host, same port, and SSL required by the branch.

Neon currently documents PG16+ behavior and notes that this extension is not available on PostgreSQL 19. Keep the initial acceptance matrix to PostgreSQL 16 and 18 until Neon documents further support.

## Startup and migration safety latch

When `TENANT_RLS_NEON_JWT_ENABLED=true`, the container requires `DATABASE_MIGRATION_MODE=manual`. Startup probes PostgreSQL with the dedicated migration login and checks that `pgvector` already exists; it never attempts `CREATE EXTENSION` using the API login. Automatic Alembic migration is blocked until ownership of all existing tables, sequences, types and functions has been independently planned and transferred to the designated migration owner through a reviewed, data-preserving migration. Readiness may select only `public.alembic_version.version_num` via a direct, non-delegable column grant. Table-wide access, other columns, writes and grants to the tenant runtime fail the catalog audit. Manual migration remains operator-controlled.

In Neon RLS mode, the current legacy cloud-stage cleanup and startup Knowledge backfill/semantic recovery switches are deliberately skipped or rejected. They need a separate reviewed operator-role design before being re-enabled. Normal document queue indexing uses its metadata-only worker claim function, then processes data with a verified tenant JWT.

## Staging-only environment flags

Only after the disposable branch has the reviewed role bootstrap and policy SQL, configure:

- `TENANT_RLS_ENABLED=true`
- `TENANT_RLS_NEON_JWT_ENABLED=true`
- `TENANT_RLS_NEON_JWT_PRIVATE_KEY_HEX=<32-byte Ed25519 seed in hex>`
- `TENANT_RLS_NEON_JWT_TTL_SECONDS=180` (optional; allowed range 60–300)

The application settings validator rejects these RLS flags when `APP_ENV=production`. Do not remove that block as part of staging work.

## SQL and test sequence

The service function/table owners are separate NOLOGIN roles; the bootstrap executor owns the newly created service schemas, while only the reviewed functions/tables are transferred to their dedicated owners. This avoids requiring the bootstrap executor to SET ROLE to a new, otherwise isolated NOLOGIN role while still keeping all service login roles away from schema DDL.

The SQL scripts are **not idempotent migrations**. They use fixed role/function/table/policy names and include ownership and constraint changes. Run them only once in a fresh, disposable branch whose core Aqlyra tables already exist:

1. Review and execute `backend/security/rls/trusted_tenant_identity.sql` as the authorized disposable-branch operator. It creates the restricted roles, invoker identity functions and service interfaces.
2. Review and execute `backend/security/rls/tenant_runtime_policies.sql`. It installs the 20 tenant policies and applies ENABLE and FORCE ROW LEVEL SECURITY to all 20 private tables. The tenant `users` grant is limited to the response projection; `agent_daily_usage` is read-only for the tenant role.
3. Run the full Backend Tests workflow on PostgreSQL 16 and 18, including `test_staged_tenant_rls.py`, `test_trusted_tenant_identity.py`, `test_tenant_isolation_catalog_audit.py`, and `test_neon_tenant_jwt.py`.
4. For native-provider verification, set `TEST_NEON_SESSION_JWT_DATABASE_URL` to a **disposable direct branch endpoint** using `aqlyra_api_login`. The test verifies the runtime role guard, Neon signature acceptance, identity change, old-JTI replay rejection, and the connection-checkin reset on the same backend. Without this variable, the native Neon test is skipped; local GUC shims do not prove signature validation.
5. Validate all real API paths with two synthetic users: registration, login, refresh, logout, password recovery, Google sign-in, document upload/download/indexing, retrieval/citations, chat history, memory, Harness usage, admin aggregates, queue claim/reclaim, and quota settlement. Confirm cross-user reads/writes are denied.
6. Capture a sanitized read-only catalog report using the actual deployed API login (before any role switch). Compare exact policy/function/role fingerprints against an independently reviewed manifest.
7. Restore the disposable branch from its pre-test snapshot and verify the application can return to the old connection configuration without data loss.

## Performance and release gates

The existing end-to-end RLS performance gate remains unchanged: PostgreSQL 16 and 18, the original warmup/sample counts, complete transaction setup included, and no more than 20% p95 regression. The previous HMAC/session-assertion candidate failed this gate by a wide margin; it is not evidence for the Neon-native design. The new Neon path has not yet passed the original paired latency benchmark against a real Neon branch.

A green general CI run does not replace provider acceptance, the original latency benchmark, reviewed policy/function fingerprints, role-rotation/rollback evidence, a production-shaped backup/restore rehearsal, or an independent security review. All gates must pass on the exact commit proposed for production.

## Explicit non-goals for this branch

- No live Neon DDL, role creation, password changes, or private-key provisioning.
- No production environment flag changes or deployment.
- No merging until PG16/18 tests, actual disposable-Neon acceptance, p95 gate, migration ownership and rollback proof, and independent security review are all complete.

### Physical connection admission

With Neon JWT mode enabled, the API rejects a new database connection unless all
20 named tables have enabled and forced RLS, their tenant policies have both
expressions and depend on current_tenant(), and there is no competing permissive
PUBLIC or tenant policy. All three auth routines must belong to pg_session_jwt.
The old assertion rehearsal and local SQL shims cannot satisfy this provider gate.

This check runs when a physical connection opens. Drain the pool before any
policy migration and reopen only after the full policy fingerprint audit passes.
The connection check cannot detect every expression change or later DDL on
an already open connection. Keep the independent review and latency gates.
