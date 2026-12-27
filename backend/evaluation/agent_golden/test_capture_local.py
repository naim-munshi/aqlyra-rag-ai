import unittest
from types import SimpleNamespace

from .capture_local import LocalProvider, ranked_scope


class LocalCaptureTests(unittest.TestCase):
    def test_fixture_search_uses_only_scope_and_requested_top_k(self):
        corpus = {
            "en": {"id": "en", "title": "Archive", "text": "Open at nine"},
            "ja": {"id": "ja", "title": "受付", "text": "受付は10時"},
            "other": {"id": "other", "title": "受付", "text": "受付は10時"},
        }
        query = SimpleNamespace(text="受付は10時", document_ids=("en", "ja"), top_k=1)
        self.assertEqual([doc["id"] for _, doc in ranked_scope(query, corpus)], ["ja"])
        self.assertEqual(ranked_scope(SimpleNamespace(text="test", document_ids=(), top_k=4), corpus), [])

    def test_local_provider_captures_observed_token_usage(self):
        calls = []

        def generate(**kwargs):
            calls.append(kwargs)
            return {"choices": [{"message": {"content": "model result"}}],
                    "usage": {"prompt_tokens": 11, "completion_tokens": 2, "total_tokens": 13}}

        info = SimpleNamespace(provider_name="local", model_name="synthetic")
        provider = LocalProvider(SimpleNamespace(create_chat_completion=generate), info, SimpleNamespace, 192)
        result = provider.generate(instructions="system", input_text="question")
        self.assertEqual((result.text, result.total_tokens), ("model result", 13))
        self.assertEqual(provider.usage[0]["completion_tokens"], 2)
        self.assertEqual(calls[0]["temperature"], 0)
        self.assertEqual(calls[0]["max_tokens"], 192)


if __name__ == "__main__":
    unittest.main()
