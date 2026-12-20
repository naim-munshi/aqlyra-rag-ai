import logging
import time
from dataclasses import dataclass, replace

from app.rag.answer_types import INSUFFICIENT_EVIDENCE_SENTINEL
from app.rag.citation_validator import normalize_terminal_refusal

from sqlalchemy.orm import Session

from app.config.settings import settings
from app.llms.cloudflare_fallback import with_cloudflare_fallback
from app.llms import (
    LLMProvider,
    create_configured_llm_provider,
)
from app.rag import (
    CitationValidationError,
    EvidenceContextConfig,
    EvidenceSource,
    build_evidence_context,
    validate_grounded_answer_draft,
)
from app.rag.answer_service import (
    generate_grounded_answer_draft,
    repair_grounded_answer_draft,
)
from app.rag.grounding_verifier import (
    GroundingVerifier,
    LLMGroundingVerifier,
    UnsupportedGroundingError,
)
from app.query_rewriting import (
    QueryRewriter,
    QueryRewriteError,
    create_configured_query_rewriter,
)
from app.reranking import (
    RerankerError,
    RerankerProvider,
    create_configured_reranker,
)
from app.retrieval import (
    RetrievalHit,
    RetrievalQuery,
)
from app.embeddings import (
    EmbeddingProviderQuotaError, EmbeddingProviderRequestError,
    EmbeddingValidationError, EmbeddingProviderNotFoundError,
)
from app.retrieval import RetrievalProviderError
from app.services.lexical_retrieval_service import search_lexical_chunks
from app.services.knowledge_dense_coverage import scope_has_current_dense_vectors
from app.services.hybrid_retrieval_service import (
    search_hybrid_chunks,
)
from app.services.reranked_retrieval_service import (
    search_reranked_chunks,
)


logger = logging.getLogger(__name__)


def _rewrite_retrieval_query(
    *,
    query: RetrievalQuery,
    query_rewriter: QueryRewriter | None = None,
) -> RetrievalQuery:
    """
    Rewrite only the retrieval query.

    The original user question remains authoritative
    for reranking and grounded answer generation.
    """

    if not settings.RAG_QUERY_REWRITE_ENABLED:
        return query

    try:
        active_rewriter = (
            query_rewriter
            or create_configured_query_rewriter()
        )

        rewritten_text = active_rewriter.rewrite(
            query.text
        )

    except QueryRewriteError as exc:
        logger.warning(
            "query_rewrite_failed "
            "fallback=original_query "
            "error_type=%s",
            type(exc).__name__,
        )
        return query

    return replace(
        query,
        text=rewritten_text,
    )


def _lexical_evidence_fallback(*, db: Session, query: RetrievalQuery) -> list[RetrievalHit]:
    """Return ONLY real matched chunks, never invented semantic scores.

    If caller specifically requires a dense min_similarity, refuse to
    downgrade rather than bypass its filtering requirement.
    """
    if query.min_similarity is not None:
        return []
    return [
        RetrievalHit(
            chunk_id=hit.chunk_id,
            document_id=hit.document_id,
            original_filename=hit.original_filename,
            parent_chunk_id=hit.parent_chunk_id,
            chunk_role=hit.chunk_role,
            chunk_level=hit.chunk_level,
            chunk_index=hit.chunk_index,
            source_label=hit.source_label,
            section_path=hit.section_path,
            content=hit.content,
            start_page=hit.start_page,
            end_page=hit.end_page,
            # Dense similarity is not available. It is never presented
            # as an embedding score; metadata states the exact mode.
            similarity_score=0.0,
            cosine_distance=1.0,
            ranking_score=1.0 / (index + 1),
            metadata={
                **hit.metadata,
                "retrieval_mode": "lexical_only",
                "semantic_similarity_available": False,
                "lexical_score": hit.lexical_score,
            },
        )
        for index, hit in enumerate(search_lexical_chunks(db=db, query=query))
    ]


