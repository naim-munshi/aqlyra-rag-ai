"""Read-only disposable PostgreSQL pipeline experiment; never runtime code.

Use exact v1 transaction guard and external signer, then queue the existing
assertion installer and the single original count query. No new DB functions,
grants, key formats, security policy or release gate. Only authenticated
count results are returned to the caller. Do not generalize to write SQL.
"""
from types import SimpleNamespace
from time import perf_counter

from sqlalchemy.orm import Session

from evaluation.rls_latency import COUNT_QUERY, percentile

_INSTALL = "SELECT aqlyra_identity.install_assertion(:assertion)"
_COUNT = str(COUNT_QUERY).replace(":subject", "%s")


class _CountProbe:
    def __init__(self, connection, subject, *, pipeline, override=None):
        self.connection = connection
        self.subject = subject
        self.pipeline = pipeline
        self.override = override
        self.count = None
        self.assertion = None

    def execute(self, statement, parameters=None):
        if str(statement) != _INSTALL:
            return self.connection.execute(statement, parameters)
        if self.assertion is not None:
            raise RuntimeError("Unexpected second assertion install")
        self.assertion = parameters["assertion"]
        assertion = self.override(self.assertion) if self.override else self.assertion
        driver = self.connection.connection.driver_connection
        # Same checked-out DBAPI connection and transaction as the real guard.
        with driver.cursor() as install, driver.cursor() as count:
            if self.pipeline:
                with driver.pipeline() as pipe:
                    install.execute("SELECT aqlyra_identity.install_assertion(%s)", (assertion,))
                    count.execute(_COUNT, (self.subject,))
                    pipe.sync()
                verified = install.fetchone()[0]
                self.count = count.fetchone()[0]
            else:
                install.execute("SELECT aqlyra_identity.install_assertion(%s)", (assertion,))
                verified = install.fetchone()[0]
                if verified is not None:
                    count.execute(_COUNT, (self.subject,))
                    self.count = count.fetchone()[0]
        return SimpleNamespace(scalar_one_or_none=lambda: verified)


def measure_pipeline_probe(owner_engine, tenant_engine, subjects, bind_tenant, install_scope):
    """Run only inside existing committed disposable two-account CI fixture."""
    if len(subjects) != 2 or subjects[0] == subjects[1]:
        raise ValueError("Two distinct synthetic subjects required")

    def restricted(subject, query_subject, pipeline, override=None, denied=False):
        with tenant_engine.connect() as raw, Session() as session:
            bind_tenant(session, subject)
            probe = _CountProbe(raw, query_subject, pipeline=pipeline, override=override)
            try:
                # Actual frozen application hook; first exchange unchanged.
                install_scope(session, None, probe)
            except RuntimeError as exc:
                if not denied or str(exc) != "Database tenant assertion verification failed":
                    raise
                if probe.count != 0:
                    raise AssertionError("Rejected assertion did not fail closed") from exc
                return None
            if denied:
                raise AssertionError("Invalid or replayed assertion accepted")
            expected = 500 if subject == query_subject else 0
            if probe.count != expected:
                raise AssertionError("Unexpected tenant count")
            return probe.assertion

    one, two = subjects
    # Same-tenant read works, foreign read returns zero. Both pooled
    # transactions close/rollback; captured synthetic assertion is local only.
    prior = restricted(one, one, True)
    restricted(two, one, True)
    restricted(one, one, True, override=lambda _: prior, denied=True)
    restricted(two, one, True, override=lambda _: prior, denied=True)
    restricted(one, one, True, override=lambda value: value[:-1] + ("1" if value[-1] == "0" else "0"), denied=True)
    # Confirm recovery after rejected assertion, not poisoning subsequent checkout.
    restricted(two, two, True)

    samples = {key: [] for key in ("owner", "sequential", "pipeline")}
    for i in range(48):
        subject = subjects[(i // 6) % 2]
        # Rotate balanced order across three arms, same warmed pools.
        keys = tuple(samples)
        order = keys[i % 3:] + keys[:i % 3]
        for arm in order:
            started = perf_counter()
            if arm == "owner":
                with owner_engine.connect() as raw:
                    # SQLAlchemy starts transaction on this first real query;
                    # use the original owner baseline exactly, no artificial waits.
                    if raw.execute(COUNT_QUERY, {"subject": subject}).scalar_one() != 500:
                        raise AssertionError("Unexpected baseline count")
            else:
                restricted(subject, subject, arm == "pipeline")
            elapsed = (perf_counter() - started) * 1000
            if i >= 12:
                samples[arm].append(elapsed)
    result = {arm: {"p50": percentile(values, .5), "p95": percentile(values, .95)}
              for arm, values in samples.items()}
    result["pipeline_vs_owner_p95_pct"] = round((result["pipeline"]["p95"] / max(result["owner"]["p95"], .001) - 1) * 100, 2)
    result["pipeline_vs_sequential_p95_pct"] = round((result["pipeline"]["p95"] / max(result["sequential"]["p95"], .001) - 1) * 100, 2)
    result.update(samples_per_arm=36, warmups_per_arm=12,
                  invalid_replay_foreign_read_denied=True,
                  runtime_changed=False, production_approved=False,
                  not_a_release_gate=True,
                  environment="disposable_local_read_only_pipeline_probe")
    return result
