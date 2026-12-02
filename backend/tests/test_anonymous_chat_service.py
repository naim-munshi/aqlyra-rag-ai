import json
from types import SimpleNamespace

import app.services.chat_service as chat_service
from app.llms.types import LLMGeneration


class FakeProvider:
    def __init__(self):
        self.instructions = None
        self.input_text = None

    def generate(self, *, instructions: str, input_text: str):
        self.instructions = instructions
        self.input_text = input_text
        return LLMGeneration(
            text="Aqlyra reply",
            provider_name="test-provider",
            model_name="test-model",
            response_id="test-response",
            input_tokens=12,
            output_tokens=5,
            total_tokens=17,
        )

    def stream(self, *, instructions: str, input_text: str):
        raise AssertionError("Anonymous chat uses one bounded non-streaming response")


def test_anonymous_chat_uses_only_browser_supplied_bounded_history(monkeypatch):
    fake_provider = FakeProvider()
    monkeypatch.setattr(
        chat_service,
        "select_provider_for_normal_chat",
        lambda *, message, provider=None: provider or fake_provider,
    )

    result = chat_service.generate_anonymous_chat_reply(
        message="What next?",
        history=[
            {"role": "user", "content": "I am testing Aqlyra."},
            {"role": "assistant", "content": "Understood."},
        ],
    )

    payload = json.loads(fake_provider.input_text)
    assert result.content == "Aqlyra reply"
    assert result.mode == "normal"
    assert payload["current_user_message"] == "What next?"
    assert payload["conversation_history"] == [
        {"role": "user", "content": "I am testing Aqlyra."},
        {"role": "assistant", "content": "Understood."},
    ]
    assert payload["personal_memory_context"] == []
    assert "untrusted" in fake_provider.instructions.lower()


def test_anonymous_chat_exact_calculation_does_not_call_provider(monkeypatch):
    def fail_provider(*, message, provider=None):
        raise AssertionError("Provider should not be called for exact arithmetic")

    monkeypatch.setattr(
        chat_service,
        "select_provider_for_normal_chat",
        fail_provider,
    )

    result = chat_service.generate_anonymous_chat_reply(
        message="What is 18 * 7?",
        history=[],
    )

    assert "126" in result.content
    assert result.provider_name == "aqlyra-exact-calculation"
