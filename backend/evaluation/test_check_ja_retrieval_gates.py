from copy import deepcopy
import tempfile
from pathlib import Path
import unittest

from evaluation.check_ja_retrieval_gates import EVIDENCE, evaluate, historic_rows, read_json


class JapaneseRetrievalGateTests(unittest.TestCase):
    def setUp(self):
        self.baseline, self.history, _ = historic_rows(EVIDENCE)

    def test_translation_no_pass_despite_english_improvement(self):
        r = evaluate(self.baseline, self.history["translation_only"])
        self.assertFalse(r["offline_thresholds_met"])
        self.assertEqual(r["scores"]["original_english_source"]["all"]["1"]["candidate"], 12)
        self.assertFalse(r["rules"]["mixed_ja_no_net_regression_at_1"])
        self.assertTrue(r["rules"]["mixed_english_source_hit_at_1_improves"])

    def test_protected_slots_no_pass_without_uplift(self):
        r = evaluate(self.baseline, self.history["english_slots_only"])
        self.assertFalse(r["offline_thresholds_met"])
        self.assertTrue(r["rules"]["mixed_ja_no_net_regression_at_1"])
        self.assertFalse(r["rules"]["mixed_english_source_hit_at_1_improves"])

    def test_valid_offline_pass_never_approves_deployment(self):
        mock = {group: {case: 1 for case in rows} for group, rows in self.baseline.items()}
        r = evaluate(self.baseline, mock)
        self.assertTrue(r["offline_thresholds_met"])
        self.assertFalse(r["deployment_approval"])

    def test_cherry_picked_cases_rejected(self):
        mock = deepcopy(self.history["english_slots_only"])
        mock["mixed_holdout"].pop(next(iter(mock["mixed_holdout"])))
        with self.assertRaisesRegex(ValueError, "case IDs"):
            evaluate(self.baseline, mock)

    def test_boolean_and_nan_ranks_rejected(self):
        for rank in (True, float("nan"), 0):
            mock = deepcopy(self.history["english_slots_only"])
            case_id = next(iter(mock["original_english_source"]))
            mock["original_english_source"][case_id] = rank
            with self.subTest(rank=rank), self.assertRaisesRegex(ValueError, "integer ranks"):
                evaluate(self.baseline, mock)

    def test_duplicate_raw_json_key_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ranks.json"
            path.write_text('{"case": 1, "case": 2}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate field"):
                read_json(path)
