"""No-network checks for the paired local diagnostic."""
import pytest

from evaluation.agent_golden.paired_local import ARMS, DEEP_ARM, baseline_plan, normalize, run_arm, score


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
