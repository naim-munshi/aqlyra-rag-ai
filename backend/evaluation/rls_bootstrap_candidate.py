"""Disposable-only bootstrap candidate for PostgreSQL 16+ managed role creation.

Ordinary CREATEROLE users cannot revoke bootstrap-superuser ADMIN grants.
Use a short-lived role to create exactly the four definer owners, remove
temporary installer memberships, and drop the short-lived creator. This
module is NOT a migration, does not rotate existing roles, and never runs
against production. CI and the exact synthetic provider rollback runner must
wrap the entire operation in a rollback-only transaction.
"""
from uuid import uuid4
import os
import re

from sqlalchemy import text


DEFINER_OWNERS = (
    "aqlyra_identity_verifier", "aqlyra_metrics_owner",
    "aqlyra_queue_owner", "aqlyra_quota_owner",
)


def _identifier(value):
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", value):
        raise ValueError("Unexpected disposable role identifier")
    return '"' + value + '"'


def _require_test_transaction(connection, *, provider_rollback=False):
    db, current, login, superuser, createrole, major = connection.execute(text(
        "SELECT pg_catalog.current_database(), current_user::text, session_user::text,"
        " rolsuper,rolcreaterole,pg_catalog.current_setting('server_version_num')::int/10000"
        " FROM pg_catalog.pg_roles WHERE rolname=current_user"
    )).one()
    if (not connection.in_transaction() or connection.get_isolation_level() == "AUTOCOMMIT"
            or current != login or superuser or not createrole or major not in (16, 18)):
        raise RuntimeError("Requires a non-superuser transactional installer")
    if provider_rollback:
        from evaluation.rls_provider_benchmark import guarded_url, DATABASE
        url = guarded_url(connection.engine.url, "rehearsal_owner")
        if (db != DATABASE or current != "rehearsal_owner" or major != 18
                or "-pooler" in url.host or os.environ.get("APP_ENV", "").lower() == "production"):
            raise RuntimeError("Only the dedicated direct synthetic Neon rollback target is allowed")
    elif not db.endswith("_test") or not current.startswith("aqlyra_boot_operator_"):
        raise RuntimeError("Requires isolated CI database and non-superuser disposable installer")
    return current


def prepare_definer_owners(connection, canonical_sql, *, provider_rollback=False):
    operator = _require_test_transaction(connection, provider_rollback=provider_rollback)
    declarations = {}
    for name in DEFINER_OWNERS:
        matches = re.findall(r"^CREATE ROLE " + name + r" [^;\n]+;$",
                             canonical_sql, re.MULTILINE)
        if len(matches) != 1:
            raise RuntimeError("Canonical definer-owner declaration changed")
        declarations[name] = matches[0]
    count = connection.execute(text(
        "SELECT count(*) FROM pg_catalog.pg_roles WHERE rolname = ANY(:names)"
    ), {"names": list(DEFINER_OWNERS)}).scalar_one()
    if count != 0:
        raise RuntimeError("Fresh install only; existing owner roles must not be modified")
    creator = "aqlyra_boot_creator_" + uuid4().hex
    qcreator, qoperator = _identifier(creator), _identifier(operator)
    connection.exec_driver_sql(
        "CREATE ROLE " + qcreator
        + " NOLOGIN NOINHERIT CREATEROLE NOSUPERUSER NOCREATEDB NOREPLICATION NOBYPASSRLS"
    )
    connection.exec_driver_sql(
        "GRANT " + qcreator + " TO " + qoperator + " WITH INHERIT FALSE, SET TRUE"
    )
    connection.exec_driver_sql("SET LOCAL ROLE " + qcreator)
    try:
        for name, declaration in declarations.items():
            connection.exec_driver_sql(declaration)
            # Temporary ownership access, never ADMIN. Explicit grantor makes
            # cleanup deterministic rather than depending on grantor choice.
            connection.exec_driver_sql(
                "GRANT " + _identifier(name) + " TO " + qoperator
                + " WITH ADMIN FALSE, INHERIT TRUE, SET TRUE GRANTED BY " + qcreator
            )
            canonical_sql = canonical_sql.replace(declaration, "", 1)
    finally:
        # The caller rolls back the whole transaction on any failure.
        if not connection.invalidated:
            connection.exec_driver_sql("RESET ROLE")
    rows = connection.execute(text(
        "SELECT target.rolname::text, member.rolname::text,"
        " m.admin_option,m.inherit_option,m.set_option"
        " FROM pg_catalog.pg_auth_members m JOIN pg_catalog.pg_roles target ON target.oid=m.roleid"
        " JOIN pg_catalog.pg_roles member ON member.oid=m.member"
        " WHERE target.rolname=ANY(:names)"
    ), {"names": list(DEFINER_OWNERS)}).all()
    expected = {(name, creator, True, False, False) for name in DEFINER_OWNERS}
    expected.update((name, operator, False, True, True) for name in DEFINER_OWNERS)
    if set(map(tuple, rows)) != expected or len(rows) != 8:
        raise RuntimeError("Unexpected temporary owner membership graph")
    return creator, canonical_sql


