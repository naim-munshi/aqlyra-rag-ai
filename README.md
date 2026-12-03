# Aqlyra AI

**Production status reviewed: 4 December 2026 (JST) · Deployed engineering beta, not enterprise-production certified**

Aqlyra is a full-stack AI application for general conversations and private-document Knowledge RAG. The public website is a real deployed application; the public scripted portfolio preview has been retired.

## Current deployment topology

- **Frontend:** Vercel production project `aqlyra`, [aqlyra-ai.vercel.app](https://aqlyra-ai.vercel.app), READY at commit `ae75660` on `main` (PR #247 dependency-security fix).
- **Core API:** Render service `aqlyra-api-free-launch`, LIVE at `aa3decc` from `release/core-without-study-abroad-20261027`. Public `/api/v1/health` and `/api/v1/readiness` return healthy/ready; PostgreSQL and Redis are ready.
- **Semantic worker:** Render service `aqlyra-semantic-worker`, LIVE; `/health` reports model `bekko-static-multilingual-int8-mrl384-v1`, dimension 384. Its current live deployment is `28542fe`.
- **Source/deploy behavior:** Vercel follows `main`; the two Render services remain linked to the historical release branch and have auto-deploy disabled. Do not assume a push to `main` updates Render. The PR #36 merge commit and the API's `aa3decc` source have the same application tree; the later Vercel `ae75660` commit changes only the frontend lockfile.

The public readiness response currently reports `storage=writes_disabled`, `artifact_storage=ephemeral_test_only`, `cloud_uploads=private_proxy_configured`, and `public_web_research=configured_unverified`. These are configuration/status labels, not proof of durable artifact storage or a successful real web-research request. The semantic worker health endpoint returns ready. The Vercel production runtime error query found no errors in the inspected 24-hour window.

**Release verification:** PR #247 updated only `frontend/package-lock.json`; its exact-head CI passed 13/13, including full npm audit, frontend lint/typecheck/build, backend tests, Docker image build and native ARM64 full-stack acceptance. The full npm audit is now clean. This does not establish the outstanding external acceptance below.

## Knowledge retrieval: measured limitations

The 10 November indexing audit recorded **1,035/1,035 eligible chunks** with matching 384D vectors; **7 answer-key chunks** were quarantined. This is index coverage, not answer accuracy.

The deployed static multilingual 384D encoder's offline dense-retrieval Hit Rate@1 on 60 synthetic queries over 30 English-source chunks was **70% English / 35% Japanese / 60% Bengali**. Japanese retrieval is a known gap. A separate IBM Granite model run reported different results (85% / 70% / 45%) and is not a directly comparable A/B test. Neither evaluation measures live user-answer correctness.

## Acceptance and security boundaries

Aqlyra is not yet an enterprise-certified service. Disposable two-owner authentication and RAG E2E pass in CI, but real-user production acceptance (including actual SMTP/Google OAuth), LiveKit room/audio acceptance, complete durable-storage lifecycle, a real encrypted off-site database/object restore, and production operations acceptance remain outstanding. Database RLS is staged but **not enabled in production**; company/organization-level multi-tenancy is not implemented. Browser Agent execution remains disabled.

The active GitHub branch ruleset targets `main`. The Render services still use the historical release branch and have automatic deployment disabled. Do not merge the divergent release branches wholesale or treat successful CI/deployment as production acceptance. A disposable CI backup/restore rehearsal passed; an independently owned off-site S3 export and restore have not been verified.

**Historical evidence:** [Production state — 23 November 2026](docs/PRODUCTION_STATE_2026-11-23.md). This report predates the PR #36 and PR #247 merges.

---

It has two main modes:

- **Converse** is the general chat experience. It supports streaming replies, conversation history, memory, file attachments, image understanding, and voice integration.
- **Knowledge** is the document-grounded mode. It searches the user's selected documents, retrieves relevant evidence, generates an answer with citations, checks whether the citations are valid, and refuses when the evidence is not strong enough.

The project keeps the main AI stages separate so they can be tested and debugged independently: ingestion, retrieval, evidence selection, generation, citation validation, grounding, persistence, and operations.

## Identity and sessions

Aqlyra supports two verified sign-in paths:

- Email/password registration sends a six-digit verification code before the account can receive an authenticated session. Codes expire after 10 minutes, allow at most five failed attempts, and cannot be resent more often than once per minute by default.
- Google sign-in accepts a Google Identity Services credential only after the backend validates its audience, issuer, stable subject, email address, and Google's `email_verified` claim.

Email verification codes are generated with a cryptographically secure random source. The database stores an HMAC digest rather than the plaintext code, and issuing a new code consumes any older active code for the same user.

After either path succeeds, the backend issues the same application access token. The Next.js server stores that token in an HttpOnly, SameSite cookie and uses it for authenticated backend requests.

## Core capabilities

- Next.js 16, React 19, and TypeScript frontend
- FastAPI backend
- Verified email/password authentication with expiring six-digit codes
- Google sign-in with backend ID-token verification
- HS256 JWT sessions held in HttpOnly browser cookies, with same-origin mutation checks
- User-scoped documents, conversations, and memory
- PDF, DOCX, PPTX, XLSX, TXT, Markdown, and CSV ingestion
- OCR for PNG, JPG, JPEG, and WEBP images
- Production retrieval: compact static multilingual ONNX 384D encoder; IBM Granite is a separate offline evaluation model
- PostgreSQL with pgvector
- PostgreSQL full-text search
- Hybrid dense + lexical retrieval
- Reciprocal Rank Fusion (RRF)
- `[S1]`-style source citations
- Citation validation
- Semantic grounding checks
- Answer repair and safe refusal
- Streaming chat
- Conversation history
- Mode-specific projects with automatic first-chat creation and first-turn titles
- Personal memory
- Turn-scoped attachments
- Multimodal image understanding
- LiveKit voice integration code (real room/audio call acceptance pending)
- Redis-backed rate limiting for authentication, ingestion, retrieval, generation, and voice APIs
- Structured JSON logs
- Request IDs
- Prometheus-compatible metrics
- Health and readiness checks
- Internal alerting
- Backup/restore tooling (encrypted off-site database/object restore not yet verified)
- Docker Compose deployment with non-root application containers
- Caddy reverse proxy with HTTPS and request-body limits
- GitHub Actions for tests, image builds, dependency audit, and startup checks

## How the system is structured

```mermaid
flowchart LR
    U[User] --> C[Caddy]
    C --> F[Next.js]
    F --> B[FastAPI]

    B --> PG[(PostgreSQL + pgvector)]
    B --> R[(Redis)]
    B --> L[LLM Provider]
    B --> E[Embedding Provider]

    D[Documents / Images] --> P[Parsing + OCR]
    P --> CH[Chunking]
    CH --> E
    E --> PG

    Q[Knowledge Query] --> DR[Dense Retrieval]
    Q --> LR[Lexical Retrieval]
    DR --> RF[RRF]
    LR --> RF
    RF --> CTX[Evidence Context]
    CTX --> L
    L --> CV[Citation Validation]
    CV --> GV[Grounding Check]
    GV --> A[Answer]
```

## Converse

Converse is the general chat path.

It uses conversation history, saved memory, and any files attached to the current turn to build context for the model.

It also supports image input and the voice worker.

Converse is intentionally more flexible than Knowledge mode because it is not limited to document evidence.

## Knowledge

Knowledge is the strict RAG path.

A Knowledge request goes through these steps:

1. Check which documents the user is allowed to search.
2. Run dense semantic retrieval.
3. Run lexical full-text retrieval.
4. Merge both rankings with RRF.
5. Remove duplicates and build a bounded evidence set.
6. Send the evidence to the LLM.
7. Validate the returned citations.
8. Check whether the cited evidence actually supports the claims.
9. Repair the answer when possible.
10. Refuse the answer when the evidence is not sufficient.

The point of keeping these stages separate is simple: if an answer is wrong, it is possible to tell whether the problem came from retrieval, evidence selection, generation, citation handling, or grounding.

## Retrieval and grounding

The current embedding model is:

```text
ibm-granite/granite-embedding-97m-multilingual-r2
```

Embedding dimension:

```text
384
```

The current configuration keeps query rewriting and the general LLM reranker disabled:

```text
RAG_QUERY_REWRITE_ENABLED=false
RAG_RERANKER_ENABLED=false
```

Both pieces still exist in the architecture, but they are not part of the default path.

## Security and isolation

Aqlyra checks ownership before returning user data.

That applies to:

- documents;
- document content;
- conversations;
- messages;
- memory;
- projects;
- Knowledge document scopes.

Other controls include:

- verified email/password and Google identity paths;
- expiring, attempt-limited email codes stored only as HMAC digests;
- HttpOnly, SameSite session and verification cookies;
- same-origin protection for state-changing frontend API requests;
- JWT token-type separation for access and verification tickets;
- upload validation, including Office archive expansion limits;
- owner-only permissions on new uploaded documents;
- filename sanitization;
- production CORS validation;
- production secret validation;
- Redis-backed rate limiting;
- fail-closed behavior when the required rate-limit backend is unavailable;
- log redaction;
- generic responses for unhandled errors;
- disabled OpenAPI/docs in production;
- localhost-only backend and database bindings in the intended deployment layout;
- non-root application containers with reduced Linux privileges;
- production dependency scanning and commit-pinned GitHub Actions.

See [Security and Testing](docs/SECURITY_TESTING.md).

## Observability

Operational endpoints:

```text
GET /api/v1/health
GET /api/v1/readiness
GET /api/v1/metrics
```

The backend records structured JSON logs with request IDs and timing data.

The metrics endpoint exposes request counts, status codes, latency histograms, unhandled exception counts, rate-limit rejections, and rate-limit backend failures.

The alert worker checks readiness and metrics and can report firing and resolved states for service failures, 5xx spikes, latency spikes, unhandled exceptions, Redis failures, and unusual rate-limit activity.

## Technology stack

| Layer | Technology |
|---|---|
| Frontend | Next.js 16, React 19, TypeScript |
| Backend | FastAPI, Python |
| Validation | Pydantic |
| ORM | SQLAlchemy |
| Database | PostgreSQL |
| Vector search | pgvector |
| Lexical retrieval | PostgreSQL full-text search |
| Rank fusion | Reciprocal Rank Fusion |
| Migrations | Alembic |
| Rate limiting | Redis |
| Embeddings | IBM Granite multilingual via Hugging Face |
| LLM adapters | Groq / OpenAI-compatible providers |
| OCR | Tesseract / pytesseract |
| Voice | LiveKit architecture |
| Reverse proxy | Caddy |
| Containers | Docker Compose |
| Tests | pytest, FastAPI TestClient |
| CI | GitHub Actions |

## Repository structure

```text
aqlyra-rag-ai/
├── backend/
│   ├── alembic/
│   │   └── versions/              # database migrations
│   ├── app/
│   │   ├── alerting/              # alert checks and webhook delivery
│   │   ├── api/                   # FastAPI routes
│   │   ├── auth/                  # authentication and JWT handling
│   │   ├── chunking/              # document chunking
│   │   ├── config/                # application settings
│   │   ├── core/                  # logging, monitoring, rate limiting
│   │   ├── database/              # database engine and sessions
│   │   ├── embeddings/            # embedding providers
│   │   ├── llms/                  # LLM provider adapters
│   │   ├── middleware/            # request middleware
│   │   ├── models/                # ORM models
│   │   ├── parsers/               # document parsing
│   │   ├── product_identity/      # product identity settings
│   │   ├── query_rewriting/       # optional query rewrite layer
│   │   ├── rag/                   # context, citations, grounding
│   │   ├── reranking/             # optional reranking layer
│   │   ├── retrieval/             # retrieval and rank fusion
│   │   ├── schemas/               # request/response models
│   │   ├── services/              # application services
│   │   ├── voice/                 # voice worker
│   │   └── main.py                # FastAPI entry point
│   ├── evaluation/                # controlled retrieval benchmark
│   ├── tests/
│   ├── Dockerfile
│   ├── Dockerfile.voice
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── app/
│   │   │   ├── api/
│   │   │   ├── login/
│   │   │   ├── register/
│   │   │   ├── verify-email/
│   │   │   └── page.tsx
│   │   └── proxy.ts           # cross-origin API security
│   ├── Dockerfile
│   └── package.json
├── docs/
│   ├── ARCHITECTURE.md
│   ├── RAG_PIPELINE.md
│   ├── SECURITY_TESTING.md
│   ├── SETUP.md
│   └── STAGING.md
├── scripts/
│   └── ops/                      # preflight, smoke, backup, restore
├── .github/workflows/            # CI and dependency audits
├── Caddyfile
├── docker-compose.yml
├── LICENSE
└── README.md
```

## Testing

The `backend/evaluation/corpus/` Markdown files contain synthetic retrieval-test data, **not real operational policies**. The benchmark numbers in `backend/evaluation/BASELINE.md` are historical controlled measurements, not production semantic quality results.

The repository currently contains 73 backend `test_*.py` modules. The last verified backend CI run reported **380 passing tests** ([GitHub Actions](https://github.com/naim-munshi/aqlyra-rag-ai/actions/runs/38172207407)); these are automated test results, not evidence of a live production deployment.

The tests cover:

- password authentication and unverified-login rejection;
- email verification expiry, attempts, resend controls, and delivery failures;
- Google credential validation and account linking;
- cross-user isolation;
- document ingestion;
- OCR;
- chunking;
- embeddings;
- dense retrieval;
- lexical retrieval;
- hybrid retrieval;
- RRF;
- retrieval evaluation;
- RAG context building;
- citation validation;
- semantic grounding edge cases;
- provider failures;
- streaming conversations;
- memory;
- project CRUD, ownership isolation, and conversation assignment;
- voice session APIs;
- production configuration;
- rate limiting;
- observability;
- monitoring;
- Redis readiness;
- alerting.

Tests use a separate PostgreSQL test database instead of the normal development database.

## Run the actual software on your Mac

For a one-command, loopback-only Docker deployment with actual
PostgreSQL/pgvector, FastAPI, Next.js, Redis and a local email-OTP
inbox, use the [Mac Local Software guide](docs/MAC_LOCAL_SOFTWARE.md):

```bash
bash scripts/ops/mac_local_up.sh
```

This tests real application authentication and persistence, but uses
deterministic AI providers until you configure actual model credentials.
It is **not** an Internet-ready production configuration.

## Local development

Create a local, untracked development configuration and start the required backend services:

```bash
cp -n backend/.env.example backend/.env
docker compose --env-file backend/.env up -d --build postgres redis backend
docker compose --env-file backend/.env ps
```

Configure SMTP for verified registration; the optional voice worker requires LiveKit credentials and can be started separately. Development defaults use deterministic AI providers and do not indicate production answer quality.

Check the backend:

```bash
curl -fsS http://127.0.0.1:8000/api/v1/health
curl -fsS http://127.0.0.1:8000/api/v1/readiness
```

Run the frontend:

```bash
cd frontend
npm ci
cp -n .env.example .env.local
npm run dev
```

Email-code verification requires SMTP settings in `backend/.env`.
Google sign-in requires matching public Web Client IDs in backend and frontend configuration. Local secret
files are ignored by Git; see the setup guide for the required values.

Run backend tests from `backend/`:

```bash
TEST_DATABASE_URL='postgresql+psycopg://postgres:postgres@127.0.0.1:5433/aqlyra_rag_ai_test' python -m pytest -q
```

Run frontend checks:

```bash
cd frontend
npm run lint
npm run build
```

For the full setup, see [docs/SETUP.md](docs/SETUP.md).

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [RAG Pipeline](docs/RAG_PIPELINE.md)
- [Security and Testing](docs/SECURITY_TESTING.md)
- [Setup](docs/SETUP.md)
- [Staging and Release Gate](docs/STAGING.md)
- [Oracle Always Free Deployment](docs/ORACLE_ALWAYS_FREE.md)
- [Free Vercel Portfolio Demo](docs/VERCEL_PORTFOLIO_DEMO.md)
- [Staging Performance Baseline](docs/PERFORMANCE_BASELINE.md)
- [Retrieval Baseline](backend/evaluation/BASELINE.md)
- [Frontend Development](frontend/README.md)

## License

See [LICENSE](LICENSE).
