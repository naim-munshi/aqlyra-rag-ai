import os
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.services.agent_statement_limit import cap_agent_statements


def test_non_postgres_does_not_execute_timeout_sql():
    session = Mock()
    session.get_bind.return_value.dialect.name = "sqlite"
    cap_agent_statements(session, milliseconds=50)
    session.execute.assert_not_called()


def test_zero_would_disable_timeout_so_it_is_rejected():
    session = Mock()
    with pytest.raises(ValueError, match="at least one millisecond"):
        cap_agent_statements(session, milliseconds=0)
    session.execute.assert_not_called()


def test_postgres_statement_limit_times_out_and_resets_after_rollback():
    url = os.environ.get("AGENT_TIMEOUT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("requires a disposable local PostgreSQL database")
    parsed = make_url(url)
    if (
        parsed.get_backend_name() != "postgresql"
        or parsed.database != "aqlyra_agent_timeout_test"
        or parsed.host not in {"127.0.0.1", "::1"}
        or parsed.query
    ):
        pytest.fail("refusing to run the timeout acceptance test outside local disposable PostgreSQL")
    engine = create_engine(url, pool_size=1, max_overflow=0)
    try:
        with engine.connect() as connection:
            connection.execute(text("SET statement_timeout = '150ms'"))
            connection.commit()
            with Session(bind=connection) as session:
                cap_agent_statements(session, milliseconds=200)
                assert session.scalar(text("SHOW statement_timeout")) == "150ms"
                cap_agent_statements(session, milliseconds=40)
                assert session.scalar(text("SHOW statement_timeout")) == "40ms"
                with pytest.raises(DBAPIError) as error:
                    session.execute(text("SELECT pg_sleep(0.5)"))
                assert error.value.orig.sqlstate == "57014"
                session.rollback()
                assert session.scalar(text("SHOW statement_timeout")) == "150ms"
                cap_agent_statements(session, milliseconds=30)
                session.commit()
                assert session.scalar(text("SHOW statement_timeout")) == "150ms"
    finally:
        engine.dispose()
