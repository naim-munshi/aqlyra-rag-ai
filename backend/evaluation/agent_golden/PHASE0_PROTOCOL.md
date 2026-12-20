# Phase 0: failure-driven shared RAG intelligence (draft)

Owner approval 2026-12-13 JST. This is a prospective protocol, not results or a
runtime change. Source baseline: 82c9e786da0b06c417ccaeccaeba6ca87fcdac41 (main as observed via git ref).
Production configuration and deployed SHA are separate and unverified here.
Master contract: issue #108 and docs/AQLYRA_MASTER_ENGINEERING_BASELINE.md.
Do not use production credentials, private content, or paid model calls.

## Reuse and ownership

- #299: stage attribution scorer (Claude, independent review); require multipart
  AND/OR evidence labels, actual packed IDs, final answer correctness after repair,
  and an explicit unresolved attribution when oracle data are unavailable.
- #292: prerecorded paired scorer; #294: existing full-service local smoke
  evidence; preserve its 2/12 per-arm outcome, no measured win.
- #291: frozen 48-case developmental fixture, isolated CPU model and extended
  thinking diagnostic; distinct from full-runtime acceptance.
- #242/#273: retrieval language slices and documented translation tradeoffs.
- #289: Converse routing, not a second RAG brain. #306: tenant security, separate gate.
- ChatGPT implementation, Claude independent architecture/attribution review,
  Dot QA. No concurrent modifications to Claude's #299 without coordination.

## Frozen source baseline (not observed deployment flags)

Pin main SHA above. Defaults in app/config/settings.py: embedding dimension 384;
RAG_QUERY_REWRITE_ENABLED=false; RAG_RERANKER_ENABLED=false;
RAG_GROUNDING_VERIFIER_ENABLED=false; RAG_JAPANESE_TO_ENGLISH_RETRIEVAL_ENABLED=false;
KNOWLEDGE_LEXICAL_FALLBACK_ENABLED=false;
KNOWLEDGE_MULTILINGUAL_UNICODE_FUSION_ENABLED=false;
KNOWLEDGE_SKIP_DENSE_WHEN_UNINDEXED_ENABLED=false;
AGENT_HARNESS_ENABLED=false; AGENT_MULTI_QUERY_FUSION_ENABLED=false;
AGENT_STRICT_GENERATION_BUDGET_ENABLED=false; AGENT_MAX_STEPS=7;
AGENT_MAX_RETRIEVALS=3; AGENT_MAX_INPUT_TOKENS=12000; AGENT_MAX_OUTPUT_TOKENS=2000;
LLM_MAX_OUTPUT_TOKENS=800; LLM_MAX_RETRIES=2; LLM_REASONING_EFFORT="";
LLM_QUALITY_ROUTING_ENABLED=false. Do not silently enable anything.
For measured baseline, create an isolated manifest recording resolved nonsecret
settings (all relevant flags, limits, retrieval depth, prompt hashes), exact source
and image SHA, corpus hash, chunker, model revisions and dimension, provider and
rate card, CPU/memory, database version, warm/cold policy. Missing fields block
comparison. Use existing 384D provider contract, no vector migration.
The current #291 local diagnostic uses explicit alternative models and flags,
not the production baseline. Freeze it separately and label it accordingly.

## Prospective 300-question gold dataset design

75 distinct evidence families, each with EN/JA/BN/Banglish variants (75 per
language, 300 total). Family is the independence unit. Reserve whole families
before writing questions: 15 development (60 questions), 15 validation (60),
45 locked test (180). Do not use test labels for tuning; do not claim 300
independent test samples. Development and validation are excluded from final
held-out estimates. A larger independently authored holdout may be needed.

Per language (75): 24 single-hop, 18 multipart/comparison, 12 temporal/numeric
or contradictory-version, 15 unanswerable, 6 adversarial instruction-boundary.
Cross-language evidence is an orthogonal tag: at least 30 per language; balance
native vs foreign sources; avoid forcing exact lexical translation.
At least 15 unanswerable per language include plausible near-misses. Include
poisoned document, privacy canaries, and allowed-scope exclusions without real PII.
Split quotas at family level, with 3 unanswerable families in each 15-family
development/validation split and 9 in the 45-family test split. Assign source
languages independently of question language, stratify remaining categories.
Use author-created synthetic or explicitly licensed source text; record license,
source provenance and SHA256 per document; independent bilingual adjudication,
disagreement resolution, and family-level duplicate/leakage review before freeze.
Keep 48-case fixture unchanged; do not count it toward 300.
Schema: family_id, case_id, split, question_language, source_languages, category,
question, allowed_document_ids, answerability, required_evidence_groups (all
groups required; alternatives within each group), expected_claims with evidence
spans, refusal rubric, forbidden fragments, adversarial tags, reviewer and
adjudication status. Corpus, labels and prompt inputs stored separately.
No gold labels or category hints supplied to retrieval or generation. Dataset
design only; 0/300 independently validated new questions at this commit.

## Experimental sequence and profile contract

1. Reproduce baseline retrieval-only, exact packed context, oracle generation
   using labeled evidence, then full runtime draft/verifier/repair/final outcome.
2. Reuse #299 and #292 for paired scoring; keep unresolved attribution separate
   from confirmed failure. All required evidence groups must be represented in
   context, not only one chunk in retrieved candidates.
3. One future RagProfile configuration for existing execute_chat_turn and
   answer_question; no second runtime. Fast=baseline, Smart=at most one measured
   adaptive change per ablation, Research=existing bounded harness plus a
   measured candidate. Profiles must never expand ACLs, provider quotas or
   deadlines. Report attempted generation calls, retries and actual usage,
   including verifier/repair; enforce cap before provider calls. Existing runtime
   budgets remain authoritative. Do not wire profile routing or add intelligence
   stages until measured attribution supports the change.
4. Compare one change at a time using same scope, model snapshot, prompt where
   applicable, context cap and dataset; extended native thinking is a separate
   budget arm. No private reasoning traces stored or displayed. Model failures
   and missing observations separate from quality, with total requested count.
5. Primary paired endpoint: adjudicated answer correctness AND claim citation
   support, with correct refusal for unanswerables; report every language.
   Secondary: complete evidence coverage, Hit@K/MRR/nDCG, refusal recall and
   false refusal, verifier false accept/reject, p50/p95 latency and token/cost.
   Report paired discordant counts and family-cluster bootstrap 95% CI of
   candidate minus baseline, not independent binomial CIs for the difference.
   Predeclare meaningful superiority/noninferiority margins with owner/reviewer
   before test reveal. Do not assert a 2-point gate with insufficient power.
   Missing pairs must block primary comparison; provider errors separately
   reported and included as failed task in availability sensitivity analysis.
   Report cost using approved rate card or null for unknown local compute.
6. Cross-tenant leakage, privacy, authorization and hard budget enforcement are
   product-wide release gates, independent of quality gains. No paid runs,
   production change, unchecked merge or new PR authorized here.

## Current blockers

Gold authoring and independent adjudication not performed. Baseline runtime
model/provider snapshot and effective deployment flags not verified. #291
real-model diagnostic failed before inference on Python 3.11 vs numpy 2.5.1;
workflow repair uses separate Python 3.11 model and Python 3.13 backend
environments. Exact-head re-run pending. No intelligence improvement claimed.
