from unittest.mock import Mock

from app.config.settings import settings
from app.llms.types import LLMGeneration
from app.services import cloudflare_live_probe


def test_disabled_probe_never_constructs_provider(monkeypatch):
    monkeypatch.setattr(settings, "CLOUDFLARE_SYNTHETIC_PROBE_ON_STARTUP", False)
    create = Mock()
    monkeypatch.setattr(cloudflare_live_probe, "CloudflareTextProvider", create)
    assert cloudflare_live_probe.run_cloudflare_live_probe() is False
    create.assert_not_called()


def test_probe_uses_only_fixed_synthetic_evidence(monkeypatch):
    monkeypatch.setattr(settings, "CLOUDFLARE_SYNTHETIC_PROBE_ON_STARTUP", True)
    monkeypatch.setattr(settings, "CLOUDFLARE_LLM_FALLBACK_ENABLED", False)
    provider = Mock()
    provider.generate.side_effect = [
        LLMGeneration(text=text, provider_name="cloudflare", model_name="@cf/openai/gpt-oss-20b")
        for text in ("17 chairs [S1].", "SUPPORTED", "INSUFFICIENT_EVIDENCE")
    ]
    monkeypatch.setattr(cloudflare_live_probe, "CloudflareTextProvider", lambda **kw: provider)
    assert cloudflare_live_probe.run_cloudflare_live_probe() is True
    assert provider.generate.call_count == 3
    assert all("synthetic.txt" in call.kwargs["input_text"] for call in provider.generate.call_args_list)


def test_probe_does_not_accept_invented_answer(monkeypatch):
    monkeypatch.setattr(settings, "CLOUDFLARE_SYNTHETIC_PROBE_ON_STARTUP", True)
    monkeypatch.setattr(settings, "CLOUDFLARE_LLM_FALLBACK_ENABLED", False)
    provider = Mock()
    provider.generate.return_value = LLMGeneration(
        text="99 chairs [S1].", provider_name="cloudflare", model_name="@cf/openai/gpt-oss-20b",
    )
    monkeypatch.setattr(cloudflare_live_probe, "CloudflareTextProvider", lambda **kw: provider)
    assert cloudflare_live_probe.run_cloudflare_live_probe() is False
    assert provider.generate.call_count == 1
