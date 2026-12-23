import unittest
# Test the pure policy module without importing app.rag's eager provider stack.
# Full package import and actual runtime wiring require separate integration CI.
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
spec = spec_from_file_location("_isolated_rag_profile", Path(__file__).parents[2] / "app/rag/profile.py")
policy = module_from_spec(spec)
sys.modules[spec.name] = policy
spec.loader.exec_module(policy)
Budget, RagMode, Stage, resolve_profile = policy.Budget, policy.RagMode, policy.Stage, policy.resolve_profile

class ProfileTests(unittest.TestCase):
    def resolve(self, mode=RagMode.FAST, **kw):
        args = dict(requested=Budget(3, 5, 12000, 2000, 60),
                    runtime_ceiling=Budget(2, 2, 3000, 800, 30),
                    baseline_stages=frozenset(), enabled_stages=frozenset(),
                    evidence_approved=frozenset())
        args.update(kw)
        return resolve_profile(mode, **args)

    def test_baseline_clamped(self):
        p = self.resolve()
        self.assertEqual(p.budget, Budget(2,2,3000,800,30))
        self.assertEqual(p.stages, frozenset())

    def test_no_evidence_no_stage(self):
        stage = frozenset({Stage.RERANK})
        with self.assertRaises(ValueError):
            self.resolve(RagMode.SMART, enabled_stages=stage, candidate_stages=stage)

    def test_smart_one_stage(self):
        stage = frozenset({Stage.RERANK})
        p = self.resolve(RagMode.SMART, enabled_stages=stage, evidence_approved=stage, candidate_stages=stage)
        self.assertEqual(p.stages, stage)
        both = stage | {Stage.REWRITE}
        with self.assertRaises(ValueError):
            self.resolve(RagMode.SMART, enabled_stages=both, evidence_approved=both, candidate_stages=both)

    def test_research_multi_query_bounded(self):
        stage = frozenset({Stage.MULTI_QUERY})
        p = self.resolve(RagMode.RESEARCH, enabled_stages=stage, evidence_approved=stage, candidate_stages=stage)
        self.assertEqual(p.budget.retrievals, 2)

    def test_fast_preserves_existing_multi_query(self):
        stage = frozenset({Stage.MULTI_QUERY})
        p = self.resolve(baseline_stages=stage, enabled_stages=stage)
        self.assertEqual(p.stages, stage)
        self.assertEqual(p.budget.retrievals, 2)

    def test_smart_cannot_enable_new_multi_query(self):
        stage = frozenset({Stage.MULTI_QUERY})
        with self.assertRaises(ValueError):
            self.resolve(RagMode.SMART, enabled_stages=stage, evidence_approved=stage, candidate_stages=stage)

    def test_repair_needs_verifier(self):
        stage = frozenset({Stage.REPAIR})
        with self.assertRaises(ValueError):
            self.resolve(RagMode.SMART, enabled_stages=stage, evidence_approved=stage, candidate_stages=stage)

    def test_invalid_budget(self):
        with self.assertRaises(ValueError):
            Budget(1,0,1,1,1)

if __name__ == "__main__":
    unittest.main()
