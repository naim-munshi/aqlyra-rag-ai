import json
import unittest
from datetime import datetime,timedelta,timezone
from unittest.mock import patch
from watchcat_budget import check_budget
from watchcat_evidence import parse_log,report_evidence,run_readiness,audit_exit
import watchcat_schedule

class ControlTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026,12,11,10,tzinfo=timezone.utc)
        self.config = {"snapshot_at": self.now.isoformat(),
                       "expires_at":(self.now+timedelta(days=5)).isoformat(),
                       "remaining_hours":706.48,"free_instances":5}

    def test_budget_conservative_window(self):
        self.assertTrue(check_budget(json.dumps(self.config),self.now))
        for cfg in ({**self.config,"remaining_hours":600},
                    {**self.config,"remaining_hours":float("nan")},
                    {**self.config,"free_instances":1},
                    {**self.config,"free_instances":4},
                    {**self.config,"expires_at":(self.now+timedelta(days=7)).isoformat()},
                    {**self.config,"expires_at":(self.now+timedelta(days=8)).isoformat()}):
            self.assertFalse(check_budget(json.dumps(cfg),self.now))

    def test_five_service_exact_budget_boundary(self):
        # 5 * (120 hours + 0.25 idle tail) + 24 hours = 625.25.
        self.assertTrue(check_budget(json.dumps({**self.config,"remaining_hours":625.25}),self.now))
        self.assertFalse(check_budget(json.dumps({**self.config,"remaining_hours":625.24}),self.now))
        self.assertFalse(check_budget(json.dumps({**self.config,"free_instances":4}),self.now))

    def test_budget_expiry_missing_and_tail(self):
        self.assertFalse(check_budget("",self.now))
        self.assertFalse(check_budget(json.dumps(self.config),self.now+timedelta(days=5)))
        self.assertFalse(check_budget(json.dumps(self.config),self.now+timedelta(days=5,minutes=-20)))

    def test_missing_budget_cannot_skip_probe_and_report_green(self):
        from pathlib import Path
        workflow = (Path(__file__).resolve().parents[2] / ".github/workflows/aqlyra-free-watchdog.yml").read_text()
        probe = workflow.split("\n  probe:\n",1)[1].split("\n  scheduler-audit:\n",1)[0]
        self.assertIn("if: github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'", probe)
        self.assertNotIn("vars.WATCHCAT_BUDGET != ''", probe)
        self.assertLess(probe.index("run: python3 scripts/ops/watchcat_budget.py"),
                        probe.index("run: python3 scripts/ops/aqlyra_watchdog.py"))
        self.assertFalse(check_budget("",self.now))

    def test_no_request_evidence_fails_coverage(self):
        report=report_evidence([],self.now)
        self.assertTrue(report["coverage_warning"])
        self.assertEqual(report["max_observed_attempt_gap_seconds"],86400)
        self.assertIsNone(report["initial_user_path_observed_rate"])

    def test_initial_frontend_and_origin_are_separate(self):
        raw=json.dumps({"label":"Frontend initial user path","attempt":1,"started_at":self.now.isoformat(),"outcome":"http_503"})
        rows=parse_log("2026-12-11 WATCHCAT_REQUEST "+raw)
        report=report_evidence(rows,self.now)
        self.assertEqual(report["initial_user_path_observed"],1)
        self.assertEqual(report["initial_user_path_ready"],0)
        self.assertEqual(report["observed_origin_attempts"],0)
        self.assertTrue(report["coverage_warning"])

    def test_run_start_success_is_not_probe_coverage(self):
        runs=[{"id":i,"event":"schedule","status":"completed","conclusion":"failure",
               "run_started_at":(self.now-timedelta(minutes=i*6)).isoformat()} for i in range(241)]
        self.assertFalse(watchcat_schedule.summarize(runs,self.now,24)["coverage_warning"])
        self.assertTrue(report_evidence([],self.now)["coverage_warning"])

    def attempt(self,label,outcome,minutes=0,attempt=1):
        return {"label":label,"outcome":outcome,"attempt":attempt,
                "started_at":self.now-timedelta(minutes=minutes)}

    def gate(self,rows,**kwargs):
        return audit_exit({**report_evidence(rows,self.now),"missing_run_evidence":0,
                           "failed_probe_runs":0,"incomplete_probe_runs":0,
                           "truncated":False,**kwargs})

    def test_continuous_transport_errors_never_pass_readiness(self):
        rows=[self.attempt(label,"transport_error",i*6) for i in range(241)
              for label in ("API dependency readiness","Frontend initial user path")]
        report=report_evidence(rows,self.now)
        self.assertFalse(report["coverage_warning"])
        self.assertFalse(report["initial_user_path_coverage_warning"])
        self.assertTrue(report["readiness_warning"])
        self.assertEqual(report["origin_ready_attempts"],0)
        self.assertEqual(self.gate(rows),1)

    def test_sparse_initial_path_cannot_pass_with_dense_origin_retries(self):
        rows=[self.attempt("API dependency readiness","first_attempt_ready",i*6)
              for i in range(241)]
        rows.append(self.attempt("Frontend initial user path","first_attempt_ready"))
        report=report_evidence(rows,self.now)
        self.assertEqual(report["initial_user_path_observed_rate"],1.0)
        self.assertFalse(report["readiness_warning"])
        self.assertEqual(report["max_observed_attempt_gap_seconds"],360)
        self.assertEqual(report["max_initial_user_path_gap_seconds"],86400)
        self.assertTrue(report["initial_user_path_coverage_warning"])
        self.assertTrue(report["coverage_warning"])
        self.assertEqual(self.gate(rows),1)

    def test_initial_path_coverage_boundary_and_window_edges(self):
        origin=[self.attempt("API dependency readiness","first_attempt_ready",i*6)
                for i in range(241)]
        frontend=[self.attempt("Frontend initial user path","first_attempt_ready",i*12)
                  for i in range(121)]
        # Twelve minutes meets the gap limit but misses half the nominal slots.
        self.assertEqual(self.gate(origin+frontend),1)
        self.assertEqual(report_evidence(origin+frontend,self.now)["initial_slots_observed"],120)
        report=report_evidence(origin+frontend[2:],self.now)
        self.assertEqual(report["max_initial_user_path_gap_seconds"],1440)
        self.assertTrue(report["initial_user_path_coverage_warning"])
        self.assertEqual(self.gate(origin+frontend[2:]),1)

    def test_slot_coverage_counts_each_first_attempt_once(self):
        rows = [self.attempt(label, "first_attempt_ready", i*6+3) for i in range(240)
                for label in ("API dependency readiness", "Frontend initial user path")]
        for missing in (12, 13):
            absent = {self.now-timedelta(minutes=i*12+3) for i in range(missing)}
            sample = [r for r in rows if r["label"].startswith("Frontend") or
                      r["started_at"] not in absent]
            sample += [self.attempt("API dependency readiness", "recovered", i*12+3, 2)
                       for i in range(missing)]
            report = report_evidence(sample + sample, self.now)
            self.assertEqual(report["origin_slots_observed"], 240-missing)
            self.assertEqual(self.gate(sample + sample), int(missing > 12))

    def test_budget_denied_stays_red_without_request_evidence(self):
        import watchcat_evidence as ev
        job = {"id": 1, "name": "Public frontend and backend readiness",
               "status": "completed", "conclusion": "failure"}
        with patch.object(ev, "api", side_effect=[json.dumps({"jobs":[job]}),
                          "2026-12-26T18:28:06Z Watchcat approved bounded budget: DENIED (missing)"]):
            self.assertEqual(ev.read_run("owner/repo", {"id":1}), ([], "budget_denied"))
        self.assertEqual(self.gate([], budget_denied_runs=1), 1)

    def test_missing_budget_diagnostic_is_explicit(self):
        import watchcat_budget as budget
        with patch.dict("os.environ", {"WATCHCAT_BUDGET":""}), patch("builtins.print") as log:
            self.assertEqual(budget.main(), 1)
            self.assertIn("WATCHCAT_BUDGET missing", log.call_args.args[0])

    def test_healthy_coverage_and_readiness_pass(self):
        rows=[self.attempt(label,"first_attempt_ready",i*6) for i in range(241)
              for label in ("API dependency readiness","Frontend initial user path")]
        self.assertEqual(self.gate(rows),0)
        for extra in ({"failed_probe_runs":1},{"incomplete_probe_runs":1},{"missing_run_evidence":1},{"truncated":True}):
            self.assertEqual(self.gate(rows,**extra),1)

    def test_per_run_requires_initial_and_origin_evidence(self):
        initial=self.attempt("Frontend initial user path","first_attempt_ready")
        direct=self.attempt("API dependency readiness","first_attempt_ready")
        self.assertEqual(run_readiness([initial,direct],"success"),"ready")
        self.assertEqual(run_readiness([initial,direct],"failure"),"failed")
        self.assertEqual(run_readiness([initial],"success"),"incomplete")
        self.assertEqual(run_readiness([direct],"success"),"incomplete")
        self.assertEqual(run_readiness([initial,{**direct,"outcome":"http_503"}],"success"),"failed")
        self.assertEqual(run_readiness([{**initial,"outcome":"http_429"}],"failure"),"failed")

    def test_recovered_is_not_initial_ready(self):
        initial=self.attempt("Frontend initial user path","http_503")
        direct=self.attempt("API dependency readiness","first_attempt_ready")
        recovery=self.attempt("Frontend post-origin recovery","first_attempt_ready")
        self.assertEqual(run_readiness([initial,direct,recovery],"success"),"ready")
        self.assertTrue(report_evidence([initial,direct,recovery],self.now)["readiness_warning"])

    def test_scheduler_cli_fails_missing_data(self):
        from io import StringIO
        with patch("sys.argv",["watchcat_schedule.py"]),patch("sys.stdin",StringIO("[]")),patch.dict("os.environ",{"GITHUB_STEP_SUMMARY":""}):
            self.assertEqual(watchcat_schedule.main(),1)

    def test_distinct_run_ids_same_start(self):
        t=self.now.isoformat()
        rows=[{"id":i,"event":"schedule","status":"completed","conclusion":"success","run_started_at":t} for i in (1,2)]
        self.assertEqual(watchcat_schedule.summarize(rows,self.now,24)["successful_workflows"],2)

if __name__ == "__main__":
    unittest.main()
