-- Read-only catalog audit. Run from the actual ordinary API login before
-- any role switch. No application rows, credentials, DDL or data changes.
-- These are necessary conditions only; a green catalog does not establish
-- trusted identity, policy correctness, API isolation or production approval.
WITH scoped(name) AS (VALUES
    ('users'), ('documents'), ('conversations'), ('projects'), ('memories'),
    ('cloud_upload_intents'), ('study_cases'), ('document_units'),
    ('document_chunks'), ('embedding_records'), ('memory_embeddings'),
    ('messages'), ('conversation_documents'), ('message_attachments'),
    ('study_case_documents'), ('study_research_reports'), ('study_universities'),
    ('agent_runs'), ('agent_steps'), ('agent_daily_usage')
), sensitive(name) AS (VALUES
    ('email_verification_codes'), ('password_reset_codes'), ('refresh_sessions'),
    ('alembic_version')
), tables AS (
    SELECT c.oid, c.relname::text AS name, c.relrowsecurity AS rls,
           c.relforcerowsecurity AS forced, c.relowner
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r','p')
), reachable AS (
    SELECT r.* FROM pg_roles r
    WHERE pg_has_role(session_user, r.oid, 'MEMBER')
), result AS (
    SELECT
        current_setting('server_version_num')::integer / 10000 AS server_major,
        session_user = current_user AS unswitched_login,
        (SELECT rolcanlogin FROM pg_roles WHERE rolname=session_user) AS login_capable,
        (SELECT count(*) FROM scoped) AS expected_private_tables,
        (SELECT count(*) FROM tables JOIN scoped USING(name) WHERE rls) AS rls_private_tables,
        (SELECT count(*) FROM tables JOIN scoped USING(name) WHERE forced) AS forced_private_tables,
        (SELECT count(*) FROM tables t WHERE NOT EXISTS
            (SELECT 1 FROM scoped s WHERE s.name=t.name) AND NOT EXISTS
            (SELECT 1 FROM sensitive s WHERE s.name=t.name)) AS unclassified_tables,
        (SELECT count(*) FROM tables JOIN sensitive USING(name)) AS sensitive_tables_present,
        (SELECT count(*) FROM reachable WHERE rolsuper OR rolbypassrls
            OR rolcreaterole OR rolcreatedb OR rolreplication) AS privileged_reachable_roles,
        (SELECT count(*) FROM tables t JOIN reachable r ON r.oid=t.relowner) AS reachable_owned_tables,
        (SELECT count(*) FROM tables t JOIN sensitive USING(name)
            WHERE EXISTS (SELECT 1 FROM reachable r WHERE
                has_table_privilege(r.oid,t.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                OR has_any_column_privilege(r.oid,t.oid,'SELECT,INSERT,UPDATE,REFERENCES'))) AS accessible_sensitive_tables,
        (SELECT count(*) FROM tables t JOIN scoped USING(name)
            WHERE EXISTS (SELECT 1 FROM reachable r WHERE
                has_table_privilege(r.oid,t.oid,'TRUNCATE,TRIGGER'))) AS unsafe_private_table_grants,
        (SELECT count(*) FROM tables t JOIN scoped USING(name)
            WHERE EXISTS (SELECT 1 FROM reachable r WHERE
                has_table_privilege(r.oid,t.oid,'SELECT'))) AS readable_private_tables,
        (SELECT count(*) FROM pg_policies p JOIN scoped s ON p.tablename=s.name
            WHERE p.schemaname='public') AS total_private_policies,
        (SELECT count(*) FROM scoped s WHERE EXISTS (
            SELECT 1 FROM pg_policies p WHERE p.schemaname='public' AND p.tablename=s.name
                AND p.qual IS NOT NULL AND p.with_check IS NOT NULL
                AND p.cmd='ALL' AND NOT ('public'::name = ANY(p.roles))
                AND EXISTS (SELECT 1 FROM reachable r WHERE r.rolname=ANY(p.roles))
        )) AS private_tables_with_policy
)
SELECT result.*,
    (server_major >= 16 AND unswitched_login AND login_capable
     AND expected_private_tables=rls_private_tables
     AND expected_private_tables=forced_private_tables
     AND expected_private_tables=private_tables_with_policy
     AND expected_private_tables=total_private_policies
     AND expected_private_tables=readable_private_tables
     AND unclassified_tables=0 AND sensitive_tables_present=4
     AND privileged_reachable_roles=0 AND reachable_owned_tables=0
     AND accessible_sensitive_tables=0 AND unsafe_private_table_grants=0
    ) AS catalog_prerequisites_met,
    false AS production_approved
FROM result
