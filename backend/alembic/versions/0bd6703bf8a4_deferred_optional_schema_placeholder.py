"""Compatibility placeholder for deferred Study Abroad program-fit columns.

Keep this historical revision in the linear Alembic chain. New Core databases
do not receive optional Study Abroad columns. Databases that already applied
the former implementation retain their existing schema without modification.
"""
revision = "0bd6703bf8a4"
down_revision = "d4ec2f9b7860"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Intentionally no DDL: Study Abroad is excluded from the Core release.
    pass


def downgrade() -> None:
    # Preserve any pre-existing data and schema.
    pass
