"""Real PostgreSQL task state transitions; model calls are synthetic."""
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.config.settings import settings
from app.core.rate_limit import limit_rag_request
from app.main import app
from app.services import agent_harness_service as harness
from app.models.agent_trace import AgentRun
from app.schemas.agent_harness import AgentTaskRequest
from app.services import agent_task_service as tasks
from test_agent_harness_api import create_account, upload_and_process


@pytest.fixture
def task_setup(client, monkeypatch):
    for key in ("AGENT_HARNESS_ENABLED","AGENT_DURABLE_TASKS_ENABLED",
                "AGENT_ADAPTIVE_RESEARCH_ENABLED","AGENT_STRICT_GENERATION_BUDGET_ENABLED",
                "RAG_GROUNDING_VERIFIER_ENABLED"):
        monkeypatch.setattr(settings,key,True)
    monkeypatch.setattr(settings,"APP_ENV","test")
    monkeypatch.setattr(settings,"AGENT_RUN_DEADLINE_SECONDS",30)
    monkeypatch.setattr(settings,"AGENT_INPUT_PRICE_PER_1M_USD",0.15)
    monkeypatch.setattr(settings,"AGENT_OUTPUT_PRICE_PER_1M_USD",0.60)
    app.dependency_overrides[limit_rag_request]=lambda:None
    owner,headers=create_account(client,username="taskowner",email="taskowner@example.org")
    other,other_headers=create_account(client,username="taskother",email="taskother@example.org")
    monkeypatch.setattr(settings,"AGENT_HARNESS_ALLOWED_USER_IDS",f"{owner},{other}")
    doc=upload_and_process(client,headers=headers,filename="task.md",content="Fictional desk opens at 09:20.")
    return owner,headers,other,other_headers,doc


def request_for(doc, key=None, question="When does the desk open?"):
    return AgentTaskRequest(question=question,document_ids=[doc],idempotency_key=key or uuid4())


def test_task_checkpoint_scope_and_idempotent_claim(task_setup,db_session,monkeypatch):
    owner,_,other,_,doc=task_setup
    req=request_for(doc)
    task=tasks.create_task(db=db_session,user_id=owner,request=req)
    task_id=task.id
    assert task.status=="queued"
    assert tasks.create_task(db=db_session,user_id=owner,request=req).id==task_id
    with pytest.raises(tasks.TaskConflict):
        tasks.create_task(db=db_session,user_id=owner,request=request_for(doc,req.idempotency_key,"Different"))
    with pytest.raises(tasks.TaskNotFound):
        tasks.get_task(db=db_session,user_id=other,task_id=task_id)
    db_session.rollback()
    with pytest.raises(tasks.TaskNotFound):
        tasks.create_task(db=db_session,user_id=other,request=req)
    db_session.rollback()
    assert tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="queued").status=="planned"
    assert tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="queued").status=="planned"
    calls=[]
    def execute(**kwargs):
        calls.append(kwargs["execution_run_id"])
        assert kwargs["document_ids"]==(doc,)
        assert kwargs["user_id"]==owner
        # Independent DB session simulates a simultaneous advance after claim.
        with Session(db_session.get_bind()) as racer:
            result=tasks.advance_task(db=racer,user_id=owner,task_id=task_id,expected_status="planned")
            assert result.status=="running"
            with pytest.raises(tasks.TaskConflict):
                tasks.cancel_task(db=racer,user_id=owner,task_id=task_id)
        db_session.add(AgentRun(id=kwargs["execution_run_id"],trace_id=str(uuid4()),
            user_id=owner,question_redacted=kwargs["question"],status="completed"))
        db_session.commit()
    monkeypatch.setattr(tasks,"run_research_agent",execute)
    completed=tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="planned")
    assert completed.status=="completed"
    assert completed.metadata_json["child_run_id"]==calls[0]
    assert tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="planned").status=="completed"
    assert len(calls)==1


