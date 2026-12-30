"""Catalog and RLS policy wiring tests for the Neon JWT identity boundary.

The local PostgreSQL fixture stubs auth.user_id() with a test-only GUC. It
exercises the SECURITY INVOKER helper and service-role catalog SQL, not JWT
signature verification. Native provider proof is opt-in in test_neon_tenant_jwt.py.
"""
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import text

from conftest import test_engine
from app.database.role_guard import TRANSACTION_GUARD_SQL, V1_GUARD_SQL

RLS = Path(__file__).resolve().parents[1] / "security" / "rls"


def test_tenant_runtime_uses_neon_identity_and_least_privilege_service_roles(monkeypatch):
    assert test_engine.url.database.endswith("_test")
    one, two = str(uuid4()), str(uuid4())
    policy_sql = (RLS / "tenant_runtime_policies.sql").read_text(encoding="utf-8")
    service_sql = (RLS / "trusted_tenant_identity.sql").read_text(encoding="utf-8")
    assert policy_sql.count("CREATE POLICY aqlyra_tenant_scope") == 20
    assert "current_setting('aqlyra.tenant_user_id'" not in policy_sql
    assert "aqlyra_identity.install_jwt(:token)" not in policy_sql
    assert "CREATE ROLE aqlyra_api_login LOGIN" in service_sql
    assert "CREATE ROLE aqlyra_auth_login LOGIN" in service_sql
    assert "CREATE ROLE aqlyra_migration_login LOGIN" in service_sql
    assert "CREATE SCHEMA aqlyra_identity;" in service_sql
    assert "CREATE SCHEMA aqlyra_admin_metrics;" in service_sql
    assert "CREATE SCHEMA aqlyra_worker_queue;" in service_sql
    assert "CREATE SCHEMA aqlyra_quota;" in service_sql
    assert "CREATE SCHEMA aqlyra_identity AUTHORIZATION" not in service_sql
    for schema, owner in (
        ("aqlyra_identity", "aqlyra_identity_owner"),
        ("aqlyra_admin_metrics", "aqlyra_metrics_owner"),
        ("aqlyra_worker_queue", "aqlyra_queue_owner"),
        ("aqlyra_quota", "aqlyra_quota_owner"),
    ):
        assert f"REVOKE CREATE ON SCHEMA {schema} FROM {owner}" in service_sql
    assert "GRANT USAGE, CREATE ON SCHEMA public TO aqlyra_migration_owner" in service_sql
    assert "aqlyra_identity.install_jwt(token text)" in service_sql
    assert "signing_key" not in service_sql
    assert "pgcrypto" not in service_sql

    with test_engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql("CREATE SCHEMA auth")
            connection.exec_driver_sql("""
                CREATE FUNCTION auth.init() RETURNS void
                LANGUAGE plpgsql VOLATILE AS $$ BEGIN RETURN; END; $$
            """)
            connection.exec_driver_sql("""
                CREATE FUNCTION auth.user_id() RETURNS text
                LANGUAGE sql STABLE
                AS $$ SELECT NULLIF(current_setting('aqlyra.test_tenant_user_id', true), '') $$
            """)
            connection.exec_driver_sql("""
                CREATE FUNCTION auth.jwt_session_init(token text) RETURNS void
                LANGUAGE plpgsql VOLATILE
                AS $$ BEGIN PERFORM pg_catalog.set_config('aqlyra.test_tenant_user_id', token, true); END; $$
            """)
            # The API login receives read-only access to this metadata table.
            connection.exec_driver_sql(
                "CREATE TABLE public.alembic_version (version_num varchar(32) NOT NULL)"
            )
            connection.exec_driver_sql("INSERT INTO public.alembic_version VALUES ('c6d4a91e2f70')")
            # The complete bootstrap SQL contains dollar-quoted functions and
            # intentionally executes as one script inside the disposable transaction.
            connection.exec_driver_sql(service_sql)
            for statement in policy_sql.split(";"):
                if statement.strip():
                    connection.exec_driver_sql(statement)

            for owner in (one, two):
                connection.execute(text("""
                    INSERT INTO public.users
                        (id,email,username,hashed_password,is_active,auth_epoch,created_at,updated_at)
                    VALUES (:id,:email,:id,'synthetic',true,0,now(),now())
                """), {"id": owner, "email": owner + "@example.invalid"})

            # Drift after admission must be seen on the very next transaction.
            # Compare both guard paths for both principals, including DDL in
            # a schema that is not on the normal application search path.
            connection.exec_driver_sql("CREATE SCHEMA ownership_probe")
            connection.exec_driver_sql("CREATE TABLE ownership_probe.t (id int)")
            connection.exec_driver_sql(
                "CREATE FUNCTION ownership_probe.f() RETURNS int LANGUAGE sql AS 'SELECT 1'"
            )
            for role in ("aqlyra_api_login", "aqlyra_tenant_runtime"):
                for obj in ("SCHEMA ownership_probe", "TABLE ownership_probe.t",
                            "FUNCTION ownership_probe.f()"):
                    with connection.begin_nested() as probe:
                        connection.exec_driver_sql(f"ALTER {obj} OWNER TO {role}")
                        connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
                        for guard in (V1_GUARD_SQL, TRANSACTION_GUARD_SQL):
                            assert tuple(connection.execute(guard).one()) == (False, None), (role, obj)
                        probe.rollback()

            # Emulate the DB login only after the synthetic fixtures are inserted.
            connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
            assert tuple(connection.execute(TRANSACTION_GUARD_SQL).one()) == (
                True, "aqlyra_tenant_runtime"
            )
            assert connection.execute(text(
                "SELECT session_user='aqlyra_api_login' AND current_user='aqlyra_tenant_runtime'"
            )).scalar_one() is True

            # The old caller-controlled GUC is irrelevant to RLS.
            connection.execute(text(
                "SELECT pg_catalog.set_config('aqlyra.tenant_user_id',:id,true)"
            ), {"id": two})
            assert connection.execute(text("SELECT count(*) FROM public.users")).scalar_one() == 0

            # The local shim treats this string as a claim; only Neon CI verifies
            # its Ed25519 signature. The helper still binds through auth.user_id().
            installed = connection.execute(text(
                "SELECT aqlyra_identity.install_jwt(:token)"
            ), {"token": one}).scalar_one()
            assert installed == one
            assert connection.execute(text("SELECT id FROM public.users")).scalar_one() == one

            # Attempted caller-GUC spoofing cannot override the verified claim.
            connection.execute(text(
                "SELECT pg_catalog.set_config('aqlyra.tenant_user_id',:id,true)"
            ), {"id": two})
            assert connection.execute(text("SELECT id FROM public.users")).scalar_one() == one

            installed = connection.execute(text(
                "SELECT aqlyra_identity.install_jwt(:token)"
            ), {"token": two}).scalar_one()
            assert installed == two
            assert connection.execute(text("SELECT id FROM public.users")).scalar_one() == two

            for column in ("hashed_password", "google_subject"):
                assert connection.execute(text(
                    "SELECT pg_catalog.has_column_privilege(current_user,'public.users',:column,'SELECT')"
                ), {"column": column}).scalar_one() is False
            assert connection.execute(text(
                "SELECT pg_catalog.has_table_privilege(current_user,'public.agent_daily_usage','INSERT,UPDATE,DELETE')"
            )).scalar_one() is False
            for role in ("aqlyra_identity_owner", "aqlyra_auth_runtime",
                         "aqlyra_admin_runtime", "aqlyra_worker_runtime",
                         "aqlyra_migration_owner"):
                assert connection.execute(text(
                    "SELECT NOT pg_catalog.pg_has_role(session_user,:role,'MEMBER')"
                ), {"role": role}).scalar_one() is True

            connection.exec_driver_sql("RESET SESSION AUTHORIZATION")
            connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
            assert connection.execute(text(
                "SELECT pg_catalog.has_schema_privilege(session_user,'public','USAGE')"
            )).scalar_one() is True
            assert connection.execute(text(
                "SELECT pg_catalog.has_table_privilege(session_user,'public.alembic_version','SELECT')"
            )).scalar_one() is False
            assert connection.execute(text(
                "SELECT version_num FROM public.alembic_version"
            )).scalar_one() == "c6d4a91e2f70"

            # Run the real readiness SQL under the unswitched restricted login.
            # Keep the outer fixture transaction open when readiness closes its handle.
            from app.api.v1 import health
            with monkeypatch.context() as patch:
                handle = SimpleNamespace(execute=connection.execute, close=lambda: None)
                patch.setattr(health, "engine", SimpleNamespace(connect=lambda: handle))
                patch.setattr(health.settings, "TENANT_RLS_ENABLED", True)
                patch.setattr(health.settings, "TENANT_RLS_NEON_JWT_ENABLED", True)
                patch.setattr(health.settings, "RATE_LIMIT_ENABLED", False)
                patch.setattr(health, "local_writes_permitted", lambda: False)
                assert health.readiness()["checks"]["database"] == "ready"
            assert connection.execute(text(
                "SELECT NOT pg_catalog.has_table_privilege(session_user,'public.users','SELECT')"
            )).scalar_one() is True

            connection.exec_driver_sql("RESET SESSION AUTHORIZATION")
            connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_auth_login")
            connection.exec_driver_sql("SET LOCAL ROLE aqlyra_auth_runtime")
            assert connection.execute(text(
                "SELECT pg_catalog.has_column_privilege(current_user,'public.users','hashed_password','SELECT')"
            )).scalar_one() is True
            assert connection.execute(text(
                "SELECT NOT pg_catalog.has_column_privilege(current_user,'public.users','google_subject','SELECT')"
            )).scalar_one() is True

            # Enrollment can manage pending-account metadata but cannot read
            # either the password hash or the Google provider subject.
            connection.exec_driver_sql("RESET SESSION AUTHORIZATION")
            connection.exec_driver_sql(
                "SET LOCAL SESSION AUTHORIZATION aqlyra_enrollment_login"
            )
            connection.exec_driver_sql("SET LOCAL ROLE aqlyra_enrollment_runtime")
            for column in ("hashed_password", "google_subject"):
                assert connection.execute(text(
                    "SELECT NOT pg_catalog.has_column_privilege(current_user,'public.users',:column,'SELECT')"
                ), {"column": column}).scalar_one() is True
            assert connection.execute(text(
                "SELECT pg_catalog.has_column_privilege(current_user,'public.users','email','SELECT')"
            )).scalar_one() is True
        finally:
            transaction.rollback()
