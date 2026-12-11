"""Real PostgreSQL disposable proof of a signed tenant identity boundary."""
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.database.tenant_assertion import sign_tenant_assertion
from conftest import test_engine


RLS = Path(__file__).resolve().parents[1] / "security" / "rls"
# Synthetic fixture key, never a production credential.
KEY = b"disposable-ci-only-tenant-assertion-key-32"
UNSIGNED = "NULLIF(current_setting('aqlyra.tenant_user_id', true), '')"


def install_signed_fixture(connection, one, two, key=KEY):
    # Reuse the canonical 20 policies. Only their identity expression
    # is swapped for this isolated acceptance; no competing migration.
    source = (RLS / "tenant_runtime_policies.sql").read_text()
    assert source.count("CREATE POLICY aqlyra_tenant_scope") == 20
    statements = source.split(";")
    policies = []
    for statement in statements:
        if "CREATE POLICY aqlyra_tenant_scope" in statement:
            assert UNSIGNED in statement
            policies.append(statement.replace(UNSIGNED, "aqlyra_identity.current_tenant()"))
        elif statement.strip():
            connection.exec_driver_sql(statement)
    connection.exec_driver_sql(
        (RLS / "trusted_tenant_identity.sql").read_text()
    )
    connection.execute(text(
        "INSERT INTO aqlyra_identity.signing_key(singleton,secret) VALUES(true,:key)"
    ), {"key": key})
    for statement in policies:
        connection.exec_driver_sql(statement)
    for user in (one, two):
        connection.execute(text(
            "INSERT INTO public.users (id,email,username,hashed_password,is_active,"
            "auth_epoch,created_at,updated_at) VALUES "
            "(:id,:email,:id,'synthetic',true,0,now(),now())"
        ), {"id": user, "email": user + "@example.invalid"})
        connection.execute(text(
            "INSERT INTO public.conversations (id,user_id,title,mode,is_pinned,created_at,updated_at) "
            "VALUES (:id,:owner,\'synthetic\',\'normal\',false,now(),now())"
        ), {"id": "conversation-" + user, "owner": user})
    connection.exec_driver_sql(
        "CREATE TABLE IF NOT EXISTS public.alembic_version (version_num varchar(32) NOT NULL)"
    )
    tables = connection.execute(text(
        "SELECT tablename FROM pg_policies WHERE schemaname='public' "
        "AND policyname='aqlyra_tenant_scope'"
    )).scalars().all()
    assert len(tables) == 20
    for table in tables:
        identifier = connection.dialect.identifier_preparer.quote(table)
        connection.exec_driver_sql("ALTER TABLE public." + identifier + " FORCE ROW LEVEL SECURITY")


