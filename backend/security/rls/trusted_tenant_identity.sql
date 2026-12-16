-- DISPOSABLE ACCEPTANCE ONLY. Not an Alembic migration or production rollout.
-- Requires the existing staged tenant policies/role in the same test database.
-- Do not execute against live Neon. No passwords or key material in this file.
CREATE ROLE aqlyra_identity_verifier NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE aqlyra_api_login LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE aqlyra_auth_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE aqlyra_admin_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE aqlyra_worker_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
-- Service logins are isolated. Admin/worker remain grantless until their
-- paths are reviewed. NOINHERIT and explicit SET prevent implicit shared authority.
CREATE ROLE aqlyra_auth_login LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE aqlyra_admin_login LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE aqlyra_worker_login LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE aqlyra_migration_owner NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE aqlyra_migration_login LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT aqlyra_auth_runtime TO aqlyra_auth_login WITH INHERIT FALSE, SET TRUE;
GRANT aqlyra_admin_runtime TO aqlyra_admin_login WITH INHERIT FALSE, SET TRUE;
GRANT aqlyra_worker_runtime TO aqlyra_worker_login WITH INHERIT FALSE, SET TRUE;
GRANT aqlyra_migration_owner TO aqlyra_migration_login WITH INHERIT FALSE, SET TRUE;
GRANT aqlyra_tenant_runtime TO aqlyra_api_login WITH INHERIT FALSE, SET TRUE;
-- Narrow staging auth lifecycle: login, refresh rotation, logout only.
-- Auth must read credentials for verification, but cannot change password,
-- email, active state, or delete/create users. No document/metering grants.
GRANT USAGE ON SCHEMA public TO aqlyra_auth_runtime;
GRANT SELECT ON public.users TO aqlyra_auth_runtime;
GRANT UPDATE (auth_epoch, updated_at) ON public.users TO aqlyra_auth_runtime;
GRANT SELECT, INSERT ON public.refresh_sessions TO aqlyra_auth_runtime;
GRANT UPDATE (consumed_at, revoked_at) ON public.refresh_sessions TO aqlyra_auth_runtime;
CREATE POLICY aqlyra_auth_lifecycle ON public.users FOR ALL TO aqlyra_auth_runtime
    USING (session_user = 'aqlyra_auth_login'::name)
    WITH CHECK (session_user = 'aqlyra_auth_login'::name);
-- Recovery uses an independent login and does not read existing password
-- hashes, Google identities, refresh families, or document data.
CREATE ROLE aqlyra_recovery_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE aqlyra_recovery_login LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT aqlyra_recovery_runtime TO aqlyra_recovery_login WITH INHERIT FALSE, SET TRUE;
GRANT USAGE ON SCHEMA public TO aqlyra_recovery_runtime;
GRANT SELECT (id,email,is_active,email_verified_at,auth_epoch) ON public.users TO aqlyra_recovery_runtime;
GRANT UPDATE (hashed_password,auth_epoch,updated_at) ON public.users TO aqlyra_recovery_runtime;
GRANT SELECT, INSERT, DELETE ON public.password_reset_codes TO aqlyra_recovery_runtime;
GRANT UPDATE (code_digest,failed_attempts,expires_at,created_at) ON public.password_reset_codes TO aqlyra_recovery_runtime;
CREATE POLICY aqlyra_recovery_lifecycle ON public.users FOR ALL TO aqlyra_recovery_runtime
    USING (session_user = 'aqlyra_recovery_login'::name)
    WITH CHECK (session_user = 'aqlyra_recovery_login'::name);
CREATE POLICY aqlyra_recovery_challenges ON public.password_reset_codes FOR ALL TO aqlyra_recovery_runtime
    USING (session_user = 'aqlyra_recovery_login'::name)
    WITH CHECK (session_user = 'aqlyra_recovery_login'::name);
