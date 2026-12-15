# Aqlyra — off-host database + cloud-object recovery preparation

**Status reviewed: 4 December 2026 — implemented and unit-testable, NOT OPERATING.** This is still not an active off-site backup. The last recorded Neon snapshot-schedule attempt returned `HTTP 404 backup schedule creation is not enabled`; the last recorded manual snapshot was dated 28 October 2026, and its current retention was not re-verified in this review. Do not delete existing snapshots to free quota. The GitHub workflow and exporter are present, but no verified independent S3 export, `COMPLETE.json`, or isolated restore has been recorded.

## What the new export actually covers

1. PostgreSQL 18 custom-format `pg_dump` streamed through `age` encryption, with only ciphertext written to the ephemeral export runner.
2. Every existing `cloud_upload_intents` completed, un-deleted, owner+checksum+size-bound private object that is still linked to a Document. S3 object bytes are checked for exact SHA256 and streamed directly through an encrypted tar. Current read-only inventory: **25 bound objects / approximately 28 MB** (subject to change).
3. Two `.age` components uploaded to an **independent** offsite S3 bucket; `COMPLETE.json` with ciphertext SHA256 and sizes is published last. Unfinished exports have no COMPLETE marker.
4. Offline-only validator `scripts/ops/verify_offsite_bundle.py` checks archive hashes, decodes the full PostgreSQL archive as a discarded SQL stream, and checks private object count and SHA. The operator's **private age identity stays offline**, never in Neon, Render, GitHub secrets or chats.

Each run has a distinct random-suffixed export prefix and the Actions workflow serializes manual runs. The exporter does not take an atomic cross-service snapshot of Postgres + cloud objects, does not yet establish an RPO/RTO, and cannot automatically recover local ephemeral uploads. It refuses objects above 100 MB and collections above 2 GiB as a safety budget. Import into an isolated disposable database and independently owned test bucket remains an additional recovery acceptance gate.

## Configure once, without sharing secrets in chat

1. Create a separate private offsite S3 bucket with private ACL, blocked public access, object versioning/retention, cost alerts and an account-specific least-privilege writer restricted to `aqlyra/backup-v1/*`. It must not be the same Neon private source bucket.
2. Generate a modern `age` X25519 identity on a trusted **offline machine** with `age-keygen`; securely store the **private identity offline** and separately preserve one independent recovery copy. Put **only its public recipient** in GitHub environment variable `AQ_AGE_PUBLIC_RECIPIENT`.
3. In the GitHub repository, configure a protected Actions Environment named `offsite-backup`, restrict deployment to `release/core-without-study-abroad-20261027`, and require an independent reviewer. Do not enable a backup job for unreviewed fork/PR code.
4. Set environment variables `AQ_OFFSITE_BACKUP_ENABLED=yes`, `AQ_OFFSITE_BACKUP_CONFIRMED=offsite-v1`, `AQ_OFFSITE_BUCKET`, `AQ_PG18_IMAGE` (reviewed `postgres:18@sha256:<64-hex-digest>` for the correct runner architecture), `AQ_OFFSITE_AWS_REGION`, `AQ_NEON_S3_REGION`, optionally `AQ_OFFSITE_ENDPOINT`, and `AQ_AGE_PUBLIC_RECIPIENT`.
5. Set encrypted GitHub Environment **secrets**: `AQ_NEON_BACKUP_DATABASE_URL` (read-only backup DB role supporting `pg_dump`), `AQ_NEON_S3_ENDPOINT`, `AQ_NEON_S3_BUCKET`, `AQ_NEON_S3_ACCESS_KEY_ID`, `AQ_NEON_S3_SECRET_ACCESS_KEY`, `AQ_OFFSITE_AWS_ACCESS_KEY_ID`, and `AQ_OFFSITE_AWS_SECRET_ACCESS_KEY`.
6. Review `.github/workflows/offsite-neon-backup.yml` and `scripts/ops/offsite_neon_export.py` on the exact release SHA. Run the workflow **manually** only after reviewers approve. Confirm `AQLYRA_OFFSITE_ENCRYPTED_EXPORT=PASS` and inspect the independent S3 `COMPLETE.json` via a trusted operator.
7. Download the three objects (`postgres.dump.age`, `cloud-objects.tar.age`, `COMPLETE.json`) into a restricted scratch folder on a trusted restore machine. Keep the offline identity **outside** that folder. Set `AQ_OFFSITE_BUNDLE_DIRECTORY`, `AQ_OFFSITE_AGE_IDENTITY_PATH`, and the reviewed public `AQ_PG18_IMAGE` locally. Preload the reviewed pinned public image on the trusted machine before making it offline. Run `python scripts/ops/verify_offsite_bundle.py`. The database decoder has no network, never pulls an image, discards its SQL output and does not restore to any database. It reports `LIVE_DB_RESTORE=NOT_ATTEMPTED`.
8. Restore **only into a disposable, isolated PostgreSQL 18 target and separate private object test bucket**. Compare Alembic revision, database/table counts, exact object sizes/SHA256 and owner-only retrieval. **Never point any restore command at the production DB or bucket.** Sign off the disaster-recovery test evidence and record total elapsed time before claiming recovery acceptance.

