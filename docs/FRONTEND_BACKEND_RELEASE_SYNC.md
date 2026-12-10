# Frontend–backend release synchronization

Status: source candidate only. No production deployment is authorized by this document.

## Verified baseline (2026-12-11 JST)

- Vercel production frontend: READY at `1bcad47cdde569da3a3a48ff94de564532dcf761`.
- Render live backend: `d3069b68513205337a21bc4cc8beaff023a1597e`, deployment `dep-dcbc1cmk1f9s739uci5g`. Render auto-deploy is off and the historical deployment-linked release ref is unprotected.
- Full Git tree comparison, not historical commit count: the deployed backend tree has no path absent from main, but 48 shared blobs differ and 87 main paths are missing from the backend tree. That does not prove every change is semantically preserved. Review all differences before switching the deployment ref.
- #240's original 20-file patch is already represented in main: 17 exact blobs, plus remote artifact byte responses, remote/ephemeral durability gating and the LiveKit auth_epoch fixture. Main's remote HMAC adapter and stronger auth/session contracts must not be reverted. #239, #238, #231 and #58 remain separate historical reconciliation workstreams; do not close them solely from this audit.

## Target

One independently reviewed source SHA builds both frontend and backend. Keep Study Abroad, additive migrations, current refresh session rotation, private artifact adapter and all existing feature gates. Do not import the historical divergent branch wholesale or switch Render branch linkage before review.

The existing frontend readiness route now optionally publishes validated Vercel commit metadata and the exact backend commit returned by its configured upstream. Missing metadata leaves normal dependency readiness backward compatible, but never passes the synchronization gate. Only public 40-character Git identifiers are forwarded; no config, token, database information or arbitrary upstream payload is exposed.

## Read-only synchronization gate

After deploying both services from the intended commit in isolated staging, run:

```sh
python3 scripts/ops/release_sync_gate.py \
  --frontend-origin https://frontend-staging.example.com \
  --backend-origin https://backend-staging.example.com \
  --expected-sha "$REVIEWED_COMMIT_SHA"
```

The script checks the frontend commit, its actual routed backend commit and direct backend commit against the same independently reviewed SHA. It rejects redirects, non-ready responses, missing/invalid commit metadata, a cached frontend response and wrong backend service identity. Do not substitute a current branch lookup for the reviewed SHA. A successful result is point-in-time diagnostic evidence, not proof of provider-backed acceptance or production approval.

## Promotion prerequisites

1. Reconcile unique changes across existing candidate PRs with current main; retain additive migrations and current refresh session security.
2. Verify exact-head backend PG16/18, frontend, static and dependency security, Docker, ARM64, semantic-worker and operations CI.
3. Protect the deployment candidate's exact ref using the operator-managed ruleset; obtain independent approval. See [release acceptance](RELEASE_ACCEPTANCE.md).
4. Verify encrypted backup/restore, disposable database migration, tenant isolation, two-account auth/Knowledge/Study Abroad/AI Files acceptance and provider readiness. Keep nonaccepted flags off.
5. With explicit approved rollout, deploy the pinned backend commit first after backward-compatible migration rehearsal, then the same frontend commit; verify public release identity and authenticated smoke. Retain known-good frontend/backend revisions and a data-preserving rollback procedure. Do not auto-restore or downgrade a live database.

A green sync gate alone does not make paid production launch safe.
