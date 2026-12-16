"""Offline guards for the optional dedicated Neon benchmark."""
import pytest

from evaluation.rls_provider_benchmark import DATABASE, HOSTS, guarded_url
from evaluation.rls_latency import percentile


def test_provider_guard_accepts_only_explicit_rehearsal_endpoint():
    for host in HOSTS:
        url = guarded_url(f"postgresql://aqlyra_api_login:synthetic@{host}/{DATABASE}?sslmode=verify-full",
                          "aqlyra_api_login")
        assert url.drivername == "postgresql+psycopg"
        assert url.database == DATABASE


@pytest.mark.parametrize("value",[
    "postgresql://aqlyra_api_login:synthetic@localhost/aqlyra_rls_test?sslmode=verify-full",
    "postgresql://aqlyra_api_login:synthetic@ep-purple-cell-bi2j6ga8.c-5.ap-southeast-1.aws.neon.tech/neondb?sslmode=verify-full",
    "postgresql://rehearsal_owner:synthetic@ep-purple-cell-bi2j6ga8.c-5.ap-southeast-1.aws.neon.tech/aqlyra_rls_test?sslmode=verify-full",
    "postgresql://aqlyra_api_login:synthetic@ep-purple-cell-bi2j6ga8.c-5.ap-southeast-1.aws.neon.tech/aqlyra_rls_test?sslmode=require",
    "postgresql://aqlyra_api_login:synthetic@ep-purple-cell-bi2j6ga8.c-5.ap-southeast-1.aws.neon.tech/aqlyra_rls_test?sslmode=verify-full&host=other.example",
])
def test_provider_guard_rejects_wrong_target_or_tls(value):
    with pytest.raises(ValueError,match="dedicated"):
        guarded_url(value,"aqlyra_api_login")


def test_original_nearest_rank_quantile():
    assert percentile(list(range(1,31)),.95)==29


@pytest.mark.parametrize("signed,expected", [(1199999,True),(1200000,True),(1200001,False)])
def test_exact_latency_gate_does_not_round_to_pass(signed, expected):
    from evaluation.rls_latency import summarize_count_samples
    report = summarize_count_samples({"baseline_ms":[1000000]*30, "signed_ms":[signed]*30})
    assert report["performance_gate_met"] is expected
    assert report["regression_over_20_pct"] is not expected
    assert report["p95_exact_ns"]["signed_ms"] == signed


@pytest.mark.parametrize("bad", [[0]*30, [1]*29, [1.0]*30, [True]*30, [-1]*30])
def test_exact_latency_gate_rejects_incomplete_or_invalid_measurements(bad):
    from evaluation.rls_latency import summarize_count_samples
    with pytest.raises(ValueError,match="30 positive"):
        summarize_count_samples({"baseline_ms":bad, "signed_ms":[1]*30})


def test_exact_latency_gate_nearest_rank_ignores_only_largest_sample():
    from evaluation.rls_latency import summarize_count_samples
    report = summarize_count_samples({
        "baseline_ms":[1_000_000]*29+[9_000_000],
        "signed_ms":[1_200_000]*29+[99_000_000],
    })
    assert report["performance_gate_met"] is True
    assert report["p95_exact_ns"] == {"baseline_ms":1_000_000,"signed_ms":1_200_000}


def test_provider_runner_cannot_silently_use_failed_ticket_protocol():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "evaluation/rls_provider_benchmark.py").read_text()
    assert 'TENANT_RLS_SESSION_TICKETS="false"' in source
    assert 'TENANT_RLS_SESSION_TICKET_PIPELINE="false"' in source


@pytest.mark.parametrize("failure", [None, "rotation", "rollback", "drift"])
def test_rotation_runner_checks_actual_catalog_even_on_failure(monkeypatch, capsys, failure):
    """Exercise success and failure control flow without a DB or credentials."""
    from contextlib import nullcontext
    from types import SimpleNamespace
    from evaluation import rls_provider_rotation_rollback as runner

    events = []
    host = next(host for host in HOSTS if "-pooler" not in host)
    for username, name in (
        ("rehearsal_owner", "AQ_RLS_REHEARSAL_OWNER_URL"),
        ("aqlyra_api_login", "AQ_RLS_REHEARSAL_API_URL"),
    ):
        monkeypatch.setenv(name, f"postgresql://{username}:synthetic@{host}/{DATABASE}?sslmode=verify-full")
    monkeypatch.setenv("AQ_RLS_ROTATION_ROLLBACK_ONLY", "REVIEWED-SYNTHETIC-ROLLBACK")
    monkeypatch.setenv("APP_ENV", "development")
    old = {"strict": False}
    new = {"strict": True}
    old_oids = {name: i+10 for i, name in enumerate(runner.DEFINER_OWNERS)}
    new_oids = {name: i+20 for i, name in enumerate(runner.DEFINER_OWNERS)}
    rotated = False

    class Raw:
        def execution_options(self, **kwargs):
            return nullcontext(self)

        def begin(self):
            return SimpleNamespace(rollback=self.rollback)

        def rollback(self):
            events.append("rollback")
            if failure == "rollback":
                raise RuntimeError("synthetic rollback error")

        def exec_driver_sql(self, sql):
            pass

        def execute(self, statement):
            sql = str(statement)
            if sql.startswith("SELECT current_database()"):
                return SimpleNamespace(one=lambda: (DATABASE, "rehearsal_owner", "rehearsal_owner"))
            if sql.startswith("SELECT (SELECT count(*)"):
                return SimpleNamespace(one=lambda: (2,40,1000,40,2))
            return SimpleNamespace(mappings=lambda: SimpleNamespace(one=lambda: new if rotated else old))

    class Engine:
        def __init__(self, name):
            self.name = name

        def connect(self):
            return Raw()

        def dispose(self):
            events.append("dispose-" + self.name)

    monkeypatch.setattr(runner, "create_engine", lambda url, **kw: Engine(url.username))
    monkeypatch.setattr(runner, "projected_api_audit", lambda audit: "projection")
    monkeypatch.setattr(runner, "_role_oids", lambda raw: new_oids if rotated else old_oids)
    monkeypatch.setattr(runner, "verify_rotation_delta", lambda before, after: None)

    def read_api(engine, audit):
        events.append("read-api")
        if events.count("read-api") == 2 and failure == "drift":
            return new, new_oids
        return old, old_oids

    def rotate(raw, canonical, **kwargs):
        nonlocal rotated
        events.append("rotate")
        rotated = True
        if failure == "rotation":
            raise RuntimeError("synthetic rotation failure")

    monkeypatch.setattr(runner, "_read_real_api", read_api)
    monkeypatch.setattr(runner, "rotate_existing_definer_owners", rotate)
    assert runner.main() == (0 if failure is None else 1)
    output = capsys.readouterr().out
    assert events[:5] == ["read-api", "rotate", "rollback", "dispose-rehearsal_owner", "read-api"]
    assert ("RLS_PROVIDER_OWNER_ROTATION_ROLLBACK_EVIDENCE" in output) == (failure is None)
    if failure == "rotation":
        assert "actual_catalog_restored=true rollback_completed=true" in output
    elif failure == "rollback":
        assert "actual_catalog_restored=true rollback_completed=false" in output
    elif failure == "drift":
        assert "stage=actual restricted rollback verification" in output