def _retrieve_rag_hits(
    *,
    db: Session,
    query: RetrievalQuery,
    reranker: RerankerProvider | None = None,
    query_rewriter: QueryRewriter | None = None,
) -> list[RetrievalHit]:
    """
    Retrieve RAG evidence with optional semantic reranking.

    Reranking is feature-gated. Configuration/provider failures
    fall back to the existing hybrid retrieval path.
    """

    original_query_text = query.text

    retrieval_query = _rewrite_retrieval_query(
        query=query,
        query_rewriter=query_rewriter,
    )

    reranking_enabled = (
        settings.RAG_RERANKER_ENABLED
    )

    candidate_depth = (
        settings.RERANKER_CANDIDATE_DEPTH
    )

    if settings.KNOWLEDGE_LEXICAL_FALLBACK_ENABLED:
        if settings.EMBEDDING_PROVIDER == "deterministic":
            return _lexical_evidence_fallback(db=db, query=retrieval_query)
        if (
            settings.KNOWLEDGE_SKIP_DENSE_WHEN_UNINDEXED_ENABLED
            and settings.EMBEDDING_PROVIDER == "remote_onnx"
            and not scope_has_current_dense_vectors(
                db=db, query=retrieval_query,
            )
        ):
            # If no current 384D vector exists for THIS owner's requested
            # documents/roles, calling a sleeping worker cannot retrieve
            # any dense evidence. Use existing grounded lexical evidence
            # immediately. Explicit min_similarity still returns [].
            logger.info(
                "knowledge_dense_index_empty fallback=lexical"
            )
            return _lexical_evidence_fallback(db=db, query=retrieval_query)
        try:
            return _retrieve_with_optional_reranking(
                db=db,
                retrieval_query=retrieval_query,
                original_query_text=original_query_text,
                reranker=reranker,
                reranking_enabled=reranking_enabled,
                candidate_depth=candidate_depth,
            )
        except (
            EmbeddingProviderRequestError, EmbeddingProviderQuotaError,
            EmbeddingValidationError, EmbeddingProviderNotFoundError,
            RetrievalProviderError,
        ):
            logger.warning("knowledge_dense_provider_unavailable fallback=lexical")
            return _lexical_evidence_fallback(db=db, query=retrieval_query)
    return _retrieve_with_optional_reranking(
        db=db, retrieval_query=retrieval_query,
        original_query_text=original_query_text,
        reranker=reranker,
        reranking_enabled=reranking_enabled,
        candidate_depth=candidate_depth,
    )


def _retrieve_with_optional_reranking(
    *, db: Session, retrieval_query: RetrievalQuery,
    original_query_text: str, reranker: RerankerProvider | None,
    reranking_enabled: bool, candidate_depth: int,
) -> list[RetrievalHit]:
    if not reranking_enabled or retrieval_query.top_k > candidate_depth:
        return search_hybrid_chunks(db=db, query=retrieval_query)

    try:
        active_reranker = (
            reranker
            or create_configured_reranker()
        )

    except RerankerError as exc:
        logger.warning(
            "reranker_config_failed "
            "fallback=hybrid "
            "error_type=%s",
            type(exc).__name__,
        )
        return search_hybrid_chunks(
            db=db,
            query=retrieval_query,
        )

    return search_reranked_chunks(
        db=db,
        query=retrieval_query,
        reranker=active_reranker,
        candidate_depth=candidate_depth,
        fallback_on_error=True,
        reranker_query_text=(
            original_query_text
        ),
    )


INSUFFICIENT_EVIDENCE_MESSAGE = (
    "I could not find enough evidence in "
    "the available documents to answer "
    "this question."
)


@dataclass(frozen=True, slots=True)
class RAGAnswerResult:
    question: str
    answer_text: str

    is_refusal: bool

    provider_name: str
    model_name: str
    response_id: str | None

    citations: tuple[EvidenceSource, ...]
    citation_count: int

    retrieved_count: int
    context_source_count: int
    skipped_evidence_count: int
    evidence_was_truncated: bool

    evidence_tokens: int

    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None


