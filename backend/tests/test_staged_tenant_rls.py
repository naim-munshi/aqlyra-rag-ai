"""RLS acceptance on a disposable PostgreSQL test database only.

All DDL and synthetic rows are contained in ONE SQL transaction and rolled
back, including CREATE ROLE and policy changes. No production connection.
"""
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from conftest import test_engine
from app.database.base import Base
from app.database.role_guard import NEON_PROVIDER_SQL, TENANT_COVERAGE_SQL
from datetime import date, datetime, timezone


_SCOPED_TABLES = (
    "users",
    "documents",
    "conversations",
    "projects",
    "memories",
    "cloud_upload_intents",
    "study_cases",
    "document_units",
    "document_chunks",
    "embedding_records",
    "memory_embeddings",
    "messages",
    "conversation_documents",
    "message_attachments",
    "study_case_documents",
    "study_research_reports",
    "study_universities",
    "agent_runs",
    "agent_steps",
    "agent_daily_usage",
)

_POLICY_PATH = (
    Path(__file__).resolve().parents[1]
    / "security" / "rls" / "tenant_runtime_policies.sql"
)


def test_tenant_rls_denies_missing_context_and_cross_user_reads_or_writes() -> None:
    assert test_engine.url.database.endswith("_test"), (
        "RLS acceptance must not run against a production database"
    )
    script = _POLICY_PATH.read_text(encoding="utf-8")
    assert script.count("CREATE POLICY aqlyra_tenant_scope") == 20
    assert "GRANT ALL" not in script
    assert "aqlyra.tenant_user_id" not in script
    assert script.count("aqlyra_identity.current_tenant()") >= 20
    assert "GRANT USAGE ON SCHEMA public TO aqlyra_tenant_runtime" in script
    executable_sql = "\n".join(
        line for line in script.splitlines()
        if not line.lstrip().startswith("--")
    )
    assert "BYPASSRLS" not in executable_sql.replace("NOBYPASSRLS", "")

    # Local policy tests provide a deliberately untrusted auth.user_id() shim.
    # This validates policy wiring only; native Ed25519/JWK verification is
    # covered by the opt-in direct-Neon provider test, never by this GUC shim.
    with test_engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql("CREATE ROLE aqlyra_tenant_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS")
            connection.exec_driver_sql("CREATE SCHEMA auth")
            connection.exec_driver_sql("""
                CREATE FUNCTION auth.user_id() RETURNS text
                LANGUAGE sql STABLE
                AS $$ SELECT NULLIF(current_setting('aqlyra.test_tenant_user_id', true), '') $$
            """)
            connection.exec_driver_sql("""
                CREATE FUNCTION auth.jwt_session_init(token text) RETURNS void
                LANGUAGE plpgsql VOLATILE
                AS $$ BEGIN PERFORM pg_catalog.set_config('aqlyra.test_tenant_user_id', token, true); END; $$
            """)
            connection.exec_driver_sql("CREATE SCHEMA aqlyra_identity")
            connection.exec_driver_sql("GRANT USAGE ON SCHEMA auth, aqlyra_identity TO aqlyra_tenant_runtime")
            connection.exec_driver_sql("GRANT EXECUTE ON FUNCTION auth.user_id(), auth.jwt_session_init(text) TO aqlyra_tenant_runtime")
            connection.exec_driver_sql("""
                CREATE FUNCTION aqlyra_identity.current_tenant() RETURNS text
                LANGUAGE sql STABLE SECURITY INVOKER
                SET search_path=pg_catalog,auth,pg_temp
                AS $$ SELECT auth.user_id() $$
            """)
            connection.exec_driver_sql("GRANT EXECUTE ON FUNCTION aqlyra_identity.current_tenant() TO aqlyra_tenant_runtime")
            for statement in script.split(";"):
                if statement.strip():
                    connection.exec_driver_sql(statement)

            # The policy shim must never qualify as the native provider.
            assert connection.exec_driver_sql(NEON_PROVIDER_SQL).scalar_one() is False

            def coverage():
                return connection.exec_driver_sql(TENANT_COVERAGE_SQL).scalar_one()

            assert coverage() is True
            # Connection admission runs before the tenant role switch.
            connection.exec_driver_sql("CREATE ROLE aqlyra_api_login LOGIN NOINHERIT NOBYPASSRLS")
            connection.exec_driver_sql("GRANT aqlyra_api_login TO CURRENT_USER")
            with connection.begin_nested() as probe:
                connection.exec_driver_sql("SET LOCAL ROLE aqlyra_api_login")
                assert connection.exec_driver_sql(
                    "SELECT has_schema_privilege(current_user, 'aqlyra_identity', 'USAGE')"
                ).scalar_one() is False
                assert coverage() is True
                probe.rollback()
            for table in _SCOPED_TABLES:
                for drift in (
                    f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY",
                    f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY",
                    f"DROP POLICY aqlyra_tenant_scope ON public.{table}",
                    f"CREATE POLICY extra ON public.{table} FOR SELECT TO PUBLIC USING (true)",
                    f"CREATE POLICY extra ON public.{table} TO aqlyra_tenant_runtime USING (true)",
                    f"ALTER POLICY aqlyra_tenant_scope ON public.{table} USING (true) WITH CHECK (true)",
                ):
                    with connection.begin_nested() as probe:
                        connection.exec_driver_sql(drift)
                        assert coverage() is False, drift
                        probe.rollback()
            assert coverage() is True

            for who in ("test-tenant-one", "test-tenant-two"):
                connection.execute(
                    text("""
                        INSERT INTO public.users
                            (id, email, username, hashed_password,
                             is_active, auth_epoch, created_at, updated_at)
                        VALUES (:id, :email, :username, 'not-a-real-hash',
                                true, 0, now(), now())
                    """),
                    {
                        "id": who,
                        "email": who + "@example.invalid",
                        "username": who,
                    },
                )
                connection.execute(
                    text("""
                        INSERT INTO public.conversations
                            (id, user_id, title, mode, is_pinned,
                             created_at, updated_at)
                        VALUES (:id, :owner, 'Synthetic private chat',
                                'normal', false, now(), now())
                    """),
                    {"id": "conversation-" + who, "owner": who},
                )
                connection.execute(
                    text("""
                        INSERT INTO public.messages
                            (id, conversation_id, role, mode, content, created_at)
                        VALUES (:id, :conversation_id, 'user', 'normal',
                                'synthetic - no customer data', now())
                    """),
                    {"id": "message-" + who,
                     "conversation_id": "conversation-" + who},
                )
                connection.execute(
                    text("""
                        INSERT INTO public.memories
                            (id, user_id, kind, content, normalized_content,
                             importance, confidence, is_active,
                             created_at, updated_at)
                        VALUES (:id, :owner, 'fact', 'synthetic',
                                'synthetic', 0.5, 1.0, true, now(), now())
                    """),
                    {"id": "memory-" + who, "owner": who},
                )

                # Core inserts use model defaults and remain inside the rollback.
                for table, values in (
                    ("projects", {"id": "project-" + who, "user_id": who, "name": "synthetic", "mode": "normal"}),
                    ("documents", {"id": "doc-" + who, "user_id": who,
                                   "original_filename": "synthetic.txt", "stored_filename": who + ".txt",
                                   "storage_path": "synthetic/" + who, "content_type": "text/plain",
                                   "file_extension": "txt", "file_size": 10, "checksum_sha256": "a" * 64}),
                    ("document_units", {"id": "unit-" + who, "document_id": "doc-" + who,
                                        "unit_index": 0, "unit_type": "text", "source_label": "synthetic",
                                        "content": "synthetic", "content_hash": "b" * 64}),
                    ("document_chunks", {"id": "chunk-" + who, "document_id": "doc-" + who,
                                         "document_unit_id": "unit-" + who, "chunk_index": 0,
                                         "source_label": "synthetic", "content": "synthetic",
                                         "embedding_content": "synthetic", "content_hash": "b" * 64}),
                    ("embedding_records", {"id": "vector-" + who, "chunk_id": "chunk-" + who,
                                           "provider_name": "synthetic", "model_name": "synthetic",
                                           "embedding": [1.0] + [0.0] * 383, "content_hash": "b" * 64}),
                    ("memory_embeddings", {"id": "memory-vector-" + who, "memory_id": "memory-" + who,
                                           "provider_name": "synthetic", "model_name": "synthetic",
                                           "embedding": [1.0] + [0.0] * 383, "content_hash": "c" * 64}),
                    ("conversation_documents", {"conversation_id": "conversation-" + who,
                                                "document_id": "doc-" + who}),
                    ("message_attachments", {"id": "attachment-" + who, "message_id": "message-" + who,
                                             "document_id": "doc-" + who}),
                    ("cloud_upload_intents", {"id": "intent-" + who, "user_id": who,
                                              "object_key": "synthetic/" + who, "original_filename": "synthetic.txt",
                                              "content_type": "text/plain", "expected_size": 10,
                                              "expected_sha256": "a" * 64, "document_id": "doc-" + who,
                                              "expires_at": datetime(2027, 1, 1, tzinfo=timezone.utc).replace(tzinfo=None)}),
                    ("study_cases", {"id": "case-" + who, "user_id": who, "nationality": "synthetic",
                                     "residence_country": "synthetic", "destination_country": "synthetic",
                                     "degree_level": "synthetic", "study_field": "synthetic", "intake": "synthetic"}),
                    ("study_case_documents", {"case_id": "case-" + who, "document_id": "doc-" + who,
                                              "checklist_key": "synthetic"}),
                    ("study_research_reports", {"id": "report-" + who, "case_id": "case-" + who,
                                                "topic": "synthetic", "question": "synthetic",
                                                "answer": "synthetic", "sources": []}),
                    ("study_universities", {"id": "university-" + who, "case_id": "case-" + who,
                                            "name": "synthetic", "program": "synthetic",
                                            "program_url": "https://example.invalid"}),
                    ("agent_runs", {"id": "run-" + who, "trace_id": "trace-" + who,
                                    "user_id": who, "question_redacted": "synthetic"}),
                    ("agent_steps", {"id": "step-" + who, "run_id": "run-" + who,
                                     "step_index": 0, "step_type": "synthetic"}),
                    ("agent_daily_usage", {"id": "usage-" + who, "user_id": who,
                                           "usage_date": date(2026, 1, 1)}),
                ):
                    connection.execute(Base.metadata.tables[table].insert().values(**values))

            # The test database operator grants its role temporarily; the deployable
            # SQL never grants the tenant role to the migration/database owner.
            connection.exec_driver_sql("GRANT aqlyra_tenant_runtime TO CURRENT_USER")
            # Exercise the actual non-owner role; owner/BYPASSRLS tests are invalid.
            connection.exec_driver_sql(
                "SET LOCAL ROLE aqlyra_tenant_runtime"
            )
            assert connection.execute(text(
                "SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )).scalar_one() is False

            assert coverage() is True

            # No authenticated actor context -> fail closed.
            connection.execute(text(
                "SELECT set_config('aqlyra.test_tenant_user_id', '', true)"
            ))
            for table in _SCOPED_TABLES:
                assert connection.execute(
                    text("SELECT count(*) FROM public." + table)
                ).scalar_one() == 0
            for table in ("refresh_sessions", "password_reset_codes", "email_verification_codes"):
                assert connection.execute(text(
                    "SELECT has_table_privilege(current_user, :table, 'SELECT')"
                ), {"table": "public." + table}).scalar_one() is False

            # Tenant one sees only their records, including child messages.
            connection.execute(text(
                "SELECT set_config('aqlyra.test_tenant_user_id', "
                "'test-tenant-one', true)"
            ))
            for table in _SCOPED_TABLES:
                assert connection.execute(
                    text("SELECT count(*) FROM public." + table)
                ).scalar_one() == 1

            # Compare primary keys, since count=1 also passes for a swapped owner.
            def visible_keys():
                result = {}
                for table in _SCOPED_TABLES:
                    model = Base.metadata.tables[table]
                    result[table] = tuple(connection.execute(
                        select(*model.primary_key.columns)
                    ).one())
                return result

            first_keys = visible_keys()
            assert first_keys["users"] == ("test-tenant-one",)

            # An explicit attempt to UPDATE the other tenant silently affects no row.
            other = connection.execute(text(
                "UPDATE public.conversations SET title = 'bad' "
                "WHERE id = 'conversation-test-tenant-two'"
            ))
            assert other.rowcount == 0

            # WITH CHECK rejects writes forged with another tenant's user_id.
            connection.exec_driver_sql("SAVEPOINT rls_expected_reject")
            with pytest.raises(DBAPIError):
                connection.execute(text(
                    "INSERT INTO public.conversations "
                    "(id, user_id, title, mode, is_pinned, "
                    "created_at, updated_at) "
                    "VALUES ('forged-rls', 'test-tenant-two', 'forged', "
                    "'normal', false, now(), now())"
                ))
            connection.exec_driver_sql(
                "ROLLBACK TO SAVEPOINT rls_expected_reject"
            )
            connection.exec_driver_sql("RELEASE SAVEPOINT rls_expected_reject")

            # Existing foreign keys alone allow linking another tenant's project.
            for name, statement in (
                ("project", "UPDATE public.conversations SET project_id = 'project-test-tenant-two' "
                            "WHERE id = 'conversation-test-tenant-one'"),
                ("upload", "UPDATE public.cloud_upload_intents SET document_id = 'doc-test-tenant-two' "
                           "WHERE id = 'intent-test-tenant-one'"),
                ("chunk", "UPDATE public.document_chunks SET document_unit_id = 'unit-test-tenant-two' "
                          "WHERE id = 'chunk-test-tenant-one'"),
                ("memory", "UPDATE public.memories SET source_message_id = 'message-test-tenant-two' "
                           "WHERE id = 'memory-test-tenant-one'"),
                ("attachment", "UPDATE public.message_attachments SET document_id = 'doc-test-tenant-two' "
                               "WHERE id = 'attachment-test-tenant-one'"),
                ("agent", "UPDATE public.agent_steps SET run_id = 'run-test-tenant-two' "
                          "WHERE id = 'step-test-tenant-one'"),
            ):
                with connection.begin_nested() as savepoint:
                    with pytest.raises(DBAPIError) as rejected:
                        connection.execute(text(statement))
                    assert getattr(rejected.value.orig, "sqlstate", None) == "42501", name
                    savepoint.rollback()

            # Change the transaction-local actor only for test assertion.
            connection.execute(text(
                "SELECT set_config('aqlyra.test_tenant_user_id', "
                "'test-tenant-two', true)"
            ))
            for table in _SCOPED_TABLES:
                assert connection.execute(text("SELECT count(*) FROM public." + table)).scalar_one() == 1
            second_keys = visible_keys()
            assert second_keys["users"] == ("test-tenant-two",)
            for table in _SCOPED_TABLES:
                assert first_keys[table] != second_keys[table], table
            assert connection.execute(text(
                "SELECT id FROM public.conversations"
            )).scalar_one() == "conversation-test-tenant-two"
        finally:
            # Rolls back synthetic rows, policies, grants, and the test role.
            transaction.rollback()
