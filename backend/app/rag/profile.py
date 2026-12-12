"""Draft shared policy contract. Not connected to production routing.

Profiles restrict existing stages; they never grant permission, raise a
provider cap, or substitute for the authoritative runtime budget guard.
"""
from dataclasses import dataclass
from enum import Enum


class RagMode(str, Enum):
    FAST = "fast"
    SMART = "smart"
    RESEARCH = "research"


class Stage(str, Enum):
    REWRITE = "rewrite"
    RERANK = "rerank"
    VERIFY = "verify"
    REPAIR = "repair"
    NATIVE_THINKING = "native_thinking"
    MULTI_QUERY = "multi_query"


@dataclass(frozen=True, slots=True)
class Budget:
    retrievals: int
    generation_attempts: int
    input_tokens: int
    output_tokens: int
    deadline_seconds: int

    def __post_init__(self):
        for value in (self.retrievals, self.generation_attempts,
                      self.input_tokens, self.output_tokens, self.deadline_seconds):
            if type(value) is not int or value < 1:
                raise ValueError("Positive integer budget required")

    def bounded_by(self, ceiling: "Budget") -> "Budget":
        return Budget(min(self.retrievals, ceiling.retrievals),
                      min(self.generation_attempts, ceiling.generation_attempts),
                      min(self.input_tokens, ceiling.input_tokens),
                      min(self.output_tokens, ceiling.output_tokens),
                      min(self.deadline_seconds, ceiling.deadline_seconds))


@dataclass(frozen=True, slots=True)
class RagProfile:
    mode: RagMode
    budget: Budget
    stages: frozenset[Stage]


def resolve_profile(mode: RagMode, *, requested: Budget, runtime_ceiling: Budget,
                    baseline_stages: frozenset[Stage],
                    enabled_stages: frozenset[Stage],
                    evidence_approved: frozenset[Stage],
                    candidate_stages: frozenset[Stage] = frozenset()) -> RagProfile:
    """Resolve an explicit, already authorized experiment configuration.

    No live flags are changed here. An attempt includes retries; runtime
    instrumentation must count actual provider attempts before integration.
    """
    if not isinstance(mode, RagMode):
        raise ValueError("Unknown RAG mode")
    for group in (baseline_stages, enabled_stages, evidence_approved, candidate_stages):
        if not isinstance(group, frozenset) or not all(isinstance(x, Stage) for x in group):
            raise ValueError("Expected immutable known stages")
    if not baseline_stages <= enabled_stages:
        raise ValueError("Baseline stages must already be enabled")
    additions = candidate_stages - baseline_stages
    if mode is RagMode.FAST and additions:
        raise ValueError("Fast preserves the baseline")
    if mode is RagMode.SMART and len(additions) > 1:
        raise ValueError("Smart ablation permits one candidate change")
    if not additions <= enabled_stages or not additions <= evidence_approved:
        raise ValueError("Candidate stage lacks runtime enablement or evidence approval")
    stages = baseline_stages | additions
    if Stage.REPAIR in stages and Stage.VERIFY not in stages:
        raise ValueError("Repair requires verification")
    if Stage.MULTI_QUERY in stages and mode is not RagMode.RESEARCH:
        raise ValueError("Multi-query expansion remains in Research")
    budget = requested.bounded_by(runtime_ceiling)
    if Stage.MULTI_QUERY not in stages:
        budget = Budget(1, budget.generation_attempts, budget.input_tokens,
                        budget.output_tokens, budget.deadline_seconds)
    return RagProfile(mode, budget, stages)