def test_restart_reconciles_committed_child_without_replay(task_setup,db_session,monkeypatch):
    owner,_,_,_,doc=task_setup
    task=tasks.create_task(db=db_session,user_id=owner,request=request_for(doc))
    task_id=task.id
    tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="queued")
    child=str(uuid4())
    task.status="running"
    task.metadata_json={**task.metadata_json,"child_run_id":child,
        "research_stages":[{"id":"research","depends_on":[],"status":"claimed","child_run_id":child}],
        "generation_ledger":{"ceiling_usd":str(harness.maximum_generation_reservation()),
                             "reserved_usd":str(harness.maximum_generation_reservation())}}
    db_session.commit()
    def never(**kwargs):
        pytest.fail("ambiguous attempt must never be replayed")
    monkeypatch.setattr(tasks,"run_research_agent",never)
    assert tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="running").status=="running"
    db_session.add(AgentRun(id=child,trace_id=str(uuid4()),user_id=owner,
        question_redacted="Fictional",status="refused"))
    db_session.commit()
    assert tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="running").status=="refused"


def test_task_api_owner_scope_cancel_and_production_gate(task_setup,client,monkeypatch):
    owner,headers,_,other_headers,doc=task_setup
    body=request_for(doc).model_dump(mode="json")
    created=client.post("/api/v1/agent-harness/tasks",headers=headers,json=body)
    assert created.status_code==201,created.text
    assert created.headers["cache-control"].startswith("private, no-store")
    task_id=created.json()["id"]
    url=f"/api/v1/agent-harness/tasks/{task_id}"
    assert client.get(url,headers=other_headers).status_code==404
    assert client.post(url+"/advance",headers=other_headers,json={"expected_status":"queued"}).status_code==404
    assert client.post(url+"/advance",headers=headers,json={"expected_status":"queued"}).json()["status"]=="planned"
    assert client.post(url+"/advance",headers=headers,json={"expected_status":"queued"}).json()["status"]=="planned"
    assert client.post(url+"/cancel",headers=headers).json()["status"]=="cancelled"
    assert client.post(url+"/advance",headers=headers,json={"expected_status":"planned"}).json()["status"]=="cancelled"
    monkeypatch.setattr(settings,"APP_ENV","production")
    assert client.get(url,headers=headers).status_code==503


def test_stale_authenticated_epoch_cannot_create_or_claim(task_setup,db_session,monkeypatch):
    from app.models.user import User
    owner,_,_,_,doc=task_setup
    user=db_session.get(User,owner)
    original_epoch=user.auth_epoch
    task_id=tasks.create_task(db=db_session,user_id=owner,request=request_for(doc),
                              authenticated_epoch=original_epoch).id
    user.auth_epoch+=1
    db_session.commit()
    with pytest.raises(tasks.TaskNotFound):
        tasks.create_task(db=db_session,user_id=owner,request=request_for(doc),
                          authenticated_epoch=original_epoch)
    db_session.rollback()
    with pytest.raises(tasks.TaskNotFound):
        tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,
                           expected_status="queued",authenticated_epoch=original_epoch)
    db_session.rollback()
    assert tasks.get_task(db=db_session,user_id=owner,task_id=task_id).status=="queued"


def test_expired_task_never_dispatches(task_setup,db_session,monkeypatch):
    from datetime import timedelta
    from app.core.datetime_utils import utc_now_naive
    owner,_,_,_,doc=task_setup
    req=AgentTaskRequest(question="When does the desk open?",document_ids=[doc],
                         idempotency_key=uuid4(),execution_window_seconds=60)
    task=tasks.create_task(db=db_session,user_id=owner,request=req)
    task_id=task.id
    assert tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,
                              expected_status="queued").status=="planned"
    task.created_at=utc_now_naive()-timedelta(seconds=45)
    db_session.commit()
    monkeypatch.setattr(tasks,"run_research_agent",lambda **kw:pytest.fail("expired dispatch"))
    result=tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="planned")
    assert result.status=="failed"
    assert result.metadata_json["outcome"]=="authorization_expired_or_revoked"


