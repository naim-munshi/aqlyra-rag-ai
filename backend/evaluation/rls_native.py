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


def install_pin(cursor, key):
    from psycopg import sql

    public_key = neon_jwk_startup_options(key).partition("=")[2]
    require(set(json.loads(public_key)) == {"kty", "crv", "x"}, "public JWK only")
    template = (RLS / "pinned_identity.sql").read_text(encoding="utf8")
    cursor.execute(sql.SQL(template).format(jwk=sql.Literal(public_key)), prepare=False)


def seed(owner, password, *, pin_key=None, rehearsal=False):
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
            if pin_key is not None:
                install_pin(cursor, pin_key)
            cursor.execute(sql.SQL("ALTER ROLE aqlyra_api_login PASSWORD {}").format(sql.Literal(password)))
        if rehearsal:
            require(pin_key is not None, "pin required")
            db.rollback()
            return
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
            require(session.execute(text(
                "SELECT count(*) FROM pg_catalog.pg_prepared_statements "
                "WHERE NOT from_sql AND (statement LIKE 'WITH allowed AS MATERIALIZED%' "
                "OR statement LIKE 'SELECT aqlyra_identity.install_jwt(%')"
            )).scalar_one() == 0, "unexpected named transaction setup")
    print("NATIVE_JWT_PASS valid wrong-key expiry older-jti commit rollback same-backend isolation prepared-owner", flush=True)


def local_owner_index(owner, tenant, subjects):
    """CI-only comparison on the disposable fixture, never installed on Neon."""
    require(os.getenv("GITHUB_ACTIONS") == "true" and owner.url == make_url(LOCAL),
            "unexpected local index target")
    tenant.dispose()
    with owner.begin() as db:
        require(db.exec_driver_sql(
            "SELECT current_database()='native_rls_test' AND session_user='postgres' "
            "AND inet_server_addr()='127.0.0.1'::inet AND inet_server_port()=55432"
        ).scalar_one(), "non-local experiment")
        ddl = """
            ALTER TABLE public.document_chunks ADD COLUMN tenant_id varchar;
            UPDATE public.document_chunks c SET tenant_id=d.user_id
                FROM public.documents d WHERE d.id=c.document_id;
            ALTER TABLE public.documents ADD CONSTRAINT ci_document_owner UNIQUE (user_id,id);
            ALTER TABLE public.document_chunks
                ALTER COLUMN tenant_id SET NOT NULL,
                ALTER COLUMN tenant_id SET DEFAULT aqlyra_identity.current_tenant(),
                ADD CONSTRAINT ci_chunk_owner FOREIGN KEY (tenant_id,document_id)
                    REFERENCES public.documents(user_id,id) ON DELETE CASCADE;
            CREATE INDEX ci_chunks_by_owner ON public.document_chunks(tenant_id,document_id)
                INCLUDE (document_unit_id);
            ALTER POLICY aqlyra_tenant_scope ON public.document_chunks
            USING (
                tenant_id = (SELECT aqlyra_identity.current_tenant())
                AND (document_unit_id IS NULL OR EXISTS (
                    SELECT 1 FROM public.document_units u
                    WHERE u.id=document_chunks.document_unit_id
                      AND u.document_id=document_chunks.document_id))
            )
            WITH CHECK (
                tenant_id = (SELECT aqlyra_identity.current_tenant())
                AND document_id IN (SELECT d.id FROM public.documents d
                                    WHERE d.user_id=(SELECT aqlyra_identity.current_tenant()))
                AND (document_unit_id IS NULL OR EXISTS (
                    SELECT 1 FROM public.document_units u
                    WHERE u.id=document_chunks.document_unit_id
                      AND u.document_id=document_chunks.document_id))
            );
            ANALYZE public.documents;
            ANALYZE public.document_chunks
        """
        with db.connection.driver_connection.cursor() as cursor:
            cursor.execute(ddl, prepare=False)
        require(db.exec_driver_sql(
            "SELECT count(*) FROM public.document_chunks WHERE tenant_id IS NOT NULL"
        ).scalar_one() == 1000, "missing owner")
        for uid in subjects:
            other = next(x for x in subjects if x != uid)
            try:
                with db.begin_nested():
                    db.execute(text(
                        "UPDATE public.document_chunks SET tenant_id=:other "
                        "WHERE id=(SELECT id FROM public.document_chunks WHERE tenant_id=:uid LIMIT 1)"
                    ), {"uid": uid, "other": other})
            except DBAPIError as exc:
                require(exc.orig.sqlstate == "23503" and exc.orig.diag.constraint_name == "ci_chunk_owner",
                        "unexpected foreign key failure")
            else:
                raise RuntimeError("inconsistent chunk owner accepted")
    verify(tenant, subjects)
    for uid in subjects:
        other = next(x for x in subjects if x != uid)
        with Session(tenant) as session:
            bind_authenticated_tenant(session, uid)
            require(session.execute(text(
                "SELECT DISTINCT tenant_id FROM public.document_chunks"
            )).scalars().all() == [uid], "wrong visible tenant")
            try:
                with session.begin_nested():
                    session.execute(text(
                        "UPDATE public.document_chunks SET tenant_id=:other WHERE id="
                        "(SELECT id FROM public.document_chunks LIMIT 1)"
                    ), {"other": other})
            except DBAPIError as exc:
                require(exc.orig.sqlstate == "42501", "unexpected owner reassignment failure")
            else:
                raise RuntimeError("tenant changed a chunk owner")
    print("CHUNK_OWNER_CHECKS_PASS foreign-key owner-write prepared-plan", flush=True)


