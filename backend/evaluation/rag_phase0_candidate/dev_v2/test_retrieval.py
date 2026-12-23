import unittest
from evaluation.rag_phase0_candidate.dev_v2.retrieval import rank, score, summarize, grams, lexical_index, lexical_rank, hybrid_rank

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
    def test_hybrid_uses_real_fusion_and_no_out_of_scope_hits(self):
        docs=[{"id":"a","text":"বাংলা তথ্য desk"},{"id":"b","text":"other"}]
        ix=lexical_index(docs)
        out=lexical_rank({"question":"বাংলা তথ্য","documents":docs[:1]},ix)
        self.assertEqual([d for d,_ in out],["a"])
        self.assertEqual(hybrid_rank([("b",1),("a",.5)],out)[0][0],"a")
        self.assertEqual([d for d,_ in hybrid_rank([("b",1)],[])],["b"])
        self.assertTrue(grams("বাংলা"))
    def test_lexical_no_match_not_a_fake_hit(self):
        docs=[{"id":"a","text":"desk"}]
        self.assertEqual(lexical_rank({"question":"xyz","documents":docs},lexical_index(docs)),[])
if __name__=="__main__":
    unittest.main()
