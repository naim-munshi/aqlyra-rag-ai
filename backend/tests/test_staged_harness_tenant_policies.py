"""Validate staging-only Harness policies using synthetic rows and rolled-back SQL."""
from datetime import date
from pathlib import Path

from sqlalchemy import func, insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.models.agent_trace import AgentDailyUsage, AgentRun, AgentStep
from app.models.user import User
from conftest import test_engine

_POLICY = (
    Path(__file__).resolve().parents[1]
    / "security" / "rls" / "harness_tenant_policies.sql"
)


def test_staged_harness_reads_and_usage_are_scoped_to_current_tenant() -> None:
    assert test_engine.url.database.endswith("_test")
    with test_engine.connect() as conn:
        tx = conn.begin()
        try:
            conn.exec_driver_sql(
                "CREATE ROLE aqlyra_tenant_runtime NOLOGIN NOBYPASSRLS NOINHERIT"
            )
            conn.exec_driver_sql("GRANT USAGE ON SCHEMA public TO aqlyra_tenant_runtime")
            for sql in _POLICY.read_text(encoding="utf-8").split(";"):
                if sql.strip():
                    conn.exec_driver_sql(sql)

            for owner in ("fixture-alice", "fixture-ben"):
                conn.execute(insert(User).values(
                    id=owner, username=owner, email=f"{owner}@example.invalid",
                    hashed_password="unused-for-sql-fixture", is_active=True,
                ))
                conn.execute(insert(AgentRun).values(
                    id=owner, trace_id=f"trace-{owner}", user_id=owner,
                    question_redacted="Synthetic example",
                ))
                conn.execute(insert(AgentStep).values(
                    id=owner, run_id=owner, step_index=0, step_type="synthetic",
                ))
                conn.execute(insert(AgentDailyUsage).values(
                    id=owner, user_id=owner, usage_date=date(2026, 1, 1),
                ))

            conn.exec_driver_sql("SET LOCAL ROLE aqlyra_tenant_runtime")
            assert conn.execute(text(
                "SELECT rolbypassrls FROM pg_roles WHERE rolname=current_user"
            )).scalar_one() is False
            for model in (AgentRun, AgentStep, AgentDailyUsage):
                assert conn.execute(select(func.count()).select_from(model)).scalar_one() == 0

            for owner, other in (
                ("fixture-alice", "fixture-ben"),
                ("fixture-ben", "fixture-alice"),
            ):
                tenant_scope = conn.begin_nested()
                try:
                    conn.execute(
                        text("SELECT set_config('aqlyra.tenant_user_id', :tenant, true)"),
                        {"tenant": owner},
                    )
                    for model in (AgentRun, AgentStep, AgentDailyUsage):
                        assert conn.execute(select(model.id)).scalars().all() == [owner]
                        assert conn.execute(
                            select(model.id).where(model.id == other)
                        ).scalar_one_or_none() is None

                    stmt = pg_insert(AgentDailyUsage).values(
                        id=f"unused-upsert-id-{owner}", user_id=owner,
                        usage_date=date(2026, 1, 1), request_count=1,
                    )
                    conn.execute(stmt.on_conflict_do_update(
                        constraint="uq_agent_daily_usage_user_date",
                        set_={"request_count": AgentDailyUsage.request_count + 1},
                    ))
                    assert conn.execute(
                        select(AgentDailyUsage.request_count)
                    ).scalar_one() == 1
                finally:
                    tenant_scope.rollback()

                for model in (AgentRun, AgentStep, AgentDailyUsage):
                    assert conn.execute(
                        select(func.count()).select_from(model)
                    ).scalar_one() == 0
        finally:
            tx.rollback()