ALTER TABLE public.password_reset_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.password_reset_codes FORCE ROW LEVEL SECURITY;
CREATE POLICY aqlyra_auth_refresh ON public.refresh_sessions FOR ALL TO aqlyra_auth_runtime
    USING (session_user = 'aqlyra_auth_login'::name)
    WITH CHECK (session_user = 'aqlyra_auth_login'::name);
ALTER TABLE public.refresh_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.refresh_sessions FORCE ROW LEVEL SECURITY;
-- Separate enrollment credential. Verified accounts are immutable to this
-- role; it cannot DELETE a user or access refresh/recovery/document data.
CREATE ROLE aqlyra_enrollment_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE aqlyra_enrollment_login LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT aqlyra_enrollment_runtime TO aqlyra_enrollment_login WITH INHERIT FALSE, SET TRUE;
GRANT USAGE ON SCHEMA public TO aqlyra_enrollment_runtime;
-- Existing ORM account lookup/password proof needs the full user projection.
-- A separate read-restricted credential interface is a future hardening gate.
GRANT SELECT ON public.users TO aqlyra_enrollment_runtime;
GRANT INSERT (id,email,username,hashed_password,email_verified_at,google_subject,auth_epoch,is_active,created_at,updated_at)
    ON public.users TO aqlyra_enrollment_runtime;
GRANT UPDATE (username,hashed_password,email_verified_at,auth_epoch,updated_at)
    ON public.users TO aqlyra_enrollment_runtime;
CREATE POLICY aqlyra_enrollment_read ON public.users FOR SELECT TO aqlyra_enrollment_runtime
    USING (session_user = 'aqlyra_enrollment_login'::name);
CREATE POLICY aqlyra_enrollment_insert ON public.users FOR INSERT TO aqlyra_enrollment_runtime
    WITH CHECK (session_user = 'aqlyra_enrollment_login'::name AND email_verified_at IS NULL
                AND google_subject IS NULL AND is_active AND auth_epoch=0);
CREATE POLICY aqlyra_enrollment_update ON public.users FOR UPDATE TO aqlyra_enrollment_runtime
    USING (session_user = 'aqlyra_enrollment_login'::name AND email_verified_at IS NULL
           AND google_subject IS NULL AND is_active)
    WITH CHECK (session_user = 'aqlyra_enrollment_login'::name AND google_subject IS NULL AND is_active);
GRANT SELECT, INSERT, DELETE ON public.email_verification_codes TO aqlyra_enrollment_runtime;
GRANT UPDATE (failed_attempts,consumed_at) ON public.email_verification_codes TO aqlyra_enrollment_runtime;
CREATE POLICY aqlyra_enrollment_challenges ON public.email_verification_codes FOR ALL TO aqlyra_enrollment_runtime
    USING (session_user = 'aqlyra_enrollment_login'::name)
    WITH CHECK (session_user = 'aqlyra_enrollment_login'::name);
ALTER TABLE public.email_verification_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.email_verification_codes FORCE ROW LEVEL SECURITY;
-- Google account lifecycle, independent of password auth and enrollment.
-- No existing password reads; only pending accounts may be claimed.
CREATE ROLE aqlyra_google_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE aqlyra_google_login LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT aqlyra_google_runtime TO aqlyra_google_login WITH INHERIT FALSE, SET TRUE;
GRANT USAGE ON SCHEMA public TO aqlyra_google_runtime;
GRANT SELECT (id,email,username,email_verified_at,google_subject,auth_epoch,is_active,created_at,updated_at)
    ON public.users TO aqlyra_google_runtime;
GRANT INSERT (id,email,username,hashed_password,email_verified_at,google_subject,auth_epoch,is_active,created_at,updated_at)
    ON public.users TO aqlyra_google_runtime;
GRANT UPDATE (username,hashed_password,email_verified_at,google_subject,auth_epoch,updated_at)
    ON public.users TO aqlyra_google_runtime;
CREATE POLICY aqlyra_google_read ON public.users FOR SELECT TO aqlyra_google_runtime
    USING (session_user = 'aqlyra_google_login'::name);
