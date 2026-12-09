from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services import agent_harness_service as service


@pytest.mark.parametrize(("tokens", "fail_at", "expected"), [
    (30_000, "usage", [("settle", Decimal("0.02000000")), "usage"]),
    (30_000, "commit", [("settle", Decimal("0.02000000")), "usage", "commit"]),
    (30_000, "refresh", [("settle", Decimal("0.02000000")), "usage", "commit", "refresh"]),
    (5_000, "commit", ["usage", "commit"]),
    (5_000, "refresh", ["usage", "commit", ("settle", Decimal("-0.00500000")), "refresh"]),
])
def test_budget_reconciliation_survives_storage_errors(monkeypatch, tokens, fail_at, expected):
    events = []
    failed_trace_writes = []
    run_row = None

    class Session:
        def add(self, value):
            nonlocal run_row
            run_row = value

        def flush(self):
            pass

        def add_all(self, values):
            pass

        def get(self, *args):
            failed_trace_writes.append("loaded")
            return run_row

        def rollback(self):
            pass

        def commit(self):
            events.append("commit")
            if fail_at == "commit":
                raise RuntimeError("commit")

        def refresh(self, run):
            events.append("refresh")
            raise RuntimeError("refresh")

    def record(*args, **kwargs):
        events.append("usage")
        if fail_at == "usage":
            raise RuntimeError("usage")

    monkeypatch.setattr(service.settings, "AGENT_HARNESS_ENABLED", True)
    monkeypatch.setattr(service.settings, "AGENT_DAILY_BUDGET_USD", 0.25)
    monkeypatch.setattr(service, "_pricing", lambda: (Decimal("1"), Decimal("1")))
    monkeypatch.setattr(service, "_maximum_reservation", lambda *args: Decimal("0.01"))
    monkeypatch.setattr(service, "_reserve_daily_budget", lambda *args: ("test-key", "2026-12-05", 3600))
    monkeypatch.setattr(service, "_settle_daily_budget", lambda key, ttl, delta: events.append(("settle", delta)))
    monkeypatch.setattr(service, "_retrieve_rag_hits", lambda **kwargs: [])
    monkeypatch.setattr(service, "create_configured_llm_provider", object)
    monkeypatch.setattr(service, "with_cloudflare_fallback", lambda provider: provider)
    monkeypatch.setattr(service, "_record_daily_usage", record)
    monkeypatch.setattr(service, "answer_question", lambda **kwargs: SimpleNamespace(
        answer_text="Not enough evidence.", is_refusal=True, citations=(), citation_count=0,
        input_tokens=tokens, output_tokens=0, provider_name="synthetic", model_name="test",
    ))

    with pytest.raises(RuntimeError, match=fail_at):
        service.run_research_agent(db=Session(), user_id="synthetic", question="What are the hours?")

    assert events[:len(expected)] == expected
    assert [event for event in events if isinstance(event, tuple)] == [
        event for event in expected if isinstance(event, tuple)
    ]
    if fail_at == "refresh":
        assert not failed_trace_writes
        assert run_row.status == "refused"


@pytest.mark.parametrize(("calls", "expected_usage"), [
    ([(500, 100), (400, 30), (600, 120)], (1500, 250, Decimal("0.00175000"), "measured_generation_tokens")),
    ([(500, 100), (400, None)], (900, 100, Decimal("0.01"), "reserved_usage_unavailable")),
    ([], (0, 0, Decimal("0"), "no_generation")),
])
def test_agent_records_all_reported_generation_usage(monkeypatch, calls, expected_usage):
    from unittest.mock import Mock
    from app.llms.types import LLMGeneration

    class Provider:
        def generate(self, *, instructions, input_text):
            input_tokens, output_tokens = next(generations)
            return LLMGeneration(
                "answer", "synthetic", "test", input_tokens=input_tokens, output_tokens=output_tokens,
            )

    def answer_question(*, provider, **kwargs):
        last = None
        for _ in calls:
            last = provider.generate(instructions="synthetic stage", input_text="synthetic input")
        return SimpleNamespace(
            answer_text="Not enough evidence.", is_refusal=True, citations=(), citation_count=0,
            input_tokens=last.input_tokens if last else None,
            output_tokens=last.output_tokens if last else None,
            provider_name="synthetic", model_name="test",
        )

    generations = iter(calls)
    recorder = Mock()
    monkeypatch.setattr(service.settings, "AGENT_HARNESS_ENABLED", True)
    monkeypatch.setattr(service.settings, "AGENT_DAILY_BUDGET_USD", 0.25)
    monkeypatch.setattr(service, "_pricing", lambda: (Decimal("1"), Decimal("1")))
    monkeypatch.setattr(service, "_maximum_reservation", lambda *args: Decimal("0.01"))
    monkeypatch.setattr(service, "_reserve_daily_budget", lambda *args: ("test-key", "2026-12-05", 3600))
    monkeypatch.setattr(service, "_settle_daily_budget", Mock())
    monkeypatch.setattr(service, "_retrieve_rag_hits", lambda **kwargs: [])
    monkeypatch.setattr(service, "create_configured_llm_provider", Provider)
    monkeypatch.setattr(service, "with_cloudflare_fallback", lambda provider: provider)
    monkeypatch.setattr(service, "_record_daily_usage", recorder)
    monkeypatch.setattr(service, "answer_question", answer_question)
    result = service.run_research_agent(db=Mock(), user_id="synthetic", question="What are the hours?")

    input_tokens, output_tokens, cost, basis = expected_usage
    assert result.cost_usd == cost
    assert result.cost_basis == basis
    assert (result.run.input_tokens, result.run.output_tokens) == (input_tokens, output_tokens)
    assert recorder.call_args.kwargs["input_tokens"] == input_tokens
    assert recorder.call_args.kwargs["output_tokens"] == output_tokens
