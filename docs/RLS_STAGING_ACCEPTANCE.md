# Tenant RLS: staging acceptance, not a launch claim

> **Superseding status (2026-12-25):** The historical procedure below predates the Neon-native identity implementation. The current candidate is on branch `security/neon-session-jwt-tenant-identity`. See [SECURITY_NEON_RLS_ROLLOUT.md](SECURITY_NEON_RLS_ROLLOUT.md) for the active architecture, role matrix, SQL ordering, environment contract and mandatory release gates. The old mutable-`aqlyra.tenant_user_id` GUC experiment is not the trusted identity path.

The new candidate adds an Ed25519 JWT verified by Neon `pg_session_jwt`, a direct-connection JWK startup option, a transaction-local restricted-role guard, and separate credentials for account lifecycle, admin, queue, quota and migration services. The 20 canonical tenant policies now reference `aqlyra_identity.current_tenant()` and use ENABLE plus FORCE ROW LEVEL SECURITY.

**No production database was changed.** The new SQL remains disposable acceptance SQL, Neon provider integration is opt-in, and production activation remains blocked by the settings validator. The candidate has not yet demonstrated the original PostgreSQL 16/18 p95 regression gate or independent review. Do not execute either SQL file against the live database.

---

## Historical Harness / pre-Neon acceptance notes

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
