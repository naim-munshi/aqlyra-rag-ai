"""No network requests; synthetic watchdog responses only."""
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

import aqlyra_watchdog as watchdog


class WatchdogTests(unittest.TestCase):
    def test_frontend_contract(self):
        self.assertTrue(watchdog.frontend_ready(b'{"status":"ready"}'))
        self.assertFalse(watchdog.frontend_ready(b'{"status":"unavailable"}'))
        self.assertFalse(watchdog.frontend_ready(b'[]'))

    def test_api_contract(self):
        self.assertTrue(watchdog.api_ready(b'{"status":"ready","service":"aqlyra-rag-ai","checks":{"database":"ready","redis":"ready"}}'))
        self.assertFalse(watchdog.api_ready(b'{"status":"ready","service":"other","checks":{"database":"ready"}}'))
        self.assertFalse(watchdog.api_ready(b'{"status":"ready","service":"aqlyra-rag-ai","checks":{"database":"ready","redis":"down"}}'))
        self.assertFalse(watchdog.api_ready(b'{"status":"ready","service":"aqlyra-rag-ai","checks":{}}'))

    def test_transient_failure_recovers(self):
        fetch = Mock(side_effect=[URLError("synthetic"), b'{"status":"unavailable"}', b'{"status":"ready"}'])
        sleep = Mock()
        self.assertTrue(watchdog.probe("fake", "https://example.invalid", watchdog.frontend_ready, fetch=fetch, sleep=sleep))
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_incomplete_http_body_is_bounded_and_recorded(self):
        from http.client import IncompleteRead
        for recover in (True, False):
            fetch = Mock(side_effect=[IncompleteRead(b"partial"),
                                      b'{"status":"ready"}' if recover else IncompleteRead(b"")])
            evidence = []
            delay = Mock()
            ok = watchdog.probe("fake", "https://example.invalid", watchdog.frontend_ready,
                                fetch=fetch, sleep=delay, evidence=evidence, max_attempts=2)
            self.assertEqual(ok, recover)
            self.assertEqual(fetch.call_count, 2)
            delay.assert_called_once_with(3)
            self.assertEqual(evidence[0]["first_outcome"], "transport_error")
            self.assertEqual(evidence[0]["outcome"], "recovered" if recover else "transport_error")

    def test_failure_is_bounded(self):
        fetch = Mock(return_value=b'<html>error</html>')
        sleep = Mock()
        self.assertFalse(watchdog.probe("fake", "https://example.invalid", watchdog.frontend_ready, fetch=fetch, sleep=sleep))
        self.assertEqual(fetch.call_count, watchdog.ATTEMPTS)
        self.assertEqual(sleep.call_count, watchdog.ATTEMPTS - 1)

    def test_only_fixed_get_endpoints(self):
        with patch.object(watchdog, "probe", side_effect=[True, True]) as probe, patch.dict(watchdog.os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            self.assertEqual(watchdog.main(), 0)
        self.assertEqual([call.args[1] for call in probe.call_args_list], [watchdog.FRONTEND + "/api/health", watchdog.API + "/readiness"])

    def test_dependency_failure_fails_job(self):
        with patch.object(watchdog, "probe", side_effect=[False, False, True, False]), patch.dict(watchdog.os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            self.assertEqual(watchdog.main(), 1)

    def test_cold_start_recovers_after_frontend_warmup(self):
        with patch.object(watchdog, "probe", side_effect=[False, False, True, True]) as probe, patch.dict(watchdog.os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            self.assertEqual(watchdog.main(), 0)
        self.assertEqual(probe.call_args_list[-1].args[1], watchdog.API + "/readiness")

    def test_both_failed_does_not_repeat(self):
        with patch.object(watchdog, "probe", side_effect=[False, False, False]) as probe, patch.dict(watchdog.os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            self.assertEqual(watchdog.main(), 1)
        self.assertEqual(probe.call_count, 3)

    def test_evidence_separates_initial_readiness_from_recovery(self):
        records = []
        fetch = Mock(side_effect=[b'{"status":"unavailable"}', b'{"status":"ready"}'])
        self.assertTrue(watchdog.probe("fake", "https://example.invalid", watchdog.frontend_ready,
                                      fetch=fetch, sleep=Mock(), clock=lambda: 1.0, evidence=records))
        self.assertEqual(records[0]["outcome"], "recovered")
        self.assertFalse(records[0]["first_attempt_ready"])
        self.assertEqual(records[0]["attempts"], 2)

    def test_terminal_http_does_not_amplify_rate_limit(self):
        records = []
        fetch = Mock(side_effect=HTTPError("https://example.invalid", 429, "limited", {}, None))
        sleep = Mock()
        self.assertFalse(watchdog.probe("fake", "https://example.invalid", watchdog.frontend_ready,
                                       fetch=fetch, sleep=sleep, evidence=records))
        self.assertEqual(records[0]["outcome"], "http_429")
        self.assertEqual(fetch.call_count, 1)
        sleep.assert_not_called()

    def test_backend_rate_limit_skips_proxy_and_recovery(self):
        def limited(*args, evidence, **kwargs):
            if not evidence:
                evidence.append({"terminal": False, "outcome": "not_ready"})
            else:
                evidence.append({"terminal": True, "outcome": "http_429"})
            return False
        with patch.object(watchdog, "probe", side_effect=limited) as probe, patch.dict(watchdog.os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            self.assertEqual(watchdog.main(), 1)
        self.assertEqual(probe.call_count, 2)

    def test_terminal_backend_failure_is_not_retried_after_proxy(self):
        def terminal(*args, evidence, **kwargs):
            if not evidence:
                evidence.append({"terminal": False, "outcome": "not_ready"})
                return False
            evidence.append({"terminal": True, "outcome": "http_403"})
            return False
        with patch.object(watchdog, "probe", side_effect=terminal) as probe, patch.dict(watchdog.os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            self.assertEqual(watchdog.main(), 1)
        self.assertEqual(probe.call_count, 2)

    def test_initial_readiness_and_retry_budget(self):
        records = []
        self.assertTrue(watchdog.probe("fake", "https://example.invalid", watchdog.frontend_ready,
                                      fetch=Mock(return_value=b'{"status":"ready"}'),
                                      sleep=Mock(), evidence=records))
        self.assertTrue(records[0]["first_attempt_ready"])
        self.assertEqual(len(watchdog.RETRY_DELAYS), watchdog.ATTEMPTS - 1)
        self.assertLess(watchdog.ATTEMPTS * watchdog.TIMEOUT + sum(watchdog.RETRY_DELAYS), 150)

    def test_single_recheck_does_not_repeat(self):
        records = []
        fetch = Mock(side_effect=HTTPError("https://example.invalid", 503, "busy", {}, None))
        sleeper = Mock()
        self.assertFalse(watchdog.probe("fake", "https://example.invalid", watchdog.frontend_ready,
                                       fetch=fetch, sleep=sleeper, evidence=records, max_attempts=1))
        self.assertEqual(fetch.call_count, 1)
        sleeper.assert_not_called()
        self.assertEqual(records[0]["first_outcome"], "http_503")

    def test_initial_frontend_terminal_does_not_repeat(self):
        def terminal(*args, evidence, **kwargs):
            if not evidence:
                evidence.append({"terminal": True, "outcome": "http_403"})
                return False
            evidence.append({"terminal": False, "outcome": "first_attempt_ready"})
            return True
        with patch.object(watchdog, "probe", side_effect=terminal) as probe, patch.dict(watchdog.os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            self.assertEqual(watchdog.main(), 1)
        self.assertEqual(probe.call_count, 2)

    def test_initial_frontend_rate_limit_skips_origin(self):
        def limited(*args, evidence, **kwargs):
            evidence.append({"terminal": True, "outcome": "http_429"})
            return False
        with patch.object(watchdog, "probe", side_effect=limited) as probe, patch.dict(watchdog.os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            self.assertEqual(watchdog.main(), 1)
        self.assertEqual(probe.call_count, 1)

    def test_proxy_429_stops_real_probe_loop_before_origin(self):
        # Execute real probe/main with a mocked HTTP transport, matching the
        # frontend's preserved 429 response and long Retry-After.
        from io import StringIO
        from contextlib import redirect_stdout
        error = HTTPError(watchdog.FRONTEND + "/api/health", 429, "limited",
                          {"Retry-After":"900"}, None)
        real_probe = watchdog.probe
        fetch = Mock(side_effect=error)
        sleeper = Mock()
        def injected(*args, **kwargs):
            return real_probe(*args, fetch=fetch, sleep=sleeper, **kwargs)
        with patch.object(watchdog,"probe",side_effect=injected), redirect_stdout(StringIO()), patch.dict(watchdog.os.environ,{"GITHUB_STEP_SUMMARY":""}):
            self.assertEqual(watchdog.main(),1)
        fetch.assert_called_once_with(watchdog.FRONTEND + "/api/health")
        sleeper.assert_not_called()

    def test_redirect_is_not_followed(self):
        self.assertIsNone(watchdog.NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.invalid"))


if __name__ == "__main__":
    unittest.main()

