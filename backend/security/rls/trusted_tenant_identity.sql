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