def test_signed_tenant_assertion_denies_forgery_and_role_escape():
    assert test_engine.url.database.endswith("_test")
    one, two = str(uuid4()), str(uuid4())
    with test_engine.connect() as connection:
        transaction = connection.begin()
        try:
            install_signed_fixture(connection, one, two)
            audit = (RLS / "tenant_isolation_catalog_audit.sql").read_text()
            connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
            # Do not grant direct schema access just to make the audit pass.
            assert connection.execute(text(
                "SELECT has_schema_privilege(session_user,'aqlyra_identity','USAGE')"
            )).scalar_one() is False
            catalog = connection.execute(text(audit)).mappings().one()
            assert catalog["expected_api_login_name"] is True
            assert catalog["signed_policy_candidates"] == 20, dict(catalog)
            assert catalog["verifier_privilege_shape_ok"] is True
            assert catalog["readable_user_secret_columns"] == 0
            assert catalog["writable_user_security_columns"] == 0
            assert catalog["writable_metering_tables"] == 0
            assert len(catalog["policy_fingerprints"]) == 20
            assert catalog["verifier_definition_sha256"]
            assert catalog["reviewed_definition_match_proven"] is False
            assert catalog["production_approved"] is False
            connection.exec_driver_sql("RESET SESSION AUTHORIZATION")
            connection.exec_driver_sql(
                "ALTER POLICY aqlyra_tenant_scope ON public.documents "
                "USING (user_id = aqlyra_identity.current_tenant() OR true) "
                "WITH CHECK (user_id = aqlyra_identity.current_tenant() OR true)"
            )
            connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
            drift = connection.execute(text(audit)).mappings().one()
            assert drift["signed_policy_candidates"] < 20
            assert drift["trusted_catalog_shape_met"] is False
            before = {p["table"]:p["sha256"] for p in catalog["policy_fingerprints"]}
            after = {p["table"]:p["sha256"] for p in drift["policy_fingerprints"]}
            assert before["documents"] != after["documents"]
            connection.exec_driver_sql("RESET SESSION AUTHORIZATION")
            connection.exec_driver_sql(
                "ALTER POLICY aqlyra_tenant_scope ON public.documents "
                "USING (user_id = aqlyra_identity.current_tenant()) "
                "WITH CHECK (user_id = aqlyra_identity.current_tenant())"
            )
            connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
            connection.exec_driver_sql("SET LOCAL ROLE aqlyra_tenant_runtime")
            xid, pid, now = connection.execute(text(
                "SELECT pg_current_xact_id()::text,pg_backend_pid(),"
                "floor(extract(epoch FROM statement_timestamp()))::bigint"
            )).one()

            def assertion(tenant=one, **overrides):
                args = dict(key=KEY, tenant_id=tenant, transaction_id=xid,
                            backend_pid=pid, expires_at=now + 90)
                args.update(overrides)
                return sign_tenant_assertion(**args)

            def install(token):
                connection.execute(text(
                    "SELECT set_config('aqlyra.tenant_assertion',:token,true)"
                ), {"token": token})

            def visible():
                return connection.execute(text("SELECT id FROM public.users ORDER BY id")).scalars().all()

            assert visible() == []
            connection.execute(text(
                "SELECT set_config('aqlyra.tenant_user_id',:id,true)"
            ), {"id": two})
            assert visible() == []
            valid = assertion()
            install(valid)
            assert visible() == [one]

            # Raw GUC writes cannot replace a signed subject.
            connection.execute(text(
                "SELECT set_config('aqlyra.tenant_user_id',:id,true)"
            ), {"id": two})
            assert visible() == [one]
            for bad in (
                valid.replace(one, two), assertion(key=b"x" * 32),
                assertion(transaction_id=str(int(xid) + 1)),
                assertion(backend_pid=pid + 1), assertion(expires_at=now - 1),
                assertion(expires_at=now + 121), valid + ".extra",
            ):
                install(bad)
                assert visible() == [], "invalid assertion must fail closed"

            install(valid)
            with connection.begin_nested() as savepoint:
                with pytest.raises(DBAPIError) as error:
                    connection.execute(text(
                        "UPDATE public.conversations SET user_id=:other WHERE user_id=:owner"
                    ), {"other": two, "owner": one})
                assert error.value.orig.sqlstate == "42501"
                savepoint.rollback()

            assert connection.execute(text(
                "SELECT has_table_privilege(current_user,'aqlyra_identity.signing_key','SELECT')"
            )).scalar_one() is False
            for column, privilege in (("hashed_password", "SELECT"), ("google_subject", "SELECT"),
                                      ("auth_epoch", "UPDATE"), ("email_verified_at", "UPDATE"),
                                      ("is_active", "UPDATE")):
                assert connection.execute(text(
                    "SELECT has_column_privilege(current_user,'public.users',:column,:privilege)"
                ), {"column": column, "privilege": privilege}).scalar_one() is False
            assert connection.execute(text(
                "SELECT has_table_privilege(current_user,'public.agent_daily_usage','INSERT,UPDATE,DELETE')"
            )).scalar_one() is False
            for role in ("aqlyra_identity_verifier", "aqlyra_auth_runtime",
                         "aqlyra_admin_runtime", "aqlyra_worker_runtime"):
                assert connection.execute(text(
                    "SELECT pg_has_role(session_user,:role,'MEMBER')"
                ), {"role": role}).scalar_one() is False
            connection.exec_driver_sql("RESET ROLE")
            assert connection.execute(text(
                "SELECT current_user=session_user AND "
                "NOT has_any_column_privilege(current_user,'public.users','SELECT')"
            )).scalar_one() is True
        finally:
            transaction.rollback()


