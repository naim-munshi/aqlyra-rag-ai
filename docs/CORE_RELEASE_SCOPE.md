# Aqlyra release scope — Study Abroad retained

**Owner directive — 2026-12-01:** Study Abroad remains an active product feature and is included in PR #36. This document replaces the older core-only scope notes.

## Included release surface

- Core chat, Knowledge/RAG, document upload/indexing, retrieval and citations.
- Auth/session protections, tenant isolation, AI Files, Web Research and guarded Agent Harness/Browser Agent behavior.
- **Study Abroad:** owner-scoped cases, checklists, linked documents, university shortlists, program-fit analysis, official-source research, evidence brief and the Next.js workspace/BFF.
- Regression tests for Study Abroad API behavior, owner/cross-tenant access, checklist/document rebinding, source evidence, UI, proxy security and disposable E2E.
- The sidebar exposes both Study Abroad and AI Files.

## Database and migration policy

- Keep the original additive migrations `d4ec2f9b7860` (Study Abroad case/document/research/university tables) and `0bd6703bf8a4` (program-fit columns) in the Alembic chain.
- Fresh databases must create the feature schema through the normal forward migration chain.
- Existing installations keep their Study Abroad records. Do not remove tables, data or feature columns and do not run destructive downgrades.
- Validate fresh install and upgrade paths on a disposable restored database before any production rollout. This code change does not authorize a production migration or deployment.

## Feature safety

- Study cases, linked documents and research records remain owner-scoped.
- Cross-account access must fail closed; linked source documents remain owned by the account and are not duplicated or shared automatically.
- Research and program criteria must preserve source provenance and distinguish verified requirements, user-provided facts and unknowns. Do not claim admission, credit-transfer or visa approval.
- A successful unit/CI test is not evidence of real provider-backed research, production staging, or live external service availability.

## Release controls and current gates

- Deployment-linked candidate branch: `release/core-without-study-abroad-20261027`; its name is historical and does **not** describe current scope. Study Abroad is included. Do not rename this branch without coordinating the existing Render branch linkage.
- Require all 11 configured check contexts to pass on the exact final head, plus an independent review and resolved review threads.
- The active `aqlyra-main-production-gate` now requires one independent approval (API-verified). Latest-push approval is still disabled in the live ruleset and must be enabled and read back before merge.
- Live staging with backend, frontend, Postgres/pgvector, Redis, real HTTPS/providers, two-account acceptance and tested off-host backup/restore remains a separate release gate.
- No ruleset bypass, production deploy, database mutation or merge is implied by this branch work.