def finish_definer_owners(connection, creator, *, provider_rollback=False):
    operator = _require_test_transaction(connection, provider_rollback=provider_rollback)
    if not re.fullmatch(r"aqlyra_boot_creator_[0-9a-f]{32}", creator):
        raise ValueError("Only the new disposable bootstrap role can be retired")
    qcreator, qoperator = _identifier(creator), _identifier(operator)
    connection.exec_driver_sql("SET LOCAL ROLE " + qcreator)
    for name in DEFINER_OWNERS:
        connection.exec_driver_sql(
            "REVOKE " + _identifier(name) + " FROM " + qoperator + " GRANTED BY " + qcreator
        )
    connection.exec_driver_sql("RESET ROLE")
    # RESTRICT (default): no DROP OWNED, no CASCADE, no deletion of data.
    connection.exec_driver_sql("DROP ROLE " + qcreator)
    remaining = connection.execute(text(
        "SELECT count(*) FROM pg_catalog.pg_auth_members m"
        " JOIN pg_catalog.pg_roles target ON target.oid=m.roleid"
        " WHERE target.rolname=ANY(:names)"
    ), {"names": list(DEFINER_OWNERS)}).scalar_one()
    if remaining != 0 or connection.execute(text(
        "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname=:creator)"
    ), {"creator": creator}).scalar_one():
        raise RuntimeError("Definer-owner membership cleanup incomplete")


# Inventory from the existing synthetic Neon fixture; compare object OIDs
# before/after rather than recreating tables, functions or policies.
EXPECTED_DEPENDENCIES = {
    "aqlyra_identity_verifier": 5, "aqlyra_metrics_owner": 36,
    "aqlyra_queue_owner": 13, "aqlyra_quota_owner": 13,
}
OWNED_OBJECTS = {
    "aqlyra_identity_verifier": (
        ("SCHEMA", "aqlyra_identity"),
        ("TABLE", "aqlyra_identity.signing_key"),
        ("FUNCTION", "aqlyra_identity.current_tenant()"),
        ("FUNCTION", "aqlyra_identity.install_assertion(text)"),
    ),
    "aqlyra_metrics_owner": (
        ("SCHEMA", "aqlyra_admin_metrics"),
        ("FUNCTION", "aqlyra_admin_metrics.overview()"),
        ("FUNCTION", "aqlyra_admin_metrics.rag_coverage()"),
    ),
    "aqlyra_queue_owner": (
        ("SCHEMA", "aqlyra_worker_queue"),
        ("FUNCTION", "aqlyra_worker_queue.claim_next()"),
        ("FUNCTION", "aqlyra_worker_queue.reclaim_stale()"),
    ),
    "aqlyra_quota_owner": (
        ("SCHEMA", "aqlyra_quota"),
        ("TABLE", "aqlyra_quota.usage_events"),
        ("FUNCTION", "aqlyra_quota.record_usage(uuid,uuid,date,integer,integer,numeric)"),
    ),
}
EXPECTED_GRANTS = {
    "aqlyra_identity_verifier": 1, "aqlyra_metrics_owner": 8,
    "aqlyra_queue_owner": 3, "aqlyra_quota_owner": 4,
}
EXPECTED_POLICIES = {
    "aqlyra_identity_verifier": 0, "aqlyra_metrics_owner": 7,
    "aqlyra_queue_owner": 1, "aqlyra_quota_owner": 1,
}


def _dependencies(connection, names):
    rows = connection.execute(text(
        "SELECT r.rolname::text,d.dbid,d.classid,d.objid,d.objsubid,d.deptype,"
        " d.dbid=(SELECT oid FROM pg_catalog.pg_database"
        " WHERE datname=pg_catalog.current_database()) AS local"
        " FROM pg_catalog.pg_shdepend d JOIN pg_catalog.pg_roles r"
        " ON d.refclassid='pg_catalog.pg_authid'::regclass AND d.refobjid=r.oid"
        " WHERE r.rolname=ANY(:names)"
    ), {"names": list(names)}).all()
    inventory = {name: set() for name in names}
    for name, dbid, cls, obj, sub, kind, local in rows:
        if not local:
            raise RuntimeError("Unexpected shared or cross-database owner dependency")
        inventory[name].add((dbid, cls, obj, sub, kind))
    return inventory


