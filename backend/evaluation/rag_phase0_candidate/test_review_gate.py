import unittest
from evaluation.rag_phase0_candidate.review_gate import CHECKS, REJECTED_CASES_SHA, verify_review

class ReviewGateTests(unittest.TestCase):
    def manifest(self):
        return {"sha256": {"cases":"abc"}, "provenance_review":True, "leakage_review":True,
                "rows":[{"case_id":"a", "adjudication":"accepted",
                         "reviewers":[{"reviewer_id":i,"checks":dict.fromkeys(CHECKS,True)}
                                      for i in ("external-reviewer-A","external-reviewer-B")]}]}
    def test_complete_manifest_is_not_freeze(self):
        result=verify_review([{"case_id":"a"}], self.manifest(), {"cases":"abc"})
        self.assertIn("OWNER_SIGNOFF_REQUIRED",result["status"])
    def test_no_review_or_stale_hash(self):
        for manifest in ({}, self.manifest()):
            with self.assertRaises(ValueError):
                verify_review([{"case_id":"a"}], manifest, {"cases":"changed"})
    def test_same_reviewer_rejected(self):
        m=self.manifest()
        m["rows"][0]["reviewers"][1]["reviewer_id"]="external-reviewer-A"
        with self.assertRaises(ValueError):
            verify_review([{"case_id":"a"}],m,{"cases":"abc"})
    def test_rejected_fixture_cannot_be_frozen(self):
        m=self.manifest()
        m["sha256"]={"cases.jsonl": REJECTED_CASES_SHA}
        with self.assertRaisesRegex(ValueError, "Rejected exposed"):
            verify_review([{"case_id":"a"}],m,m["sha256"])
    def test_missing_case_rejected(self):
        with self.assertRaises(ValueError):
            verify_review([{"case_id":"a"},{"case_id":"b"}],self.manifest(),{"cases":"abc"})

if __name__ == "__main__":
    unittest.main()
