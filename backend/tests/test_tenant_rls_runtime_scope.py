"""Opt-in tenant SQL session behavior; does not activate production RLS."""
from types import SimpleNamespace

import pytest

from app.config.settings import settings
from app.database.connection import (
    _install_scoped_tenant_role,
    bind_authenticated_tenant,
    permit_verified_admin_scope,
)


class FakeConnection:
    def __init__(self, *, privileged=False):
        self.calls = []
        self.privileged = privileged

    def exec_driver_sql(self, statement):
        self.calls.append(("sql", statement))

    def execute(self, statement, parameters=None):
        if parameters is None:
            self.calls.append(("role_check", str(statement)))
            return SimpleNamespace(scalar_one_or_none=lambda: self.privileged)
        self.calls.append(("params", str(statement), parameters))


class FakeSession:
    def __init__(self, *, open_transaction=False):
        self.info = {}
        self.open_transaction = open_transaction
        self.connection_handle = FakeConnection()

    def in_transaction(self):
        return self.open_transaction

    def connection(self):
        return self.connection_handle


def test_disabled_mode_never_changes_existing_database_transactions(monkeypatch):
    monkeypatch.setattr(settings, "TENANT_RLS_ENABLED", False)
    session = FakeSession()
    bind_authenticated_tenant(session, "user-1")
    _install_scoped_tenant_role(session, None, session.connection_handle)
    permit_verified_admin_scope(session)
    assert session.info == {}
    assert session.connection_handle.calls == []


def test_auth_scopes_role_before_query_and_rejects_identity_switch(monkeypatch):
    monkeypatch.setattr(settings, "TENANT_RLS_ENABLED", True)
    session = FakeSession()
    bind_authenticated_tenant(session, "user-1")
    _install_scoped_tenant_role(session, None, session.connection_handle)
    calls = session.connection_handle.calls
    assert calls[0][0] == "role_check"
    assert "rolbypassrls" in calls[0][1]
    assert calls[1:] == [
        ("sql", "SET LOCAL ROLE aqlyra_tenant_runtime"),
        (
            "params",
            "SELECT pg_catalog.set_config('aqlyra.tenant_user_id', :id, true)",
            {"id": "user-1"},
        ),
    ]
    # Idempotent for the same verified token subject.
    bind_authenticated_tenant(session, "user-1")
    with pytest.raises(RuntimeError, match="before opening"):
        bind_authenticated_tenant(session, "user-2")


def test_tenant_subject_must_be_bound_before_transaction(monkeypatch):
    monkeypatch.setattr(settings, "TENANT_RLS_ENABLED", True)
    session = FakeSession(open_transaction=True)
    with pytest.raises(RuntimeError, match="before opening"):
        bind_authenticated_tenant(session, "user-1")
    with pytest.raises(ValueError, match="nonempty"):
        bind_authenticated_tenant(FakeSession(), "")


def test_unscoped_background_worker_does_not_claim_automatic_rls(monkeypatch):
    monkeypatch.setattr(settings, "TENANT_RLS_ENABLED", True)
    session = FakeSession()
    _install_scoped_tenant_role(session, None, session.connection_handle)
    assert session.connection_handle.calls == []


def test_admin_override_only_after_identity_verified(monkeypatch):
    monkeypatch.setattr(settings, "TENANT_RLS_ENABLED", True)
    session = FakeSession(open_transaction=True)
    with pytest.raises(RuntimeError, match="verified"):
        permit_verified_admin_scope(session)

    session = FakeSession(open_transaction=False)
    bind_authenticated_tenant(session, "approved-admin")
    session.open_transaction = True
    permit_verified_admin_scope(session)
    assert session.info["aqlyra_rls_verified_admin"] is True
    assert session.connection_handle.calls == [("sql", "RESET ROLE")]
    _install_scoped_tenant_role(session, None, session.connection_handle)
    assert session.connection_handle.calls == [("sql", "RESET ROLE")]


@pytest.mark.parametrize("privileged", [True, None])
def test_rls_cannot_use_a_bypass_or_unknown_database_login(monkeypatch, privileged):
    monkeypatch.setattr(settings, "TENANT_RLS_ENABLED", True)
    session = FakeSession()
    session.connection_handle = FakeConnection(privileged=privileged)
    bind_authenticated_tenant(session, "verified-user")
    with pytest.raises(RuntimeError, match="non-privileged database login"):
        _install_scoped_tenant_role(session, None, session.connection_handle)
    # No role switch and, critically, no tenant GUC assignment.
    assert [call[0] for call in session.connection_handle.calls] == ["role_check"]


def test_production_configuration_rejects_staged_rls():
    candidate = settings.model_copy(update={"APP_ENV": "production", "TENANT_RLS_ENABLED": True})
    with pytest.raises(ValueError, match="production activation is blocked"):
        candidate.validate_provider_configuration()

# Staged signed mode: existing transaction hook, no new request path.
@pytest.fixture
def signed_mode(monkeypatch):
    from pydantic import SecretStr
    monkeypatch.setattr(settings, "TENANT_RLS_ENABLED", True)
    monkeypatch.setattr(settings, "TENANT_RLS_SIGNED_ASSERTIONS", True)
    monkeypatch.setattr(settings, "TENANT_ASSERTION_KEY_HEX", SecretStr("a1" * 32))
    return "12345678-1234-4234-8234-123456789abc"


