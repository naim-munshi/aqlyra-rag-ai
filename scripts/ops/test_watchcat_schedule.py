import unittest
from datetime import datetime, timedelta, timezone
from watchcat_schedule import summarize


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)

    def run_at(self, minutes, **kwargs):
        return dict(event="schedule", status="completed", conclusion="success",
                    run_started_at=(self.now - timedelta(minutes=minutes)).isoformat(), **kwargs)

    def test_regular_runs(self):
        report = summarize([self.run_at(i) for i in range(0, 1441, 8)], self.now, 24)
        self.assertFalse(report["coverage_warning"])
        self.assertEqual(report["max_run_start_gap_seconds"], 480)

    def test_missing_runs_are_not_success(self):
        report = summarize([], self.now, 24)
        self.assertTrue(report["coverage_warning"])
        self.assertEqual(report["max_run_start_gap_seconds"], 86400)

    def test_naive_or_malformed_timestamps_are_not_evidence(self):
        runs = [{**self.run_at(5), "run_started_at": "2026-12-09T11:55:00"},
                {**self.run_at(5), "run_started_at": "invalid"}]
        self.assertEqual(summarize(runs, self.now, 24)["completed_scheduled_runs"], 0)

    def test_failed_and_unknown_runs_are_distinct(self):
        runs = [self.run_at(5), {**self.run_at(11), "conclusion": "failure"},
                {**self.run_at(17), "conclusion": "cancelled"},
                {**self.run_at(23), "status": "in_progress", "conclusion": None}]
        report = summarize(runs, self.now, 24)
        self.assertEqual(report["successful_workflows"], 1)
        self.assertEqual(report["failed_or_timed_out_workflows"], 1)
        self.assertEqual(report["cancelled_skipped_or_unknown_workflows"], 1)
        self.assertEqual(report["pending_started_workflows"], 1)
        self.assertIsNone(report["first_attempt_availability"])

    def test_duplicates_and_cancelled_runs(self):
        good = self.run_at(5)
        cancelled = {**self.run_at(10), "conclusion": "cancelled"}
        manual = {**self.run_at(20), "event": "workflow_dispatch"}
        report = summarize([good, good, cancelled, manual], self.now, 24)
        self.assertEqual(report["completed_scheduled_runs"], 1)
        self.assertTrue(report["coverage_warning"])


if __name__ == "__main__":
    unittest.main()
