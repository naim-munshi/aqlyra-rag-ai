from functools import lru_cache
from uuid import UUID

from fastapi import Depends, HTTPException

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.config.settings import settings
from app.database.tenant_jwt import create_tenant_db_jwt, neon_jwk_startup_options
from app.database.role_guard import (
    ADMISSION_SQL, NEON_PROVIDER_SQL, TENANT_COVERAGE_SQL, TRANSACTION_GUARD_SQL,
)


def connection_pool_kwargs() -> dict:
    """Bound SQLAlchemy connections. Neon tenant JWT mode requires a direct endpoint."""
    return {
        "pool_pre_ping": True,
        "pool_size": settings.DATABASE_POOL_SIZE,
        "max_overflow": settings.DATABASE_MAX_OVERFLOW,
        "pool_timeout": settings.DATABASE_POOL_TIMEOUT_SECONDS,
        "pool_recycle": settings.DATABASE_POOL_RECYCLE_SECONDS,
    }


_engine_connect_args = {}
if settings.TENANT_RLS_NEON_JWT_ENABLED:
    # pg_session_jwt.jwk is a Backend-context GUC and must be present in the
    # connection startup packet. Neon transaction pooler endpoints reject it.
    _engine_connect_args["connect_args"] = {
        "options": neon_jwk_startup_options(),
    }

engine = create_engine(
    settings.DATABASE_URL,
    hide_parameters=settings.TENANT_RLS_NEON_JWT_ENABLED,
    **_engine_connect_args,
    **connection_pool_kwargs(),
)


SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)


def initialize_neon_jwt_backend(dbapi_connection, connection_record=None) -> None:
    """Load the startup-configured public JWK into this physical backend."""
    del connection_record
    try:
        with dbapi_connection.cursor() as cursor:
            cursor.execute(TENANT_COVERAGE_SQL)
            if cursor.fetchone()[0] is not True:
                raise RuntimeError("Incomplete tenant RLS coverage")
            cursor.execute(NEON_PROVIDER_SQL)
            if cursor.fetchone()[0] is not True:
                raise RuntimeError("Missing native Neon JWT routines")
            cursor.execute(ADMISSION_SQL)
            if cursor.fetchone()[0] is not True:
                raise RuntimeError("Unsafe Neon API login")
            cursor.execute("SELECT auth.init()")
            cursor.fetchone()
        dbapi_connection.commit()
    except Exception:
        dbapi_connection.close()
        raise


def clear_neon_jwt_backend(dbapi_connection, connection_record=None) -> None:
    """Clear session identity before a direct backend returns to the pool."""
    del connection_record
    if dbapi_connection is None:
        return
    try:
        dbapi_connection.rollback()
        # RESET must persist outside the completed transaction. Send it as
        # one standalone statement and restore the driver's original mode.
        previous = dbapi_connection.autocommit
        dbapi_connection.autocommit = True
        try:
            with dbapi_connection.cursor() as cursor:
                cursor.execute("RESET pg_session_jwt.jwt")
        finally:
            dbapi_connection.autocommit = previous
    except Exception:
        # A connection whose JWT could not be reset must never be reused.
        dbapi_connection.close()


if settings.TENANT_RLS_NEON_JWT_ENABLED:
    event.listen(engine, "connect", initialize_neon_jwt_backend)
    event.listen(engine, "checkin", clear_neon_jwt_backend)


def get_db():
    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()

# Tenant RLS remains explicitly opt-in and production-blocked. A Neon owner
# role has BYPASSRLS and is not protected by table RLS. Tenant requests use a
# direct restricted API login; account, admin, queue, quota and DDL operations
# use separate NOINHERIT service logins.
_TENANT_ROLE = "aqlyra_tenant_runtime"
_TENANT_INFO_KEY = "aqlyra_tenant_user_id"
_ADMIN_INFO_KEY = "aqlyra_rls_verified_admin"
_AUTH_INFO_KEY = "aqlyra_rls_auth_service"
_RECOVERY_INFO_KEY = "aqlyra_rls_recovery_service"
_ENROLLMENT_INFO_KEY = "aqlyra_rls_enrollment_service"
_GOOGLE_INFO_KEY = "aqlyra_rls_google_service"
_ADMIN_SERVICE_INFO_KEY = "aqlyra_rls_admin_service"
_WORKER_QUEUE_INFO_KEY = "aqlyra_rls_worker_queue"
_QUOTA_INFO_KEY = "aqlyra_rls_quota_service"