def test_revoked_epoch_never_dispatches(task_setup,db_session,monkeypatch):
    from app.models.user import User
    owner,_,_,_,doc=task_setup
    task_id=tasks.create_task(db=db_session,user_id=owner,request=request_for(doc)).id
    assert tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,
                              expected_status="queued").status=="planned"
    user=db_session.get(User,owner)
    user.auth_epoch+=1
    db_session.commit()
    monkeypatch.setattr(tasks,"run_research_agent",lambda **kw:pytest.fail("revoked dispatch"))
    result=tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="planned")
    assert result.status=="failed"
    assert result.metadata_json["outcome"]=="authorization_expired_or_revoked"


def test_changed_execution_budget_requires_new_task(task_setup,db_session,monkeypatch):
    owner,_,_,_,doc=task_setup
    task_id=tasks.create_task(db=db_session,user_id=owner,request=request_for(doc)).id
    assert tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,
                              expected_status="queued").status=="planned"
    monkeypatch.setattr(settings,"AGENT_MAX_OUTPUT_TOKENS",settings.AGENT_MAX_OUTPUT_TOKENS+1)
    with pytest.raises(tasks.TaskConflict,match="settings changed"):
        tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="planned")


def test_task_executes_existing_harness_with_real_trace_and_budget(task_setup,client,db_session,monkeypatch):
    from unittest.mock import Mock
    from app.llms.types import LLMGeneration, LLMProviderInfo
    owner,headers,_,other_headers,doc=task_setup
    provider=Mock()
    provider.info=LLMProviderInfo("synthetic","synthetic",100)
    provider.generate.side_effect=[
        LLMGeneration("The desk opens at 09:20 [S1].","synthetic","synthetic",
                      input_tokens=100,output_tokens=20),
        LLMGeneration("SUPPORTED","synthetic","synthetic",input_tokens=80,output_tokens=1),
    ]
    monkeypatch.setattr(harness,"create_configured_llm_provider",lambda:provider)
    monkeypatch.setattr(harness,"with_cloudflare_fallback",lambda p:p)
    reserve=Mock(return_value=("synthetic-task-budget","2026-12-16",3600))
    settle=Mock()
    monkeypatch.setattr(harness,"_reserve_daily_budget",reserve)
    monkeypatch.setattr(harness,"_settle_daily_budget",settle)
    body=request_for(doc,question="Fictional desk opens at 09:20. When does the desk open?").model_dump(mode="json")
    created=client.post("/api/v1/agent-harness/tasks",headers=headers,json=body)
    assert created.status_code==201,created.text
    task_id=created.json()["id"]
    url=f"/api/v1/agent-harness/tasks/{task_id}"
    assert client.post(url+"/advance",headers=headers,json={"expected_status":"queued"}).json()["status"]=="planned"
    result=client.post(url+"/advance",headers=headers,json={"expected_status":"planned"})
    assert result.status_code==200,result.text
    assert result.json()["status"]=="completed",result.text
    child_id=result.json()["child_run_id"]
    trace=client.get(f"/api/v1/agent-harness/runs/{child_id}",headers=headers)
    assert trace.status_code==200,trace.text
    assert "09:20" in trace.json()["answer_redacted"]
    assert trace.json()["input_tokens"]==180
    assert trace.json()["output_tokens"]==21
    assert client.get(f"/api/v1/agent-harness/runs/{child_id}",headers=other_headers).status_code==404
    assert client.post(url+"/advance",headers=headers,json={"expected_status":"planned"}).json()["status"]=="completed"
    assert provider.generate.call_count==2
    reserve.assert_called_once()
    settle.assert_called_once()


