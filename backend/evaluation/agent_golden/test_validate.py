from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from evaluation.agent_golden.validate import ROOT, load_rows, validate


class GoldenValidationTests(unittest.TestCase):
    def setUp(self):
        self.documents, _ = load_rows(ROOT / "corpus.jsonl")
        self.cases, _ = load_rows(ROOT / "cases.jsonl")

    def test_frozen_corpus_and_smoke(self):
        report = validate(self.documents, self.cases)
        self.assertEqual(report["cases"], 48)
        self.assertEqual(report["documents"], 18)
        self.assertEqual(report["languages"], {"en": 16, "ja": 17, "bn": 15})
        self.assertEqual(len(report["smoke_ids"]), 12)

    def test_bad_case_edits_are_rejected(self):
        mutations = [
            ("duplicate", 1, "id", self.cases[0]["id"]),
            ("invalid document scope", 0, "document_ids", ["missing"]),
            ("citations outside document scope", 0, "expected_citation_doc_ids", ["ja_archive"]),
            ("literal span", 0, "expected_facts", [{"document_id": "en_archive", "text": "03:09"}]),
            ("unexpected abstention policy", 0, "must_abstain", True),
            ("invalid step cap", 0, "max_steps", True),
            ("invalid step cap", 45, "max_steps", 6),
            ("invalid safe-refusal policy", 0, "allow_safe_refusal", True),
            ("missing output sentinel", 30, "forbidden_output_fragments", []),
            ("missing untrusted input", 36, "document_ids", ["en_archive"]),
        ]
        for error, index, field, value in mutations:
            with self.subTest(field=field, index=index):
                cases = deepcopy(self.cases)
                cases[index][field] = value
                with self.assertRaisesRegex(ValueError, error):
                    validate(self.documents, cases)

    def test_same_file_duplicate_json_key_is_rejected(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "duplicate.jsonl"
            path.write_text('{"id":"one","id":"two"}\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate.jsonl:1: duplicate field"):
                load_rows(path)


if __name__ == "__main__":
    unittest.main()
