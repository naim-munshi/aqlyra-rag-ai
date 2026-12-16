from uuid import uuid4
from unittest.mock import Mock

import pytest

from app.services.agent_task_worker import WorkerStopped, run_task, loopback_transport


def test_worker_drives_distinct_checkpoints_and_reconciles_running():
    task_id=str(uuid4())
    states=iter(["queued","planned","running","replanned","recovery_running","completed"])
    requests=[]
    def request(status,timeout):
        requests.append(status)
        assert 0 < timeout <= 330
        return {"id":task_id,"status":next(states)}
    sleeps=[]
    assert run_task(task_id,request,window_seconds=600,clock=lambda:0,sleep=sleeps.append)=="completed"
    assert requests==[None,"queued","planned","running","replanned","recovery_running"]
    assert sleeps==[15,15]


def test_ambiguous_post_never_replayed():
    task_id=str(uuid4())
    request=Mock(side_effect=[{"id":task_id,"status":"planned"},TimeoutError()])
    with pytest.raises(WorkerStopped,match="unconfirmed"):
        run_task(task_id,request,window_seconds=600)
    assert request.call_count==2
    assert request.call_args.args[0]=="planned"


def test_worker_stops_on_mismatched_response_or_no_progress():
    task_id=str(uuid4())
    with pytest.raises(WorkerStopped):
        run_task(task_id,lambda *a:{"id":str(uuid4()),"status":"planned"},window_seconds=60)
    with pytest.raises(WorkerStopped,match="no_checkpoint_progress"):
        run_task(task_id,lambda *a:{"id":task_id,"status":"planned"},window_seconds=60)


def test_worker_does_not_reconcile_after_window_expires():
    task_id=str(uuid4())
    request=Mock(return_value={"id":task_id,"status":"running"})
    with pytest.raises(WorkerStopped,match="expired"):
        run_task(task_id,request,window_seconds=10,clock=lambda:0)
    request.assert_called_once()


def test_worker_rejects_untrusted_target_or_token():
    with pytest.raises(ValueError):
        loopback_transport("../private","a.b.c",8000)
    with pytest.raises(ValueError):
        loopback_transport(str(uuid4()),"a.b.c\r\nInjected: secret",8000)
    with pytest.raises(ValueError):
        loopback_transport(str(uuid4()),"a.b.c",0)
