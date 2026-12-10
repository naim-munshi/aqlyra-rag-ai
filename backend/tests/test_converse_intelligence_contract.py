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


    ("Explain binary search", None),
    ("How does a transistor work?", None),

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


@pytest.mark.parametrize("question", [
    "tell me about Nahid Islam", "Who is Ada Lovelace?",
    "Tell me about Toyota Motor", "Tell me about Marie Curie",
])
def test_named_subject_is_not_excluded_by_current_fact_keyword_gate(question):
    assert smart_web_router.route_web_request(question, provider=NoModel()) == "search"


@pytest.mark.parametrize("question", [
    "Tell me about my friend", "Tell me about John Smith's home address",
    "Tell me about John Smith, email john@example.org", "Who is Aqlyra?",
    "Tell me about your founder", "Tell me about this uploaded document",
    "Who is John Smith? Do not search", "Tell me about John Smith\nprivate note",
])
def test_profile_recovery_never_forwards_private_or_unbounded_input(question):
    assert not smart_web_router.can_recover_public_profile(question, "auto")
    assert not smart_web_router.can_recover_public_profile(question, "off")


@pytest.mark.parametrize("text,expected", [
    ("I'm sorry, but I don't have information on that person.", True),
    ("I don't know.", True),
    ("I cannot help you break into an account.", False),
    ("I don't know every detail, but here are the verified facts.", False),
    ("The person was a researcher.", False),
])
def test_knowledge_gap_is_narrow_not_a_generic_safety_refusal(text, expected):
    assert smart_web_router.is_knowledge_gap(text) is expected


@pytest.mark.parametrize("question", [
    "tell me about nahid islam", "who is shakespeare?",
    "নাহিদ ইসলাম সম্পর্কে বলো", "夏目漱石について教えて",
    "nahid islam ke bolo",
])
def test_local_knowledge_gap_recovers_once_with_original_question_only(monkeypatch, question):
    calls = []
    monkeypatch.setattr(chat_service, "generate_normal_chat_reply",
                        lambda **kw: SimpleNamespace(content="I'm sorry, but I don't have information on that person."))
    def research(**kw):
        calls.append(kw)
        return SimpleNamespace(content="Verified public profile [W1].")
    monkeypatch.setattr(chat_service, "generate_web_chat_reply", research)
    db = Mock()
    db.scalars.return_value.all.return_value = []
    result = chat_service.execute_chat_turn(
        db=db, conversation=SimpleNamespace(mode="normal", id="c", user_id="u"),
        message=question, routed_web_mode="", web_mode="auto",
    )
    assert result.content == "Verified public profile [W1]."
    assert calls == [{"message": question, "research_mode": "search", "provider": None}]


@pytest.mark.parametrize("question,mode,answer", [
    ("tell me about nahid islam", "off", "I don't know."),
    ("tell me about my friend", "auto", "I don't know."),
    ("tell me about nahid islam", "auto", "I cannot help with that unsafe action."),
    ("tell me about nahid islam", "auto", "A complete known answer."),
])
def test_no_recovery_when_not_needed_or_permitted(monkeypatch, question, mode, answer):
    monkeypatch.setattr(chat_service, "generate_normal_chat_reply",
                        lambda **kw: SimpleNamespace(content=answer))
    monkeypatch.setattr(chat_service, "generate_web_chat_reply",
                        lambda **kw: pytest.fail("Unexpected public lookup"))
    db = Mock()
    db.scalars.return_value.all.return_value = []
    result = chat_service.execute_chat_turn(
        db=db, conversation=SimpleNamespace(mode="normal", id="c", user_id="u"),
        message=question, routed_web_mode="", web_mode=mode,
    )
    assert result.content == answer


def test_stable_topic_can_remain_direct_on_negative_selector():
    class Direct:
        def generate(self, **kwargs):
            return SimpleNamespace(text='{"search":false,"mode":"search"}')
    for question in ("What is photosynthesis?", "What is the capital of France?",
                     "What is the difference between RAM and ROM?"):
        assert smart_web_router.route_web_request(question, provider=Direct()) is None
