"""Catalog acceptance must fail closed for the ordinary owner connection."""
from pathlib import Path

from sqlalchemy import text

from conftest import test_engine


AUDIT = (Path(__file__).resolve().parents[1] / "security" / "rls"
         / "tenant_isolation_catalog_audit.sql")


def test_catalog_audit_blocks_privileged_unprotected_disposable_database():
    assert test_engine.url.database.endswith("_test")
    with test_engine.connect() as connection:
        row = connection.execute(text(AUDIT.read_text())).mappings().one()
        assert row["expected_private_tables"] == 20
        assert row["rls_private_tables"] == 0
        assert row["privileged_reachable_roles"] >= 1
        assert row["reachable_owned_tables"] >= 1
        assert row["catalog_prerequisites_met"] is False
        assert row["production_approved"] is False
        assert row["trusted_catalog_shape_met"] is False
        assert row["signed_policy_candidates"] == 0
        assert row["reviewed_definition_match_proven"] is False
        assert row["policy_fingerprints"] == []
        assert row["account_challenge_policy_fingerprints"] == []
        assert row["safe_service_roles"] < row["expected_service_roles"]
        assert row["reachable_owned_relations"] >= 1


def test_catalog_acceptance_requires_real_non_bypass_login_and_no_extra_policies():
    """Synthetic catalog only: do not infer that mutable GUC policies are secure."""
    assert test_engine.url.database.endswith("_test")
    policy_path = AUDIT.with_name("tenant_runtime_policies.sql")
    with test_engine.connect() as connection:
        transaction = connection.begin()
        try:
            # Test DB uses metadata creation, which may omit Alembic's table.
            connection.exec_driver_sql(
                "CREATE TABLE IF NOT EXISTS public.alembic_version (version_num varchar(32) NOT NULL)"
            )
            for statement in policy_path.read_text().split(";"):
                if statement.strip():
                    connection.exec_driver_sql(statement)
            tables = connection.execute(text(
                "SELECT tablename FROM pg_policies WHERE schemaname='public' "
                "AND policyname='aqlyra_tenant_scope'"
            )).scalars().all()
            assert len(tables) == 20
            # Names come from the staged SQL under test, never user input.
            # The identifiers are quoted by the PostgreSQL dialect.
            for table in tables:
                identifier = connection.dialect.identifier_preparer.quote(table)
                connection.exec_driver_sql(
                    "ALTER TABLE public." + identifier + " FORCE ROW LEVEL SECURITY"
                )
            connection.exec_driver_sql(
                "CREATE ROLE aqlyra_catalog_test_login LOGIN NOSUPERUSER "
                "NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT"
            )
            connection.exec_driver_sql(
                "GRANT aqlyra_tenant_runtime TO aqlyra_catalog_test_login"
            )
            # Only the disposable CI superuser can impersonate this test login.
            connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_catalog_test_login")
            row = connection.execute(text(AUDIT.read_text())).mappings().one()
            assert row["catalog_prerequisites_met"] is True, dict(row)
            assert row["signed_policy_candidates"] == 0
            assert row["trusted_catalog_shape_met"] is False
            assert row["reviewed_definition_match_proven"] is False
            assert len(row["policy_fingerprints"]) == 20
            fingerprints = {p["table"]: p["sha256"] for p in row["policy_fingerprints"]}
            assert row["production_approved"] is False
            connection.exec_driver_sql("RESET SESSION AUTHORIZATION")
            # Single permissive replacement: old count-only catalog can pass,
            # but trusted-shape check and reviewed fingerprint cannot.
            connection.exec_driver_sql(
                "ALTER POLICY aqlyra_tenant_scope ON public.documents USING (true) WITH CHECK (true)"
            )
            connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_catalog_test_login")
            drift = connection.execute(text(AUDIT.read_text())).mappings().one()
            assert drift["catalog_prerequisites_met"] is True
            assert drift["trusted_catalog_shape_met"] is False
            after = {p["table"]: p["sha256"] for p in drift["policy_fingerprints"]}
            assert after["documents"] != fingerprints["documents"]
            assert all(after[t] == fingerprints[t] for t in fingerprints if t != "documents")
            assert drift["reviewed_definition_match_proven"] is False
            connection.exec_driver_sql("RESET SESSION AUTHORIZATION")
            connection.exec_driver_sql(
                "CREATE POLICY aqlyra_unexpected_public ON public.documents FOR SELECT TO PUBLIC USING (true)"
            )
            connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_catalog_test_login")
            row = connection.execute(text(AUDIT.read_text())).mappings().one()
            assert row["total_private_policies"] == 21
            assert row["catalog_prerequisites_met"] is False
        finally:
            transaction.rollback()
