-- STAGING ONLY: direct physical connection ticket protocol candidate.
-- The original signed v1 verifier, policies and release threshold remain unchanged.
-- Install only after trusted_tenant_identity.sql on a disposable fixture.
CREATE SCHEMA aqlyra_ticket AUTHORIZATION aqlyra_identity_verifier;
REVOKE ALL ON SCHEMA aqlyra_ticket FROM PUBLIC;
GRANT USAGE ON SCHEMA aqlyra_ticket TO aqlyra_api_login, aqlyra_tenant_runtime;

-- The session's temporary schema is not a trust boundary by itself. Check
-- exact owner, namespace, object kind and persistence before any access.
CREATE FUNCTION aqlyra_ticket.state_valid() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $state$
    SELECT count(*) = 3
    FROM pg_catalog.pg_class
    WHERE relnamespace = pg_catalog.pg_my_temp_schema()
      AND relowner = 'aqlyra_identity_verifier'::regrole
      AND relpersistence = 't'
      AND ((relname = 'aqlyra_ticket_nonce' AND relkind = 'r')
           OR (relname IN ('aqlyra_ticket_counter','aqlyra_ticket_xid') AND relkind = 'S'))
$state$;
ALTER FUNCTION aqlyra_ticket.state_valid() OWNER TO aqlyra_identity_verifier;
REVOKE ALL ON FUNCTION aqlyra_ticket.state_valid() FROM PUBLIC;

CREATE FUNCTION aqlyra_ticket.initialize() RETURNS text
LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $initialize$
DECLARE nonce_value text;
BEGIN
    IF session_user <> 'aqlyra_api_login'
       OR current_setting('role',true) IS DISTINCT FROM 'none' THEN
        RAISE EXCEPTION 'ticket initializer denied' USING ERRCODE='42501';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_class
        WHERE relnamespace=pg_catalog.pg_my_temp_schema()
          AND relname IN ('aqlyra_ticket_nonce','aqlyra_ticket_counter','aqlyra_ticket_xid')
    ) THEN
        IF NOT aqlyra_ticket.state_valid() THEN
            RAISE EXCEPTION 'ticket state invalid' USING ERRCODE='42501';
        END IF;
        -- Never reset an existing generation or counters.
        SELECT nonce INTO STRICT nonce_value FROM pg_temp.aqlyra_ticket_nonce;
        RETURN nonce_value;
    END IF;
    CREATE TEMP TABLE pg_temp.aqlyra_ticket_nonce (
        nonce text NOT NULL CHECK (nonce ~ '^[0-9a-f]{64}$')
    ) ON COMMIT PRESERVE ROWS;
    CREATE TEMP SEQUENCE pg_temp.aqlyra_ticket_counter AS bigint START 1 CACHE 1 NO CYCLE;
    CREATE TEMP SEQUENCE pg_temp.aqlyra_ticket_xid AS bigint START 1 CACHE 1 NO CYCLE;
    REVOKE ALL ON TABLE pg_temp.aqlyra_ticket_nonce FROM PUBLIC, aqlyra_api_login, aqlyra_tenant_runtime;
    REVOKE ALL ON SEQUENCE pg_temp.aqlyra_ticket_counter, pg_temp.aqlyra_ticket_xid
        FROM PUBLIC, aqlyra_api_login, aqlyra_tenant_runtime;
    nonce_value := encode(aqlyra_identity_crypto.gen_random_bytes(32),'hex');
    INSERT INTO pg_temp.aqlyra_ticket_nonce VALUES (nonce_value);
    RETURN nonce_value;
END;
$initialize$;
ALTER FUNCTION aqlyra_ticket.initialize() OWNER TO aqlyra_identity_verifier;
REVOKE ALL ON FUNCTION aqlyra_ticket.initialize() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION aqlyra_ticket.initialize() TO aqlyra_api_login;

-- A consumed counter survives transaction and savepoint rollback. Both the
-- private nonce and counters disappear if the physical session ends, so a
-- crash/reconnect cannot resurrect a ticket even if sequence WAL is lost.
-- Never accept a ticket issued for a different physical connection.
CREATE FUNCTION aqlyra_ticket.install(ticket text) RETURNS text
LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $install$
DECLARE
    fields text[];
    payload text;
    signature text;
    secret_key bytea;
    expected bytea;
    nonce_value text;
    counter_value bigint;
    prior_counter bigint;
    prior_called boolean;
    xid_value bigint;
    prior_xid bigint;
    xid_called boolean;
    expiry bigint;
    now_epoch bigint;
    v1_payload text;
