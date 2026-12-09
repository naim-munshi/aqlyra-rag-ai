# Aqlyra AI

Private-document Q&A that shows its sources and declines to answer when the evidence is insufficient.

[Live app](https://aqlyra-ai.vercel.app/) · [Architecture](docs/ARCHITECTURE.md) · [Run locally](docs/SETUP.md) · [Evaluation evidence](https://github.com/naim-munshi/aqlyra-rag-ai/pull/265) · [License](LICENSE)

## 1. Problem

Searching a document is not the same as answering from it. An AI assistant can return a fluent answer to a question the documents never resolved, or search the wrong collection. Aqlyra separates **Converse** (general chat) from **Knowledge** (Q&A over selected, account-scoped documents). Knowledge attaches source references, checks claims against the evidence, and can refuse an answer rather than invent supporting text. [RAG pipeline and trade-offs](docs/RAG_PIPELINE.md).

## 2. Build

Next.js and TypeScript provide the UI and session layer. FastAPI orchestrates ingestion and answering, PostgreSQL/pgvector stores and searches indexed content, a 384-dimensional multilingual encoder provides dense vectors, and Redis handles rate limiting. Knowledge combines lexical and dense retrieval using reciprocal rank fusion (RRF). Citation format and semantic support are checked separately; the semantic verifier can make mistakes, so neither step is a guarantee of truth. [Architecture](docs/ARCHITECTURE.md) · [Grounding and latency protocol](docs/RAG_QUALITY_LATENCY_AB_20261116.md).

```mermaid
flowchart LR
    U["Signed-in user"] --> UI["Next.js"]
    UI --> API["FastAPI"]
    API --> S["Account-owned document scope"]
    S --> D["Dense retrieval: 384D encoder"]
    S --> L["Lexical retrieval: full-text search"]
    D --> R["Reciprocal rank fusion"]
    L --> R
    R --> G["Generate from selected evidence"]
    G --> C["Check citations and semantic support"]
    C -->|Supported| A["Answer with sources"]
    C -->|Insufficient after allowed repair| N["Refuse"]
    API --> I["Parse or OCR → chunk → embed"]
    I --> P["PostgreSQL and pgvector"]
    P --> D
    P --> L
    API --> Q["Redis rate limits"]
```

Setup and maintenance: [macOS local stack](docs/MAC_LOCAL_SOFTWARE.md), [frontend development](frontend/README.md), [backend development](backend/README.md), [staging and release](docs/STAGING.md), [upstream historical README / commands](https://github.com/naim-munshi/aqlyra-rag-ai/blob/3272176a5213e9a3f15a6332f5b7879b8f614a09/README.md). Use GitHub [issues](https://github.com/naim-munshi/aqlyra-rag-ai/issues) for bug reports without including private documents or credentials.

## 3. Evaluation

**Offline, synthetic dense retrieval only.** Hit@1 is the share of questions for which the top result was the labeled passage. These runs do not measure hybrid retrieval, answer accuracy, citation correctness, or production traffic.

| Fixed corpus and query variant | Hit@1 |
| --- | ---: |
| English-source corpus, original Japanese queries | 7/20 (35%) |
| Same queries and corpus, machine-translated Japanese → English | 12/20 (60%) |
| Same corpus, existing labeled English reference (not machine translation) | 14/20 (70%) |

A separate mixed corpus showed why aggregate accuracy is not enough. The original, translation-only, and rank-fusion variants each reached **15/20 (75%)** overall, but translation alone reduced Hit@1 on Japanese-source passages from **9/10 to 5/10**. Fusion recovered some of that loss (**8/10**). The decision: **do not translate every Japanese query by default**. Measure a language-aware approach in staging on held-out cases, including citations and end-to-end latency, before considering rollout.

The evidence and runners are on [evaluation-only PR #265](https://github.com/naim-munshi/aqlyra-rag-ai/pull/265), not a production change. See the pinned [English-source protocol and raw results](https://github.com/naim-munshi/aqlyra-rag-ai/blob/01e994830f54593d755da79e8954cf507fb6e659/backend/evaluation/JA_TRANSLATION_AB.md) and [mixed-corpus breakdown and raw results](https://github.com/naim-munshi/aqlyra-rag-ai/blob/01e994830f54593d755da79e8954cf507fb6e659/backend/evaluation/JA_MIXED_CORPUS.md).

## 4. Production & Security

Aqlyra is a **deployed engineering beta**, not an enterprise security or uptime certification. The frontend runs on Vercel; the API and semantic worker run on Render. Check [current public readiness](https://aqlyra-ai.vercel.app/api/health) separately from GitHub source and [CI results](https://github.com/naim-munshi/aqlyra-rag-ai/actions). A passing probe is one observation, not an uptime or feature-acceptance claim.

Application controls include verified sign-in, HttpOnly session cookies, account ownership checks for private data, and Redis rate limits that fail closed when required. [Security tests](docs/SECURITY_TESTING.md) cover these boundaries and [release acceptance](docs/RELEASE_ACCEPTANCE.md) distinguishes local or CI checks from live checks. Database role separation and row-level security require staged rollout; independent off-site restore and full authenticated production acceptance should not be inferred from CI. Guest Chat and the new Web Research fallback are opt-in and require separate acceptance before enablement. [Rollout checklist](docs/AUDIT_REPAIR_ROLLOUT.md) · [Off-site recovery preparation](docs/OFFSITE_NEON_RECOVERY_PREPARATION.md).

## 5. Cost & Logs

The optional Research Agent Harness reserves an application-side cost estimate before running. Its owner-scoped trace reports provider/model, token usage, estimated cost basis, latency, and step outcomes. Estimates are not provider invoices or an account-wide billing limit; unreported usage and costs outside the tracked generation calls are not fully itemized. [Budget and trace design](docs/agent-harness.md).

The backend emits request IDs, status and timing metrics, and numeric grounding-stage timing. These metrics help distinguish retrieval latency from generation and verification; published offline timings are not live p95 or time-to-first-token. [Observability and baseline](docs/PERFORMANCE_BASELINE.md) · [Grounding measurement protocol](docs/RAG_QUALITY_LATENCY_AB_20261116.md).

## Engineering collaboration

[Engineering practices](docs/ENGINEERING_PRACTICES.md) · [Documentation index](docs/README.md) · [Source and deployment evidence](docs/PROJECT_STATUS.md)
