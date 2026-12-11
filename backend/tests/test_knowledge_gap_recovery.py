from app.services.knowledge_gap_recovery import (
    RecoveryAction,
    decide_knowledge_gap_recovery,
    has_knowledge_gap,
)

# Synthetic strings exercise the decision logic only. They say nothing about
# real model behaviour or how often these phrases occur in production.

GAP = "I don't have information on that person."


def decide(**overrides):
    values = dict(
        draft_answer=GAP,
        web_available=True,
        user_disabled_web=False,
        already_searched=False,
        private_or_sensitive=False,
        private_context_used=False,
        public_factual_lookup=True,
    )
    values.update(overrides)
    return decide_knowledge_gap_recovery(**values)


def test_english_gap_allows_one_web_retry():
    decision = decide()
    assert decision.action is RecoveryAction.SEARCH_WEB
    assert decision.reason == "knowledge_gap_public_lookup"


def test_curly_apostrophe_is_recognised():
    assert has_knowledge_gap("I don\u2019t have information on that.")


def test_japanese_and_bengali_gaps_are_recognised():
    assert has_knowledge_gap("その人物についての情報がありません。")
    assert has_knowledge_gap("এই ব্যক্তি সম্পর্কে আমি জানি না।")
    assert has_knowledge_gap("এই বিষয়ে আমার কাছে তথ্য নেই।")


def test_unable_to_verify_counts_as_a_gap():
    assert has_knowledge_gap("I couldn't verify that from what I know.")


def test_ordinary_answers_and_unrelated_refusals_are_not_gaps():
    assert not has_knowledge_gap("Paris is the capital of France.")
    assert not has_knowledge_gap("I can't help with that request.")
    assert not has_knowledge_gap("I don't have a favorite colour.")
    assert not has_knowledge_gap("")


def test_long_answer_with_a_disclaimer_is_not_a_gap():
    long_answer = "Here is a detailed overview. " * 40
    long_answer += "I don't have information on the latest figures."
    assert not has_knowledge_gap(long_answer)


def test_admission_buried_after_the_window_is_ignored():
    text = ("Background sentence. " * 15) + "I don't have information."
    assert len(text) < 600
    assert not has_knowledge_gap(text)


def test_user_web_off_is_never_overridden():
    decision = decide(user_disabled_web=True)
    assert decision.action is RecoveryAction.NONE
    assert decision.reason == "web_disabled_by_user"


def test_private_or_sensitive_turns_never_escalate():
    assert decide(private_or_sensitive=True).reason == "private_context"
    assert decide(private_context_used=True).reason == "private_context"


def test_privacy_wins_over_everything_else():
    decision = decide(
        private_or_sensitive=True,
        already_searched=True,
        web_available=False,
    )
    assert decision.reason == "private_context"


def test_recovery_is_bounded_to_one_attempt():
    decision = decide(already_searched=True)
    assert decision.action is RecoveryAction.NONE
    assert decision.reason == "web_already_used"


def test_missing_web_configuration_does_nothing():
    assert decide(web_available=False).reason == "web_unavailable"


def test_empty_or_confident_drafts_do_nothing():
    assert decide(draft_answer="  ").reason == "empty_draft"
    assert decide(draft_answer="Tokyo.").reason == "no_gap_detected"


def test_factual_intent_is_required():
    assert decide(public_factual_lookup=False).reason == "not_public_factual_lookup"


def test_contractions_and_common_model_phrasing():
    for answer in (
        "I'm not familiar with X.", "I’m not aware of X.",
        "I am not familiar with X.", "I don't have specific information about X.",
        "I don't have much information.", "As an AI, I don't have information about X.",
        "I couldn't find any information about X.",
    ):
        assert has_knowledge_gap(answer), answer


def test_partial_answers_and_safety_refusals_not_replaced():
    for answer in (
        "I don't have information about X but it is a known concept.",
        "I don't know every detail, but here are the verified facts.",
        "I can't help with that request.", "I don't know whether this is safe.",
        "この人物について情報がありません。しかし研究者です。",
        "এই ব্যক্তি সম্পর্কে আমি জানি না। তবে তিনি একজন গবেষক।",
    ):
        assert not has_knowledge_gap(answer), answer
