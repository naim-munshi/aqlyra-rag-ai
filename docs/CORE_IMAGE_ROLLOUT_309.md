# Render Core image release and rollback

This is a staging candidate. CI results belong to one Git revision and one set of images. A new build needs fresh verification. Do not promote on a green scan alone.

## Rebuild and review

- The Dockerfile pins the Wolfi and Alpine bases. Each APK lock enumerates the additions and changes from its parent image. The installer checks the resulting package set. Missing versions must stop the build. Refresh from a disposable build with signed repositories and review package changes and advisories before committing new locks. Keep the original Grype threshold on both images.
- Check Pillow against the pinned Git tree and the SHA-256 in the CI workflow and requirements. A changed tarball needs an independent comparison before changing either hash. The native ImageMath regression, JPEG and PNG OCR checks remain mandatory. Source builds do not have complete PyPI advisory coverage.
- These controls constrain inputs. They do not promise bit-for-bit images. Compare the approved artifact digest before rollout. A fresh Render source build may differ from CI. Retain the audited image, its package inventory and the previous verified rollback artifact before promotion.

## Retire the temporary SQLite snapshot

Use the first supported stable Wolfi package whose source demonstrably contains both SQLite fixes [89c3edfb3a](https://sqlite.org/src/info/89c3edfb3a) and [bbbd431a20](https://sqlite.org/src/info/bbbd431a20), or their reviewed backports. Check SQLite release notes and Wolfi advisories on each dependency refresh. A larger version number alone is insufficient.

In a separate change remove the sqlite-build and sqlite-pack stages and the local key mounts. Lock official sqlite-libs, sqlite and sqlite-dev with their dependencies in the corresponding stages. Replace the temporary manifest assertion with the verified stable source ID. Retain FTS5 prefix, optimize and integrity tests. Verify the Python-loaded library, CLI and headers agree. Run both vulnerability scans, native OCR, backend and restore suites again on the candidate architecture. Do not suppress CVEs or downgrade to an affected release.

## Before deployment

1. Confirm the actual release branch has protection and the exact change has independent approval. Recheck #307 and #311. Require tenant isolation evidence, two-account staging checks and the original latency target. Verify PostgreSQL and uploads can be restored off-host.
2. Use isolated staging credentials. Test login, guest and signed-in Converse with an approved real model, private document permissions and OCR. Record the tested frontend and backend commits, platform and image digests. Keep production secrets out of PR workflows.
3. Record the currently live Render deployment, commit, image retention and rollback permissions. The previously observed deployment was dep-dcbc1cmk1f9s739uci5g at d3069b68513205337a21bc4cc8beaff023a1597e. Re-read live state before acting. A listed deployment does not prove its image is retained. Verify the rollback action is available and rehearse on staging. If the prior image is unavailable or unsafe, retain an approved fallback first. Check schema compatibility because startup runs Alembic.

## Rollback

Stop promotion for readiness failures, authentication or isolation regressions, OCR failures or sustained service errors. For suspected data exposure restrict access immediately. Do not restore an image known to reintroduce the incident. With incident-owner authorization, select the recorded safe deployment in [Render Deploys](https://dashboard.render.com/web/srv-dbgjt0ei0phs73akd8j0/deploys) and follow [Render rollback instructions](https://render.com/docs/rollbacks). Keep auto-deploy disabled. Monitor until live, verify the commit and readiness, then repeat login, two-user isolation, document and chat checks. Record evidence without tokens or user content. An image rollback does not restore data or reverse migrations. Stop for a separately approved recovery plan if schema compatibility fails. Never reset production data as part of image rollback.
