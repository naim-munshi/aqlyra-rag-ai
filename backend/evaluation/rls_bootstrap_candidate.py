"""Disposable-only bootstrap candidate for PostgreSQL 16+ managed role creation.

Ordinary CREATEROLE users cannot revoke bootstrap-superuser ADMIN grants.
Use a short-lived role to create exactly the four definer owners, remove
temporary installer memberships, and drop the short-lived creator. This
module is NOT a migration, does not rotate existing roles, and never runs
against production. Test callers must wrap the entire operation in a
rollback-capable transaction.
"""
from uuid import uuid4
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


def _require_test_transaction(connection):
    db, current, login, superuser, createrole, major = connection.execute(text(
        "SELECT pg_catalog.current_database(), current_user::text, session_user::text,"
        " rolsuper,rolcreaterole,pg_catalog.current_setting('server_version_num')::int/10000"
        " FROM pg_catalog.pg_roles WHERE rolname=current_user"
    )).one()
    if (not connection.in_transaction() or connection.get_isolation_level() == "AUTOCOMMIT"
            or not db.endswith("_test") or not current.startswith("aqlyra_boot_operator_")
            or current != login or superuser or not createrole or major not in (16, 18)):
        raise RuntimeError("Requires isolated CI database and non-superuser disposable installer")
    return current


def prepare_definer_owners(connection, canonical_sql):
    operator = _require_test_transaction(connection)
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


def finish_definer_owners(connection, creator):
    operator = _require_test_transaction(connection)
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