def answer_question(
    *,
    db: Session,
    user_id: str,
    question: str,
    retrieval_question: str | None = None,
    top_k: int = 8,
    document_ids: tuple[str, ...] = (),
    chunk_roles: tuple[str, ...] = (
        "content",
        "summary",
    ),
    min_similarity: float | None = None,
    max_context_tokens: int = 2_400,
    max_source_tokens: int = 700,
    max_sources: int = 8,
    provider: LLMProvider | None = None,
    grounding_verifier: GroundingVerifier | None = None,
    reranker: RerankerProvider | None = None,
    query_rewriter: QueryRewriter | None = None,
    precomputed_hits: list[RetrievalHit] | None = None,
) -> RAGAnswerResult:
    cleaned_question = question.strip()

    cleaned_retrieval_question = (
        retrieval_question.strip()
        if retrieval_question is not None
        else cleaned_question
    )

    if not cleaned_retrieval_question:
        cleaned_retrieval_question = (
            cleaned_question
        )

    active_provider = (
        provider
        or with_cloudflare_fallback(create_configured_llm_provider())
    )

    retrieval_started = time.perf_counter()
    if precomputed_hits is None:
        hits = _retrieve_rag_hits(
            db=db,
            query=RetrievalQuery(
                user_id=user_id,
                text=cleaned_retrieval_question,
                top_k=top_k,
                document_ids=document_ids,
                chunk_roles=chunk_roles,
                min_similarity=min_similarity,
            ),
            reranker=reranker,
            query_rewriter=query_rewriter,
        )
    else:
        # Agent retrieval is already owner-scoped and bounded. Reuse those
        # hits so the final synthesis does not silently perform a second,
        # unrelated search or bypass the agent's tool trace.
        hits = list(precomputed_hits)

    retrieval_ms = (time.perf_counter() - retrieval_started) * 1000
    context_started = time.perf_counter()
    evidence_context = build_evidence_context(
        hits=hits,
        config=EvidenceContextConfig(
            max_context_tokens=(
                max_context_tokens
            ),
            max_source_tokens=(
                max_source_tokens
            ),
            max_sources=max_sources,
            balance_source_budget=True,
            min_similarity=(
                min_similarity
                if min_similarity is not None
                else -1.0
            ),
            include_roles=chunk_roles,
        ),
    )

    context_ms = (time.perf_counter() - context_started) * 1000

    if not evidence_context.has_evidence:
        logger.info(
            "rag_stage_latency_ms retrieval=%.2f context=%.2f "
            "generation=0.00 citation=0.00 verifier=0.00 repair=0.00 "
            "verifier_calls=0 repair_calls=0 refused=true",
            retrieval_ms, context_ms,
        )
        return RAGAnswerResult(
            question=cleaned_question,
            answer_text=(
                INSUFFICIENT_EVIDENCE_MESSAGE
            ),
            is_refusal=True,
            provider_name=(
                active_provider
                .info
                .provider_name
            ),
            model_name=(
                active_provider
                .info
                .model_name
            ),
            response_id=None,
            citations=(),
            citation_count=0,
            retrieved_count=len(hits),
            context_source_count=0,
            skipped_evidence_count=(
                evidence_context
                .skipped_count
            ),
            evidence_was_truncated=(
                evidence_context
                .was_truncated
            ),
            evidence_tokens=0,
            input_tokens=None,
            output_tokens=None,
            total_tokens=None,
        )

    generation_started = time.perf_counter()
    draft = generate_grounded_answer_draft(
        question=cleaned_question,
        evidence_context=evidence_context,
        provider=active_provider,
    )

    generation_ms = (time.perf_counter() - generation_started) * 1000
    citation_ms = 0.0
    verifier_ms = 0.0
    repair_ms = 0.0
    verifier_calls = 0
    repair_calls = 0
    terminal_refusal_normalized = False

    active_grounding_verifier = (
        grounding_verifier
    )

    if (
        active_grounding_verifier is None
        and settings.RAG_GROUNDING_VERIFIER_ENABLED
    ):
        active_grounding_verifier = (
            LLMGroundingVerifier(
                provider=active_provider,
            )
        )

    for validation_attempt in range(3):
        # The blocking provider has returned a complete draft. An explicit
        # terminal refusal needs no costly repair; discard its entire prefix.
        normalized = normalize_terminal_refusal(draft)
        terminal_refusal_normalized |= normalized is not draft
        draft = normalized
        try:
            validation_started = time.perf_counter()
            try:
                validated = (
                    validate_grounded_answer_draft(
                        draft
                    )
                )
            finally:
                citation_ms += (time.perf_counter() - validation_started) * 1000

            if (
                not validated.is_refusal
                and active_grounding_verifier
                is not None
            ):
                verify_started = time.perf_counter()
                verifier_calls += 1
                try:
                    active_grounding_verifier.verify(
                        answer=validated,
                    )
                finally:
                    verifier_ms += (time.perf_counter() - verify_started) * 1000

            break

        except (
            CitationValidationError,
            UnsupportedGroundingError,
        ):
            if validation_attempt >= 2:
                safe_refusal_draft = replace(
                    draft,
                    answer_text=(
                        INSUFFICIENT_EVIDENCE_SENTINEL
                    ),
                )

                validation_started = time.perf_counter()
                try:
                    validated = (
                        validate_grounded_answer_draft(
                            safe_refusal_draft
                        )
                    )
                finally:
                    citation_ms += (time.perf_counter() - validation_started) * 1000
                break

            repair_started = time.perf_counter()
            repair_calls += 1
            try:
                draft = repair_grounded_answer_draft(
                    draft=draft,
                    evidence_context=evidence_context,
                    provider=active_provider,
                )
            finally:
                repair_ms += (time.perf_counter() - repair_started) * 1000

    if validated.is_refusal:
        answer_text = (
            INSUFFICIENT_EVIDENCE_MESSAGE
        )

        citations: tuple[
            EvidenceSource,
            ...,
        ] = ()

    else:
        answer_text = (
            validated.answer_text
        )

        citations = (
            validated.cited_sources
        )

    # Log only numerical costs; never question, evidence, answer, user IDs,
    # or source names. This is a backend blocking-RAG stage breakdown,
    # NOT the first-token latency of the independent normal chat SSE path.
    logger.info(
        "rag_stage_latency_ms retrieval=%.2f context=%.2f "
        "generation=%.2f citation=%.2f verifier=%.2f repair=%.2f "
        "verifier_calls=%d repair_calls=%d refused=%s terminal_refusal_normalized=%s",
        retrieval_ms, context_ms, generation_ms, citation_ms,
        verifier_ms, repair_ms, verifier_calls, repair_calls,
        str(validated.is_refusal).lower(),
        str(terminal_refusal_normalized).lower(),
    )
    return RAGAnswerResult(
        question=cleaned_question,
        answer_text=answer_text,
        is_refusal=validated.is_refusal,
        provider_name=(
            validated.provider_name
        ),
        model_name=validated.model_name,
        response_id=draft.response_id,
        citations=citations,
        citation_count=(
            validated.citation_count
        ),
        retrieved_count=len(hits),
        context_source_count=len(
            evidence_context.sources
        ),
        skipped_evidence_count=(
            evidence_context.skipped_count
        ),
        evidence_was_truncated=(
            evidence_context.was_truncated
        ),
        evidence_tokens=(
            evidence_context
            .estimated_tokens
        ),
        input_tokens=draft.input_tokens,
        output_tokens=draft.output_tokens,
        total_tokens=draft.total_tokens,
    )
