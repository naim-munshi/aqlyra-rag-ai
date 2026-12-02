import hashlib
import hmac
import ipaddress
import json
import logging
import time
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.config.settings import settings
from app.core.rate_limit import limit_guest_chat_request
from app.llms import (
    LLMProviderPayloadTooLargeError,
    LLMProviderRateLimitError,
    LLMProviderRequestError,
    LLMProviderResponseError,
    LLMValidationError,
)
from app.services.chat_service import (
    ChatValidationError,
    generate_anonymous_chat_reply,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/guest",
    tags=["Public chat"],
)

MAX_BODY_BYTES = 20_000
SIGNATURE_MAX_AGE_SECONDS = 120


class PublicChatTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4_000)

    @field_validator("content")
    @classmethod
    def normalize_content(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Chat content cannot be empty")
        return cleaned


class PublicChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=800)
    history: list[PublicChatTurn] = Field(default_factory=list, max_length=4)

    @field_validator("message")
    @classmethod
    def normalize_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Message cannot be empty")
        return cleaned

    @model_validator(mode="after")
    def validate_history(self):
        for previous, current in zip(self.history, self.history[1:]):
            if previous.role == current.role:
                raise ValueError("Chat history roles must alternate")
        return self


async def _read_bounded_body(request: Request) -> bytes:
    declared_length = request.headers.get("content-length")
    if declared_length is not None:
        try:
            length = int(declared_length)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid request body") from exc
        if length < 0 or length > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="Request body is too large")

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="Request body is too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _verify_signed_proxy_request(*, request: Request, raw_body: bytes) -> str:
    secret = settings.GUEST_PROXY_SECRET
    if not settings.GUEST_CHAT_ENABLED or len(secret) < 32:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Public chat is not configured",
        )

    raw_ip = request.headers.get("x-aqlyra-guest-ip", "").strip()
    raw_timestamp = request.headers.get("x-aqlyra-guest-timestamp", "").strip()
    supplied_signature = request.headers.get("x-aqlyra-guest-signature", "").strip()

    try:
        client_ip = ipaddress.ip_address(raw_ip).compressed
        timestamp = int(raw_timestamp)
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid public chat request signature",
        ) from exc

    if abs(int(time.time()) - timestamp) > SIGNATURE_MAX_AGE_SECONDS:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Expired public chat request signature",
        )

    digest = hashlib.sha256(raw_body).hexdigest()
    # The Vercel proxy signs the exact header value it received. Keep that
    # original string for signature verification; use the normalized address
    # only for the Redis rate-limit identity.
    signed_payload = f"{timestamp}:{raw_ip}:{digest}".encode("utf-8")
    expected_signature = hmac.new(
        secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(supplied_signature, expected_signature):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid public chat request signature",
        )
    return client_ip


@router.post("/chat")
async def public_chat(request: Request):
    """Unauthenticated normal chat; no account data or DB persistence."""
    raw_body = await _read_bounded_body(request)
    client_ip = _verify_signed_proxy_request(
        request=request,
        raw_body=raw_body,
    )

    # Charge every authenticated-by-proxy request before parsing/validation,
    # so invalid signed payloads cannot bypass the per-IP quota.
    # Redis is required; this limiter remains active when global user limits
    # are disabled.
    limit_guest_chat_request(client_ip)

    try:
        payload = PublicChatRequest.model_validate(json.loads(raw_body))
    except (json.JSONDecodeError, UnicodeDecodeError, ValidationError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid public chat request",
        ) from exc

    try:
        result = generate_anonymous_chat_reply(
            message=payload.message,
            history=[
                {"role": turn.role, "content": turn.content}
                for turn in payload.history
            ],
        )
    except ChatValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except LLMProviderRateLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="AI provider rate limit reached. Try again shortly.",
        ) from exc
    except LLMProviderPayloadTooLargeError as exc:
        raise HTTPException(
            status_code=413,
            detail="The message is too large for the AI provider.",
        ) from exc
    except LLMValidationError as exc:
        logger.warning(
            "public_chat_provider_configuration_failed error_type=%s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Public chat is temporarily unavailable.",
        ) from exc
    except LLMProviderRequestError as exc:
        logger.warning(
            "public_chat_provider_request_failed error_type=%s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Public chat is temporarily unavailable.",
        ) from exc
    except LLMProviderResponseError as exc:
        logger.warning(
            "public_chat_provider_response_invalid error_type=%s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The AI provider returned an invalid response.",
        ) from exc

    return JSONResponse(
        {
            "answer": result.content,
            "hourly_limit": settings.GUEST_CHAT_REQUESTS_PER_HOUR,
        },
        headers={"Cache-Control": "private, no-store"},
    )