@lru_cache(maxsize=1)
def _auth_session_factory():
    # Dedicated staged service pool; never fall back to the tenant or owner URL.
    url = settings.TENANT_RLS_AUTH_DATABASE_URL.get_secret_value()
    if not url:
        raise RuntimeError("Dedicated auth database is not configured")
    auth_engine = create_engine(
        url, pool_pre_ping=True, pool_size=2, max_overflow=0,
        pool_timeout=settings.DATABASE_POOL_TIMEOUT_SECONDS,
        pool_recycle=settings.DATABASE_POOL_RECYCLE_SECONDS,
        hide_parameters=True,
    )
    return sessionmaker(bind=auth_engine, autoflush=False, autocommit=False)


def get_auth_db(db: Session = Depends(get_db)):
    # Legacy mode retains the exact dependency/overrides and transaction behavior.
    if not settings.TENANT_RLS_NEON_JWT_ENABLED:
        yield db
        return
    if not settings.TENANT_RLS_AUTH_DATABASE_URL.get_secret_value():
        raise HTTPException(status_code=503, detail="Staged auth service unavailable")
    with _auth_session_factory()() as auth_db:
        auth_db.info[_AUTH_INFO_KEY] = True
        yield auth_db


@lru_cache(maxsize=1)
def _recovery_session_factory():
    url = settings.TENANT_RLS_RECOVERY_DATABASE_URL.get_secret_value()
    if not url:
        raise RuntimeError("Dedicated recovery database is not configured")
    recovery_engine = create_engine(
        url, pool_pre_ping=True, pool_size=1, max_overflow=0,
        pool_timeout=settings.DATABASE_POOL_TIMEOUT_SECONDS,
        pool_recycle=settings.DATABASE_POOL_RECYCLE_SECONDS,
        hide_parameters=True,
    )
    return sessionmaker(bind=recovery_engine, autoflush=False, autocommit=False)


def get_recovery_db(db: Session = Depends(get_db)):
    if not settings.TENANT_RLS_NEON_JWT_ENABLED:
        yield db
        return
    if not settings.TENANT_RLS_RECOVERY_DATABASE_URL.get_secret_value():
        raise HTTPException(status_code=503, detail="Staged recovery service unavailable")
    with _recovery_session_factory()() as recovery_db:
        recovery_db.info[_RECOVERY_INFO_KEY] = True
        yield recovery_db


@lru_cache(maxsize=1)
def _enrollment_session_factory():
    url = settings.TENANT_RLS_ENROLLMENT_DATABASE_URL.get_secret_value()
    if not url:
        raise RuntimeError("Dedicated enrollment database is not configured")
    enrollment_engine = create_engine(
        url, pool_pre_ping=True, pool_size=1, max_overflow=0,
        pool_timeout=settings.DATABASE_POOL_TIMEOUT_SECONDS,
        pool_recycle=settings.DATABASE_POOL_RECYCLE_SECONDS,
        hide_parameters=True,
    )
    # The enrollment flow returns a deliberately restricted User projection
    # across OTP commits. Never expire it into an implicit full-row reload.
    return sessionmaker(bind=enrollment_engine, autoflush=False, autocommit=False,
                        expire_on_commit=False)


def get_enrollment_db(db: Session = Depends(get_db)):
    if not settings.TENANT_RLS_NEON_JWT_ENABLED:
        yield db
        return
    if (not settings.EMAIL_VERIFICATION_REQUIRED
            or not settings.TENANT_RLS_ENROLLMENT_DATABASE_URL.get_secret_value()):
        raise HTTPException(status_code=503, detail="Staged enrollment service unavailable")
    with _enrollment_session_factory()() as enrollment_db:
        enrollment_db.info[_ENROLLMENT_INFO_KEY] = True
        yield enrollment_db


