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


@pytest.mark.parametrize("change", ["revoke", "rotate", "epoch", "document"])
def test_worker_rechecks_authority_between_model_calls(
    change, grant_setup, client, db_session, monkeypatch,
):
    """A separate owner transaction commits while the first draft is in flight."""
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from app.llms.types import LLMGeneration, LLMProviderInfo
    from app.models.agent_trace import AgentRun
    from app.models.document import Document
    from app.services import agent_harness_service as harness

    owner, headers, _, _, doc, _ = grant_setup
    url = _task(client, headers, doc)
    task_id = url.rsplit("/", 1)[1]
    grant = _grant(client, headers, url)
    endpoint = url + "/worker/advance"
    planned = client.post(endpoint, headers=grant, json={"expected_status": "queued"})
    assert planned.json()["status"] == "planned"
    changed = []

    def draft(**kwargs):
        if changed:
            return LLMGeneration("SUPPORTED", "synthetic", "synthetic", input_tokens=80, output_tokens=1)
        with Session(db_session.get_bind()) as other:
            other.execute(text("SET LOCAL lock_timeout = '1500ms'"))
            epoch = other.get(User, owner).auth_epoch
            auth = dict(db=other, user_id=owner, task_id=task_id, authenticated_epoch=epoch)
            if change == "revoke":
                tasks.revoke_worker_grant(**auth)
            elif change == "rotate":
                tasks.create_worker_grant(**auth, duration_seconds=3600)
            elif change == "epoch":
                other.get(User, owner).auth_epoch += 1
                other.commit()
            else:
                other.get(Document, doc).checksum_sha256 = "f" * 64
                other.commit()
            changed.append(change)
        return LLMGeneration("The desk opens at 09:20 [S1].", "synthetic", "synthetic",
                             input_tokens=100, output_tokens=20)

    provider = Mock()
    provider.info = LLMProviderInfo("synthetic", "synthetic", 100)
    provider.generate.side_effect = draft
    settle = Mock()
    monkeypatch.setattr(harness, "create_configured_llm_provider", lambda: provider)
    monkeypatch.setattr(harness, "with_cloudflare_fallback", lambda p: p)
    monkeypatch.setattr(harness, "_reserve_daily_budget", lambda *a: ("synthetic", "2026-12-16", 3600))
    monkeypatch.setattr(harness, "_settle_daily_budget", settle)
    result = client.post(endpoint, headers=grant, json={"expected_status": "planned"})
    assert changed == [change]
    assert provider.generate.call_count == 1
    assert result.status_code == 200 and result.json()["status"] == "failed"
    settle.assert_not_called()
    with Session(db_session.get_bind()) as check:
        parent = check.get(AgentRun, task_id)
        child = check.get(AgentRun, parent.metadata_json["child_run_id"])
        assert child.status == "failed" and not child.answer_redacted
        assert parent.status == "failed"
        assert parent.metadata_json["generation_ledger"]["reserved_usd"] != "0"


def test_task_document_change_before_claim_never_dispatches(task_setup, db_session, monkeypatch):
    from app.models.document import Document

    owner, _, _, _, doc = task_setup
    task_id = tasks.create_task(db=db_session, user_id=owner, request=request_for(doc)).id
    tasks.advance_task(db=db_session, user_id=owner, task_id=task_id, expected_status="queued")
    db_session.get(Document, doc).checksum_sha256 = "f" * 64
    db_session.commit()
    monkeypatch.setattr(tasks, "run_research_agent", lambda **kw: pytest.fail("changed scope dispatched"))
    with pytest.raises(tasks.TaskNotFound):
        tasks.advance_task(db=db_session, user_id=owner, task_id=task_id, expected_status="planned")
