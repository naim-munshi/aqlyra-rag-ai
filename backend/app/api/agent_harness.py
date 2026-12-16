"""Authenticated Knowledge research-agent endpoints and owner-only trace viewer."""
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.security import HTTPAuthorizationCredentials
from app.api.dependencies import bearer_scheme
from app.auth.security import InvalidTokenError
from app.auth.task_grant import decode_grant
from app.database.connection import bind_authenticated_tenant
from app.core.rate_limit import enforce_rate_limit
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.config.settings import settings
from app.core.rate_limit import limit_rag_request
from app.database.connection import get_db
from app.embeddings import EmbeddingError
from app.llms import LLMProviderRateLimitError, LLMProviderRequestError
from app.models.agent_trace import AgentRun, AgentStep
from app.models.user import User
from app.schemas.agent_harness import (
    AgentDailyUsageResponse, AgentResearchRequest, AgentResearchResponse,
    AgentRunDetailResponse, AgentRunSummaryResponse, AgentTraceStepResponse,
    AgentTaskGrantRequest, AgentTaskGrantResponse, AgentTaskWorkerStatus,
    AgentUsageDashboardResponse, AgentTaskRequest, AgentTaskResponse, AgentTaskAdvanceRequest,
)
from app.schemas.rag import RAGCitationResponse, RAGUsageResponse
from app.services.agent_harness_service import (
    AgentBudgetExceeded, AgentBudgetUnavailable, AgentInputRejected, AgentRunDeadlineExceeded,
    get_agent_run, list_agent_daily_usage, list_agent_runs, redact_pii, run_research_agent,
)

from app.services import agent_task_service as tasks

router = APIRouter(prefix="/agent-harness", tags=["Agent Harness"])
PRIVATE_HEADERS = {"Cache-Control": "private, no-store, max-age=0", "Vary": "Cookie"}


def _require_agent_access(user: User) -> None:
    if not settings.AGENT_HARNESS_ENABLED:
        raise HTTPException(status_code=503, detail="Knowledge research agent is disabled.")

    allowed_user_ids = {
        item.strip()
        for item in settings.AGENT_HARNESS_ALLOWED_USER_IDS.split(",")
        if item.strip()
    }
    if not allowed_user_ids or str(user.id) not in allowed_user_ids:
        raise HTTPException(
            status_code=403,
            detail="Knowledge research agent is not enabled for this account.",
        )


def _step_response(step: AgentStep) -> AgentTraceStepResponse:
    return AgentTraceStepResponse(
        id=step.id, step_index=step.step_index, step_type=step.step_type,
        tool_name=step.tool_name, status=step.status,
        input_summary=step.input_summary or {}, output_summary=step.output_summary or {},
        latency_ms=step.latency_ms, input_tokens=step.input_tokens,
        output_tokens=step.output_tokens, created_at=step.created_at,
    )


def _run_summary(run: AgentRun) -> AgentRunSummaryResponse:
    return AgentRunSummaryResponse(
        id=run.id, trace_id=run.trace_id,
        question_redacted=run.question_redacted, status=run.status,
        provider_name=run.provider_name, model_name=run.model_name,
        input_tokens=run.input_tokens, output_tokens=run.output_tokens,
        cost_usd=float(run.cost_usd), cost_basis=run.cost_basis,
        latency_ms=run.latency_ms, created_at=run.created_at,
    )