@lru_cache(maxsize=1)
def _google_session_factory():
    url = settings.TENANT_RLS_GOOGLE_DATABASE_URL.get_secret_value()
    if not url:
        raise RuntimeError("Dedicated Google database is not configured")
    google_engine = create_engine(
        url, pool_pre_ping=True, pool_size=1, max_overflow=0,
        pool_timeout=settings.DATABASE_POOL_TIMEOUT_SECONDS,
        pool_recycle=settings.DATABASE_POOL_RECYCLE_SECONDS,
        hide_parameters=True,
    )
    # Only this scoped pool retains the explicitly projected response after
    # commit. No implicit full-user reload or additional credential reads.
    return sessionmaker(bind=google_engine, autoflush=False, autocommit=False,
                        expire_on_commit=False)


def get_google_db(db: Session = Depends(get_db)):
    if not settings.TENANT_RLS_NEON_JWT_ENABLED:
        yield db
        return
    if (not settings.EMAIL_VERIFICATION_REQUIRED
            or not settings.TENANT_RLS_GOOGLE_DATABASE_URL.get_secret_value()):
        raise HTTPException(status_code=503, detail="Staged Google service unavailable")
    with _google_session_factory()() as google_db:
        google_db.info[_GOOGLE_INFO_KEY] = True
        yield google_db


@lru_cache(maxsize=1)
def _admin_session_factory():
    url = settings.TENANT_RLS_ADMIN_DATABASE_URL.get_secret_value()
    if not url:
        raise RuntimeError("Dedicated admin database is not configured")
    admin_engine = create_engine(
        url, pool_pre_ping=True, pool_size=1, max_overflow=0,
        pool_timeout=settings.DATABASE_POOL_TIMEOUT_SECONDS,
        pool_recycle=settings.DATABASE_POOL_RECYCLE_SECONDS,
        hide_parameters=True,
    )
    return sessionmaker(bind=admin_engine, autoflush=False, autocommit=False)


@lru_cache(maxsize=1)
def _worker_queue_session_factory():
    url = settings.TENANT_RLS_WORKER_DATABASE_URL.get_secret_value()
    if not url:
        raise RuntimeError("Dedicated worker queue database is not configured")
    worker_engine = create_engine(
        url, pool_pre_ping=True, pool_size=1, max_overflow=0,
        pool_timeout=settings.DATABASE_POOL_TIMEOUT_SECONDS,
        pool_recycle=settings.DATABASE_POOL_RECYCLE_SECONDS,
        hide_parameters=True,
    )
    return sessionmaker(bind=worker_engine, autoflush=False, autocommit=False)


@lru_cache(maxsize=1)
def _quota_session_factory():
    url = settings.TENANT_RLS_QUOTA_DATABASE_URL.get_secret_value()
    if not url:
        raise RuntimeError("Dedicated quota database is not configured")
    quota_engine = create_engine(
        url, pool_pre_ping=True, pool_size=1, max_overflow=0,
        pool_timeout=settings.DATABASE_POOL_TIMEOUT_SECONDS,
        pool_recycle=settings.DATABASE_POOL_RECYCLE_SECONDS,
        hide_parameters=True,
    )
    return sessionmaker(bind=quota_engine, autoflush=False, autocommit=False)


