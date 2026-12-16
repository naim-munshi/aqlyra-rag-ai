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


def test_adaptive_research_requires_strict_budget_verifier_and_deadline(run_setup, monkeypatch):
    _, calls = run_setup
    monkeypatch.setattr(service.settings, "AGENT_ADAPTIVE_RESEARCH_ENABLED", True)
    monkeypatch.setattr(service.settings, "AGENT_STRICT_GENERATION_BUDGET_ENABLED", False)
    with pytest.raises(service.AgentBudgetUnavailable, match="Adaptive research requires"):
        _run(calls.db)
    calls.reserve.assert_not_called()
    calls.retrieve.assert_not_called()
    calls.answer.assert_not_called()


@pytest.mark.parametrize("case", ["new_evidence", "same_evidence", "accepted",
                                   "step_limit", "budget_limit", "deadline", "refused",
                                   "duplicate_content", "old_citation"])
def test_adaptive_revision_is_bounded_and_preserves_scope(run_setup, monkeypatch, case):
    from app.llms.types import LLMProviderInfo
    from app.retrieval.types import RetrievalHit
    from app.services.rag_answer_service import RAGAnswerResult

    clock, calls = run_setup
    monkeypatch.setattr(service.settings, "AGENT_ADAPTIVE_RESEARCH_ENABLED", True)
    monkeypatch.setattr(service.settings, "AGENT_STRICT_GENERATION_BUDGET_ENABLED", True)
    monkeypatch.setattr(service.settings, "RAG_GROUNDING_VERIFIER_ENABLED", True)
    monkeypatch.setattr(service.settings, "AGENT_MAX_STEPS", 6 if case=="step_limit" else 7)
    monkeypatch.setattr(service.settings, "AGENT_MAX_RETRIEVALS", 2)
    monkeypatch.setattr(service, "_record_daily_usage", Mock())
    upstream = Mock()
    upstream.info = LLMProviderInfo("synthetic", "synthetic", 100)
    calls.provider.return_value = upstream

    def hit(i):
        return RetrievalHit(
            chunk_id=str(i), document_id="owned-doc", original_filename="fiction.txt",
            parent_chunk_id=None, chunk_role="content", chunk_level=0, chunk_index=i,
            source_label="", section_path=(), content=f"Fictional evidence {0 if case=='duplicate_content' and i==8 else i}",
            start_page=None, end_page=None, similarity_score=0.5,
            cosine_distance=0.5, ranking_score=1/(i+1),
        )
    original = [hit(i) for i in range(8)]
    alternate = [hit(8), *original[:-1]]
    calls.retrieve.side_effect = [original[:4], original[4:]+[hit(8)]]
    monkeypatch.setattr(service, "order_research_evidence", lambda *a, **k: original)
    monkeypatch.setattr(service, "prioritize_rank_coverage",
                        lambda *a, **k: original if case=="same_evidence" else alternate)

    def result(refused):
        return RAGAnswerResult(
            question="Synthetic", answer_text="Insufficient" if refused else "Verified [S1]",
            is_refusal=refused, provider_name="synthetic", model_name="synthetic",
            response_id=None, citations=() if refused else (SimpleNamespace(
                chunk_id="0" if case in ("accepted","old_citation") else "8"),),
            citation_count=0 if refused else 1, retrieved_count=8, context_source_count=8,
            skipped_evidence_count=0, evidence_was_truncated=False, evidence_tokens=100,
            input_tokens=None, output_tokens=None, total_tokens=None,
        )

    def synthesize(**kwargs):
        assert kwargs["user_id"]=="synthetic"
        assert kwargs["document_ids"]==("owned-doc",)
        assert kwargs["chunk_roles"]==("content",)
        if calls.answer.call_count==1:
            return result(case!="accepted")
        assert kwargs["precomputed_hits"]==alternate
        assert kwargs["provider"] is calls.answer.call_args_list[0].kwargs["provider"]
        if case=="budget_limit":
            raise service.AgentBudgetExceeded("synthetic cap")
        if case=="deadline":
            clock.now += 3
        return result(case=="refused")
    calls.answer.side_effect = synthesize

    def run():
        return service.run_research_agent(
            db=calls.db,user_id="synthetic",question="What are the hours and fees?",
            document_ids=("owned-doc",),chunk_roles=("content",),
        )
    if case=="deadline":
        with pytest.raises(service.AgentRunDeadlineExceeded, match=".*"):
            run()
        calls.settle.assert_not_called()
    else:
        outcome=run()
        expected={
            "new_evidence":"revised_answer_accepted",
            "same_evidence":"no_new_packed_evidence",
            "duplicate_content":"no_new_packed_evidence",
            "old_citation":"revised_answer_without_new_citation",
            "accepted":"initial_answer_accepted",
            "step_limit":"step_budget_exhausted",
            "budget_limit":"generation_budget_exhausted",
            "refused":"revised_answer_refused",
        }[case]
        assert outcome.run.metadata_json["evidence_revision_outcome"]==expected
        assert outcome.answer.is_refusal == (case not in ("new_evidence","accepted"))
        assert len(outcome.steps)<=service.settings.AGENT_MAX_STEPS
        assert outcome.steps[-1].step_type=="output_guardrail"
    assert calls.retrieve.call_count==2
    assert calls.answer.call_count==(1 if case in ("same_evidence","duplicate_content","accepted","step_limit") else 2)


