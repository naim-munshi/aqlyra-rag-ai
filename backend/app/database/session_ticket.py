"""Staged direct-connection tenant ticket protocol; no production approval.

A committed physical-connection handshake creates verifier-owned private
temporary state. The trusted app issues one monotonically increasing signed
ticket per transaction. The database consumes it and writes a private
XID-bound identity row, never a caller-controlled identity GUC. No tenant SQL can reset the counters.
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

from app.database.role_guard import GUARD_CTE

_STATE_KEY = "aqlyra_session_ticket_state"
_PENDING_KEY = "aqlyra_session_ticket_pending"

# Same role closure, privilege and ownership checks as the canonical v1 hook.
# No cached role decision and no fallback to an owner connection.
INSTALL_SQL = text(
    GUARD_CTE
    + ", switched AS MATERIALIZED (SELECT safe,CASE WHEN safe THEN "
    "pg_catalog.set_config('role','aqlyra_tenant_runtime',true) ELSE NULL END AS installed_role FROM checked) "
    "SELECT CASE WHEN safe AND installed_role='aqlyra_tenant_runtime' "
    "THEN aqlyra_ticket.install(:ticket,:expected_subject) ELSE aqlyra_ticket.reject() END FROM switched"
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

    @event.listens_for(engine, "commit")
    @event.listens_for(engine, "rollback")
    def clear_pending(connection):
        _take_pending(connection)

    @event.listens_for(engine, "do_execute")
    def execute(cursor, statement, parameters, context):
        return _execute_pending(cursor, statement, parameters, context, pipeline=True)

    @event.listens_for(engine, "do_execute_no_params")
    def execute_no_params(cursor, statement, context):
        return _execute_pending(cursor, statement, None, context, pipeline=True)

    @event.listens_for(engine, "do_executemany")
    def executemany(cursor, statement, parameters, context):
        # Keep the same protocol but finish the guard before unsupported bulk
        # execution. No downgrade to v1 or to an unscoped connection.
        return _execute_pending(cursor, statement, parameters, context, pipeline=False)


@dataclass(repr=False, frozen=True)
class PendingTicket:
    ticket: str
    subject: str


def defer_session_ticket(connection, key: bytes, subject: str) -> None:
    if (connection.connection.driver_connection.autocommit
            or getattr(connection, _PENDING_KEY, None) is not None):
        raise RuntimeError("Unexpected pending ticket or autocommit")
    # Deferred commands belong to this checkout, not the pooled physical
    # connection. A later checkout cannot inherit a pending identity.
    setattr(connection, _PENDING_KEY, PendingTicket(
        issue_for_connection(connection, key, subject), subject
    ))


def _take_pending(connection):
    pending = getattr(connection, _PENDING_KEY, None)
    if pending is not None:
        delattr(connection, _PENDING_KEY)
    return pending


_DRIVER_INSTALL_SQL = str(INSTALL_SQL).replace(":ticket", "%(ticket)s").replace(
    ":expected_subject", "%(expected_subject)s"
)


def _execute_pending(cursor, statement, parameters, context, *, pipeline):
    if context is None:
        return None
    connection = context.root_connection
    # Dialect discovery uses an ad-hoc connection whose .info is unsupported,
    # including after server_version_info is populated. Never access pool info
    # here unless an application checkout explicitly deferred its ticket.
    pending = _take_pending(connection)
    if pending is None:
        return None
    driver = connection.connection.driver_connection
    values = {"ticket": pending.ticket, "expected_subject": pending.subject}
    try:
        if driver.autocommit:
            raise RuntimeError("Ticket pipeline requires a real transaction")
        # A failed guard raises on the server, aborting the transaction
        # before the queued statement executes. Never pipeline a guard
        # that merely returns NULL on unsafe role or mismatched subject.
        use_pipeline = (pipeline
                        and not context.execution_options.get("stream_results")
                        and not getattr(context, "_is_server_side", False))
        with driver.cursor() as setup:
            if use_pipeline:
                # Context exit synchronizes both commands once.
                with driver.pipeline():
                    setup.execute(_DRIVER_INSTALL_SQL, values)
                    if parameters is None:
                        cursor.execute(statement)
                    else:
                        cursor.execute(statement, parameters)
                if setup.fetchone()[0] != pending.subject:
                    raise RuntimeError("Database ticket verification failed")
                return True
            setup.execute(_DRIVER_INSTALL_SQL, values)
            if setup.fetchone()[0] != pending.subject:
                raise RuntimeError("Database ticket verification failed")
        return None
    except Exception:
        # Failed guard or first command: invalidate rather than let a stale
        # direct connection or pending token escape into the pool.
        connection.invalidate()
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
        verified = connection.execute(INSTALL_SQL, {"ticket": ticket, "expected_subject": subject}).scalar_one_or_none()
        if verified != subject:
            raise RuntimeError("Database session ticket verification failed")
    except (DBAPIError, RuntimeError):
        # A stale nonce, revoked role or remapped backend must not poison the
        # pool. No retry of the same ticket and no downgrade to v1/owner.
        connection.invalidate()
        raise