def rotate_existing_definer_owners(connection, canonical_sql, *, provider_rollback=False):
    """Transactional remediation candidate, for disposable CI or rollback-only runner.

    Never use DROP OWNED, CASCADE, REASSIGN OWNED, or recreate application
    objects. Require exact known dependencies, grants and policy inventory,
    transfer only named objects, and retire old roles only when dependency-free.
    """
    operator = _require_test_transaction(connection, provider_rollback=provider_rollback)
    qoperator = _identifier(operator)
    previous = _dependencies(connection, DEFINER_OWNERS)
    if {name: len(rows) for name, rows in previous.items()} != EXPECTED_DEPENDENCIES:
        raise RuntimeError("Unexpected existing definer dependency inventory")
    memberships = connection.execute(text(
        "SELECT t.rolname::text,m.rolname::text,g.rolsuper,"
        " a.admin_option,a.inherit_option,a.set_option"
        " FROM pg_catalog.pg_auth_members a"
        " JOIN pg_catalog.pg_roles t ON t.oid=a.roleid"
        " JOIN pg_catalog.pg_roles m ON m.oid=a.member"
        " JOIN pg_catalog.pg_roles g ON g.oid=a.grantor"
        " WHERE t.rolname=ANY(:names)"
    ), {"names": list(DEFINER_OWNERS)}).all()
    expected = {(name, operator, True, True, False, False) for name in DEFINER_OWNERS}
    if set(map(tuple, memberships)) != expected or len(memberships) != 4:
        raise RuntimeError("Unexpected pre-rotation owner membership graph")
    grants, policies = {}, {}
    for name in DEFINER_OWNERS:
        grants[name] = re.findall(r"^GRANT ([^;]+?) TO " + name + r";", canonical_sql, re.MULTILINE)
        policies[name] = re.findall(
            r"^CREATE POLICY (\w+) ON (public\.\w+) FOR (?:SELECT|ALL) TO " + name + r"\b",
            canonical_sql, re.MULTILINE)
        if len(grants[name]) != EXPECTED_GRANTS[name] or len(policies[name]) != EXPECTED_POLICIES[name]:
            raise RuntimeError("Canonical owner grant or policy inventory changed")
    retired = {name: "aqlyra_retired_" + uuid4().hex for name in DEFINER_OWNERS}
    for name, old in retired.items():
        connection.exec_driver_sql(
            "GRANT " + _identifier(name) + " TO " + qoperator
            + " WITH ADMIN FALSE, INHERIT TRUE, SET TRUE GRANTED BY " + qoperator)
        connection.exec_driver_sql("ALTER ROLE " + _identifier(name) + " RENAME TO " + _identifier(old))
    creator, _ = prepare_definer_owners(connection, canonical_sql, provider_rollback=provider_rollback)
    for name, old in retired.items():
        for kind, obj in OWNED_OBJECTS[name]:
            connection.exec_driver_sql("ALTER " + kind + " " + obj + " OWNER TO " + _identifier(name))
        for grant in grants[name]:
            connection.exec_driver_sql("GRANT " + grant + " TO " + _identifier(name))
            connection.exec_driver_sql("REVOKE " + grant + " FROM " + _identifier(old))
        for policy, table in policies[name]:
            connection.exec_driver_sql("ALTER POLICY " + _identifier(policy) + " ON " + table
                                       + " TO " + _identifier(name))
    if _dependencies(connection, DEFINER_OWNERS) != previous:
        raise RuntimeError("Owner dependency object identity changed")
    if any(_dependencies(connection, retired.values()).values()):
        raise RuntimeError("Unexpected remaining retired role dependency")
    for old in retired.values():
        connection.exec_driver_sql("DROP ROLE " + _identifier(old))
    finish_definer_owners(connection, creator, provider_rollback=provider_rollback)
    if _dependencies(connection, DEFINER_OWNERS) != previous:
        raise RuntimeError("Owner dependency inventory changed during cleanup")


def projected_api_audit(original):
    """Catalog-only projection for uncommitted DDL in a different session.

    NEVER use the projected result as a real-login or release acceptance
    result. Keep all string literals (including deparsed policy comparisons)
    untouched. The caller must prove the pre-DDL projection exactly matches
    the real restricted-login report and verify that rollback restored it.
    """
    if not isinstance(original, str) or not original.startswith("-- Read-only catalog audit."):
        raise ValueError("Expected the canonical read-only catalog audit")
    parts = re.split(r"('(?:[^']|'')*')", original)
    return "".join(
        part if index % 2 else re.sub(
            r"(?<![\w.])(?:session_user|current_user)(?!\w)",
            "'aqlyra_api_login'::pg_catalog.name", part, flags=re.IGNORECASE)
        for index, part in enumerate(parts)
    )


def verify_rotation_delta(before, after):
    changed = {"trusted_catalog_shape_met", "isolated_metrics_function_candidates",
               "isolated_queue_function_candidates", "isolated_quota_function_candidates"}
    expected = {"isolated_metrics_function_candidates": 2,
                "isolated_queue_function_candidates": 2,
                "isolated_quota_function_candidates": 1}
    if (before.get("trusted_catalog_shape_met") is not False
            or before.get("catalog_prerequisites_met") is not True
            or after.get("trusted_catalog_shape_met") is not True
            or before.get("production_approved") is not False
            or after.get("production_approved") is not False
            or any(before.get(k) != 0 or after.get(k) != v for k, v in expected.items())
            or {k:v for k,v in before.items() if k not in changed} !=
               {k:v for k,v in after.items() if k not in changed}):
        raise RuntimeError("Unexpected catalog delta during owner rotation")