def test_adaptive_uses_actual_grounding_and_shared_generation_meter(run_setup, monkeypatch):
    from app.llms.types import LLMGeneration, LLMProviderInfo
    from app.rag.answer_types import INSUFFICIENT_EVIDENCE_SENTINEL
    from app.retrieval.types import RetrievalHit
    from app.services.rag_answer_service import answer_question

    _, calls = run_setup
    monkeypatch.setattr(service.settings, "AGENT_ADAPTIVE_RESEARCH_ENABLED", True)
    monkeypatch.setattr(service.settings, "AGENT_STRICT_GENERATION_BUDGET_ENABLED", True)
    monkeypatch.setattr(service.settings, "RAG_GROUNDING_VERIFIER_ENABLED", True)
    monkeypatch.setattr(service.settings, "AGENT_MAX_INPUT_TOKENS", 12000)
    monkeypatch.setattr(service.settings, "AGENT_MAX_OUTPUT_TOKENS", 2000)
    monkeypatch.setattr(service.settings, "AGENT_MAX_STEPS", 7)
    monkeypatch.setattr(service.settings, "AGENT_MAX_RETRIEVALS", 2)
    monkeypatch.setattr(service, "_record_daily_usage", Mock())
    monkeypatch.setattr(service, "answer_question", answer_question)

    def hit(i, content):
        return RetrievalHit(
            chunk_id=str(i), document_id="owned-doc", original_filename="fiction.txt",
            parent_chunk_id=None, chunk_role="content", chunk_level=0, chunk_index=i,
            source_label="", section_path=(), content=content, start_page=None, end_page=None,
            similarity_score=0.5, cosine_distance=0.5, ranking_score=1/(i+1),
        )
    original=[hit(i,f"Unrelated fictional note {i}") for i in range(8)]
    # Make the alternative rank first in the real context packer.
    from dataclasses import replace
    new=replace(hit(8,"The desk opens at 09:20."),ranking_score=2.0)
    calls.retrieve.side_effect=[original[:4],original[4:]+[new]]
    monkeypatch.setattr(service, "order_research_evidence", lambda *a, **k: original)
    monkeypatch.setattr(service, "prioritize_rank_coverage", lambda *a, **k: [new,*original[:-1]])
    upstream=Mock()
    upstream.info=LLMProviderInfo("synthetic","synthetic",100)
    upstream.generate.side_effect=[
        LLMGeneration(INSUFFICIENT_EVIDENCE_SENTINEL,"synthetic","synthetic",input_tokens=100,output_tokens=5),
        LLMGeneration("The desk opens at 09:20 [S1].","synthetic","synthetic",input_tokens=200,output_tokens=20),
        LLMGeneration("SUPPORTED","synthetic","synthetic",input_tokens=150,output_tokens=1),
    ]
    calls.provider.return_value=upstream
    outcome=service.run_research_agent(db=calls.db,user_id="synthetic",
        question="When does the desk open?",document_ids=("owned-doc",),chunk_roles=("content",))
    assert outcome.run.metadata_json["evidence_revision_outcome"]=="revised_answer_accepted"
    assert {source.chunk_id for source in outcome.answer.citations}=={"8"}
    assert upstream.generate.call_count==3
    assert "CITED SOURCES" in upstream.generate.call_args.kwargs["input_text"]
    assert outcome.run.input_tokens==450 and outcome.run.output_tokens==26
    assert outcome.cost_usd==Decimal("0.00047600")
    service._record_daily_usage.assert_called_once()
    assert service._record_daily_usage.call_args.kwargs["input_tokens"]==450
