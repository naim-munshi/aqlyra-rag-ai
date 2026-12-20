"""Opt-in wall-clock checkpoint soak on disposable PostgreSQL and Redis only.

Two hours of retained task state, not two hours of LLM inference.
"""
from decimal import Decimal
import os
import time
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.config.settings import settings
from app.core.rate_limit import get_rate_limit_redis
from app.database.connection import get_db
from app.llms.types import LLMGeneration, LLMProviderInfo
from app.main import app
from app.models.agent_trace import AgentRun, AgentDailyUsage
from app.schemas.agent_harness import AgentTaskRequest
from app.services import agent_harness_service as harness
from app.services.agent_task_worker import run_task
from test_agent_tasks import task_setup
from conftest import TestingSessionLocal

_SECONDS=os.getenv("AQLYRA_TASK_SOAK_SECONDS","")
_DB="postgresql+psycopg://postgres:postgres@localhost:5432/aqlyra_rag_ai_test"


@pytest.mark.skipif(_SECONDS not in {"2","7200"},reason="opt-in disposable elapsed soak")
def test_elapsed_worker_grant_checkpoint_soak(task_setup,client,db_session,monkeypatch):
    assert os.environ.get("TEST_DATABASE_URL")==_DB
    assert settings.DATABASE_URL==_DB
    assert settings.REDIS_URL=="redis://localhost:6379/15"
    assert settings.APP_ENV=="test"
    seconds=int(_SECONDS)
    owner,headers,_,other_headers,doc=task_setup
    monkeypatch.setattr(settings,"AGENT_TASK_WORKER_GRANTS_ENABLED",True)
    monkeypatch.setattr(settings,"RATE_LIMIT_ENABLED",True)
    get_rate_limit_redis.cache_clear()
    assert get_rate_limit_redis().ping()
    provider=Mock()
    provider.info=LLMProviderInfo("synthetic","synthetic",100)
    provider.generate.side_effect=[
        LLMGeneration("The desk opens at 09:20 [S1].","synthetic","synthetic",
                      input_tokens=100,output_tokens=20),
        LLMGeneration("SUPPORTED","synthetic","synthetic",input_tokens=80,output_tokens=1),
    ]
    monkeypatch.setattr(harness,"create_configured_llm_provider",lambda:provider)
    monkeypatch.setattr(harness,"with_cloudflare_fallback",lambda p:p)
    actual_retrieval=harness._retrieve_rag_hits
    def retrieval(**kw):
        return [] if kw["query"].top_k<=6 else actual_retrieval(**kw)
    monkeypatch.setattr(harness,"_retrieve_rag_hits",retrieval)
    # Independent DB sessions per HTTP call, including after the long pause.
    db_session.rollback()
    def isolated_session():
        with TestingSessionLocal() as session:
            yield session
    app.dependency_overrides[get_db]=isolated_session
    reserve=harness.maximum_generation_reservation()
    body=AgentTaskRequest(question="When does the desk open?",document_ids=[doc],
        idempotency_key=uuid4(),max_research_stages=2,generation_budget_usd=reserve*2,
        execution_window_seconds=14400).model_dump(mode="json")
    created=client.post("/api/v1/agent-harness/tasks",headers=headers,json=body)
    assert created.status_code==201,created.text
    task_id=created.json()["id"]
    url="/api/v1/agent-harness/tasks/"+task_id
    issued=client.post(url+"/worker-grant",headers=headers,json={"duration_seconds":10800})
    assert issued.status_code==200,issued.text
    grant={"Authorization":"Bearer "+issued.json()["grant"]}
    assert client.get(url+"/worker",headers=other_headers).status_code==401
    assert client.get(url,headers=grant).status_code==401
    def transport(status,timeout):
        response=(client.get(url+"/worker",headers=grant) if status is None else
                  client.post(url+"/worker/advance",headers=grant,json={"expected_status":status}))
        assert response.status_code==200,response.text
        return response.json()
    assert transport("queued",30)["status"]=="planned"
    assert transport("planned",30)["status"]=="replanned"
    assert provider.generate.call_count==0
    # Release every session, retain only the task-scoped grant in memory.
    started=time.monotonic()
    observations=0
    while True:
        remaining=seconds-(time.monotonic()-started)
        if remaining<=0:
            break
        time.sleep(min(60,remaining))
        assert transport(None,30)["status"]=="replanned"
        with TestingSessionLocal() as session:
            task=session.get(AgentRun,task_id)
            assert task.status=="replanned"
            assert Decimal(task.metadata_json["generation_ledger"]["reserved_usd"])==reserve
            assert len(task.metadata_json["research_stages"])==2
        observations+=1
        if observations%10==0:
            print(f"checkpoint_observations={observations} elapsed_seconds={time.monotonic()-started:.1f}",flush=True)
    elapsed=time.monotonic()-started
    assert elapsed>=seconds
    # Fresh worker loop, same limited grant, no owner JWT renewal.
    assert run_task(task_id,transport,window_seconds=600)=="completed"
    assert run_task(task_id,transport,window_seconds=600)=="completed"
    assert provider.generate.call_count==2
    with TestingSessionLocal() as session:
        task=session.get(AgentRun,task_id)
        assert Decimal(task.metadata_json["generation_ledger"]["reserved_usd"])==reserve*2
        assert [stage["status"] for stage in task.metadata_json["research_stages"]]==["refused","completed"]
        child_ids=[stage["child_run_id"] for stage in task.metadata_json["research_stages"]]
        assert len(set(child_ids))==2
        child=session.get(AgentRun,child_ids[-1])
        assert child.user_id==owner and "09:20" in child.answer_redacted
        assert child.input_tokens==180 and child.output_tokens==21
        assert session.query(AgentRun).filter_by(user_id=owner).count()==3
        usage=session.query(AgentDailyUsage).filter_by(user_id=owner).all()
        assert sum(row.request_count for row in usage)==2
        assert sum(row.input_tokens for row in usage)==180
        assert sum(row.output_tokens for row in usage)==21
    print(f"SOAK_PASS elapsed_seconds={elapsed:.3f} observations={observations} synthetic_generation_calls=2",flush=True)
