from functools import lru_cache
from uuid import UUID

from fastapi import Depends, HTTPException

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.config.settings import settings
from app.database.tenant_jwt import create_tenant_db_jwt, neon_jwk_startup_options
from app.database.role_guard import V1_GUARD_SQL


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


if settings.TENANT_RLS_NEON_JWT_ENABLED:
    @event.listens_for(engine, "connect")
    def _initialize_neon_jwt_backend(dbapi_connection, connection_record) -> None:
        """Load the public JWK into pg_session_jwt's backend state."""
        del connection_record
        try:
            with dbapi_connection.cursor() as cursor:
                cursor.execute("SELECT auth.init()")
                cursor.fetchone()
            dbapi_connection.commit()
        except Exception:
            dbapi_connection.close()
            raise

    @event.listens_for(engine, "checkin")
    def _clear_neon_jwt_backend(dbapi_connection, connection_record) -> None:
        """Clear the session-level identity before a physical connection is pooled."""
        del connection_record
        if dbapi_connection is None:
            return
        try:
            dbapi_connection.rollback()
            with dbapi_connection.cursor() as cursor:
                cursor.execute("RESET pg_session_jwt.jwt")
            dbapi_connection.commit()
        except Exception:
            # A connection whose JWT could not be reset must never be reused.
            dbapi_connection.close()


def get_db():
    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()

# Staged tenant-scoped DB access is opt-in until all production prerequisites
# are verified. A regular Neon owner role has BYPASSRLS and is NOT protected
# by an RLS policy. SET LOCAL ROLE changes the current effective role only
# for the signed-in transaction. Backend admin/queue work remains privileged
# until a separate low-privilege DATABASE_URL is rolled out.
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
    return sessionmaker(bind=enrollment_engine, autoflush=False, autocommit=False)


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


@event.listens_for(Session, "after_begin")
def _install_scoped_tenant_role(
    session: Session, transaction, connection,
) -> None:
    """Install the database-trusted tenant identity before the first tenant query."""
    if not settings.TENANT_RLS_ENABLED:
        return
    user_id = session.info.get(_TENANT_INFO_KEY)
    if settings.TENANT_RLS_NEON_JWT_ENABLED:
        services = [name for key, name in (
            (_AUTH_INFO_KEY, "auth"), (_RECOVERY_INFO_KEY, "recovery"),
            (_ENROLLMENT_INFO_KEY, "enrollment"), (_GOOGLE_INFO_KEY, "google"),
            (_ADMIN_SERVICE_INFO_KEY, "admin"), (_WORKER_QUEUE_INFO_KEY, "worker_queue"),
            (_QUOTA_INFO_KEY, "quota"),
        ) if session.info.get(key)]
        if len(services) > 1:
            raise RuntimeError("Conflicting account service scopes")
        if services:
            _install_auth_service_role(session, transaction, connection, service=services[0])
            return
        # The API access token has already been verified by FastAPI. Mint a
        # separate short-lived EdDSA assertion for the database's public JWK.
        if user_id is None or session.info.get(_ADMIN_INFO_KEY):
            raise RuntimeError("Neon JWT tenant transaction requires a verified subject")
        if transaction is not None and transaction.nested:
            verified = connection.execute(
                text("SELECT aqlyra_identity.current_tenant()")
            ).scalar_one_or_none()
            if verified != user_id:
                raise RuntimeError("Nested transaction tenant verification failed")
            return
        safe_login, xid, pid, epoch, installed_role = connection.execute(V1_GUARD_SQL).one()
        if safe_login is not True or installed_role != _TENANT_ROLE:
            raise RuntimeError("Neon JWT tenant RLS requires the isolated API login")
        token = create_tenant_db_jwt(user_id)
        verified = connection.execute(
            text("SELECT aqlyra_identity.install_jwt(:token)"),
            {"token": token},
        ).scalar_one_or_none()
        if verified != user_id:
            raise RuntimeError("Database rejected the Neon tenant JWT identity")
        return
    if user_id is None or session.info.get(_ADMIN_INFO_KEY):
            raise RuntimeError("Neon JWT tenant transaction requires a verified subject")
        if transaction is not None and transaction.nested:
            verified = connection.execute(text("SELECT aqlyra_identity.current_tenant()")).scalar_one_or_none()
            if verified != user_id:
                raise RuntimeError("Nested transaction tenant assertion verification failed")
            return
        # Keep the privilege check on every real transaction. Fetch its
        # signing coordinates in the same round trip, without caching a role
        # decision or a Neon JWT across pooled transactions.
        safe_login, xid, pid, epoch, installed_role = connection.execute(V1_GUARD_SQL).one()
        if safe_login is not True or installed_role != _TENANT_ROLE:
            raise RuntimeError("Neon JWT tenant RLS requires the isolated API login")
        key_hex = settings.TENANT_RLS_NEON_JWT_PRIVATE_KEY_HEX.get_secret_value()
        try:
            key = bytes.fromhex(key_hex)
        except ValueError as exc:
            raise RuntimeError("Invalid staged assertion key") from exc
        if (len(key) != 32 or key_hex.casefold() == settings.SECRET_KEY.casefold()
                or key == settings.SECRET_KEY.encode("utf-8")):
            raise RuntimeError("Missing independent staged assertion key")
        assertion = sign_tenant_assertion(key=key, tenant_id=user_id,
                                         transaction_id=xid, backend_pid=pid,
                                         expires_at=epoch + 90)
        # Role is switched only after the materialized privilege check.
        # The invoker helper installs the local assertion and calls the existing
        # verifier in a subsequent internal SQL statement, not the same expression.
        verified = connection.execute(text(
            "SELECT aqlyra_identity.install_assertion(:assertion)"
        ), {"assertion": assertion}).scalar_one_or_none()
        if verified != user_id:
            raise RuntimeError("Database tenant assertion verification failed")
        return
    if user_id is None or session.info.get(_ADMIN_INFO_KEY):
        return
    # A privileged login can RESET ROLE and bypass PostgreSQL RLS even
    # after SET LOCAL ROLE. This transitional mode must never be enabled
    # while the application still connects as neondb_owner/BYPASSRLS.
    privileged = connection.execute(text(
        "SELECT rolsuper OR rolbypassrls FROM pg_catalog.pg_roles "
        "WHERE rolname = session_user"
    )).scalar_one_or_none()
    if privileged is not False:
        raise RuntimeError("Tenant RLS requires a non-privileged database login")
    # No dynamic SQL identifiers. Fail closed on missing/grantless role.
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
