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


def test_signed_tenant_assertion_denies_forgery_and_role_escape():
    assert test_engine.url.database.endswith("_test")
    one, two = str(uuid4()), str(uuid4())
    with test_engine.connect() as connection:
        transaction = connection.begin()
        try:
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
            ), {"key": KEY})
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
