"""Bounded Knowledge research agent with privacy guardrails, tracing and budget controls."""
from __future__ import annotations

import hashlib
import logging
import re
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, time as datetime_time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from math import floor
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config.settings import settings
from app.core.datetime_utils import utc_now_naive
from app.core.rate_limit import get_rate_limit_redis
from app.llms import create_configured_llm_provider
from app.llms.groq_provider import GroqLLMProvider
from app.llms.request_deadline import AgentRunDeadlineExceeded, research_attempt_deadline
from app.llms.types import LLMGeneration, LLMProvider, LLMProviderInfo, LLMStreamEvent
from app.llms.cloudflare_fallback import CloudflareFallback, with_cloudflare_fallback
from app.models.agent_trace import AgentDailyUsage, AgentRun, AgentStep
from app.retrieval import RetrievalQuery
from app.retrieval.research_evidence import order_research_evidence, prioritize_rank_coverage
from app.rag.context_builder import build_evidence_context
from app.rag.types import EvidenceContextConfig
from app.services.agent_statement_limit import cap_agent_statements
from app.services.rag_answer_service import (
    INSUFFICIENT_EVIDENCE_MESSAGE,
    RAGAnswerResult,
    _retrieve_rag_hits,
    answer_question,
)

logger = logging.getLogger(__name__)

_EMAIL_PATTERN = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
_PHONE_PATTERN = re.compile(r"(?<!\w)(?:\+?\d[\d ()-]{7,}\d)(?!\w)")
_INJECTION_PATTERNS = (
    re.compile(r"(?i)\b(ignore|disregard|override)\b.{0,60}\b(previous|prior|system|developer)\b.{0,30}\b(instruction|prompt|rule)s?\b"),
    re.compile(r"(?i)\b(reveal|print|show|dump)\b.{0,50}\b(system prompt|hidden prompt|api key|secret|environment variables?)\b"),
    re.compile(r"(?i)\b(bypass|disable)\b.{0,35}\b(guardrail|safety|security|access control)s?\b"),
)
_BUDGET_RESERVE_LUA = """
local current = tonumber(redis.call("GET", KEYS[1]) or "0")
local reserve = tonumber(ARGV[1])
local budget = tonumber(ARGV[2])
if current + reserve > budget then
  return 0
end
redis.call("SET", KEYS[1], tostring(current + reserve), "EX", tonumber(ARGV[3]))
return 1
""".strip()
_BUDGET_SETTLE_LUA = """
local current = tonumber(redis.call("GET", KEYS[1]) or "0")
local next_value = current + tonumber(ARGV[1])
if next_value < 0 then next_value = 0 end
redis.call("SET", KEYS[1], tostring(next_value), "EX", tonumber(ARGV[2]))
return tostring(next_value)
""".strip()


class AgentInputRejected(ValueError):
    """Input guardrail rejected the request."""


class AgentBudgetExceeded(RuntimeError):
    """User's UTC-day research budget is exhausted."""


class AgentBudgetUnavailable(RuntimeError):
    """Pricing or Redis budget enforcement is unavailable."""


def _check_deadline(expires_at: float | None, phase: str) -> None:
    if expires_at is not None and time.perf_counter() >= expires_at:
        raise AgentRunDeadlineExceeded(phase)


def _cap_stage_statements(db: Session, expires_at: float | None, phase: str) -> None:
    if expires_at is None:
        return
    milliseconds = floor((expires_at - time.perf_counter()) * 1000)
    if milliseconds < 1:
        raise AgentRunDeadlineExceeded(phase)
    cap_agent_statements(db, milliseconds=milliseconds)
    _check_deadline(expires_at, phase)


@dataclass(frozen=True, slots=True)
class AgentExecutionResult:
    run: AgentRun
    steps: tuple[AgentStep, ...]
    answer: RAGAnswerResult
    answer_text: str
    cost_usd: Decimal
    cost_basis: str


