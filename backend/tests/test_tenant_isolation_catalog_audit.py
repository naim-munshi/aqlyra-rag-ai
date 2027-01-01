"""Catalog audit acceptance on transactionally isolated PostgreSQL fixtures only."""
import json
from pathlib import Path

from sqlalchemy import text

from conftest import test_engine

RLS = Path(__file__).resolve().parents[1] / "security" / "rls"
AUDIT = RLS / "tenant_isolation_catalog_audit.sql"


def test_catalog_audit_blocks_privileged_unprotected_disposable_database():
    assert test_engine.url.database.endswith("_test")
    with test_engine.connect() as connection:
        row = connection.execute(text(AUDIT.read_text())).mappings().one()
        assert row["expected_private_tables"] == 20
        assert row["rls_private_tables"] == 0
        assert row["privileged_reachable_roles"] >= 1
        assert row["reachable_owned_tables"] >= 1
        assert row["catalog_prerequisites_met"] is False
        assert row["trusted_catalog_shape_met"] is False
        assert row["reviewed_definition_match_proven"] is False
        assert row["production_approved"] is False


def test_neon_jwt_catalog_shape_and_definition_drift_are_detected():
    """A disposable shim tests SQL/catalog wiring; it is not signature proof."""
    assert test_engine.url.database.endswith("_test")
    bootstrap = (RLS / "trusted_tenant_identity.sql").read_text(encoding="utf-8")
    policies = (RLS / "tenant_runtime_policies.sql").read_text(encoding="utf-8")

    with test_engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql("CREATE SCHEMA auth")
            connection.exec_driver_sql("""
                CREATE FUNCTION auth.init() RETURNS void
                LANGUAGE plpgsql VOLATILE
                AS $$ BEGIN RETURN; END; $$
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

            # Include migration metadata in the inventory with a narrow revision grant.
            connection.exec_driver_sql(
                "CREATE TABLE public.alembic_version (version_num varchar(32) NOT NULL, extra text)"
            )
            # Bootstrap has PL/pgSQL dollar-quoted bodies; execute as a script.
            connection.exec_driver_sql(bootstrap)
            for statement in policies.split(";"):
                if statement.strip():
                    connection.exec_driver_sql(statement)

            # The disposable CI superuser can impersonate the real runtime
            # API login. This proves the catalog from the exact intended role.
            connection.exec_driver_sql(
                "SET LOCAL SESSION AUTHORIZATION aqlyra_api_login"
            )
            row = connection.execute(text(AUDIT.read_text())).mappings().one()
            assert row["expected_private_tables"] == 20
            assert row["rls_private_tables"] == 20
            assert row["forced_private_tables"] == 20
            counts = {k: v for k, v in row.items() if type(v) in (bool, int)}
            assert row["accessible_sensitive_tables"] == 0
            assert row["direct_login_public_data_grants"] == 0
            assert row["catalog_prerequisites_met"] is True, json.dumps(counts, sort_keys=True)
            assert row["neon_jwt_function_surface_present"] is True
            assert row["jwt_installer_candidates"] == 1
            assert row["signed_policy_candidates"] == 20
            assert row["restricted_service_secret_read_roles"] == 0
            assert row["trusted_catalog_shape_met"] is True, json.dumps(counts, sort_keys=True)
            assert row["reviewed_definition_match_proven"] is False
            assert row["production_approved"] is False
            fingerprints = {
                item["table"]: item["sha256"]
                for item in row["policy_fingerprints"]
            }
            assert len(fingerprints) == 20

            connection.exec_driver_sql("RESET SESSION AUTHORIZATION")
            assert row["revision_read_granted"] is True
            for change in (
                "GRANT SELECT ON public.alembic_version TO aqlyra_api_login",
                "GRANT SELECT (extra) ON public.alembic_version TO aqlyra_api_login",
                "GRANT UPDATE (version_num) ON public.alembic_version TO aqlyra_api_login",
                "GRANT SELECT (version_num) ON public.alembic_version TO aqlyra_api_login WITH GRANT OPTION",
                "GRANT SELECT (version_num) ON public.alembic_version TO aqlyra_tenant_runtime",
                "GRANT SELECT (version_num) ON public.alembic_version TO PUBLIC",
                "REVOKE SELECT (version_num) ON public.alembic_version FROM aqlyra_api_login",
            ):
                savepoint = connection.begin_nested()
                try:
                    connection.exec_driver_sql(change)
                    connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
                    leaked = connection.execute(text(AUDIT.read_text())).mappings().one()
                    assert leaked["catalog_prerequisites_met"] is False, change
                    assert leaked["trusted_catalog_shape_met"] is False, change
                    connection.exec_driver_sql("RESET SESSION AUTHORIZATION")
                finally:
                    savepoint.rollback()
            # A permissive replacement retains policy counts but loses the
            # trusted function dependency and changes the exact fingerprint.
            connection.exec_driver_sql(
                "ALTER POLICY aqlyra_tenant_scope ON public.documents "
                "USING (true) WITH CHECK (true)"
            )
            connection.exec_driver_sql(
                "SET LOCAL SESSION AUTHORIZATION aqlyra_api_login"
            )
            drift = connection.execute(text(AUDIT.read_text())).mappings().one()
            assert drift["catalog_prerequisites_met"] is True
            assert drift["trusted_catalog_shape_met"] is False
            after = {
                item["table"]: item["sha256"]
                for item in drift["policy_fingerprints"]
            }
            assert after["documents"] != fingerprints["documents"]
            assert all(
                after[name] == value
                for name, value in fingerprints.items()
                if name != "documents"
            )
            connection.exec_driver_sql("RESET SESSION AUTHORIZATION")
            connection.exec_driver_sql(
                "CREATE POLICY aqlyra_unexpected_public ON public.documents "
                "FOR SELECT TO PUBLIC USING (true)"
            )
            connection.exec_driver_sql(
                "SET LOCAL SESSION AUTHORIZATION aqlyra_api_login"
            )
            extra = connection.execute(text(AUDIT.read_text())).mappings().one()
            assert extra["total_private_policies"] == row["total_private_policies"] + 1
            assert extra["catalog_prerequisites_met"] is False
        finally:
            transaction.rollback()
