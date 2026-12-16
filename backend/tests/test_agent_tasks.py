"""Real PostgreSQL task state transitions; model calls are synthetic."""
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.config.settings import settings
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
    task.metadata_json={**task.metadata_json,"child_run_id":child}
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