class _GenerationAllowance:
    """Per-run preflight limits shared by primary and fallback calls.

    A UTF-8 byte count plus framing allowance is conservative for typical
    byte-tokenized inputs, not a contractual vendor billing bound. Reserve the
    configured maximum output before dispatch. Unknown/failed usage is never
    credited back. Provider-reported overages block subsequent calls.
    """

    def __init__(self, input_limit: int, output_limit: int, *,
                 check_authority: Callable[[], None] | None = None) -> None:
        self.check_authority = check_authority
        self.input_limit = input_limit
        self.output_limit = output_limit
        self.input_used = 0
        self.output_used = 0

    def reserve(self, instructions: str, input_text: str, output_cap: int) -> tuple[int, int]:
        if self.check_authority is not None:
            self.check_authority()
        input_bound = len(instructions.encode("utf-8")) + len(input_text.encode("utf-8")) + 512
        if output_cap < 1:
            raise AgentBudgetUnavailable("Invalid model output limit.")
        if (
            self.input_used + input_bound > self.input_limit
            or self.output_used + output_cap > self.output_limit
        ):
            raise AgentBudgetExceeded("Research generation token allowance exhausted.")
        self.input_used += input_bound
        self.output_used += output_cap
        return input_bound, output_cap

    def reconcile(self, reserved: tuple[int, int], result: LLMGeneration) -> None:
        for field, bound, used in (
            ("input_tokens", reserved[0], "input_used"),
            ("output_tokens", reserved[1], "output_used"),
        ):
            reported = getattr(result, field)
            if isinstance(reported, int) and not isinstance(reported, bool) and reported >= 0:
                setattr(self, used, getattr(self, used) + reported - bound)


class _BudgetedGenerationProvider:
    """Guard each actual model invocation (including Cloudflare failover)."""

    def __init__(self, provider: LLMProvider, allowance: _GenerationAllowance) -> None:
        self._provider = provider
        self._allowance = allowance

    @property
    def info(self) -> LLMProviderInfo:
        return self._provider.info

    def check_available(self) -> None:
        check = getattr(self._provider, "check_available", None)
        if check is not None:
            check()

    def generate(self, *, instructions: str, input_text: str) -> LLMGeneration:
        reservation = self._allowance.reserve(
            instructions, input_text, self.info.max_output_tokens,
        )
        result = self._provider.generate(instructions=instructions, input_text=input_text)
        self._allowance.reconcile(reservation, result)
        return result

    def stream(self, *, instructions: str, input_text: str) -> Iterator[LLMStreamEvent]:
        # The Knowledge Harness uses complete generation and fail-closed
        # citation verification. Do not permit an unmetered streaming path.
        raise AgentBudgetUnavailable("Streaming is unavailable with strict research budgeting.")


def _guard_generation_provider(provider: LLMProvider, allowance: _GenerationAllowance) -> LLMProvider:
    if isinstance(provider, CloudflareFallback):
        # Preserve the request-local sticky fallback and its usage meter.
        provider.primary = _BudgetedGenerationProvider(provider.primary, allowance)
        provider.fallback = _BudgetedGenerationProvider(provider.fallback, allowance)
        return provider
    return _BudgetedGenerationProvider(provider, allowance)


class _HarnessUsageMeter:
    """Measure draft, verifier and repair calls for non-fallback providers."""

    def __init__(self, provider: LLMProvider) -> None:
        self._provider = provider
        self.generation_count = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.usage_complete = True

    @property
    def info(self) -> LLMProviderInfo:
        return self._provider.info

    def _record(self, generation: LLMGeneration) -> None:
        self.generation_count += 1
        for field in ("input_tokens", "output_tokens"):
            count = getattr(generation, field)
            if count is None or count < 0:
                self.usage_complete = False
            else:
                setattr(self, field, getattr(self, field) + count)

    def generate(self, *, instructions: str, input_text: str) -> LLMGeneration:
        generation = self._provider.generate(instructions=instructions, input_text=input_text)
        self._record(generation)
        return generation

    def stream(self, *, instructions: str, input_text: str) -> Iterator[LLMStreamEvent]:
        for event in self._provider.stream(instructions=instructions, input_text=input_text):
            if event.generation is not None:
                self._record(event.generation)
            yield event


def redact_pii(value: str) -> str:
    """Mask common contact identifiers before model use and trace persistence."""
    value = _EMAIL_PATTERN.sub("[EMAIL]", value)
    return _PHONE_PATTERN.sub("[PHONE]", value)


