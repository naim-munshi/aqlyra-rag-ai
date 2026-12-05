"""Opt-in same-model Cloudflare Workers AI fallback for user-facing text.

No retrieval, persistence, tool execution, or data logging occurs here.
A fallback is allowed only on a primary 429, before streamed output.
"""
from collections.abc import Iterator
from hashlib import sha256
from math import ceil
import re
from threading import Lock
from time import monotonic
from typing import Any

from app.config.settings import settings
from app.llms.groq_provider import GroqLLMProvider
from app.llms.openai_provider import (
    OpenAILLMProvider, _classified_request_error, _optional_integer, _read_value,
)
from app.llms.types import (
    LLMGeneration, LLMProvider, LLMProviderRateLimitError,
    LLMProviderResponseError, LLMStreamEvent, LLMValidationError,
)

PRIMARY_MODEL = "openai/gpt-oss-20b"
FALLBACK_MODEL = "@cf/openai/gpt-oss-20b"
_lock = Lock()
_cooldowns: dict[str, float] = {}


class CloudflareTextProvider(OpenAILLMProvider):
    """Fixed Cloudflare host and model; no tool calls, automatic retries or raw reasoning."""

    def __init__(self, *, account_id: str, api_token: str,
                 max_output_tokens: int, timeout_seconds: float,
                 client: Any | None = None):
        if not re.fullmatch(r"[0-9a-fA-F]{32}", account_id):
            raise LLMValidationError("Invalid Cloudflare account ID")
        self._key = sha256((account_id + "\\0" + api_token).encode()).hexdigest()
        # Test clients do not share production cooldown state.
        self._shared = client is None
        self._deadline = 0.0
        super().__init__(
            api_key=api_token, model=FALLBACK_MODEL,
            max_output_tokens=max_output_tokens, timeout_seconds=timeout_seconds,
            max_retries=0, client=client, provider_name="cloudflare",
            provider_label="Cloudflare", api_key_name="CLOUDFLARE_AI_API_TOKEN",
            base_url=f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1",
            send_store=False,
        )

    def check_available(self):
        with _lock:
            deadline = _cooldowns.get(self._key, 0.0) if self._shared else self._deadline
        remaining = deadline - monotonic()
        if remaining > 0:
            raise LLMProviderRateLimitError(
                "Cloudflare rate limit cooldown active", retry_after_seconds=ceil(remaining),
            )

    def generate(self, *, instructions: str, input_text: str) -> LLMGeneration:
        if not instructions.strip() or not input_text.strip():
            raise LLMValidationError("LLM instructions and input cannot be empty")
        self.check_available()
        try:
            response = self._client.chat.completions.create(
                model=FALLBACK_MODEL,
                messages=[
                    {"role": "system", "content": instructions},
                    {"role": "user", "content": input_text},
                ],
                max_tokens=self.info.max_output_tokens,
                stream=False,
            )
        except Exception as exc:
            error = _classified_request_error(exc, "Cloudflare", "response generation")
            if isinstance(error, LLMProviderRateLimitError):
                delay = max(30, error.retry_after_seconds or 0)
                with _lock:
                    now = monotonic()
                    deadline = now + delay
                    if self._shared:
                        for key in list(_cooldowns):
                            if _cooldowns[key] <= now:
                                del _cooldowns[key]
                        deadline = max(deadline, _cooldowns.get(self._key, 0.0))
                        _cooldowns[self._key] = deadline
                    else:
                        self._deadline = max(deadline, self._deadline)
                        deadline = self._deadline
                    error.retry_after_seconds = max(1, ceil(deadline - now))
            raise error from exc

        choices = _read_value(response, "choices", []) or []
        if len(choices) != 1 or _read_value(choices[0], "finish_reason") != "stop":
            raise LLMProviderResponseError("Cloudflare returned an incomplete answer")
        message = _read_value(choices[0], "message")
        content = _read_value(message, "content")
        if (
            _read_value(message, "tool_calls")
            or not isinstance(content, str)
            or not content.strip()
        ):
            raise LLMProviderResponseError("Cloudflare returned no usable text")
        usage = _read_value(response, "usage")
        response_id = _read_value(response, "id")
        return LLMGeneration(
            text=content.strip(), provider_name=self.info.provider_name,
            model_name=self.info.model_name,
            response_id=str(response_id) if response_id is not None else None,
            input_tokens=_optional_integer(_read_value(usage, "prompt_tokens")),
            output_tokens=_optional_integer(_read_value(usage, "completion_tokens")),
            total_tokens=_optional_integer(_read_value(usage, "total_tokens")),
        )

    def stream(self, *, instructions: str, input_text: str) -> Iterator[LLMStreamEvent]:
        # Buffer fallback output for the first rollout, avoiding mixed provider
        # fragments, reasoning leaks or retry after an incomplete response.
        generation = self.generate(instructions=instructions, input_text=input_text)
        yield LLMStreamEvent(event_type="delta", delta_text=generation.text)
        yield LLMStreamEvent(event_type="complete", generation=generation)


