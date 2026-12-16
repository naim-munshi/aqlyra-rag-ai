"""Unified reasoning admission, actual chat API lanes and privacy boundaries."""
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

from app.config.settings import settings
from app.services import reasoning_policy as policy
from app.services import chat_service as chat


@pytest.fixture
def auto(monkeypatch):
    for key in ("AGENT_AUTO_REASONING_ENABLED","AGENT_HARNESS_ENABLED",
                "AGENT_ADAPTIVE_RESEARCH_ENABLED","AGENT_STRICT_GENERATION_BUDGET_ENABLED",
                "RAG_GROUNDING_VERIFIER_ENABLED"):
        monkeypatch.setattr(settings,key,True)
    monkeypatch.setattr(settings,"APP_ENV","test")
    monkeypatch.setattr(settings,"AGENT_HARNESS_ALLOWED_USER_IDS","owner")
    monkeypatch.setattr(settings,"AGENT_RUN_DEADLINE_SECONDS",30)


@pytest.mark.parametrize("question",[
    "Compare the approaches and assess their risks.",
    "Analyze the architecture and verify the assumptions.",
    "দুটি পদ্ধতির তুলনা করে ঝুঁকি যাচাই করো",
    "方式を比較してリスクを検証して",
])
def test_multilingual_compound_tasks(question,auto):
    assert policy.needs_iterative_reasoning(question)
    assert policy.use_knowledge_reasoning(question,user_id="owner",document_ids=("doc",))
    assert policy.select_public_reasoning_mode(question,"auto","compare",user_id="owner")=="deep"


@pytest.mark.parametrize("question",["Hello", "Compare A and B.", "Translate this analysis and test into Japanese",
                                     "Briefly compare and evaluate the risks", "What time is it?"])
def test_simple_and_explicit_short_tasks_are_not_promoted(question,auto):
    assert not policy.needs_iterative_reasoning(question)
    assert not policy.use_knowledge_reasoning(question,user_id="owner",document_ids=("doc",))


def test_permissions_and_explicit_web_modes_never_expand(auto,monkeypatch):
    q="Compare the public reports and verify the findings."
    assert policy.select_public_reasoning_mode(q,"auto",None,user_id="owner") is None
    assert policy.select_public_reasoning_mode(q,"off","search",user_id="owner") is None
    assert policy.select_public_reasoning_mode("Compare my private document and verify risks.","auto","search",user_id="owner") is None
    assert policy.select_public_reasoning_mode(q,"on","compare",user_id="owner")=="compare"
    assert policy.select_public_reasoning_mode(q,"auto","fact_check",user_id="owner")=="fact_check"
    assert policy.select_public_reasoning_mode(q,"auto","search",user_id="other")=="search"
    assert policy.select_public_reasoning_mode("Compare my private document and verify risks.","auto",None,user_id="owner") is None
    assert not policy.use_knowledge_reasoning(q,user_id="other",document_ids=("doc",))
    assert not policy.use_knowledge_reasoning(q,user_id="owner",document_ids=())
    monkeypatch.setattr(settings,"APP_ENV","production")
    assert not policy.use_knowledge_reasoning(q,user_id="owner",document_ids=("doc",))
    assert policy.select_public_reasoning_mode(q,"auto","search",user_id="owner")=="search"


def test_converse_selected_web_promotes_once_and_keeps_current_question(auto,monkeypatch):
    q="Compare public reports and verify their claims."
    db=Mock()
    conversation=SimpleNamespace(mode="normal",user_id="owner")
    route=Mock(return_value="compare")
    web=Mock(return_value=object())
    monkeypatch.setattr(chat,"exact_calculation_reply",lambda _:None)
    monkeypatch.setattr(chat,"resolve_public_research_followup",lambda **k:k["message"])
    monkeypatch.setattr(chat,"route_web_request",route)
    monkeypatch.setattr(chat,"generate_web_chat_reply",web)
    assert chat.execute_chat_turn(db=db,conversation=conversation,message=q) is web.return_value
    route.assert_called_once()
    web.assert_called_once_with(message=q,research_mode="deep",provider=None)
    web.reset_mock()
    # Streaming passes the precomputed mode, so no second selector.
    chat.execute_chat_turn(db=db,conversation=conversation,message=q,routed_web_mode="deep")
    route.assert_called_once()
    web.assert_called_once_with(message=q,research_mode="deep",provider=None)


def test_knowledge_uses_metered_harness_only_for_standalone_scoped_turn(auto,monkeypatch):
    q="Compare the two reports and verify the assumptions."
    db=Mock()
    conversation=SimpleNamespace(mode="knowledge",user_id="owner",id="conversation")
    answer=SimpleNamespace(provider_name="synthetic",model_name="test",response_id=None,
                           citations=(),is_refusal=True,evidence_tokens=0)
    run=Mock(return_value=SimpleNamespace(answer=answer,answer_text="Insufficient",
                run=SimpleNamespace(input_tokens=120,output_tokens=12)))
    monkeypatch.setattr(chat,"run_research_agent",run)
    monkeypatch.setattr(chat,"_knowledge_history",lambda **k:[])
    monkeypatch.setattr(chat,"resolve_product_identity_answer",lambda _:None)
    result=chat.generate_knowledge_chat_reply(db=db,conversation=conversation,message=q,
                                              document_ids=("doc",))
    assert result.is_refusal and result.total_tokens==132
    run.assert_called_once_with(db=db,user_id="owner",question=q,document_ids=("doc",),top_k=8)
    # Existing history-aware RAG path is not replaced for followups.
    monkeypatch.setattr(chat,"_knowledge_history",lambda **k:[object()])
    legacy=Mock(return_value=SimpleNamespace(answer_text="Legacy",provider_name="synthetic",
        model_name="test",response_id=None,citations=(),is_refusal=True,input_tokens=None,
        output_tokens=None,total_tokens=None,evidence_tokens=0))
    monkeypatch.setattr(chat,"resolve_knowledge_retrieval_question",lambda **k:"resolved")
    monkeypatch.setattr(chat,"answer_question",legacy)
    assert chat.generate_knowledge_chat_reply(db=db,conversation=conversation,message=q,
                                              document_ids=("doc",)).content=="Legacy"
    run.assert_called_once()
    legacy.assert_called_once()
