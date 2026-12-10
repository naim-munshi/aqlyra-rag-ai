"""No network or provider credentials: exercise exact release identity checks."""
import json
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


if __name__ == "__main__":
    unittest.main()