class CloudflareFallback:
    """One request-scoped switch, sticky for generation and citation verification."""

    def __init__(self, primary: LLMProvider, fallback: CloudflareTextProvider):
        self.primary = primary
        self.fallback = fallback
        self.fallback_used = False
        self.generation_count = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.usage_complete = True
        self.generation_providers: set[str] = set()

    @property
    def info(self):
        return (self.fallback if self.fallback_used else self.primary).info

    def check_available(self):
        if not self.fallback_used:
            try:
                if isinstance(self.primary, GroqLLMProvider):
                    self.primary.check_available()
                return
            except LLMProviderRateLimitError:
                self.fallback_used = True
        self.fallback.check_available()

    def _record(self, generation):
        self.generation_count += 1
        self.generation_providers.add(generation.provider_name)
        if (
            generation.input_tokens is None or generation.output_tokens is None
            or generation.input_tokens < 0 or generation.output_tokens < 0
        ):
            self.usage_complete = False
        self.input_tokens += max(0, generation.input_tokens or 0)
        self.output_tokens += max(0, generation.output_tokens or 0)

    def generate(self, *, instructions: str, input_text: str):
        if not self.fallback_used:
            try:
                result = self.primary.generate(instructions=instructions, input_text=input_text)
            except LLMProviderRateLimitError:
                self.fallback_used = True
            else:
                self._record(result)
                return result
        result = self.fallback.generate(instructions=instructions, input_text=input_text)
        self._record(result)
        return result

    def stream(self, *, instructions: str, input_text: str):
        emitted = False
        if not self.fallback_used:
            try:
                for event in self.primary.stream(instructions=instructions, input_text=input_text):
                    # Never retry once any event was emitted, even a partial delta.
                    emitted = True
                    if event.generation is not None:
                        self._record(event.generation)
                    yield event
                return
            except LLMProviderRateLimitError:
                if emitted:
                    raise
                self.fallback_used = True
        for event in self.fallback.stream(instructions=instructions, input_text=input_text):
            if event.generation is not None:
                self._record(event.generation)
            yield event


def with_cloudflare_fallback(
    provider: LLMProvider, *, timeout_seconds: float | None = None,
) -> LLMProvider:
    # Preserve injected, deterministic, high-quality-tier, web and other
    # providers. Only the explicitly opted-in same Groq model is eligible.
    if (
        not settings.CLOUDFLARE_LLM_FALLBACK_ENABLED
        or not isinstance(provider, GroqLLMProvider)
        or provider.info.model_name != PRIMARY_MODEL
    ):
        return provider
    return CloudflareFallback(
        provider,
        CloudflareTextProvider(
            account_id=settings.CLOUDFLARE_ACCOUNT_ID,
            api_token=settings.CLOUDFLARE_AI_API_TOKEN,
            max_output_tokens=provider.info.max_output_tokens,
            timeout_seconds=min(
                settings.LLM_TIMEOUT_SECONDS, 20.0,
                timeout_seconds if timeout_seconds is not None else 20.0,
            ),
        ),
    )