CREATE POLICY aqlyra_google_insert ON public.users FOR INSERT TO aqlyra_google_runtime
    WITH CHECK (session_user = 'aqlyra_google_login'::name AND email_verified_at IS NOT NULL
                AND google_subject IS NOT NULL AND is_active AND auth_epoch=0);
CREATE POLICY aqlyra_google_update ON public.users FOR UPDATE TO aqlyra_google_runtime
    USING (session_user = 'aqlyra_google_login'::name AND email_verified_at IS NULL
           AND google_subject IS NULL AND is_active)
    WITH CHECK (session_user = 'aqlyra_google_login'::name AND email_verified_at IS NOT NULL
                AND google_subject IS NOT NULL AND is_active);
-- Auth secrets and security-state writes are not available to the tenant role.
REVOKE SELECT, UPDATE ON public.users FROM aqlyra_tenant_runtime;
GRANT SELECT (id, email, username, email_verified_at, auth_epoch, is_active, created_at, updated_at) ON public.users TO aqlyra_tenant_runtime;
GRANT UPDATE (username, updated_at) ON public.users TO aqlyra_tenant_runtime;
-- Metering is service-owned; a tenant must not edit its own budget accounting.
REVOKE INSERT, UPDATE, DELETE ON public.agent_daily_usage FROM aqlyra_tenant_runtime;
-- Disposable relationship integrity: a parent chunk must belong to the same
-- document. A simple foreign key checks existence, not ownership. Preserve
-- parent-only SET NULL semantics and validate existing rows; no recursive RLS.
ALTER TABLE public.document_chunks
    ADD CONSTRAINT uq_document_chunks_document_id_id UNIQUE (document_id,id);
ALTER TABLE public.document_chunks
    ADD CONSTRAINT fk_document_chunks_same_document_parent
    FOREIGN KEY (document_id,parent_chunk_id)
    REFERENCES public.document_chunks(document_id,id)
    ON DELETE SET NULL (parent_chunk_id);
-- Validate the chunk-to-unit relationship before replacing the redundant
-- signed policy lookup. The existing single-column CASCADE FK is retained.
ALTER TABLE public.document_units
    ADD CONSTRAINT uq_document_units_document_id_id UNIQUE (document_id,id);
ALTER TABLE public.document_chunks
    ADD CONSTRAINT fk_document_chunks_same_document_unit
    FOREIGN KEY (document_id,document_unit_id)
    REFERENCES public.document_units(document_id,id) ON DELETE CASCADE;
CREATE SCHEMA aqlyra_identity AUTHORIZATION aqlyra_identity_verifier;
CREATE SCHEMA aqlyra_identity_crypto;
CREATE EXTENSION pgcrypto WITH SCHEMA aqlyra_identity_crypto;
REVOKE ALL ON SCHEMA aqlyra_identity, aqlyra_identity_crypto FROM PUBLIC;
GRANT USAGE ON SCHEMA aqlyra_identity TO aqlyra_tenant_runtime;
GRANT USAGE ON SCHEMA aqlyra_identity_crypto TO aqlyra_identity_verifier;
CREATE TABLE aqlyra_identity.signing_key (
    singleton boolean PRIMARY KEY CHECK (singleton),
    secret bytea NOT NULL CHECK (octet_length(secret) >= 32)
);
ALTER TABLE aqlyra_identity.signing_key OWNER TO aqlyra_identity_verifier;
REVOKE ALL ON aqlyra_identity.signing_key FROM PUBLIC, aqlyra_tenant_runtime, aqlyra_api_login;

CREATE FUNCTION aqlyra_identity.current_tenant()
RETURNS text
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, aqlyra_identity, pg_temp
AS $identity$
DECLARE
    assertion text;
    payload text;
    signature text;
    fields text[];
    secret_key bytea;
    now_epoch bigint;
    expiry bigint;
    expected_signature bytea;
