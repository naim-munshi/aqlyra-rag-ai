> **Current owner directive — 2026-12-01:** Study Abroad is retained in this release. This supersedes historical statements below that describe Study Abroad as deferred or excluded. The candidate must include the Study Abroad API, models, schema migrations, frontend and regression/E2E coverage. Fresh-database migration tests must validate its tables/columns; upgrades must preserve existing cases and linked documents. Never run destructive downgrades or mutate production data as part of this code change.

> **Historical release gate:** This document began as a pre-production acceptance plan for the October 27 Core. The application has since reached a **partial production beta** on separate Vercel and Render release branches. Its tests and checks remain mandatory; do **not** read the original "production not live" statement as a current status report. For last-verified live evidence and outstanding gates, see [Production Status](PRODUCTION_STATUS_2026-10-31.md). The protected `main` branch must not be merged without owner approval.

# Aqlyra final release acceptance and operating handoff

**Repository:** `naim-munshi/aqlyra-rag-ai` only. This is the **full-stack**
application, not the separate `aqlyrax` Vercel portfolio demonstration.

**Source candidate:** `release/core-without-study-abroad-20261027`, integrated from the reviewed core and retained Study Abroad feature work. The branch name is historical: this branch is deployment-linked to the existing Render service, and the current release scope explicitly includes Study Abroad. Do not rename it without coordinating that service linkage. The reviewed core requires GitHub Ruleset approval and staging acceptance. Production is **not** live until all external
acceptance gates below are verified on the exact release commit.

## What the automated checks have established

The integration branch has a CI-backed baseline for Python/Postgres,
JavaScript/Next.js, high-severity Python SAST, audited dependency pins, an ARM64 Caddy -> Next.js ->
FastAPI -> Postgres/Redis smoke, fresh-volume Docker readiness,
owner-scoped RAG/auth, generated Office files, and browser-agent fail-closed behavior. Study Abroad remains included in the release and its feature contracts must pass on the exact candidate head. **Always verify the current head's checks**,
not the earlier passing SHA. A mocked LLM response is not proof of
provider-backed factual accuracy, and a disposable backup is not a
production off-host restore test.

## GitHub release gate (read-only, fail closed)

On a checkout of the intended release branch:

```bash
python3 -m unittest discover -s scripts/ops -p 'test_*.py' -v
python3 scripts/ops/release_gate.py --expected-sha "$REVIEWED_COMMIT_SHA" --json
# For another explicitly selected release candidate:
# python3 scripts/ops/release_gate.py --release-branch BRANCH_NAME --expected-sha "$REVIEWED_COMMIT_SHA" --json
```

The `--expected-sha` option is mandatory. Set `REVIEWED_COMMIT_SHA` to the full SHA you reviewed, not a new lookup of the
branch. The script checks the branch again before reporting success. This is
a point-in-time check; pin the same SHA in any subsequent deployment step.

The release script verifies that (1) `main` reports protected,
(2) an **active enforced default-branch ruleset** requires at least one
independent approval, approval of the latest reviewable push, stale-review
dismissal, resolved review conversations, no bypass actors, all 11 exact job
check contexts with strict head checks, and non-fast-forward/deletion
restrictions, (3) the exact release branch reports protected and has an active exact-ref ruleset with the same safeguards plus PostgreSQL 18 staged tenant RLS acceptance, frontend security and semantic worker checks, and (4) the latest attempts of all eight required workflows
passed against the **exact** current release branch HEAD. It does
not deploy or approve production, and always reports
`production_approved=false`.

Follow [the exact main-branch Ruleset setup](GITHUB_RULESET.md) first.
The production release gate deliberately requires independent approval and latest-push approval; current solo-developer source merge settings are not proof that these production requirements are met. Check the live rulesets independently before promotion. Do not weaken or silently modify them. Keep stale-review dismissal, review-thread resolution, all
required checks, deletion/force-push restrictions and the empty bypass list.
A green GitHub workflow named "Merge Gate" **does not** replace these controls.

## Production readiness: mandatory external checks

Record who tested, timestamp, release SHA, sanitized output, and
pass/fail for each gate in Issue #34 (never paste real credentials,
passport scans, raw user messages or medical records).

