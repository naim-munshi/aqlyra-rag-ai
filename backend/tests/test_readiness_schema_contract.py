"""The API is ready only when the exact full-release schema is present."""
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
        core_schema,
        *,
        full_schema=True,
        fit_columns=True,
        agent_schema=True,
        refresh_sessions=True,
    ):
        self.revision = revision
        self.core_schema = core_schema
        self.full_schema = full_schema
        self.fit_columns = fit_columns
        self.agent_schema = agent_schema
        self.refresh_sessions = refresh_sessions
        self.closed = False

    def execute(self, query):
        sql = str(query)
        if "alembic_version" in sql:
            return _Scalar(self.revision)
        if "refresh_sessions" in sql:
            return _Scalar(self.refresh_sessions)
        if "agent_runs" in sql:
            return _Scalar(self.agent_schema)
        if "information_schema.columns" in sql:
            return _Scalar(self.fit_columns)
        if "study_cases" in sql:
            return _Scalar(self.full_schema)
        if "pg_extension" in sql or "public.users" in sql:
            return _Scalar(self.core_schema)
        if "SELECT 1" in sql:
            return _Scalar(1)
        raise AssertionError("Unexpected SQL in readiness")

    def close(self):
        self.closed = True


def _prepare(
    monkeypatch,
    tmp_path,
    *,
    revision,
    core_schema,
    full_schema=True,
    fit_columns=True,
    agent_schema=True,
    refresh_sessions=True,
):
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    monkeypatch.setattr(settings, "UPLOAD_DIR", tmp_path)
    fake = _Database(
        revision,
        core_schema,
        full_schema=full_schema,
        fit_columns=fit_columns,
        agent_schema=agent_schema,
        refresh_sessions=refresh_sessions,
    )
    monkeypatch.setattr(health_module, "SessionLocal", lambda: fake)
    return fake


def test_readiness_rejects_unmigrated_database(client, monkeypatch, tmp_path):
    db = _prepare(monkeypatch, tmp_path, revision=None, core_schema=True)
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert response.json() == {"detail": "Service is not ready"}
    assert db.closed


def test_readiness_rejects_the_pre_refresh_agent_harness_head(client, monkeypatch, tmp_path):
    db = _prepare(
        monkeypatch, tmp_path,
        revision="f6a9b2c4d8e1",
        core_schema=True,
        refresh_sessions=False,
    )
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert db.closed


def test_readiness_rejects_missing_pgvector_or_core_tables(client, monkeypatch, tmp_path):
    db = _prepare(
        monkeypatch, tmp_path,
        revision=EXPECTED_HEAD,
        core_schema=False,
    )
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert db.closed


def test_readiness_requires_exact_current_schema_revision(client, monkeypatch, tmp_path):
    db = _prepare(
        monkeypatch, tmp_path,
        revision="unreviewed_future_head",
        core_schema=True,
    )
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert db.closed


def test_readiness_rejects_missing_study_abroad_tables(client, monkeypatch, tmp_path):
    db = _prepare(
        monkeypatch, tmp_path,
        revision=EXPECTED_HEAD,
        core_schema=True,
        full_schema=False,
    )
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert db.closed


def test_readiness_rejects_missing_study_fit_columns(client, monkeypatch, tmp_path):
    db = _prepare(
        monkeypatch, tmp_path,
        revision=EXPECTED_HEAD,
        core_schema=True,
        fit_columns=False,
    )
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert db.closed


def test_readiness_rejects_missing_agent_harness_tables(client, monkeypatch, tmp_path):
    db = _prepare(
        monkeypatch, tmp_path,
        revision=EXPECTED_HEAD,
        core_schema=True,
        agent_schema=False,
    )
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert db.closed


def test_readiness_rejects_missing_persistent_refresh_session_schema(client, monkeypatch, tmp_path):
    db = _prepare(
        monkeypatch, tmp_path,
        revision=EXPECTED_HEAD,
        core_schema=True,
        refresh_sessions=False,
    )
    response = client.get("/api/v1/readiness")
    assert response.status_code == 503
    assert db.closed


def test_readiness_accepts_only_the_complete_release_schema(client, monkeypatch, tmp_path):
    db = _prepare(
        monkeypatch, tmp_path,
        revision=EXPECTED_HEAD,
        core_schema=True,
    )
    response = client.get("/api/v1/readiness")
    assert response.status_code == 200
    assert response.json()["checks"]["database"] == "ready"
    assert db.closed


def test_render_git_sha_readiness_metadata_is_validated(client, monkeypatch, tmp_path):
    expected = "a" * 40
    _prepare(
        monkeypatch, tmp_path,
        revision=EXPECTED_HEAD,
        core_schema=True,
    )
    monkeypatch.setenv("RENDER_GIT_COMMIT", expected)
    response = client.get("/api/v1/readiness")
    assert response.status_code == 200
    assert response.json()["deployment_git_sha"] == expected
    assert "deployment_git_sha" not in client.get("/api/v1/health").json()


def test_bad_render_git_sha_does_not_leak_environment_text(client, monkeypatch, tmp_path):
    _prepare(
        monkeypatch, tmp_path,
        revision=EXPECTED_HEAD,
        core_schema=True,
    )
    bad_value = "PRIVATE-SECRET-OR-OTHER-UNTRUSTED-ENVIRONMENT-DATA"
    monkeypatch.setenv("RENDER_GIT_COMMIT", bad_value)
    response = client.get("/api/v1/readiness")
    assert response.status_code == 200
    assert "deployment_git_sha" not in response.json()
    assert bad_value not in response.text