def _install_auth_service_role(session, transaction, connection, *, service="auth"):
    if session.info.get(_TENANT_INFO_KEY) or session.info.get(_ADMIN_INFO_KEY):
        raise RuntimeError("Auth service session cannot carry tenant/admin scope")
    nested = transaction is not None and transaction.nested
    login, role, switch = {
        "auth": ("aqlyra_auth_login", "aqlyra_auth_runtime", "SET LOCAL ROLE aqlyra_auth_runtime"),
        "recovery": ("aqlyra_recovery_login", "aqlyra_recovery_runtime", "SET LOCAL ROLE aqlyra_recovery_runtime"),
        "enrollment": ("aqlyra_enrollment_login", "aqlyra_enrollment_runtime", "SET LOCAL ROLE aqlyra_enrollment_runtime"),
        "google": ("aqlyra_google_login", "aqlyra_google_runtime", "SET LOCAL ROLE aqlyra_google_runtime"),
        "admin": ("aqlyra_admin_login", "aqlyra_admin_runtime", "SET LOCAL ROLE aqlyra_admin_runtime"),
        "worker_queue": ("aqlyra_worker_login", "aqlyra_worker_runtime", "SET LOCAL ROLE aqlyra_worker_runtime"),
        "quota": ("aqlyra_quota_login", "aqlyra_quota_runtime", "SET LOCAL ROLE aqlyra_quota_runtime"),
    }[service]
    expected = role if nested else login
    safe = connection.execute(text(
        "SELECT session_user=:login AND current_user=:expected "
        "AND EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname=session_user AND rolcanlogin AND NOT rolinherit) "
        "AND EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname=:role AND NOT rolcanlogin "
        "AND pg_catalog.pg_has_role(session_user,oid,'SET')) "
        "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles r WHERE pg_catalog.pg_has_role(session_user,r.oid,'MEMBER') "
        "AND (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication "
        "OR r.rolname NOT IN (:login,:role))) "
        "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname='public' AND pg_catalog.pg_has_role(session_user,c.relowner,'MEMBER'))"
    ), {"expected": expected,"login":login,"role":role}).scalar_one_or_none()
    if safe is not True:
        raise RuntimeError("Auth service requires the isolated auth login")
    if not nested:
        connection.exec_driver_sql(switch)


def bind_authenticated_tenant(session: Session, user_id: str) -> None:
    """Bind a verified JWT subject before any tenant DB operation."""
    if not settings.TENANT_RLS_ENABLED:
        return
    if not isinstance(user_id, str) or not user_id:
        raise ValueError("Tenant identity must be nonempty")
    if settings.TENANT_RLS_NEON_JWT_ENABLED:
        try:
            if str(UUID(user_id)) != user_id:
                raise ValueError("noncanonical")
        except (ValueError, AttributeError) as exc:
            raise ValueError("Neon JWT tenant identity must be a canonical UUID") from exc
    existing = session.info.get(_TENANT_INFO_KEY)
    if existing == user_id:
        return
    # Never let a session switch to another user after SQL has run.
    if existing is not None or session.in_transaction():
        raise RuntimeError("Tenant must be bound before opening a transaction")
    session.info[_TENANT_INFO_KEY] = user_id


def require_bound_tenant(session: Session, user_id: str) -> None:
    """Reject mismatched service inputs before provider or database work."""
    if settings.TENANT_RLS_NEON_JWT_ENABLED and (
        session.info.get(_TENANT_INFO_KEY) != user_id
        or not user_id
        or session.info.get(_AUTH_INFO_KEY)
        or session.info.get(_RECOVERY_INFO_KEY)
        or session.info.get(_ENROLLMENT_INFO_KEY)
        or session.info.get(_GOOGLE_INFO_KEY)
        or session.info.get(_ADMIN_SERVICE_INFO_KEY)
        or session.info.get(_WORKER_QUEUE_INFO_KEY)
        or session.info.get(_QUOTA_INFO_KEY)
        or session.info.get(_ADMIN_INFO_KEY)
    ):
        raise PermissionError("Retrieval requires the authenticated tenant scope")


_GUARD_STATEMENT = str(TRANSACTION_GUARD_SQL)
_INSTALL_STATEMENT = "SELECT aqlyra_identity.install_jwt(%s)"


