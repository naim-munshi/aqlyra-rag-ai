"""Cross-domain Converse behavior: routing, failure, privacy, consistency.

Synthetic cases exercise real decision code, not actual model intelligence.
No provider credentials, paid network calls, or private data.
"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services import chat_service, smart_web_router
from app.services.auto_web_research_service import choose_web_mode
from app.services.web_research_service import WebResearchUnavailable, WebResearchEvidenceError


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    monkeypatch.setattr(smart_web_router.settings, "WEB_RESEARCH_ENABLED", True)
    monkeypatch.setattr(smart_web_router.settings, "TAVILY_API_KEY", "synthetic-only")
    monkeypatch.setattr(smart_web_router.settings, "LLM_PROVIDER", "deterministic")


class NoModel:
    def generate(self, **kwargs):
        pytest.fail("Deterministic decision should not need a classifier model")


@pytest.mark.parametrize("question,expected", [
    ("What is the capital of France?", None),
    ("What is photosynthesis?", None),
    ("Explain binary search", None),
    ("How does a transistor work?", None),
    ("What is the difference between RAM and ROM?", None),
    ("Who wrote Hamlet?", None),
    ("What is 12 times 15?", None),
    ("Translate today's news into Japanese", None),
    ("Write an email about today's meeting", None),
    ("Rewrite this current policy in plain English", None),
    ("Summarize the following latest news", None),
    ("What is 2026 divided by 2?", None),
    ("What were the major news events in 2026?", "search"),
    ("How to eat", None),
    ("Get to gym", None),
    ("100 JPY to USD", "search"),
    ("usd to bdt", "search"),
    ("What are the 2028 university admissions?", "search"),
    ("What is the weather in Tokyo?", "search"),
    ("Tokyo weather", "search"),
    ("JPY to USD", "search"),
    ("Toyota stock price", "search"),
    ("What are the latest AI developments?", "search"),
    ("What are the current visa requirements?", "search"),
    ("Who is the current president of France?", "search"),
    ("Japan PM name", "search"),
    ("Tell me about Japan PM", "search"),
    ("বাংলাদেশের বর্তমান খবর কী?", "search"),
    ("最新のAIニュースを教えて", "search"),
    ("দুই যোগ দুই কত?", None),
    ("日本の首都はどこですか？", None),
    ("What are the latest results in my uploaded file?", None),
    ("Who is the current president of France? Do not use web.", None),
    ("Who is the current prime minister of Japan? Don't search", None),
    ("What is the current weather? No web.", None),
])
def test_repeatable_cross_domain_routing(question, expected):
    assert [smart_web_router.route_web_request(question, provider=NoModel())
            for _ in range(3)] == [expected] * 3


def test_explicit_user_search_beats_offline_task_and_off_beats_everything():
    assert choose_web_mode("Translate this and search the web", "auto") == "search"
    assert smart_web_router.route_web_request("Japan PM name", "off", provider=NoModel()) is None
    assert smart_web_router.route_web_request("Current news? No web.", "on", provider=NoModel()) is None


@pytest.mark.parametrize("error", [WebResearchUnavailable, WebResearchEvidenceError])
@pytest.mark.parametrize("question", ["What is the latest news?", "今日のニュースは？", "আজকের খবর কী?"])
def test_auto_web_failure_returns_honest_reply_without_model_or_fake_sources(monkeypatch, error, question):
    def fail(**kwargs):
        raise error("synthetic transport failure")
    monkeypatch.setattr(chat_service, "generate_web_chat_reply", fail)
    monkeypatch.setattr(chat_service, "generate_normal_chat_reply",
                        lambda **kwargs: pytest.fail("Do not guess live facts with a model"))
    db = Mock()
    # Model an actual empty conversation history for the local follow-up resolver.
    db.scalars.return_value.all.return_value = []
    args = dict(db=db, conversation=SimpleNamespace(mode="normal", id="c", user_id="u"),
                message=question, routed_web_mode="search")
    result = chat_service.execute_chat_turn(**args, web_mode="auto")
    assert result.content
    assert result.is_refusal
    assert result.provider_name == "aqlyra-web-unavailable"
    assert result.citations == ()
    assert "[W1]" not in result.content and "http" not in result.content
    with pytest.raises(error):
        chat_service.execute_chat_turn(**args, web_mode="on")
