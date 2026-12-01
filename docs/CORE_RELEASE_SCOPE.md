> **Current owner directive — 2026-12-01:** Study Abroad is retained and must remain enabled in this release. This directive supersedes the historical Core-only exclusion plan below. Keep its API routers, models, DDL migrations, services, frontend route/UI, tests, and tenant-isolation E2E coverage. Never drop or downgrade existing Study Abroad tables or data.

> The remaining sections are historical planning context from 2026-10-27 and must not be treated as current feature-scope instructions.

# Aqlyra release scope — Study Abroad retained (2026-12-01)

## Source control and scope

- **Core candidate:** `release/core-without-study-abroad-20261027`,
  created as a clean branch from the protected `main` release base.
- **Source of integration:** the verified code snapshot of Draft PR #35,
  commit `6458786dc1c79b549ebc0800f936fbc127d8e2f7`.
- **Excluded**: all Study Abroad API, models, business logic, schemas,
  tests, Next.js route and UI. The authenticated /study-abroad page and
  /api/v1/study-abroad APIs must respond 404 rather than being displayed or
  operating unexpectedly.
- Historical Alembic revisions `d4ec2f9b7860` and `0bd6703bf8a4` remain
  in the linear migration ancestry as **DDL-free compatibility placeholders**.
  Fresh Core databases therefore create no Study Abroad tables or columns.
  Existing databases that already applied the former feature migrations keep
  their historical tables and data unchanged; the Core release performs no
  Study Abroad create/drop/alter operations and never runs a destructive downgrade.
- **Included**: existing RAG document ingestion, indexing, embeddings,
  pgvector schema and hybrid retrieval; auth and revocation fixes; AI Files;
  Web Research; the Browser Agent in disabled/fail-closed production mode;
  all security and release-gate fixes.
- **No deletion or alteration of current production user data**, migrations,
  uploads, document schemas, embeddings or credentials.
- The original 2026-10-27 README was frozen for the initial candidate; it was later superseded by a 2026-10-31 production-beta README with explicitly bounded live verification. See [Production Status](PRODUCTION_STATUS_2026-10-31.md).

Study Abroad is preserved on its feature/integration branches for a later
separate review. Do not copy a mixed Study Abroad database migration into
this release or attempt to run `alembic downgrade` against real user data
to exclude that feature. If a *staging* database already applied the
deferred revision, use a fresh disposable staging database rather than
a destructive downgrade. Never delete live data to adjust scope.

## Merge controls

A user authorized merging the **core except Study Abroad**. Actual merge
must still satisfy the active GitHub `main` Ruleset: independent review,
the required 11 CI job checks on the exact head, no stale approvals, and
the release acceptance requirements in `docs/RELEASE_ACCEPTANCE.md`.
Do not bypass this Ruleset; do not merge the old mixed Draft PR #33/#35
by accident. Production deployment is separately gated.

## Phase sequence

1. An active `main` Ruleset exists and enforces required CI/deletion/force-push controls; independent approval is still blocked until the owner sets one required approval and latest-push approval.
2. Staging infrastructure: currently incomplete. Existing Railway
   `Aqlyra-Staging` has uncommitted backend + pgvector service drafts but
   no confirmed live deployment, private volumes, Redis or frontend.
   Select a host design and verify disposable, persistent, isolated
   staging before real acceptance.
3. Auth/session/privacy real E2E using at least two staging accounts.
4. LLM-backed semantic RAG grounding, citations and tenant-isolation
   acceptance.
5. AI Files exports and Office/PDF multilingual reviews, **excluding**
   Study Abroad.
6. Browser/renderer worker isolation (or Browser Agent remains disabled).
7. Off-host encrypted backup + tested restore, documented RPO/RTO.
8. Independent release review, gradual deploy, live smoke, alerts
   and rollback.

See `docs/GITHUB_RULESET.md` and Issue #34 for remaining evidence.