BEGIN
    -- SECURITY DEFINER changes current_user, not the authenticated session_user.
    IF session_user <> 'aqlyra_api_login' THEN RETURN NULL; END IF;
    assertion := current_setting('aqlyra.tenant_assertion', true);
    IF assertion IS NULL OR length(assertion) > 512 THEN RETURN NULL; END IF;
    IF assertion !~ '^[^;]+[.][0-9a-f]{64}$' THEN RETURN NULL; END IF;
    payload := split_part(assertion, '.', 1);
    signature := split_part(assertion, '.', 2);
    IF assertion <> payload || '.' || signature THEN RETURN NULL; END IF;
    fields := string_to_array(payload, '|');
    IF cardinality(fields) <> 7 OR fields[1] <> 'v1'
        OR fields[2] <> 'aqlyra-tenant-runtime'
        OR fields[3] !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        OR fields[4] <> session_user::text
        OR fields[5] IS DISTINCT FROM pg_current_xact_id_if_assigned()::text
        OR fields[6] <> pg_backend_pid()::text
        OR fields[7] !~ '^[0-9]{1,10}$'
    THEN RETURN NULL; END IF;
    now_epoch := floor(extract(epoch FROM statement_timestamp()))::bigint;
    expiry := fields[7]::bigint;
    IF expiry <= now_epoch OR expiry > now_epoch + 120 THEN RETURN NULL; END IF;
    SELECT secret INTO secret_key FROM aqlyra_identity.signing_key WHERE singleton;
    IF secret_key IS NULL THEN RETURN NULL; END IF;
    expected_signature := aqlyra_identity_crypto.hmac(
        convert_to(payload, 'UTF8'), secret_key, 'sha256'
    );
    -- Compare keyed hashes of the supplied and expected MAC rather than
    -- exposing a direct prefix-comparison oracle on the original MAC.
    IF aqlyra_identity_crypto.hmac(decode(signature, 'hex'), secret_key, 'sha256')
        <> aqlyra_identity_crypto.hmac(expected_signature, secret_key, 'sha256')
    THEN RETURN NULL; END IF;
    RETURN fields[3];
END;
$identity$;
ALTER FUNCTION aqlyra_identity.current_tenant() OWNER TO aqlyra_identity_verifier;
REVOKE ALL ON FUNCTION aqlyra_identity.current_tenant() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION aqlyra_identity.current_tenant() TO aqlyra_tenant_runtime;

-- No additional authority: invoker, no key access, no role switch, no
-- persistent settings. VOLATILE ensures separate internal statement snapshots.
CREATE FUNCTION aqlyra_identity.install_assertion(assertion text)
RETURNS text
LANGUAGE plpgsql VOLATILE SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $install$
BEGIN
    IF session_user <> 'aqlyra_api_login' OR current_user <> 'aqlyra_tenant_runtime'
    THEN RETURN NULL; END IF;
    PERFORM pg_catalog.set_config('aqlyra.tenant_assertion', assertion, true);
    RETURN aqlyra_identity.current_tenant();
