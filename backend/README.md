# Aqlyra FastAPI backend

The FastAPI backend for the existing Aqlyra AI application. The public demo is a sample-based preview; the API-connected application remains **pre-production beta** and is not enterprise-production certified. Backend/API deployments are managed separately from the Vercel frontend and optional SearXNG gateway.

**API-connected status:** Pre-production beta · https://aqlyra-api-free-launch.onrender.com · [Main README](../README.md) · [Status matrix](../docs/PRODUCTION_STATUS_2026-10-31.md)

## Runtime services

- **Converse:** auth, chat history, selected attachment/image handling, memory and user-scoped context.
- **Knowledge:** PDF/Office parsing, bounded chunk indexing, lexical+semantic RAG, source validation and refusal for unsupported questions.
- **Web:** Tavily is the active broad public search; SearXNG is a separately gated, limited independent candidate.
- **Embedding:** `remote_onnx` sends bounded texts over authenticated HTTPS to the separate Render semantic worker; returned normalized pretrained dense vectors have 384 dimensions. It is not the deprecated Hugging Face inference-credit dependency.
- **Identity:** verified account flows, OAuth ID token verification, JWT sessions and tenant ownership checks.
- **Browser/voice:** LiveKit worker infrastructure is optional; production Browser Agent execution remains disabled pending sandbox acceptance.
- **Persistence:** Neon PostgreSQL/pgvector, private cloud objects and Redis rate limiting.

No production credentials should be logged or stored in Git.

## Local development

Use a **disposable** PostgreSQL test instance, not production Neon:

~~~bash
cp -n .env.example .env
# From repository root: docker compose --env-file backend/.env up -d --build postgres redis backend
cd backend
python -m pytest -q
~~~

AI providers require separate opt-in configuration. Tests may use deterministic fixtures; those are not evidence of live model accuracy.

## Operational checks

- `GET /api/v1/health`: process is running.
- `GET /api/v1/readiness`: dependency checks; no raw secrets.
- `GET /api/v1/metrics`: operational metrics per security configuration.

Candidate branch (historical name): `release/core-without-study-abroad-20261027`; Study Abroad is retained in this release candidate. Verify the exact Render deployed SHA before claiming a code change is live. Never merge to protected `main` without approval. Browser Agent disabled by default; the keyless search backend must not replace Tavily until broad, cited live tests pass.

See [full acceptance](../docs/RELEASE_ACCEPTANCE.md), [demo script](../docs/PRODUCT_DEMO_AND_ACCEPTANCE.md) and [recorded status](../docs/PRODUCTION_STATUS_2026-10-31.md).
