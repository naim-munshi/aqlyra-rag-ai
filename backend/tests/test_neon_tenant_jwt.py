from __future__ import annotations

import base64
import json
import os
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app.database.connection import (
    clear_neon_jwt_backend,
    initialize_neon_jwt_backend,
)
from app.database.role_guard import V1_GUARD_SQL
from app.database.tenant_jwt import (
    create_tenant_db_jwt,
    neon_jwk_startup_options,
    public_jwk,
)

_TEST_SEED = bytes(range(32)).hex()
_TENANT_ONE = "00000000-0000-4000-8000-000000000001"
_TENANT_TWO = "00000000-0000-4000-8000-000000000002"


def test_public_jwk_is_ed25519_okp_and_contains_no_private_material():
    jwk = public_jwk(_TEST_SEED)
    assert set(jwk) == {"kty", "crv", "x"}
    assert jwk["kty"] == "OKP"
    assert jwk["crv"] == "Ed25519"
    public_bytes = base64.urlsafe_b64decode(jwk["x"] + "=" * (-len(jwk["x"]) % 4))
    assert len(public_bytes) == 32
    assert "d" not in jwk
    assert _TEST_SEED not in json.dumps(jwk)


def test_startup_options_contain_only_the_compact_public_jwk():
    options = neon_jwk_startup_options(_TEST_SEED)
    assert options.startswith("-c pg_session_jwt.jwk=")
    parsed = options.partition("=")[2]
    assert " " not in parsed
    assert json.loads(parsed) == public_jwk(_TEST_SEED)
    assert _TEST_SEED not in options


def test_tenant_jwt_is_signed_ed25519_and_has_integer_monotonic_jti():
    now = int(time.time())
    first = create_tenant_db_jwt(_TENANT_ONE, now=now, ttl_seconds=120, key_hex=_TEST_SEED)
    second = create_tenant_db_jwt(_TENANT_TWO, now=now, ttl_seconds=120, key_hex=_TEST_SEED)
    jwk = public_jwk(_TEST_SEED)
    raw_public = base64.urlsafe_b64decode(jwk["x"] + "=" * (-len(jwk["x"]) % 4))
    public_key = Ed25519PublicKey.from_public_bytes(raw_public)

    # PyJWT expects a string jti. Neon requires a positive signed int8.
    # Validate the provider-specific type here with signature and time checks on.
    def decode(token):
        claims = jwt.decode(token, public_key, algorithms=["EdDSA"], options={
            "require": ["iat", "exp", "sub", "jti"], "verify_jti": False,
        })
        assert type(claims["jti"]) is int and 0 < claims["jti"] < 2**63
        return claims

    one = decode(first)
    two = decode(second)
    with pytest.raises(jwt.ImmatureSignatureError):
        decode(create_tenant_db_jwt(_TENANT_ONE, now=now+3600, ttl_seconds=120, key_hex=_TEST_SEED))
    with pytest.raises(jwt.ExpiredSignatureError):
        decode(create_tenant_db_jwt(_TENANT_ONE, now=now-3600, ttl_seconds=120, key_hex=_TEST_SEED))
    assert one["sub"] == _TENANT_ONE
    assert two["sub"] == _TENANT_TWO
    assert one["iat"] == two["iat"] == now
    assert one["exp"] == two["exp"] == now + 120
    assert type(one["jti"]) is int and type(two["jti"]) is int
    assert two["jti"] > one["jti"]


@pytest.mark.parametrize("bad", ["", "abc", "x" * 64, "00" * 31])
def test_neon_jwt_rejects_non_32_byte_private_seeds(bad):
    with pytest.raises(ValueError, match="32 bytes"):
        public_jwk(bad)


@pytest.mark.parametrize("bad", ["", "not-a-uuid", "00000000-0000-4000-8000-00000000000A"])
def test_neon_jwt_rejects_noncanonical_tenant_subjects(bad):
    with pytest.raises(ValueError, match="canonical UUID"):
        create_tenant_db_jwt(bad, now=1_800_000_000, key_hex=_TEST_SEED)


@pytest.mark.parametrize("ttl", [0, 59, 301])
def test_neon_jwt_rejects_unsafe_lifetimes(ttl):
    with pytest.raises(ValueError, match="TTL"):
        create_tenant_db_jwt(_TENANT_ONE, now=1_800_000_000, ttl_seconds=ttl, key_hex=_TEST_SEED)