def test_automatic_knowledge_reasoning_real_chat_api(task_setup,client,db_session,monkeypatch):
    from unittest.mock import Mock
    from app.llms.types import LLMGeneration, LLMProviderInfo
    from app.services import chat_service
    from app.core.rate_limit import limit_chat_request
    owner,headers,other,other_headers,doc=task_setup
    monkeypatch.setattr(settings,"AGENT_AUTO_REASONING_ENABLED",True)
    monkeypatch.setattr(settings,"AGENT_HARNESS_ALLOWED_USER_IDS",owner)
    app.dependency_overrides[limit_chat_request]=lambda:None
    upstream=Mock()
    upstream.info=LLMProviderInfo("synthetic","synthetic",100)
    upstream.generate.side_effect=[
        LLMGeneration("The desk opens at 09:20 [S1].","synthetic","synthetic",
                      input_tokens=100,output_tokens=20),
        LLMGeneration("SUPPORTED","synthetic","synthetic",input_tokens=80,output_tokens=1),
    ]
    monkeypatch.setattr(harness,"create_configured_llm_provider",lambda:upstream)
    monkeypatch.setattr(harness,"with_cloudflare_fallback",lambda p:p)
    reserve=Mock(return_value=("synthetic-auto-budget","2026-12-16",3600))
    settle=Mock()
    monkeypatch.setattr(harness,"_reserve_daily_budget",reserve)
    monkeypatch.setattr(harness,"_settle_daily_budget",settle)
    monkeypatch.setattr(chat_service,"research_web",lambda *a,**k:pytest.fail("Private evidence must never reach public web"))
    q="Analyze the fictional desk opening hours and verify the evidence."
    created=client.post("/api/v1/conversations",headers=headers,json={"title":"Knowledge auto","mode":"knowledge"})
    assert created.status_code==201,created.text
    url=f"/api/v1/conversations/{created.json()['id']}/messages"
    body={"content":q,"document_ids":[doc],"web_mode":"deep"}
    response=client.post(url,headers=headers,json=body)
    assert response.status_code==200,response.text
    answer=response.json()["assistant_message"]
    assert "09:20" in answer["content"] and not answer["is_refusal"]
    assert answer["citations"] and all(c["document_id"]==doc for c in answer["citations"])
    assert answer["input_tokens"]==180 and answer["output_tokens"]==21
    runs=db_session.query(AgentRun).filter_by(user_id=owner).all()
    assert len(runs)==1 and runs[0].status=="completed"
    assert runs[0].metadata_json["adaptive_research"] is True
    restored=client.get(url,headers=headers)
    assert restored.status_code==200
    assert restored.json()[-1]["id"]==answer["id"]
    assert client.get(url,headers=other_headers).status_code==404
    other_created=client.post("/api/v1/conversations",headers=other_headers,json={"title":"Other","mode":"knowledge"})
    assert other_created.status_code==201
    denied=client.post(f"/api/v1/conversations/{other_created.json()['id']}/messages",headers=other_headers,json=body)
    assert denied.status_code==422,denied.text
    reserve.assert_called_once()
    settle.assert_called_once()
    assert upstream.generate.call_count==2


def test_automatic_converse_public_deep_json_and_sse(task_setup,client,monkeypatch):
    from types import SimpleNamespace
    from app.services import chat_service
    from app.core.rate_limit import limit_chat_request
    owner,headers,_,_,_=task_setup
    monkeypatch.setattr(settings,"AGENT_AUTO_REASONING_ENABLED",True)
    monkeypatch.setattr(settings,"AGENT_HARNESS_ALLOWED_USER_IDS",owner)
    monkeypatch.setattr(settings,"WEB_RESEARCH_ENABLED",True)
    monkeypatch.setattr(settings,"WEB_SEARCH_PROVIDER","tavily")
    monkeypatch.setattr(settings,"TAVILY_API_KEY","synthetic-only")
    app.dependency_overrides[limit_chat_request]=lambda:None
    calls=[]
    def research(question,**kwargs):
        calls.append((question,kwargs["mode"],kwargs["iterative"],kwargs["max_sources"]))
        return SimpleNamespace(answer="Synthetic verified finding [W1].",
            sources=[SimpleNamespace(citation="[W1]",title="Fictional source",url="https://example.org/report")],
            provider_name="synthetic",model_name="synthetic")
    monkeypatch.setattr(chat_service,"research_web",research)
    question="Compare current university tuition rates and evaluate the risks."
    for streaming in (False,True):
        created=client.post("/api/v1/conversations",headers=headers,json={"title":"Converse auto","mode":"normal"})
        assert created.status_code==201
        url=f"/api/v1/conversations/{created.json()['id']}/messages"
        response=client.post(url+("/stream" if streaming else ""),headers=headers,
                             json={"content":question,"web_mode":"auto"})
        assert response.status_code==200,response.text
        if streaming:
            assert "event: tool_status" in response.text and '"mode":"deep"' in response.text.replace(" ","")
            assert "event: complete" in response.text
        else:
            assert "https://example.org/report" in response.json()["assistant_message"]["content"]
        history=client.get(url,headers=headers)
        assert history.status_code==200
        assert "https://example.org/report" in history.json()[-1]["content"]
    assert calls==[(question,"deep",True,5),(question,"deep",True,5)]