| Gate | Required proof |
| --- | --- |
| DNS/TLS/Caddy | Real HTTPS origin has valid TLS, security headers, and only reverse proxy exposed; backend, Redis and DB are not public |
| Environment | `APP_ENV=production`, real LLM and semantic embedding configured; no deterministic test providers, debug or weak secrets |
| Email identity | Two actual accounts: register/verify, reject pending-email credential replacement, SMTP retry/expiry, login/refresh behavior |
| Google sign-in | Actual authorized Google Client ID; verified audience/issuer/subject flow; refuse invalid credentials |
| JWT revocation | Copied token rejected after logout/reset; other user remains logged in |
| Private RAG | Real-file ingest/OCR/embedding, retrieval quality with cited answers; no cross-user documents in responses; unsupported claims refused |
| AI Files | Create and download actual DOCX/XLSX/PPTX/PDF/MD, enforce cross-account 404, delete/version, require fresh consent whenever source selection changes |
| Browser Agent | Remain production-disabled until separate OS/container isolation, egress firewall, durable approvals, prompt injection/SSRF review |
| Migrations | Rehearse `f18a3c42e917` on a **restored disposable database** with backed-up uploads, not a live wipe. Historical Study Abroad revisions `d4ec2f9b7860` and `0bd6703bf8a4` retain their original additive DDL. Fresh databases create the Study Abroad tables and fit columns; existing installations keep their records. Validate upgrades on a disposable restored database and never run destructive downgrades against user data. |
| Backups | Encrypt and test an off-host backup (Postgres + uploads + private artifacts) and record RPO/RTO/retention/restore owner |
| Language rendering | Inspect Japanese, Bangla, Arabic and mixed-script files on real Office/PDF clients; PDF glyph/shaping support may fail |
| Performance | Synthetic load, p95 latency, error/rate-limit behavior, memory/CPU quotas and provider spend |
| Monitoring and rollback | Verify alert delivery, health checks, log redaction, rollback build and incident ownership |

The Browser Agent and artifact renderer run under limited development
guardrails, **not a complete isolated worker sandbox**. Do not enable
untrusted public browser automation until network egress and worker
isolation are independently demonstrated. Review retention,
data deletion, backup encryption and external AI model provider terms
before collecting any new sensitive files.

## Non-destructive staging procedure

1. Create a **new staging host/project** dedicated to
   `aqlyra-rag-ai`, using a disposable database and isolated
   persistent volumes. Never attach your current Mac's production
   Docker volumes or a real user database.
2. Configure private secrets on the host or provider secrets manager;
   never commit or paste actual `.env.production` values.
3. Back up and verify uploads and the disposable database. Run the
   existing `scripts/ops/production-preflight.sh` using the host's
   private production-like env file; do not rely on the sample env.
4. Use the project's production Compose profile and Caddy DNS/TLS
   instructions in `docs/STAGING.md`, with public DB/API ports
   blocked, then run:
   ```bash
   python3 scripts/ops/staging_smoke.py --base-url https://YOUR_STAGING_DOMAIN
   ```
5. Test each gate above with two independently created accounts.
   Confirm no unauthorized data leaves the selected tenant. Record
   only sanitized outcomes in Issue #34.
6. On failure: halt the rollout, preserve logs (without PII), fix in the
   **existing workstream PR**, rerun exact-head CI and staging acceptance.
7. Only after evidence is complete should the owner approve merging
   the reviewed branch and scheduling a controlled production release.

## Known deferred product decisions

- No billing backend exists: no paid tier is advertised in the release
  candidate. The Help page is an informational page, not a support
  ticket system.
- Full interactive Office WYSIWYG editing, multi-language PDF shaping,
  unlimited artifact generation, true background job queues,
  source-specific visa guarantees and unrestricted browser automation
  are out of scope for the pre-production core.
- Study Abroad remains included in this release. Provider-backed admission/visa claims remain prohibited unless official evidence is cited and independently validated; feature readiness must pass owner-isolation and evidence-quality tests.
- `main` remains protected; a reviewed PR and verified staging evidence are required before merge or production rollout.

## Incident and rollback contacts

Owner must nominate a human for on-call response, alerts, database
backup and rollback. On suspected leakage or compromise, disable
public ingress, rotate exposed credentials, revoke sessions, preserve
forensic logs securely and recover only from independently verified
backups. No script in this repository should automatically wipe live
database/upload volumes or silently roll back migrations.

## December 9 reconciliation

#298 consolidates exact-SHA pinning, the release-rule verification portion of #213 and the semantic-worker release gate from #82. Require an exact, exclusion-free release ruleset instead of approximating GitHub glob matching. PostgreSQL 18 disposable acceptance was added by #207 and is required for release protection; real Neon staging acceptance remains separate. The gate never changes rulesets or authorizes deployment. The other #213 storage implementation and release-workflow coverage must be reviewed separately; this does not justify closing #213.
