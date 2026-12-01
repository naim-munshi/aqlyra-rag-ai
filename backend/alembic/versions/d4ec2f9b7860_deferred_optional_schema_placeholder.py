"""Compatibility placeholder for the deferred Study Abroad schema.

Revision ID and ancestry are retained so existing databases stamped with
this historical revision can upgrade safely. A fresh Core database gets no
Study Abroad tables. Existing installations that already created those
tables keep them untouched; this migration never creates or drops data.
"""
revision = "d4ec2f9b7860"
down_revision = "b5e4a019dc72"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Intentionally no DDL: Study Abroad is excluded from the Core release.
    pass


def downgrade() -> None:
    # Never delete historical user data from this optional feature.
    pass