def test_authenticated_drive_resumes_after_simulated_three_hours(task_setup,client,db_session,monkeypatch):
    from datetime import timedelta
    from unittest.mock import Mock
    from app.core.datetime_utils import utc_now_naive
    from app.llms.types import LLMGeneration, LLMProviderInfo
    owner,headers,_,other_headers,doc=task_setup
    provider=Mock()
    provider.info=LLMProviderInfo("synthetic","synthetic",100)
    provider.generate.side_effect=[
        LLMGeneration("The desk opens at 09:20 [S1].","synthetic","synthetic",
                      input_tokens=100,output_tokens=20),
        LLMGeneration("SUPPORTED","synthetic","synthetic",input_tokens=80,output_tokens=1),
    ]
    monkeypatch.setattr(harness,"create_configured_llm_provider",lambda:provider)
    monkeypatch.setattr(harness,"with_cloudflare_fallback",lambda p:p)
    reserve=Mock(return_value=("synthetic-drive-budget","2026-12-16",3600))
    settle=Mock()
    monkeypatch.setattr(harness,"_reserve_daily_budget",reserve)
    monkeypatch.setattr(harness,"_settle_daily_budget",settle)
    body=request_for(doc).model_dump(mode="json")
    created=client.post("/api/v1/agent-harness/tasks",headers=headers,json=body)
    assert created.status_code==201,created.text
    task_id=created.json()["id"]
    url=f"/api/v1/agent-harness/tasks/{task_id}"
    assert client.post(url+"/advance",headers=headers,json={"expected_status":"queued"}).json()["status"]=="planned"
    # Age only the persisted control record, not the clock used by JWT, Redis
    # or billing. This is a simulated delay, not a three-hour soak test.
    with Session(db_session.get_bind()) as separate:
        task=separate.get(AgentRun,task_id)
        task.created_at=utc_now_naive()-timedelta(hours=3)
        separate.commit()
    assert client.post(url+"/run",headers=other_headers).status_code==404
    result=client.post(url+"/run",headers=headers)
    assert result.status_code==200,result.text
    assert result.json()["status"]=="completed",result.text
    child_id=result.json()["child_run_id"]
    assert client.post(url+"/run",headers=headers).json()["child_run_id"]==child_id
    trace=client.get(f"/api/v1/agent-harness/runs/{child_id}",headers=headers)
    assert trace.status_code==200,trace.text
    assert "09:20" in trace.json()["answer_redacted"]
    assert trace.json()["input_tokens"]==180 and trace.json()["output_tokens"]==21
    assert provider.generate.call_count==2
    reserve.assert_called_once()
    settle.assert_called_once()


