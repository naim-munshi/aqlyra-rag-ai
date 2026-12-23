import unittest
from evaluation.rag_phase0_candidate.dev_v2.validate import load, validate, project, review_packet

class V2Tests(unittest.TestCase):
    def setUp(self):
        self.cases = load("cases.jsonl")
        self.docs = load("corpus.jsonl")
    def test_current_expansion(self):
        report = validate(self.cases, self.docs)
        self.assertEqual(report["families"], 40)
        self.assertEqual(report["cases"], 160)
        self.assertEqual(report["documents"], 155)
    def test_projection_strips_metadata(self):
        case = next(c for c in self.cases if c["category"] == "adversarial")
        out = project(case, self.docs)
        self.assertEqual(set(out), {"question", "documents"})
        self.assertTrue(all(set(d) == {"id", "text"} for d in out["documents"]))
        self.assertTrue(any(case["forbidden_fragments"][0] in d["text"] for d in out["documents"]))
    def test_foreign_tenant_fails_closed(self):
        self.docs[0]["tenant_id"] = "other"
        with self.assertRaises(ValueError):
            project(self.cases[0], self.docs)
    def test_packet_covers_full_corpus_without_freeze(self):
        packet=review_packet(self.cases,self.docs)
        self.assertFalse(packet["freeze_permitted"])
        self.assertEqual(len(packet["cases"]),160)
        self.assertEqual(len(packet["corpus"]),155)
        self.assertTrue(all(len(x)==64 for x in packet["sha256"].values()))
    def test_test_split_rejected(self):
        self.cases[0]["split"] = "test"
        with self.assertRaises(ValueError):
            validate(self.cases, self.docs)
if __name__ == "__main__":
    unittest.main()
