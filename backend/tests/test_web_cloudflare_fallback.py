"""No-network checks for web-only Cloudflare fallback, with no third-provider retry."""
from unittest.mock import Mock
import pytest

from app.llms.cloudflare_fallback import CloudflareFallback
from app.llms.types import LLMGeneration, LLMProviderRateLimitError, LLMProviderRequestError
from app.services import web_research_service as web


def _call(primary, *, allow=True):
    return web._generate_with_web_rate_limit_fallback(
        llm=primary, instructions="Use public evidence only.",
        input_text='{"retrieved_public_evidence": []}', allow_alternate=allow,
    )


def test_cloudflare_web_synthesis_keeps_same_fallback_for_citation_repair(monkeypatch):
    primary, fallback = Mock(), Mock()
    primary.generate.side_effect = LLMProviderRateLimitError("synthetic throttle")
    fallback.generate.return_value = LLMGeneration(
        "Public claim [W1].", "cloudflare", "@cf/openai/gpt-oss-20b",
    )
    wrapper = CloudflareFallback(primary, fallback)
    monkeypatch.setattr(web, "with_cloudflare_fallback", lambda llm, **kw: wrapper)
    alternate = Mock(side_effect=AssertionError("No third provider"))
    monkeypatch.setattr(web, "create_bounded_web_fallback_provider", alternate)
    generation, active = _call(primary)
    assert generation.provider_name == "cloudflare"
    assert active is wrapper and wrapper.fallback_used
    active.generate(instructions="Repair", input_text="Public evidence")
    assert primary.generate.call_count == 1 and fallback.generate.call_count == 2
    alternate.assert_not_called()


@pytest.mark.parametrize("failure", [LLMProviderRateLimitError("synthetic"), LLMProviderRequestError("synthetic")])
def test_failed_cloudflare_degrades_to_sources_without_third_provider(monkeypatch, failure):
    primary, fallback = Mock(), Mock()
    primary.generate.side_effect = LLMProviderRateLimitError("synthetic")
    fallback.generate.side_effect = failure
    wrapper = CloudflareFallback(primary, fallback)
    monkeypatch.setattr(web, "with_cloudflare_fallback", lambda llm, **kw: wrapper)
    alternate = Mock(side_effect=AssertionError("No third provider"))
    monkeypatch.setattr(web, "create_bounded_web_fallback_provider", alternate)
    generation, active = _call(primary)
    assert generation is None and active is wrapper
    assert primary.generate.call_count == 1 and fallback.generate.call_count == 1
    alternate.assert_not_called()


def test_injected_provider_never_wrapped(monkeypatch):
    primary = Mock()
    primary.generate.return_value = LLMGeneration("Claim [W1].", "test", "test")
    factory = Mock(side_effect=AssertionError("Injected provider must not be wrapped"))
    monkeypatch.setattr(web, "with_cloudflare_fallback", factory)
    generation, active = _call(primary, allow=False)
    assert generation.provider_name == "test" and active is primary
    factory.assert_not_called()
