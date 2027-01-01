import os
import re
import tempfile

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    status,
)
from sqlalchemy import text

from app.api.admin import get_current_admin
from app.config.settings import settings
from app.core.logging import app_logger
from app.database.connection import engine

from fastapi.responses import Response
from redis.exceptions import RedisError

from app.core.monitoring import render_prometheus_metrics
from app.core.rate_limit import get_rate_limit_redis
from app.services.storage_durability_policy import (
    artifact_writes_permitted,
    local_writes_permitted,
)
from app.services.web_research_capability import public_web_research_status


router = APIRouter()

# Production may run either the pre-agent schema or the current additive
# agent-harness head during a rolling deployment.
SUPPORTED_PRODUCTION_SCHEMA_HEADS = {"a1f8c6d2e904", "f6a9b2c4d8e1", "c6d4a91e2f70"}


def _validated_render_revision() -> dict[str, str]:
    """Expose only a valid Git SHA; never publish arbitrary environment text.

    Render documents RENDER_GIT_COMMIT as a platform-provided value.
    This is diagnostic metadata, not an authentication or deployment proof.
    """
    sha = os.environ.get("RENDER_GIT_COMMIT", "")
    return {"deployment_git_sha": sha} if re.fullmatch(r"[0-9a-f]{40}", sha) else {}



@router.get("/health")
async def health():
    """
    Lightweight liveness check.

    This endpoint confirms that the API process
    is running. Dependency checks belong to
    /readiness.
    """
    return {
        "status": "healthy",
        "service": "aqlyra-rag-ai",
        "version": settings.VERSION,
    }


