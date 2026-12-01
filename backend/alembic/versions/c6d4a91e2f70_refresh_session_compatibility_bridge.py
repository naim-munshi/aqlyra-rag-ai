"""Repair the production refresh-session schema after legacy Agent Harness heads.

Revision ID: c6d4a91e2f70
Revises: f6a9b2c4d8e1

The deployed release line stamped f6a9b2c4d8e1 before persistent refresh
sessions were introduced. This forward-only bridge creates the table for
that existing database. Fresh databases reach the same schema through this
revision after the Agent Harness migration.

If a table with this name already exists, verify its contract and fail closed
on partial/incompatible schemas instead of overwriting persisted sessions.
"""
from alembic import op
import sqlalchemy as sa


revision = "c6d4a91e2f70"
down_revision = "f6a9b2c4d8e1"
branch_labels = None
depends_on = None


_TABLE = "refresh_sessions"
_EXPECTED_COLUMNS = {
    "session_id",
    "generation",
    "user_id",
    "jti_hash",
    "issued_at",
    "expires_at",
    "consumed_at",
    "revoked_at",
}


def _create_table() -> None:
    op.create_table(
        _TABLE,
        sa.Column("session_id", sa.String(length=36), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("jti_hash", sa.String(length=64), nullable=False),
        sa.Column("issued_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("consumed_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("session_id", "generation"),
        sa.UniqueConstraint("jti_hash", name="uq_refresh_sessions_jti_hash"),
    )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table(_TABLE):
        _create_table()
        inspector = sa.inspect(bind)
    else:
        columns = {column["name"] for column in inspector.get_columns(_TABLE)}
        missing = _EXPECTED_COLUMNS - columns
        if missing:
            raise RuntimeError(
                "Existing refresh_sessions table is incomplete; "
                f"missing columns: {', '.join(sorted(missing))}"
            )

    primary_key = inspector.get_pk_constraint(_TABLE).get("constrained_columns") or []
    if primary_key != ["session_id", "generation"]:
        raise RuntimeError("Existing refresh_sessions primary key is incompatible")

    unique_constraints = inspector.get_unique_constraints(_TABLE)
    if not any(
        set(item.get("column_names") or []) == {"jti_hash"}
        for item in unique_constraints
    ):
        raise RuntimeError("Existing refresh_sessions JTI uniqueness is missing")

    foreign_keys = inspector.get_foreign_keys(_TABLE)
    if not any(
        item.get("constrained_columns") == ["user_id"]
        and item.get("referred_table") == "users"
        and item.get("referred_columns") == ["id"]
        and (item.get("options") or {}).get("ondelete") == "CASCADE"
        for item in foreign_keys
    ):
        raise RuntimeError("Existing refresh_sessions user ownership FK is missing")

    indexes = {item["name"]: item for item in inspector.get_indexes(_TABLE)}
    expected_indexes = {
        "ix_refresh_sessions_user_id": ["user_id"],
        "ix_refresh_sessions_user_expires": ["user_id", "expires_at"],
    }
    for name, columns in expected_indexes.items():
        existing = indexes.get(name)
        if existing is None:
            op.create_index(name, _TABLE, columns)
        elif existing.get("column_names") != columns:
            raise RuntimeError(f"Existing refresh-session index {name} is incompatible")


def downgrade() -> None:
    raise RuntimeError(
        "Refresh sessions contain active authentication state; "
        "restore from a reviewed backup instead of downgrading"
    )
