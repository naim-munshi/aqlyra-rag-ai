-- Read-only catalog audit. Run from the actual ordinary API login before
-- any role switch. No application rows, credentials, DDL or data changes.
-- Catalog relations, functions and type references are explicitly qualified;
-- untrusted temporary relations cannot shadow the audit inputs.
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
), service_pairs(login_name,runtime_name) AS (VALUES
    ('aqlyra_api_login','aqlyra_tenant_runtime'),
    ('aqlyra_auth_login','aqlyra_auth_runtime'),
    ('aqlyra_recovery_login','aqlyra_recovery_runtime'),
    ('aqlyra_enrollment_login','aqlyra_enrollment_runtime'),
    ('aqlyra_google_login','aqlyra_google_runtime'),
    ('aqlyra_admin_login','aqlyra_admin_runtime'),
    ('aqlyra_worker_login','aqlyra_worker_runtime'),
    ('aqlyra_quota_login','aqlyra_quota_runtime'),
    ('aqlyra_migration_login','aqlyra_migration_owner')
), expected_roles(name,login) AS (
    SELECT login_name,true FROM service_pairs
    UNION ALL SELECT runtime_name,false FROM service_pairs
    UNION ALL SELECT name,false FROM (VALUES
        ('aqlyra_identity_owner'),('aqlyra_metrics_owner'),
        ('aqlyra_queue_owner'),('aqlyra_quota_owner')
    ) AS owners(name)
), service_memberships AS (
    SELECT member.rolname::pg_catalog.text AS member_name, target.rolname::pg_catalog.text AS target_name,
           m.admin_option,m.inherit_option,m.set_option
    FROM pg_catalog.pg_auth_members m JOIN pg_catalog.pg_roles member ON member.oid=m.member
    JOIN pg_catalog.pg_roles target ON target.oid=m.roleid
    JOIN expected_roles e ON e.name=member.rolname
), tables AS (
    SELECT c.oid, c.relname::pg_catalog.text AS name, c.relrowsecurity AS rls,
           c.relforcerowsecurity AS forced, c.relowner
    FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r','p')
), reachable AS (
    SELECT r.* FROM pg_catalog.pg_roles r
    WHERE pg_catalog.pg_has_role(session_user, r.oid, 'MEMBER')
), revision_reader AS (
    -- The only permitted metadata read is a direct, non-delegable column
    -- grant. Table-level grants are tested separately, even on a one-column table.
    SELECT t.oid, a.attnum, acl.grantee
    FROM tables t
    JOIN pg_catalog.pg_attribute a ON a.attrelid=t.oid
    CROSS JOIN LATERAL pg_catalog.aclexplode(a.attacl) acl
    JOIN pg_catalog.pg_roles r ON r.oid=acl.grantee
    WHERE t.name='alembic_version' AND a.attname='version_num'
      AND a.attnum>0 AND NOT a.attisdropped AND r.rolname='aqlyra_api_login'
      AND acl.privilege_type='SELECT' AND NOT acl.is_grantable
), unexpected_access AS (
    SELECT t.oid, r.rolname
    FROM tables t CROSS JOIN reachable r
    WHERE pg_catalog.has_table_privilege(r.oid,t.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
       OR pg_catalog.has_any_column_privilege(r.oid,t.oid,'INSERT,UPDATE,REFERENCES')
       OR EXISTS (
           SELECT 1 FROM pg_catalog.pg_attribute a
           WHERE a.attrelid=t.oid AND a.attnum>0 AND NOT a.attisdropped
             AND pg_catalog.has_column_privilege(r.oid,t.oid,a.attnum,'SELECT')
             AND NOT EXISTS (
                 SELECT 1 FROM revision_reader rr
                 WHERE rr.oid=t.oid AND rr.attnum=a.attnum AND rr.grantee=r.oid
             )
       )
), verifier AS (
    -- Resolve the exact zero-argument function from catalogs. Name-to-regprocedure
    -- resolution requires schema USAGE, which the unswitched login must not have.
    SELECT p.oid
    FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='aqlyra_identity' AND p.proname='current_tenant'
      AND p.pronargs=0 AND p.prokind='f'
), policy_inventory AS (
    SELECT p.tablename::pg_catalog.text AS name, p.policyname, p.permissive, p.cmd, p.roles,
           p.qual, p.with_check,
           EXISTS (
               SELECT 1 FROM pg_catalog.pg_policy pol
               JOIN tables t ON t.oid=pol.polrelid
               JOIN pg_catalog.pg_depend dep ON dep.classid='pg_catalog.pg_policy'::pg_catalog.regclass
                 AND dep.objid=pol.oid AND dep.refclassid='pg_catalog.pg_proc'::pg_catalog.regclass
               WHERE t.name=p.tablename AND pol.polname=p.policyname
                 AND dep.refobjid=(SELECT oid FROM verifier)
           ) AS verifier_dependency
    FROM pg_catalog.pg_policies p JOIN scoped s ON p.tablename=s.name
    WHERE p.schemaname='public'
), result AS (
    SELECT
        pg_catalog.current_setting('server_version_num')::pg_catalog.int4 / 10000 AS server_major,
        session_user = current_user AS unswitched_login,
        (pg_catalog.to_regprocedure('auth.init()') IS NOT NULL
         AND pg_catalog.to_regprocedure('auth.user_id()') IS NOT NULL
         AND pg_catalog.to_regprocedure('auth.jwt_session_init(text)') IS NOT NULL)
            AS neon_jwt_function_surface_present,
        (SELECT rolcanlogin FROM pg_catalog.pg_roles WHERE rolname=session_user) AS login_capable,
        (SELECT pg_catalog.count(*) FROM scoped) AS expected_private_tables,
        (SELECT pg_catalog.count(*) FROM expected_roles) AS expected_service_roles,
        (SELECT pg_catalog.count(*) FROM expected_roles e JOIN pg_catalog.pg_roles r ON r.rolname=e.name
            WHERE r.rolcanlogin=e.login AND (NOT e.login OR NOT r.rolinherit)
              AND NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication))
            AS safe_service_roles,
        (SELECT pg_catalog.count(*) FROM service_pairs p WHERE EXISTS (
            SELECT 1 FROM service_memberships m WHERE m.member_name=p.login_name
                AND m.target_name=p.runtime_name AND NOT m.admin_option
                AND NOT m.inherit_option AND m.set_option))
            AS exact_service_memberships,
        (SELECT pg_catalog.count(*) FROM service_memberships m WHERE NOT EXISTS (
            SELECT 1 FROM service_pairs p WHERE m.member_name=p.login_name
                AND m.target_name=p.runtime_name AND NOT m.admin_option
                AND NOT m.inherit_option AND m.set_option))
            AS unexpected_service_memberships,
        COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
            'name',r.rolname,'sha256',pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.jsonb_build_array(
                r.rolname,r.rolcanlogin,r.rolinherit,r.rolsuper,r.rolbypassrls,
                r.rolcreaterole,r.rolcreatedb,r.rolreplication)::pg_catalog.text,'UTF8')),'hex'))
            ORDER BY r.rolname) FROM expected_roles e JOIN pg_catalog.pg_roles r ON r.rolname=e.name),
            '[]'::pg_catalog.jsonb) AS service_role_fingerprints,
        COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
            'member',m.member_name,'role',m.target_name,
            'admin',m.admin_option,'inherit',m.inherit_option,'set',m.set_option)
            ORDER BY m.member_name,m.target_name,m.admin_option,m.inherit_option,m.set_option)
            FROM service_memberships m),'[]'::pg_catalog.jsonb) AS service_membership_inventory,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            JOIN pg_catalog.pg_roles o ON o.oid=p.proowner
            WHERE n.nspname='aqlyra_identity' AND p.proname='install_jwt'
              AND pg_catalog.oidvectortypes(p.proargtypes)='text' AND p.prorettype='pg_catalog.text'::pg_catalog.regtype
              AND NOT p.prosecdef AND p.provolatile='v'
              AND p.proconfig=ARRAY['search_path=pg_catalog, auth, pg_temp']
              AND o.rolname='aqlyra_identity_owner' AND NOT o.rolcanlogin
              AND NOT EXISTS (SELECT 1 FROM pg_catalog.aclexplode(COALESCE(p.proacl,pg_catalog.acldefault('f',p.proowner))) a
                  WHERE a.grantee=0 AND a.privilege_type='EXECUTE'))
            AS jwt_installer_candidates,
        (SELECT pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.pg_get_functiondef(p.oid),'UTF8')),'hex')
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='aqlyra_identity' AND p.proname='install_jwt'
              AND pg_catalog.oidvectortypes(p.proargtypes)='text') AS jwt_installer_sha256,
        (SELECT pg_catalog.count(*) FROM tables JOIN scoped USING(name) WHERE rls) AS rls_private_tables,
        (SELECT pg_catalog.count(*) FROM tables JOIN scoped USING(name) WHERE forced) AS forced_private_tables,
        (SELECT pg_catalog.count(*) FROM tables t WHERE NOT EXISTS
            (SELECT 1 FROM scoped s WHERE s.name=t.name) AND NOT EXISTS
            (SELECT 1 FROM sensitive s WHERE s.name=t.name)) AS unclassified_tables,
        (SELECT pg_catalog.count(*) FROM tables JOIN sensitive USING(name)) AS sensitive_tables_present,
        (SELECT pg_catalog.count(*) FROM reachable WHERE rolsuper OR rolbypassrls
            OR rolcreaterole OR rolcreatedb OR rolreplication) AS privileged_reachable_roles,
        (SELECT pg_catalog.count(*) FROM tables t JOIN reachable r ON r.oid=t.relowner) AS reachable_owned_tables,
        (SELECT pg_catalog.count(*)=1 FROM revision_reader) AS revision_read_granted,
        (SELECT pg_catalog.count(*) FROM tables t JOIN sensitive USING(name)
            WHERE EXISTS (SELECT 1 FROM unexpected_access u WHERE u.oid=t.oid)) AS accessible_sensitive_tables,
        (SELECT pg_catalog.count(*) FROM tables t JOIN scoped USING(name)
            WHERE EXISTS (SELECT 1 FROM reachable r WHERE
                pg_catalog.has_table_privilege(r.oid,t.oid,'TRUNCATE,TRIGGER'))) AS unsafe_private_table_grants,
        (SELECT pg_catalog.count(*) FROM tables t JOIN scoped USING(name)
            WHERE EXISTS (SELECT 1 FROM reachable r WHERE
                pg_catalog.has_table_privilege(r.oid,t.oid,'SELECT')
                OR pg_catalog.has_any_column_privilege(r.oid,t.oid,'SELECT'))) AS readable_private_tables,
        COALESCE((SELECT con.convalidated AND con.contype='f' AND con.confrelid=t.oid
            AND con.confdeltype='n' AND con.confupdtype='a'
            AND NOT con.condeferrable
            AND con.conkey=ARRAY[d.attnum,p.attnum]
            AND con.confkey=ARRAY[d.attnum,i.attnum]
            AND con.confdelsetcols=ARRAY[p.attnum]
            FROM tables t JOIN pg_catalog.pg_constraint con ON con.conrelid=t.oid
            JOIN pg_catalog.pg_attribute d ON d.attrelid=t.oid AND d.attname='document_id'
            JOIN pg_catalog.pg_attribute p ON p.attrelid=t.oid AND p.attname='parent_chunk_id'
            JOIN pg_catalog.pg_attribute i ON i.attrelid=t.oid AND i.attname='id'
            WHERE t.name='document_chunks'
              AND con.conname='fk_document_chunks_same_document_parent'),false)
            AS same_document_parent_fk_validated,
        COALESCE((SELECT con.convalidated AND con.contype='f' AND con.confrelid=u.oid
            AND con.confdeltype='c' AND con.confupdtype='a' AND con.confmatchtype='s'
            AND NOT con.condeferrable
            AND con.conkey=ARRAY[d.attnum,p.attnum]
            AND con.confkey=ARRAY[ud.attnum,ui.attnum]
            FROM tables t JOIN pg_catalog.pg_constraint con ON con.conrelid=t.oid
            JOIN tables u ON u.name='document_units'
            JOIN pg_catalog.pg_attribute d ON d.attrelid=t.oid AND d.attname='document_id'
            JOIN pg_catalog.pg_attribute p ON p.attrelid=t.oid AND p.attname='document_unit_id'
            JOIN pg_catalog.pg_attribute ud ON ud.attrelid=u.oid AND ud.attname='document_id'
            JOIN pg_catalog.pg_attribute ui ON ui.attrelid=u.oid AND ui.attname='id'
            WHERE t.name='document_chunks'
              AND con.conname='fk_document_chunks_same_document_unit'),false)
            AS same_document_unit_fk_validated,
        session_user='aqlyra_api_login' AS expected_api_login_name,
        (SELECT NOT rolinherit FROM pg_catalog.pg_roles WHERE rolname=session_user) AS login_noinherit,
        (SELECT pg_catalog.count(*) FROM reachable WHERE rolname NOT IN
            ('aqlyra_api_login','aqlyra_tenant_runtime')) AS unexpected_reachable_roles,
        COALESCE((SELECT NOT rolcanlogin AND pg_catalog.pg_has_role(session_user,oid,'SET')
            FROM pg_catalog.pg_roles WHERE rolname='aqlyra_tenant_runtime'),false) AS explicit_tenant_role_available,
        (SELECT pg_catalog.count(*) FROM unexpected_access WHERE rolname=session_user)
            AS direct_login_public_data_grants,
        (SELECT pg_catalog.count(*) FROM tables t JOIN pg_catalog.pg_attribute a ON a.attrelid=t.oid
            WHERE t.name='users' AND a.attnum>0 AND NOT a.attisdropped
              AND a.attname NOT IN ('id','email','username','email_verified_at','auth_epoch','is_active','created_at','updated_at')
              AND EXISTS (SELECT 1 FROM reachable r WHERE pg_catalog.has_column_privilege(r.oid,t.oid,a.attnum,'SELECT')))
            AS unexpected_user_read_columns,
        (SELECT pg_catalog.count(*) FROM tables t JOIN pg_catalog.pg_attribute a ON a.attrelid=t.oid
            WHERE t.name='users' AND a.attnum>0 AND NOT a.attisdropped
              AND a.attname NOT IN ('username','updated_at')
              AND EXISTS (SELECT 1 FROM reachable r WHERE pg_catalog.has_column_privilege(r.oid,t.oid,a.attnum,'UPDATE')))
            AS unexpected_user_write_columns,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_roles r
            WHERE r.rolname IN (
                'aqlyra_tenant_runtime','aqlyra_recovery_runtime','aqlyra_enrollment_runtime',
                'aqlyra_google_runtime','aqlyra_admin_runtime','aqlyra_worker_runtime',
                'aqlyra_quota_runtime','aqlyra_identity_owner','aqlyra_metrics_owner',
                'aqlyra_queue_owner','aqlyra_quota_owner'
            )
            AND (
                pg_catalog.has_column_privilege(r.oid,'public.users','hashed_password','SELECT')
                OR (
                    r.rolname <> 'aqlyra_google_runtime'
                    AND pg_catalog.has_column_privilege(r.oid,'public.users','google_subject','SELECT')
                )
            )
        ) AS restricted_service_secret_read_roles,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_roles r
            WHERE r.rolname='aqlyra_auth_runtime'
              AND pg_catalog.has_column_privilege(r.oid,'public.users','google_subject','SELECT')
        ) AS auth_google_subject_read_roles,
        (SELECT pg_catalog.count(*) FROM reachable r WHERE pg_catalog.has_database_privilege(r.oid,pg_catalog.current_database(),'CREATE'))
            AS reachable_database_create_roles,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_namespace n WHERE pg_catalog.left(n.nspname,3)<>'pg_'
            AND n.nspname<>'information_schema' AND EXISTS
            (SELECT 1 FROM reachable r WHERE pg_catalog.has_schema_privilege(r.oid,n.oid,'CREATE')))
            AS writable_user_schemas,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_namespace n JOIN reachable r ON r.oid=n.nspowner
            WHERE pg_catalog.left(n.nspname,3)<>'pg_' AND n.nspname<>'information_schema') AS reachable_owned_schemas,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            JOIN reachable r ON r.oid=c.relowner
            WHERE pg_catalog.left(n.nspname,3)<>'pg_' AND n.nspname<>'information_schema')
            AS reachable_owned_relations,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            JOIN reachable r ON r.oid=p.proowner
            WHERE pg_catalog.left(n.nspname,3)<>'pg_' AND n.nspname<>'information_schema')
            AS reachable_owned_routines,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE c.relkind IN ('v','m') AND pg_catalog.left(n.nspname,3)<>'pg_'
              AND n.nspname<>'information_schema'
              AND EXISTS (SELECT 1 FROM reachable r WHERE
                pg_catalog.has_table_privilege(r.oid,c.oid,'SELECT,INSERT,UPDATE,DELETE')
                OR pg_catalog.has_any_column_privilege(r.oid,c.oid,'SELECT,INSERT,UPDATE')))
            AS reachable_unreviewed_views,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE p.prosecdef AND pg_catalog.left(n.nspname,3)<>'pg_' AND n.nspname<>'information_schema'
              AND p.oid IS DISTINCT FROM (SELECT oid FROM verifier)
              -- Neon-owned pg_session_jwt routines are an explicit provider trust
              -- boundary; arbitrary application SECURITY DEFINER routines remain denied.
              AND NOT EXISTS (
                  SELECT 1 FROM pg_catalog.pg_depend dep
                  JOIN pg_catalog.pg_extension ext ON ext.oid=dep.refobjid
                  WHERE dep.classid='pg_catalog.pg_proc'::pg_catalog.regclass
                    AND dep.objid=p.oid
                    AND dep.refclassid='pg_catalog.pg_extension'::pg_catalog.regclass
                    AND ext.extname='pg_session_jwt'
              )
              AND EXISTS (SELECT 1 FROM reachable r WHERE pg_catalog.has_function_privilege(r.oid,p.oid,'EXECUTE')))
            AS reachable_unreviewed_definers,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE c.relkind IN ('r','p','f') AND n.nspname<>'public'
              AND pg_catalog.left(n.nspname,3)<>'pg_' AND n.nspname<>'information_schema'
              AND EXISTS (SELECT 1 FROM reachable r WHERE
                pg_catalog.has_table_privilege(r.oid,c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                OR pg_catalog.has_any_column_privilege(r.oid,c.oid,'SELECT,INSERT,UPDATE,REFERENCES')))
            AS reachable_nonpublic_data_tables,
        (SELECT pg_catalog.count(*) FROM reachable r WHERE r.rolname IN
            ('aqlyra_identity_owner','aqlyra_auth_runtime','aqlyra_admin_runtime','aqlyra_worker_runtime',
             'aqlyra_auth_login','aqlyra_admin_login','aqlyra_worker_login',
             'aqlyra_recovery_login','aqlyra_recovery_runtime',
             'aqlyra_enrollment_login','aqlyra_enrollment_runtime',
             'aqlyra_google_login','aqlyra_google_runtime','aqlyra_metrics_owner','aqlyra_queue_owner',
             'aqlyra_quota_login','aqlyra_quota_runtime','aqlyra_quota_owner',
             'aqlyra_migration_owner','aqlyra_migration_login'))
            AS reachable_separated_roles,
        (SELECT pg_catalog.count(*) FROM tables t JOIN pg_catalog.pg_attribute a ON a.attrelid=t.oid
            WHERE t.name='users' AND a.attnum>0 AND NOT a.attisdropped
              AND a.attname IN ('hashed_password','google_subject')
              AND EXISTS (SELECT 1 FROM reachable r WHERE pg_catalog.has_column_privilege(r.oid,t.oid,a.attnum,'SELECT')))
            AS readable_user_secret_columns,
        (SELECT pg_catalog.count(*) FROM tables t JOIN pg_catalog.pg_attribute a ON a.attrelid=t.oid
            WHERE t.name='users' AND a.attnum>0 AND NOT a.attisdropped
              AND a.attname IN ('auth_epoch','email_verified_at','is_active','hashed_password','google_subject')
              AND EXISTS (SELECT 1 FROM reachable r WHERE pg_catalog.has_column_privilege(r.oid,t.oid,a.attnum,'UPDATE')))
            AS writable_user_security_columns,
        (SELECT pg_catalog.count(*) FROM tables t WHERE t.name='agent_daily_usage'
            AND EXISTS (SELECT 1 FROM reachable r WHERE
                pg_catalog.has_table_privilege(r.oid,t.oid,'INSERT,UPDATE,DELETE')
                OR pg_catalog.has_any_column_privilege(r.oid,t.oid,'INSERT,UPDATE')))
            AS writable_metering_tables,
        (SELECT pg_catalog.count(*) FROM policy_inventory WHERE verifier_dependency
            AND policyname='aqlyra_tenant_scope' AND cmd='ALL'
            AND roles=ARRAY['aqlyra_tenant_runtime']::pg_catalog.name[]
            AND qual IS NOT NULL AND with_check=qual
            AND qual NOT LIKE '%aqlyra.tenant_user_id%'
            AND qual NOT LIKE '%current_setting(%'
            AND qual !~* '(^|[^a-z])or[[:space:]]+\(*[[:space:]]*true([^a-z]|$)')
            AS signed_policy_candidates,
        (SELECT pg_catalog.count(*) FROM policy_inventory WHERE name='users'
            AND policyname='aqlyra_auth_lifecycle' AND cmd='ALL'
            AND roles=ARRAY['aqlyra_auth_runtime']::pg_catalog.name[]
            AND qual=with_check
            AND pg_catalog.lower(qual)='(session_user = ''aqlyra_auth_login''::name)'
            AND NOT EXISTS (SELECT 1 FROM reachable r WHERE r.rolname=ANY(policy_inventory.roles)))
            AS isolated_auth_policy_candidates,
        (SELECT pg_catalog.count(*) FROM policy_inventory WHERE name='users'
            AND policyname='aqlyra_recovery_lifecycle' AND cmd='ALL'
            AND roles=ARRAY['aqlyra_recovery_runtime']::pg_catalog.name[]
            AND qual=with_check
            AND pg_catalog.lower(qual)='(session_user = ''aqlyra_recovery_login''::name)'
            AND NOT EXISTS (SELECT 1 FROM reachable r WHERE r.rolname=ANY(policy_inventory.roles)))
            AS isolated_recovery_policy_candidates,
        (SELECT pg_catalog.count(*) FROM policy_inventory WHERE name='users'
            AND roles=ARRAY['aqlyra_enrollment_runtime']::pg_catalog.name[]
            AND NOT EXISTS (SELECT 1 FROM reachable r WHERE r.rolname=ANY(policy_inventory.roles))
            AND (
              (policyname='aqlyra_enrollment_read' AND cmd='SELECT'
               AND pg_catalog.lower(qual)='(session_user = ''aqlyra_enrollment_login''::name)' AND with_check IS NULL)
              OR (policyname='aqlyra_enrollment_insert' AND cmd='INSERT' AND qual IS NULL
               AND pg_catalog.lower(with_check)='((session_user = ''aqlyra_enrollment_login''::name) and (email_verified_at is null) and (google_subject is null) and is_active and (auth_epoch = 0))')
              OR (policyname='aqlyra_enrollment_update' AND cmd='UPDATE'
               AND pg_catalog.lower(qual)='((session_user = ''aqlyra_enrollment_login''::name) and (email_verified_at is null) and (google_subject is null) and is_active)'
               AND pg_catalog.lower(with_check)='((session_user = ''aqlyra_enrollment_login''::name) and (google_subject is null) and is_active)')))
            AS isolated_enrollment_policy_candidates,
        (SELECT pg_catalog.count(*) FROM policy_inventory WHERE name='users'
            AND roles=ARRAY['aqlyra_google_runtime']::pg_catalog.name[]
            AND NOT EXISTS (SELECT 1 FROM reachable r WHERE r.rolname=ANY(policy_inventory.roles))
            AND (
              (policyname='aqlyra_google_read' AND cmd='SELECT'
               AND pg_catalog.lower(qual)='(session_user = ''aqlyra_google_login''::name)' AND with_check IS NULL)
              OR (policyname='aqlyra_google_insert' AND cmd='INSERT' AND qual IS NULL
               AND pg_catalog.lower(with_check)='((session_user = ''aqlyra_google_login''::name) and (email_verified_at is not null) and (google_subject is not null) and is_active and (auth_epoch = 0))')
              OR (policyname='aqlyra_google_update' AND cmd='UPDATE'
               AND pg_catalog.lower(qual)='((session_user = ''aqlyra_google_login''::name) and (email_verified_at is null) and (google_subject is null) and is_active)'
               AND pg_catalog.lower(with_check)='((session_user = ''aqlyra_google_login''::name) and (email_verified_at is not null) and (google_subject is not null) and is_active)')))
            AS isolated_google_policy_candidates,
        (SELECT pg_catalog.count(*) FROM policy_inventory WHERE name IN ('users','documents','conversations','messages','cloud_upload_intents','document_chunks','embedding_records')
            AND policyname='aqlyra_metrics_read' AND cmd='SELECT'
            AND roles=ARRAY['aqlyra_metrics_owner']::pg_catalog.name[]
            AND pg_catalog.lower(qual)='(session_user = ''aqlyra_admin_login''::name)' AND with_check IS NULL
            AND NOT EXISTS (SELECT 1 FROM reachable r WHERE r.rolname=ANY(policy_inventory.roles)))
            AS isolated_metrics_policy_candidates,
        (SELECT pg_catalog.count(*) FROM policy_inventory WHERE name='documents'
            AND policyname='aqlyra_queue_claim' AND cmd='ALL'
            AND roles=ARRAY['aqlyra_queue_owner']::pg_catalog.name[] AND qual=with_check
            AND pg_catalog.lower(qual)='(session_user = ''aqlyra_worker_login''::name)'
            AND NOT EXISTS (SELECT 1 FROM reachable r WHERE r.rolname=ANY(policy_inventory.roles)))
            AS isolated_queue_policy_candidates,
        (SELECT pg_catalog.count(*) FROM policy_inventory WHERE name='agent_daily_usage'
            AND policyname='aqlyra_quota_record' AND cmd='ALL'
            AND roles=ARRAY['aqlyra_quota_owner']::pg_catalog.name[] AND qual=with_check
            AND pg_catalog.lower(qual)='(session_user = ''aqlyra_quota_login''::name)'
            AND NOT EXISTS (SELECT 1 FROM reachable r WHERE r.rolname=ANY(policy_inventory.roles)))
            AS isolated_quota_policy_candidates,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            JOIN pg_catalog.pg_roles o ON o.oid=p.proowner
            WHERE n.nspname='aqlyra_quota' AND p.proname='record_usage'
              AND pg_catalog.oidvectortypes(p.proargtypes)='uuid, uuid, date, integer, integer, numeric'
              AND p.prorettype='pg_catalog.bool'::pg_catalog.regtype AND p.prosecdef AND p.provolatile='v'
              AND p.proconfig=ARRAY['search_path=pg_catalog, pg_temp']
              AND o.rolname='aqlyra_quota_owner' AND NOT o.rolcanlogin AND NOT o.rolsuper
              AND NOT o.rolbypassrls AND NOT o.rolcreaterole AND NOT o.rolcreatedb AND NOT o.rolreplication
              AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.roleid=o.oid)
              AND NOT EXISTS (SELECT 1 FROM pg_catalog.aclexplode(COALESCE(p.proacl,pg_catalog.acldefault('f',p.proowner))) a
                  WHERE a.grantee=0 AND a.privilege_type='EXECUTE')
              AND NOT EXISTS (SELECT 1 FROM reachable r WHERE pg_catalog.has_function_privilege(r.oid,p.oid,'EXECUTE')))
            AS isolated_quota_function_candidates,
        COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('function',p.proname,
            'sha256',pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.pg_get_functiondef(p.oid),'UTF8')),'hex')) ORDER BY p.proname)
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='aqlyra_quota' AND p.prokind='f'),'[]'::pg_catalog.jsonb)
            AS quota_function_fingerprints,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            JOIN pg_catalog.pg_roles o ON o.oid=p.proowner
            WHERE n.nspname='aqlyra_worker_queue' AND p.proname IN ('claim_next','reclaim_stale')
              AND p.pronargs=0 AND p.prosecdef AND p.provolatile='v'
              AND p.proconfig=ARRAY['search_path=pg_catalog, pg_temp']
              AND o.rolname='aqlyra_queue_owner' AND NOT o.rolcanlogin AND NOT o.rolsuper
              AND NOT o.rolbypassrls AND NOT o.rolcreaterole AND NOT o.rolcreatedb AND NOT o.rolreplication
              AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.roleid=o.oid)
              AND NOT EXISTS (SELECT 1 FROM pg_catalog.aclexplode(COALESCE(p.proacl,pg_catalog.acldefault('f',p.proowner))) a
                  WHERE a.grantee=0 AND a.privilege_type='EXECUTE')
              AND NOT EXISTS (SELECT 1 FROM reachable r WHERE pg_catalog.has_function_privilege(r.oid,p.oid,'EXECUTE')))
            AS isolated_queue_function_candidates,
        COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('function',p.proname,
            'sha256',pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.pg_get_functiondef(p.oid),'UTF8')),'hex')) ORDER BY p.proname)
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='aqlyra_worker_queue' AND p.prokind='f'),'[]'::pg_catalog.jsonb)
            AS queue_function_fingerprints,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            JOIN pg_catalog.pg_roles o ON o.oid=p.proowner
            WHERE n.nspname='aqlyra_admin_metrics' AND p.proname IN ('overview','rag_coverage')
              AND p.pronargs=0 AND p.prorettype='pg_catalog.jsonb'::pg_catalog.regtype AND p.prosecdef AND p.provolatile='s'
              AND p.proconfig=ARRAY['search_path=pg_catalog, pg_temp']
              AND o.rolname='aqlyra_metrics_owner' AND NOT o.rolcanlogin AND NOT o.rolsuper
              AND NOT o.rolbypassrls AND NOT o.rolcreaterole AND NOT o.rolcreatedb AND NOT o.rolreplication
              AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.roleid=o.oid)
              AND NOT EXISTS (SELECT 1 FROM pg_catalog.aclexplode(COALESCE(p.proacl,pg_catalog.acldefault('f',p.proowner))) a
                  WHERE a.grantee=0 AND a.privilege_type='EXECUTE')
              AND NOT EXISTS (SELECT 1 FROM reachable r WHERE pg_catalog.has_function_privilege(r.oid,p.oid,'EXECUTE')))
            AS isolated_metrics_function_candidates,
        COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('function',p.proname,
            'sha256',pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.pg_get_functiondef(p.oid),'UTF8')),'hex')) ORDER BY p.proname)
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='aqlyra_admin_metrics' AND p.prokind='f'),'[]'::pg_catalog.jsonb)
            AS metrics_function_fingerprints,
        (SELECT pg_catalog.count(*) FROM tables WHERE name IN ('password_reset_codes','refresh_sessions','email_verification_codes') AND rls AND forced)
            AS forced_account_challenge_tables,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_policies WHERE schemaname='public'
            AND tablename IN ('password_reset_codes','refresh_sessions','email_verification_codes'))
            AS total_account_challenge_policies,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_policies WHERE schemaname='public' AND cmd='ALL'
            AND qual=with_check AND (
              (tablename='password_reset_codes' AND policyname='aqlyra_recovery_challenges'
               AND roles=ARRAY['aqlyra_recovery_runtime']::pg_catalog.name[]
               AND pg_catalog.lower(qual)='(session_user = ''aqlyra_recovery_login''::name)')
              OR (tablename='email_verification_codes' AND policyname='aqlyra_enrollment_challenges'
               AND roles=ARRAY['aqlyra_enrollment_runtime']::pg_catalog.name[]
               AND pg_catalog.lower(qual)='(session_user = ''aqlyra_enrollment_login''::name)')
              OR (tablename='refresh_sessions' AND policyname='aqlyra_auth_refresh'
               AND roles=ARRAY['aqlyra_auth_runtime']::pg_catalog.name[]
               AND pg_catalog.lower(qual)='(session_user = ''aqlyra_auth_login''::name)'))
            AND NOT EXISTS (SELECT 1 FROM reachable r WHERE r.rolname=ANY(pg_policies.roles)))
            AS isolated_account_challenge_policies,
        COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
            'table',p.tablename,'policy',p.policyname,
            'sha256',pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.jsonb_build_array(
                p.tablename,p.policyname,p.permissive,p.cmd,p.roles,p.qual,p.with_check)::pg_catalog.text,
                'UTF8')),'hex'))
            ORDER BY p.tablename,p.policyname)
            FROM pg_catalog.pg_policies p WHERE p.schemaname='public'
              AND p.tablename IN ('password_reset_codes','refresh_sessions','email_verification_codes')),
            '[]'::pg_catalog.jsonb) AS account_challenge_policy_fingerprints,
        COALESCE((SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
            'table',name,'policy',policyname,'verifier_dependency',verifier_dependency,
            'sha256',pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.jsonb_build_array(
                name,policyname,permissive,cmd,roles,qual,with_check)::pg_catalog.text,'UTF8')),'hex'))
            ORDER BY name,policyname) FROM policy_inventory),'[]'::pg_catalog.jsonb) AS policy_fingerprints,
        COALESCE((SELECT NOT p.prosecdef AND p.provolatile='s'
            AND r.rolname='aqlyra_identity_owner' AND NOT r.rolcanlogin
            AND NOT r.rolsuper AND NOT r.rolbypassrls AND NOT r.rolcreaterole
            AND NOT r.rolcreatedb AND NOT r.rolreplication
            AND p.proconfig=ARRAY['search_path=pg_catalog, auth, pg_temp']
            AND NOT EXISTS (SELECT 1 FROM reachable x WHERE x.oid=p.proowner)
            AND NOT EXISTS (SELECT 1 FROM pg_catalog.aclexplode(COALESCE(p.proacl,pg_catalog.acldefault('f',p.proowner))) a
                WHERE a.grantee=0 AND a.privilege_type='EXECUTE')
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_roles r ON r.oid=p.proowner
            WHERE p.oid=(SELECT oid FROM verifier)),false)
            AS verifier_privilege_shape_ok,
        (SELECT pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.pg_get_functiondef(p.oid),'UTF8')),'hex')
            FROM pg_catalog.pg_proc p WHERE p.oid=(SELECT oid FROM verifier))
            AS verifier_definition_sha256,
        (SELECT pg_catalog.count(*) FROM pg_catalog.pg_policies p JOIN scoped s ON p.tablename=s.name
            WHERE p.schemaname='public') AS total_private_policies,
        (SELECT pg_catalog.count(*) FROM scoped s WHERE EXISTS (
            SELECT 1 FROM pg_catalog.pg_policies p WHERE p.schemaname='public' AND p.tablename=s.name
                AND p.qual IS NOT NULL AND p.with_check IS NOT NULL
                AND p.cmd='ALL' AND NOT ('public'::pg_catalog.name = ANY(p.roles))
                AND EXISTS (SELECT 1 FROM reachable r WHERE r.rolname=ANY(p.roles))
        )) AS private_tables_with_policy
)
SELECT result.*,
    (server_major >= 16 AND unswitched_login AND login_capable
     AND expected_private_tables=rls_private_tables
     AND expected_private_tables=forced_private_tables
     AND expected_private_tables=private_tables_with_policy
     AND expected_private_tables+isolated_auth_policy_candidates+isolated_recovery_policy_candidates+isolated_enrollment_policy_candidates+isolated_google_policy_candidates+isolated_metrics_policy_candidates+isolated_queue_policy_candidates+isolated_quota_policy_candidates=total_private_policies
     AND expected_private_tables=readable_private_tables
     AND unclassified_tables=0 AND sensitive_tables_present=4
     AND privileged_reachable_roles=0 AND reachable_owned_tables=0
     AND revision_read_granted AND accessible_sensitive_tables=0 AND unsafe_private_table_grants=0
    ) AS catalog_prerequisites_met,
    (server_major >= 16 AND unswitched_login AND login_capable
     AND expected_api_login_name AND login_noinherit AND explicit_tenant_role_available
     AND expected_service_roles=22 AND safe_service_roles=expected_service_roles
     AND neon_jwt_function_surface_present
     AND exact_service_memberships=9 AND unexpected_service_memberships=0
     AND pg_catalog.jsonb_array_length(service_membership_inventory)=9
     AND pg_catalog.jsonb_array_length(service_role_fingerprints)=22
     AND pg_catalog.jsonb_array_length(account_challenge_policy_fingerprints)=3
     AND unexpected_reachable_roles=0 AND direct_login_public_data_grants=0
     AND unexpected_user_read_columns=0 AND unexpected_user_write_columns=0
     AND same_document_parent_fk_validated AND same_document_unit_fk_validated
     AND jwt_installer_candidates=1 AND jwt_installer_sha256 IS NOT NULL
     AND isolated_auth_policy_candidates=1 AND isolated_recovery_policy_candidates=1
     AND isolated_enrollment_policy_candidates=3 AND isolated_google_policy_candidates=3
     AND isolated_metrics_policy_candidates=7 AND isolated_metrics_function_candidates=2
     AND pg_catalog.jsonb_array_length(metrics_function_fingerprints)=2
     AND isolated_queue_policy_candidates=1 AND isolated_queue_function_candidates=2
     AND pg_catalog.jsonb_array_length(queue_function_fingerprints)=2
     AND isolated_quota_policy_candidates=1 AND isolated_quota_function_candidates=1
     AND pg_catalog.jsonb_array_length(quota_function_fingerprints)=1
     AND forced_account_challenge_tables=3 AND total_account_challenge_policies=3
     AND isolated_account_challenge_policies=3
     AND signed_policy_candidates=expected_private_tables
     AND expected_private_tables=rls_private_tables
     AND expected_private_tables=forced_private_tables
     AND expected_private_tables=private_tables_with_policy
     AND expected_private_tables+isolated_auth_policy_candidates+isolated_recovery_policy_candidates+isolated_enrollment_policy_candidates+isolated_google_policy_candidates+isolated_metrics_policy_candidates+isolated_queue_policy_candidates+isolated_quota_policy_candidates=total_private_policies
     AND expected_private_tables=readable_private_tables
     AND unclassified_tables=0 AND sensitive_tables_present=4
     AND privileged_reachable_roles=0 AND reachable_owned_tables=0
     AND revision_read_granted AND accessible_sensitive_tables=0 AND unsafe_private_table_grants=0
     AND readable_user_secret_columns=0 AND writable_user_security_columns=0
     AND restricted_service_secret_read_roles=0
     AND auth_google_subject_read_roles=0
     AND writable_metering_tables=0
     AND verifier_privilege_shape_ok AND reachable_database_create_roles=0
     AND writable_user_schemas=0 AND reachable_owned_schemas=0
     AND reachable_owned_relations=0 AND reachable_owned_routines=0
     AND reachable_unreviewed_views=0 AND reachable_unreviewed_definers=0
     AND reachable_nonpublic_data_tables=0 AND reachable_separated_roles=0
    ) AS trusted_catalog_shape_met,
    -- Candidate shape and hashes are not a semantic proof. No reviewed
    -- exact-definition manifest or actual deployed API-login evidence yet.
    false AS reviewed_definition_match_proven,
    false AS production_approved
FROM result
