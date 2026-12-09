# Aqlyra audit repair rollout

This change is not a production cutover. Keep Guest Chat and the new Public Web
Research Cloudflare option disabled until staging acceptance. Do not copy a
whole release branch over main: send reviewed patches to each service's actual
deployment branch and record the commit in the deployment evidence.

## Runtime

- Check app readiness from both the backend and public proxy after a warm start
  and an idle start. A platform response that is HTTP 200 but not Aqlyra
  readiness is unavailable, not ready. When configuring Render health check
  paths, distinguish process liveness from dependency readiness; validating
  downstream services on every platform liveness ping can trigger unnecessary
  restarts. Smoke-test the configured path before applying any restart.
- After backporting, verify indexing with an owned synthetic upload, not a batch
  reset of customer documents. Never infer a document source from metadata
  alone. Missing original files need an owner-provided copy. Embedding coverage
  must be measured over eligible indexed chunks; quarantined chunks are not an
  automatic re-embedding target.
- For Guest Chat, test the signed Vercel-to-Render path, the disabled state,
  429 behavior, and the provider-free failure paths on staging. Use a dedicated
  low-quota Groq credential and a staging-only shared signing secret.
  Enable neither flag in production until the spending, privacy and abuse
  controls are reviewed. The endpoint does not create accounts or persist guest
  messages, and does not implement legacy admin visitor telemetry.
- For public Web Research, run cited, unsupported, and throttled synthetic
  cases on staging. Do not broaden provider processing to additional private
  data as part of enabling this option.

## Database and recovery

- Do not enable RLS table-by-table against the current shared production
  database login or remove the managed owner role's privileges. First stage an
  explicit role split for app requests, auth, indexing/background tasks, admin,
  and backups. Review the staged RLS implementation against current schema,
  including Harness trace and budget records. Verify cross-account isolation,
  auth, refresh, writes, indexing and complete backups on a disposable Postgres
  environment. Gate the credential switch on a tested rollback.
- A same-project Neon snapshot or branch does not satisfy the independent
  recovery requirement. Follow
  [off-site recovery preparation](OFFSITE_NEON_RECOVERY_PREPARATION.md) with an
  approved private destination, offline decryption key, scoped credentials and
  a protected workflow environment. Restore into disposable targets and check
  database rows, access policies, object checksums and recovery time. Do not
  overwrite production as a test.
- Treat production branch protection and auto-deploy as separate changes.
  Check branch/plan eligibility and required-check availability before
  switching. Retain a reviewed production gate; do not enable broad
  auto-deploy just to remove a reported configuration drift.