def test_drive_queued_task_runs_both_checkpoints_once(task_setup,db_session,monkeypatch):
    owner,_,_,_,doc=task_setup
    from app.models.user import User
    epoch=db_session.get(User,owner).auth_epoch
    task_id=tasks.create_task(db=db_session,user_id=owner,request=request_for(doc),
                              authenticated_epoch=epoch).id
    calls=[]
    def execute(**kw):
        calls.append(kw["execution_run_id"])
        db_session.add(AgentRun(id=kw["execution_run_id"],trace_id=str(uuid4()),
            user_id=owner,question_redacted=kw["question"],status="completed"))
        db_session.commit()
    monkeypatch.setattr(tasks,"run_research_agent",execute)
    first=tasks.drive_task(db=db_session,user_id=owner,task_id=task_id,authenticated_epoch=epoch)
    assert first.status=="completed"
    second=tasks.drive_task(db=db_session,user_id=owner,task_id=task_id,authenticated_epoch=epoch)
    assert second.status=="completed"
    assert calls==[first.metadata_json["child_run_id"]]


def test_task_generation_budget_rejects_insufficient_authorization(task_setup,db_session):
    from decimal import Decimal
    owner,_,_,_,doc=task_setup
    reserve=harness.maximum_generation_reservation()
    req=AgentTaskRequest(question="When does the desk open?",document_ids=[doc],
                         idempotency_key=uuid4(),generation_budget_usd=reserve-Decimal("0.00000001"))
    with pytest.raises(tasks.TaskConflict,match="generation budget"):
        tasks.create_task(db=db_session,user_id=owner,request=req)
    assert db_session.query(AgentRun).filter_by(user_id=owner).count()==0


def test_task_generation_debit_survives_failure_and_retransmission(task_setup,db_session,monkeypatch):
    from decimal import Decimal
    owner,_,_,_,doc=task_setup
    reserve=harness.maximum_generation_reservation()
    req=AgentTaskRequest(question="When does the desk open?",document_ids=[doc],
                         idempotency_key=uuid4(),generation_budget_usd=reserve)
    task=tasks.create_task(db=db_session,user_id=owner,request=req)
    task_id=task.id
    assert tasks.task_response(task).generation_reserved_usd==Decimal("0")
    tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="queued")
    calls=[]
    def execute(**kw):
        calls.append(kw["execution_run_id"])
        assert kw["execution_budget_ceiling"]==reserve
        with Session(db_session.get_bind()) as separate:
            saved=tasks.get_task(db=separate,user_id=owner,task_id=task_id)
            assert saved.status=="running"
            assert tasks.task_response(saved).generation_reserved_usd==reserve
        raise RuntimeError("synthetic ambiguous transport failure")
    monkeypatch.setattr(tasks,"run_research_agent",execute)
    result=tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="planned")
    assert result.status=="failed"
    assert tasks.task_response(result).generation_reserved_usd==reserve
    with Session(db_session.get_bind()) as separate:
        again=tasks.advance_task(db=separate,user_id=owner,task_id=task_id,expected_status="planned")
        assert tasks.task_response(again).generation_reserved_usd==reserve
    assert len(calls)==1


def test_missing_task_generation_ledger_fails_closed(task_setup,db_session,monkeypatch):
    owner,_,_,_,doc=task_setup
    task=tasks.create_task(db=db_session,user_id=owner,request=request_for(doc))
    task_id=task.id
    tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="queued")
    task.metadata_json={k:v for k,v in task.metadata_json.items() if k!="generation_ledger"}
    db_session.commit()
    monkeypatch.setattr(tasks,"run_research_agent",lambda **kw:pytest.fail("missing ledger dispatch"))
    result=tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="planned")
    assert result.status=="failed"
    assert result.metadata_json["outcome"]=="task_generation_budget_unavailable"


def test_child_ceiling_enforced_before_daily_reservation(task_setup,db_session,monkeypatch):
    from decimal import Decimal
    owner,_,_,_,doc=task_setup
    monkeypatch.setattr(harness,"_reserve_daily_budget",lambda *a:pytest.fail("daily reservation called"))
    with pytest.raises(harness.AgentBudgetUnavailable,match="Task generation reservation"):
        harness.run_research_agent(db=db_session,user_id=owner,question="When does the desk open?",
            document_ids=(doc,),execution_budget_ceiling=harness.maximum_generation_reservation()-Decimal("0.00000001"))


