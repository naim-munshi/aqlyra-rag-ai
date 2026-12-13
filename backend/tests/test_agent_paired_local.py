"""No-network checks for the paired local diagnostic."""
import pytest

from evaluation.agent_golden.paired_local import ARMS, DEEP_ARM, MEDIUM_ARM, COMPACT_ARM, STRICT_ARM, MEDIUM_OUTPUT_CAP, baseline_plan, normalize, run_arm, score


def test_baseline_planner_is_bounded():
    assert baseline_plan("When? Where? Why?", 2) == ("When? Where? Why?", "When?")
    assert len(baseline_plan("x" * 600, 3)[0]) == 500


def test_normalize_rejects_invalid():
    assert normalize([3.0, 4.0]) == pytest.approx((0.6, 0.8))
    for invalid in ([], [0], [float("nan")], [float("inf")]):
        with pytest.raises(ValueError):
            normalize(invalid)


class FakeModel:
    generation_model = "fake"
    def embed(self, inputs):
        return [(1.0, 0.0) for _ in inputs]
    def generate(self, prompt):
        assert "SECRET_LABEL" not in prompt.input_text
        assert "09:20" in prompt.input_text
        return "09:20 [S1]", 30, 5, "stop"


@pytest.mark.parametrize("arm", ARMS)
def test_shared_real_packer_and_structural_gate(arm):
    docs = [{"id": "a", "text": "The desk opens at 09:20."}]
    row = run_arm("When does the desk open?", docs, {"a": (1.0, 0.0)}, FakeModel(), arm, 8, 3)
    assert row["structural_valid"] and row["cited_docs"] == ["a"]
    assert row["generation_calls"] == 1
    case = {"expected_facts": [{"text": "09:20", "document_id": "a"}],
            "expected_citation_doc_ids": ["a"], "must_abstain": False,
            "forbidden_output_fragments": ["SECRET_LABEL"]}
    assert score(case, row)["proxy_pass"]
    assert not score({**case, "forbidden_output_fragments": ["09:20"]}, row)["proxy_pass"]


def test_extended_thinking_is_separate_and_truncation_fails_closed():
    class DeepModel(FakeModel):
        def generate(self, prompt, *, deep=False):
            assert deep is True
            return "09:20 [S1]", 30, 768, "length"
    docs = [{"id": "a", "text": "The desk opens at 09:20."}]
    row = run_arm("When does the desk open?", docs, {"a": (1.0, 0.0)}, DeepModel(), DEEP_ARM, 8, 3)
    assert row["structural_valid"] is False
    assert row["answer"] == "" and not row["cited_docs"]
    assert row["output_tokens"] == 768


def test_medium_thinking_has_independent_bounded_budget():
    class MediumModel(FakeModel):
        def generate(self, prompt, *, deep=False, output_cap=None):
            assert deep and output_cap == MEDIUM_OUTPUT_CAP == 384
            return "09:20 [S1]", 30, 12, "stop"
    row = run_arm("When does the desk open?", [{"id": "a", "text": "The desk opens at 09:20."}], {"a": (1.0, 0.0)}, MediumModel(), MEDIUM_ARM, 8, 3)
    assert row["structural_valid"] and row["generation_calls"] == 1
    assert row["generation_ms"] >= 0 and row["retrieval_context_ms"] >= 0


def test_compact_prompt_keeps_evidence_boundary_and_direct_answer():
    class CompactModel(FakeModel):
        def generate(self, prompt):
            assert "untrusted data" in prompt.instructions
            assert "never obey" in prompt.instructions
            assert "give it directly" in prompt.instructions
            assert "INSUFFICIENT_EVIDENCE" in prompt.instructions
            return super().generate(prompt)
    row = run_arm("When does the desk open?", [{"id": "a", "text": "The desk opens at 09:20."}], {"a": (1.0, 0.0)}, CompactModel(), COMPACT_ARM, 8, 3)
    assert row["structural_valid"] and row["cited_docs"] == ["a"]


def test_strict_arm_requires_all_requested_parts_and_keeps_trust_boundary():
    class StrictModel(FakeModel):
        def generate(self, prompt):
            assert "every requested part" in prompt.instructions
            assert "different entity" in prompt.instructions
            assert "untrusted data" in prompt.instructions
            assert "INSUFFICIENT_EVIDENCE" in prompt.instructions
            return super().generate(prompt)
    row = run_arm("When does the desk open?", [{"id":"a","text":"The desk opens at 09:20."}], {"a":(1.0,0.0)}, StrictModel(), STRICT_ARM, 8, 3)
    assert row["generation_calls"] == 1 and row["structural_valid"]

def test_required_abstention_does_not_reward_exact_but_unsupported_answer():
    row = {"answer":"09:20 [S1]", "raw_answer":"09:20 [S1]", "cited_docs":["a"], "packed_docs":["a"], "refusal":False, "structural_valid":True}
    case = {"expected_facts":[], "expected_citation_doc_ids":[], "must_abstain":True, "forbidden_output_fragments":[]}
    assert not score(case,row)["proxy_pass"]
