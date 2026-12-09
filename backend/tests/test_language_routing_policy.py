"""Step 2 routing regressions; no live providers or user data."""
import unittest
from app.retrieval.language_routing import choose_retrieval_route, is_japanese_query

class LanguageRoutingTests(unittest.TestCase):
    def route(self, text, sources, locale=None, enabled=True):
        return choose_retrieval_route(text, sources, locale=locale, enabled=enabled)

    def test_english_corpus_translates_japanese(self):
        self.assertEqual(self.route("返品期限はいつですか", ["en-US", "English"]), "translate")

    def test_japanese_corpus_preserves_query(self):
        self.assertEqual(self.route("返品期限はいつですか", ["ja-JP"]), "original")

    def test_mixed_corpus_preserves_original_and_translates(self):
        self.assertEqual(self.route("返品期限はいつですか", ["en", "ja"]), "dual")
        self.assertEqual(self.route("返品期限はいつですか", ["en", None]), "dual")

    def test_han_only_needs_locale(self):
        self.assertEqual(self.route("返品期限", ["en"], "ja-JP"), "translate")
        self.assertEqual(self.route("返品期限", ["en"]), "original")
        self.assertEqual(self.route("退款期限", ["en"], "zh-CN"), "original")

    def test_non_japanese_and_disabled_unchanged(self):
        for query in ("Return deadline", "ফেরতের সময়সীমা", "환불 기한"):
            self.assertEqual(self.route(query, ["en"], "ja-JP"), "original")
        self.assertEqual(self.route("返品期限", ["en"], "ja", False), "original")

    def test_missing_source_language_unchanged(self):
        for sources in ([], [None], ["unknown"], ["bn"]):
            self.assertEqual(self.route("返品期限はいつですか", sources), "original")

    def test_japanese_script_detection(self):
        self.assertTrue(is_japanese_query("ﾍﾝﾋﾟﾝ"))
        self.assertFalse(is_japanese_query("Hello", locale="ja"))
        self.assertFalse(is_japanese_query("   ", locale="ja"))

if __name__ == "__main__":
    unittest.main()
