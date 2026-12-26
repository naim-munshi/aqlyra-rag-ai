"""Opt-in, text-only guest chat. No account, database, tools or raw IP storage."""
import hashlib
import hmac
import ipaddress
import json
import time
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator
from starlette.concurrency import run_in_threadpool

from app.config.settings import settings
from app.core.rate_limit import enforce_rate_limit
from app.llms import LLMError, LLMProviderRateLimitError, create_llm_provider
from app.services.converse_instructions import CONVERSE_INSTRUCTIONS
from app.services.quality_model_routing import guest_converse_profile
from app.services.safe_calculation_service import exact_calculation_reply
from app.services.guest_public_facts import guest_public_fact_reply

router = APIRouter(prefix="/guest", include_in_schema=False)
_IP_LIMIT = 5
_GLOBAL_LIMIT = 30
_WINDOW_SECONDS = 3600
_MAX_BODY_BYTES = 20_000
_SIGNATURE_WINDOW_SECONDS = 30
_PROVIDER_INSTRUCTIONS = f"""
{CONVERSE_INSTRUCTIONS}

The JSON field message is the current request. Use history only as context.
Never invent omitted context or claim access to saved memory.
Keep the answer within 4,000 characters.
If asked who you are, introduce yourself plainly as Aqlyra and give a concrete,
short description of what you can help with. Do not use internal access-tier labels
when introducing yourself or identify as any other product. Explain sign-in only when it is relevant: the
Knowledge workspace can answer questions from the user's private documents after
they sign in. This conversation is text-only and cannot use tools, access files or
accounts, search live sources, or perform external actions. Never claim otherwise.
If asked for a fact you cannot verify or an action you cannot take, say so plainly
and offer a useful next step without inventing results.
""".strip()


class _Turn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4_000)]


class _Question(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=800)]
    history: list[_Turn] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def validate_history(self):
        if any(previous.role == current.role for previous, current in zip(self.history, self.history[1:])):
            raise ValueError("Chat history roles must alternate")
        return self


async def _verify_proxy(request: Request, operation: str) -> tuple[bytes, str]:
    secret = settings.GUEST_PROXY_SECRET
    if (
        not settings.GUEST_CHAT_ENABLED
        or not settings.RATE_LIMIT_ENABLED
        or len(secret) < 32
        or not settings.GUEST_GROQ_API_KEY.strip()
        or settings.GUEST_GROQ_API_KEY.strip() == settings.GROQ_API_KEY.strip()
        or not settings.GUEST_GROQ_MODEL.strip()
    ):
        raise HTTPException(503, "Guest chat is not enabled")

    ip_text = request.headers.get("x-aqlyra-guest-ip", "")
    timestamp = request.headers.get("x-aqlyra-guest-timestamp", "")
    signature = request.headers.get("x-aqlyra-guest-signature", "")
    try:
        ip = ipaddress.ip_address(ip_text)
        if (
            "%" in ip_text
            or len(timestamp) != 10
            or not timestamp.isascii()
            or not timestamp.isdecimal()
            or abs(time.time() - int(timestamp)) > _SIGNATURE_WINDOW_SECONDS
            or len(signature) != 64
            or not signature.isascii()
        ):
            raise ValueError
    except ValueError:
        raise HTTPException(401, "Unauthorized guest request") from None

    declared_length = request.headers.get("content-length")
    if declared_length is not None:
        if not declared_length.isascii() or not declared_length.isdecimal():
            raise HTTPException(400, "Invalid request body")
        if len(declared_length) > 20 or int(declared_length) > _MAX_BODY_BYTES:
            raise HTTPException(413, "Guest message is too long")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_BODY_BYTES:
            raise HTTPException(413, "Guest message is too long")
        body.extend(chunk)
    digest = hashlib.sha256(body).hexdigest()
    signed = f"{operation}:{timestamp}:{ip_text}:{digest}".encode()
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise HTTPException(401, "Unauthorized guest request")

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    normalized = (
        str(ipaddress.ip_network(f"{ip}/64", strict=False))
        if isinstance(ip, ipaddress.IPv6Address)
        else str(ip)
    )
    identity = hmac.new(secret.encode(), f"guest-rate:{normalized}".encode(), hashlib.sha256)
    return bytes(body), identity.hexdigest()


def _charge_guest_ip(identity: str) -> None:
    enforce_rate_limit(bucket="guest-ip", identity=identity, limit=_IP_LIMIT, window_seconds=_WINDOW_SECONDS)


def _generate(question: _Question) -> str:
    enforce_rate_limit(bucket="guest-global", identity="global", limit=_GLOBAL_LIMIT, window_seconds=_WINDOW_SECONDS)
    computed = exact_calculation_reply(question.message)
    if computed is not None:
        return computed
    public_fact = guest_public_fact_reply(
        question.message, history=[turn.model_dump() for turn in question.history],
    )
    if public_fact is not None:
        return public_fact
    try:
        profile = guest_converse_profile(question.message, settings, history=question.history)
        provider = create_llm_provider(
            provider_name="groq",
            model_name=profile.model,
            api_key=settings.GUEST_GROQ_API_KEY,
            timeout_seconds=14,
            max_retries=0,
            max_output_tokens=profile.max_output_tokens,
            reasoning_effort=profile.reasoning_effort,
        )
        generation = provider.generate(
            instructions=_PROVIDER_INSTRUCTIONS,
            input_text=json.dumps(question.model_dump(), ensure_ascii=False),
        )
    except LLMProviderRateLimitError:
        raise HTTPException(429, "Guest AI is busy. Please try again later.") from None
    except LLMError:
        raise HTTPException(503, "Guest AI is temporarily unavailable") from None
    # A provider may return partial text with an explicit non-completed status.
    # Never display it as a successful guest answer or retry against the quota.
    if getattr(generation, "is_complete", None) is False:
        raise HTTPException(503, "Guest AI could not finish the answer. Please try a shorter request.")
    answer = generation.text.strip()
    if not answer:
        raise HTTPException(503, "Guest AI is temporarily unavailable")
    if len(answer) > 4_000:
        raise HTTPException(503, "Guest AI exceeded the answer limit. Please try a shorter request.")
    return answer


@router.post("/chat")
async def chat(request: Request, response: Response):
    body, identity = await _verify_proxy(request, "chat")
    # Charge only authenticated proxy traffic, including invalid JSON/history.
    # The global inference budget remains reserved for validated requests.
    await run_in_threadpool(_charge_guest_ip, identity)
    try:
        question = _Question.model_validate_json(body)
    except ValidationError:
        raise HTTPException(400, "Invalid guest message") from None
    answer = await run_in_threadpool(_generate, question)
    response.headers["Cache-Control"] = "private, no-store"
    return {"answer": answer, "hourly_limit": _IP_LIMIT}


@router.post("/visit")
async def visit(request: Request, response: Response):
    # Legacy proxy contract: acknowledge an authorized visit, never record raw IPs.
    body, _ = await _verify_proxy(request, "visit")
    if body != b"{}":
        raise HTTPException(400, "Invalid guest request")
    response.headers["Cache-Control"] = "private, no-store"
    return {"ok": True}
