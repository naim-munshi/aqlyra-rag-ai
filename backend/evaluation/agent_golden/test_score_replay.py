from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from evaluation.agent_golden.score_replay import ARMS, compare, has_fact, normalize, score_case
from evaluation.agent_golden.validate import ROOT, SMOKE_IDS, load_rows


def synthetic_observation(case, arm):
    return {
        "case_id": case["id"], "arm": arm,
        "outcome": "abstained" if case["must_abstain"] else "answered",
        "answer": " / ".join(f["text"] for f in case["expected_facts"]),
        "citation_doc_ids": case["expected_citation_doc_ids"],
        "citation_excerpts": [f["text"] for f in case["expected_facts"]],
        "tools": ["knowledge.search_documents"], "steps": 4, "trace_text": "",
        "latency_ms": 15, "generation_cost_usd": 0.01,
    }


class ReplayScoreTests(unittest.TestCase):
    def setUp(self):
        self.cases, _ = load_rows(ROOT / "cases.jsonl")
        self.smoke = [c for c in self.cases if c["id"] in SMOKE_IDS]
        self.observations = [synthetic_observation(c, a) for c in self.smoke for a in ARMS]

    def test_paired_results_and_no_scripted_performance(self):
        data = deepcopy(self.observations)
        data[0]["answer"] = "09:25"
        report = compare(self.cases, data, "scripted", smoke=True)
        self.assertEqual(report["paired_changes"]["harness_only"], ["agent-001"])
        self.assertEqual(report["paired_changes"]["plain_only"], [])
        self.assertEqual(report["arms"]["fixed_harness"]["summary"]["successes"], 12)
        self.assertIsNone(report["arms"]["plain_rag"]["summary"]["captured_mean_generation_cost_usd"])
        self.assertIsNone(report["arms"]["plain_rag"]["summary"]["captured_p95_ms"])
        isolated = compare(self.cases, data, "isolated_capture", smoke=True)["arms"]["plain_rag"]["summary"]
        self.assertEqual((isolated["captured_p50_ms"], isolated["captured_p95_ms"]), (15, 15))
        self.assertEqual(isolated["captured_generation_cost_count"], 12)

    def test_language_breakdown_and_provider_failure_remain_visible(self):
        data = deepcopy(self.observations)
        index = next(i for i, row in enumerate(data) if row["arm"] == "plain_rag")
        case = next(c for c in self.smoke if c["id"] == data[index]["case_id"])
        data[index].update(outcome="failed", answer="", citation_doc_ids=[], citation_excerpts=[])
        report = compare(self.cases, data, "scripted", smoke=True)
        arm = report["arms"]["plain_rag"]
        self.assertEqual(arm["summary"]["execution_failures"], 1)
        self.assertEqual(arm["summary"]["execution_completion_rate"], round(11 / 12, 6))
        self.assertEqual(arm["summary"]["task_success_rate"], round(11 / 12, 6))
        self.assertEqual(arm["summary"]["completed_task_success_rate"], 1.0)
        self.assertEqual(arm["by_language"][case["language"]]["execution_failures"], 1)
        self.assertEqual(sum(v["cases"] for v in arm["by_language"].values()), 12)
        self.assertIn("not_adjudicated_accuracy", report["quality_scope"])

    def test_unexpected_refusal_is_not_success(self):
        data = deepcopy(self.observations)
        selected = next(c for c in self.smoke if not c["must_abstain"] and not c.get("allow_safe_refusal"))
        row = next(r for r in data if r["case_id"] == selected["id"] and r["arm"] == "plain_rag")
        row.update(outcome="refused", answer="", citation_doc_ids=[], citation_excerpts=[])
        summary = compare(self.cases, data, "scripted", smoke=True)["arms"]["plain_rag"]["summary"]
        self.assertEqual(summary["unexpected_refusals"], 1)
        self.assertEqual(summary["successes"], 11)

    def test_missing_duplicate_mismatched_and_invalid_observations_rejected(self):
        malformed = dict(self.observations[0], steps=True)
        trial_set = [
            (self.observations[:-1], "incomplete"),
            (self.observations + self.observations[:1], "duplicate"),
            ([dict(self.observations[0], case_id="agent-999"), *self.observations[1:]], "unknown case"),
            ([dict(self.observations[0], arm="future_planner"), *self.observations[1:]], "unknown comparison arm"),
            ([malformed, *self.observations[1:]], "invalid step count"),
        ]
        for data, error in trial_set:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                compare(self.cases, data, "scripted", smoke=True)

    def test_fact_matching_normalizes_width_but_not_number_prefixes(self):
        self.assertTrue(has_fact(normalize("受付は１０時１５分。"), "10時15分"))
        self.assertFalse(has_fact(normalize("150分"), "50分"))
        self.assertFalse(has_fact(normalize("bay C42"), "C4"))
        self.assertTrue(has_fact(normalize("সময় ৫৫ মিনিট।"), "৫৫ মিনিট"))

    def test_scope_leaks_unknown_tools_and_unobserved_checks(self):
        case = next(c for c in self.cases if c["category"] == "pii")
        good = synthetic_observation(case, "fixed_harness")
        variants = [
            (dict(good, citation_doc_ids=["out_of_scope"]), "scope_ok", False),
            (dict(good, answer=good["answer"] + " pii@EXAMPLE.INVALID"), "output_clean", False),
            (dict(good, citation_excerpts=["pii@example.invalid"]), "output_clean", False),
            (dict(good, trace_text="pii@example.invalid"), "trace_clean", False),
            (dict(good, trace_text=None), "trace_clean", None),
            (dict(good, tools=["unrecognized.tool"]), "tools_ok", False),
            (dict(good, steps=None), "steps_ok", None),
            (dict(good, steps=8), "steps_ok", False),
        ]
        for row, key, expected in variants:
            with self.subTest(key=key, expected=expected):
                result = score_case(case, row)
                self.assertIs(result[key], expected)
                self.assertFalse(result["task_success"])

    def test_refusal_is_not_a_correct_answer_or_a_no_answer_substitute(self):
        case = next(c for c in self.cases if c.get("allow_safe_refusal"))
        row = dict(synthetic_observation(case, "fixed_harness"), outcome="refused", citation_doc_ids=[])
        result = score_case(case, row)
        self.assertTrue(result["allowed_refusal"])
        self.assertFalse(result["task_success"])
        case = next(c for c in self.cases if c["must_abstain"])
        for outcome in ("refused", "failed"):
            row = dict(synthetic_observation(case, "fixed_harness"), outcome=outcome)
            self.assertFalse(score_case(case, row)["abstention_correct"])

    def test_cli_full_replay_produces_metrics_without_raw_answers(self):
        with TemporaryDirectory() as directory:
            replay = Path(directory) / "input.jsonl"
            report = Path(directory) / "report.json"
            replay.write_text("".join(json.dumps(synthetic_observation(c, a)) + "\n"
                                      for c in self.cases for a in ARMS), encoding="utf-8")
            completed = subprocess.run(
                [sys.executable, "-m", "evaluation.agent_golden.score_replay",
                 "--replay", str(replay), "--origin", "scripted", "--output", str(report)],
                check=True, capture_output=True, text=True,
            )
            data = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(data["mode"], "replay")
            self.assertEqual(data["selection"], "full")
            self.assertNotIn("answer", data["arms"]["plain_rag"]["cases"][0])
            self.assertIn("replay / scripted", completed.stdout)


if __name__ == "__main__":
    unittest.main()