def _bind_native_transaction(connection, user_id: str) -> None:
    """Batch the implicit BEGIN with the live guard. Never queue an unchecked JWT."""
    driver = connection.connection.driver_connection
    if driver.autocommit:
        raise RuntimeError("Tenant identity requires a transaction")
    # psycopg's native cursors avoid ORM result construction for two fixed
    # statements. The outer SQLAlchemy session still owns commit and rollback.
    try:
        with driver.cursor() as cursor:
            # On a read-only rollback psycopg discards named statements.
            # Use unnamed executions for these two single-use setup commands.
            # Parameters are still bound separately from the SQL text.
            with driver.pipeline():
                cursor.execute(_GUARD_STATEMENT, prepare=False)
                token = create_tenant_db_jwt(user_id)
            guard = cursor.fetchone()
            if guard is None or guard[0] is not True or guard[1] != _TENANT_ROLE:
                raise RuntimeError("Neon JWT tenant RLS requires the isolated API login")
            cursor.execute(_INSTALL_STATEMENT, (token,), prepare=False)
            subject = cursor.fetchone()
            if subject is None or subject[0] != user_id:
                raise RuntimeError("Database rejected the Neon tenant JWT identity")
    except Exception:
        # No retry or fallback on a partial role switch, driver or token error.
        connection.invalidate()
        raise RuntimeError("Database rejected the tenant transaction") from None


@event.listens_for(Session, "after_begin")
def _install_scoped_tenant_role(
    session: Session, transaction, connection,
) -> None:
    """Install a trusted, transaction-bound tenant identity before ORM access."""
    if not settings.TENANT_RLS_ENABLED:
        return

    user_id = session.info.get(_TENANT_INFO_KEY)

    if settings.TENANT_RLS_NEON_JWT_ENABLED:
        services = [
            name for key, name in (
                (_AUTH_INFO_KEY, "auth"),
                (_RECOVERY_INFO_KEY, "recovery"),
                (_ENROLLMENT_INFO_KEY, "enrollment"),
                (_GOOGLE_INFO_KEY, "google"),
                (_ADMIN_SERVICE_INFO_KEY, "admin"),
                (_WORKER_QUEUE_INFO_KEY, "worker_queue"),
                (_QUOTA_INFO_KEY, "quota"),
            )
            if session.info.get(key)
        ]
        if len(services) > 1:
            raise RuntimeError("Conflicting account service scopes")
        if services:
            _install_auth_service_role(
                session, transaction, connection, service=services[0],
            )
            return

        if user_id is None or session.info.get(_ADMIN_INFO_KEY):
            raise RuntimeError("Neon JWT tenant transaction requires a verified subject")

        if transaction is not None and transaction.nested:
            verified = connection.execute(
                text("SELECT aqlyra_identity.current_tenant()")
            ).scalar_one_or_none()
            if verified != user_id:
                raise RuntimeError("Nested transaction tenant verification failed")
            return

        _bind_native_transaction(connection, user_id)
        return

    # Compatibility path for the old, staging-only mutable-GUC experiment.
    # Production must never enable it; arbitrary SQL could spoof its identity.
    if user_id is None or session.info.get(_ADMIN_INFO_KEY):
        return
    privileged = connection.execute(text(
        "SELECT rolsuper OR rolbypassrls FROM pg_catalog.pg_roles "
        "WHERE rolname = session_user"
    )).scalar_one_or_none()
    if privileged is not False:
        raise RuntimeError("Tenant RLS requires a non-privileged database login")
    connection.exec_driver_sql("SET LOCAL ROLE aqlyra_tenant_runtime")
    connection.execute(
        text("SELECT pg_catalog.set_config('aqlyra.tenant_user_id', :id, true)"),
        {"id": user_id},
    )

def permit_verified_admin_scope(session: Session) -> None:
    """Only call after the existing admin-user allowlist has passed."""
    if not settings.TENANT_RLS_ENABLED:
        return
    if settings.TENANT_RLS_NEON_JWT_ENABLED:
        raise RuntimeError("Neon JWT tenant sessions cannot switch to admin scope")
    if not session.info.get(_TENANT_INFO_KEY):
        raise RuntimeError("Admin override requires verified user identity")
    session.info[_ADMIN_INFO_KEY] = True
    if session.in_transaction():
        # Reset to the original DB role only for this verified admin request.
        session.connection().exec_driver_sql("RESET ROLE")