def pinned_identity_trial(owner, tenant, subjects, key):
    """Disposable only. Anchor the public key in the DB, never in caller claims."""
    from evaluation.rls_one_call import planned_trial

    require(os.getenv("GITHUB_ACTIONS") == "true" and owner.url == make_url(LOCAL),
            "unexpected key binding target")
    tenant.dispose()
    # Same function OIDs, owners, grants and policies. No signing seed or private
    # material enters SQL. The extension still validates every fresh assertion.
    with owner.begin() as db:
        require(db.exec_driver_sql(
            "SELECT current_database()='native_rls_test' AND session_user='postgres' "
            "AND inet_server_addr()='127.0.0.1'::inet AND inet_server_port()=55432"
        ).scalar_one(), "unexpected key binding database")
        with db.connection.driver_connection.cursor() as cursor:
            install_pin(cursor, key)

    check_pinned_identity(tenant, subjects)
    return planned_trial(owner, tenant, subjects, verify)


def check_pinned_identity(tenant, subjects):
    for alternate in (None, secrets.token_hex(32)):
        opts = {"options": neon_jwk_startup_options(alternate)} if alternate else {}
        probe = create_engine(tenant.url, connect_args=opts, hide_parameters=True)
        try:
            with probe.connect() as db:
                if alternate:
                    db.exec_driver_sql("SELECT auth.init()")
                require(tuple(db.execute(V1_GUARD_SQL).one()) == (True, "aqlyra_tenant_runtime"),
                        "probe role failed")
                require(db.execute(text("SELECT aqlyra_identity.install_jwt(:token)"),
                                   {"token": create_tenant_db_jwt(subjects[0], key_hex=alternate)}
                                   ).scalar_one() is None, "unexpected key accepted")
                if alternate:
                    # Exercise the reader independently of the installer's denial.
                    # The synthetic provider recognizes its own test key, but
                    # the tenant policies must still require the pinned key.
                    db.execute(text("SELECT auth.jwt_session_init(:token)"),
                               {"token": create_tenant_db_jwt(subjects[0], key_hex=alternate)})
                    require(db.exec_driver_sql("SELECT auth.user_id()").scalar_one() == subjects[0],
                            "alternate-key fixture did not establish a provider subject")
                require(db.exec_driver_sql(
                    "SELECT aqlyra_identity.current_tenant(), (SELECT count(*) FROM public.users), "
                    "(SELECT count(*) FROM public.document_chunks)"
                ).one() == (None, 0, 0), "untrusted startup saw tenant rows")
        finally:
            probe.dispose()

    with tenant.connect() as db:
        for commit in (True, False):
            require(tuple(db.execute(V1_GUARD_SQL).one()) == (True, "aqlyra_tenant_runtime"),
                    "unexpected role")
            require(db.execute(text("SELECT aqlyra_identity.install_jwt(:token)"),
                               {"token": create_tenant_db_jwt(subjects[0])}).scalar_one()
                    == subjects[0], "pinned subject")
            if commit:
                db.commit()
            else:
                db.rollback()
            require(db.exec_driver_sql("SELECT current_user, auth.user_id()").one()
                    == ("aqlyra_api_login", None), "identity retained before checkin")
            db.rollback()
    print("PINNED_IDENTITY_PASS absent-key alternate-key reader-isolation commit rollback", flush=True)