def test_signed_runtime_real_login_pool_reuse_and_concurrency(monkeypatch):
    """Separate disposable CI database; real password login, no impersonation."""
    import os
    import secrets
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from pydantic import SecretStr
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.config.settings import settings
    from app.database.base import Base
    from app.database.connection import bind_authenticated_tenant
    from app.services.user_service import get_tenant_user_by_id

    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Dedicated committed role fixture requires isolated CI PostgreSQL")
    url = test_engine.url
    assert url.host in ("localhost", "127.0.0.1", "::1")
    assert url.database == "aqlyra_rag_ai_test" and url.username == "postgres"
    dbname = "aqlyra_rls_pool_" + uuid4().hex
    service_roles = {
        "aqlyra_auth_login": "aqlyra_auth_runtime",
        "aqlyra_admin_login": "aqlyra_admin_runtime",
        "aqlyra_worker_login": "aqlyra_worker_runtime",
        "aqlyra_migration_login": "aqlyra_migration_owner",
    }
    roles = ("aqlyra_api_login", *service_roles, "aqlyra_tenant_runtime",
             "aqlyra_identity_verifier", *service_roles.values())
    one, two = str(uuid4()), str(uuid4())
    key = secrets.token_bytes(32)
    password = secrets.token_hex(32)
    quoted = test_engine.dialect.identifier_preparer.quote(dbname)
    owner_engine = tenant_engine = None
    created = installed = False
    try:
        with test_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
            assert admin.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname=session_user")).scalar_one()
            assert admin.execute(text(
                "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'aqlyra_%'"
            )).scalar_one() == 0, "CI fixture must not reuse pre-existing roles"
            admin.exec_driver_sql("CREATE DATABASE " + quoted)
            created = True
        owner_engine = create_engine(url.set(database=dbname), hide_parameters=True)
        with owner_engine.begin() as owner:
            owner.exec_driver_sql("CREATE EXTENSION vector")
            Base.metadata.create_all(bind=owner)
            install_signed_fixture(owner, one, two, key=key)
            # Generated hex has a restricted alphabet; never log this test credential.
            owner.exec_driver_sql("ALTER ROLE aqlyra_api_login PASSWORD '" + password + "'")
            service_passwords = {login: secrets.token_hex(32) for login in service_roles}
            for login, secret in service_passwords.items():
                owner.exec_driver_sql("ALTER ROLE " + login + " PASSWORD '" + secret + "'")
            # Migration ownership is rehearsed only on this random disposable DB.
            # No application-service login may assume the owner role.
            owner.exec_driver_sql("ALTER SCHEMA public OWNER TO aqlyra_migration_owner")
            for table in Base.metadata.sorted_tables:
                name = owner.dialect.identifier_preparer.quote(table.name)
                owner.exec_driver_sql("ALTER TABLE public." + name + " OWNER TO aqlyra_migration_owner")
            owner.exec_driver_sql("ALTER TABLE public.alembic_version OWNER TO aqlyra_migration_owner")
        installed = True
        # Each service authenticates independently. It can SET only its
        # own role, and has no unreviewed access to tenant rows or signing keys.
        for login, own_role in service_roles.items():
            service_engine = create_engine(
                url.set(database=dbname, username=login, password=service_passwords[login]),
                pool_size=1, max_overflow=0, hide_parameters=True,
            )
            try:
                with service_engine.connect() as service:
                    assert service.execute(text("SELECT session_user")).scalar_one() == login
                    assert service.execute(text(
                        "SELECT count(*) FROM pg_roles WHERE pg_has_role(session_user,oid,'MEMBER') "
                        "AND (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)"
                    )).scalar_one() == 0
                    assert service.execute(text(
                        "SELECT pg_has_role(session_user,'aqlyra_tenant_runtime','MEMBER')"
                    )).scalar_one() is False
                    service.exec_driver_sql("SET LOCAL ROLE " + own_role)
                    assert service.execute(text("SELECT current_user")).scalar_one() == own_role
                    if login != "aqlyra_migration_login":
                        assert service.execute(text(
                            "SELECT has_table_privilege(current_user,'public.documents','SELECT')"
                        )).scalar_one() is False
                        assert service.execute(text(
                            "SELECT has_schema_privilege(current_user,'public','CREATE')"
                        )).scalar_one() is False
                        assert service.execute(text(
                            "SELECT pg_has_role(session_user,'aqlyra_migration_owner','MEMBER')"
                        )).scalar_one() is False
                    else:
                        assert service.execute(text(
                            "SELECT pg_has_role(current_user,c.relowner,'MEMBER') "
                            "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                            "WHERE n.nspname='public' AND c.relname='documents'"
                        )).scalar_one() is True
                    service.rollback()
            finally:
                service_engine.dispose()

        tenant_engine = create_engine(
            url.set(database=dbname, username="aqlyra_api_login", password=password),
            pool_size=2, max_overflow=0, pool_timeout=5, hide_parameters=True,
        )
        monkeypatch.setattr(settings, "TENANT_RLS_ENABLED", True)
        monkeypatch.setattr(settings, "TENANT_RLS_SIGNED_ASSERTIONS", True)
        monkeypatch.setattr(settings, "TENANT_ASSERTION_KEY_HEX", SecretStr(key.hex()))

        def inspect(subject, barrier=None, rollback=False):
            with Session(tenant_engine) as session:
                bind_authenticated_tenant(session, subject)
                pid = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
                assert session.execute(text("SELECT session_user")).scalar_one() == "aqlyra_api_login"
                assert session.execute(text(
                    "SELECT pg_has_role(session_user,'aqlyra_migration_owner','MEMBER')"
                )).scalar_one() is False
                assert session.execute(text(
                    "SELECT has_schema_privilege(current_user,'public','CREATE')"
                )).scalar_one() is False
                assert session.execute(text("SELECT aqlyra_identity.current_tenant()")).scalar_one() == subject
                assert session.execute(text("SELECT id FROM public.users")).scalars().all() == [subject]
                assert get_tenant_user_by_id(session, subject).id == subject
                other = two if subject == one else one
                assert get_tenant_user_by_id(session, other) is None
                if barrier is not None:
                    barrier.wait(timeout=10)
                    assert session.execute(text("SELECT id FROM public.users")).scalars().all() == [subject]
                assertion = session.execute(text(
                    "SELECT current_setting('aqlyra.tenant_assertion',true)"
                )).scalar_one()
                if rollback:
                    session.rollback()
                else:
                    session.commit()
                return pid, assertion

        # Single active connection: QueuePool must return the same backend.
        first_pid, first_assertion = inspect(one)
        with tenant_engine.connect() as raw:
            assert raw.execute(text("SELECT pg_backend_pid()")).scalar_one() == first_pid
            assert raw.execute(text("SELECT current_user=session_user")).scalar_one()
            assert raw.execute(text(
                "SELECT NULLIF(current_setting('aqlyra.tenant_assertion',true),'') IS NULL"
            )).scalar_one()
        second_pid, _ = inspect(two, rollback=True)
        assert second_pid == first_pid
        with tenant_engine.connect() as raw:
            assert raw.execute(text("SELECT current_user=session_user")).scalar_one()
            assert raw.execute(text(
                "SELECT NULLIF(current_setting('aqlyra.tenant_assertion',true),'') IS NULL"
            )).scalar_one()
        with Session(tenant_engine) as session:
            bind_authenticated_tenant(session, two)
            session.execute(text("SELECT set_config('aqlyra.tenant_assertion', :token, true)"),
                            {"token": first_assertion})
            assert session.execute(text("SELECT id FROM public.users")).scalars().all() == []
            session.rollback()

        for _ in range(4):
            barrier = Barrier(2)
            with ThreadPoolExecutor(max_workers=2) as executor:
                a = executor.submit(inspect, one, barrier)
                b = executor.submit(inspect, two, barrier, True)
                assert a.result(timeout=20)[0] != b.result(timeout=20)[0]
    finally:
        # Only the explicitly created, random disposable database is removed.
        if tenant_engine is not None:
            tenant_engine.dispose()
        if owner_engine is not None:
            owner_engine.dispose()
        with test_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
            if created:
                admin.exec_driver_sql("DROP DATABASE " + quoted)
            if installed:
                for role in roles:
                    admin.exec_driver_sql("DROP ROLE " + test_engine.dialect.identifier_preparer.quote(role))
