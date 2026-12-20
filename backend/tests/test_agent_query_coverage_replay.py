"""Offline evaluation controls for covering multiple document queries."""
import json
from pathlib import Path

import pytest
from app.rag.answer_types import INSUFFICIENT_EVIDENCE_SENTINEL, GroundedAnswerDraft
from app.rag.citation_types import UnknownCitationError
from app.rag.citation_validator import validate_grounded_answer_draft
from app.rag.context_builder import build_evidence_context
from app.rag.types import EvidenceContextConfig
from app.retrieval.types import RetrievalHit
from evaluation.replay_agent_evidence import prioritize_query_leaders, prioritize_rank_coverage, replay


FIXTURE = Path(__file__).parents[1] / "evaluation" / "agent_query_coverage_v1.json"


def test_query_leaders_recover_a_comparison_but_can_promote_a_noisy_head():
    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))
    result = replay(cases, source_limit=2, include_query_leaders=True)
    rows = {case["id"]: case for case in result["cases"]}
    assert len(cases) == len(rows) == 8
    assert not rows["dated-revisions"]["fusion"]["complete_required_evidence"]
    assert rows["dated-revisions"]["query_leaders"]["complete_required_evidence"]
    assert rows["noisy-head"]["legacy"]["complete_required_evidence"]
    assert not rows["noisy-head"]["query_leaders"]["complete_required_evidence"]
    assert rows["no-candidates"]["query_leaders"]["empty_context"]
    assert rows["one-query"]["query_leaders"] == rows["one-query"]["legacy"]
    assert rows["unrelated"]["query_leaders"]["complete_required_evidence"] is None


def _hit(key: str, content: str) -> RetrievalHit:
    return RetrievalHit(
        chunk_id=key, document_id=key, original_filename=f"{key}.txt",
        parent_chunk_id=None, chunk_role="content", chunk_level=0, chunk_index=0,
        source_label="", section_path=(), content=content, start_page=None, end_page=None,
        similarity_score=0.5, cosine_distance=0.5,
    )


def _draft(question, answer, context):
    return GroundedAnswerDraft(
        question=question, answer_text=answer, sources=context.sources,
        provider_name="offline", model_name="scripted",
        response_id=None, input_tokens=None, output_tokens=None, total_tokens=None,
        evidence_tokens=context.estimated_tokens,
        skipped_evidence_count=context.skipped_count,
        evidence_was_truncated=context.was_truncated,
    )


def test_scripted_comparison_uses_the_packed_source_ids():
    earlier = _hit("earlier", "May notice: parking costs 6 dollars.")
    later = _hit("later", "August notice: parking costs 8 dollars.")
    index = _hit("index", "The handbook links to the two notices.")
    hits = prioritize_query_leaders([[earlier, index], [later, index]], limit=10)
    context = build_evidence_context(hits, EvidenceContextConfig(max_sources=2))
    ids = {source.chunk_id: source.source_id for source in context.sources}
    draft = _draft(
        "Compare parking fees in May and August.",
        f"- May costs 6 dollars [{ids['earlier']}]\n- August costs 8 dollars [{ids['later']}]",
        context,
    )
    result = validate_grounded_answer_draft(draft)
    assert not result.is_refusal
    assert {source.chunk_id for source in result.cited_sources} == {"earlier", "later"}


def test_scripted_unknown_source_is_rejected_and_refusal_has_no_citations():
    context = build_evidence_context(
        [_hit("lobby", "The lobby has a south entrance.")], EvidenceContextConfig(max_sources=2)
    )
    question = "Does the venue validate parking?"
    with pytest.raises(UnknownCitationError):
        validate_grounded_answer_draft(_draft(question, "Parking is validated [S9].", context))
    refusal = validate_grounded_answer_draft(_draft(question, INSUFFICIENT_EVIDENCE_SENTINEL, context))
    assert refusal.is_refusal
    assert refusal.cited_sources == ()


def test_rank_coverage_replay_preserves_known_tradeoffs():
    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))
    result = replay(cases, source_limit=2, include_query_leaders=True, include_rank_coverage=True)
    rows = {case["id"]: case for case in result["cases"]}
    assert rows["dated-revisions"]["rank_coverage"]["complete_required_evidence"]
    assert not rows["noisy-head"]["rank_coverage"]["complete_required_evidence"]
    assert rows["no-candidates"]["rank_coverage"]["empty_context"]
    assert rows["one-query"]["rank_coverage"] == rows["one-query"]["legacy"]
    assert rows["unrelated"]["rank_coverage"]["complete_required_evidence"] is None


def test_rank_coverage_deduplicates_and_does_not_change_content_or_similarity():
    a, b, c = (_hit("a", "A evidence"), _hit("b", "B evidence"), _hit("c", "C evidence"))
    first = prioritize_rank_coverage([[a, a, c], [b, c]], limit=2)
    second = prioritize_rank_coverage([[a, c], [b, c]], limit=2)
    assert first == second
    assert {h.chunk_id for h in first} == {"a", "b"}
    for hit in first:
        original = {"a": a, "b": b}[hit.chunk_id]
        assert hit.content == original.content and hit.similarity_score == original.similarity_score
    assert prioritize_rank_coverage([[a], [b]], limit=0) == []


def test_multilingual_rank_coverage_candidate_through_real_context_packer():
    fixture = FIXTURE.with_name("agent_multilingual_coverage_v1.json")
    cases = json.loads(fixture.read_text(encoding="utf-8"))
    assert {row["language"] for row in cases} == {"ja", "bn", "banglish"}
    assert len(cases) == 6
    result = replay(cases, source_limit=2, include_query_leaders=True, include_rank_coverage=True)
    rows = {case["id"]: case for case in result["cases"]}
    for case in cases:
        row = rows[case["id"]]
        for mode in ("legacy", "fusion", "query_leaders", "rank_coverage"):
            assert len(row[mode]["packed"]) <= 2
            assert set(row[mode]["packed"]) <= set(case["chunks"])
        if case["kind"] == "multipart":
            assert row["rank_coverage"]["complete_required_evidence"]
        else:
            assert row["rank_coverage"]["complete_required_evidence"] is None
    # This is an authored context-packing diagnostic, not a language accuracy test.
    print("AGENT_MULTILINGUAL_COVERAGE " + json.dumps(result["summary"], sort_keys=True))
