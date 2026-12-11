import json
import unittest
from datetime import datetime,timedelta,timezone
from unittest.mock import patch
from watchcat_budget import check_budget
from watchcat_evidence import parse_log,report_evidence
import watchcat_schedule

class ControlTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026,12,11,10,tzinfo=timezone.utc)
        self.config = {"snapshot_at": self.now.isoformat(),
                       "expires_at":(self.now+timedelta(days=7)).isoformat(),
                       "remaining_hours":715.03,"free_instances":4}

    def test_budget_conservative_window(self):
        self.assertTrue(check_budget(json.dumps(self.config),self.now))
        for cfg in ({**self.config,"remaining_hours":600},
                    {**self.config,"remaining_hours":float("nan")},
                    {**self.config,"free_instances":1},
                    {**self.config,"expires_at":(self.now+timedelta(days=8)).isoformat()}):
            self.assertFalse(check_budget(json.dumps(cfg),self.now))

    def test_budget_expiry_missing_and_tail(self):
        self.assertFalse(check_budget("",self.now))
        self.assertFalse(check_budget(json.dumps(self.config),self.now+timedelta(days=7)))
        self.assertFalse(check_budget(json.dumps(self.config),self.now+timedelta(days=7,minutes=-10)))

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
