"""Staged direct-connection tenant ticket protocol; no production approval.

A committed physical-connection handshake creates verifier-owned private
temporary state. The trusted app issues one monotonically increasing signed
ticket per transaction. The database consumes it and creates the existing v1
XID/PID-bound assertion internally. No tenant SQL can reset the counters.
Transaction poolers are incompatible; a remapped session fails closed.
"""
from dataclasses import dataclass, field
import hashlib
import hmac
import re
from time import time
from uuid import UUID

from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

_STATE_KEY = "aqlyra_session_ticket_state"

# Same role closure, privilege and ownership checks as the canonical v1 hook.
# No cached role decision and no fallback to an owner connection.
GUARD_CTE = (
    "WITH allowed AS MATERIALIZED (SELECT oid,rolname,rolsuper,rolbypassrls,"
    "rolcreaterole,rolcreatedb,rolreplication,rolcanlogin,rolinherit FROM pg_roles "
    "WHERE rolname IN ('aqlyra_api_login','aqlyra_tenant_runtime')), "
    "checked AS MATERIALIZED (SELECT session_user = 'aqlyra_api_login' AND current_user = session_user "
    "AND NOT pg_has_role(session_user,'pg_database_owner','MEMBER') "
    "AND EXISTS (SELECT 1 FROM allowed WHERE rolname=session_user AND rolcanlogin AND NOT rolinherit) "
    "AND EXISTS (SELECT 1 FROM allowed WHERE rolname='aqlyra_tenant_runtime' "
    "AND NOT rolcanlogin AND pg_has_role(session_user,oid,'SET')) "
    "AND NOT EXISTS (SELECT 1 FROM allowed WHERE "
    "rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication) "
    "AND NOT EXISTS (SELECT 1 FROM pg_auth_members m JOIN allowed a ON a.oid=m.member "
    "WHERE NOT EXISTS (SELECT 1 FROM allowed b WHERE b.oid=m.roleid)) "
    "AND NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
    "JOIN allowed a ON a.oid=c.relowner WHERE n.nspname='public') AS safe, "
    "pg_current_xact_id()::text AS xid, pg_backend_pid() AS pid, "
    "floor(extract(epoch FROM statement_timestamp()))::bigint AS epoch) "
)
INSTALL_SQL = text(
    GUARD_CTE
    + ", switched AS MATERIALIZED (SELECT safe,CASE WHEN safe THEN "
    "set_config('role','aqlyra_tenant_runtime',true) ELSE NULL END AS installed_role FROM checked) "
    "SELECT CASE WHEN safe AND installed_role='aqlyra_tenant_runtime' "
    "THEN aqlyra_ticket.install(:ticket) ELSE NULL END FROM switched"
)


def sign_session_ticket(*, key: bytes, tenant_id: str, nonce: str, counter: int,
                        expires_at: int) -> str:
    if not isinstance(key, bytes) or len(key) != 32:
        raise ValueError("Independent 32-byte ticket signing key required")
    if str(UUID(tenant_id)) != tenant_id:
        raise ValueError("Canonical tenant UUID required")
    if not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{64}", nonce):
        raise ValueError("Invalid physical session nonce")
    if type(counter) is not int or not 1 <= counter < 10**18:
        raise ValueError("Invalid ticket counter")
    if type(expires_at) is not int or not 0 < expires_at < 10**10:
        raise ValueError("Invalid ticket expiry")
    payload = "|".join(("v2", "aqlyra-tenant-runtime", tenant_id, "aqlyra_api_login",
                        nonce, str(counter), str(expires_at)))
    return payload + "." + hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()


@dataclass
class SessionTicketState:
    nonce: str = field(repr=False)
    backend_pid: int
    counter: int = 0

    def issue(self, key: bytes, subject: str) -> str:
        self.counter += 1
        return sign_session_ticket(key=key, tenant_id=subject, nonce=self.nonce,
                                   counter=self.counter, expires_at=int(time())+90)


def attach_session_ticket_initializer(engine) -> None:
    """Initialize only a dedicated direct psycopg engine, on physical connect."""
    if (engine.url.get_backend_name() != "postgresql"
            or engine.url.get_driver_name() != "psycopg"
            or engine.url.username != "aqlyra_api_login"
            or "-pooler" in (engine.url.host or "").lower()):
        raise ValueError("Session tickets require a direct psycopg API-login engine")

    @event.listens_for(engine, "connect")
    def initialize(dbapi_connection, record):
        try:
            if dbapi_connection.autocommit:
                raise RuntimeError("Session ticket initialization requires a transaction")
            with dbapi_connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid(),aqlyra_ticket.initialize()")
                pid, nonce = cursor.fetchone()
            if (pid != dbapi_connection.info.backend_pid
                    or not isinstance(nonce, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", nonce)):
                raise RuntimeError("Direct physical session identity could not be established")
            dbapi_connection.commit()
            record.info[_STATE_KEY] = SessionTicketState(nonce, pid)
        except Exception:
            dbapi_connection.rollback()
            raise


def issue_for_connection(connection, key: bytes, subject: str) -> str:
    state = connection.info.get(_STATE_KEY)
    if (not isinstance(state, SessionTicketState)
            or connection.connection.driver_connection.info.backend_pid != state.backend_pid):
        raise RuntimeError("Session ticket connection was not initialized or was remapped")
    return state.issue(key, subject)


def install_session_ticket(connection, key: bytes, subject: str) -> None:
    try:
        ticket = issue_for_connection(connection, key, subject)
        verified = connection.execute(INSTALL_SQL, {"ticket": ticket}).scalar_one_or_none()
        if verified != subject:
            raise RuntimeError("Database session ticket verification failed")
    except (DBAPIError, RuntimeError):
        # A stale nonce, revoked role or remapped backend must not poison the
        # pool. No retry of the same ticket and no downgrade to v1/owner.
        connection.invalidate()
        raise
