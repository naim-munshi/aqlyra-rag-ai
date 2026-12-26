"""Fail-closed guard for the restricted Neon tenant database login."""
from sqlalchemy import text

GUARD_CTE = (
    "WITH allowed AS MATERIALIZED (SELECT oid,rolname,rolsuper,rolbypassrls,"
    "rolcreaterole,rolcreatedb,rolreplication,rolcanlogin,rolinherit FROM pg_catalog.pg_roles "
    "WHERE rolname IN ('aqlyra_api_login','aqlyra_tenant_runtime')), "
    "checked AS MATERIALIZED (SELECT session_user = 'aqlyra_api_login' AND current_user = session_user "
    "AND NOT pg_catalog.pg_has_role(session_user,'pg_database_owner','MEMBER') "
    "AND EXISTS (SELECT 1 FROM allowed WHERE rolname=session_user AND rolcanlogin AND NOT rolinherit) "
    "AND EXISTS (SELECT 1 FROM allowed WHERE rolname='aqlyra_tenant_runtime' "
    "AND NOT rolcanlogin AND pg_catalog.pg_has_role(session_user,oid,'SET')) "
    "AND NOT EXISTS (SELECT 1 FROM allowed WHERE "
    "rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication) "
    "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m JOIN allowed a ON a.oid=m.member "
    "WHERE NOT EXISTS (SELECT 1 FROM allowed b WHERE b.oid=m.roleid)) "
    "AND NOT pg_catalog.has_database_privilege(session_user,pg_catalog.current_database(),'CREATE') "
    "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace n WHERE n.nspname='public' "
    "AND pg_catalog.has_schema_privilege(session_user,n.oid,'CREATE')) "
    "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace n JOIN allowed a ON a.oid=n.nspowner "
    "WHERE pg_catalog.left(n.nspname,3)<>'pg_' AND n.nspname<>'information_schema') "
    "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
    "JOIN allowed a ON a.oid=c.relowner WHERE pg_catalog.left(n.nspname,3)<>'pg_' AND n.nspname<>'information_schema') "
    "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace "
    "JOIN allowed a ON a.oid=p.proowner WHERE pg_catalog.left(n.nspname,3)<>'pg_' AND n.nspname<>'information_schema') "
    "AS safe) "
)

# One round trip checks the unswitched login, its complete reachable role
# boundary, ownership and privilege flags, then sets the transaction-local role.
# No xid allocation, signing coordinates, or authorization cache is involved.
V1_GUARD_SQL = text(
    GUARD_CTE + "SELECT safe,CASE WHEN safe THEN "
    "pg_catalog.set_config('role','aqlyra_tenant_runtime',true) ELSE NULL END "
    "FROM checked"
)