def local_unit_pairs(owner, tenant, subjects):
    """Test a set-based unit lookup on the disposable, pinned owner-index fixture."""
    from evaluation.rls_one_call import planned_trial

    require(os.getenv("GITHUB_ACTIONS") == "true" and owner.url == make_url(LOCAL),
            "unexpected pair trial target")
    tenant.dispose()
    with owner.begin() as db:
        require(db.exec_driver_sql(
            "SELECT current_database()='native_rls_test' AND session_user='postgres' "
            "AND inet_server_addr()='127.0.0.1'::inet AND inet_server_port()=55432"
        ).scalar_one(), "non-local pair trial")
        # Only replace USING. Keep the original explicit WITH CHECK intact.
        db.exec_driver_sql("""
            ALTER POLICY aqlyra_tenant_scope ON public.document_chunks USING (
                tenant_id = (SELECT aqlyra_identity.current_tenant())
                AND (document_unit_id IS NULL OR
                     (document_unit_id, document_id) IN
                     (SELECT u.id, u.document_id FROM public.document_units u))
            )
        """)
    report = planned_trial(owner, tenant, subjects, verify)
    # Only after measuring the unchanged fixture, exercise non-null references.
    with owner.begin() as db:
        units = []
        for uid in subjects:
            doc = db.execute(text(
                "SELECT id FROM public.documents WHERE user_id=:uid ORDER BY id LIMIT 1"
            ), {"uid": uid}).scalar_one()
            unit = str(uuid4())
            units.append((doc, unit))
            db.execute(text("""
                INSERT INTO public.document_units
                    (id,document_id,unit_index,unit_type,source_label,content,content_hash,
                     char_count,word_count,created_at,updated_at,unit_metadata)
                VALUES (:unit,:doc,1,'text','synthetic','test',:digest,4,1,now(),now(),'{}')
            """), {"unit": unit, "doc": doc, "digest": sha256(unit.encode()).hexdigest()})
        doc, unit = units[0]
        rows = db.execute(text("""
            SELECT id FROM public.document_chunks WHERE document_id=:doc ORDER BY id LIMIT 3
        """), {"doc": doc}).scalars().all()
        other_doc = db.execute(text("""
            SELECT id FROM public.document_chunks WHERE tenant_id=:uid AND document_id<>:doc
            ORDER BY id LIMIT 1
        """), {"uid": subjects[0], "doc": doc}).scalar_one()
        update = text("UPDATE public.document_chunks SET document_unit_id=:ref WHERE id=:id")
        db.execute(update, {"ref": unit, "id": rows[0]})
        for chunk, ref in ((rows[1], units[1][1]), (other_doc, unit)):
            try:
                with db.begin_nested():
                    db.execute(update, {"ref": ref, "id": chunk})
            except DBAPIError as exc:
                require(exc.orig.sqlstate == "23503", "unexpected unit FK error")
            else:
                raise RuntimeError("mismatched document unit accepted")
    for i, uid in enumerate(subjects):
        with Session(tenant) as session:
            bind_authenticated_tenant(session, uid)
            visible = set(session.execute(text("SELECT id FROM public.document_chunks")).scalars())
            require(len(visible) == 500, "unexpected pair coverage")
            require(visible.intersection([*rows, other_doc]) == (set(rows + [other_doc]) if i == 0 else set()),
                    "unit or tenant mismatch")
            if i == 0:
                try:
                    with session.begin_nested():
                        session.execute(text(
                            "UPDATE public.document_chunks SET document_unit_id=:ref WHERE id=:id"
                        ), {"ref": units[1][1], "id": rows[2]})
                except DBAPIError as exc:
                    require(exc.orig.sqlstate == "42501", "unexpected pair denial")
                else:
                    raise RuntimeError("cross-tenant unit write accepted")
    print("UNIT_PAIR_PASS valid null wrong-document wrong-tenant denied-write", flush=True)
    # Preserve the original fixture and all earlier gates. Only this final
    # loopback run uses a fully populated unit relation.
    with owner.begin() as db:
        db.exec_driver_sql("""
            INSERT INTO public.document_units
                (id,document_id,unit_index,unit_type,source_label,content,content_hash,
                 char_count,word_count,created_at,updated_at,unit_metadata)
            SELECT gen_random_uuid()::text,d.id,1,'text','synthetic','test',
                   repeat('a',64),4,1,now(),now(),'{}'
            FROM public.documents d WHERE NOT EXISTS (
                SELECT FROM public.document_units u WHERE u.document_id=d.id)
        """)
        db.exec_driver_sql("""
            UPDATE public.document_chunks c SET document_unit_id=u.id
            FROM public.document_units u WHERE u.document_id=c.document_id
              AND c.document_unit_id IS NULL
        """)
        require(db.exec_driver_sql("""
            SELECT count(*), count(DISTINCT u.id) FROM public.document_chunks c
            JOIN public.document_units u ON (u.id,u.document_id)=(c.document_unit_id,c.document_id)
        """).one() == (1000, 40), "incomplete unit fixture")
        db.exec_driver_sql("ANALYZE public.document_units")
        db.exec_driver_sql("ANALYZE public.document_chunks")
    for uid in subjects:
        with Session(tenant) as session:
            bind_authenticated_tenant(session, uid)
            require(session.execute(text("""
                SELECT count(*), count(DISTINCT u.id) FROM public.document_chunks c
                JOIN public.document_units u ON (u.id,u.document_id)=(c.document_unit_id,c.document_id)
                JOIN public.documents d ON d.id=c.document_id WHERE d.user_id=:uid
            """), {"uid": uid}).one() == (500, 20), "populated tenant isolation")
    populated = planned_trial(owner, tenant, subjects, verify)
    print("POPULATED_LATENCY", json.dumps(populated, sort_keys=True), flush=True)
    profile_count(owner, tenant, subjects, "populated")
    # Standard maintenance after bulk updates allows index-only scans when
    # chosen by the planner. Same physical tables for both arms.
    with owner.connect().execution_options(isolation_level="AUTOCOMMIT") as db:
        db.exec_driver_sql("VACUUM (ANALYZE) public.document_chunks, public.documents, public.document_units")
    maintained = planned_trial(owner, tenant, subjects, verify)
    print("MAINTAINED_LATENCY", json.dumps(maintained, sort_keys=True), flush=True)
    profile_count(owner, tenant, subjects, "maintained")
    return report, populated, maintained


