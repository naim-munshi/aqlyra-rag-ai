"""Measure the unchanged signed-RLS gate from a real network client.

ONLY the dedicated synthetic Neon rehearsal endpoint is permitted.
The existing signed 40-document/1,000-chunk fixture must be installed first.
This command does not create schema, alter roles, deploy, or change live data.
It never logs credentials, signing keys, user IDs, or raw query results.

Run from backend: python -m evaluation.rls_provider_benchmark
Supply AQ_RLS_REHEARSAL_OWNER_URL, AQ_RLS_REHEARSAL_API_URL and
AQ_RLS_REHEARSAL_KEY_HEX securely in the runner environment, never in Git.
"""
import json
import os
import re
import secrets
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from evaluation.rls_latency import measure_count_latency

HOSTS = frozenset({
    "ep-purple-cell-bi2j6ga8.c-5.ap-southeast-1.aws.neon.tech",
    "ep-purple-cell-bi2j6ga8-pooler.c-5.ap-southeast-1.aws.neon.tech",
})
DATABASE = "aqlyra_rls_test"


def guarded_url(value, username):
    try:
        url = make_url(value)
        safe = (
            url.drivername in ("postgresql","postgresql+psycopg")
            and url.host in HOSTS and url.database == DATABASE
            and url.username == username and bool(url.password)
            and url.port in (None,5432)
            and url.query.get("sslmode") == "verify-full"
            and set(url.query) <= {"sslmode","sslrootcert","channel_binding","connect_timeout"}
        )
    except Exception:
        safe = False
    if not safe:
        raise ValueError("Only the dedicated TLS-verified rehearsal database is allowed")
    return url.set(drivername="postgresql+psycopg")


def main():
    stage = "configuration"
    owner_engine = tenant_engine = None
    try:
        owner = guarded_url(os.environ["AQ_RLS_REHEARSAL_OWNER_URL"],"rehearsal_owner")
        tenant = guarded_url(os.environ["AQ_RLS_REHEARSAL_API_URL"],"aqlyra_api_login")
        key = os.environ["AQ_RLS_REHEARSAL_KEY_HEX"]
        if owner.host != tenant.host or not re.fullmatch(r"[0-9a-fA-F]{64}",key):
            raise ValueError("Matched endpoint and independent key required")
        if os.environ.get("APP_ENV","").strip().lower() == "production":
            raise ValueError("Production process is forbidden")
        # The only app engine is the validated restricted rehearsal login.
        os.environ.update(APP_ENV="development", DATABASE_URL=tenant.render_as_string(hide_password=False),
                          SECRET_KEY=secrets.token_hex(32), TENANT_RLS_ENABLED="true",
                          TENANT_RLS_SIGNED_ASSERTIONS="true", TENANT_ASSERTION_KEY_HEX=key,
                          EMBEDDING_PROVIDER="deterministic", LLM_PROVIDER="deterministic")
        from app.database.connection import bind_authenticated_tenant

        stage = "catalog"
        options = dict(pool_size=1,max_overflow=0,pool_timeout=5,pool_pre_ping=True,
                       hide_parameters=True,connect_args={"connect_timeout":5})
        owner_engine = create_engine(owner,**options)
        tenant_engine = create_engine(tenant,**options)
        audit = Path(__file__).resolve().parents[1] / "security/rls/tenant_isolation_catalog_audit.sql"
        with tenant_engine.connect() as raw:
            if raw.execute(text("SELECT current_database(),session_user")).one() != (DATABASE,"aqlyra_api_login"):
                raise RuntimeError("Unexpected restricted login")
            catalog = raw.execute(text(audit.read_text())).mappings().one()
            if catalog["trusted_catalog_shape_met"] is not True or catalog["forced_private_tables"] != 20:
                raise RuntimeError("Signed schema not installed or catalog drift")
        stage = "fixture"
        with owner_engine.connect() as raw:
            if raw.execute(text("SELECT current_database(),session_user")).one() != (DATABASE,"rehearsal_owner"):
                raise RuntimeError("Unexpected rehearsal owner")
            rows = raw.execute(text("SELECT id,email FROM public.users ORDER BY id")).all()
            if len(rows) != 2 or any(str(UUID(row.id)) != row.id or row.email != row.id+"@example.com" for row in rows):
                raise RuntimeError("Not the expected synthetic identities")
            subjects = tuple(row.id for row in rows)
            shape = raw.execute(text("SELECT (SELECT count(*) FROM public.documents),"
                                     "(SELECT count(*) FROM public.document_chunks),"
                                     "(SELECT count(*) FROM public.embedding_records)")).one()
            if shape != (40,1000,40):
                raise RuntimeError("Not the expected synthetic fixture size")
        stage = "isolation"
        for subject in subjects:
            with Session(tenant_engine) as session:
                bind_authenticated_tenant(session,subject)
                if session.execute(text("SELECT id FROM public.users")).scalars().all() != [subject]:
                    raise RuntimeError("Tenant isolation failed")
                if session.execute(text("SELECT count(*) FROM public.document_chunks")).scalar_one() != 500:
                    raise RuntimeError("Tenant chunk isolation failed")
        stage = "measurement"
        report = measure_count_latency(owner_engine,tenant_engine,subjects,bind_authenticated_tenant)
        report.update(environment="neon_synthetic_provider_network",transaction_setup_sql_calls=2,
                      synthetic_documents=40,synthetic_chunks=1000,
                      client_pool_pre_ping=True,production_approved=False)
        print("RLS_PROVIDER_EVIDENCE "+json.dumps(report,sort_keys=True),flush=True)
        return 0 if report["performance_gate_met"] else 2
    except Exception:
        # Exception text from DB/network libraries can contain secrets.
        print("RLS_PROVIDER_BLOCKED stage="+stage,flush=True)
        return 1
    finally:
        for engine in (tenant_engine,owner_engine):
            if engine is not None:
                engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