def test_native_neon_pg_session_jwt_integration_is_opt_in_and_direct_only():
    """Provider proof runs only against a user-supplied disposable Neon branch."""
    dsn = os.environ.get("TEST_NEON_SESSION_JWT_DATABASE_URL", "").strip()
    if not dsn:
        pytest.skip("TEST_NEON_SESSION_JWT_DATABASE_URL is not configured")

    url = make_url(dsn)
    assert url.get_backend_name() == "postgresql"
    assert url.username == "aqlyra_api_login"
    assert url.host and url.host.casefold().endswith(".neon.tech")
    assert "pooler" not in url.host.casefold()
    assert url.database and "prod" not in url.database.casefold()
    options = neon_jwk_startup_options(_TEST_SEED)
    engine = create_engine(
        url.set(drivername="postgresql+psycopg"),
        connect_args={"options": options},
        pool_size=1,
        max_overflow=0,
        pool_timeout=5,
        hide_parameters=True,
    )
    event.listen(engine, "connect", initialize_neon_jwt_backend)
    event.listen(engine, "checkin", clear_neon_jwt_backend)
    try:
        with engine.connect() as connection:
            with connection.begin():
                backend_pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
                guard = connection.execute(V1_GUARD_SQL).one()
                assert guard[0] is True
                assert guard[1] == "aqlyra_tenant_runtime"
                assert connection.execute(text("SELECT auth.user_id()")).scalar_one_or_none() is None
                first = create_tenant_db_jwt(
                    _TENANT_ONE, ttl_seconds=120, key_hex=_TEST_SEED,
                )
                installed = connection.execute(
                    text("SELECT aqlyra_identity.install_jwt(:token)"),
                    {"token": first},
                ).scalar_one()
                assert installed == _TENANT_ONE

        # The same physical backend is reused. The checkin listener must clear
        # the prior subject before another user can acquire that connection.
        with engine.connect() as connection:
            with connection.begin():
                assert connection.execute(text("SELECT pg_backend_pid()")).scalar_one() == backend_pid
                assert connection.execute(text("SELECT auth.user_id()")).scalar_one_or_none() is None
                guard = connection.execute(V1_GUARD_SQL).one()
                assert guard[0] is True and guard[1] == "aqlyra_tenant_runtime"
                second = create_tenant_db_jwt(
                    _TENANT_TWO, ttl_seconds=120, key_hex=_TEST_SEED,
                )
                installed = connection.execute(
                    text("SELECT aqlyra_identity.install_jwt(:token)"),
                    {"token": second},
                ).scalar_one()
                assert installed == _TENANT_TWO

                # A previous-subject token must fail after a newer JTI is accepted.
                with pytest.raises(DBAPIError):
                    with connection.begin_nested():
                        connection.execute(
                            text("SELECT aqlyra_identity.install_jwt(:token)"),
                            {"token": first},
                        )
                assert connection.execute(
                    text("SELECT auth.user_id()")
                ).scalar_one() == _TENANT_TWO
    finally:
        engine.dispose()


def test_tenant_role_guard_rejects_ddl_and_object_ownership_privileges():
    from app.database.role_guard import V1_GUARD_SQL

    sql = str(V1_GUARD_SQL)
    assert "has_database_privilege" in sql
    assert "has_schema_privilege" in sql
    assert "n.nspname='public'" in sql
    assert "n.nspowner" in sql
    assert "c.relowner" in sql
    assert "p.proowner" in sql


@pytest.mark.parametrize("coverage, provider", [(False, True), (None, True), (True, False), (True, None)])
def test_connection_refuses_partial_rls_or_untrusted_provider(coverage, provider):
    from unittest.mock import MagicMock

    db = MagicMock()
    cursor = db.cursor.return_value.__enter__.return_value
    cursor.fetchone.side_effect = [(coverage,), (provider,)]
    with pytest.raises(RuntimeError, match="tenant RLS|native Neon"):
        initialize_neon_jwt_backend(db)
    db.close.assert_called_once_with()
    db.commit.assert_not_called()
    assert all(call.args[0] != "SELECT auth.init()" for call in cursor.execute.call_args_list)


