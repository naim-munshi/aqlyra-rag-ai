import unittest
from copy import deepcopy
from evaluation.rag_phase0_candidate.validate import ROOT, load, validate

class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.cases = load(ROOT / "cases.jsonl")
        self.docs = load(ROOT / "corpus.jsonl")
    def test_structure(self):
        self.assertEqual(validate(self.cases, self.docs)["split_cases"], {"development":60,"validation":60,"test":180})
    def test_reject_cross_family_scope(self):
        self.cases[0]["allowed_document_ids"][0] = self.docs[-1]["document_id"]
        with self.assertRaises(ValueError):
            validate(self.cases, self.docs)
    def test_reject_fake_adjudication(self):
        self.cases[0]["review_status"] = "approved"
        with self.assertRaises(ValueError):
            validate(self.cases, self.docs)

if __name__ == "__main__":
    unittest.main()
