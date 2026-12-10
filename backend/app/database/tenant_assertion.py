"""Disposable trusted-identity protocol helper; not wired to production requests.

The trusted signer holds an independent key that must never be available to
tenant SQL or an agent tool. This module intentionally accepts no raw JWT and
does not itself authenticate a user. The caller must bind a verified subject
and obtain the real transaction and backend identifiers from the connection.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from uuid import UUID


def sign_tenant_assertion(
    *, key: bytes, tenant_id: str, transaction_id: str, backend_pid: int,
    expires_at: int,
) -> str:
    """Match the DB verifier's canonical, versioned transaction-bound format."""
    if not isinstance(key, bytes) or len(key) < 32:
        raise ValueError("Independent signing key must be at least 32 bytes")
    if str(UUID(tenant_id)) != tenant_id:
        raise ValueError("Tenant ID must be a canonical UUID")
    if not isinstance(transaction_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", transaction_id):
        raise ValueError("Invalid transaction identity")
    if type(backend_pid) is not int or backend_pid <= 0:
        raise ValueError("Invalid backend identity")
    if type(expires_at) is not int or not 0 < expires_at < 10**10:
        raise ValueError("Invalid expiry")
    payload = "|".join((
        "v1", "aqlyra-tenant-runtime", tenant_id, "aqlyra_api_login",
        transaction_id, str(backend_pid), str(expires_at),
    ))
    signature = hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return payload + "." + signature
