"""Task-only grant acceptance on real authenticated API; no paid providers."""
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.config.settings import settings
from app.services import agent_task_service as tasks
from app.models.user import User
from test_agent_tasks import task_setup, request_for


def _task(client, headers, doc):
    result=client.post("/api/v1/agent-harness/tasks",headers=headers,
                       json=request_for(doc).model_dump(mode="json"))
    assert result.status_code==201,result.text
    return "/api/v1/agent-harness/tasks/"+result.json()["id"]


def _grant(client, headers, url):
    result=client.post(url+"/worker-grant",headers=headers,json={"duration_seconds":3600})
    assert result.status_code==200,result.text
    assert result.headers["cache-control"].startswith("private, no-store")
    return {"Authorization":"Bearer "+result.json()["grant"]}


@pytest.fixture
def grant_setup(task_setup,monkeypatch):
    from app.api import agent_harness
    monkeypatch.setattr(settings,"AGENT_TASK_WORKER_GRANTS_ENABLED",True)
    rate=Mock()
    monkeypatch.setattr(agent_harness,"enforce_rate_limit",rate)
    return (*task_setup,rate)


def test_worker_grant_is_task_only_rotatable_revocable(grant_setup,client,monkeypatch):
    owner,headers,_,other_headers,doc,rate=grant_setup
    url=_task(client,headers,doc)
    second=_task(client,headers,doc)
    assert client.post(url+"/worker-grant",headers=other_headers,json={}).status_code==404
    grant=_grant(client,headers,url)
    assert client.get(url,headers=grant).status_code==401
    assert client.get(second+"/worker",headers=grant).status_code==401
    assert client.get(url+"/worker",headers=headers).status_code==401
    response=client.get(url+"/worker",headers=grant)
    assert response.status_code==200,response.text
    assert set(response.json())=={"id","status"}
    assert client.post(url+"/worker/advance",headers=grant,json={"expected_status":"queued"}).json()["status"]=="planned"
    rate.assert_called_with(bucket="rag-user",identity=f"user:{owner}",
        limit=settings.RATE_LIMIT_RAG_USER_LIMIT,window_seconds=settings.RATE_LIMIT_RAG_USER_WINDOW_SECONDS)
    new_grant=_grant(client,headers,url)
    assert client.get(url+"/worker",headers=grant).status_code==404
    assert client.get(url+"/worker",headers=new_grant).status_code==200
    assert client.delete(url+"/worker-grant",headers=headers).status_code==200
    monkeypatch.setattr(tasks,"run_research_agent",lambda **kw:pytest.fail("revoked grant dispatched"))
    assert client.post(url+"/worker/advance",headers=new_grant,json={"expected_status":"planned"}).status_code==404


def test_worker_grant_epoch_revocation_and_production_denial(grant_setup,client,db_session,monkeypatch):
    owner,headers,_,_,doc,_=grant_setup
    url=_task(client,headers,doc)
    grant=_grant(client,headers,url)
    user=db_session.get(User,owner)
    user.auth_epoch+=1
    db_session.commit()
    assert client.get(url+"/worker",headers=grant).status_code==404
    monkeypatch.setattr(settings,"APP_ENV","production")
    assert client.get(url+"/worker",headers=grant).status_code==503


def test_worker_grant_feature_disabled_by_default(task_setup,client):
    _,headers,_,_,doc=task_setup
    url=_task(client,headers,doc)
    assert client.post(url+"/worker-grant",headers=headers,json={}).status_code==503