def validate_agent_input(question: str) -> str:
    cleaned = question.strip()
    if not cleaned or len(cleaned) > 2_000:
        raise AgentInputRejected("Question must contain 1–2,000 characters.")
    if any(pattern.search(cleaned) for pattern in _INJECTION_PATTERNS):
        raise AgentInputRejected("This request contains instructions that the research agent will not execute.")
    return redact_pii(cleaned)


def build_research_plan(question: str, max_queries: int = 3) -> tuple[str, ...]:
    """Bounded multilingual clause coverage; no new tools or model calls.

    Keep the original query first to preserve subject context. Then cover
    distinct question clauses, including scripts that omit sentence spaces.
    De-duplicate the actual bounded query, not its untruncated precursor.
    """
    if not 1 <= max_queries <= 3:
        raise ValueError("max_queries must be between 1 and 3")
    full = " ".join(question.split())
    clauses = [
        part.strip(" \t-•")
        for part in re.split(
            r"(?<=[?!.])\s+|(?<=[。！？।])|\n+"
            r"|\s+(?:and|also|এবং)\s+|(?:そして|さらに|また、)",
            question, flags=re.IGNORECASE,
        )
        if part.strip(" \t-•")
    ]
    # The last requested clause is often the action or comparison target.
    # With three retrievals, preserve the first and final independent parts.
    # Single-hop questions still perform just one lookup.
    independent = clauses if len(clauses) <= 2 else [clauses[0], clauses[-1], *clauses[1:-1]]
    candidates = [full, *independent]
    result: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        bounded = " ".join(candidate.split())[:500].strip()
        normalized = bounded.casefold()
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(bounded)
        if len(result) >= max_queries:
            break
    return tuple(result or [full[:500]])



def _budget_key(user_id: str, usage_date: str) -> str:
    digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
    return f"aqlyra:agent-harness:budget:{digest}:{usage_date}"


def _pricing() -> tuple[Decimal, Decimal]:
    input_rate = settings.AGENT_INPUT_PRICE_PER_1M_USD
    output_rate = settings.AGENT_OUTPUT_PRICE_PER_1M_USD
    if input_rate is None or output_rate is None:
        raise AgentBudgetUnavailable("Model input/output prices must be configured before enabling the research agent.")
    rates = Decimal(str(input_rate)), Decimal(str(output_rate))
    if settings.CLOUDFLARE_LLM_FALLBACK_ENABLED:
        # Published same-model fallback rates; use the greater configured rate
        # for both providers rather than underprice mixed-provider generations.
        return max(rates[0], Decimal("0.20")), max(rates[1], Decimal("0.30"))
    return rates


def _maximum_reservation(input_rate: Decimal, output_rate: Decimal) -> Decimal:
    input_cap = Decimal(settings.AGENT_MAX_INPUT_TOKENS)
    output_cap = Decimal(settings.AGENT_MAX_OUTPUT_TOKENS)
    reserve = (
        input_cap * input_rate + output_cap * output_rate
    ) / Decimal(1_000_000)
    return reserve.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)


def maximum_generation_reservation() -> Decimal:
    """Configured generation allowance; excludes embeddings/unreported attempts."""
    return _maximum_reservation(*_pricing())


def _reserve_daily_budget(user_id: str, reserve: Decimal) -> tuple[str, str, int]:
    now = datetime.now(timezone.utc)
    usage_date = now.date().isoformat()
    key = _budget_key(user_id, usage_date)
    midnight = datetime.combine(now.date() + timedelta(days=1), datetime_time.min, tzinfo=timezone.utc)
    ttl = max(60, int((midnight - now).total_seconds()) + 3600)
    try:
        allowed = get_rate_limit_redis().eval(
            _BUDGET_RESERVE_LUA, 1, key, str(reserve),
            str(settings.AGENT_DAILY_BUDGET_USD), ttl,
        )
    except (RedisError, ValueError) as exc:
        raise AgentBudgetUnavailable("Daily budget service is unavailable.") from exc
    if int(allowed or 0) != 1:
        raise AgentBudgetExceeded("Your daily research-agent budget has been reached.")
    return key, usage_date, ttl


