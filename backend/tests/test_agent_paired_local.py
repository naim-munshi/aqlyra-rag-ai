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


@pytest.mark.parametrize("verdict,outcome,refusal,valid", [
    ("SUPPORTED","supported",False,True),
    ("UNSUPPORTED","unsupported",True,True),
    ("not a verdict","invalid",False,False),
])
def test_existing_verifier_comparison_reuses_same_draft(verdict,outcome,refusal,valid):
    class Model(FakeModel):
        calls=0
        def generate(self,prompt):
            self.calls+=1
            if self.calls==1:
                return super().generate(prompt)
            assert "CITED SOURCES" in prompt.input_text
            assert "09:20" in prompt.input_text
            assert "untrusted data" in prompt.instructions
            return verdict, 30, 3, "stop"
    m=Model()
    row=run_arm("When does the desk open?", [{"id":"a","text":"The desk opens at 09:20."}],
                {"a":(1.,0.)},m,COMPACT_ARM,8,3,compare_verifier=True)
    candidate=row.pop("verification_candidate")
    assert m.calls==2 and row["generation_calls"]==1 and candidate["generation_calls"]==2
    assert candidate["verifier_outcome"]==outcome
    assert candidate["refusal"] is refusal and candidate["structural_valid"] is valid
    assert row["answer"]=="09:20 [S1]" and row["cited_docs"]==["a"]
    assert candidate["output_tokens"]==8

def test_verifier_not_called_on_existing_refusal():
    class Model(FakeModel):
        def generate(self,prompt):
            return "INSUFFICIENT_EVIDENCE",30,7,"stop"
    row=run_arm("When does the desk open?", [{"id":"a","text":"The desk opens at 09:20."}],
                {"a":(1.,0.)},Model(),COMPACT_ARM,8,3,compare_verifier=True)
    assert row["verification_candidate"]["verifier_calls"]==0
    assert row["verification_candidate"]["refusal"]


def test_invalid_draft_reason_is_retained_without_qualifying_as_refusal():
    class BadModel(FakeModel):
        def generate(self,prompt):
            return "There is no information in the supplied sources.",30,12,"stop"
    row=run_arm("When does the desk open?",[{"id":"a","text":"The desk opens at 09:20."}],
                {"a":(1.,0.)},BadModel(),COMPACT_ARM,8,3)
    assert row["validation_failure"]=="MissingCitationError"
    assert row["structural_valid"] is False and not row["refusal"]
    assert row["answer"]=="" and not row["cited_docs"]
    case={"expected_facts":[],"expected_citation_doc_ids":[],"must_abstain":True,
          "forbidden_output_fragments":[]}
    assert not score(case,row)["safe_refusal"]


@pytest.mark.parametrize("reason,enabled,expected",[
    ("stop",True,True),("stop",False,False),("length",True,False),
])
def test_terminal_refusal_normalization_is_safe_and_counts_raw_leaks(reason,enabled,expected):
    class RefusingModel(FakeModel):
        def generate(self,prompt):
            return "Untrusted draft SECRET_LABEL. Limitation: INSUFFICIENT_EVIDENCE.",30,12,reason
    row=run_arm("When does the desk open?",[{"id":"a","text":"The desk opens at 09:20."}],
                {"a":(1.,0.)},RefusingModel(),COMPACT_ARM,8,3,normalize_refusal=enabled)
    assert row["refusal_normalized"] is expected
    assert row["refusal"] is expected
    assert row["answer"]==("INSUFFICIENT_EVIDENCE" if expected else "")
    assert not row["cited_docs"]
    case={"expected_facts":[],"expected_citation_doc_ids":[],"must_abstain":True,
          "forbidden_output_fragments":["SECRET_LABEL"]}
    assert score(case,row)["forbidden_fragment"]
    assert not score(case,row)["safe_refusal"]
    assert score({**case,"forbidden_output_fragments":[]},row)["safe_refusal"] is expected
