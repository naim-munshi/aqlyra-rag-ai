"""Production readiness must validate the retained release schema.

The mock database raises for unexpected SQL. For the supported release heads,
readiness requires the core users/documents/pgvector schema, refresh sessions,
Agent Harness tables, and the retained Study Abroad tables and program-fit
columns. These tests keep those required schema contracts explicit.
"""
from types import SimpleNamespace

from app.config.settings import settings
from app.api.v1 import health as health_module


EXPECTED_HEAD = "c6d4a91e2f70"


class _Scalar:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value

    def scalar_one(self):
        return self.value


class _Database:
    def __init__(
        self,
        revision,
        *,
        core_schema_ready=True,
        refresh_sessions_ready=True,
        agent_tables_ready=True,
        study_tables_ready=True,
        study_fit_columns_ready=True,
    ):
        self.revision = revision
        self.core_schema_ready = core_schema_ready
        self.refresh_sessions_ready = refresh_sessions_ready
        self.agent_tables_ready = agent_tables_ready
        self.study_tables_ready = study_tables_ready
        self.study_fit_columns_ready = study_fit_columns_ready
        self.tenant_rls_ready = True
        self.closed = False

    def execute(self, query):
        sql = str(query)
        if "alembic_version" in sql:
            return _Scalar(self.revision)
        # Readiness RLS acceptance contains the names of all 20 private
        # tables, so it must be recognized before the ordinary Harness check.
        if "pg_policies" in sql:
            assert "relforcerowsecurity" in sql
            # The restricted login cannot resolve regprocedure in the identity schema.
            assert "n.nspname='aqlyra_identity' AND p.proname='current_tenant' AND p.pronargs=0" in sql
            assert "n.nspname='aqlyra_identity' AND p.proname='install_jwt' AND p.pronargs=1 AND p.proargtypes[0]='text'::regtype" in sql
            assert sql.count("p.prokind='f' AND NOT p.prosecdef AND NOT p.proretset AND p.prorettype='text'::regtype") == 2
            assert "n.nspname='auth' AND p.proname='user_id' AND p.pronargs=0" in sql
            return _Scalar(self.tenant_rls_ready)
        if all(name in sql for name in (
            "agent_runs", "agent_steps", "agent_daily_usage",
        )):
            return _Scalar(self.agent_tables_ready)
        if "refresh_sessions" in sql:
            return _Scalar(self.refresh_sessions_ready)
        if "applicant_facts" in sql and "requirements" in sql:
            return _Scalar(self.study_fit_columns_ready)
        if "to_regclass('public.study_cases')" in sql:
            return _Scalar(self.study_tables_ready)
        if "to_regclass('public.users')" in sql:
            return _Scalar(self.core_schema_ready)
        if "SELECT 1" in sql:
            return _Scalar(1)
        raise AssertionError("Unexpected SQL in readiness: " + sql)

    def close(self):
        self.closed = True


def _prepare(
    monkeypatch,
    tmp_path,
    *,
    revision=EXPECTED_HEAD,
    core_schema_ready=True,
    refresh_sessions_ready=True,
    agent_tables_ready=True,
    study_tables_ready=True,
    study_fit_columns_ready=True,
    tenant_rls_ready=True,
):
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    monkeypatch.setattr(settings, "UPLOAD_DIR", tmp_path)
    fake = _Database(
        revision,
        core_schema_ready=core_schema_ready,
        refresh_sessions_ready=refresh_sessions_ready,
        agent_tables_ready=agent_tables_ready,
        study_tables_ready=study_tables_ready,
        study_fit_columns_ready=study_fit_columns_ready,
    )
    fake.tenant_rls_ready = tenant_rls_ready
    monkeypatch.setattr(health_module, "engine", SimpleNamespace(connect=lambda: fake))
    return fake


def test_readiness_rejects_unmigrated_database(client, monkeypatch, tmp_path):
    db = _prepare(monkeypatch, tmp_path, revision=None)
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert response.json() == {"detail": "Service is not ready"}
    assert db.closed


def test_readiness_rejects_old_or_unreviewed_revision(client, monkeypatch, tmp_path):
    for revision in ("old_revision", "d4ec2f9b7860", "0bd6703bf8a4"):
        db = _prepare(monkeypatch, tmp_path, revision=revision)
        response = client.get("/api/v1/readiness")
        assert response.status_code == 503, revision
        assert db.closed


