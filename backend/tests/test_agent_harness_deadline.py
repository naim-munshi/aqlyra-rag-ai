from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services import agent_harness_service as service


@pytest.fixture
def run_setup(monkeypatch):
    clock = SimpleNamespace(now=100.0)
    calls = SimpleNamespace(
        retrieve=Mock(return_value=[]), provider=Mock(return_value=object()),
        answer=Mock(), reserve=Mock(return_value=("synthetic", "2026-12-07", 60)),
        settle=Mock(), db=Mock(),
    )
    calls.db.get.return_value = None
    monkeypatch.setattr(service, "time", SimpleNamespace(perf_counter=lambda: clock.now))
    monkeypatch.setattr(service.settings, "AGENT_HARNESS_ENABLED", True)
    monkeypatch.setattr(service.settings, "AGENT_RUN_DEADLINE_SECONDS", 2.0)
    monkeypatch.setattr(service, "_pricing", lambda: (Decimal("1"), Decimal("1")))
    monkeypatch.setattr(service, "_maximum_reservation", lambda *args: Decimal("0.01"))
    monkeypatch.setattr(service, "build_research_plan", lambda *args: ("Opening hours", "Admission fees"))
    monkeypatch.setattr(service, "_reserve_daily_budget", calls.reserve)
    monkeypatch.setattr(service, "_settle_daily_budget", calls.settle)
    monkeypatch.setattr(service, "create_configured_llm_provider", calls.provider)
    monkeypatch.setattr(service, "with_cloudflare_fallback", lambda provider: provider)
    monkeypatch.setattr(service, "_retrieve_rag_hits", calls.retrieve)
    monkeypatch.setattr(service, "answer_question", calls.answer)
    return clock, calls


def _run(db):
    return service.run_research_agent(
        db=db, user_id="synthetic", question="What are the hours and admission fees?",
    )


def test_deadline_before_retrieval_skips_lookup_and_releases_reservation(run_setup):
    clock, calls = run_setup

    def slow_setup():
        clock.now += 2.0
        return object()

    calls.provider.side_effect = slow_setup
    with pytest.raises(service.AgentRunDeadlineExceeded) as failure:
        _run(calls.db)
    assert failure.value.phase == "retrieval"
    calls.retrieve.assert_not_called()
    calls.answer.assert_not_called()
    calls.settle.assert_called_once_with("synthetic", 60, Decimal("-0.01"))
    failed = calls.db.add.call_args.args[0]
    assert failed.status == "failed"
    assert failed.metadata_json["deadline_phase"] == "retrieval"


def test_deadline_before_synthesis_does_not_start_generation(run_setup):
    clock, calls = run_setup

    def second_lookup(*args, **kwargs):
        clock.now += 1.0
        return []

    calls.retrieve.side_effect = second_lookup
    with pytest.raises(service.AgentRunDeadlineExceeded) as failure:
        _run(calls.db)
    assert failure.value.phase == "synthesis"
    assert calls.retrieve.call_count == 2
    calls.answer.assert_not_called()
    calls.settle.assert_called_once_with("synthetic", 60, Decimal("-0.01"))


def test_inflight_synthesis_error_keeps_the_reservation(run_setup):
    clock, calls = run_setup

    def transport_timeout(*args, **kwargs):
        clock.now += 3.0
        raise TimeoutError("synthetic transport timeout")

    calls.answer.side_effect = transport_timeout
    with pytest.raises(TimeoutError, match="synthetic transport timeout"):
        _run(calls.db)
    calls.settle.assert_not_called()


def test_disabled_deadline_keeps_admitting_stages(run_setup, monkeypatch):
    clock, calls = run_setup
    monkeypatch.setattr(service.settings, "AGENT_RUN_DEADLINE_SECONDS", None)

    def slow_lookup(*args, **kwargs):
        clock.now += 1000
        return []

    calls.retrieve.side_effect = slow_lookup
    calls.answer.side_effect = TimeoutError("sentinel")
    with pytest.raises(TimeoutError, match="sentinel"):
        _run(calls.db)
    assert calls.retrieve.call_count == 2
    calls.answer.assert_called_once()


def test_deadline_does_not_start_a_second_lookup_after_a_slow_first(run_setup):
    clock, calls = run_setup

    def slow_lookup(*args, **kwargs):
        clock.now += 3.0
        return []

    calls.retrieve.side_effect = slow_lookup
    with pytest.raises(service.AgentRunDeadlineExceeded) as failure:
        _run(calls.db)
    assert failure.value.phase == "retrieval"
    calls.retrieve.assert_called_once()
    calls.answer.assert_not_called()
    calls.settle.assert_called_once_with("synthetic", 60, Decimal("-0.01"))


def test_expired_route_returns_private_timeout(run_setup, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import agent_harness as api

    clock, calls = run_setup
    monkeypatch.setattr(service.settings, "AGENT_HARNESS_ALLOWED_USER_IDS", "synthetic")

    def slow_lookup(*args, **kwargs):
        clock.now += 3.0
        return []

    calls.retrieve.side_effect = slow_lookup
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides.update({
        api.get_current_user: lambda: SimpleNamespace(id="synthetic"),
        api.get_db: lambda: calls.db,
        api.limit_rag_request: lambda: None,
    })
    response = TestClient(app).post(
        "/agent-harness/research", json={"question": "What are the hours and fees?"},
    )
    assert response.status_code == 504
    assert response.headers["cache-control"].startswith("private, no-store")
    assert response.json() == {"detail": "Knowledge research ran out of time."}
    calls.answer.assert_not_called()


def test_harness_shares_deadline_with_model_attempts_and_clears_it(run_setup, monkeypatch):
    from app.llms import request_deadline

    clock, calls = run_setup
    monkeypatch.setattr(request_deadline, "perf_counter", lambda: clock.now)
    sdk = Mock()

    def synthesis(*args, **kwargs):
        clock.now += 1.25
        request_deadline.scoped_generation_client(sdk, 5)
        clock.now += 0.75
        request_deadline.scoped_generation_client(sdk, 5)

    calls.answer.side_effect = synthesis
    with pytest.raises(service.AgentRunDeadlineExceeded) as failure:
        _run(calls.db)
    assert failure.value.phase == "model_attempt"
    sdk.with_options.assert_called_once_with(timeout=0.75, max_retries=0)
    calls.settle.assert_not_called()
    assert request_deadline.scoped_generation_client(sdk, 5) is sdk


def test_agent_caps_trace_and_each_retrieval_without_rounding_to_zero(run_setup, monkeypatch):
    clock, calls = run_setup
    limits = Mock()
    monkeypatch.setattr(service, "cap_agent_statements", limits)

    def synthetic_lookup(*args, **kwargs):
        clock.now += 1.0
        return []

    calls.retrieve.side_effect = synthetic_lookup
    with pytest.raises(service.AgentRunDeadlineExceeded):
        _run(calls.db)
    assert [c.kwargs["milliseconds"] for c in limits.call_args_list] == [2000, 2000, 1000]