def test_two_stage_replan_requires_explicit_scope_and_budget(task_setup,db_session):
    owner,_,_,_,doc=task_setup
    reserve=harness.maximum_generation_reservation()
    for kwargs in ({"max_research_stages":2},
                   {"max_research_stages":2,"generation_budget_usd":reserve},
                   {"max_research_stages":2,"generation_budget_usd":reserve*2,"top_k":6}):
        req=AgentTaskRequest(question="When does the desk open?",document_ids=[doc],
                             idempotency_key=uuid4(),**kwargs)
        with pytest.raises(tasks.TaskConflict):
            tasks.create_task(db=db_session,user_id=owner,request=req)
        db_session.rollback()


@pytest.mark.parametrize("first_status,cost_basis,attempted,expect_recovery",[
    ("refused","no_generation",False,True),
    ("refused","measured_generation_tokens",True,False),
    ("refused","no_generation",True,False),
    ("failed","no_generation",False,False),
    ("completed","measured_generation_tokens",True,False),
])
def test_durable_conditional_replan(task_setup,db_session,monkeypatch,
                                   first_status,cost_basis,attempted,expect_recovery):
    from app.models.user import User
    owner,_,_,_,doc=task_setup
    epoch=db_session.get(User,owner).auth_epoch
    reserve=harness.maximum_generation_reservation()
    req=AgentTaskRequest(question="When does the desk open?",document_ids=[doc],
                         idempotency_key=uuid4(),max_research_stages=2,
                         generation_budget_usd=reserve*2)
    task_id=tasks.create_task(db=db_session,user_id=owner,request=req).id
    calls=[]
    def execute(**kw):
        calls.append(kw["execution_run_id"])
        recovery=kw["expanded_evidence"]
        assert kw["question"]==req.question and kw["document_ids"]==(doc,)
        assert recovery==(len(calls)==2)
        with Session(db_session.get_bind()) as separate:
            saved=tasks.get_task(db=separate,user_id=owner,task_id=task_id)
            assert tasks.task_response(saved).generation_reserved_usd==reserve*len(calls)
        db_session.add(AgentRun(id=kw["execution_run_id"],trace_id=str(uuid4()),
            user_id=owner,question_redacted=kw["question"],
            status="completed" if recovery else first_status,
            cost_basis=cost_basis,guardrail_status="passed",
            metadata_json={"generation_attempted":attempted,
                           "evidence_shortage_without_generation":not attempted}))
        db_session.commit()
    monkeypatch.setattr(tasks,"run_research_agent",execute)
    tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="queued")
    first=tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="planned")
    assert first.status==("replanned" if expect_recovery else first_status)
    # An old first-stage request may not claim the recovery stage.
    assert tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,
                              expected_status="planned").status==first.status
    assert len(calls)==1
    result=tasks.drive_task(db=db_session,user_id=owner,task_id=task_id,authenticated_epoch=epoch)
    assert result.status==("completed" if expect_recovery else first_status)
    assert len(calls)==(2 if expect_recovery else 1)
    assert len(set(calls))==len(calls)
    assert tasks.task_response(result).generation_reserved_usd==reserve*len(calls)
    assert tasks.drive_task(db=db_session,user_id=owner,task_id=task_id,
                           authenticated_epoch=epoch).status==result.status
    assert len(calls)==(2 if expect_recovery else 1)


