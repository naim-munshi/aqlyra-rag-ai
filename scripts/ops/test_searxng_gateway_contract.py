"""Offline regression tests for the protected SearXNG gateway."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch


GATEWAY_PATH = Path(__file__).resolve().parents[2] / "ops" / "searxng" / "gateway.py"


@unittest.skipUnless(GATEWAY_PATH.is_file(), "SearXNG gateway unavailable")
class SearxngGatewayContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("aqlyra_test_gateway", GATEWAY_PATH)
        cls.gateway = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.gateway)

    def test_malformed_wikimedia_payload_fails_closed(self):
        for payload in ([], None, "invalid", {"query": None}, {"query": []}):
            with self.subTest(payload=payload):
                response = Mock(status=200)
                response.getheader.return_value = "application/json"
                response.read.return_value = json.dumps(payload).encode()
                connection = Mock()
                connection.getresponse.return_value = response
                with patch.object(self.gateway.http.client, "HTTPSConnection", return_value=connection):
                    self.assertEqual(self.gateway.wikipedia_public_search("public test"), [])
                connection.close.assert_called_once()

    def test_valid_wikimedia_result_is_preserved(self):
        response = Mock(status=200)
        response.getheader.return_value = "application/json"
        response.read.return_value = json.dumps({"query": {"search": [
            {"pageid": 123, "title": "Public page", "snippet": "<b>Evidence</b>"}
        ]}}).encode()
        connection = Mock()
        connection.getresponse.return_value = response
        with patch.object(self.gateway.http.client, "HTTPSConnection", return_value=connection):
            results = self.gateway.wikipedia_public_search("public test")
        self.assertEqual(results[0]["url"], "https://en.wikipedia.org/?curid=123")
        self.assertEqual(results[0]["content"], "Evidence")
        connection.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