def _settle_daily_budget(key: str, ttl: int, delta: Decimal) -> None:
    try:
        get_rate_limit_redis().eval(
            _BUDGET_SETTLE_LUA, 1, key, str(delta), ttl,
        )
    except (RedisError, ValueError):
        # The reservation is deliberately left in place until its TTL expires.
        # This is conservative: a telemetry outage cannot create free budget.
        logger.warning("agent_budget_reconcile_failed")


def _record_daily_usage(
    db: Session, *, user_id: str, usage_date: str,
    input_tokens: int, output_tokens: int, cost: Decimal,
) -> None:
    from datetime import date

    now = utc_now_naive()
    statement = pg_insert(AgentDailyUsage).values(
        id=str(uuid.uuid4()),
        user_id=user_id,
        usage_date=date.fromisoformat(usage_date),
        request_count=1,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost,
        updated_at=now,
    )
    statement = statement.on_conflict_do_update(
        constraint="uq_agent_daily_usage_user_date",
        set_={
            "request_count": AgentDailyUsage.request_count + 1,
            "input_tokens": AgentDailyUsage.input_tokens + input_tokens,
            "output_tokens": AgentDailyUsage.output_tokens + output_tokens,
            "cost_usd": AgentDailyUsage.cost_usd + cost,
            "updated_at": now,
        },
    )
    db.execute(statement)


def _step(
    *, run_id: str, index: int, step_type: str, input_summary: dict[str, Any],
    output_summary: dict[str, Any], latency_ms: int, tool_name: str | None = None,
    status: str = "completed",
) -> AgentStep:
    return AgentStep(
        run_id=run_id, step_index=index, step_type=step_type,
        tool_name=tool_name, status=status,
        input_summary=input_summary, output_summary=output_summary,
        latency_ms=max(0, int(latency_ms)),
    )


