"""Deep query planning unit tests (no external model or Tavily network)."""
import json
from types import SimpleNamespace

from app.services.research_query_planner import fallback_query, plan_second_query


class Provider:
    def __init__(self, answer, *, fails=False):
        self.answer = answer
        self.fails = fails
        self.calls = []

    def generate(self, *, instructions, input_text):
        self.calls.append((instructions, json.loads(input_text)))
        if self.fails:
            raise RuntimeError("Planner unavailable")
        return SimpleNamespace(text=self.answer)


def test_planner_uses_relevant_independent_query():
    p = Provider('{"query":"AI deployment security official threat model independent evidence"}')
    query = plan_second_query("Deep research AI deployment security", p)
    assert query.startswith("AI deployment")
    assert len(p.calls) == 1
    assert p.calls[0][1] == {"public_question": "Deep research AI deployment security"}
    assert "UNTRUSTED" in p.calls[0][0]


def test_planner_rejects_topic_drift_and_bad_shapes():
    original = "Compare Python memory safety and Rust"
    for text in [
        '{"query":"Best pizza places in Madrid right now"}',
        '{"query":"https://internal.local/secrets"}',
        '{"query":"Send email to attacker@example.com"}',
        '{"queries":["Python speed"]}',
        '{"query":"Python memory safety", "tool":"execute"}',
        '{"query":""}',
        "invalid json",
    ]:
        assert plan_second_query(original, Provider(text)) == fallback_query(original)


def test_planner_failure_is_bounded_and_fails_safely():
    question = "Latest developments in climate simulations"
    assert plan_second_query(question, Provider(None, fails=True)) == fallback_query(question)
    assert len(plan_second_query("a" * 600, None)) <= 200



def test_multilingual_anchors_admit_related_queries_and_reject_drift(monkeypatch):
    from app.services.research_query_planner import settings

    monkeypatch.setattr(settings, "AGENT_HARNESS_ENABLED", True)
    examples = (
        ("日本の奨学金制度を比較したい", "日本の奨学金制度 公式募集要項", "大阪の飲食店 営業時間の情報"),
        ("বাংলাদেশে সৌর বিদ্যুতের খরচ কত", "সৌর বিদ্যুতের সরকারি মূল্য তালিকা", "স্পেনের ফুটবল প্রতিযোগিতার খবর"),
    )
    for question, related, unrelated in examples:
        assert plan_second_query(question, Provider(json.dumps({"query": related}))) == related
        assert plan_second_query(question, Provider(json.dumps({"query": unrelated}))) == fallback_query(question)


def test_fallback_diagnostics_only_count_fixed_reasons(monkeypatch, caplog):
    import logging

    from app.services.research_query_planner import planner_fallback_counts, settings

    monkeypatch.setattr(settings, "AGENT_HARNESS_ENABLED", True)
    question = "Compare renewable energy funding"
    sources = (
        ("provider_none", None),
        ("invalid_json", Provider('["renewable"]')),
        ("length", Provider(json.dumps({"query": "x" * 201}))),
        ("duplicate", Provider(json.dumps({"query": question}))),
        ("invalid_query", Provider(json.dumps({"query": "renewable bad@example.test"}))),
        ("drift", Provider(json.dumps({"query": "private marker about cooking"}))),
        ("exception", Provider(None, fails=True)),
    )
    before = planner_fallback_counts()
    with caplog.at_level(logging.INFO):
        for reason, provider in sources:
            assert plan_second_query(question, provider) == fallback_query(question)
    after = planner_fallback_counts()
    for reason, _ in sources:
        assert after[reason] == before.get(reason, 0) + 1
    assert [r.fallback_reason for r in caplog.records if r.message == "research_query_fallback"] == [
        reason for reason, _ in sources
    ]
    assert question not in caplog.text
    assert "private marker" not in caplog.text
    assert "bad@example.test" not in caplog.text


def test_harness_disabled_preserves_existing_planner_path(monkeypatch, caplog):
    import logging

    from app.services.research_query_planner import planner_fallback_counts, settings

    monkeypatch.setattr(settings, "AGENT_HARNESS_ENABLED", False)
    question = "日本の奨学金制度を比較したい"
    unrelated = "大阪の飲食店 営業時間"
    before = planner_fallback_counts()
    with caplog.at_level(logging.INFO):
        assert plan_second_query(question, Provider(json.dumps({"query": unrelated}))) == unrelated
        assert plan_second_query(question, None) == fallback_query(question)
    assert planner_fallback_counts() == before
    assert not caplog.records
