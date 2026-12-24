"""Catalog and RLS policy wiring tests for the Neon JWT identity boundary.

The local PostgreSQL fixture below deliberately stubs auth.user_id() with a
test-only GUC. It does not prove JWT signature verification. Native extension,
JWK, subject rotation and replay tests are opt-in in test_neon_tenant_jwt.py.
"""
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text

from conftest import test_engine


RLS = Path(__file__).resolve().parents[1] / "security" / "rls"


def test_canonical_policies_use_only_the_neon_identity_function():
    assert test_engine.url.database.endswith("_test")
    policy_sql = (RLS / "tenant_runtime_policies.sql").read_text(encoding="utf-8")
    assert policy_sql.count("CREATE POLICY aqlyra_tenant_scope") == 20
    assert policy_sql.count("aqlyra_identity.current_tenant()") >= 20
    assert "current_setting('aqlyra.tenant_user_id'" not in policy_sql
    assert "aqlyra_identity.install_jwt" in policy_sql

    one, two = str(uuid4()), str(uuid4())
    with test_engine.connect() as connection:
        transaction = connection.begin()
        try:
            # A disposable stub lets local PostgreSQL test the policy function
            # call graph without pretending to implement the Neon extension.
            connection.exec_driver_sql("CREATE SCHEMA auth")
            connection.exec_driver_sql("""
                CREATE FUNCTION auth.user_id() RETURNS text
                LANGUAGE sql STABLE
                AS $$ SELECT NULLIF(current_setting('aqlyra.test_tenant_user_id', true), '') $$
            """)
            connection.exec_driver_sql("""
                CREATE FUNCTION auth.jwt_session_init(token text) RETURNS void
                LANGUAGE plpgsql VOLATILE
                AS $$ BEGIN PERFORM pg_catalog.set_config('aqlyra.test_tenant_user_id', token, true); END $$
            """)
            for statement in policy_sql.split(";"):
                if statement.strip():
                    connection.exec_driver_sql(statement)

            for owner in (one, two):
                connection.execute(text("""
                    INSERT INTO public.users
                        (id,email,username,hashed_password,is_active,auth_epoch,created_at,updated_at)
                    VALUES (:id,:email,:id,'synthetic',true,0,now(),now())
                """), {"id": owner, "email": owner + "@example.invalid"})

            connection.exec_driver_sql("GRANT aqlyra_tenant_runtime TO CURRENT_USER")
            connection.exec_driver_sql("SET LOCAL ROLE aqlyra_tenant_runtime")
            assert connection.execute(text(
                "SELECT rolbypassrls FROM pg_catalog.pg_roles WHERE rolname=current_user"
            )).scalar_one() is False

            # The retired mutable GUC cannot establish a tenant identity.
            connection.execute(text(
                "SELECT pg_catalog.set_config('aqlyra.tenant_user_id',:id,true)"
            ), {"id": one})
            assert connection.execute(text("SELECT count(*) FROM public.users")).scalar_one() == 0

            connection.execute(text(
                "SELECT pg_catalog.set_config('aqlyra.test_tenant_user_id',:id,true)"
            ), {"id": one})
            assert connection.execute(text("SELECT id FROM public.users")).scalar_one() == one

            connection.execute(text(
                "SELECT pg_catalog.set_config('aqlyra.test_tenant_user_id',:id,true)"
            ), {"id": two})
            assert connection.execute(text("SELECT id FROM public.users")).scalar_one() == two

            catalog = connection.execute(text("""
                SELECT qual, with_check
                FROM pg_catalog.pg_policies
                WHERE schemaname='public' AND tablename='users'
                  AND policyname='aqlyra_tenant_scope'
            """)).one()
            assert "aqlyra_identity.current_tenant()" in catalog[0]
            assert "aqlyra_identity.current_tenant()" in catalog[1]
        finally:
            transaction.rollback()
