"""Explicit owner-authorized loopback continuation process, not a tenant queue.

Only the authenticated task API may claim stages. No database connection,
credential persistence, refresh, discovery, or ambiguous POST replay.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import sys
import time
from collections.abc import Callable
from uuid import UUID

TERMINAL = frozenset({"completed", "refused", "failed", "cancelled"})
READY = frozenset({"queued", "planned", "replanned"})
RUNNING = frozenset({"running", "recovery_running"})
MAX_WINDOW_SECONDS = 21600
MAX_RESPONSE_BYTES = 65536
MAX_REQUEST_SECONDS = 330
POLL_SECONDS = 15


class WorkerStopped(RuntimeError):
    """Stop without resending a possibly executed request."""


def run_task(task_id: str, request: Callable, *, window_seconds: int,
             clock: Callable = time.monotonic, sleep: Callable = time.sleep) -> str:
    """Drive one authorized task; a transport failure always stops the process."""
    if str(UUID(task_id)) != task_id:
        raise ValueError("Canonical task UUID required.")
    if type(window_seconds) is not int or not 1 <= window_seconds <= MAX_WINDOW_SECONDS:
        raise ValueError("Invalid worker window.")
    deadline = clock() + window_seconds

    def call(status: str | None) -> str:
        remaining = deadline - clock()
        if remaining <= 0:
            raise WorkerStopped("worker_window_expired")
        try:
            result = request(status, min(remaining, MAX_REQUEST_SECONDS))
            if result.get("id") != task_id or result.get("status") not in TERMINAL | READY | RUNNING:
                raise ValueError("Unexpected task response.")
            return result["status"]
        except (OSError, ValueError, TypeError, AttributeError, http.client.HTTPException) as exc:
            # Even a timeout or malformed response can follow a committed claim.
            # Never retry the POST in this process; explicit owner reconciliation.
            raise WorkerStopped("transport_or_response_unconfirmed") from exc

    status = call(None)
    while status not in TERMINAL:
        previous = status
        if status in RUNNING:
            remaining = deadline - clock()
            if remaining <= POLL_SECONDS:
                raise WorkerStopped("worker_window_expired")
            sleep(POLL_SECONDS)
        status = call(status)
        if status == previous and status in READY:
            raise WorkerStopped("no_checkpoint_progress")
    return status


def loopback_transport(task_id: str, token: str, port: int, *, scoped_grant: bool=False) -> Callable:
    # Fixed loopback only, never redirects/proxies, never a caller-supplied URL.
    if str(UUID(task_id)) != task_id or not 1 <= port <= 65535:
        raise ValueError("Invalid local target.")
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", token) or len(token)>8192:
        raise ValueError("Invalid access token format.")
    path = "/api/v1/agent-harness/tasks/" + task_id + ("/worker" if scoped_grant else "")

    def request(status: str | None, timeout: float) -> dict:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            headers = {"Authorization": "Bearer " + token, "Accept": "application/json",
                       "Cache-Control": "no-store"}
            if status is None:
                conn.request("GET", path, headers=headers)
            else:
                headers["Content-Type"] = "application/json"
                conn.request("POST", path + "/advance",
                             body=json.dumps({"expected_status": status}), headers=headers)
            response = conn.getresponse()
            if response.status != 200:
                # Includes auth expiry, quota denial, conflicts, redirects.
                raise WorkerStopped("task_api_denied")
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise WorkerStopped("response_too_large")
            return json.loads(raw)
        finally:
            conn.close()
    return request


def main() -> int:
    parser = argparse.ArgumentParser(description="Explicit local owner task continuation")
    parser.add_argument("task_id")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--window-seconds", type=int, default=MAX_WINDOW_SECONDS)
    parser.add_argument("--scoped-grant", action="store_true", help="Use a task-only worker grant on stdin")
    args = parser.parse_args()
    # Production API is independently disabled. This CLI is intentionally
    # not a hosted worker or credential broker; only explicit local operation.
    if os.environ.get("APP_ENV", "").strip().lower() not in {"development", "test"}:
        print("worker_denied_environment")
        return 2
    if sys.stdin.isatty():
        print("worker_requires_secure_token_stdin")
        return 2
    token = sys.stdin.readline(8194).strip()
    try:
        status = run_task(args.task_id, loopback_transport(args.task_id, token, args.port,
                                                          scoped_grant=args.scoped_grant),
                          window_seconds=args.window_seconds)
    except (ValueError, WorkerStopped):
        print("worker_stopped; inspect task state using authenticated API")
        return 2
    # Never print the token, question, answer, source or exception details.
    print(status)
    return 0 if status=="completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
