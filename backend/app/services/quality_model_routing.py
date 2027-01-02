"""Opt-in single-call model selection for substantive normal-chat requests.

The preceding user turn can inform an explicit follow-up locally. No text
is sent to a classifier or a new provider by this module.
Disabled by default. Keep the existing configured model for all other turns.
"""
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.config.settings import Settings, settings
from app.llms import (
    LLMProvider,
    create_configured_llm_provider,
    create_llm_provider,
)


_COMPLEX_REQUEST = re.compile(
    r"\b(?:analy[sz]e|comparison|compare|evaluate|"
    r"trade[ -]?offs?|architecture|root cause|debug|"
    r"troubleshoot|roadmap|strategic plan|"
    r"step[ -]by[ -]step|deep review|deep research)\b"
    r"|\b(?:tulona|bishleshon|bisleshon)\s+(?:koro|korun|kore|kro)\b"
    r"|ধাপে\s+ধাপে|段階的に(?:解説|説明|検討)"
    r"|তুলনা|বিশ্লেষণ|পরিকল্পনা|আর্কিটেকচার|সমস্যার কারণ|রোডম্যাপ"
    r"|比較|分析|設計|原因調査|改善計画|アーキテクチャ",
    re.IGNORECASE,
)

# A production quality-tier allowlist avoids arbitrary model strings from
# silently creating unsupported provider requests or paid provider changes.
_ALLOWED_GROQ_QUALITY_MODELS = frozenset({
    "openai/gpt-oss-120b",
})


class _Turn(Protocol):
    @property
    def role(self) -> str: ...

    @property
    def content(self) -> str: ...


_RECHECK = re.compile(
    r"(?:are you sure|double[ -]?check(?: (?:it|that|this))?|go deeper|check again"
    r"|aro (?:deeply|details?)(?: (?:koro|kro|bolo|dekho))?|(?:abar|abr) (?:check|verify) (?:koro|kro|korun)"
    r"|আবার (?:যাচাই করো|দেখো)|আরও গভীরভাবে (?:করো|দেখো)|আবার চেক করো"
    r"|(?:もう一度|再度)確認して(?:ください)?|もっと詳しく(?:教えて)?)"
    r"[?？!。.।]*", re.IGNORECASE,
)


def is_complex_request(message: str, *, history: Sequence[_Turn] = ()) -> bool:
    """Conservative explicit-intent classifier, no user-data disclosure."""
    if not isinstance(message, str) or len(message) > 12_000:
        return False
    if _COMPLEX_REQUEST.search(message):
        return True
    if len(message) > 100 or not _RECHECK.fullmatch(message.strip()) or len(history) < 2:
        return False
    # Only use the immediately preceding complete pair. Never classify
    # assistant output, scan older subjects or concatenate history into a query.
    user, answer = history[-2], history[-1]
    return (user.role == "user" and answer.role == "assistant"
            and is_complex_request(user.content))


@dataclass(frozen=True, slots=True)
class ConverseProfile:
    """Inference settings only. Credentials, transports and tools are never shared."""

    model: str
    max_output_tokens: int
    reasoning_effort: str | None


def quality_profile(message: str, config: Settings, *, history: Sequence[_Turn] = ()) -> ConverseProfile | None:
    model = config.LLM_QUALITY_MODEL.strip()
    if (
        config.LLM_QUALITY_ROUTING_ENABLED
        and config.LLM_PROVIDER == "groq"
        and model in _ALLOWED_GROQ_QUALITY_MODELS
        and model != config.LLM_MODEL
        and is_complex_request(message, history=history)
    ):
        return ConverseProfile(model, config.LLM_QUALITY_MAX_OUTPUT_TOKENS, "medium")
    return None


def guest_converse_profile(message: str, config: Settings, *, history: Sequence[_Turn] = ()) -> ConverseProfile:
    # Never forward a different provider's model identifier to Groq.
    if config.LLM_PROVIDER != "groq":
        return ConverseProfile(config.GUEST_GROQ_MODEL.strip(), 400, None)
    return quality_profile(message, config, history=history) or ConverseProfile(
        config.LLM_MODEL,
        min(config.LLM_MAX_OUTPUT_TOKENS, 2_048),
        config.LLM_REASONING_EFFORT or None,
    )


def select_provider_for_normal_chat(
    *,
    message: str,
    provider: LLMProvider | None = None,
    history: Sequence[_Turn] = (),
) -> LLMProvider:
    """Return exactly one configured provider; never call a second LLM.

    An injected test provider is authoritative. All other traffic retains
    the original configured provider unless the feature is explicitly
    enabled, the selected model is allowlisted, and the user clearly asks
    a complex task. Upstream rate limits still apply.
    """
    if provider is not None:
        return provider

    profile = quality_profile(message, settings, history=history)
    if profile is None or not settings.GROQ_API_KEY.strip():
        return create_configured_llm_provider()

    return create_llm_provider(
        provider_name="groq",
        model_name=profile.model,
        api_key=settings.GROQ_API_KEY,
        max_output_tokens=profile.max_output_tokens,
        timeout_seconds=settings.LLM_TIMEOUT_SECONDS,
        # Repeating rate-limited requests can multiply daily free-tier use.
        max_retries=0,
        reasoning_effort=profile.reasoning_effort,
    )
