from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.rag import RAGAnswerResponse

AgentChunkRole = Literal["content", "summary", "proposition"]


class AgentResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2_000)
    document_ids: list[str] = Field(default_factory=list, max_length=50)
    chunk_roles: list[AgentChunkRole] = Field(default_factory=lambda: ["content", "summary"], min_length=1)
    top_k: int = Field(default=8, ge=1, le=12)
    max_context_tokens: int = Field(default=2_400, ge=256, le=4_000)

    @field_validator("question")
    @classmethod
    def normalize_question(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Question cannot be empty")
        return cleaned

    @field_validator("document_ids")
    @classmethod
    def unique_document_ids(cls, values: list[str]) -> list[str]:
        cleaned = [value.strip() for value in values]
        if any(not value for value in cleaned) or len(cleaned) != len(set(cleaned)):
            raise ValueError("Document IDs must be non-empty and unique")
        return cleaned

    @field_validator("chunk_roles")
    @classmethod
    def unique_chunk_roles(cls, values: list[str]) -> list[str]:
        if len(values) != len(set(values)):
            raise ValueError("Chunk roles must be unique")
        return values


class AgentTraceStepResponse(BaseModel):
    id: str
    step_index: int
    step_type: str
    tool_name: str | None
    status: str
    input_summary: dict[str, Any]
    output_summary: dict[str, Any]
    latency_ms: int
    input_tokens: int
    output_tokens: int
    created_at: datetime


class AgentResearchResponse(RAGAnswerResponse):
    trace_id: str
    cost_usd: float
    cost_basis: str
    steps: list[AgentTraceStepResponse]


class AgentRunSummaryResponse(BaseModel):
    id: str
    trace_id: str
    question_redacted: str
    status: str
    provider_name: str | None
    model_name: str | None
    input_tokens: int
    output_tokens: int
    cost_usd: float
    cost_basis: str
    latency_ms: int
    created_at: datetime


class AgentRunDetailResponse(AgentRunSummaryResponse):
    answer_redacted: str | None
    steps: list[AgentTraceStepResponse]


class AgentDailyUsageResponse(BaseModel):
    usage_date: date
    request_count: int
    input_tokens: int
    output_tokens: int
    cost_usd: float


class AgentUsageDashboardResponse(BaseModel):
    daily_budget_usd: float
    daily_usage: list[AgentDailyUsageResponse]


class AgentTaskRequest(AgentResearchRequest):
    idempotency_key: UUID
    # Explicit, non-renewing lifetime for starting bounded stages; not a grant
    # to continue a provider call after cancellation or expiry.
    execution_window_seconds: int = Field(default=21600, ge=60, le=21600)
    # Optional explicit generation-only ceiling. Omission authorizes at most
    # the existing single bounded Harness reservation, not future stages.
    generation_budget_usd: Decimal | None = Field(default=None, ge=0, le=100, max_digits=11, decimal_places=8)
    max_research_stages: Literal[1, 2] = 1
    # Freeze an explicit document scope; no implicit future documents.
    document_ids: list[str] = Field(min_length=1, max_length=50)

    @field_validator("document_ids")
    @classmethod
    def bounded_scope_ids(cls, values: list[str]) -> list[str]:
        if any(len(value)>128 for value in values):
            raise ValueError("Invalid document scope")
        return values


class AgentTaskAdvanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_status: Literal["queued", "planned", "running", "replanned", "recovery_running"]


class AgentTaskResponse(BaseModel):
    id: str
    status: Literal["queued", "planned", "running", "replanned", "recovery_running", "completed", "refused", "failed", "cancelled"]
    question_redacted: str
    queries: list[str]
    document_scope_count: int
    child_run_id: str | None
    created_at: datetime
    completed_at: datetime | None
    outcome: str | None
    execution_may_be_in_progress: bool
    generation_budget_usd: Decimal | None = None
    generation_reserved_usd: Decimal | None = None
    research_stages: list[dict[str, Any]] = Field(default_factory=list)


class AgentTaskGrantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    duration_seconds: int = Field(default=3600, ge=60, le=21600)


class AgentTaskGrantResponse(BaseModel):
    grant: str
    expires_at: datetime


class AgentTaskWorkerStatus(BaseModel):
    id: str
    status: Literal["queued", "planned", "running", "replanned", "recovery_running", "completed", "refused", "failed", "cancelled"]
