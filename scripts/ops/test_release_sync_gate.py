"""No network or provider credentials: exercise exact release identity checks."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from urllib.request import build_opener
import unittest
from unittest.mock import patch

import release_sync_gate as gate


class ReleaseSyncTests(unittest.TestCase):
    def setUp(self):
        self.sha = "a" * 40
        self.front = {"status": "ready", "frontend_git_sha": self.sha,
                      "backend_git_sha": self.sha}
        self.back = {"status": "ready", "service": "aqlyra-rag-ai",
                     "deployment_git_sha": self.sha}
        self.headers = {"Cache-Control": "no-store", "Age": "0"}

    def run_check(self, *, front_status=200, back_status=200):
        with patch.object(gate, "fetch", side_effect=[
            (front_status, self.headers, json.dumps(self.front).encode()),
            (back_status, {}, json.dumps(self.back).encode()),
        ]):
            return gate.check(None, "https://front.invalid",
                              "https://back.invalid", self.sha, 12)

    def test_exact_match_still_does_not_authorize_production(self):
        result = self.run_check()
        self.assertTrue(result["release_synchronized"])
        self.assertFalse(result["production_approved"])

    def test_wrong_backend_ref_blocks_even_when_frontend_is_ready(self):
        self.front["backend_git_sha"] = "b" * 40
        self.back["deployment_git_sha"] = "b" * 40
        self.assertFalse(self.run_check()["release_synchronized"])

    def test_wrong_upstream_routing_blocks(self):
        self.front["backend_git_sha"] = "b" * 40
        self.assertFalse(self.run_check()["release_synchronized"])

    def test_missing_revision_and_malformed_metadata_fail_closed(self):
        del self.front["frontend_git_sha"]
        self.back["deployment_git_sha"] = "private diagnostic"
        result = self.run_check()
        self.assertFalse(result["release_synchronized"])
        self.assertNotIn("private diagnostic", json.dumps(result))

    def test_cold_start_and_redirect_are_not_readiness(self):
        for status in (302, 503):
            self.assertFalse(self.run_check(back_status=status)["release_synchronized"])

    def test_cached_response_blocks(self):
        self.headers["Age"] = "2"
        self.assertFalse(self.run_check()["release_synchronized"])
        self.headers = {"Cache-Control": "public, max-age=60"}
        self.assertFalse(self.run_check()["release_synchronized"])

    def test_wrong_service_blocks(self):
        self.back["service"] = "other"
        self.assertFalse(self.run_check()["release_synchronized"])


class LoopbackHandler(BaseHTTPRequestHandler):
    sha = "c" * 40
    redirect_backend = False

    def do_GET(self):
        if self.path == "/api/health":
            body = {"status": "ready", "frontend_git_sha": self.sha,
                    "backend_git_sha": self.sha}
        elif self.path == "/api/v1/readiness":
            if self.redirect_backend:
                self.send_response(302)
                self.send_header("Location", "/redirect-target")
                self.end_headers()
                return
            body = {"status": "ready", "service": "aqlyra-rag-ai",
                    "deployment_git_sha": self.sha}
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *args):
        pass


class ReleaseSyncHttpTests(unittest.TestCase):
    def setUp(self):
        LoopbackHandler.redirect_backend = False
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), LoopbackHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join, 3)
        self.addCleanup(self.server.shutdown)

    def test_real_loopback_http_and_no_redirect(self):
        opener = build_opener(gate.NoRedirect())
        report = gate.check(opener, self.origin, self.origin, LoopbackHandler.sha, 2)
        self.assertTrue(report["release_synchronized"], report)
        LoopbackHandler.redirect_backend = True
        report = gate.check(opener, self.origin, self.origin, LoopbackHandler.sha, 2)
        self.assertFalse(report["release_synchronized"])
        self.assertTrue(any("HTTP 302" in error for error in report["errors"]))

    def test_cli_requires_reviewed_sha_and_explicit_loopback(self):
        with self.assertRaises(SystemExit):
            gate.main(["--frontend-origin", self.origin, "--backend-origin", self.origin,
                       "--expected-sha", LoopbackHandler.sha])
        with self.assertRaises(SystemExit):
            gate.main(["--frontend-origin", self.origin, "--backend-origin", self.origin,
                       "--expected-sha", "wrong", "--allow-http-loopback"])


if __name__ == "__main__":
    unittest.main()
