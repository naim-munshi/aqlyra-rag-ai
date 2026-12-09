from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from openai import OpenAI

from app.llms import request_deadline as deadline
from app.llms.cloudflare_fallback import CloudflareFallback, CloudflareTextProvider
from app.llms.groq_provider import GroqLLMProvider
from app.llms.openai_provider import OpenAILLMProvider
from app.llms.types import LLMProviderRateLimitError, LLMProviderRequestError


@pytest.mark.parametrize("provider_name", ["openai", "groq", "cloudflare"])
def test_agent_model_attempt_uses_remaining_timeout_and_no_sdk_retry(monkeypatch, provider_name):
    attempts = []

    def server(request):
        attempts.append(request)
        return httpx.Response(500, json={"error": {"message": "synthetic failure"}})

    monkeypatch.setattr(deadline, "perf_counter", lambda: 10.0)
    with httpx.Client(transport=httpx.MockTransport(server)) as transport:
        sdk = OpenAI(api_key="synthetic", http_client=transport, timeout=7, max_retries=2)
        if provider_name == "cloudflare":
            provider = CloudflareTextProvider(
                account_id="a" * 32, api_token="synthetic", max_output_tokens=100,
                timeout_seconds=7, client=sdk,
            )
        else:
            factory = GroqLLMProvider if provider_name == "groq" else OpenAILLMProvider
            provider = factory(api_key="synthetic", model="synthetic", timeout_seconds=7, client=sdk)
        with deadline.research_attempt_deadline(11.25):
            with pytest.raises(LLMProviderRequestError):
                provider.generate(instructions="synthetic", input_text="synthetic")

        assert len(attempts) == 1
        assert set(attempts[0].extensions["timeout"].values()) == {1.25}
        assert sdk.max_retries == 2
        assert not transport.is_closed


def test_expired_fallback_does_not_send_a_second_request(monkeypatch):
    clock = SimpleNamespace(now=10.0)
    monkeypatch.setattr(deadline, "perf_counter", lambda: clock.now)
    primary = Mock()
    sdk = Mock()

    def limited(*args, **kwargs):
        clock.now += 1.0
        raise LLMProviderRateLimitError("synthetic rate limit")

    primary.generate.side_effect = limited
    fallback = CloudflareTextProvider(
        account_id="a" * 32, api_token="synthetic", max_output_tokens=100,
        timeout_seconds=7, client=sdk,
    )
    composite = CloudflareFallback(primary, fallback)
    with deadline.research_attempt_deadline(11.0):
        with pytest.raises(deadline.AgentRunDeadlineExceeded, match="ran out of time") as exc:
            composite.generate(instructions="synthetic", input_text="synthetic")
    assert exc.value.phase == "model_attempt"
    primary.generate.assert_called_once()
    assert not sdk.mock_calls


def test_deadline_preserves_shorter_default_and_is_cleared_after_error(monkeypatch):
    monkeypatch.setattr(deadline, "perf_counter", lambda: 10.0)
    sdk = Mock()
    with pytest.raises(RuntimeError, match="sentinel"), deadline.research_attempt_deadline(20.0):
        deadline.scoped_generation_client(sdk, 3.0)
        sdk.with_options.assert_called_once_with(timeout=3.0, max_retries=0)
        raise RuntimeError("sentinel")
    assert deadline.scoped_generation_client(sdk, 3.0) is sdk
