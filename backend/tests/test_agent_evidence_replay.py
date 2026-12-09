"""Freeze the ranking replay and verify both controls and known regressions."""
import json
from pathlib import Path

from evaluation.replay_agent_evidence import replay

ROOT = Path(__file__).parents[1] / "evaluation"


def test_replay_matches_captured_results():
    cases = json.loads((ROOT / "agent_evidence_replay_v1.json").read_text(encoding="utf-8"))
    assert len({case["id"] for case in cases}) == len(cases) == 8
    for limit in (2, 8):
        report = ROOT / "evidence" / f"agent_evidence_replay_{limit}.json"
        actual = replay(cases, source_limit=limit)
        assert actual == json.loads(report.read_text(encoding="utf-8"))


def test_two_slot_control_and_tradeoff_remain_visible():
    cases = json.loads((ROOT / "agent_evidence_replay_v1.json").read_text(encoding="utf-8"))
    rows = {row["id"]: row for row in replay(cases, source_limit=2)["cases"]}
    for mode in ("legacy", "fusion"):
        assert rows["no-hits"][mode]["empty_context"]
        assert not rows["topical-but-unanswered"][mode]["empty_context"]
        assert rows["topical-but-unanswered"][mode]["complete_required_evidence"] is None
    assert rows["one-list"]["legacy"] == rows["one-list"]["fusion"]
    assert rows["policy-change"]["legacy"]["complete_required_evidence"]
    assert not rows["policy-change"]["fusion"]["complete_required_evidence"]
    assert not rows["three-queries"]["legacy"]["complete_required_evidence"]
    assert rows["three-queries"]["fusion"]["complete_required_evidence"]