@pytest.mark.parametrize("fail", [False, True])
def test_jwt_reset_is_standalone_and_failure_closes_connection(fail):
    from unittest.mock import MagicMock

    db = MagicMock()
    db.autocommit = False
    cursor = db.cursor.return_value.__enter__.return_value

    def reset(sql):
        assert db.autocommit is True
        assert sql == "RESET pg_session_jwt.jwt"
        if fail:
            raise RuntimeError("reset failed")

    cursor.execute.side_effect = reset
    clear_neon_jwt_backend(db)
    db.rollback.assert_called_once_with()
    cursor.execute.assert_called_once_with("RESET pg_session_jwt.jwt")
    assert db.autocommit is False
    assert db.close.call_count == int(fail)


def test_signer_rotation_uses_new_key_and_fresh_assertions(monkeypatch):
    from pydantic import SecretStr
    from app.config.settings import settings
    from app.database.tenant_jwt import _configured_signer

    _configured_signer.cache_clear()
    try:
        tokens = []
        for seed in (_TEST_SEED, bytes(reversed(range(32))).hex()):
            monkeypatch.setattr(settings, "TENANT_RLS_NEON_JWT_PRIVATE_KEY_HEX", SecretStr(seed))
            raw = base64.urlsafe_b64decode(public_jwk(seed)["x"] + "=")
            key = Ed25519PublicKey.from_public_bytes(raw)
            for subject in (_TENANT_ONE, _TENANT_TWO):
                token = create_tenant_db_jwt(subject)
                claims = jwt.decode(token, key, algorithms=["EdDSA"], options={"verify_jti": False})
                assert claims["sub"] == subject
                tokens.append(claims["jti"])
        assert tokens == sorted(set(tokens))
        assert _configured_signer.cache_info().currsize == 1
    finally:
        _configured_signer.cache_clear()


@pytest.mark.parametrize("guard", [None, (False, None), (True, "wrong_role"), (None, "aqlyra_tenant_runtime")])
def test_native_guard_denial_never_sends_assertion(monkeypatch, guard):
    from unittest.mock import MagicMock
    from app.database import connection as database

    db = MagicMock()
    driver = db.connection.driver_connection
    driver.autocommit = False
    cursor = driver.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = guard
    monkeypatch.setattr(database, "create_tenant_db_jwt", lambda _: "synthetic-token")
    with pytest.raises(RuntimeError, match="rejected"):
        database._bind_native_transaction(db, _TENANT_ONE)
    cursor.execute.assert_called_once_with(database._GUARD_STATEMENT, prepare=False)
    db.invalidate.assert_called_once_with()


def test_native_subject_mismatch_discards_switched_connection(monkeypatch):
    from unittest.mock import MagicMock
    from app.database import connection as database

    db = MagicMock()
    driver = db.connection.driver_connection
    driver.autocommit = False
    cursor = driver.cursor.return_value.__enter__.return_value
    cursor.fetchone.side_effect = [(True, "aqlyra_tenant_runtime"), (_TENANT_TWO,)]
    monkeypatch.setattr(database, "create_tenant_db_jwt", lambda _: "synthetic-token")
    with pytest.raises(RuntimeError, match="rejected"):
        database._bind_native_transaction(db, _TENANT_ONE)
    db.invalidate.assert_called_once_with()


def test_live_binding_keeps_driver_parameters_and_avoids_named_setup(monkeypatch):
    from unittest.mock import MagicMock, call
    from app.database import connection as database

    db = MagicMock()
    driver = db.connection.driver_connection
    driver.autocommit = False
    cursor = driver.cursor.return_value.__enter__.return_value
    cursor.fetchone.side_effect = [(True, "aqlyra_tenant_runtime"), (_TENANT_ONE,)]
    monkeypatch.setattr(database, "create_tenant_db_jwt", lambda _: "synthetic-token")
    database._bind_native_transaction(db, _TENANT_ONE)
    assert cursor.execute.call_args_list == [
        call(database._GUARD_STATEMENT, prepare=False),
        call(database._INSTALL_STATEMENT, ("synthetic-token",), prepare=False),
    ]
    db.invalidate.assert_not_called()
