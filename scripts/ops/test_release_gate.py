"""Offline checks for the Aqlyra release decision gate."""
from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import pathlib
import unittest
from unittest.mock import patch

path = pathlib.Path(__file__).with_name("release_gate.py")
spec = importlib.util.spec_from_file_location("aqlyra_release_gate", path)
assert spec is not None and spec.loader is not None
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class ReleaseGateTests(unittest.TestCase):
    def setUp(self):
        self.sha = "a" * 40
        self.main = {"protected": True, "commit": {"sha": "b" * 40}}
        self.release = {"protected": True, "commit": {"sha": self.sha}}
        self.rulesets = [{
            "target": "branch",
            "enforcement": "active",
            "conditions": {
                "ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}
            },
            "bypass_actors": [],
            "rules": [
                {"type": "deletion"},
                {"type": "non_fast_forward"},
                {"type": "pull_request", "parameters": {
                    "required_approving_review_count": 1,
                    "require_last_push_approval": True,
                    "dismiss_stale_reviews_on_push": True,
                    "required_review_thread_resolution": True,
                }},
                {"type": "required_status_checks", "parameters": {
                    "strict_required_status_checks_policy": True,
                    "required_status_checks": [
                        {"context": context} for context in gate.CHECK_CONTEXTS
                    ]
                }},
            ],
        }]
        release_ruleset = copy.deepcopy(self.rulesets[0])
        release_ruleset["conditions"]["ref_name"]["include"] = ["refs/heads/" + gate.RELEASE_BRANCH]
        release_ruleset["rules"][3]["parameters"]["required_status_checks"] = [
            {"context": context} for context in gate.RELEASE_CHECK_CONTEXTS
        ]
        self.rulesets.append(release_ruleset)
        self.runs = {
            "workflow_runs": [
                {
                    "head_sha": self.sha,
                    "name": name,
                    "status": "completed",
                    "conclusion": "success",
                }
                for name in gate.REQUIRED
            ]
        }

    def test_exact_sha_green_with_protected_main_passes_automated_gate(self):
        ok, issues, sha = gate.evaluate(self.main, self.release, self.runs, self.rulesets)
        self.assertTrue(ok)
        self.assertEqual(issues, [])
        self.assertEqual(sha, self.sha)

    def test_green_head_is_rejected_when_reviewed_commit_differs(self):
        ok, errors, observed = gate.evaluate(
            self.main, self.release, self.runs, self.rulesets, expected_sha="c" * 40
        )
        self.assertFalse(ok)
        self.assertEqual(observed, self.sha)
        self.assertIn("Release branch HEAD does not match the expected commit", errors)

    def test_cli_rejects_short_sha_without_network(self):
        with patch.object(gate, "github_api") as api, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                gate.main(["--expected-sha", self.sha[:7]])
        self.assertEqual(caught.exception.code, 2)
        api.assert_not_called()

    def test_cli_rechecks_release_head_and_never_grants_production_approval(self):
        for last_sha in (self.sha, "c" * 40):
            with self.subTest(last_sha=last_sha):
                responses = [
                    self.main, self.release, self.runs,
                    [{"target": "branch", "enforcement": "active", "id": 1},
                     {"target": "branch", "enforcement": "active", "id": 2}],
                    self.rulesets[0], self.rulesets[1], {"commit": {"sha": last_sha}},
                ]
                output = io.StringIO()
                with patch.object(gate, "github_api", side_effect=responses) as api:
                    with contextlib.redirect_stdout(output):
                        code = gate.main(["--json", "--expected-sha", self.sha])
                self.assertEqual(api.call_args_list[1], api.call_args_list[-1])
                report = json.loads(output.getvalue())
                stable = last_sha == self.sha
                self.assertEqual(code, 0 if stable else 1)
                self.assertIs(report["automated_gate_passed"], stable)
                self.assertIs(report["production_approved"], False)
                self.assertEqual(report["expected_sha"], self.sha)

    def test_unprotected_main_fails_even_with_all_checks_green(self):
        self.main["protected"] = False
        ok, errors, _ = gate.evaluate(self.main, self.release, self.runs, self.rulesets)
        self.assertFalse(ok)
        self.assertTrue(any("NOT branch protected" in x for x in errors))

    def test_old_commit_successes_cannot_bypass_failed_current_head(self):
        self.runs["workflow_runs"].pop()
        self.runs["workflow_runs"].append({
            "head_sha": "c" * 40,
            "name": next(iter(gate.REQUIRED)),
            "status": "completed",
            "conclusion": "success",
        })
        ok, errors, _ = gate.evaluate(self.main, self.release, self.runs, self.rulesets)
        self.assertFalse(ok)
        self.assertTrue(any("Required CI not green" in x for x in errors))

    def test_unknown_branch_head_and_missing_status_fail_closed(self):
        self.release["commit"]["sha"] = "bad"
        ok, errors, _ = gate.evaluate(self.main, self.release, self.runs, self.rulesets)
        self.assertFalse(ok)
        self.assertTrue(any("HEAD is unknown" in x for x in errors))

    def test_incomplete_or_cancelled_check_is_never_accepted(self):
        self.runs["workflow_runs"][0]["status"] = "in_progress"
        self.runs["workflow_runs"][0]["conclusion"] = None
        ok, errors, _ = gate.evaluate(self.main, self.release, self.runs, self.rulesets)
        self.assertFalse(ok)
        self.assertTrue(any("Required CI not green" in x for x in errors))

    def test_protected_flag_without_approved_ruleset_is_not_enough(self):
        self.rulesets = []
        ok, errors, _ = gate.evaluate(
            self.main, self.release, self.runs, self.rulesets
        )
        self.assertFalse(ok)
        self.assertTrue(any("No verified active default-branch ruleset" in x for x in errors))

    def test_ruleset_without_required_job_or_force_push_protection_fails(self):
        self.rulesets[0]["rules"].pop(1)  # non_fast_forward
        ok, _, _ = gate.evaluate(
            self.main, self.release, self.runs, self.rulesets
        )
        self.assertFalse(ok)

        self.rulesets[0]["rules"].insert(1, {"type": "non_fast_forward"})
        checks = self.rulesets[0]["rules"][3]["parameters"]["required_status_checks"]
        checks.pop()
        ok, _, _ = gate.evaluate(
            self.main, self.release, self.runs, self.rulesets
        )
        self.assertFalse(ok)

    def test_old_green_attempt_cannot_hide_newer_failed_run(self):
        name = self.runs["workflow_runs"][0]["name"]
        self.runs["workflow_runs"][0]["run_number"] = 7
        self.runs["workflow_runs"].append({
            "head_sha": self.sha, "name": name, "run_number": 8,
            "status": "completed", "conclusion": "failure",
        })
        ok, errors, _ = gate.evaluate(
            self.main, self.release, self.runs, self.rulesets
        )
        self.assertFalse(ok)
        self.assertTrue(any("Required CI not green" in x for x in errors))

    def test_ruleset_requires_latest_push_stale_dismissal_and_resolved_threads(self):
        parameters = self.rulesets[0]["rules"][2]["parameters"]
        for key in (
            "require_last_push_approval",
            "dismiss_stale_reviews_on_push",
            "required_review_thread_resolution",
        ):
            original = parameters[key]
            parameters[key] = False
            ok, _, _ = gate.evaluate(
                self.main, self.release, self.runs, self.rulesets
            )
            self.assertFalse(ok, key)
            parameters[key] = original

    def test_ruleset_with_any_bypass_actor_fails_closed(self):
        self.rulesets[0]["bypass_actors"] = [{"actor_id": 123, "bypass_mode": "always"}]
        ok, _, _ = gate.evaluate(
            self.main, self.release, self.runs, self.rulesets
        )
        self.assertFalse(ok)

    def test_ruleset_requires_strict_exact_required_status_contexts(self):
        parameters = self.rulesets[0]["rules"][3]["parameters"]
        parameters["strict_required_status_checks_policy"] = False
        ok, _, _ = gate.evaluate(
            self.main, self.release, self.runs, self.rulesets
        )
        self.assertFalse(ok)
        parameters["strict_required_status_checks_policy"] = True
        parameters["required_status_checks"].append({"context": "unreviewed-extra-check"})
        ok, _, _ = gate.evaluate(
            self.main, self.release, self.runs, self.rulesets
        )
        self.assertFalse(ok)

    def test_release_gate_defaults_to_scoped_core_branch(self):
        self.assertEqual(
            gate.RELEASE_BRANCH,
            "release/core-without-study-abroad-20261027",
        )

    def test_cli_respects_candidate_branch_and_uses_exact_sha(self):
        from unittest.mock import patch
        import contextlib
        import io
        import json

        calls = []

        def mocked_github_api(path):
            calls.append(path)
            if path == "/branches/main":
                return self.main
            if path == "/branches/release-candidate-test":
                return self.release
            if path == "/actions/runs?branch=release-candidate-test&per_page=100":
                return self.runs
            if path == "/rulesets":
                return [{"id": 42, "target": "branch", "enforcement": "active"},
                        {"id": 43, "target": "branch", "enforcement": "active"}]
            if path == "/rulesets/42":
                return self.rulesets[0]
            if path == "/rulesets/43":
                rule = copy.deepcopy(self.rulesets[1])
                rule["conditions"]["ref_name"]["include"] = ["refs/heads/release-candidate-test"]
                return rule
            raise AssertionError("Unexpected API path: " + path)

        stream = io.StringIO()
        with patch.object(gate, "github_api", side_effect=mocked_github_api):
            with contextlib.redirect_stdout(stream):
                result = gate.main([
                    "--json", "--release-branch", "release-candidate-test", "--expected-sha", self.sha
                ])
        report = json.loads(stream.getvalue())
        self.assertEqual(result, 0)
        self.assertEqual(report["release_branch"], "release-candidate-test")
        self.assertEqual(report["head_sha"], self.sha)
        self.assertTrue(report["automated_gate_passed"])
        self.assertFalse(report["production_approved"])
        self.assertIn(
            "/actions/runs?branch=release-candidate-test&per_page=100",
            calls,
        )

    def test_branch_specific_ruleset_does_not_protect_main(self):
        self.rulesets[0]["conditions"]["ref_name"]["include"] = [
            "refs/heads/development"
        ]
        ok, _, _ = gate.evaluate(
            self.main, self.release, self.runs, self.rulesets
        )
        self.assertFalse(ok)



    def test_missing_explicit_reviewed_sha_fails_before_network(self):
        with patch.object(gate, "github_api") as api, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                gate.main(["--json"])
        api.assert_not_called()

    def test_release_protection_and_exact_ruleset_are_mandatory(self):
        self.release["protected"] = False
        self.assertFalse(gate.evaluate(self.main, self.release, self.runs, self.rulesets)[0])
        self.release["protected"] = True
        self.assertFalse(gate.evaluate(self.main, self.release, self.runs, self.rulesets[:1])[0])
        ref = self.rulesets[1]["conditions"]["ref_name"]
        ref["include"] = ["refs/heads/release/**"]
        self.assertFalse(gate.evaluate(self.main, self.release, self.runs, self.rulesets)[0])
        ref["include"] = ["refs/heads/" + gate.RELEASE_BRANCH]
        ref["exclude"] = ["refs/heads/release/**"]
        self.assertFalse(gate.evaluate(self.main, self.release, self.runs, self.rulesets)[0])

    def test_semantic_worker_workflow_and_release_context_are_mandatory(self):
        self.assertIn("Isolated Semantic Worker Acceptance", gate.REQUIRED)
        for run in self.runs["workflow_runs"]:
            if run["name"] == "Isolated Semantic Worker Acceptance":
                run["conclusion"] = "failure"
        self.assertFalse(gate.evaluate(self.main, self.release, self.runs, self.rulesets)[0])
        self.assertIn("Real semantic inference within 512MiB", gate.RELEASE_CHECK_CONTEXTS)
        self.assertIn("PostgreSQL 18 staged tenant RLS acceptance", gate.RELEASE_CHECK_CONTEXTS)
        checks = self.rulesets[1]["rules"][3]["parameters"]["required_status_checks"]
        checks.pop()
        self.assertFalse(gate.verified_release_ruleset(self.rulesets, gate.RELEASE_BRANCH))


if __name__ == "__main__":
    unittest.main()