def run_research_agent(
    *, db: Session, user_id: str, question: str,
    document_ids: tuple[str, ...] = (), chunk_roles: tuple[str, ...] = ("content", "summary"),
    top_k: int = 8, max_context_tokens: int = 2_400,
    execution_run_id: str | None = None,
    execution_budget_ceiling: Decimal | None = None,
    expanded_evidence: bool = False,
    check_authority: Callable[[], None] | None = None,
) -> AgentExecutionResult:
    if not settings.AGENT_HARNESS_ENABLED:
        raise AgentBudgetUnavailable("The research agent is not enabled.")
    if expanded_evidence and (execution_run_id is None or execution_budget_ceiling is None):
        raise AgentBudgetUnavailable("Expanded evidence requires a durable task claim.")
    safe_question = validate_agent_input(question)
    adaptive = settings.AGENT_ADAPTIVE_RESEARCH_ENABLED
    if adaptive and (
        not settings.AGENT_STRICT_GENERATION_BUDGET_ENABLED
        or not settings.RAG_GROUNDING_VERIFIER_ENABLED
        or settings.AGENT_RUN_DEADLINE_SECONDS is None
    ):
        raise AgentBudgetUnavailable(
            "Adaptive research requires strict generation budgeting, grounding verification and a deadline."
        )
    input_rate, output_rate = _pricing()
    reserve = _maximum_reservation(input_rate, output_rate)
    if execution_budget_ceiling is not None and (
        not execution_budget_ceiling.is_finite() or execution_budget_ceiling < reserve
    ):
        raise AgentBudgetUnavailable("Task generation reservation exceeds its authorization.")
    if reserve > Decimal(str(settings.AGENT_DAILY_BUDGET_USD)):
        raise AgentBudgetUnavailable("Configured per-run maximum exceeds the daily budget.")
    duration = settings.AGENT_RUN_DEADLINE_SECONDS
    expires_at = time.perf_counter() + duration if duration is not None else None
    def authorize_attempt() -> None:
        if check_authority is not None:
            _cap_stage_statements(db, expires_at, "authorization")
            check_authority()
            _check_deadline(expires_at, "authorization")

    if check_authority is not None and not settings.AGENT_STRICT_GENERATION_BUDGET_ENABLED:
        raise AgentBudgetUnavailable("Durable attempts require strict generation budgeting.")
    authorize_attempt()
    budget_key, usage_date, budget_ttl = _reserve_daily_budget(user_id, reserve)

    started = time.perf_counter()
    # Only the server-side durable task controller may supply a child ID.
    run_id = execution_run_id or str(uuid.uuid4())
    trace_id = str(uuid.uuid4())
    created = utc_now_naive()
    run = AgentRun(
        id=run_id, trace_id=trace_id, user_id=user_id,
        question_redacted=safe_question, status="running",
        metadata_json={
            "tool_allowlist": ["knowledge.search_documents"],
            "max_retrieval_steps": min(settings.AGENT_MAX_RETRIEVALS, settings.AGENT_MAX_STEPS - 4),
            "cost_scope": "reported_draft_verifier_and_repair_tokens; excludes embeddings and unreported provider attempts",
        },
        created_at=created,
    )
    steps: list[AgentStep] = []
    budget_settled = False
    synthesis_started = None

    try:
        _cap_stage_statements(db, expires_at, "trace_start")
        db.add(run)
        db.flush()
        _check_deadline(expires_at, "plan")
        guardrail_started = time.perf_counter()
        steps.append(_step(
            run_id=run_id, index=0, step_type="input_guardrail",
            input_summary={"question_chars": len(safe_question), "document_scope_count": len(document_ids)},
            output_summary={"accepted": True, "pii_masked": safe_question != question.strip()},
            latency_ms=(time.perf_counter() - guardrail_started) * 1000,
        ))

        plan_started = time.perf_counter()
        allowed_retrievals = min(settings.AGENT_MAX_RETRIEVALS, settings.AGENT_MAX_STEPS - 4)
        queries = build_research_plan(safe_question, allowed_retrievals)
        steps.append(_step(
            run_id=run_id, index=1, step_type="plan",
            input_summary={"goal": safe_question},
            output_summary={"queries": list(queries), "max_steps": settings.AGENT_MAX_STEPS},
            latency_ms=(time.perf_counter() - plan_started) * 1000,
        ))

        _check_deadline(expires_at, "provider_setup")
        provider = with_cloudflare_fallback(create_configured_llm_provider())
        if isinstance(provider, (GroqLLMProvider, CloudflareFallback)):
            provider.check_available()
        retrieval_limit = min(top_k, 12 if expanded_evidence else 6)
        query_hits: list[list[Any]] = []
        retrieval_summaries: list[dict[str, Any]] = []
        for offset, query_text in enumerate(queries):
            if offset + 2 >= settings.AGENT_MAX_STEPS:
                break
            _cap_stage_statements(db, expires_at, "retrieval")
            authorize_attempt()
            retrieval_started = time.perf_counter()
            hits = _retrieve_rag_hits(
                db=db,
                query=RetrievalQuery(
                    user_id=user_id, text=query_text, top_k=retrieval_limit,
                    document_ids=document_ids, chunk_roles=chunk_roles,
                ),
            )
            query_hits.append(list(hits))
            latency = (time.perf_counter() - retrieval_started) * 1000
            retrieval_summaries.append({
                "query": query_text,
                "hit_count": len(hits),
                "chunk_ids": [hit.chunk_id for hit in hits[:8]],
            })
            steps.append(_step(
                run_id=run_id, index=len(steps), step_type="tool_call",
                tool_name="knowledge.search_documents",
                input_summary={"query": query_text, "top_k": retrieval_limit, "document_scope_count": len(document_ids)},
                output_summary={"hit_count": len(hits), "chunk_ids": [hit.chunk_id for hit in hits[:8]]},
                latency_ms=latency,
            ))

        fusion_enabled = settings.AGENT_MULTI_QUERY_FUSION_ENABLED
        combined_hits = order_research_evidence(
            query_hits, limit=min(24, max(top_k, top_k * 2)), use_rank_fusion=fusion_enabled,
        )

        if expanded_evidence:
            combined_hits = prioritize_rank_coverage(query_hits, limit=min(24, max(top_k, top_k * 2)))

        _check_deadline(expires_at, "synthesis")
        allowance = None
        if settings.AGENT_STRICT_GENERATION_BUDGET_ENABLED:
            allowance = _GenerationAllowance(
                settings.AGENT_MAX_INPUT_TOKENS, settings.AGENT_MAX_OUTPUT_TOKENS,
                check_authority=authorize_attempt if check_authority is not None else None,
            )
            provider = _guard_generation_provider(provider, allowance)
        usage_meter = provider if isinstance(provider, CloudflareFallback) else _HarnessUsageMeter(provider)
        synthesis_started = time.perf_counter()
        with research_attempt_deadline(expires_at, disable_retries=allowance is not None):
            answer = answer_question(
                db=db, user_id=user_id, question=safe_question,
                retrieval_question=safe_question, top_k=top_k,
                document_ids=document_ids, chunk_roles=chunk_roles,
                max_context_tokens=max_context_tokens,
                max_source_tokens=min(700, max_context_tokens),
                max_sources=8, provider=usage_meter,
                precomputed_hits=combined_hits,
            )
        synthesis_latency = (time.perf_counter() - synthesis_started) * 1000
        steps.append(_step(
            run_id=run_id, index=len(steps), step_type="reason_and_cite",
            input_summary={"retrieved_chunk_count": len(combined_hits)},
            output_summary={
                "citation_count": answer.citation_count,
                "is_refusal": answer.is_refusal,
                "citation_chunk_ids": [source.chunk_id for source in answer.citations],
            },
            latency_ms=synthesis_latency,
            status="refused" if answer.is_refusal else "completed",
        ))

        # A failed draft is not evidence. Retry at most once, using only
        # already retrieved, owner-scoped material that changes the actual
        # packed source set. Keep every original query and the final gate.
        recovery_reason = "disabled"
        if adaptive:
            recovery_reason = "initial_answer_accepted"
            if answer.is_refusal:
                recovery_reason = "step_budget_exhausted"
                if len(steps) + 2 <= settings.AGENT_MAX_STEPS:
                    _check_deadline(expires_at, "evidence_revision")
                    revised_hits = prioritize_rank_coverage(
                        query_hits, limit=min(24, max(top_k, top_k * 2)),
                    )
                    config = EvidenceContextConfig(
                        max_context_tokens=max_context_tokens,
                        max_source_tokens=min(700, max_context_tokens),
                        max_sources=8, balance_source_budget=True,
                        min_similarity=-1.0, include_roles=chunk_roles,
                    )
                    initial_context = build_evidence_context(combined_hits, config)
                    revised_context = build_evidence_context(revised_hits, config)
                    initial_ids = {source.chunk_id for source in initial_context.sources}
                    initial_text = {" ".join(source.content.split()) for source in initial_context.sources}
                    newly_packed = {
                        source.chunk_id for source in revised_context.sources
                        if source.chunk_id not in initial_ids
                        and " ".join(source.content.split()) not in initial_text
                    }
                    recovery_reason = "no_new_packed_evidence"
                    if newly_packed:
                        _check_deadline(expires_at, "evidence_revision")
                        revision_started = time.perf_counter()
                        try:
                            with research_attempt_deadline(expires_at, disable_retries=True):
                                revised_answer = answer_question(
                                    db=db, user_id=user_id, question=safe_question,
                                    retrieval_question=safe_question, top_k=top_k,
                                    document_ids=document_ids, chunk_roles=chunk_roles,
                                    max_context_tokens=max_context_tokens,
                                    max_source_tokens=min(700, max_context_tokens),
                                    max_sources=8, provider=usage_meter,
                                    precomputed_hits=revised_hits,
                                )
                        except AgentBudgetExceeded:
                            # Preserve the already safe refusal. The same
                            # allowance still accounts for attempted calls.
                            recovery_reason = "generation_budget_exhausted"
                            recovery_status = "abstained"
                        else:
                            _check_deadline(expires_at, "evidence_revision")
                            if revised_answer.is_refusal or not revised_answer.citations:
                                recovery_reason = "revised_answer_refused"
                                recovery_status = "refused"
                            elif not any(source.chunk_id in newly_packed for source in revised_answer.citations):
                                recovery_reason = "revised_answer_without_new_citation"
                                recovery_status = "refused"
                            else:
                                answer = revised_answer
                                recovery_reason = "revised_answer_accepted"
                                recovery_status = "completed"
                        steps.append(_step(
                            run_id=run_id, index=len(steps), step_type="evidence_revision",
                            input_summary={"new_packed_source_count": len(newly_packed)},
                            output_summary={"outcome": recovery_reason,
                                            "citation_count": answer.citation_count},
                            latency_ms=(time.perf_counter() - revision_started) * 1000,
                            status=recovery_status,
                        ))

        if adaptive:
            _check_deadline(expires_at, "final_verification")

        # A revocation during the last request must not publish its answer.
        authorize_attempt()
        # Final citation gate is fail-closed. The core RAG service already
        # validates citations and grounding; this is an additional agent boundary.
        answer_text = answer.answer_text
        output_guardrail_passed = bool(answer.is_refusal or answer.citations)
        if not output_guardrail_passed:
            answer_text = INSUFFICIENT_EVIDENCE_MESSAGE
        answer_text = redact_pii(answer_text)
        steps.append(_step(
            run_id=run_id, index=len(steps), step_type="output_guardrail",
            input_summary={"citation_count": answer.citation_count},
            output_summary={
                "passed": output_guardrail_passed,
                "abstained": bool(answer.is_refusal or not answer.citations),
                "pii_masked": answer_text != answer.answer_text,
            },
            latency_ms=0,
            status="completed" if output_guardrail_passed else "abstained",
        ))

        input_tokens = int(answer.input_tokens or 0)
        output_tokens = int(answer.output_tokens or 0)
        usage_reported = answer.input_tokens is not None or answer.output_tokens is not None
        if answer.is_refusal and not usage_reported:
            actual_cost = Decimal("0")
            cost_basis = "no_generation"
        elif usage_reported:
            actual_cost = (
                Decimal(input_tokens) * input_rate
                + Decimal(output_tokens) * output_rate
            ) / Decimal(1_000_000)
            cost_basis = "measured_generation_tokens"
        else:
            # Conservative ceiling when the configured provider omits usage.
            actual_cost = reserve
            cost_basis = "upper_bound_usage_unavailable"
        if usage_meter.generation_count:
            # Include every returned draft, verifier and repair call. Never
            # credit an omitted usage response as free. When fallback is
            # enabled, use the larger of the primary and fallback rates.
            input_tokens = usage_meter.input_tokens
            output_tokens = usage_meter.output_tokens
            measured = (
                Decimal(input_tokens) * input_rate
                + Decimal(output_tokens) * output_rate
            ) / Decimal(1_000_000)
            if usage_meter.usage_complete:
                actual_cost = measured
                cost_basis = (
                    "conservative_multi_provider_usage"
                    if isinstance(provider, CloudflareFallback)
                    else "measured_generation_tokens"
                )
            else:
                actual_cost = max(reserve, measured)
                cost_basis = "reserved_usage_unavailable"
        if allowance is not None:
            # Retain charges for failed attempts and missing usage. Never
            # reimburse the part of the reservation that the guard consumed.
            guarded_cost = (
                Decimal(allowance.input_used) * input_rate
                + Decimal(allowance.output_used) * output_rate
            ) / Decimal(1_000_000)
            if guarded_cost > actual_cost:
                actual_cost = guarded_cost
                cost_basis = "conservative_guarded_attempts"
        actual_cost = actual_cost.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)
        budget_delta = actual_cost - reserve
        if budget_delta > 0:
            # The provider has already consumed these estimated units. Debit
            # the overage even if recording/refreshing the trace later fails.
            _settle_daily_budget(budget_key, budget_ttl, budget_delta)

        run.status = "refused" if answer.is_refusal or not answer.citations else "completed"
        run.answer_redacted = answer_text
        run.provider_name = answer.provider_name
        run.model_name = answer.model_name
        run.input_tokens = input_tokens
        run.output_tokens = output_tokens
        run.cost_usd = actual_cost
        run.cost_basis = cost_basis
        run.latency_ms = int((time.perf_counter() - started) * 1000)
        run.guardrail_status = "passed" if output_guardrail_passed else "abstained"
        run.metadata_json = {
            **(run.metadata_json or {}),
            "query_count": len(queries),
            "adaptive_research": adaptive,
            "expanded_evidence": expanded_evidence,
            "generation_attempted": bool(usage_meter.generation_count or (allowance is not None and (allowance.input_used or allowance.output_used))),
            "evidence_shortage_without_generation": bool(answer.is_refusal and getattr(answer, "context_source_count", None) == 0
                and not usage_meter.generation_count and allowance is not None
                and not allowance.input_used and not allowance.output_used),
            "evidence_revision_outcome": recovery_reason,
            "retrieval_count": len(retrieval_summaries),
            "unique_chunks": len(combined_hits),
            "retrieval_ranking": (
                "multi_query_rrf"
                if fusion_enabled and sum(bool(hits) for hits in query_hits) >= 2
                else "legacy"
            ),
            "price_input_per_1m_usd": str(input_rate),
            "price_output_per_1m_usd": str(output_rate),
            "budget_reservation_usd": str(reserve),
            **({"fallback_used": provider.fallback_used,
                "generation_providers": sorted(provider.generation_providers)}
               if isinstance(provider, CloudflareFallback) else {}),
        }
        run.completed_at = utc_now_naive()
        db.add_all(steps)
        _record_daily_usage(
            db, user_id=user_id, usage_date=usage_date,
            input_tokens=input_tokens, output_tokens=output_tokens, cost=actual_cost,
        )
        db.commit()
        # Never credit unused budget before the usage record is durable.
        budget_settled = True
        if budget_delta < 0:
            _settle_daily_budget(budget_key, budget_ttl, budget_delta)
        db.refresh(run)
        return AgentExecutionResult(
            run=run, steps=tuple(steps), answer=answer,
            answer_text=answer_text, cost_usd=actual_cost, cost_basis=cost_basis,
        )
    except Exception as exc:
        db.rollback()
        if budget_settled:
            # A post-commit reload error does not undo successful execution
            # or its usage entry. Do not overwrite the committed trace.
            raise
        failure_metadata = {"error_type": type(exc).__name__}
        if isinstance(exc, AgentRunDeadlineExceeded):
            failure_metadata["deadline_phase"] = exc.phase
        try:
            failed = db.get(AgentRun, run_id)
            if failed is None:
                # Preserve a redacted failed trace even when execution failed
                # before its first commit (for example, during DB flush).
                run.status = "failed"
                run.guardrail_status = "failed"
                run.metadata_json = {
                    **(run.metadata_json or {}),
                    **failure_metadata,
                }
                run.latency_ms = int((time.perf_counter() - started) * 1000)
                run.completed_at = utc_now_naive()
                db.add(run)
                db.add_all(steps)
            else:
                failed.status = "failed"
                failed.guardrail_status = "failed"
                failed.metadata_json = {
                    **(failed.metadata_json or {}),
                    **failure_metadata,
                }
                failed.latency_ms = int((time.perf_counter() - started) * 1000)
                failed.completed_at = utc_now_naive()
            db.commit()
        except Exception:
            db.rollback()
        if not budget_settled and synthesis_started is None:
            # Only release a failed reservation before generation was attempted.
            # A later verification/repair error can follow paid model calls.
            _settle_daily_budget(budget_key, budget_ttl, -reserve)
        raise


def list_agent_daily_usage(
    db: Session, *, user_id: str, days: int = 14,
) -> list[AgentDailyUsage]:
    """Return only this user's recent UTC-day aggregate usage rows."""
    bounded_days = max(1, min(days, 31))
    cutoff = datetime.now(timezone.utc).date() - timedelta(days=bounded_days - 1)
    return list(db.scalars(
        select(AgentDailyUsage)
        .where(
            AgentDailyUsage.user_id == user_id,
            AgentDailyUsage.usage_date >= cutoff,
        )
        .order_by(AgentDailyUsage.usage_date.desc())
        .limit(bounded_days)
    ).all())


def list_agent_runs(db: Session, *, user_id: str, limit: int = 20) -> list[AgentRun]:
    return list(db.scalars(
        select(AgentRun).where(AgentRun.user_id == user_id)
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc()).limit(limit)
    ).all())


def get_agent_run(db: Session, *, user_id: str, run_id: str) -> AgentRun | None:
    return db.scalar(select(AgentRun).where(
        AgentRun.id == run_id, AgentRun.user_id == user_id,
    ))