END;
$install$;
ALTER FUNCTION aqlyra_identity.install_assertion(text) OWNER TO aqlyra_identity_verifier;
REVOKE ALL ON FUNCTION aqlyra_identity.install_assertion(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION aqlyra_identity.install_assertion(text) TO aqlyra_tenant_runtime;

-- Aggregate-only admin interface. No login may assume the function owner.
CREATE ROLE aqlyra_metrics_owner NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE SCHEMA aqlyra_admin_metrics AUTHORIZATION aqlyra_metrics_owner;
REVOKE ALL ON SCHEMA aqlyra_admin_metrics FROM PUBLIC;
GRANT USAGE ON SCHEMA aqlyra_admin_metrics TO aqlyra_admin_runtime;
GRANT USAGE ON SCHEMA public TO aqlyra_metrics_owner;
GRANT SELECT (is_active,email_verified_at,created_at) ON public.users TO aqlyra_metrics_owner;
CREATE POLICY aqlyra_metrics_read ON public.users FOR SELECT TO aqlyra_metrics_owner
    USING (session_user = 'aqlyra_admin_login'::name);
GRANT SELECT (id,status,original_filename) ON public.documents TO aqlyra_metrics_owner;
CREATE POLICY aqlyra_metrics_read ON public.documents FOR SELECT TO aqlyra_metrics_owner
    USING (session_user = 'aqlyra_admin_login'::name);
GRANT SELECT (id,user_id) ON public.conversations TO aqlyra_metrics_owner;
CREATE POLICY aqlyra_metrics_read ON public.conversations FOR SELECT TO aqlyra_metrics_owner
    USING (session_user = 'aqlyra_admin_login'::name);
GRANT SELECT (id,conversation_id,role,created_at) ON public.messages TO aqlyra_metrics_owner;
CREATE POLICY aqlyra_metrics_read ON public.messages FOR SELECT TO aqlyra_metrics_owner
    USING (session_user = 'aqlyra_admin_login'::name);
GRANT SELECT (status,claimed_at,stage_deleted_at,expires_at) ON public.cloud_upload_intents TO aqlyra_metrics_owner;
CREATE POLICY aqlyra_metrics_read ON public.cloud_upload_intents FOR SELECT TO aqlyra_metrics_owner
    USING (session_user = 'aqlyra_admin_login'::name);
GRANT SELECT (id,document_id,content_hash) ON public.document_chunks TO aqlyra_metrics_owner;
CREATE POLICY aqlyra_metrics_read ON public.document_chunks FOR SELECT TO aqlyra_metrics_owner
    USING (session_user = 'aqlyra_admin_login'::name);
GRANT SELECT (id,chunk_id,provider_name,model_name,dimension,content_hash) ON public.embedding_records TO aqlyra_metrics_owner;
CREATE POLICY aqlyra_metrics_read ON public.embedding_records FOR SELECT TO aqlyra_metrics_owner
    USING (session_user = 'aqlyra_admin_login'::name);
CREATE FUNCTION aqlyra_admin_metrics.overview() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $metrics$
WITH clock AS (
    SELECT statement_timestamp() AT TIME ZONE 'UTC' AS now_utc
), days AS (
    SELECT (now_utc::date - n) AS day FROM clock CROSS JOIN generate_series(0,6) AS n
), signups AS (
    SELECT created_at::date AS day,count(*) AS count FROM public.users
    WHERE created_at >= (SELECT now_utc::date-6 FROM clock) GROUP BY 1
), activity AS (
    SELECT m.created_at,c.user_id,m.id FROM public.messages m
    JOIN public.conversations c ON c.id=m.conversation_id
    WHERE m.role='user' AND m.created_at >= (SELECT now_utc-interval '7 days' FROM clock)
), daily AS (
    SELECT created_at::date AS day,count(DISTINCT user_id) AS users,count(id) AS messages
    FROM activity GROUP BY 1
)
SELECT jsonb_build_object(
    'users',jsonb_build_object(
        'registered_total',(SELECT count(*) FROM public.users),
        'active_accounts',(SELECT count(*) FROM public.users WHERE is_active),
        'verified_accounts',(SELECT count(*) FROM public.users WHERE email_verified_at IS NOT NULL),
        'documents_total',(SELECT count(*) FROM public.documents),
        'conversations_total',(SELECT count(*) FROM public.conversations),
        'signups_last_7_days',(SELECT jsonb_agg(jsonb_build_object('date',d.day,'count',coalesce(s.count,0)) ORDER BY d.day)
            FROM days d LEFT JOIN signups s USING(day))),
    'chat_activity',jsonb_build_object(
        'active_users_last_24h',(SELECT count(DISTINCT user_id) FROM activity WHERE created_at >= (SELECT now_utc-interval '24 hours' FROM clock)),
        'active_users_last_7d',(SELECT count(DISTINCT user_id) FROM activity),
        'user_messages_last_24h',(SELECT count(id) FROM activity WHERE created_at >= (SELECT now_utc-interval '24 hours' FROM clock)),
        'user_messages_last_7d',(SELECT count(id) FROM activity),
        'daily_last_7_utc_days',(SELECT jsonb_agg(jsonb_build_object('date',d.day,'users',coalesce(a.users,0),'messages',coalesce(a.messages,0)) ORDER BY d.day)
            FROM days d LEFT JOIN daily a USING(day)),
        'scope','persisted_authenticated_user_messages'),
    'cloud_storage',jsonb_build_object(
        'claimed',(SELECT count(*) FROM public.cloud_upload_intents WHERE status='claimed'),
        'stale_claimed',(SELECT count(*) FROM public.cloud_upload_intents WHERE status='claimed' AND claimed_at < (SELECT now_utc-interval '5 minutes' FROM clock)),
        'cleanup_candidates',(SELECT count(*) FROM public.cloud_upload_intents WHERE status IN ('completed','issued') AND stage_deleted_at IS NULL AND expires_at < (SELECT now_utc-interval '24 hours' FROM clock)),
        'failed_intents',(SELECT count(*) FROM public.cloud_upload_intents WHERE status='failed'),
        'scope','database_aggregate'))
$metrics$;
CREATE FUNCTION aqlyra_admin_metrics.rag_coverage() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $metrics$
WITH eligible AS (
    SELECT id FROM public.documents WHERE status='ready'
    AND original_filename <> 'Aqlyra_RAG_Expected_Answers_DO_NOT_UPLOAD.md'
), counts AS (
    SELECT count(*) AS total,count(*) FILTER (WHERE EXISTS (
        SELECT 1 FROM public.embedding_records e
        WHERE e.chunk_id=c.id AND e.provider_name='remote_onnx'
        AND e.model_name='bekko-static-multilingual-int8-mrl384-v1'
        AND e.dimension=384 AND e.content_hash=c.content_hash)) AS indexed
    FROM public.document_chunks c JOIN eligible d ON d.id=c.document_id
)
SELECT jsonb_build_object('semantic_index',jsonb_build_object(
    'ready_documents',(SELECT count(*) FROM eligible),'eligible_chunks',total,
    'indexed_chunks',indexed,'missing_or_stale_chunks',total-indexed,
    'coverage_percent',round(indexed*100.0/nullif(total,0),2),
    'provider','remote_onnx','model','bekko-static-multilingual-int8-mrl384-v1',
    'dimension',384,'scope','ready_nonquarantined_chunks_all_roles_aggregate'))
FROM counts
$metrics$;
ALTER FUNCTION aqlyra_admin_metrics.overview() OWNER TO aqlyra_metrics_owner;
ALTER FUNCTION aqlyra_admin_metrics.rag_coverage() OWNER TO aqlyra_metrics_owner;
REVOKE ALL ON FUNCTION aqlyra_admin_metrics.overview(), aqlyra_admin_metrics.rag_coverage() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION aqlyra_admin_metrics.overview(), aqlyra_admin_metrics.rag_coverage() TO aqlyra_admin_runtime;

-- Bounded queue operations. No worker login raw content or tenant role.
CREATE ROLE aqlyra_queue_owner NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE SCHEMA aqlyra_worker_queue AUTHORIZATION aqlyra_queue_owner;
REVOKE ALL ON SCHEMA aqlyra_worker_queue FROM PUBLIC;
GRANT USAGE ON SCHEMA aqlyra_worker_queue TO aqlyra_worker_runtime;
GRANT USAGE ON SCHEMA public TO aqlyra_queue_owner;
GRANT SELECT (id,user_id,status,file_extension,storage_path,created_at,updated_at)
    ON public.documents TO aqlyra_queue_owner;
GRANT UPDATE (status,error_message,updated_at) ON public.documents TO aqlyra_queue_owner;
CREATE POLICY aqlyra_queue_claim ON public.documents FOR ALL TO aqlyra_queue_owner
    USING (session_user = 'aqlyra_worker_login'::name)
    WITH CHECK (session_user = 'aqlyra_worker_login'::name);
CREATE FUNCTION aqlyra_worker_queue.claim_next()
RETURNS TABLE(document_id varchar,owner_id varchar,claimed_at timestamp without time zone)
LANGUAGE sql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $queue$
WITH candidate AS (
    SELECT id FROM public.documents
    WHERE status='queued' AND left(storage_path,8)='cloud://'
      AND file_extension IN ('.pdf','.docx','.xlsx','.pptx','.txt','.md','.csv','.png','.jpg','.jpeg','.webp')
    ORDER BY created_at,id LIMIT 1 FOR UPDATE SKIP LOCKED
)
UPDATE public.documents d SET status='processing',error_message=NULL,
    updated_at=clock_timestamp() AT TIME ZONE 'UTC'
FROM candidate c WHERE d.id=c.id
RETURNING d.id,d.user_id,d.updated_at
$queue$;
CREATE FUNCTION aqlyra_worker_queue.reclaim_stale() RETURNS bigint
LANGUAGE sql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $queue$
WITH candidates AS (
    SELECT id FROM public.documents
    WHERE status='processing' AND left(storage_path,8)='cloud://'
      AND updated_at < (statement_timestamp() AT TIME ZONE 'UTC')-interval '30 minutes'
      AND file_extension IN ('.pdf','.docx','.xlsx','.pptx','.txt','.md','.csv','.png','.jpg','.jpeg','.webp')
    ORDER BY updated_at,id LIMIT 25 FOR UPDATE SKIP LOCKED
), changed AS (
    UPDATE public.documents d SET status='queued',updated_at=clock_timestamp() AT TIME ZONE 'UTC'
    FROM candidates c WHERE d.id=c.id RETURNING d.id
)
SELECT count(*) FROM changed
$queue$;
ALTER FUNCTION aqlyra_worker_queue.claim_next() OWNER TO aqlyra_queue_owner;
ALTER FUNCTION aqlyra_worker_queue.reclaim_stale() OWNER TO aqlyra_queue_owner;
REVOKE ALL ON FUNCTION aqlyra_worker_queue.claim_next(), aqlyra_worker_queue.reclaim_stale() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION aqlyra_worker_queue.claim_next(), aqlyra_worker_queue.reclaim_stale() TO aqlyra_worker_runtime;

-- Dedicated append-only settlement interface. The credential may increment
-- accounting, never debit negative values, read customer content or erase usage.
CREATE ROLE aqlyra_quota_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE aqlyra_quota_login LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE aqlyra_quota_owner NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT aqlyra_quota_runtime TO aqlyra_quota_login WITH INHERIT FALSE, SET TRUE;
CREATE SCHEMA aqlyra_quota AUTHORIZATION aqlyra_quota_owner;
REVOKE ALL ON SCHEMA aqlyra_quota FROM PUBLIC;
GRANT USAGE ON SCHEMA aqlyra_quota TO aqlyra_quota_runtime;
GRANT USAGE ON SCHEMA public TO aqlyra_quota_owner;
CREATE TABLE aqlyra_quota.usage_events (
    run_id uuid PRIMARY KEY,
    user_id varchar NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    usage_date date NOT NULL,
    input_tokens integer NOT NULL CHECK (input_tokens BETWEEN 0 AND 1000000),
    output_tokens integer NOT NULL CHECK (output_tokens BETWEEN 0 AND 1000000),
    cost_usd numeric(16,8) NOT NULL CHECK (cost_usd BETWEEN 0 AND 10000)
);
ALTER TABLE aqlyra_quota.usage_events OWNER TO aqlyra_quota_owner;
REVOKE ALL ON aqlyra_quota.usage_events FROM PUBLIC, aqlyra_quota_runtime, aqlyra_quota_login;
-- ON CONFLICT reads excluded.updated_at; grant only that additional column
-- to the non-login function owner, never to the quota caller or tenant.
GRANT SELECT (user_id,usage_date,request_count,input_tokens,output_tokens,cost_usd,updated_at)
    ON public.agent_daily_usage TO aqlyra_quota_owner;
GRANT INSERT (id,user_id,usage_date,request_count,input_tokens,output_tokens,cost_usd,updated_at)
    ON public.agent_daily_usage TO aqlyra_quota_owner;
GRANT UPDATE (request_count,input_tokens,output_tokens,cost_usd,updated_at)
    ON public.agent_daily_usage TO aqlyra_quota_owner;
CREATE POLICY aqlyra_quota_record ON public.agent_daily_usage FOR ALL TO aqlyra_quota_owner
    USING (session_user = 'aqlyra_quota_login'::name)
    WITH CHECK (session_user = 'aqlyra_quota_login'::name);
CREATE FUNCTION aqlyra_quota.record_usage(
    event_id uuid, owner_id uuid, day date, in_tokens integer, out_tokens integer, cost numeric
) RETURNS boolean
LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $quota$
DECLARE
    today date := (statement_timestamp() AT TIME ZONE 'UTC')::date;
    previous aqlyra_quota.usage_events;
BEGIN
    IF session_user <> 'aqlyra_quota_login' OR event_id IS NULL OR owner_id IS NULL
        OR day IS NULL OR day NOT BETWEEN today-1 AND today
        OR in_tokens IS NULL OR in_tokens NOT BETWEEN 0 AND 1000000
        OR out_tokens IS NULL OR out_tokens NOT BETWEEN 0 AND 1000000
        OR cost IS NULL OR cost NOT BETWEEN 0 AND 10000 OR cost <> round(cost,8)
    THEN RAISE EXCEPTION 'Invalid usage event' USING ERRCODE='22023'; END IF;
    INSERT INTO aqlyra_quota.usage_events(run_id,user_id,usage_date,input_tokens,output_tokens,cost_usd)
    VALUES(event_id,owner_id::text,day,in_tokens,out_tokens,cost)
    ON CONFLICT (run_id) DO NOTHING;
    IF NOT FOUND THEN
        SELECT * INTO STRICT previous FROM aqlyra_quota.usage_events WHERE run_id=event_id;
        IF previous.user_id <> owner_id::text OR previous.usage_date <> day
            OR previous.input_tokens <> in_tokens OR previous.output_tokens <> out_tokens
            OR previous.cost_usd <> cost
        THEN RAISE EXCEPTION 'Conflicting usage event' USING ERRCODE='22023'; END IF;
        RETURN false;
    END IF;
    INSERT INTO public.agent_daily_usage(id,user_id,usage_date,request_count,input_tokens,output_tokens,cost_usd,updated_at)
    VALUES(event_id::text,owner_id::text,day,1,in_tokens,out_tokens,cost,clock_timestamp() AT TIME ZONE 'UTC')
    ON CONFLICT ON CONSTRAINT uq_agent_daily_usage_user_date DO UPDATE SET
        request_count=agent_daily_usage.request_count+1,
        input_tokens=agent_daily_usage.input_tokens+excluded.input_tokens,
        output_tokens=agent_daily_usage.output_tokens+excluded.output_tokens,
        cost_usd=agent_daily_usage.cost_usd+excluded.cost_usd,
        updated_at=excluded.updated_at;
    RETURN true;
END;
$quota$;
ALTER FUNCTION aqlyra_quota.record_usage(uuid,uuid,date,integer,integer,numeric) OWNER TO aqlyra_quota_owner;
REVOKE ALL ON FUNCTION aqlyra_quota.record_usage(uuid,uuid,date,integer,integer,numeric) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION aqlyra_quota.record_usage(uuid,uuid,date,integer,integer,numeric) TO aqlyra_quota_runtime;
