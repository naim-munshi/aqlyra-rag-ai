"""Native pg_session_jwt acceptance. Only --local provisions a fresh CI fixture."""
import argparse
import json
import os
import secrets
import time
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app import models  # noqa: F401 - register tables
from app.config.settings import settings
from app.database.base import Base
from app.database.connection import (
    bind_authenticated_tenant, clear_neon_jwt_backend, initialize_neon_jwt_backend,
)
from app.database.role_guard import V1_GUARD_SQL
from app.database.tenant_jwt import create_tenant_db_jwt, neon_jwk_startup_options
from evaluation.rls_latency import measure_count_latency

LOCAL = "postgresql+psycopg://postgres@127.0.0.1:55432/native_rls_test"
RLS = Path(__file__).resolve().parents[1] / "security" / "rls"


def require(condition, stage):
    if not condition:
        raise RuntimeError(stage)


def seed(owner, password):
    from psycopg import sql

    with owner.begin() as db:
        require(db.execute(text(
            "SELECT current_database()='native_rls_test' AND session_user='postgres' "
            "AND inet_server_addr()='127.0.0.1'::inet AND inet_server_port()=55432 "
            "AND NOT EXISTS (SELECT FROM public.users)"
        )).scalar_one(), "unexpected local database")
        with db.connection.driver_connection.cursor() as cursor:
            for filename in ("trusted_tenant_identity.sql", "tenant_runtime_policies.sql"):
                cursor.execute((RLS / filename).read_text(encoding="utf8"), prepare=False)
            cursor.execute(sql.SQL("ALTER ROLE aqlyra_api_login PASSWORD {}").format(sql.Literal(password)))
        tables = Base.metadata.tables
        for _ in range(2):
            uid = str(uuid4())
            db.execute(tables["users"].insert(), dict(
                id=uid, email=uid+"@example.com", username=uid[:20], hashed_password="disabled"))
            for _ in range(20):
                doc = str(uuid4())
                digest = sha256(doc.encode()).hexdigest()
                db.execute(tables["documents"].insert(), dict(
                    id=doc, user_id=uid, original_filename="synthetic.txt", stored_filename=doc+".txt",
                    storage_path="synthetic/"+doc, content_type="text/plain", file_extension="txt",
                    file_size=10, checksum_sha256=digest))
                rows = [dict(id=str(uuid4()), document_id=doc, chunk_index=i, source_label="synthetic",
                             content="synthetic", embedding_content="synthetic",
                             content_hash=sha256(f"{doc}-{i}".encode()).hexdigest()) for i in range(25)]
                db.execute(tables["document_chunks"].insert(), rows)
                db.execute(tables["embedding_records"].insert(), dict(
                    id=str(uuid4()), chunk_id=rows[0]["id"], provider_name="synthetic",
                    model_name="synthetic", embedding=[1.0]+[0.0]*383, content_hash=digest))
        for table in ("documents", "document_chunks"):
            db.exec_driver_sql("ANALYZE public." + table)


