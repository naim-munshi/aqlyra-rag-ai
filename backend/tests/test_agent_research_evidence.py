"""Offline research evidence tests; no provider, database, or network."""
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import pytest

from app.rag.context_builder import build_evidence_context
from app.rag.types import EvidenceContextConfig
from app.retrieval.research_evidence import order_research_evidence
from app.retrieval.types import RetrievalHit
from app.services import agent_harness_service as service


def hit(chunk_id: str, score: float) -> RetrievalHit:
    return RetrievalHit(
        chunk_id=chunk_id, document_id=f"doc-{chunk_id}", original_filename=f"{chunk_id}.txt",
        parent_chunk_id=None, chunk_role="content", chunk_level=0, chunk_index=0,
        source_label="", section_path=(), content=f"Synthetic support for {chunk_id}.",
        start_page=None, end_page=None, similarity_score=0.35, cosine_distance=0.65,
        ranking_score=score,
    )


class AgentResearchEvidenceTests(unittest.TestCase):
    def test_shared_evidence_wins_without_comparing_raw_scores_across_queries(self):
        a, shared, b = hit("a", 0.92), hit("shared", 0.03), hit("b", 0.80)
        groups = [[a, shared], [b, hit("shared", 0.02)]]
        legacy = order_research_evidence(groups, limit=1, use_rank_fusion=False)
        fused = order_research_evidence(groups, limit=1, use_rank_fusion=True)
        self.assertEqual(legacy, [a])
        self.assertEqual([item.chunk_id for item in fused], ["shared"])
        self.assertEqual(fused[0].similarity_score, shared.similarity_score)
        self.assertEqual(fused[0].content, shared.content)
        self.assertEqual(shared.ranking_score, 0.03)

    def test_duplicate_rows_do_not_add_support_or_shift_following_unique_ranks(self):
        a, b = hit("a", 0.9), hit("b", 0.8)
        first = order_research_evidence([[a, a, b], [b]], limit=2, use_rank_fusion=True)
        second = order_research_evidence([[a, b], [b]], limit=2, use_rank_fusion=True)
        self.assertEqual(first, second)
        self.assertEqual([item.chunk_id for item in first], ["b", "a"])

    def test_one_non_empty_result_list_preserves_legacy_objects_and_scores(self):
        a, b = hit("a", 0.9), hit("b", 0.8)
        self.assertEqual(
            order_research_evidence([[], [a, b], []], limit=2, use_rank_fusion=True), [a, b]
        )

    def test_ties_do_not_depend_on_group_order(self):
        a, b = hit("a", 0.2), hit("b", 0.9)
        for groups in ([[a], [b]], [[b], [a]]):
            self.assertEqual(
                [h.chunk_id for h in order_research_evidence(groups, limit=2, use_rank_fusion=True)],
                ["a", "b"],
            )

    def test_context_builder_preserves_first_fused_source_when_source_count_is_bounded(self):
        a, b, shared = hit("a", 0.9), hit("b", 0.8), hit("shared", 0.01)
        hits = order_research_evidence([[a, shared], [b, shared]], limit=3, use_rank_fusion=True)
        context = build_evidence_context(
            hits=hits, config=EvidenceContextConfig(max_context_tokens=100, max_source_tokens=60, max_sources=1),
        )
        self.assertEqual([source.chunk_id for source in context.sources], ["shared"])

    def test_empty_searches_return_no_evidence(self):
        self.assertEqual(order_research_evidence([[], []], limit=3, use_rank_fusion=True), [])


@pytest.mark.parametrize(
    ("enabled", "top_chunk", "ranking"),
    [(False, "a", "legacy"), (True, "shared", "multi_query_rrf")],
)
def test_agent_keeps_existing_search_and_source_budget(monkeypatch, enabled, top_chunk, ranking):
    owner = "synthetic-owner"
    documents = ("synthetic-documents",)
    calls = []
    groups = iter([[hit("a", 0.9), hit("shared", 0.01)], [hit("b", 0.8), hit("shared", 0.02)]])

    def retrieve(*, db, query):
        calls.append(query)
        return next(groups)

    def answer(**kwargs):
        assert kwargs["precomputed_hits"][0].chunk_id == top_chunk
        assert kwargs["max_sources"] == 8
        return SimpleNamespace(
            answer_text="Insufficient evidence.", is_refusal=True, citations=(), citation_count=0,
            input_tokens=None, output_tokens=None, provider_name="synthetic", model_name="test",
        )

    monkeypatch.setattr(service.settings, "AGENT_HARNESS_ENABLED", True)
    monkeypatch.setattr(service.settings, "AGENT_MULTI_QUERY_FUSION_ENABLED", enabled)
    monkeypatch.setattr(service.settings, "AGENT_DAILY_BUDGET_USD", 0.25)
    monkeypatch.setattr(service, "_pricing", lambda: (Decimal("1"), Decimal("1")))
    monkeypatch.setattr(service, "_maximum_reservation", lambda *args: Decimal("0.01"))
    monkeypatch.setattr(service, "_reserve_daily_budget", lambda *args: ("fake", "2026-12-06", 3600))
    monkeypatch.setattr(service, "_settle_daily_budget", Mock())
    monkeypatch.setattr(service, "_record_daily_usage", Mock())
    monkeypatch.setattr(service, "build_research_plan", lambda *args: ("first query", "second query"))
    monkeypatch.setattr(service, "_retrieve_rag_hits", retrieve)
    monkeypatch.setattr(service, "create_configured_llm_provider", object)
    monkeypatch.setattr(service, "with_cloudflare_fallback", lambda provider: provider)
    monkeypatch.setattr(service, "answer_question", answer)

    result = service.run_research_agent(
        db=Mock(), user_id=owner, question="What does the manual say?", document_ids=documents,
    )
    assert result.run.metadata_json["retrieval_ranking"] == ranking
    assert [query.text for query in calls] == ["first query", "second query"]
    assert all(query.user_id == owner and query.document_ids == documents for query in calls)
    assert result.run.status == "refused"
