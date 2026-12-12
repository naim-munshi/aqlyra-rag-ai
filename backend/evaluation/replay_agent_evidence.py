"""Replay frozen synthetic ranked lists through Research Agent context packing."""

import argparse
import json
from dataclasses import replace
from pathlib import Path

from app.rag.context_builder import build_evidence_context
from app.rag.types import EvidenceContextConfig
from app.retrieval.research_evidence import order_research_evidence
from app.retrieval.types import RetrievalHit


def prioritize_query_leaders(groups: list[list[RetrievalHit]], *, limit: int) -> list[RetrievalHit]:
    """Experimental only: seed each distinct first hit, then fill by fusion."""
    fused = order_research_evidence(groups, limit=limit, use_rank_fusion=True)
    if sum(bool(group) for group in groups) < 2:
        return fused
    # Keep query order; a repeated leader uses one slot. Don't let any
    # group claim a second reserved slot.
    leaders: dict[str, RetrievalHit] = {}
    for group in groups:
        if group:
            leaders.setdefault(group[0].chunk_id, group[0])
    ordered = [*leaders.values(), *(hit for hit in fused if hit.chunk_id not in leaders)]
    # Context packing sorts again; unique position scores preserve this order.
    return [
        replace(hit, ranking_score=1.0 / rank)
        for rank, hit in enumerate(ordered[:limit], 1)
    ]


def prioritize_rank_coverage(groups: list[list[RetrievalHit]], *, limit: int) -> list[RetrievalHit]:
    """Offline candidate: greedy diminishing-return coverage of ranked queries.

    Rank discounts are independent of language and raw score scales. Each
    selected item improves only the groups whose best covered rank improves.
    Use canonical RRF order to break ties. This is evidence selection, not
    evidence verification: a noisy first result can still be selected.
    """
    if limit < 1:
        return []
    fused = order_research_evidence(groups, limit=sum(len(g) for g in groups), use_rank_fusion=True)
    nonempty = [g for g in groups if g]
    if len(nonempty) < 2:
        return fused[:limit]
    ranks = []
    for group in nonempty:
        unique = list(dict.fromkeys(hit.chunk_id for hit in group))
        ranks.append({key: 1.0 / (rank * rank) for rank, key in enumerate(unique, 1)})
    covered = [0.0] * len(ranks)
    remaining = list(fused)
    selected = []
    while remaining and len(selected) < limit:
        def gain(hit):
            return sum(max(0.0, rank.get(hit.chunk_id, 0.0) - best)
                       for rank, best in zip(ranks, covered))
        # max retains the first item on ties; remaining is canonical RRF order.
        chosen = max(remaining, key=gain)
        remaining.remove(chosen)
        selected.append(chosen)
        covered = [max(best, rank.get(chosen.chunk_id, 0.0))
                   for rank, best in zip(ranks, covered)]
    return [replace(hit, ranking_score=1.0 / rank)
            for rank, hit in enumerate(selected, 1)]


def replay(cases: list[dict], *, source_limit: int, include_query_leaders: bool = False,
           include_rank_coverage: bool = False) -> dict:
    modes = ("legacy", "fusion", "query_leaders") if include_query_leaders else ("legacy", "fusion")
    if include_rank_coverage:
        modes += ("rank_coverage",)
    results = []
    for case in cases:
        groups = [
            [
                RetrievalHit(
                    chunk_id=key, document_id=key, original_filename=f"{key}.txt",
                    parent_chunk_id=None, chunk_role="content", chunk_level=0, chunk_index=0,
                    source_label="", section_path=(), content=case["chunks"][key],
                    start_page=None, end_page=None, similarity_score=0.5,
                    cosine_distance=0.5, ranking_score=score,
                )
                for key, score in group
            ]
            for group in case["ranked_lists"]
        ]
        required = set(case["required"])
        row = {"id": case["id"], "kind": case["kind"], "required": case["required"]}
        for mode in modes:
            if mode == "query_leaders":
                hits = prioritize_query_leaders(groups, limit=10)
            elif mode == "rank_coverage":
                hits = prioritize_rank_coverage(groups, limit=10)
            else:
                hits = order_research_evidence(groups, limit=10, use_rank_fusion=mode == "fusion")
            context = build_evidence_context(
                hits, EvidenceContextConfig(
                    max_context_tokens=2400, max_source_tokens=700, max_sources=source_limit,
                    balance_source_budget=True,
                ),
            )
            packed = [source.chunk_id for source in context.sources]
            row[mode] = {
                "packed": packed,
                "complete_required_evidence": required <= set(packed) if required else None,
                "empty_context": not context.has_evidence,
            }
        results.append(row)
    return {
        "source_limit": source_limit, "cases": results,
        "summary": {
            mode: {
                "complete_labeled_cases": sum(r[mode]["complete_required_evidence"] is True for r in results),
                "labeled_cases": sum(bool(r["required"]) for r in results),
                "empty_context_cases": sum(r[mode]["empty_context"] for r in results),
            }
            for mode in modes
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-limit", type=int, choices=range(1, 9), default=8)
    parser.add_argument("--query-leaders", action="store_true", help="include the offline-only variant")
    parser.add_argument("--rank-coverage", action="store_true", help="include the offline-only rank coverage candidate")
    parser.add_argument(
        "--fixture", choices=("v1", "query-coverage", "multilingual-coverage"), default="v1",
        help="versioned synthetic fixture",
    )
    args = parser.parse_args()
    fixture = Path(__file__).with_name(
        {"v1": "agent_evidence_replay_v1.json",
         "query-coverage": "agent_query_coverage_v1.json",
         "multilingual-coverage": "agent_multilingual_coverage_v1.json"}[args.fixture]
    )
    cases = json.loads(fixture.read_text(encoding="utf-8"))
    report = replay(cases, source_limit=args.source_limit, include_query_leaders=args.query_leaders,
                    include_rank_coverage=args.rank_coverage)
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