@router.post(
    "/research", response_model=AgentResearchResponse,
    dependencies=[Depends(limit_rag_request)],
)
def research(
    request: AgentResearchRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AgentResearchResponse:
    _require_agent_access(user)
    try:
        result = run_research_agent(
            db=db, user_id=str(user.id), question=request.question,
            document_ids=tuple(request.document_ids),
            chunk_roles=tuple(request.chunk_roles),
            top_k=request.top_k, max_context_tokens=request.max_context_tokens,
        )
    except AgentInputRejected as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AgentBudgetExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except AgentBudgetUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AgentRunDeadlineExceeded as exc:
        raise HTTPException(status_code=504, detail="Knowledge research ran out of time.", headers=PRIVATE_HEADERS) from exc
    except LLMProviderRateLimitError as exc:
        headers = dict(PRIVATE_HEADERS)
        if exc.retry_after_seconds is not None:
            headers["Retry-After"] = str(exc.retry_after_seconds)
        raise HTTPException(
            status_code=429,
            detail="AI provider rate limit reached. Try again after the cooldown.",
            headers=headers,
        ) from exc
    except (EmbeddingError, LLMProviderRequestError) as exc:
        raise HTTPException(status_code=503, detail="Knowledge research provider is unavailable.") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Knowledge research failed safely. No unverified answer was returned.") from exc

    answer = result.answer
    citations = [
        RAGCitationResponse(
            source_id=source.source_id, chunk_id=source.chunk_id,
            document_id=source.document_id, parent_chunk_id=source.parent_chunk_id,
            filename=source.original_filename, chunk_role=source.chunk_role,
            chunk_level=source.chunk_level, chunk_index=source.chunk_index,
            source_label=source.source_label, section_path=list(source.section_path),
            start_page=source.start_page, end_page=source.end_page,
            similarity_score=source.similarity_score, excerpt=redact_pii(source.content),
            was_truncated=source.was_truncated,
        )
        for source in answer.citations
    ]
    return AgentResearchResponse(
        question=answer.question, answer=result.answer_text,
        is_refusal=answer.is_refusal or not citations,
        provider_name=answer.provider_name, model_name=answer.model_name,
        response_id=answer.response_id, citations=citations,
        citation_count=len(citations), retrieved_count=answer.retrieved_count,
        context_source_count=answer.context_source_count,
        skipped_evidence_count=answer.skipped_evidence_count,
        evidence_was_truncated=answer.evidence_was_truncated,
        usage=RAGUsageResponse(
            input_tokens=answer.input_tokens, output_tokens=answer.output_tokens,
            total_tokens=answer.total_tokens, evidence_tokens=answer.evidence_tokens,
        ),
        trace_id=result.run.trace_id, cost_usd=float(result.cost_usd),
        cost_basis=result.cost_basis, steps=[_step_response(step) for step in result.steps],
    )


@router.get("/usage", response_model=AgentUsageDashboardResponse)
def usage_dashboard(
    response: Response,
    days: int = Query(default=14, ge=1, le=31),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AgentUsageDashboardResponse:
    _require_agent_access(user)
    response.headers.update(PRIVATE_HEADERS)
    rows = list_agent_daily_usage(db, user_id=str(user.id), days=days)
    return AgentUsageDashboardResponse(
        daily_budget_usd=settings.AGENT_DAILY_BUDGET_USD,
        daily_usage=[
            AgentDailyUsageResponse(
                usage_date=row.usage_date,
                request_count=row.request_count,
                input_tokens=row.input_tokens,
                output_tokens=row.output_tokens,
                cost_usd=float(row.cost_usd),
            )
            for row in rows
        ],
    )


@router.get("/runs", response_model=list[AgentRunSummaryResponse])
def runs(
    response: Response,
    limit: int = Query(default=20, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[AgentRunSummaryResponse]:
    _require_agent_access(user)
    response.headers.update(PRIVATE_HEADERS)
    return [_run_summary(run) for run in list_agent_runs(db, user_id=str(user.id), limit=limit)]


@router.get("/runs/{run_id}", response_model=AgentRunDetailResponse)
def run_detail(
    run_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AgentRunDetailResponse:
    _require_agent_access(user)
    response.headers.update(PRIVATE_HEADERS)
    run = get_agent_run(db, user_id=str(user.id), run_id=run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Agent trace not found.")
    return AgentRunDetailResponse(
        **_run_summary(run).model_dump(),
        answer_redacted=run.answer_redacted,
        steps=[_step_response(step) for step in run.steps],
    )


def _require_task_access(user: User) -> None:
    _require_agent_access(user)
    if not tasks.task_access_enabled():
        raise HTTPException(status_code=503, detail="Durable research tasks are unavailable.",
                            headers=PRIVATE_HEADERS)


def _task_action(action, **kwargs) -> AgentTaskResponse:
    try:
        return tasks.task_response(action(**kwargs))
    except tasks.TaskNotFound as exc:
        kwargs["db"].rollback()
        raise HTTPException(status_code=404, detail="Research task not found.",
                            headers=PRIVATE_HEADERS) from exc
    except tasks.TaskConflict as exc:
        kwargs["db"].rollback()
        raise HTTPException(status_code=409, detail=str(exc), headers=PRIVATE_HEADERS) from exc
    except AgentInputRejected as exc:
        kwargs["db"].rollback()
        raise HTTPException(status_code=422, detail=str(exc), headers=PRIVATE_HEADERS) from exc
    except AgentBudgetUnavailable as exc:
        kwargs["db"].rollback()
        raise HTTPException(status_code=503, detail=str(exc), headers=PRIVATE_HEADERS) from exc


@router.post("/tasks", response_model=AgentTaskResponse, status_code=201,
             dependencies=[Depends(limit_rag_request)])
def create_task(request: AgentTaskRequest, response: Response,
                user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_task_access(user)
    response.headers.update(PRIVATE_HEADERS)
    return _task_action(tasks.create_task, db=db, user_id=str(user.id), request=request,
                        authenticated_epoch=user.auth_epoch)


@router.get("/tasks/{task_id}", response_model=AgentTaskResponse)
def read_task(task_id: str, response: Response,
              user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_task_access(user)
    response.headers.update(PRIVATE_HEADERS)
    return _task_action(tasks.get_task, db=db, user_id=str(user.id), task_id=task_id)


@router.post("/tasks/{task_id}/advance", response_model=AgentTaskResponse,
             dependencies=[Depends(limit_rag_request)])
def advance_task(task_id: str, request: AgentTaskAdvanceRequest, response: Response,
                 user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_task_access(user)
    response.headers.update(PRIVATE_HEADERS)
    return _task_action(tasks.advance_task, db=db, user_id=str(user.id), task_id=task_id,
                        expected_status=request.expected_status, authenticated_epoch=user.auth_epoch)


@router.post("/tasks/{task_id}/run", response_model=AgentTaskResponse,
             dependencies=[Depends(limit_rag_request)])
def drive_task(task_id: str, response: Response,
               user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_task_access(user)
    response.headers.update(PRIVATE_HEADERS)
    return _task_action(tasks.drive_task,db=db,user_id=str(user.id),task_id=task_id,
                        authenticated_epoch=user.auth_epoch)


@router.post("/tasks/{task_id}/cancel", response_model=AgentTaskResponse,
             dependencies=[Depends(limit_rag_request)])
def cancel_task(task_id: str, response: Response,
                user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_task_access(user)
    response.headers.update(PRIVATE_HEADERS)
    return _task_action(tasks.cancel_task, db=db, user_id=str(user.id), task_id=task_id)


@router.post("/tasks/{task_id}/worker-grant", response_model=AgentTaskGrantResponse,
             dependencies=[Depends(limit_rag_request)])
def grant_worker(task_id: str, request: AgentTaskGrantRequest, response: Response,
                 user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_task_access(user)
    response.headers.update(PRIVATE_HEADERS)
    try:
        token,expires=tasks.create_worker_grant(db=db,user_id=str(user.id),task_id=task_id,
            authenticated_epoch=user.auth_epoch,duration_seconds=request.duration_seconds)
    except tasks.TaskNotFound as exc:
        db.rollback()
        raise HTTPException(status_code=404,detail="Research task not found.",headers=PRIVATE_HEADERS) from exc
    except tasks.TaskConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409,detail=str(exc),headers=PRIVATE_HEADERS) from exc
    except AgentBudgetUnavailable as exc:
        db.rollback()
        raise HTTPException(status_code=503,detail=str(exc),headers=PRIVATE_HEADERS) from exc
    return AgentTaskGrantResponse(grant=token,expires_at=expires)


@router.delete("/tasks/{task_id}/worker-grant", response_model=AgentTaskResponse,
               dependencies=[Depends(limit_rag_request)])
def revoke_worker(task_id: str, response: Response,
                  user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_task_access(user)
    response.headers.update(PRIVATE_HEADERS)
    return _task_action(tasks.revoke_worker_grant,db=db,user_id=str(user.id),task_id=task_id,
                        authenticated_epoch=user.auth_epoch)


def _worker_claims(task_id: str, credentials: HTTPAuthorizationCredentials | None, db: Session):
    if not tasks.worker_grants_enabled():
        raise HTTPException(status_code=503,detail="Task worker grants are unavailable.",headers=PRIVATE_HEADERS)
    try:
        if credentials is None or credentials.scheme.lower()!="bearer":
            raise InvalidTokenError("Worker grant required.")
        user_id,epoch,grant_id,expires=decode_grant(credentials.credentials,task_id)
    except InvalidTokenError as exc:
        raise HTTPException(status_code=401,detail="Invalid task continuation grant.",headers=PRIVATE_HEADERS) from exc
    # Same per-user RAG bucket; ordinary access-token rate-limit dependency
    # does not recognize this separate credential type.
    enforce_rate_limit(bucket="rag-user",identity=f"user:{user_id}",
                       limit=settings.RATE_LIMIT_RAG_USER_LIMIT,
                       window_seconds=settings.RATE_LIMIT_RAG_USER_WINDOW_SECONDS)
    # Bind only a cryptographically verified subject, never the task ID.
    bind_authenticated_tenant(db,user_id)
    return {"db":db,"user_id":user_id,"task_id":task_id,
            "authenticated_epoch":epoch,"worker_grant":(grant_id,expires)}


@router.get("/tasks/{task_id}/worker", response_model=AgentTaskWorkerStatus)
def worker_read(task_id: str, response: Response,
                credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
                db: Session = Depends(get_db)):
    response.headers.update(PRIVATE_HEADERS)
    result=_task_action(tasks.worker_status,**_worker_claims(task_id,credentials,db))
    return AgentTaskWorkerStatus(id=result.id,status=result.status)


@router.post("/tasks/{task_id}/worker/advance", response_model=AgentTaskWorkerStatus)
def worker_advance(task_id: str, request: AgentTaskAdvanceRequest, response: Response,
                   credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
                   db: Session = Depends(get_db)):
    response.headers.update(PRIVATE_HEADERS)
    result=_task_action(tasks.advance_task,expected_status=request.expected_status,
                        **_worker_claims(task_id,credentials,db))
    return AgentTaskWorkerStatus(id=result.id,status=result.status)