def test_cancellation_at_replan_prevents_second_child(task_setup,db_session,monkeypatch):
    owner,_,_,_,doc=task_setup
    reserve=harness.maximum_generation_reservation()
    req=AgentTaskRequest(question="When does the desk open?",document_ids=[doc],
                         idempotency_key=uuid4(),max_research_stages=2,
                         generation_budget_usd=reserve*2)
    task_id=tasks.create_task(db=db_session,user_id=owner,request=req).id
    def execute(**kw):
        db_session.add(AgentRun(id=kw["execution_run_id"],trace_id=str(uuid4()),
            user_id=owner,question_redacted=kw["question"],status="refused",
            cost_basis="no_generation",guardrail_status="passed",
            metadata_json={"generation_attempted":False,"evidence_shortage_without_generation":True}))
        db_session.commit()
    monkeypatch.setattr(tasks,"run_research_agent",execute)
    tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,expected_status="queued")
    assert tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,
                              expected_status="planned").status=="replanned"
    result=tasks.cancel_task(db=db_session,user_id=owner,task_id=task_id)
    assert result.status=="cancelled"
    assert result.metadata_json["research_stages"][1]["status"]=="skipped"
    monkeypatch.setattr(tasks,"run_research_agent",lambda **kw:pytest.fail("cancelled dispatch"))
    assert tasks.advance_task(db=db_session,user_id=owner,task_id=task_id,
                              expected_status="replanned").status=="cancelled"


def test_owner_worker_runs_real_harness_conditional_recovery(task_setup,client,db_session,monkeypatch):
    from unittest.mock import Mock
    from app.llms.types import LLMGeneration, LLMProviderInfo
    from app.services.agent_task_worker import run_task
    owner,headers,_,other_headers,doc=task_setup
    provider=Mock()
    provider.info=LLMProviderInfo("synthetic","synthetic",100)
    provider.generate.side_effect=[
        LLMGeneration("The desk opens at 09:20 [S1].","synthetic","synthetic",
                      input_tokens=100,output_tokens=20),
        LLMGeneration("SUPPORTED","synthetic","synthetic",input_tokens=80,output_tokens=1),
    ]
    monkeypatch.setattr(harness,"create_configured_llm_provider",lambda:provider)
    monkeypatch.setattr(harness,"with_cloudflare_fallback",lambda p:p)
    reserve=Mock(return_value=("synthetic-worker-budget","2026-12-16",3600))
    settle=Mock()
    monkeypatch.setattr(harness,"_reserve_daily_budget",reserve)
    monkeypatch.setattr(harness,"_settle_daily_budget",settle)
    actual_retrieval=harness._retrieve_rag_hits
    depths=[]
    def retrieval(**kw):
        depths.append(kw["query"].top_k)
        return [] if kw["query"].top_k<=6 else actual_retrieval(**kw)
    monkeypatch.setattr(harness,"_retrieve_rag_hits",retrieval)
    reservation=harness.maximum_generation_reservation()
    body=AgentTaskRequest(question="When does the desk open?",document_ids=[doc],
        idempotency_key=uuid4(),max_research_stages=2,generation_budget_usd=reservation*2).model_dump(mode="json")
    created=client.post("/api/v1/agent-harness/tasks",headers=headers,json=body)
    assert created.status_code==201,created.text
    task_id=created.json()["id"]
    url=f"/api/v1/agent-harness/tasks/{task_id}"
    assert client.get(url,headers=other_headers).status_code==404
    transitions=[]
    def transport(status,timeout):
        response=(client.get(url,headers=headers) if status is None else
                  client.post(url+"/advance",headers=headers,json={"expected_status":status}))
        assert response.status_code==200,response.text
        result=response.json()
        transitions.append(result["status"])
        return result
    assert run_task(task_id,transport,window_seconds=600)=="completed"
    assert transitions==["queued","planned","replanned","completed"]
    final=client.get(url,headers=headers).json()
    assert [s["status"] for s in final["research_stages"]]==["refused","completed"]
    assert depths and depths[0]==6 and depths[-1]==8
    assert provider.generate.call_count==2 and reserve.call_count==2
    assert settle.call_count==2
    assert final["research_stages"][0]["child_run_id"]!=final["research_stages"][1]["child_run_id"]
    assert run_task(task_id,transport,window_seconds=600)=="completed"
    assert provider.generate.call_count==2
