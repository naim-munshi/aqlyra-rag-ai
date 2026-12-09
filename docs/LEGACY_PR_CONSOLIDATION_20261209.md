# Legacy PR consolidation checkpoint — 2026-12-09

Baseline main: `34dff838e20e325c69d53dbb37665bf440e7a84f`. Read-only inspection of PR #246 head `d91781f09d1269361b5f73e8ce883a16d672cf0e` and #58 head `9420c4c6f25daaff64e49a1ae659894a5985a0a3`.

## #246 — guest chat
17 changed files: 0 byte-identical to main, 3 absent (two legacy test files and PUBLIC_CHAT_ACCESS.md). Do not close as a duplicate yet.
- Main already routes signed-out visitors to text chat behind an explicit flag, protects private tools with login dialogs, bounds requests and uses an isolated provider credential, 30-second operation-bound HMAC, normalized hashed IP and global+per-IP quotas. Do not replace these with legacy generic chat/provider or 120-second signatures.
- Port nonblank/alternating history and early content-length validation with tests into the existing main guest API in this PR. No new guest API or provider.
- Legacy localStorage retention conflicts with current no-save disclosure and regression contract; do not silently enable it. Persistent guest history requires an explicit privacy/product decision.
- Remaining review: map legacy quota, validation, UI and SEO tests to current contracts; assess independent malformed-request quota behavior without weakening existing global guard; resolve persistence and login-link differences. Real guest inference A/B remains separate (#289). Do not close #246 before verified successor coverage and explicit disposition of remaining differences.

## #58 — old release integration
112 changed files: 39 byte-identical to main, 6 missing, 67 differ. Two missing files (artifact_remote_storage.py and its test) are byte-identical to #82 head `1276addd198105dfa31e273fdcaba151a378754d`; #82 is not merged and must retain storage work. Remaining missing files: backend/tests/test_guest_access.py, docs/ARTIFACT_PRIVATE_STORAGE_CUTOVER.md, docs/GUEST_CHAT_PRODUCTION.md, docs/UNIFIED_RELEASE_GATE_2026-10-31.md. Historical documentation is not current deployment truth.
- Preserve unique storage, guest, auth/session, RAG, Study Abroad and voice changes via focused current-main successors; review #82, #241, #239, #90/#101/#96/#97, #246 and #289. Do not wholesale merge the old release tree or restore silent browser voice fallback.
- #58 head branch is also a base for #90 and #85; retain branch, do not delete, force-push or rebase dependent work.
- Do not close #58 until all nonidentical paths are semantically reviewed and needed changes verified in successors. Byte equality alone is insufficient.
- This checkpoint is not an acceptance report or production deployment. No provider configuration, secrets, DB changes or flags.
