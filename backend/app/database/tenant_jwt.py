"""Short-lived Ed25519 JWTs used only for Neon PostgreSQL RLS sessions.

The application's browser/API access tokens remain on the existing issuer and
algorithm. This module issues a separate, backend-only assertion after the API
has verified that access token. The private seed must never reach PostgreSQL.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from functools import lru_cache
from uuid import UUID

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.config.settings import settings

_LAST_JTI = 0
_JTI_LOCK = threading.Lock()
_MAX_JTI = (1 << 63) - 1


def _private_seed(key_hex: str | None = None) -> bytes:
    value = (
        key_hex
        if key_hex is not None
        else settings.TENANT_RLS_NEON_JWT_PRIVATE_KEY_HEX.get_secret_value()
    )
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise ValueError("Neon tenant JWT key must be exactly 32 bytes encoded as 64 hex characters")
    seed = bytes.fromhex(value)
    if (
        value.casefold() == settings.SECRET_KEY.casefold()
        or seed == settings.SECRET_KEY.encode("utf-8")
    ):
        raise ValueError("Neon tenant JWT key must be independent of the application SECRET_KEY")
    return seed


def public_jwk(key_hex: str | None = None) -> dict[str, str]:
    """Return the public-only Ed25519 JWK expected by pg_session_jwt."""
    private_key = Ed25519PrivateKey.from_private_bytes(_private_seed(key_hex))
    public_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    encoded = base64.urlsafe_b64encode(public_bytes).rstrip(b"=").decode("ascii")
    return {"kty": "OKP", "crv": "Ed25519", "x": encoded}


def neon_jwk_startup_options(key_hex: str | None = None) -> str:
    """Build libpq startup options; the JWK contains no private key material."""
    compact_jwk = json.dumps(public_jwk(key_hex), separators=(",", ":"), sort_keys=True)
    # The JSON must remain compact because libpq splits the startup options
    # string on whitespace. It is one argv value without shell quoting.
    return f"-c pg_session_jwt.jwk={compact_jwk}"


def _next_jti() -> int:
    """Monotonic per-process ID; each direct PostgreSQL backend has its own counter."""
    global _LAST_JTI
    candidate = time.time_ns() // 1_000
    with _JTI_LOCK:
        _LAST_JTI = max(candidate, _LAST_JTI + 1)
        if _LAST_JTI > _MAX_JTI:
            raise OverflowError("Neon tenant JWT jti exhausted PostgreSQL int8 range")
        return _LAST_JTI


@lru_cache(maxsize=1)
def _configured_signer(seed: bytes) -> Ed25519PrivateKey:
    """Reuse only the configured signing key. A new seed replaces the old key."""
    return Ed25519PrivateKey.from_private_bytes(seed)


def create_tenant_db_jwt(
    tenant_id: str,
    *,
    now: int | None = None,
    ttl_seconds: int | None = None,
    key_hex: str | None = None,
) -> str:
    """Mint a DB-only EdDSA assertion for a previously verified API subject."""
    try:
        canonical_id = str(UUID(tenant_id))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Tenant subject must be a canonical UUID") from exc
    if canonical_id != tenant_id:
        raise ValueError("Tenant subject must be a canonical UUID")

    issued_at = int(time.time()) if now is None else now
    ttl = (
        settings.TENANT_RLS_NEON_JWT_TTL_SECONDS
        if ttl_seconds is None
        else ttl_seconds
    )
    if type(issued_at) is not int or issued_at <= 0:
        raise ValueError("JWT issued-at time must be a positive integer")
    if type(ttl) is not int or not 60 <= ttl <= 300:
        raise ValueError("Neon tenant JWT TTL must be between 60 and 300 seconds")

    seed = _private_seed(key_hex)
    private_key = (
        _configured_signer(seed) if key_hex is None
        else Ed25519PrivateKey.from_private_bytes(seed)
    )
    return jwt.encode(
        {
            "sub": canonical_id,
            "iat": issued_at,
            "exp": issued_at + ttl,
            "jti": _next_jti(),
        },
        private_key,
        algorithm="EdDSA",
        headers={"typ": "JWT"},
    )
