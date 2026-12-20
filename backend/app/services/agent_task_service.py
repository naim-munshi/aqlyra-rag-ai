"""Owner-driven durable research task checkpoints; no autonomous paid replay.

Reuse AgentRun/AgentStep and the existing authenticated Session boundary.
A task is a control record; the billable child uses the existing Harness.
No global worker, owner fallback, schema migration or background thread.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config.settings import settings
from app.auth.task_grant import issue_grant
from app.core.datetime_utils import utc_now_naive
from app.models.agent_trace import AgentRun
from app.models.document import Document
from app.models.user import User
from app.schemas.agent_harness import AgentTaskRequest, AgentTaskResponse
from app.services.agent_harness_service import (
    AgentBudgetUnavailable, build_research_plan, maximum_generation_reservation,
    run_research_agent, validate_agent_input,
)

_TASK_NAMESPACE = uuid.UUID("3d3f2208-82c0-42e5-9f2c-4f09d4d093fc")
_KIND = "durable_research_v1"
_TERMINAL = frozenset({"completed", "refused", "failed", "cancelled"})
_RUNNING = frozenset({"running", "recovery_running"})
_READY = frozenset({"queued", "planned", "replanned"})


class TaskNotFound(LookupError):
    pass


class TaskConflict(RuntimeError):
    pass


def task_access_enabled() -> bool:
    # No deployment approval is inferred from any existing agent flag.
    return (settings.AGENT_HARNESS_ENABLED
            and settings.AGENT_DURABLE_TASKS_ENABLED
            and settings.APP_ENV.strip().lower() in {"development","test","staging"})


def worker_grants_enabled() -> bool:
    return task_access_enabled() and settings.AGENT_TASK_WORKER_GRANTS_ENABLED


def _require_access(user_id: str) -> None:
    if not task_access_enabled():
        raise AgentBudgetUnavailable("Durable research tasks are unavailable.")
    if user_id not in {item.strip() for item in settings.AGENT_HARNESS_ALLOWED_USER_IDS.split(",")
                       if item.strip()}:
        raise TaskNotFound("Research task not found.")


def _require_execution_settings() -> None:
    if (not settings.AGENT_ADAPTIVE_RESEARCH_ENABLED
            or not settings.AGENT_STRICT_GENERATION_BUDGET_ENABLED
            or not settings.RAG_GROUNDING_VERIFIER_ENABLED
            or settings.AGENT_RUN_DEADLINE_SECONDS is None):
        raise AgentBudgetUnavailable("Durable tasks require adaptive research, strict budget, verifier and deadline.")


def _execution_profile() -> dict:
    # Only public configuration values; never persist credentials or endpoints.
    # A later deployment may not silently enlarge a queued task's allowance.
    keys=("AGENT_MAX_STEPS","AGENT_MAX_RETRIEVALS","AGENT_MAX_INPUT_TOKENS",
          "AGENT_MAX_OUTPUT_TOKENS","AGENT_RUN_DEADLINE_SECONDS",
          "AGENT_DAILY_BUDGET_USD","AGENT_INPUT_PRICE_PER_1M_USD",
          "AGENT_OUTPUT_PRICE_PER_1M_USD","AGENT_MULTI_QUERY_FUSION_ENABLED",
          "LLM_PROVIDER","LLM_MODEL","CLOUDFLARE_LLM_FALLBACK_ENABLED")
    return {key:getattr(settings,key) for key in keys}


def _authorization_epoch(db: Session, user_id: str, authenticated_epoch: int | None) -> int:
    # This runs inside the already authenticated tenant session. A worker
    # must never manufacture a tenant binding from a task identifier.
    # PostgreSQL FOR NO KEY UPDATE still serializes account changes. It
    # lets a grant rotate/revoke while a child holds the FK KEY SHARE.
    user=db.scalar(select(User).where(User.id==user_id).with_for_update(key_share=True)
                   .execution_options(populate_existing=True))
    if (user is None or not user.is_active or
            (settings.EMAIL_VERIFICATION_REQUIRED and user.email_verified_at is None)):
        raise TaskNotFound("Research task not found.")
    if authenticated_epoch is not None and user.auth_epoch != authenticated_epoch:
        raise TaskNotFound("Research task not found.")
    return user.auth_epoch


def _authorization_valid(task: AgentRun, current_epoch: int, *, starting: bool = True) -> bool:
    meta=task.metadata_json
    duration=meta.get("request",{}).get("execution_window_seconds")
    epoch=meta.get("authorization_epoch")
    if type(duration) is not int or not 60 <= duration <= 21600 or type(epoch) is not int:
        return False
    if current_epoch!=epoch:
        return False
    # Do not begin a stage if the full configured run deadline cannot fit.
    deadline=settings.AGENT_RUN_DEADLINE_SECONDS
    return (deadline is not None and
            utc_now_naive()+timedelta(seconds=deadline if starting else 0) <
            task.created_at+timedelta(seconds=duration))


def _owned_scope(db: Session, user_id: str, ids: list[str]) -> dict[str, list[str]]:
    if not ids or len(ids)>50 or len(set(ids))!=len(ids):
        raise TaskConflict("An explicit document scope is required.")
    rows = db.execute(select(Document.id, Document.checksum_sha256, Document.updated_at).where(
        Document.user_id == user_id, Document.id.in_(ids), Document.status == "ready",
    ))
    versions = {doc_id: [checksum, updated.isoformat()] for doc_id, checksum, updated in rows}
    if set(versions) != set(ids):
        raise TaskNotFound("Research task or document scope not found.")
    return versions


def _check_scope(db: Session, user_id: str, task: AgentRun, ids: list[str]) -> None:
    if _owned_scope(db, user_id, ids) != task.metadata_json.get("document_versions"):
        # Never silently adopt changed content or backfill old, unbound tasks.
        raise TaskNotFound("Research task or document scope not found.")


def _load(db: Session, user_id: str, task_id: str, *, lock: bool=False) -> AgentRun:
    stmt=select(AgentRun).where(AgentRun.user_id==user_id, AgentRun.id==task_id)
    if lock:
        stmt=stmt.with_for_update()
    row=db.scalar(stmt.execution_options(populate_existing=True))
    if row is None or (row.metadata_json or {}).get("kind")!=_KIND:
        raise TaskNotFound("Research task not found.")
    return row


def _child(db: Session, user_id: str, task: AgentRun) -> AgentRun | None:
    child_id=task.metadata_json.get("child_run_id")
    if not child_id:
        return None
    return db.scalar(select(AgentRun).where(
        AgentRun.id==child_id, AgentRun.user_id==user_id,
    ).execution_options(populate_existing=True))


def _finish(task: AgentRun, status: str, outcome: str) -> None:
    task.status=status
    stages=[dict(stage) for stage in task.metadata_json.get("research_stages",[])]
    for stage in stages:
        if stage.get("status") in {"ready","blocked"}:
            stage["status"]="skipped"
        elif stage.get("status")=="claimed":
            stage["status"]="unresolved"
    task.metadata_json={**task.metadata_json,"outcome":outcome}
    if stages:
        task.metadata_json={**task.metadata_json,"research_stages":stages}
    task.completed_at=utc_now_naive()


def _reconcile(db: Session, user_id: str, task: AgentRun) -> bool:
    """Recover a committed child result, never replay an ambiguous attempt."""
    child=_child(db,user_id,task)
    if child is None or child.status not in {"completed","refused","failed"}:
        return False
    # The child retains the actual answer, trace and budget accounting.
    stages=task.metadata_json.get("research_stages")
    if not stages:
        _finish(task,child.status,"child_terminal")
        return True
    index=0 if task.status=="running" else 1
    if index>=len(stages) or stages[index].get("child_run_id")!=child.id:
        raise TaskConflict("Task stage claim does not match its child.")
    if stages[index].get("status")!="claimed":
        raise TaskConflict("Task stage is not claimed.")
    stages=[dict(stage) for stage in stages]
    stages[index]["status"]=child.status
    task.metadata_json={**task.metadata_json,"research_stages":stages}
    # Only a confirmed no-generation evidence shortage permits a distinct
    # retrieval strategy. Never retry model refusal, failed/ambiguous calls,
    # or an output whose provider usage is unknown.
    child_meta=child.metadata_json or {}
    if (index==0 and len(stages)==2 and child.status=="refused"
            and child.cost_basis=="no_generation"
            and child.input_tokens==0 and child.output_tokens==0
            and child_meta.get("generation_attempted") is False
            and child_meta.get("evidence_shortage_without_generation") is True
            and child.guardrail_status=="passed"):
        stages[1]["status"]="ready"
        task.status="replanned"
        task.metadata_json={**task.metadata_json,"research_stages":stages,
                            "outcome":"no_generation_evidence_replan"}
        return True
    if index==0 and len(stages)==2:
        stages[1]["status"]="skipped"
        task.metadata_json={**task.metadata_json,"research_stages":stages}
    _finish(task,child.status,"child_terminal")
    return True


def task_response(task: AgentRun) -> AgentTaskResponse:
    meta=task.metadata_json
    ledger=meta.get("generation_ledger") or {}
    return AgentTaskResponse(id=task.id,status=task.status,
        question_redacted=task.question_redacted,queries=list(meta.get("queries",[])),
        document_scope_count=len(meta["request"]["document_ids"]),
        child_run_id=meta.get("child_run_id"),created_at=task.created_at,
        completed_at=task.completed_at,outcome=meta.get("outcome"),
        execution_may_be_in_progress=task.status in _RUNNING,
        generation_budget_usd=ledger.get("ceiling_usd"),
        generation_reserved_usd=ledger.get("reserved_usd"),
        research_stages=meta.get("research_stages") or [])


def create_task(*, db: Session, user_id: str, request: AgentTaskRequest,
                authenticated_epoch: int | None = None) -> AgentRun:
    _require_access(user_id)
    _require_execution_settings()
    question=validate_agent_input(request.question)
    scope=request.model_dump(mode="json",exclude={"question","idempotency_key"})
    reserve=maximum_generation_reservation()
    cap=request.generation_budget_usd if request.generation_budget_usd is not None else reserve
    # Recovery is explicit, costs a separate conservative reservation, and
    # must have a genuinely wider approved retrieval depth.
    if request.max_research_stages==2 and (request.generation_budget_usd is None or request.top_k<=6):
        raise TaskConflict("Two stages require an explicit generation budget and top_k above six.")
    if (cap < reserve*request.max_research_stages or cap > Decimal(str(settings.AGENT_DAILY_BUDGET_USD))
            or not cap.is_finite()):
        raise TaskConflict("Task generation budget cannot authorize the configured run.")
    epoch=_authorization_epoch(db,user_id,authenticated_epoch)
    versions = _owned_scope(db, user_id, scope["document_ids"])
    task_id=str(uuid.uuid5(_TASK_NAMESPACE,user_id+":"+str(request.idempotency_key)))
    # The primary key provides atomic idempotency across concurrent requests.
    # Only the redacted question and validated document scope are persisted.
    db.execute(pg_insert(AgentRun).values(
        id=task_id,trace_id=str(uuid.uuid4()),user_id=user_id,
        question_redacted=question,status="queued",guardrail_status="passed",
        cost_usd=Decimal("0"),cost_basis="task_control_only",
        metadata_json={"kind":_KIND,"request":scope,"queries":[],
                       "authorization_epoch":epoch,"document_versions":versions,
                       "generation_ledger":{"ceiling_usd":str(cap),"reserved_usd":"0"},
                       "research_stages":[{"id":"research","depends_on":[],"status":"ready"}]
                       + ([{"id":"evidence_recovery","depends_on":["research"],"status":"blocked"}]
                          if request.max_research_stages==2 else []),
                       "execution_profile":_execution_profile()},
        created_at=utc_now_naive(),
    ).on_conflict_do_nothing(index_elements=[AgentRun.id]))
    task=_load(db,user_id,task_id,lock=True)
    if task.question_redacted!=question or task.metadata_json["request"]!=scope:
        db.rollback()
        raise TaskConflict("Idempotency key is already bound to a different task.")
    db.commit()
    return task


def create_worker_grant(*, db: Session, user_id: str, task_id: str,
                        authenticated_epoch: int, duration_seconds: int) -> tuple[str, datetime]:
    if not worker_grants_enabled():
        raise AgentBudgetUnavailable("Task worker grants are unavailable.")
    _require_access(user_id)
    epoch=_authorization_epoch(db,user_id,authenticated_epoch)
    task=_load(db,user_id,task_id,lock=True)
    _require_execution_settings()
    if task.status in _TERMINAL or not _authorization_valid(task,epoch):
        raise TaskConflict("Task cannot authorize a new worker.")
    if type(duration_seconds) is not int or not 60 <= duration_seconds <= 21600:
        raise TaskConflict("Invalid worker grant duration.")
    now=datetime.now(timezone.utc).timestamp()
    task_end=int((task.created_at+timedelta(seconds=task.metadata_json["request"]["execution_window_seconds"]))
                 .replace(tzinfo=timezone.utc).timestamp())
    expires=min(int(now)+duration_seconds,task_end)
    if expires-now < settings.AGENT_RUN_DEADLINE_SECONDS:
        raise TaskConflict("Insufficient task grant lifetime.")
    _check_scope(db, user_id, task, task.metadata_json["request"]["document_ids"])
    grant_id=str(uuid.uuid4())
    token=issue_grant(user_id=user_id,epoch=epoch,task_id=task_id,grant_id=grant_id,expires_at=expires)
    task.metadata_json={**task.metadata_json,"worker_grant":{"id":grant_id,"expires_at":expires}}
    db.commit()
    return token,datetime.fromtimestamp(expires,timezone.utc)


def revoke_worker_grant(*, db: Session, user_id: str, task_id: str,
                        authenticated_epoch: int) -> AgentRun:
    _require_access(user_id)
    _authorization_epoch(db,user_id,authenticated_epoch)
    task=_load(db,user_id,task_id,lock=True)
    task.metadata_json={**task.metadata_json,"worker_grant":None}
    db.commit()
    return task


def _check_worker_grant(task: AgentRun, grant: tuple[str,int], *, claim: bool=False) -> None:
    grant_id,expires=grant
    if (not worker_grants_enabled() or task.metadata_json.get("worker_grant")!={"id":grant_id,"expires_at":expires}
            or datetime.now(timezone.utc).timestamp() >= expires):
        raise TaskNotFound("Research task not found.")
    if claim:
        deadline=settings.AGENT_RUN_DEADLINE_SECONDS
        if deadline is None or datetime.now(timezone.utc).timestamp()+deadline>expires:
            raise TaskConflict("Worker grant has insufficient remaining lifetime.")


def worker_status(*, db: Session, user_id: str, task_id: str,
                  authenticated_epoch: int, worker_grant: tuple[str,int]) -> AgentRun:
    _require_access(user_id)
    _authorization_epoch(db,user_id,authenticated_epoch)
    task=_load(db,user_id,task_id,lock=True)
    _check_worker_grant(task,worker_grant)
    db.commit()
    return task


def get_task(*, db: Session, user_id: str, task_id: str) -> AgentRun:
    _require_access(user_id)
    return _load(db,user_id,task_id)


def cancel_task(*, db: Session, user_id: str, task_id: str) -> AgentRun:
    _require_access(user_id)
    task=_load(db,user_id,task_id,lock=True)
    if task.status in _TERMINAL:
        db.commit()
        return task
    if task.status in _RUNNING:
        if _reconcile(db,user_id,task):
            if task.status=="replanned":
                _finish(task,"cancelled","cancelled_before_recovery")
            db.commit()
            return task
        db.rollback()
        raise TaskConflict("Execution may still be in progress; cancellation cannot be guaranteed.")
    if task.status not in _READY:
        db.rollback()
        raise TaskConflict("Invalid task state.")
    _finish(task,"cancelled","cancelled_before_execution")
    db.commit()
    return task


def _check_active_claim(
    db: Session, user_id: str, task_id: str, child_id: str, status: str,
    epoch: int, scope: dict, grant: tuple[str, int] | None,
) -> None:
    """Fresh non-locking reads in the authenticated READ COMMITTED transaction."""
    _require_access(user_id)
    _require_execution_settings()
    if db.connection().get_isolation_level() != "READ COMMITTED":
        raise TaskConflict("Task revocation requires fresh statement snapshots.")
    user = db.scalar(select(User).where(User.id == user_id)
                     .execution_options(populate_existing=True))
    if (user is None or not user.is_active or user.auth_epoch != epoch
            or (settings.EMAIL_VERIFICATION_REQUIRED and user.email_verified_at is None)):
        raise TaskNotFound("Research task not found.")
    task = _load(db, user_id, task_id)
    meta = task.metadata_json
    if (task.status != status or meta.get("child_run_id") != child_id
            or meta.get("request") != scope or meta.get("execution_profile") != _execution_profile()
            or not _authorization_valid(task, epoch, starting=False)):
        raise TaskNotFound("Research task not found.")
    if grant is not None:
        _check_worker_grant(task, grant)
    _check_scope(db, user_id, task, scope["document_ids"])


def advance_task(*, db: Session, user_id: str, task_id: str, expected_status: str,
                 authenticated_epoch: int | None = None,
                 worker_grant: tuple[str,int] | None = None) -> AgentRun:
    _require_access(user_id)
    # Consistent lock order: user before task, including idempotent creation.
    current_epoch=_authorization_epoch(db,user_id,authenticated_epoch)
    task=_load(db,user_id,task_id,lock=True)
    if worker_grant is not None:
        _check_worker_grant(task,worker_grant)
    if task.status in _TERMINAL:
        db.commit()
        return task
    if task.status!=expected_status:
        # A retransmitted plan/execute request is a status read, never
        # permission to advance a second stage.
        db.commit()
        return task
    if task.status in _RUNNING:
        # A prior HTTP disconnect/crash can leave an ambiguous reservation or
        # provider attempt. Reconcile durable results only; never call again.
        _reconcile(db,user_id,task)
        db.commit()
        return task
    if task.status not in _READY:
        db.rollback()
        raise TaskConflict("Invalid task state.")
    _require_execution_settings()
    if worker_grant is not None:
        _check_worker_grant(task,worker_grant,claim=True)
    if not _authorization_valid(task,current_epoch):
        _finish(task,"failed","authorization_expired_or_revoked")
        db.commit()
        return task
    if task.metadata_json.get("execution_profile")!=_execution_profile():
        db.rollback()
        raise TaskConflict("Research execution settings changed; create a new task.")
    scope=dict(task.metadata_json["request"])
    question=validate_agent_input(task.question_redacted)
    _check_scope(db, user_id, task, scope["document_ids"])
    queries=build_research_plan(question,min(settings.AGENT_MAX_RETRIEVALS,settings.AGENT_MAX_STEPS-4))
    if task.status=="queued":
        task.status="planned"
        task.metadata_json={**task.metadata_json,"queries":list(queries)}
        db.commit()
        return task
    if list(queries)!=task.metadata_json["queries"]:
        db.rollback()
        raise TaskConflict("The research plan configuration changed; create a new task.")
    recovery=task.status=="replanned"
    stages=[dict(stage) for stage in task.metadata_json.get("research_stages",[])]
    index=1 if recovery else 0
    if recovery and (len(stages)!=2 or scope.get("max_research_stages")!=2
                     or stages[0].get("status")!="refused" or stages[1].get("status")!="ready"):
        raise TaskConflict("Invalid recovery dependency.")
    if stages and (index>=len(stages) or stages[index].get("status")!="ready"):
        raise TaskConflict("Invalid research stage.")
    child_id=str(uuid.uuid5(_TASK_NAMESPACE,task.id+(":recovery" if recovery else ":child")))
    # A permanent control-record debit precedes provider dispatch. No
    # automatic refund, including on failure/ambiguity or daily rollover.
    ledger=task.metadata_json.get("generation_ledger") or {}
    reserve=maximum_generation_reservation()
    try:
        cap=Decimal(ledger["ceiling_usd"])
        used=Decimal(ledger["reserved_usd"])
        valid=(cap.is_finite() and used.is_finite() and 0 <= used <= cap
               and used == reserve*index and reserve <= cap-used)
    except (KeyError, TypeError, ValueError, ArithmeticError):
        valid=False
    if not valid:
        _finish(task,"failed","task_generation_budget_unavailable")
        db.commit()
        return task
    task.status="recovery_running" if recovery else "running"
    claimed_status=task.status
    if stages:
        stages[index].update(status="claimed",child_run_id=child_id)
    task.metadata_json={**task.metadata_json,"child_run_id":child_id,
                        "research_stages":stages,
                        "generation_ledger":{"ceiling_usd":str(cap),"reserved_usd":str(used+reserve)},
                        "outcome":"execution_claimed"}
    # Commit the claim before dispatch. No row lock or control transaction is
    # held across provider work. A racing request can only reconcile.
    db.commit()
    def check_authority() -> None:
        _check_active_claim(db, user_id, task_id, child_id, claimed_status,
                            current_epoch, scope, worker_grant)

    try:
        run_research_agent(db=db,user_id=user_id,question=question,
            check_authority=check_authority,
            document_ids=tuple(scope["document_ids"]),chunk_roles=tuple(scope["chunk_roles"]),
            top_k=scope["top_k"],max_context_tokens=scope["max_context_tokens"],
            execution_run_id=child_id, execution_budget_ceiling=reserve,
            expanded_evidence=recovery)
    except Exception:
        db.rollback()
        # Child may already be durably committed (e.g. reload failure).
        task=_load(db,user_id,task_id,lock=True)
        if task.status==claimed_status and task.metadata_json.get("child_run_id")==child_id:
            if not _reconcile(db,user_id,task):
                _finish(task,"failed","execution_failed_no_automatic_retry")
        db.commit()
        return task
    task=_load(db,user_id,task_id,lock=True)
    if task.status==claimed_status and task.metadata_json.get("child_run_id")==child_id:
        if not _reconcile(db,user_id,task):
            db.rollback()
            raise TaskConflict("Child result is not durable; automatic replay is prohibited.")
    db.commit()
    return task


def drive_task(*, db: Session, user_id: str, task_id: str,
               authenticated_epoch: int) -> AgentRun:
    """Authenticated, bounded continuation; never a global background worker.

    Each stage uses the existing committed checkpoint and authorization gate.
    Repeated or racing requests cannot dispatch a second billable child.
    A running record is reconciled only; ambiguous provider calls are not replayed.
    """
    task=advance_task(db=db,user_id=user_id,task_id=task_id,
                      expected_status="queued",authenticated_epoch=authenticated_epoch)
    # Distinct states prevent a stale first-stage request claiming recovery.
    # At most two dispatches; no polling an ambiguous in-flight child.
    if task.status=="planned":
        task=advance_task(db=db,user_id=user_id,task_id=task_id,
                          expected_status="planned",authenticated_epoch=authenticated_epoch)
    if task.status in _RUNNING:
        task=advance_task(db=db,user_id=user_id,task_id=task_id,
                          expected_status=task.status,authenticated_epoch=authenticated_epoch)
    if task.status=="replanned":
        task=advance_task(db=db,user_id=user_id,task_id=task_id,
                          expected_status="replanned",authenticated_epoch=authenticated_epoch)
    return task