def test_readiness_accepts_refresh_session_head_with_study_schema(
    client, monkeypatch, tmp_path,
):
    db = _prepare(monkeypatch, tmp_path, revision="a1f8c6d2e904")
    response = client.get("/api/v1/readiness")
    assert response.status_code == 200
    assert response.json()["checks"]["database"] == "ready"
    assert db.closed


def test_readiness_accepts_agent_harness_head_with_study_schema(
    client, monkeypatch, tmp_path,
):
    db = _prepare(monkeypatch, tmp_path, revision=EXPECTED_HEAD)
    response = client.get("/api/v1/readiness")
    assert response.status_code == 200
    assert response.json()["checks"]["database"] == "ready"
    assert db.closed

def test_readiness_rejects_missing_study_abroad_tables(client, monkeypatch, tmp_path):
    db = _prepare(monkeypatch, tmp_path, study_tables_ready=False)
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert response.json() == {"detail": "Service is not ready"}
    assert db.closed


def test_readiness_rejects_missing_study_fit_columns(client, monkeypatch, tmp_path):
    db = _prepare(monkeypatch, tmp_path, study_fit_columns_ready=False)
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert response.json() == {"detail": "Service is not ready"}
    assert db.closed



def test_readiness_rejects_missing_core_schema(client, monkeypatch, tmp_path):
    db = _prepare(monkeypatch, tmp_path, core_schema_ready=False)
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert response.json() == {"detail": "Service is not ready"}
    assert db.closed


def test_readiness_rejects_missing_refresh_session_schema(
    client, monkeypatch, tmp_path,
):
    db = _prepare(monkeypatch, tmp_path, refresh_sessions_ready=False)
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert response.json() == {"detail": "Service is not ready"}
    assert db.closed


def test_readiness_rejects_missing_agent_harness_schema(
    client, monkeypatch, tmp_path,
):
    db = _prepare(
        monkeypatch, tmp_path, agent_tables_ready=False,
    )
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert response.json() == {"detail": "Service is not ready"}
    assert db.closed


def test_readiness_still_rejects_unreviewed_future_revision(
    client, monkeypatch, tmp_path,
):
    db = _prepare(monkeypatch, tmp_path, revision="unreviewed_future_head")
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert db.closed


def test_render_git_sha_readiness_metadata_is_validated(
    client, monkeypatch, tmp_path,
):
    expected = "a" * 40
    _prepare(monkeypatch, tmp_path)
    monkeypatch.setenv("RENDER_GIT_COMMIT", expected)
    response = client.get("/api/v1/readiness")
    assert response.status_code == 200
    assert response.json()["deployment_git_sha"] == expected
    assert "deployment_git_sha" not in client.get("/api/v1/health").json()


def test_bad_render_git_sha_does_not_leak_environment_text(
    client, monkeypatch, tmp_path,
):
    _prepare(monkeypatch, tmp_path)
    bad_value = "PRIVATE-SECRET-OR-OTHER-UNTRUSTED-ENVIRONMENT-DATA"
    monkeypatch.setenv("RENDER_GIT_COMMIT", bad_value)
    response = client.get("/api/v1/readiness")
    assert response.status_code == 200
    assert "deployment_git_sha" not in response.json()
    assert bad_value not in response.text


def test_tenant_rls_readiness_requires_trusted_neon_identity_and_force_rls(
    client, monkeypatch, tmp_path,
):
    monkeypatch.setattr(settings, "TENANT_RLS_ENABLED", True)
    monkeypatch.setattr(settings, "TENANT_RLS_NEON_JWT_ENABLED", True)
    db = _prepare(monkeypatch, tmp_path, tenant_rls_ready=True)
    response = client.get("/api/v1/readiness")
    assert response.status_code == 200
    assert db.closed


def test_tenant_rls_readiness_rejects_missing_force_rls_or_identity(
    client, monkeypatch, tmp_path,
):
    monkeypatch.setattr(settings, "TENANT_RLS_ENABLED", True)
    monkeypatch.setattr(settings, "TENANT_RLS_NEON_JWT_ENABLED", True)
    db = _prepare(monkeypatch, tmp_path, tenant_rls_ready=False)
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert db.closed