class SignedConnection(FakeConnection):
    def __init__(self, subject, *, safe=True, verified=True):
        super().__init__()
        self.subject = subject
        self.safe = safe
        self.verified = verified

    def execute(self, statement, parameters=None):
        sql = str(statement)
        self.calls.append(("query", sql, parameters))
        if "session_user = 'aqlyra_api_login'" in sql:
            assert "pg_current_xact_id()" in sql and "pg_backend_pid()" in sql
            return SimpleNamespace(one=lambda: (self.safe, "123", 456, 1800000000,
                                                "aqlyra_tenant_runtime" if self.safe else None))
        if "current_tenant()" in sql or "install_assertion(" in sql:
            return SimpleNamespace(scalar_one_or_none=lambda: self.subject if self.verified else None)
        return None


def test_signed_hook_binds_real_transaction_and_never_sets_unsigned_guc(signed_mode):
    from app.database.tenant_assertion import sign_tenant_assertion
    session = FakeSession()
    connection = SignedConnection(signed_mode)
    bind_authenticated_tenant(session, signed_mode)
    _install_scoped_tenant_role(session, None, connection)
    installed = [c for c in connection.calls if c[0] == "query" and "install_assertion" in c[1]]
    assert len(installed) == 1
    assert len(connection.calls) == 2  # checked role+coordinates, assertion+verify
    assert "CASE WHEN safe THEN" in connection.calls[0][1]
    assert "set_config('role','aqlyra_tenant_runtime',true)" in connection.calls[0][1]
    assert "install_assertion(:assertion)" in installed[0][1]
    assert installed[0][2]["assertion"] == sign_tenant_assertion(
        key=bytes.fromhex("a1" * 32), tenant_id=signed_mode,
        transaction_id="123", backend_pid=456, expires_at=1800000090,
    )
    assert not any("tenant_user_id" in str(c) for c in connection.calls)
    _install_scoped_tenant_role(session, SimpleNamespace(nested=True), connection)
    assert len([c for c in connection.calls if c[0] == "query" and "install_assertion" in c[1]]) == 1


def test_signed_hook_denies_unscoped_admin_and_noncanonical(signed_mode):
    session = FakeSession()
    connection = SignedConnection(signed_mode)
    with pytest.raises(RuntimeError, match="verified subject"):
        _install_scoped_tenant_role(session, None, connection)
    assert connection.calls == []
    with pytest.raises(ValueError, match="canonical UUID"):
        bind_authenticated_tenant(session, "untrusted")
    bind_authenticated_tenant(session, signed_mode)
    with pytest.raises(RuntimeError, match="cannot switch"):
        permit_verified_admin_scope(session)


@pytest.mark.parametrize("safe,verified", [(False, True), (True, False)])
def test_signed_hook_denies_wrong_login_or_verifier(signed_mode, safe, verified):
    session = FakeSession()
    connection = SignedConnection(signed_mode, safe=safe, verified=verified)
    bind_authenticated_tenant(session, signed_mode)
    with pytest.raises(RuntimeError, match="isolated API login|verification failed"):
        _install_scoped_tenant_role(session, None, connection)
    if not safe:
        assert len(connection.calls) == 1


def test_signed_mode_cannot_be_activated_in_production_or_without_key():
    from pydantic import SecretStr
    candidate = settings.model_copy(update={"APP_ENV":"production", "TENANT_RLS_SIGNED_ASSERTIONS":True})
    with pytest.raises(ValueError, match="production activation is blocked"):
        candidate.validate_provider_configuration()
    candidate = settings.model_copy(update={"APP_ENV":"development", "TENANT_RLS_ENABLED":True,
        "TENANT_RLS_SIGNED_ASSERTIONS":True, "TENANT_ASSERTION_KEY_HEX":SecretStr("")})
    with pytest.raises(ValueError, match="independent"):
        candidate.validate_provider_configuration()


def test_signed_account_services_reject_conflicting_scopes(signed_mode):
    from app.database.connection import _AUTH_INFO_KEY, _RECOVERY_INFO_KEY
    session = FakeSession()
    session.info.update({_AUTH_INFO_KEY: True, _RECOVERY_INFO_KEY: True})
    connection = SignedConnection(signed_mode)
    with pytest.raises(RuntimeError, match="Conflicting account service scopes"):
        _install_scoped_tenant_role(session, None, connection)
    assert connection.calls == []


def test_recovery_url_rejects_login_role_and_other_database(signed_mode):
    from pydantic import SecretStr
    candidate = settings.model_copy(update={
        "APP_ENV":"development",
        "DATABASE_URL":"postgresql+psycopg://aqlyra_api_login:synthetic@localhost/aqlyra_stage",
        "TENANT_RLS_AUTH_DATABASE_URL":SecretStr(""),
        "TENANT_RLS_RECOVERY_DATABASE_URL":SecretStr(
            "postgresql+psycopg://aqlyra_auth_login:synthetic@localhost/aqlyra_stage"),
    })
    with pytest.raises(ValueError, match="designated service login"):
        candidate.validate_provider_configuration()
    candidate.TENANT_RLS_RECOVERY_DATABASE_URL = SecretStr(
        "postgresql+psycopg://aqlyra_recovery_login:synthetic@localhost/other_database")
    with pytest.raises(ValueError, match="designated service login"):
        candidate.validate_provider_configuration()


def test_ticket_pipeline_does_not_touch_dialect_discovery_pool_info():
    from app.database.session_ticket import _execute_pending, _take_pending, PendingTicket, _PENDING_KEY

    class DiscoveryConnection:
        @property
        def info(self):
            raise NotImplementedError("SQLAlchemy ad-hoc connection")

    connection = DiscoveryConnection()
    context = SimpleNamespace(root_connection=connection)
    assert _execute_pending(None, "select version()", None, context, pipeline=True) is None
    assert _take_pending(connection) is None
    pending = PendingTicket("test-only", "verified-subject")
    setattr(connection, _PENDING_KEY, pending)
    assert _take_pending(connection) is pending
    assert _take_pending(connection) is None
