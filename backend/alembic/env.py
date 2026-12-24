from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.config.settings import settings
from app.database.base import Base
from app.models import (
    AgentDailyUsage,
    AgentRun,
    AgentStep,
    CloudUploadIntent,
    Conversation,
    Document,
    EmailVerificationCode,
    Memory,
    MemoryEmbedding,
    Message,
    Project,
    RefreshSession,
    PasswordResetCode,
    User,
)

config = context.config

# Always use the central application configuration.
# Local development reads DATABASE_URL from .env.
# Docker reads DATABASE_URL from docker-compose.yml.
config.set_main_option(
    "sqlalchemy.url",
    (
        settings.TENANT_RLS_MIGRATION_DATABASE_URL.get_secret_value()
        if settings.TENANT_RLS_NEON_JWT_ENABLED
        else settings.DATABASE_URL
    ).replace("%", "%%"),
)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Importing the models registers their tables with Base.metadata.
_ = (
    AgentDailyUsage,
    AgentRun,
    AgentStep,
    CloudUploadIntent,
    Conversation,
    Document,
    EmailVerificationCode,
    Memory,
    MemoryEmbedding,
    Message,
    Project,
    RefreshSession,
    PasswordResetCode,
    User,
)
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations without creating a database connection."""

    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations using a live database connection."""

    connectable = engine_from_config(
        config.get_section(
            config.config_ini_section,
            {},
        ),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        if settings.TENANT_RLS_NEON_JWT_ENABLED:
            login = connection.exec_driver_sql(
                "SELECT session_user"
            ).scalar_one()
            if login != "aqlyra_migration_login":
                raise RuntimeError("Alembic requires the dedicated migration login")
            # The login is NOINHERIT. Explicitly assume only its NOLOGIN DDL
            # owner; closing this NullPool connection discards the session role.
            connection.exec_driver_sql("SET ROLE aqlyra_migration_owner")
            connection.commit()
            current_role = connection.exec_driver_sql(
                "SELECT current_user"
            ).scalar_one()
            connection.commit()
            if current_role != "aqlyra_migration_owner":
                raise RuntimeError("Could not assume the dedicated migration owner")

        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
