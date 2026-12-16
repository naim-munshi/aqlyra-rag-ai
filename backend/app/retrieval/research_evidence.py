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


def prioritize_rank_coverage(groups: list[list[RetrievalHit]], *, limit: int) -> list[RetrievalHit]:
    """Greedy diminishing-return coverage of ranked queries.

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