@router.get("/readiness")
def readiness():
    """
    Deployment readiness check.

    Confirms PostgreSQL and Redis reachability. Local upload write
    capability is reported separately, never inferred from an ephemeral
    writable filesystem.
    """
    connection = engine.connect()
    check_stage = "database_connection"

    try:
        connection.execute(
            text("SELECT 1")
        )

        # SELECT 1 succeeds on an empty Neon database. In production,
        # block RAG and accounts until the exact reviewed schema and
        # pgvector core dependencies have actually been migrated.
        # Exercise the same schema contract during a restricted staging rehearsal.
        # information_schema.columns hides columns that this login cannot read.
        # Inspect schema metadata without granting access to private table data.
        if settings.is_production or settings.TENANT_RLS_ENABLED:
            check_stage = "schema_revision"
            version = connection.execute(
                text("SELECT version_num FROM public.alembic_version")
            ).scalar_one_or_none()
            # Login, email verification and Google login all persist a refresh
            # session. Older pre-refresh revisions are not ready for this
            # API even when their other tables and columns are present.
            if version not in SUPPORTED_PRODUCTION_SCHEMA_HEADS:
                raise RuntimeError("Aqlyra database revision is not current")

            # Study Abroad remains an active feature. Keep readiness aligned
            # with its owner-scoped tables and program-fit migration columns.
            if version in ("d4ec2f9b7860", "0bd6703bf8a4", "a1f8c6d2e904", "f6a9b2c4d8e1", "c6d4a91e2f70"):
                check_stage = "schema_study_abroad"
                study_tables_ready = connection.execute(
                    text(
                        "SELECT "
                        "to_regclass('public.study_cases') IS NOT NULL "
                        "AND to_regclass('public.study_case_documents') IS NOT NULL "
                        "AND to_regclass('public.study_research_reports') IS NOT NULL "
                        "AND to_regclass('public.study_universities') IS NOT NULL"
                    )
                ).scalar_one()
                if not study_tables_ready:
                    raise RuntimeError("Aqlyra Study Abroad schema is unavailable")

            if version in ("0bd6703bf8a4", "a1f8c6d2e904", "f6a9b2c4d8e1", "c6d4a91e2f70"):
                check_stage = "schema_study_fit"
                study_fit_columns_ready = connection.execute(
                    text(
                        "SELECT "
                        "EXISTS (SELECT 1 FROM pg_catalog.pg_attribute "
                        "WHERE attrelid = pg_catalog.to_regclass('public.study_cases') "
                        "AND attnum > 0 AND NOT attisdropped "
                        "AND attname = 'applicant_facts') "
                        "AND EXISTS (SELECT 1 FROM pg_catalog.pg_attribute "
                        "WHERE attrelid = pg_catalog.to_regclass('public.study_universities') "
                        "AND attnum > 0 AND NOT attisdropped "
                        "AND attname = 'requirements')"
                    )
                ).scalar_one()
                if not study_fit_columns_ready:
                    raise RuntimeError("Aqlyra Study Abroad fit schema is unavailable")
            if version in ("f6a9b2c4d8e1", "c6d4a91e2f70"):
                check_stage = "schema_agent_harness"
                agent_harness_tables_ready = connection.execute(
                    text(
                        "SELECT "
                        "to_regclass('public.agent_runs') IS NOT NULL "
                        "AND to_regclass('public.agent_steps') IS NOT NULL "
                        "AND to_regclass('public.agent_daily_usage') IS NOT NULL"
                    )
                ).scalar_one()
                if not agent_harness_tables_ready:
                    raise RuntimeError("Aqlyra agent harness schema is unavailable")

            check_stage = "schema_refresh_sessions"
            refresh_sessions_ready = connection.execute(
                text(
                    "SELECT "
                    "to_regclass('public.refresh_sessions') IS NOT NULL "
                    "AND ("
                    "  SELECT count(*) = 8 "
                    "  FROM pg_catalog.pg_attribute "
                    "  WHERE attrelid = pg_catalog.to_regclass('public.refresh_sessions') "
                    "  AND attnum > 0 AND NOT attisdropped "
                    "  AND attname IN ("
                    "    'session_id', 'generation', 'user_id', 'jti_hash', "
                    "    'issued_at', 'expires_at', 'consumed_at', 'revoked_at'"
                    "  )"
                    ") "
                    "AND EXISTS ("
                    "  SELECT 1 FROM pg_constraint "
                    "  WHERE conrelid = to_regclass('public.refresh_sessions') "
                    "  AND conname = 'uq_refresh_sessions_jti_hash' "
                    "  AND contype = 'u'"
                    ") "
                    "AND EXISTS ("
                    "  SELECT 1 FROM pg_constraint "
                    "  WHERE conrelid = to_regclass('public.refresh_sessions') "
                    "  AND contype = 'p'"
                    ") "
                    "AND EXISTS ("
                    "  SELECT 1 FROM pg_constraint "
                    "  WHERE conrelid = to_regclass('public.refresh_sessions') "
                    "  AND contype = 'f'"
                    ") "
                    "AND to_regclass('public.ix_refresh_sessions_user_id') IS NOT NULL "
                    "AND to_regclass('public.ix_refresh_sessions_user_expires') IS NOT NULL"
                )
            ).scalar_one()
            if not refresh_sessions_ready:
                raise RuntimeError("Aqlyra refresh-session schema is unavailable")

            check_stage = "schema_core"
            core_schema_ready = connection.execute(
                text(
                    "SELECT "
                    "to_regclass('public.users') IS NOT NULL "
                    "AND to_regclass('public.documents') IS NOT NULL "
                    "AND EXISTS ("
                    "  SELECT 1 FROM pg_extension WHERE extname = 'vector'"
                    ")"
                )
            ).scalar_one()
            if not core_schema_ready:
                raise RuntimeError("Aqlyra core schema/pgvector is unavailable")

        if settings.TENANT_RLS_ENABLED:
            check_stage = "tenant_rls_policy"
            # Exact table set, role and absence of extra permissive policies.
            active = connection.execute(text(
                "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aqlyra_tenant_runtime' "
                "AND NOT rolbypassrls AND NOT rolsuper AND NOT rolcanlogin) "
                "AND (SELECT count(*) FROM pg_policies WHERE schemaname = 'public' "
                "AND policyname = 'aqlyra_tenant_scope' AND tablename IN ('users', 'documents', 'conversations', 'projects', 'memories', 'cloud_upload_intents', 'study_cases', 'document_units', 'document_chunks', 'embedding_records', 'memory_embeddings', 'messages', 'conversation_documents', 'message_attachments', 'study_case_documents', 'study_research_reports', 'study_universities', 'agent_runs', 'agent_steps', 'agent_daily_usage')) = 20 "
                "AND NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'public' "
                "AND tablename IN ('users', 'documents', 'conversations', 'projects', 'memories', 'cloud_upload_intents', 'study_cases', 'document_units', 'document_chunks', 'embedding_records', 'memory_embeddings', 'messages', 'conversation_documents', 'message_attachments', 'study_case_documents', 'study_research_reports', 'study_universities', 'agent_runs', 'agent_steps', 'agent_daily_usage') "
                "AND 'public' = ANY(roles)) "
                "AND (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relrowsecurity AND c.relforcerowsecurity AND c.relname IN ('users', 'documents', 'conversations', 'projects', 'memories', 'cloud_upload_intents', 'study_cases', 'document_units', 'document_chunks', 'embedding_records', 'memory_embeddings', 'messages', 'conversation_documents', 'message_attachments', 'study_case_documents', 'study_research_reports', 'study_universities', 'agent_runs', 'agent_steps', 'agent_daily_usage')) = 20 "
                "AND session_user = 'aqlyra_api_login' AND current_user = session_user "
                "AND EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
                "WHERE n.nspname='aqlyra_identity' AND p.proname='current_tenant' AND p.pronargs=0 "
                "AND p.prokind='f' AND NOT p.prosecdef AND NOT p.proretset AND p.prorettype='text'::regtype) "
                "AND EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
                "WHERE n.nspname='aqlyra_identity' AND p.proname='install_jwt' AND p.pronargs=1 AND p.proargtypes[0]='text'::regtype "
                "AND p.prokind='f' AND NOT p.prosecdef AND NOT p.proretset AND p.prorettype='text'::regtype) "
                "AND EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
                "WHERE n.nspname='auth' AND p.proname='user_id' AND p.pronargs=0)"
            )).scalar_one()
            if not active:
                raise RuntimeError("Staged tenant RLS prerequisites are not installed")

        # A writable ephemeral Render disk is NOT proof of file durability.
        # Do not report private uploads as ready when production refuses them.
        upload_storage_status = "writes_disabled"
        if local_writes_permitted():
            check_stage = "upload_storage"
            upload_dir = (
                settings
                .UPLOAD_DIR
                .expanduser()
                .resolve()
            )

            if not upload_dir.exists() or not upload_dir.is_dir():
                raise RuntimeError("Upload storage is unavailable")

            with tempfile.NamedTemporaryFile(
                dir=upload_dir,
                prefix=".aqlyra-readiness-",
                delete=True,
            ):
                pass
            upload_storage_status = "ready"

    except Exception as exc:
        # Only fixed stage labels and exception class are emitted. Never
        # log the database URL, SQL exception text or user data.
        app_logger.warning(
            "readiness_backend_not_ready",
            stage=check_stage,
            error_type=type(exc).__name__,
        )
        raise HTTPException(
            status_code=(
                status
                .HTTP_503_SERVICE_UNAVAILABLE
            ),
            detail="Service is not ready",
        ) from exc

    finally:
        connection.close()

    if settings.RATE_LIMIT_ENABLED:
        try:
            redis_ready = bool(
                get_rate_limit_redis().ping()
            )
        except (RedisError, ValueError) as exc:
            # Log only the exception CLASS. Exception messages may expose
            # hostnames, usernames or other connection information.
            app_logger.warning(
                "readiness_redis_backend_unavailable",
                error_type=type(exc).__name__,
            )
            redis_ready = False

        if not redis_ready:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Service dependencies "
                    "are unavailable"
                ),
            )

    return {
        "status": "ready",
        "service": "aqlyra-rag-ai",
        "version": settings.VERSION,
        **_validated_render_revision(),
        "checks": {
            "database": "ready",
            "storage": upload_storage_status,
            # "configured" is not real-provider acceptance or a successful
            # cloud object write: it only describes the selected code path.
            # Configuration does not establish real-provider or restore acceptance.
            "artifact_storage": (
                "private_remote_configured" if settings.ARTIFACT_REMOTE_STORAGE_ENABLED
                else "ready" if local_writes_permitted()
                else "ephemeral_test_only" if artifact_writes_permitted()
                else "writes_disabled"
            ),
            # A configured private-proxy route is not a verified live
            # upload. The provider's probe and two-account E2E remain
            # independent release evidence.
            "cloud_uploads": (
                "private_proxy_configured"
                if settings.PRIVATE_OBJECT_STORAGE_ENABLED
                and settings.CLOUD_UPLOAD_PROXY_ENABLED
                else "disabled"
            ),
            # A config snapshot is NOT a successful real Tavily search.
            "public_web_research": public_web_research_status(),
            "knowledge_indexing": (
                "automatic_queue_configured"
                if settings.KNOWLEDGE_AUTO_INDEX_ENABLED
                else "manual"
            ),
            "knowledge_retrieval": (
                "lexical_only"
                if settings.KNOWLEDGE_LEXICAL_FALLBACK_ENABLED
                and settings.EMBEDDING_PROVIDER == "deterministic"
                else "hybrid_with_lexical_fallback"
                if settings.KNOWLEDGE_LEXICAL_FALLBACK_ENABLED
                else "hybrid"
            ),
            **({"redis": "ready"} if settings.RATE_LIMIT_ENABLED else {}),
        },
    }


@router.get(
    "/metrics",
    include_in_schema=False,
    dependencies=[Depends(get_current_admin)],
)
def metrics():
    return Response(
        content=render_prometheus_metrics(),
        media_type=(
            "text/plain; "
            "version=0.0.4; "
            "charset=utf-8"
        ),
        headers={
            "Cache-Control": "private, no-store",
        },
    )
