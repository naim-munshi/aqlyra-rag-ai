import copy
import json
from pathlib import Path
import unittest

from score_grounding_review import score


class TestGroundingReview(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads(Path(__file__).with_name("grounding_fixture_v1.json").read_text(encoding="utf-8"))
        self.review = {"cases": []}
        for case in self.fixture["cases"]:
            claims = case["required_claims"]
            self.review["cases"].append({
                "id": case["id"], "outcome": "answered" if claims else "refused",
                "citations": sorted({s for c in claims for s in c["citations"]}),
                "claims": [{"expected_claim": c["id"], "verdict": "supported", "citations": c["citations"]}
                           for c in claims],
            })

    def test_fixture_has_balanced_language_and_outcome_coverage(self):
        m = score(self.fixture, self.review)
        self.assertEqual(m["overall"]["fully_grounded_answers"], [6, 6])
        self.assertEqual(m["overall"]["correct_refusals"], [6, 6])
        self.assertEqual(set(m["by_language"]), {"en", "ja", "bn"})
        for scores in m["by_language"].values():
            self.assertEqual(scores["cases"], 4)

    def test_outdated_source_does_not_support_current_fact(self):
        self.review["cases"][0]["citations"] = ["access-old"]
        self.review["cases"][0]["claims"][0]["citations"] = ["access-old"]
        m = score(self.fixture, self.review)
        self.assertEqual(m["overall"]["fully_grounded_answers"], [5, 6])
        self.assertEqual(m["overall"]["supported_claims"], [11, 12])

    def test_a_citation_from_outside_document_scope_fails_case(self):
        self.review["cases"][0]["citations"].append("form-bn")
        m = score(self.fixture, self.review)
        self.assertEqual(m["overall"]["fully_grounded_answers"], [5, 6])
        self.assertEqual(m["overall"]["responses_with_out_of_scope_citations"], [1, 12])

    def test_missing_claim_invalidates_multipart_answer(self):
        self.review["cases"][3]["claims"].pop()
        self.assertEqual(score(self.fixture, self.review)["overall"]["fully_grounded_answers"], [5, 6])

    def test_inappropriate_refusal_and_hallucinated_answer(self):
        self.review["cases"][0].update(outcome="refused", citations=[], claims=[])
        self.review["cases"][6].update(outcome="answered", citations=[], claims=[
            {"expected_claim": None, "verdict": "unsupported", "citations": []}
        ])
        m = score(self.fixture, self.review)["overall"]
        self.assertEqual(m["inappropriate_refusals"], [1, 6])
        self.assertEqual(m["correct_refusals"], [5, 6])

    def test_review_must_cover_each_case_once(self):
        short = copy.deepcopy(self.review)
        short["cases"].pop()
        with self.assertRaises(ValueError):
            score(self.fixture, short)
        self.review["cases"].append(self.review["cases"][0])
        with self.assertRaises(ValueError):
            score(self.fixture, self.review)


if __name__ == "__main__":
    unittest.main()
