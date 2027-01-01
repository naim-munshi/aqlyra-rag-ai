"""Fail-closed guard for the restricted Neon tenant database login."""
from sqlalchemy import text

_ROLE_CHECKS = (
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
)

# At admission verify the concrete catalogs as well as ownership dependencies.
# In every transaction PostgreSQL maintains owner edges for non-pinned roles.
# Reject *any* ownership across databases, including objects outside public.
# No role decision or JWT is reused across transactions.
_OWNER_CHECK = (
    "AND NOT EXISTS (SELECT 1 FROM allowed WHERE oid < 16384) "
    "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_shdepend dep "
    "JOIN allowed a ON dep.refobjid=a.oid "
    "WHERE dep.refclassid='pg_catalog.pg_authid'::pg_catalog.regclass AND dep.deptype='o') "
)

GUARD_CTE = _ROLE_CHECKS + _OWNER_CHECK + (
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
_SWITCH = (
    "SELECT safe,CASE WHEN safe THEN "
    "pg_catalog.set_config('role','aqlyra_tenant_runtime',true) ELSE NULL END "
    "FROM checked"
)

V1_GUARD_SQL = text(GUARD_CTE + _SWITCH)
ADMISSION_SQL = GUARD_CTE + "SELECT safe FROM checked"
TRANSACTION_GUARD_SQL = text(_ROLE_CHECKS + _OWNER_CHECK + "AS safe) " + _SWITCH)

# Run on physical connection admission. This checks coverage, not expression
# equivalence. The independent catalog fingerprint audit remains required.
TENANT_COVERAGE_SQL = """
WITH scoped AS (
    SELECT c.oid, c.relrowsecurity, c.relforcerowsecurity
    FROM pg_catalog.pg_class c
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind = 'r'
      AND c.relname IN (
        'users', 'documents', 'conversations',
        'projects', 'memories', 'cloud_upload_intents',
        'study_cases', 'document_units', 'document_chunks',
        'embedding_records', 'memory_embeddings', 'messages',
        'conversation_documents', 'message_attachments', 'study_case_documents',
        'study_research_reports', 'study_universities', 'agent_runs',
        'agent_steps', 'agent_daily_usage'
      )
), tenant AS (
    SELECT oid FROM pg_catalog.pg_roles WHERE rolname = 'aqlyra_tenant_runtime'
)
SELECT count(*) = 20 AND bool_and(
    s.relrowsecurity AND s.relforcerowsecurity
    AND p.polcmd = '*' AND p.polpermissive
    AND p.polroles = ARRAY[t.oid]
    AND p.polqual IS NOT NULL AND p.polwithcheck IS NOT NULL
    AND EXISTS (
        SELECT 1 FROM pg_catalog.pg_depend d
        WHERE d.classid = 'pg_catalog.pg_policy'::pg_catalog.regclass
          AND d.objid = p.oid AND d.refclassid = 'pg_catalog.pg_proc'::pg_catalog.regclass
          -- API login has no USAGE on aqlyra_identity before SET LOCAL ROLE.
          -- Resolve the exact zero-argument function via metadata only.
          AND d.refobjid = (
              SELECT f.oid FROM pg_catalog.pg_proc f
              JOIN pg_catalog.pg_namespace ns ON ns.oid = f.pronamespace
              WHERE ns.nspname = 'aqlyra_identity' AND f.proname = 'current_tenant'
                AND f.pronargs = 0 AND f.prokind = 'f'
                AND f.prorettype = 'pg_catalog.text'::pg_catalog.regtype
          )
    )
    AND NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_policy extra
        WHERE extra.polrelid = s.oid AND extra.oid <> p.oid AND extra.polpermissive
          AND (0 = ANY(extra.polroles) OR t.oid = ANY(extra.polroles))
    )
) AS safe
FROM scoped s CROSS JOIN tenant t
JOIN pg_catalog.pg_policy p ON p.polname = 'aqlyra_tenant_scope'
WHERE p.polrelid = s.oid
"""

NEON_PROVIDER_SQL = """
SELECT count(*) = 3
FROM pg_catalog.pg_depend d
JOIN pg_catalog.pg_extension e ON e.oid = d.refobjid
WHERE d.classid = 'pg_catalog.pg_proc'::pg_catalog.regclass
  AND d.refclassid = 'pg_catalog.pg_extension'::pg_catalog.regclass
  AND d.deptype = 'e' AND e.extname = 'pg_session_jwt'
  AND d.objid IN (
      pg_catalog.to_regprocedure('auth.init()'),
      pg_catalog.to_regprocedure('auth.jwt_session_init(text)'),
      pg_catalog.to_regprocedure('auth.user_id()')
  )
"""
