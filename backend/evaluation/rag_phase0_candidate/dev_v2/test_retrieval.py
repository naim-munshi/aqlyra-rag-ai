import unittest
from evaluation.rag_phase0_candidate.dev_v2.retrieval import rank, score, summarize

class RetrievalTests(unittest.TestCase):
    def test_all_groups_not_any_hit(self):
        ranking=[("a",1.),("noise",.9),("b",.8)]
        r=score(ranking,[["a"],["b","alternative"]])
        self.assertFalse(r["all_groups_at_1"])
        self.assertTrue(r["all_groups_at_3"])
        self.assertEqual(r["group_recall_at_1"],.5)
        self.assertAlmostEqual(r["complete_evidence_rr"],1/3)
    def test_missing_and_unanswerable(self):
        self.assertIsNone(score([("a",1.)],[]))
        self.assertEqual(score([("a",1.)],[["b"]])["complete_evidence_rr"],0.)
    def test_rank_uses_only_projected_inputs(self):
        def embed(inputs):
            self.assertEqual(inputs,["query"])
            return [[1.,0.]]
        out=rank({"question":"query","documents":[{"id":"b","text":"x"},{"id":"a","text":"y"}]},embed,{"a":[1.,0.],"b":[1.,0.]})
        self.assertEqual([x[0] for x in out],["a","b"])
    def test_family_weighted_and_excludes_unanswerable(self):
        rows=[{"family_id":"a","metrics":{"x":1},"latency_ms":1},{"family_id":"a","metrics":{"x":1},"latency_ms":1},{"family_id":"b","metrics":{"x":0},"latency_ms":1},{"family_id":"c","metrics":None,"latency_ms":1}]
        r=summarize(rows)
        self.assertEqual(r["family_weighted"]["x"],.5)
        self.assertEqual(r["unanswerable_excluded_from_recall"],1)
if __name__=="__main__":
    unittest.main()
