"""Replay frozen synthetic ranked lists through Research Agent context packing."""

import argparse
import json
from pathlib import Path

from app.rag.context_builder import build_evidence_context
from app.rag.types import EvidenceContextConfig
from app.retrieval.research_evidence import order_research_evidence
from app.retrieval.types import RetrievalHit


def replay(cases: list[dict], *, source_limit: int) -> dict:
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
        for mode in ("legacy", "fusion"):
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
            for mode in ("legacy", "fusion")
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-limit", type=int, choices=range(1, 9), default=8)
    args = parser.parse_args()
    fixture = Path(__file__).with_name("agent_evidence_replay_v1.json")
    cases = json.loads(fixture.read_text(encoding="utf-8"))
    print(json.dumps(replay(cases, source_limit=args.source_limit), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