def verify(engine, subjects):
    install = text("SELECT aqlyra_identity.install_jwt(:token)")
    current = text("SELECT auth.user_id()")
    pid = None
    first = None
    for index, uid in enumerate((*subjects, subjects[0])):
        with engine.connect() as db:
            backend = db.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
            require(pid is None or pid == backend, "pool did not reuse physical backend")
            pid = backend
            require(tuple(db.execute(V1_GUARD_SQL).one()) == (True, "aqlyra_tenant_runtime"), "role guard")
            require(db.execute(current).scalar_one() is None, "stale identity")
            token = create_tenant_db_jwt(uid)
            require(db.execute(install, {"token": token}).scalar_one() == uid, "subject")
            # Check owners on a reused plan, even when both counts match.
            if index == 0:
                db.exec_driver_sql(
                    "PREPARE aqlyra_check_owners AS "
                    "SELECT d.user_id, count(*) FROM public.document_chunks c "
                    "JOIN public.documents d ON d.id=c.document_id GROUP BY d.user_id"
                )
            require(db.exec_driver_sql("EXECUTE aqlyra_check_owners").all()
                    == [(uid, 500)], "prepared statement crossed subjects")
            if index == 2:
                db.exec_driver_sql("DEALLOCATE aqlyra_check_owners")
            if index == 0:
                first = token
            if index == 1:
                for reason, invalid in (
                    ("replay", first),
                    ("wrong key", create_tenant_db_jwt(uid, key_hex=secrets.token_hex(32))),
                    ("expired", create_tenant_db_jwt(uid, now=int(time.time())-600)),
                ):
                    with db.begin_nested() as sp:
                        try:
                            db.execute(install, {"token": invalid})
                        except DBAPIError as exc:
                            require(not exc.connection_invalidated and exc.orig.sqlstate == "23514",
                                    "unexpected database error for " + reason)
                            sp.rollback()
                        else:
                            raise RuntimeError(reason + " accepted")
                    require(db.execute(current).scalar_one() == uid, "subject drift")
            if index == 0:
                db.commit()
            else:
                db.rollback()
    for uid in subjects:
        with Session(engine) as session:
            bind_authenticated_tenant(session, uid)
            require(session.execute(text("SELECT id FROM public.users")).scalars().all() == [uid], "users")
            require(session.execute(text("SELECT count(*) FROM public.document_chunks")).scalar_one() == 500,
                    "chunks")
    print("NATIVE_JWT_PASS valid wrong-key expiry older-jti commit rollback same-backend isolation prepared-owner", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--local", action="store_true")
    args = parser.parse_args()
    if args.local:
        require(os.getenv("GITHUB_ACTIONS") == "true" and os.environ["DATABASE_URL"] == LOCAL,
                "only disposable CI loopback permitted")
        owner_url = make_url(LOCAL)
        password = secrets.token_hex(24)
        api_url = owner_url.set(username="aqlyra_api_login", password=password)
        key = secrets.token_hex(32)
    else:
        owner_url = make_url(os.environ["AQ_RLS_REHEARSAL_OWNER_URL"])
        api_url = make_url(os.environ["AQ_RLS_REHEARSAL_API_URL"])
        for url, login in ((owner_url, "rehearsal_owner"), (api_url, "aqlyra_api_login")):
            require(url.host == "ep-purple-cell-bi2j6ga8.c-5.ap-southeast-1.aws.neon.tech"
                    and url.port in (None, 5432) and url.database == "aqlyra_rls_test"
                    and url.username == login and url.password
                    and url.drivername in ("postgresql", "postgresql+psycopg")
                    and url.query.get("sslmode") == "verify-full"
                    and set(url.query) <= {"sslmode", "sslrootcert", "channel_binding", "connect_timeout"},
                    "direct synthetic rehearsal only")
        key = os.environ["AQ_RLS_REHEARSAL_KEY_HEX"]
    options = dict(pool_pre_ping=True, pool_size=1, max_overflow=0, hide_parameters=True)
    owner = create_engine(owner_url.set(drivername="postgresql+psycopg"), **options)
    tenant = create_engine(api_url.set(drivername="postgresql+psycopg"), **options,
                           connect_args={"options": neon_jwk_startup_options(key)})
    event.listen(tenant, "connect", initialize_neon_jwt_backend)
    event.listen(tenant, "checkin", clear_neon_jwt_backend)
    try:
        if args.local:
            seed(owner, password)
        with owner.connect() as db:
            subjects = tuple(db.exec_driver_sql(
                "SELECT id FROM public.users WHERE email=id||'@example.com' ORDER BY id").scalars())
            require(len(subjects) == 2 and tuple(db.exec_driver_sql(
                "SELECT (SELECT count(*) FROM users),(SELECT count(*) FROM documents),"
                "(SELECT count(*) FROM document_chunks),(SELECT count(*) FROM embedding_records)"
            ).one()) == (2, 40, 1000, 40), "fixture shape")
        settings.TENANT_RLS_ENABLED = True
        settings.TENANT_RLS_NEON_JWT_ENABLED = True
        settings.TENANT_RLS_NEON_JWT_PRIVATE_KEY_HEX = SecretStr(key)
        verify(tenant, subjects)
        report = measure_count_latency(owner, tenant, subjects, bind_authenticated_tenant)
        report.update(hosted_neon=not args.local, production_approved=False)
        print("RLS_NATIVE_LATENCY", json.dumps(report, sort_keys=True), flush=True)
        return 0 if report["performance_gate_met"] else 2
    finally:
        tenant.dispose()
        owner.dispose()


if __name__ == "__main__":
    if "--local" in __import__("sys").argv:
        raise SystemExit(main())
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit("Native rehearsal blocked. No credentials or database errors logged.") from None
