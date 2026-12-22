"""Optional time budget shared by synchronous Research Agent model attempts."""
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter
from typing import Protocol, Self, TypeVar


class AgentRunDeadlineExceeded(RuntimeError):
    """The run cannot start another stage within its configured time window."""

    def __init__(self, phase: str) -> None:
        super().__init__("Knowledge research ran out of time.")
        self.phase = phase


_expires_at: ContextVar[float | None] = ContextVar("research_attempt_expires_at", default=None)
_disable_retries: ContextVar[bool] = ContextVar("research_attempt_disable_retries", default=False)

class _SDKClient(Protocol):
    def with_options(self, *, timeout: float, max_retries: int) -> Self: ...


_Client = TypeVar("_Client", bound=_SDKClient)


@contextmanager
def research_attempt_deadline(
    expires_at: float | None, *, disable_retries: bool = False,
) -> Iterator[None]:
    token = _expires_at.set(expires_at)
    retry_token = _disable_retries.set(disable_retries)
    try:
        yield
    finally:
        _disable_retries.reset(retry_token)
        _expires_at.reset(token)


def scoped_generation_client(client: _Client, configured_timeout: float) -> _Client:
    expires_at = _expires_at.get()
    if expires_at is None:
        if _disable_retries.get():
            return client.with_options(timeout=configured_timeout, max_retries=0)
        return client
    remaining = expires_at - perf_counter()
    if remaining <= 0:
        raise AgentRunDeadlineExceeded("model_attempt")
    return client.with_options(timeout=min(configured_timeout, remaining), max_retries=0)
