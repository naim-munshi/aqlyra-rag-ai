import unittest
from evaluation.rag_phase0_candidate.paired_interval import paired_interval

class IntervalTests(unittest.TestCase):
    def test_perfect_gain(self):
        rows = [dict(case_id=f"{i}-{lang}", family_id=str(i), language=lang,
                     baseline=False, candidate=True) for i in range(12) for lang in ("en","ja","bn","banglish")]
        result = paired_interval(rows, [r["case_id"] for r in rows], draws=1000)
        self.assertEqual(result["overall"]["family_count"],12)
        self.assertEqual(result["overall"]["ci95"],[1.,1.])
        self.assertEqual(result["by_language"]["ja"]["primary_delta"],1.)

    def test_missing_is_not_primary(self):
        rows = [dict(case_id="a", family_id="f", language="en", baseline=True, candidate=None)]
        result = paired_interval(rows, ["a"], draws=1000)["overall"]
        self.assertIsNone(result["primary_delta"])
        self.assertEqual(result["sensitivity_delta_missing_as_failure"],-1.)

    def test_small_n_and_missing_case(self):
        rows = [dict(case_id="a", family_id="f", language="en", baseline=False, candidate=False)]
        self.assertIsNone(paired_interval(rows, ["a"], draws=1000)["overall"]["ci95"])
        with self.assertRaises(ValueError):
            paired_interval(rows, ["a","b"], draws=1000)

if __name__ == "__main__":
    unittest.main()