## Current GitHub dispatch and approval state

PR #36 has now been merged into the protected default branch `main`; the workflow file is present on the default branch. The `workflow_dispatch` entry is therefore available in GitHub Actions. To execute its guarded job, select the historical Render-linked branch `release/core-without-study-abroad-20261027`: the job intentionally exits unless `github.ref` equals that exact branch. Do not run the export from an unreviewed fork or arbitrary branch.

The workflow intentionally has **no automatic schedule**. Before dispatch, an administrator must configure the GitHub Actions Environment named `offsite-backup`, restrict deployment to the reviewed release branch, require an **independent human reviewer** (not the workflow initiator), and set every variable and secret listed above. Presence of those settings has not been independently verified by this review; secret values must never be printed or copied into chat. A green workflow definition is not evidence of a working backup.

Do not bypass the reviewer gate, weaken branch protection, create secrets with guessed values, or label this an active daily backup. The first authorized run must produce a ciphertext-only export and `COMPLETE.json`; then a separate operator must verify the bundle offline and complete a restore into a disposable PostgreSQL target and separate private bucket. Record the measured duration and recovery point before assigning RPO/RTO.

## Existing local acceptance

The existing [disposable local DB+upload restore CI run](https://github.com/naim-munshi/aqlyra-rag-ai/actions/runs/42764481022) passed with public/synthetic data. This cannot substitute for encrypted off-host Neon private-object restore and does not include the inaccessible legacy local PNG bytes.

**Failure policy:** A missing source, missing age recipient, unverified owner key, mismatched hash, unavailable backup provider, incorrect destination, or missing approval must fail without touching the real database or claiming success.


### 15 December candidate: consistent database snapshot and RLS fail-closed export

The current offsite exporter strips privileges and is not a signed-RLS recovery format. It now refuses RLS/FORCE, existing non-system policies, and signed security schemas before encryption/export; no live RLS backup claim. Inventory and custom-format dump share a single exported PostgreSQL REPEATABLE READ READ ONLY snapshot; the direct (not transaction-pooler) backup endpoint and an open exporting transaction are required until pg_dump completes. This prevents ordinary concurrent committed database changes from making inventory and dump disagree. Object storage is still not atomically snapshotted; checksum validation must succeed. Concurrent migration/DDL must be excluded by the operator. No production data export, credential change, schedule activation or release integration performed. Synthetic tests include cross-connection snapshot visibility and refusal of active RLS or a disabled table with an existing policy. Fresh CI and independent review required; the reviewed release branch still needs reconciliation before manual offsite operation.