def profile_count(owner, tenant, subjects, phase):
    """Out-of-band plan diagnostics. Never log plans, parameters or identities."""
    from statistics import median
    from evaluation.rls_latency import COUNT_QUERY

    explain = text("EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) " + str(COUNT_QUERY))
    times = {"baseline": [], "signed": []}
    for uid in subjects * 5:
        with owner.connect() as db:
            times["baseline"].append(db.execute(explain, {"subject": uid}).scalar_one()[0])
        with Session(tenant) as session:
            bind_authenticated_tenant(session, uid)
            times["signed"].append(session.execute(explain, {"subject": uid}).scalar_one()[0])
    print("COUNT_PROFILE", phase, json.dumps({
        arm: {field: median(row[field] for row in rows)
              for field in ("Planning Time", "Execution Time")}
        for arm, rows in times.items()
    }), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--local", action="store_true")
    parser.add_argument("--atomic-only", action="store_true")
    args = parser.parse_args()
    require(not args.atomic_only or args.local, "atomic rehearsal is CI only")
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
            if args.atomic_only:
                seed(owner, password, pin_key=key, rehearsal=True)
                with owner.connect() as db:
                    require(db.exec_driver_sql(
                        "SELECT to_regrole('aqlyra_api_login') IS NULL AND "
                        "to_regnamespace('aqlyra_identity') IS NULL AND NOT EXISTS "
                        "(SELECT FROM pg_policy WHERE polname='aqlyra_tenant_scope')"
                    ).scalar_one(), "partial provisioning after rollback")
            seed(owner, password, pin_key=key if args.atomic_only else None)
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
        if args.atomic_only:
            check_pinned_identity(tenant, subjects)
            print("ATOMIC_PIN_PASS rollback fresh-commit restricted-login isolation", flush=True)
            return 0
        report = measure_count_latency(owner, tenant, subjects, bind_authenticated_tenant)
        report.update(hosted_neon=not args.local, production_approved=False)
        print("RLS_NATIVE_LATENCY", json.dumps(report, sort_keys=True), flush=True)
        if args.local:
            from evaluation.rls_one_call import local_trial, planned_trial

            single = local_trial(owner, tenant, subjects)
            print("ONE_CALL_LATENCY", json.dumps(single, sort_keys=True), flush=True)
            planned = planned_trial(owner, tenant, subjects, verify)
            print("PLANNED_GUARD_LATENCY", json.dumps(planned, sort_keys=True), flush=True)
            local_owner_index(owner, tenant, subjects)
            variant = measure_count_latency(owner, tenant, subjects, bind_authenticated_tenant)
            print("OWNER_INDEX_LATENCY", json.dumps(variant, sort_keys=True), flush=True)
            combined = planned_trial(owner, tenant, subjects, verify)
            print("PLANNED_INDEX_LATENCY", json.dumps(combined, sort_keys=True), flush=True)
            pinned = pinned_identity_trial(owner, tenant, subjects, key)
            print("PINNED_IDENTITY_LATENCY", json.dumps(pinned, sort_keys=True), flush=True)
            pairs, populated, maintained = local_unit_pairs(owner, tenant, subjects)
            print("UNIT_PAIR_LATENCY", json.dumps(pairs, sort_keys=True), flush=True)
            if not all(item["performance_gate_met"] for item in (variant, pinned, pairs, populated, maintained)):
                return 2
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
