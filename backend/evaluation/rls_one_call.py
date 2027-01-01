"""One-call tenant binding experiment for the isolated native PostgreSQL jobs."""
from unittest.mock import patch

from sqlalchemy.exc import DBAPIError

from app.database import connection as database
from app.database.role_guard import TRANSACTION_GUARD_SQL
from app.database.tenant_jwt import create_tenant_db_jwt
from evaluation.rls_latency import measure_count_latency


# The ordinary invoker can only switch into a role already granted to it.
# Static SQL resolves the protected installer only after the live role switch.
# Reuse the application guard verbatim. Never persist a guard decision.
_DDL = """
CREATE SCHEMA aqlyra_ci_bind;
REVOKE ALL ON SCHEMA aqlyra_ci_bind FROM PUBLIC;
GRANT USAGE ON SCHEMA aqlyra_ci_bind TO aqlyra_api_login;
CREATE FUNCTION aqlyra_ci_bind.guard_login()
RETURNS TABLE (permitted boolean, runtime_role text)
LANGUAGE plpgsql VOLATILE SECURITY INVOKER AS $guard$
BEGIN
    SET LOCAL search_path = pg_catalog, public, pg_temp;
    RETURN QUERY
""" + str(TRANSACTION_GUARD_SQL) + """;
END;
$guard$;
REVOKE ALL ON FUNCTION aqlyra_ci_bind.guard_login() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION aqlyra_ci_bind.guard_login() TO aqlyra_api_login;
CREATE FUNCTION aqlyra_ci_bind.bind_subject(assertion text, expected text)
RETURNS text LANGUAGE plpgsql VOLATILE SECURITY INVOKER AS $bind$
DECLARE
    allowed_login boolean;
    switched text;
    verified text;
BEGIN
    SET LOCAL search_path = pg_catalog, public, pg_temp;
    SELECT * INTO STRICT allowed_login, switched FROM (
""" + str(TRANSACTION_GUARD_SQL) + """
    ) AS live_check;
    IF allowed_login IS NOT TRUE OR switched IS DISTINCT FROM 'aqlyra_tenant_runtime'
       OR current_user <> 'aqlyra_tenant_runtime' THEN
        RAISE EXCEPTION 'unsafe login' USING ERRCODE='42501';
    END IF;
    verified := aqlyra_identity.install_jwt(assertion);
    IF verified IS NULL OR verified IS DISTINCT FROM expected THEN
        RAISE EXCEPTION 'subject mismatch' USING ERRCODE='28000';
    END IF;
    -- The extension sets a session value. Keep the verified token local
    -- and restore the empty default at COMMIT. Pool reset stays enabled.
    RESET pg_session_jwt.jwt;
    PERFORM pg_catalog.set_config('pg_session_jwt.jwt', assertion, true);
    IF auth.user_id() IS DISTINCT FROM expected THEN
        RAISE EXCEPTION 'local identity missing' USING ERRCODE='28000';
    END IF;
    RETURN verified;
END;
$bind$;
REVOKE ALL ON FUNCTION aqlyra_ci_bind.bind_subject(text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION aqlyra_ci_bind.bind_subject(text,text) TO aqlyra_api_login;
"""

_GUARD = "SELECT * FROM aqlyra_ci_bind.guard_login()"
_CALL = "SELECT aqlyra_ci_bind.bind_subject(%s, %s)"


def _bind(connection, user_id):
    driver = connection.connection.driver_connection
    try:
        if driver.autocommit:
            raise RuntimeError("transaction required")
        token = create_tenant_db_jwt(user_id)
        with driver.cursor() as cursor:
            with driver.pipeline():
                cursor.execute(_CALL, (token, user_id), prepare=False)
            if cursor.fetchone() != (user_id,):
                raise RuntimeError("subject mismatch")
        return token
    except Exception:
        connection.invalidate()
        raise RuntimeError("native transaction rejected") from None


def _check(condition, message):
    if not condition:
        raise RuntimeError(message)


