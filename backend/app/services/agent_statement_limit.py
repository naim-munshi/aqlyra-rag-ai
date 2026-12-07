"""Apply a request-specific PostgreSQL statement cap inside the current transaction."""

from sqlalchemy import text
from sqlalchemy.orm import Session


_SET_LOCAL_STATEMENT_LIMIT = text("""
    SELECT pg_catalog.set_config(
        'statement_timeout',
        CAST(
            CASE WHEN setting::integer > 0
                THEN LEAST(setting::integer, :milliseconds)
                ELSE :milliseconds
            END AS text
        ),
        true
    )
    FROM pg_catalog.pg_settings
    WHERE name = 'statement_timeout'
""")


def cap_agent_statements(db: Session, *, milliseconds: int) -> None:
    """Reduce (never relax) the transaction's server-side statement timeout."""
    if milliseconds < 1:
        raise ValueError("Statement limit must be at least one millisecond")
    if db.get_bind().dialect.name != "postgresql":
        return
    db.execute(_SET_LOCAL_STATEMENT_LIMIT, {"milliseconds": milliseconds}).scalar_one()
