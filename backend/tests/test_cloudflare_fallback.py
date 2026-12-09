"""Synthetic regression tests: no live keys, real documents or network calls."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.llms.cloudflare_fallback import (
    CloudflareFallback, CloudflareTextProvider, FALLBACK_MODEL, with_cloudflare_fallback,
)
from app.llms.types import (
    LLMGeneration, LLMProviderInfo, LLMProviderRateLimitError,
    LLMProviderRequestError, LLMProviderResponseError, LLMStreamEvent,
)


def cloudflare():
    create = Mock(return_value={
        "id": "synthetic",
        "choices": [{"finish_reason": "stop", "message": {
            "content": "Cited answer [S1]", "reasoning_content": "PRIVATE REASONING",
        }}],
        "usage": {"prompt_tokens": 40, "completion_tokens": 12, "total_tokens": 52},
    })
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    provider = CloudflareTextProvider(
        account_id="a" * 32, api_token="synthetic", max_output_tokens=100,
        timeout_seconds=2, client=client,
    )
    return provider, create


def primary():
    p = Mock()
    p.info = LLMProviderInfo("groq", "openai/gpt-oss-20b", 100)
    p.generate.return_value = LLMGeneration(
        "Primary answer [S1]", "groq", "openai/gpt-oss-20b",
        input_tokens=30, output_tokens=10,
    )
    return p


def test_primary_success_does_not_send_context_to_cloudflare():
    p, (f, call) = primary(), cloudflare()
    router = CloudflareFallback(p, f)
    result = router.generate(instructions="strict", input_text="private evidence")
    assert result.provider_name == "groq"
    assert not router.fallback_used
    call.assert_not_called()


def test_429_switch_preserves_prompt_citations_and_usage_sticks():
    p, (f, call) = primary(), cloudflare()
    router = CloudflareFallback(p, f)
    router.generate(instructions="strict", input_text="owner-scoped evidence")
    p.generate.side_effect = LLMProviderRateLimitError("rate limit")
    result = router.generate(instructions="verify", input_text="owner-scoped evidence")
    assert result.text == "Cited answer [S1]"
    assert result.provider_name == "cloudflare"
    assert result.model_name == FALLBACK_MODEL
    assert call.call_args.kwargs["messages"] == [
        {"role": "system", "content": "verify"},
        {"role": "user", "content": "owner-scoped evidence"},
    ]
    assert call.call_args.kwargs["max_tokens"] == 100
    assert "tools" not in call.call_args.kwargs
    router.generate(instructions="repair", input_text="same evidence")
    assert p.generate.call_count == 2
    assert router.input_tokens == 110 and router.output_tokens == 34
    assert router.generation_providers == {"groq", "cloudflare"}


def test_non_throttle_error_is_not_rerouted():
    p, (f, call) = primary(), cloudflare()
    p.generate.side_effect = LLMProviderRequestError("auth failed")
    with pytest.raises(LLMProviderRequestError):
        CloudflareFallback(p, f).generate(instructions="strict", input_text="private")
    call.assert_not_called()


def test_stream_switches_only_before_any_output():
    p, (f, call) = primary(), cloudflare()
    p.stream.side_effect = LLMProviderRateLimitError("rate limit")
    events = list(CloudflareFallback(p, f).stream(instructions="strict", input_text="q"))
    assert [event.event_type for event in events] == ["delta", "complete"]
    assert events[-1].generation.provider_name == "cloudflare"
    call.assert_called_once()


def test_stream_never_switches_after_partial_text():
    p, (f, call) = primary(), cloudflare()
    def broken(**kwargs):
        yield LLMStreamEvent(event_type="delta", delta_text="partial")
        raise LLMProviderRateLimitError("rate limit")
    p.stream.side_effect = broken
    events = CloudflareFallback(p, f).stream(instructions="strict", input_text="q")
    assert next(events).delta_text == "partial"
    with pytest.raises(LLMProviderRateLimitError):
        next(events)
    call.assert_not_called()


def test_incomplete_or_tool_call_answer_is_rejected():
    f, call = cloudflare()
    call.return_value["choices"][0]["finish_reason"] = "length"
    with pytest.raises(LLMProviderResponseError):
        f.generate(instructions="strict", input_text="q")
    call.return_value["choices"][0]["finish_reason"] = "stop"
    call.return_value["choices"][0]["message"]["tool_calls"] = [{"id": "unexpected"}]
    with pytest.raises(LLMProviderResponseError):
        f.generate(instructions="strict", input_text="q")


def test_disabled_config_leaves_existing_provider_unchanged(monkeypatch):
    from app.config.settings import settings
    monkeypatch.setattr(settings, "CLOUDFLARE_LLM_FALLBACK_ENABLED", False)
    p = primary()
    assert with_cloudflare_fallback(p) is p


def test_cloudflare_429_is_cooldown_protected():
    f, call = cloudflare()
    class Synthetic429(Exception):
        status_code = 429
    call.side_effect = Synthetic429("private error content")
    with pytest.raises(LLMProviderRateLimitError) as first:
        f.generate(instructions="strict", input_text="q")
    assert "private error content" not in str(first.value)
    with pytest.raises(LLMProviderRateLimitError):
        f.generate(instructions="strict", input_text="q")
    assert call.call_count == 1