def _check_binding(tenant, subjects):
    with tenant.connect() as db:
        pid = db.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
        db.commit()
        prior = None
        for i, uid in enumerate((*subjects, subjects[0])):
            db.begin()
            accepted = _bind(db, uid)
            _check(db.exec_driver_sql("SELECT id FROM public.users").scalars().all() == [uid],
                   "incorrect visible owner")
            _check(db.exec_driver_sql("SELECT count(*) FROM public.document_chunks").scalar_one() == 500,
                   "incorrect visible chunks")
            if i == 0:
                prior = accepted
            if i == 1:
                try:
                    db.exec_driver_sql(_CALL, (prior, subjects[0]))
                except DBAPIError as exc:
                    _check(exc.orig.sqlstate == "42501", "unexpected nested binding error")
                else:
                    raise RuntimeError("second bind accepted")
            if i == 0:
                db.commit()
            else:
                db.rollback()
            # No pool return or checkout between the bind and this check.
            clean = db.exec_driver_sql(
                "SELECT pg_backend_pid(), current_user, auth.user_id()"
            ).one()
            _check(tuple(clean) == (pid, "aqlyra_api_login", None), "identity escaped transaction")
            db.rollback()
        for token, expected, state in (
            (prior, subjects[0], "23514"),
            (create_tenant_db_jwt(subjects[0]), subjects[1], "28000"),
        ):
            try:
                db.exec_driver_sql(_CALL, (token, expected))
            except DBAPIError as exc:
                _check(exc.orig.sqlstate == state, "unexpected token error")
                db.rollback()
            else:
                raise RuntimeError("invalid binding accepted")


def local_trial(owner, tenant, subjects):
    import os
    _check(os.getenv("GITHUB_ACTIONS") == "true" and owner.url.host == "127.0.0.1"
           and owner.url.port == 55432 and owner.url.database == "native_rls_test"
           and tenant.url.host == owner.url.host and tenant.url.port == owner.url.port
           and tenant.url.database == owner.url.database, "disposable loopback only")
    with owner.begin() as db:
        _check(db.exec_driver_sql(
            "SELECT current_database()='native_rls_test' AND session_user='postgres' "
            "AND inet_server_addr()='127.0.0.1'::inet AND inet_server_port()=55432"
        ).scalar_one(), "nonlocal trial")
        with db.connection.driver_connection.cursor() as cursor:
            cursor.execute(_DDL, prepare=False)
    tenant.dispose()
    _check_binding(tenant, subjects)
    with tenant.connect() as db:
        for _ in range(6):
            _check(tuple(db.exec_driver_sql(_GUARD).one()) == (True, "aqlyra_tenant_runtime"),
                   "planned guard did not switch")
            db.rollback()
    # Deliberate ownership drift after physical admission. A stale or cached
    # role decision would allow the following bind on the reused connection.
    with owner.begin() as admin:
        admin.exec_driver_sql("CREATE TABLE public.ci_drift (id int)")
        admin.exec_driver_sql("ALTER TABLE public.ci_drift OWNER TO aqlyra_tenant_runtime")
    with tenant.connect() as db:
        # A planned guard must re-read the catalogs, even after warmup.
        result = db.exec_driver_sql(_GUARD).one()
        _check(tuple(result) == (False, None), "planned guard accepted ownership drift")
        db.rollback()
        try:
            db.exec_driver_sql(_CALL, (create_tenant_db_jwt(subjects[0]), subjects[0]))
        except DBAPIError as exc:
            _check(exc.orig.sqlstate == "42501", "unexpected ownership drift response")
            db.rollback()
        else:
            raise RuntimeError("ownership drift accepted")
    with owner.begin() as admin:
        admin.exec_driver_sql("ALTER TABLE public.ci_drift OWNER TO postgres")
    print("ONE_CALL_SECURITY_PASS commit rollback role replay mismatch ownership-drift same-backend", flush=True)
    # Only this single-process disposable trial substitutes the binding step.
    # Keep the ORM hook, acquisition, pre-ping, query, rollback and RESET.
    with patch.object(database, "_bind_native_transaction", _bind):
        return measure_count_latency(owner, tenant, subjects, database.bind_authenticated_tenant)


def planned_trial(owner, tenant, subjects, verify):
    """Reuse a server-side query plan only. Keep the original send order."""
    _check(owner.url.host == "127.0.0.1" and owner.url.port == 55432
           and owner.url.database == "native_rls_test" and tenant.url.host == owner.url.host
           and tenant.url.database == owner.url.database and tenant.url.port == owner.url.port,
           "loopback fixture required")
    with patch.object(database, "_GUARD_STATEMENT", _GUARD):
        verify(tenant, subjects)
        return measure_count_latency(owner, tenant, subjects, database.bind_authenticated_tenant)
