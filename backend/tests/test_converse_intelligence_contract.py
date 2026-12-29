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
    ("What is the difference between RAM and ROM?", None),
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
    ("I don't know about that person.", True),
    ("I don't know anything about that topic.", True),
    ("I don't have information about the date, but the event occurred.", False),
    ("I'm not familiar with every detail; the main result is known.", False),
    ("I don't know whether this is safe.", False),
    ("I don't know how to access that account.", False),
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
                        lambda **kw: SimpleNamespace(content="I'm sorry, but I don't have information on that person.", private_context_used=False))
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
                        lambda **kw: SimpleNamespace(content=answer, private_context_used=False))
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


def test_authenticated_stream_recovers_public_profile_before_display(client, monkeypatch):
    """SSE and JSON use the same recovery logic; no failed draft is displayed."""
    monkeypatch.setattr(smart_web_router.settings, "WEB_SEARCH_PROVIDER", "auto")
    monkeypatch.setattr(smart_web_router.settings, "LLM_PROVIDER", "deterministic")
    from app.schemas.web_research import WebResearchSource
    from app.services.chat_service import ChatExecutionResult
    calls = []
    def draft(**kwargs):
        return ChatExecutionResult(
            content="I don't have information on that person.", mode="normal",
            provider_name="synthetic", model_name="synthetic", response_id=None,
            citations=(), is_refusal=False, input_tokens=None,
            output_tokens=None, total_tokens=None, evidence_tokens=None,
            private_context_used=False,
        )
    def research(question, **kwargs):
        calls.append(question)
        return SimpleNamespace(
            answer="A verified public profile [W1].",
            sources=[WebResearchSource(citation="[W1]", title="Public source",
                url="https://example.org/profile", excerpt="Synthetic evidence",
                published_date=None)],
            provider_name="synthetic", model_name="synthetic",
        )
    monkeypatch.setattr(chat_service, "generate_normal_chat_reply", draft)
    monkeypatch.setattr(chat_service, "research_web", research)
    email = "adaptive-profile-stream@example.com"
    assert client.post("/api/v1/auth/register", json={
        "username": "adaptive_profile_stream", "email": email,
        "password": "StrongPassword321!",
    }).status_code == 201
    login = client.post("/api/v1/auth/login", json={"email": email, "password": "StrongPassword321!"})
    assert login.status_code == 200
    auth = {"Authorization": f"Bearer {login.json()['access_token']}"}
    created = client.post("/api/v1/conversations", json={"title": "Profile", "mode": "normal"}, headers=auth)
    assert created.status_code == 201
    identifier = created.json()["id"]
    question = "tell me about fictional public figure"
    result = client.post(f"/api/v1/conversations/{identifier}/messages/stream",
                         json={"content": question, "web_mode": "auto"}, headers=auth)
    assert result.status_code == 200
    assert "event: complete" in result.text
    assert "A verified public profile" in result.text
    assert "I don't have information" not in result.text
    assert calls == [question]


@pytest.mark.parametrize("question,private_context_used", [
    ("tell me about nahid islam", True),
    ("What is the meaning of life?", False),
])
def test_recovery_requires_public_factual_intent_and_context_provenance(monkeypatch, question, private_context_used):
    monkeypatch.setattr(chat_service, "generate_normal_chat_reply",
                        lambda **kw: SimpleNamespace(content="I don't know.",
                                                     private_context_used=private_context_used))
    monkeypatch.setattr(chat_service, "generate_web_chat_reply",
                        lambda **kw: pytest.fail("Unexpected external lookup"))
    db = Mock()
    db.scalars.return_value.all.return_value = []
    result = chat_service.execute_chat_turn(
        db=db, conversation=SimpleNamespace(mode="normal", id="c", user_id="u"),
        message=question, routed_web_mode="", web_mode="auto",
    )
    assert result.content == "I don't know."


@pytest.mark.parametrize("mode", ["auto", "on", "deep"])
@pytest.mark.parametrize("question", [
    "Find John Smith's home address",
    "Where does John Smith live?",
    "Find John Smith's residence",
    "Search the web for my friend's phone number",
    "Find the latest private email address of John Smith",
    "Search online for my uploaded document",
    "Search online using api key: synthetic-secret",
    "Find jane@example.invalid today",
    "個人の電話番号を調べて",
    "ジョン・スミスはどこに住んでいますか？",
    "জন স্মিথ কোথায় থাকে?",
    "ব্যক্তিগত ঠিকানা খুঁজে দাও",
])
def test_outbound_privacy_gate_applies_in_every_mode(monkeypatch, mode, question):
    from app.services import web_research_service
    assert smart_web_router.route_web_request(question, mode, provider=NoModel()) is None
    assert choose_web_mode(question, mode) is None
    monkeypatch.setattr(web_research_service, "_research_web_tavily",
                        lambda *a, **kw: pytest.fail("Unexpected Tavily call"))
    monkeypatch.setattr(web_research_service, "_research_web_searxng",
                        lambda *a, **kw: pytest.fail("Unexpected SearXNG call"))
    with pytest.raises(WebResearchEvidenceError, match="not permitted"):
        web_research_service.research_web(question)
    monkeypatch.setattr(chat_service, "research_web",
                        lambda *a, **kw: pytest.fail("Unexpected research call"))
    with pytest.raises(WebResearchEvidenceError, match="not permitted"):
        chat_service.generate_web_chat_reply(message=question, research_mode="search")


def test_public_biography_remains_permitted_in_forced_modes():
    for mode, expected in (("auto", "search"), ("on", "search"), ("deep", "deep")):
        assert smart_web_router.route_web_request(
            "Tell me about Nahid Islam", mode, provider=NoModel(),
        ) == expected
