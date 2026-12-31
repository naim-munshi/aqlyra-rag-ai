-- Disposable staging only. Apply AFTER trusted_tenant_identity.sql in the same
-- provisioning transaction, using psycopg.sql.Literal on the canonical public
-- Ed25519 JWK produced by neon_jwk_startup_options. Never supply a private seed.
-- Requires pre-existing locked functions. Do not install on legacy HMAC schemas.
-- Review catalog fingerprints and key rotation separately before any rollout.
DO $check$
BEGIN
    IF (SELECT count(*) FROM pg_catalog.pg_proc p
        JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'aqlyra_identity'
          AND p.oid IN ('aqlyra_identity.current_tenant()'::regprocedure,
                        'aqlyra_identity.install_jwt(text)'::regprocedure)
          AND p.proowner = 'aqlyra_identity_owner'::regrole
          AND NOT p.prosecdef) <> 2 THEN
        RAISE EXCEPTION 'Unexpected staging identity functions';
    END IF;
END;
$check$;

CREATE OR REPLACE FUNCTION aqlyra_identity.current_tenant()
RETURNS text LANGUAGE sql STABLE SECURITY INVOKER
SET search_path = pg_catalog, auth, pg_temp AS $tenant$
    SELECT CASE WHEN current_setting('pg_session_jwt.jwk',true) = {jwk}
           THEN auth.user_id() ELSE NULL END
$tenant$;
CREATE OR REPLACE FUNCTION aqlyra_identity.install_jwt(token text)
RETURNS text LANGUAGE plpgsql VOLATILE SECURITY INVOKER
SET search_path = pg_catalog, auth, pg_temp AS $install$
DECLARE verified text;
BEGIN
    IF session_user <> 'aqlyra_api_login' OR current_user <> 'aqlyra_tenant_runtime'
       OR current_setting('pg_session_jwt.jwk',true) IS DISTINCT FROM {jwk}
    THEN RETURN NULL; END IF;
    PERFORM auth.jwt_session_init(token);
    verified := auth.user_id();
    RESET pg_session_jwt.jwt;
    PERFORM set_config('pg_session_jwt.jwt', token, true);
    IF verified IS NULL OR aqlyra_identity.current_tenant() IS DISTINCT FROM verified
    THEN RAISE EXCEPTION 'identity mismatch' USING ERRCODE='28000'; END IF;
    RETURN verified;
END;
$install$;
