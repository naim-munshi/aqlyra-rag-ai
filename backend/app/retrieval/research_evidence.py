"""Combine ranked document evidence from an agent's bounded retrieval queries."""
from collections.abc import Sequence
from dataclasses import replace
from math import fsum

from app.retrieval.rank_fusion import DEFAULT_RRF_K
from app.retrieval.types import RetrievalHit


def order_research_evidence(
    query_hits: Sequence[Sequence[RetrievalHit]], *, limit: int, use_rank_fusion: bool,
) -> list[RetrievalHit]:
    """Preserve local scores on the legacy path; fuse ranks only across result lists."""
    if limit < 1:
        return []
    groups = [hits for hits in query_hits if hits]
    by_id: dict[str, RetrievalHit] = {}
    if not use_rank_fusion or len(groups) < 2:
        for hits in groups:
            for hit in hits:
                by_id.setdefault(hit.chunk_id, hit)
        return sorted(by_id.values(), key=_existing_score, reverse=True)[:limit]

    ranks: dict[str, list[int]] = {}
    for hits in groups:
        seen: set[str] = set()
        for hit in hits:
            if hit.chunk_id in seen:
                continue
            seen.add(hit.chunk_id)
            by_id.setdefault(hit.chunk_id, hit)
            ranks.setdefault(hit.chunk_id, []).append(len(seen))

    scores = {
        chunk_id: fsum(1 / (DEFAULT_RRF_K + rank) for rank in chunk_ranks)
        for chunk_id, chunk_ranks in ranks.items()
    }
    ordered = sorted(
        by_id,
        key=lambda key: (-scores[key], min(ranks[key]), key),
    )[:limit]
    # The context builder sorts by ranking_score independently. Carry the
    # fused score through that boundary without changing similarity or content.
    return [replace(by_id[key], ranking_score=scores[key]) for key in ordered]


def _existing_score(hit: RetrievalHit) -> float:
    return hit.ranking_score if hit.ranking_score is not None else hit.similarity_score
