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