BEGIN
    IF session_user <> 'aqlyra_api_login'
       OR current_setting('role',true) IS DISTINCT FROM 'aqlyra_tenant_runtime'
       OR NOT aqlyra_ticket.state_valid()
       OR ticket IS NULL OR length(ticket)>512
       OR ticket !~ '^[^;]+[.][0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'ticket rejected' USING ERRCODE='42501';
    END IF;
    payload := split_part(ticket,'.',1);
    signature := split_part(ticket,'.',2);
    fields := string_to_array(payload,'|');
    IF ticket <> payload||'.'||signature OR cardinality(fields)<>7
       OR fields[1]<>'v2' OR fields[2]<>'aqlyra-tenant-runtime'
       OR fields[3] !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
       OR fields[4]<>session_user::text OR fields[5] !~ '^[0-9a-f]{64}$'
       OR fields[6] !~ '^[1-9][0-9]{0,17}$' OR fields[7] !~ '^[0-9]{1,10}$' THEN
        RAISE EXCEPTION 'ticket rejected' USING ERRCODE='42501';
    END IF;
    now_epoch := floor(extract(epoch FROM statement_timestamp()))::bigint;
    expiry := fields[7]::bigint;
    IF expiry<=now_epoch OR expiry>now_epoch+120 THEN
        RAISE EXCEPTION 'ticket rejected' USING ERRCODE='42501';
    END IF;
    SELECT nonce INTO STRICT nonce_value FROM pg_temp.aqlyra_ticket_nonce;
    IF fields[5]<>nonce_value THEN
        RAISE EXCEPTION 'ticket rejected' USING ERRCODE='42501';
    END IF;
    SELECT secret INTO secret_key FROM aqlyra_identity.signing_key WHERE singleton;
    IF secret_key IS NULL THEN
        RAISE EXCEPTION 'ticket rejected' USING ERRCODE='42501';
    END IF;
    expected := aqlyra_identity_crypto.hmac(convert_to(payload,'UTF8'),secret_key,'sha256');
    IF aqlyra_identity_crypto.hmac(decode(signature,'hex'),secret_key,'sha256')
       <> aqlyra_identity_crypto.hmac(expected,secret_key,'sha256') THEN
        RAISE EXCEPTION 'ticket rejected' USING ERRCODE='42501';
    END IF;
    counter_value := fields[6]::bigint;
    xid_value := pg_current_xact_id()::text::bigint;
    SELECT last_value,is_called INTO prior_counter,prior_called FROM pg_temp.aqlyra_ticket_counter;
    SELECT last_value,is_called INTO prior_xid,xid_called FROM pg_temp.aqlyra_ticket_xid;
    IF (prior_called AND counter_value<=prior_counter)
       OR (xid_called AND xid_value=prior_xid)
       OR aqlyra_identity.current_tenant() IS NOT NULL THEN
        RAISE EXCEPTION 'ticket rejected' USING ERRCODE='42501';
    END IF;
    -- These temporary sequences are inaccessible to the runtime. No shared
    -- mutable counter, no locks across users, no rollback-reusable token.
    PERFORM setval('pg_temp.aqlyra_ticket_counter'::regclass,counter_value,true);
    PERFORM setval('pg_temp.aqlyra_ticket_xid'::regclass,xid_value,true);
    v1_payload := 'v1|aqlyra-tenant-runtime|'||fields[3]||'|aqlyra_api_login|'
                  ||xid_value::text||'|'||pg_backend_pid()::text||'|'||expiry::text;
    PERFORM set_config('aqlyra.tenant_assertion',
        v1_payload||'.'||encode(aqlyra_identity_crypto.hmac(
            convert_to(v1_payload,'UTF8'),secret_key,'sha256'),'hex'),true);
    RETURN fields[3];
END;
$install$;
ALTER FUNCTION aqlyra_ticket.install(text) OWNER TO aqlyra_identity_verifier;
REVOKE ALL ON FUNCTION aqlyra_ticket.install(text) FROM PUBLIC;
-- API login needs parse-time execution privilege for the guarded CTE.
-- install itself denies unless the effective role has already switched.
GRANT EXECUTE ON FUNCTION aqlyra_ticket.install(text) TO aqlyra_api_login, aqlyra_tenant_runtime;
