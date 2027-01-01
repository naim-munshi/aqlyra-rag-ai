#!/bin/sh

set -eu

# Optional startup probes are not yet wired to their own reviewed Neon
# service roles. Do not allow any of them to run against a tenant-RLS branch.
if [ "${TENANT_RLS_NEON_JWT_ENABLED:-false}" = "true" ]; then
  for probe_enabled in \
    "${AQLYRA_PRIVATE_STORAGE_PROBE_ON_BOOT:-false}" \
    "${AQLYRA_PRIVATE_STORAGE_CORS_SETUP_ON_BOOT:-false}" \
    "${AQLYRA_VISION_PROBE_ON_BOOT:-false}" \
    "${AQLYRA_KNOWLEDGE_PROVIDER_PROBE_ON_BOOT:-false}" \
    "${AQLYRA_KNOWLEDGE_OCR_PROBE_ON_BOOT:-false}"; do
    case "$probe_enabled" in
      true|TRUE|True|1)
        echo "Optional startup probes are disabled in Neon tenant-RLS mode until separately reviewed." >&2
        exit 1
        ;;
    esac
  done
fi

# Explicit one-boot synthetic S3 storage probe, OFF by default.
# Results are PRIVATE_S3_PROBE=PASS/FAIL in server logs; no user objects touched.
# Even PASS does NOT authorize turning on public uploads or artifact generation.
if [ "${AQLYRA_PRIVATE_STORAGE_PROBE_ON_BOOT:-false}" = "true" ]; then
  if python -m app.services.private_storage_probe; then
    :
  else
    echo "Private S3 probe failed; keep private file features disabled." >&2
  fi
fi

# Explicit, one-time CORS setup for authenticated, presigned browser PUT.
# Preserves all pre-existing bucket CORS rules; no document object touched.
# A failure is reported but cannot overwrite or delete existing user data.
if [ "${AQLYRA_PRIVATE_STORAGE_CORS_SETUP_ON_BOOT:-false}" = "true" ]; then
  if python -m app.services.private_cors_setup; then
    :
  else
    echo "Private S3 CORS setup failed; keep direct browser upload disabled." >&2
  fi
fi

# Optional synthetic 2x2 image -> REAL Groq vision model check.
# Do not pass user images or persist generated output.
if [ "${AQLYRA_VISION_PROBE_ON_BOOT:-false}" = "true" ]; then
  if python -m app.services.vision_provider_probe; then
    :
  else
    echo "Vision model provider check failed; investigate model access." >&2
  fi
fi

# One-time provider-backed Knowledge smoke, with NO user document reads.
if [ "${AQLYRA_KNOWLEDGE_PROVIDER_PROBE_ON_BOOT:-false}" = "true" ]; then
  if python -m app.services.knowledge_provider_probe; then
    :
  else
    echo "Knowledge provider check failed; inspect sanitized readiness logs." >&2
  fi
fi

# One-shot real scanned-page OCR test. No user documents involved.
if [ "${AQLYRA_KNOWLEDGE_OCR_PROBE_ON_BOOT:-false}" = "true" ]; then
  if python -m app.services.knowledge_ocr_probe; then
    :
  else
    echo "PDF OCR runtime probe failed; investigate before enabling uploads." >&2
  fi
fi

# Free external staging uses a separate, explicitly reviewed schema migration
# step. Never perform CREATE EXTENSION or Alembic writes on container boot.
# Default remains 'auto' for existing local/Docker-compose workflows.
RUN_DB_MIGRATIONS=true
case "${DATABASE_MIGRATION_MODE:-auto}" in
  manual)
    echo "Database migrations intentionally disabled at startup."
    RUN_DB_MIGRATIONS=false
    if [ "${TENANT_RLS_NEON_JWT_ENABLED:-false}" != "true" ]; then
      exec "$@"
    fi
    ;;
  auto)
    if [ "${TENANT_RLS_NEON_JWT_ENABLED:-false}" = "true" ]; then
      echo "Neon tenant RLS requires DATABASE_MIGRATION_MODE=manual until the existing-object ownership plan is approved." >&2
      exit 1
    fi
    ;;
  *)
    echo "Invalid DATABASE_MIGRATION_MODE; expected auto or manual" >&2
    exit 1
    ;;
esac

echo "Waiting for PostgreSQL and verifying pgvector..."

python - <<'PY'
import os
import time

from sqlalchemy import create_engine, text

from app.config.settings import settings


neon_rls = settings.TENANT_RLS_NEON_JWT_ENABLED
database_url = (
    settings.TENANT_RLS_MIGRATION_DATABASE_URL.get_secret_value()
    if neon_rls
    else settings.DATABASE_URL
)
if neon_rls and os.getenv("DATABASE_MIGRATION_MODE", "auto").strip().lower() != "manual":
    raise RuntimeError("Neon tenant RLS requires manual migration mode")

max_attempts = 30

for attempt in range(1, max_attempts + 1):
    engine = None
    try:
        engine = create_engine(
            database_url,
            pool_pre_ping=True,
            isolation_level="AUTOCOMMIT",
            hide_parameters=neon_rls,
        )
        with engine.connect() as connection:
            if neon_rls:
                session_login = connection.execute(
                    text("SELECT session_user")
                ).scalar_one()
                if session_login != "aqlyra_migration_login":
                    raise RuntimeError("Neon startup probe requires the migration login")
                connection.exec_driver_sql("SET ROLE aqlyra_migration_owner")
                current_role = connection.execute(
                    text("SELECT current_user")
                ).scalar_one()
                if current_role != "aqlyra_migration_owner":
                    raise RuntimeError("Neon migration role could not be assumed")
                vector_ready = connection.execute(text(
                    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_extension WHERE extname='vector')"
                )).scalar_one()
                connection.exec_driver_sql("RESET ROLE")
                if not vector_ready:
                    raise RuntimeError("pgvector must be provisioned by a reviewed operator before Neon RLS startup")
            else:
                connection.execute(text(
                    "CREATE EXTENSION IF NOT EXISTS vector"
                ))
        print("PostgreSQL connection ready; pgvector extension available.")
        break
    except Exception as exc:
        if attempt == max_attempts:
            raise RuntimeError("PostgreSQL readiness/extension check failed") from exc
        print(f"PostgreSQL is not ready (attempt {attempt}/{max_attempts}).")
        time.sleep(2)
    finally:
        if engine is not None:
            engine.dispose()
PY

if [ "$RUN_DB_MIGRATIONS" = "true" ]; then
  echo "Applying Alembic migrations..."
  alembic upgrade head
else
  echo "Alembic upgrade skipped; a reviewed operator migration is required."
fi

echo "Starting backend..."

exec "$@"
