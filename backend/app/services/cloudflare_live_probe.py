"""Opt-in, bounded startup probe; only fictional evidence, no user data or DB."""
import logging

from app.config.settings import settings
from app.llms.cloudflare_fallback import (
    CloudflareFallback, CloudflareTextProvider,
)
from app.llms.types import LLMProviderInfo, LLMProviderRateLimitError
from app.rag import (
    EvidenceContext, EvidenceSource, generate_grounded_answer_draft,
    validate_grounded_answer_draft,
)
from app.rag.grounding_verifier import LLMGroundingVerifier

logger = logging.getLogger(__name__)


class SyntheticThrottledPrimary:
    """No Groq network request; simulate one rate limit only for this probe."""
    info = LLMProviderInfo("groq", "openai/gpt-oss-20b", 512)

    def generate(self, *, instructions, input_text):
        raise LLMProviderRateLimitError("synthetic rate limit")

    def stream(self, *, instructions, input_text):
        raise LLMProviderRateLimitError("synthetic rate limit")
        yield  # pragma: no cover


def run_cloudflare_live_probe() -> bool:
    if not settings.CLOUDFLARE_SYNTHETIC_PROBE_ON_STARTUP:
        return False
    if settings.CLOUDFLARE_LLM_FALLBACK_ENABLED:
        logger.warning("cloudflare_probe status=SKIP reason=fallback_already_enabled")
        return False
    stage = "credential_and_generation"
    try:
        provider = CloudflareFallback(
            SyntheticThrottledPrimary(),
            CloudflareTextProvider(
                account_id=settings.CLOUDFLARE_ACCOUNT_ID,
                api_token=settings.CLOUDFLARE_AI_API_TOKEN,
                max_output_tokens=512,
                timeout_seconds=20,
            ),
        )
        content = "Fictional project Cedar-Probe has exactly 17 approved chairs."
        source = EvidenceSource(
            source_id="S1", chunk_id="synthetic-chunk", document_id="synthetic-doc",
            original_filename="synthetic.txt", parent_chunk_id=None,
            chunk_role="content", chunk_level=0, chunk_index=0,
            source_label="Synthetic evidence", section_path=(),
            start_page=None, end_page=None, similarity_score=1.0,
            content=content, was_truncated=False,
        )
        evidence = EvidenceContext(
            text="[S1] synthetic.txt\n" + content,
            sources=(source,), estimated_tokens=30,
            skipped_count=0, was_truncated=False,
        )
        draft = generate_grounded_answer_draft(
            question="How many chairs were approved? Answer briefly with a source citation.",
            evidence_context=evidence, provider=provider,
        )
        stage = "citation"
        validated = validate_grounded_answer_draft(draft)
        if (
            draft.provider_name != "cloudflare" or not provider.fallback_used
            or "17" not in draft.answer_text
            or not validated.cited_sources
            or validated.cited_sources[0].document_id != "synthetic-doc"
        ):
            logger.warning("cloudflare_probe status=FAIL stage=citation")
            return False
        stage = "grounding"
        LLMGroundingVerifier(provider=provider).verify(answer=validated)
        stage = "abstention"
        unknown = generate_grounded_answer_draft(
            question="What is the approved budget for the project in 2099?",
            evidence_context=evidence, provider=provider,
        )
        if not unknown.indicates_insufficient_evidence:
            logger.warning("cloudflare_probe status=FAIL stage=abstention")
            return False
    except Exception as exc:
        logger.warning("cloudflare_probe status=FAIL stage=%s error_type=%s", stage, type(exc).__name__)
        return False
    logger.info("cloudflare_probe status=PASS synthetic_fallback=true citation=true grounding=true abstention=true")
    return True
