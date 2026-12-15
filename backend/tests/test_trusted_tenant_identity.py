"""Real PostgreSQL disposable proof of a signed tenant identity boundary."""
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.database.tenant_assertion import sign_tenant_assertion
from conftest import test_engine


RLS = Path(__file__).resolve().parents[1] / "security" / "rls"
# Synthetic fixture key, never a production credential.
KEY = b"disposable-ci-only-tenant-assertion-key-32"
UNSIGNED = "NULLIF(current_setting('aqlyra.tenant_user_id', true), '')"
# Uncorrelated scalar subquery: PostgreSQL can use an InitPlan for the
# statement-stable verifier, rather than evaluating HMAC for each row.
# Never cache identity outside a statement or trust an unsigned GUC.
SIGNED = "(SELECT aqlyra_identity.current_tenant())"


def install_signed_fixture(connection, one, two, key=KEY, *, identity_sql=None):
    # Reuse the canonical 20 policies. Swap the identity expression and
    # optimize the chunk policy only after its same-document unit FK is
    # installed and validated by the signed fixture DDL below.
    source = (RLS / "tenant_runtime_policies.sql").read_text()
    assert source.count("CREATE POLICY aqlyra_tenant_scope") == 20
    statements = source.split(";")
    policies = []
    for statement in statements:
        if "CREATE POLICY aqlyra_tenant_scope" in statement:
            assert UNSIGNED in statement
            policy = statement.replace(UNSIGNED, SIGNED)
            if "ON public.document_chunks FOR ALL" in policy:
                original = (
                    "EXISTS (SELECT 1 FROM public.documents d WHERE d.id = document_chunks.document_id "
                    f"AND d.user_id = {SIGNED}) AND (document_unit_id IS NULL OR EXISTS "
                    "(SELECT 1 FROM public.document_units u WHERE u.id = document_chunks.document_unit_id "
                    "AND u.document_id = document_chunks.document_id))"
                )
                assert policy.count(original) == 2
                # Non-null document_id; both predicates select exactly the
                # authorized document set. The validated composite FK ensures
                # any non-null unit references that same document.
                policy = policy.replace(original,
                    f"document_chunks.document_id IN (SELECT d.id FROM public.documents d WHERE d.user_id = {SIGNED})")
            elif "ON public.document_units FOR ALL" in policy:
                original = (
                    "EXISTS (SELECT 1 FROM public.documents d WHERE d.id = document_id "
                    f"AND d.user_id = {SIGNED})"
                )
                assert policy.count(original) == 2
                policy = policy.replace(original,
                    f"document_units.document_id IN (SELECT d.id FROM public.documents d WHERE d.user_id = {SIGNED})")
            elif "ON public.embedding_records FOR ALL" in policy:
                original = (
                    "EXISTS (SELECT 1 FROM public.document_chunks c JOIN public.documents d "
                    "ON d.id = c.document_id WHERE c.id = embedding_records.chunk_id "
                    f"AND d.user_id = {SIGNED})"
                )
                assert policy.count(original) == 2
                # Keep both nested RLS relations and explicit signed subject.
                # Only decorrelate the membership lookup; no new authority.
                policy = policy.replace(original,
                    "embedding_records.chunk_id IN (SELECT c.id FROM public.document_chunks c "
                    f"JOIN public.documents d ON d.id=c.document_id WHERE d.user_id = {SIGNED})")
            policies.append(policy)
        elif statement.strip():
            connection.exec_driver_sql(statement)
    connection.exec_driver_sql(
        (RLS / "trusted_tenant_identity.sql").read_text() if identity_sql is None else identity_sql
    )
    connection.execute(text(
        "INSERT INTO aqlyra_identity.signing_key(singleton,secret) VALUES(true,:key)"
    ), {"key": key})
    for statement in policies:
        connection.exec_driver_sql(statement)
    for user in (one, two):
        connection.execute(text(
            "INSERT INTO public.users (id,email,username,hashed_password,is_active,"
            "auth_epoch,created_at,updated_at) VALUES "
            "(:id,:email,:id,'synthetic',true,0,now(),now())"
        ), {"id": user, "email": user + "@example.invalid"})
        connection.execute(text(
            "INSERT INTO public.conversations (id,user_id,title,mode,is_pinned,created_at,updated_at) "
            "VALUES (:id,:owner,\'synthetic\',\'normal\',false,now(),now())"
        ), {"id": "conversation-" + user, "owner": user})
    connection.exec_driver_sql(
        "CREATE TABLE IF NOT EXISTS public.alembic_version (version_num varchar(32) NOT NULL)"
    )
    tables = connection.execute(text(
        "SELECT tablename FROM pg_policies WHERE schemaname='public' "
        "AND policyname='aqlyra_tenant_scope'"
    )).scalars().all()
    assert len(tables) == 20
    for table in tables:
        identifier = connection.dialect.identifier_preparer.quote(table)
        connection.exec_driver_sql("ALTER TABLE public." + identifier + " FORCE ROW LEVEL SECURITY")


def test_transient_non_superuser_definer_creator_leaves_strict_owner_graph():
    """Model Neon PG16+ creator memberships without relaxing the strict audit.

    The role lifecycle itself runs as a non-superuser CREATEROLE installer.
    The existing canonical fixture DDL still runs as the CI database owner.
    No provider mutation or production acceptance is inferred.
    """
    import json
    from evaluation.rls_bootstrap_candidate import (
        DEFINER_OWNERS, prepare_definer_owners, finish_definer_owners,
    )

    assert test_engine.url.database.endswith("_test")
    operator = "aqlyra_boot_operator_" + uuid4().hex
    one, two = str(uuid4()), str(uuid4())
    canonical = (RLS / "trusted_tenant_identity.sql").read_text()
    audit = (RLS / "tenant_isolation_catalog_audit.sql").read_text()
    with test_engine.connect() as raw:
        with raw.begin() as transaction:
            try:
                raw.exec_driver_sql("CREATE ROLE " + operator +
                                    " LOGIN NOINHERIT CREATEROLE NOSUPERUSER NOCREATEDB NOREPLICATION NOBYPASSRLS")
                database = raw.dialect.identifier_preparer.quote(test_engine.url.database)
                raw.exec_driver_sql("GRANT CREATE ON DATABASE " + database + " TO " + operator)
                raw.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION " + operator)
                creator, identity_sql = prepare_definer_owners(raw, canonical)
                # Show that the temporary installer actually can create a
                # schema and transfer definer-function ownership without superuser.
                scratch = "aqlyra_boot_scratch_" + uuid4().hex
                for name in DEFINER_OWNERS:
                    raw.exec_driver_sql("CREATE SCHEMA " + scratch + " AUTHORIZATION " + name)
                    raw.exec_driver_sql("CREATE FUNCTION " + scratch +
                                        ".proof() RETURNS integer LANGUAGE sql SECURITY DEFINER "
                                        "SET search_path=pg_catalog,pg_temp AS 'SELECT 1'")
                    raw.exec_driver_sql("ALTER FUNCTION " + scratch + ".proof() OWNER TO " + name)
                    actual = raw.execute(text(
                        "SELECT pg_catalog.pg_get_userbyid(p.proowner) FROM pg_catalog.pg_proc p"
                        " JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace"
                        " WHERE n.nspname=:schema AND p.proname='proof'"
                    ), {"schema": scratch}).scalar_one()
                    assert actual == name
                    raw.exec_driver_sql("DROP FUNCTION " + scratch + ".proof()")
                    raw.exec_driver_sql("DROP SCHEMA " + scratch)
                raw.exec_driver_sql("RESET SESSION AUTHORIZATION")
                install_signed_fixture(raw, one, two, identity_sql=identity_sql)
                raw.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION " + operator)
                finish_definer_owners(raw, creator)
                assert raw.execute(text(
                    "SELECT count(*) FROM pg_catalog.pg_auth_members m"
                    " JOIN pg_catalog.pg_roles t ON t.oid=m.roleid"
                    " WHERE t.rolname=ANY(:owners)"
                ), {"owners": list(DEFINER_OWNERS)}).scalar_one() == 0
                raw.exec_driver_sql("RESET SESSION AUTHORIZATION")
                raw.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
                report = raw.execute(text(audit)).mappings().one()
                assert report["trusted_catalog_shape_met"] is True, dict(report)
                assert report["isolated_metrics_function_candidates"] == 2
                assert report["isolated_queue_function_candidates"] == 2
                assert report["isolated_quota_function_candidates"] == 1
                assert report["production_approved"] is False
                raw.exec_driver_sql("SET LOCAL ROLE aqlyra_tenant_runtime")
                assert raw.execute(text("SELECT aqlyra_identity.current_tenant()")).scalar_one() is None
                assert raw.execute(text("SELECT count(*) FROM public.users")).scalar_one() == 0
                print("RLS_TRANSIENT_CREATOR_EVIDENCE " + json.dumps({
                    "non_superuser_creator_lifecycle": True,
                    "temporary_owner_grants_removed": True,
                    "bootstrap_role_removed": True,
                    "strict_catalog_pass": True,
                    "unbound_tenant_denied": True,
                    "provider_remediation_proven": False,
                    "production_approved": False,
                }, sort_keys=True), flush=True)
            finally:
                transaction.rollback()


def test_transient_creator_rotates_existing_owner_graph_without_object_drift():
    """Existing synthetic role graph, real non-superuser role rotation.

    CI initially builds the schema as its superuser, then transfers only its
    disposable public tables/schema and crypto schema to the non-superuser
    operator. Rotation itself must succeed without superuser.
    """
    import json
    import re
    from evaluation.rls_bootstrap_candidate import (
        DEFINER_OWNERS, rotate_existing_definer_owners, projected_api_audit,
        verify_rotation_delta,
    )

    assert test_engine.url.database.endswith("_test")
    operator = "aqlyra_boot_operator_" + uuid4().hex
    canonical = (RLS / "trusted_tenant_identity.sql").read_text()
    audit = (RLS / "tenant_isolation_catalog_audit.sql").read_text()
    one, two = str(uuid4()), str(uuid4())
    with test_engine.connect() as raw:
        transaction = raw.begin()
        try:
            raw.exec_driver_sql("CREATE ROLE " + operator +
                                " LOGIN NOINHERIT CREATEROLE NOSUPERUSER NOCREATEDB NOREPLICATION NOBYPASSRLS")
            database = raw.dialect.identifier_preparer.quote(test_engine.url.database)
            raw.exec_driver_sql("GRANT CREATE ON DATABASE " + database + " TO " + operator)
            raw.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION " + operator)
            remaining = canonical
            for name in DEFINER_OWNERS:
                declarations = re.findall(r"^CREATE ROLE " + name + r" [^;\n]+;$",
                                          canonical, re.MULTILINE)
                assert len(declarations) == 1
                raw.exec_driver_sql(declarations[0])
                remaining = remaining.replace(declarations[0], "", 1)
            raw.exec_driver_sql("RESET SESSION AUTHORIZATION")
            install_signed_fixture(raw, one, two, identity_sql=remaining)
            # Reproduce the managed operator's ordinary object ownership, not
            # a superuser or BYPASSRLS credential. All changes are rolled back.
            for name in raw.execute(text(
                "SELECT c.relname FROM pg_catalog.pg_class c"
                " JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace"
                " WHERE n.nspname='public' AND c.relkind IN ('r','p') ORDER BY c.relname"
            )).scalars().all():
                raw.exec_driver_sql("ALTER TABLE public." + raw.dialect.identifier_preparer.quote(name)
                                    + " OWNER TO " + operator)
            raw.exec_driver_sql("ALTER SCHEMA public OWNER TO " + operator)
            raw.exec_driver_sql("ALTER SCHEMA aqlyra_identity_crypto OWNER TO " + operator)
            raw.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
            before = dict(raw.execute(text(audit)).mappings().one())
            assert before["catalog_prerequisites_met"] is True
            assert before["trusted_catalog_shape_met"] is False
            for field in ("isolated_metrics_function_candidates", "isolated_queue_function_candidates",
                          "isolated_quota_function_candidates"):
                assert before[field] == 0
            raw.exec_driver_sql("RESET SESSION AUTHORIZATION")
            raw.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_admin_login")
            raw.exec_driver_sql("SET LOCAL ROLE aqlyra_admin_runtime")
            overview_before = raw.execute(text("SELECT aqlyra_admin_metrics.overview()")).scalar_one()
            raw.exec_driver_sql("RESET SESSION AUTHORIZATION")
            raw.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION " + operator)
            projected = projected_api_audit(audit)
            assert dict(raw.execute(text(projected)).mappings().one()) == before
            # Unexpected dependency must fail before role rename or DDL.
            raw.exec_driver_sql("GRANT SELECT ON public.projects TO aqlyra_metrics_owner")
            with pytest.raises(RuntimeError, match="Unexpected existing definer dependency"):
                rotate_existing_definer_owners(raw, canonical)
            raw.exec_driver_sql("REVOKE SELECT ON public.projects FROM aqlyra_metrics_owner")
            rotate_existing_definer_owners(raw, canonical)
            projected_after = dict(raw.execute(text(projected)).mappings().one())
            verify_rotation_delta(before, projected_after)
            raw.exec_driver_sql("RESET SESSION AUTHORIZATION")
            raw.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
            after = dict(raw.execute(text(audit)).mappings().one())
            assert after == projected_after
            verify_rotation_delta(before, after)
            assert after["production_approved"] is False
            raw.exec_driver_sql("SET LOCAL ROLE aqlyra_tenant_runtime")
            assert raw.execute(text("SELECT count(*) FROM public.users")).scalar_one() == 0
            xid, pid, epoch = raw.execute(text(
                "SELECT pg_catalog.pg_current_xact_id()::text,pg_catalog.pg_backend_pid(),"
                " floor(extract(epoch FROM pg_catalog.statement_timestamp()))::bigint"
            )).one()
            assertion = sign_tenant_assertion(key=KEY, tenant_id=one, transaction_id=xid,
                                              backend_pid=pid, expires_at=epoch + 90)
            assert raw.execute(text("SELECT aqlyra_identity.install_assertion(:a)"),
                               {"a": assertion}).scalar_one() == one
            assert raw.execute(text("SELECT id FROM public.users")).scalars().all() == [one]
            raw.exec_driver_sql("RESET SESSION AUTHORIZATION")
            raw.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_admin_login")
            raw.exec_driver_sql("SET LOCAL ROLE aqlyra_admin_runtime")
            assert raw.execute(text("SELECT aqlyra_admin_metrics.overview()")).scalar_one() == overview_before
            raw.exec_driver_sql("RESET SESSION AUTHORIZATION")
            raw.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_worker_login")
            raw.exec_driver_sql("SET LOCAL ROLE aqlyra_worker_runtime")
            assert raw.execute(text("SELECT * FROM aqlyra_worker_queue.claim_next()")).all() == []
            assert raw.execute(text("SELECT aqlyra_worker_queue.reclaim_stale()")).scalar_one() == 0
            raw.exec_driver_sql("RESET SESSION AUTHORIZATION")
            raw.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_quota_login")
            raw.exec_driver_sql("SET LOCAL ROLE aqlyra_quota_runtime")
            event = str(uuid4())
            quota = text("SELECT aqlyra_quota.record_usage(CAST(:event AS uuid), CAST(:owner AS uuid),"
                         " (pg_catalog.statement_timestamp() AT TIME ZONE 'UTC')::date, 1, 1, 0.0001)")
            assert raw.execute(quota, {"event":event, "owner":one}).scalar_one() is True
            assert raw.execute(quota, {"event":event, "owner":one}).scalar_one() is False
            print("RLS_OWNER_ROTATION_EVIDENCE " + json.dumps({
                "non_superuser_rotation": True, "dependencies_preserved": 67,
                "all_other_catalog_fields_unchanged": True, "signed_isolation_preserved": True,
                "aggregate_service_preserved": True, "queue_service_preserved": True,
                "quota_service_preserved": True, "extra_dependency_denied": True,
                "owner_projection_matches_real_login": True, "strict_catalog_pass": True,
                "provider_remediation_proven": False, "production_approved": False,
            }, sort_keys=True), flush=True)
        finally:
            transaction.rollback()


def test_signed_tenant_assertion_denies_forgery_and_role_escape():
    assert test_engine.url.database.endswith("_test")
    one, two = str(uuid4()), str(uuid4())
    with test_engine.connect() as connection:
        transaction = connection.begin()
        try:
            install_signed_fixture(connection, one, two)
            from test_staged_tenant_rls import _seed_tenant_rows, _SCOPED_TABLES
            from app.database.base import Base
            from sqlalchemy import select, and_

            # Signed/forced policy proof must cover all 20 tables, not just
            # users/conversations. Reuse the existing synthetic fixtures.
            for subject, suffix in ((one, "signed-one"), (two, "signed-two")):
                _seed_tenant_rows(connection, subject, include_identity=False, row_suffix=suffix)
            # Capture each tenant's primary keys via the owner before switching.
            # Each fixture is inserted in owner order; use one scoped read via
            # the signed role below and compare disjoint sets in both directions.
            tables = {name: Base.metadata.tables[name] for name in _SCOPED_TABLES}
            expected_counts = {name: connection.execute(
                select(*table.primary_key.columns)
            ).all() for name, table in tables.items()}
            assert all(len(rows) == 2 for rows in expected_counts.values())
            audit = (RLS / "tenant_isolation_catalog_audit.sql").read_text()
            connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
            # Do not grant direct schema access just to make the audit pass.
            assert connection.execute(text(
                "SELECT has_schema_privilege(session_user,'aqlyra_identity','USAGE')"
            )).scalar_one() is False
            catalog = connection.execute(text(audit)).mappings().one()
            assert catalog["expected_api_login_name"] is True
            assert catalog["login_noinherit"] is True
            assert catalog["explicit_tenant_role_available"] is True
            assert catalog["unexpected_reachable_roles"] == 0
            assert catalog["direct_login_public_data_grants"] == 0
            assert catalog["unexpected_user_read_columns"] == 0
            assert catalog["unexpected_user_write_columns"] == 0
            assert catalog["signed_policy_candidates"] == 20, dict(catalog)
            assert catalog["same_document_unit_fk_validated"] is True
            assert catalog["verifier_privilege_shape_ok"] is True
            assert catalog["readable_user_secret_columns"] == 0
            assert catalog["writable_user_security_columns"] == 0
            assert catalog["writable_metering_tables"] == 0
            assert catalog["isolated_auth_policy_candidates"] == 1, dict(catalog)
            assert catalog["isolated_recovery_policy_candidates"] == 1, dict(catalog)
            assert catalog["isolated_enrollment_policy_candidates"] == 3, dict(catalog)
            assert catalog["forced_account_challenge_tables"] == 3
            assert catalog["isolated_account_challenge_policies"] == 3
            assert len(catalog["account_challenge_policy_fingerprints"]) == 3
            assert catalog["expected_service_roles"] == catalog["safe_service_roles"] == 22
            assert catalog["exact_service_memberships"] == 9
            assert catalog["unexpected_service_memberships"] == 0
            assert len(catalog["service_role_fingerprints"]) == 22
            assert len(catalog["service_membership_inventory"]) == 9
            assert catalog["isolated_google_policy_candidates"] == 3, dict(catalog)
            assert catalog["isolated_metrics_policy_candidates"] == 7
            assert catalog["isolated_metrics_function_candidates"] == 2
            assert len(catalog["metrics_function_fingerprints"]) == 2
            assert catalog["isolated_queue_policy_candidates"] == 1
            assert catalog["isolated_queue_function_candidates"] == 2
            assert len(catalog["queue_function_fingerprints"]) == 2
            assert catalog["isolated_quota_policy_candidates"] == 1
            assert catalog["isolated_quota_function_candidates"] == 1
            assert len(catalog["quota_function_fingerprints"]) == 1
            assert len(catalog["policy_fingerprints"]) == 37
            assert catalog["assertion_installer_candidates"] == 1
            assert catalog["assertion_installer_sha256"]
            assert catalog["verifier_definition_sha256"]
            assert catalog["reviewed_definition_match_proven"] is False
            assert catalog["production_approved"] is False
            connection.exec_driver_sql("RESET SESSION AUTHORIZATION")
            # Drift outside the API login's own reachable roles must also
            # block catalog acceptance. No grant is committed.
            connection.exec_driver_sql("GRANT pg_read_all_data TO aqlyra_worker_runtime")
            connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
            drift = connection.execute(text(audit)).mappings().one()
            assert drift["unexpected_service_memberships"] == 1
            assert drift["trusted_catalog_shape_met"] is False
            assert drift["service_membership_inventory"] != catalog["service_membership_inventory"]
            connection.exec_driver_sql("RESET SESSION AUTHORIZATION")
            connection.exec_driver_sql("REVOKE pg_read_all_data FROM aqlyra_worker_runtime")
            connection.exec_driver_sql(
                "ALTER POLICY aqlyra_auth_refresh ON public.refresh_sessions "
                "USING (true) WITH CHECK (true)"
            )
            connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
            drift = connection.execute(text(audit)).mappings().one()
            assert drift["trusted_catalog_shape_met"] is False
            assert drift["account_challenge_policy_fingerprints"] != catalog["account_challenge_policy_fingerprints"]
            connection.exec_driver_sql("RESET SESSION AUTHORIZATION")
            connection.exec_driver_sql(
                "ALTER POLICY aqlyra_auth_refresh ON public.refresh_sessions "
                "USING (session_user = 'aqlyra_auth_login'::name) "
                "WITH CHECK (session_user = 'aqlyra_auth_login'::name)"
            )
            connection.exec_driver_sql(
                "ALTER POLICY aqlyra_tenant_scope ON public.documents "
                "USING (user_id = aqlyra_identity.current_tenant() OR true) "
                "WITH CHECK (user_id = aqlyra_identity.current_tenant() OR true)"
            )
            connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
            drift = connection.execute(text(audit)).mappings().one()
            assert drift["signed_policy_candidates"] < 20
            assert drift["trusted_catalog_shape_met"] is False
            before = {(p["table"],p["policy"]):p["sha256"] for p in catalog["policy_fingerprints"]}
            after = {(p["table"],p["policy"]):p["sha256"] for p in drift["policy_fingerprints"]}
            assert before[("documents","aqlyra_tenant_scope")] != after[("documents","aqlyra_tenant_scope")]
            connection.exec_driver_sql("RESET SESSION AUTHORIZATION")
            connection.exec_driver_sql(
                "ALTER POLICY aqlyra_tenant_scope ON public.documents "
                "USING (user_id = " + SIGNED + ") "
                "WITH CHECK (user_id = " + SIGNED + ")"
            )
            connection.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION aqlyra_api_login")
            connection.exec_driver_sql("SET LOCAL ROLE aqlyra_tenant_runtime")
            xid, pid, now = connection.execute(text(
                "SELECT pg_current_xact_id()::text,pg_backend_pid(),"
                "floor(extract(epoch FROM statement_timestamp()))::bigint"
            )).one()

            def assertion(tenant=one, **overrides):
                args = dict(key=KEY, tenant_id=tenant, transaction_id=xid,
                            backend_pid=pid, expires_at=now + 90)
                args.update(overrides)
                return sign_tenant_assertion(**args)

            def install(token):
                connection.execute(text(
                    "SELECT set_config('aqlyra.tenant_assertion',:token,true)"
                ), {"token": token})

            def visible():
                return connection.execute(text("SELECT id FROM public.users ORDER BY id")).scalars().all()

            assert visible() == []
            connection.execute(text(
                "SELECT set_config('aqlyra.tenant_user_id',:id,true)"
            ), {"id": two})
            assert visible() == []
            valid = assertion()
            assert connection.execute(text("SELECT aqlyra_identity.install_assertion(:token)"),
                                      {"token":valid}).scalar_one() == one
            assert visible() == [one]

            # Use the actual signed session identity on every private table.
            # No application predicates: row ownership must be enforced by DB.
            def scoped_keys():
                return {name: set(connection.execute(
                    select(*table.primary_key.columns)
                ).tuples().all()) for name,table in tables.items()}

            first_keys = scoped_keys()
            install(assertion(tenant=two))
            second_keys = scoped_keys()
            for name in tables:
                assert len(first_keys[name]) == len(second_keys[name]) == 1, name
                assert not (first_keys[name] & second_keys[name]), name
                assert first_keys[name] | second_keys[name] == set(expected_counts[name]), name
            install(valid)
            assert scoped_keys() == first_keys
            # A known foreign primary key cannot be deleted through the tenant
            # role. users and metering intentionally have no DELETE grant.
            for name,table in tables.items():
                if name in ("users","agent_daily_usage"):
                    assert connection.execute(text(
                        "SELECT has_table_privilege(current_user,:table,'DELETE')"
                    ),{"table":"public."+name}).scalar_one() is False
                    continue
                foreign_key = next(iter(second_keys[name]))
                where = and_(*(column == value for column,value in
                              zip(table.primary_key.columns,foreign_key,strict=True)))
                assert connection.execute(table.delete().where(where)).rowcount == 0, name
            install(assertion(tenant=two))
            assert scoped_keys() == second_keys
            install(valid)
            install(valid+".extra")
            assert all(not rows for rows in scoped_keys().values())
            install(valid)
            print("SIGNED_TENANT_TABLE_MATRIX 20/20 READ_SCOPE_AND_FOREIGN_DELETE_DENIAL",flush=True)
            assert connection.execute(text("SELECT aqlyra_identity.install_assertion(:token)"),
                                      {"token":valid+".extra"}).scalar_one_or_none() is None
            assert visible() == []
            install(valid)
            # An existing prepared statement must resolve the identity on
            # each execution, not bake in the first verified tenant.
            connection.exec_driver_sql("PREPARE aqlyra_scope_read AS SELECT id FROM public.users ORDER BY id")
            assert connection.exec_driver_sql("EXECUTE aqlyra_scope_read").scalars().all() == [one]
            install(assertion(tenant=two))
            assert connection.exec_driver_sql("EXECUTE aqlyra_scope_read").scalars().all() == [two]
            install(valid)
            assert connection.exec_driver_sql("EXECUTE aqlyra_scope_read").scalars().all() == [one]
            connection.exec_driver_sql("DEALLOCATE aqlyra_scope_read")

            # Raw GUC writes cannot replace a signed subject.
            connection.execute(text(
                "SELECT set_config('aqlyra.tenant_user_id',:id,true)"
            ), {"id": two})
            assert visible() == [one]
            # Build time-sensitive cases against the current DB clock, not
            # the timestamp captured before the 20-table/prepared-plan tests.
            # A +121s token becomes valid once one second elapses. Use an
            # unambiguously excessive lifetime for the asynchronous negative
            # test and label failures without printing signed credentials.
            for case in (
                "tampered_subject", "wrong_key", "wrong_xid", "wrong_pid",
                "expired", "excessive_lifetime", "extra_suffix",
            ):
                checked_now = connection.execute(text(
                    "SELECT floor(extract(epoch FROM statement_timestamp()))::bigint"
                )).scalar_one()
                bad = {
                    "tampered_subject": lambda: valid.replace(one, two),
                    "wrong_key": lambda: assertion(key=b"x" * 32),
                    "wrong_xid": lambda: assertion(transaction_id=str(int(xid) + 1)),
                    "wrong_pid": lambda: assertion(backend_pid=pid + 1),
                    "expired": lambda: assertion(expires_at=checked_now - 60),
                    "excessive_lifetime": lambda: assertion(expires_at=checked_now + 600),
                    "extra_suffix": lambda: valid + ".extra",
                }[case]()
                install(bad)
                assert visible() == [], f"invalid assertion must fail closed: {case}"

            install(valid)
            with connection.begin_nested() as savepoint:
                with pytest.raises(DBAPIError) as error:
                    connection.execute(text(
                        "UPDATE public.conversations SET user_id=:other WHERE user_id=:owner"
                    ), {"other": two, "owner": one})
                assert error.value.orig.sqlstate == "42501"
                savepoint.rollback()

            assert connection.execute(text(
                "SELECT has_table_privilege(current_user,'aqlyra_identity.signing_key','SELECT')"
            )).scalar_one() is False
            for column, privilege in (("hashed_password", "SELECT"), ("google_subject", "SELECT"),
                                      ("auth_epoch", "UPDATE"), ("email_verified_at", "UPDATE"),
                                      ("is_active", "UPDATE")):
                assert connection.execute(text(
                    "SELECT has_column_privilege(current_user,'public.users',:column,:privilege)"
                ), {"column": column, "privilege": privilege}).scalar_one() is False
            assert connection.execute(text(
                "SELECT has_table_privilege(current_user,'public.agent_daily_usage','INSERT,UPDATE,DELETE')"
            )).scalar_one() is False
            for role in ("aqlyra_identity_verifier", "aqlyra_auth_runtime",
                         "aqlyra_admin_runtime", "aqlyra_worker_runtime"):
                assert connection.execute(text(
                    "SELECT pg_has_role(session_user,:role,'MEMBER')"
                ), {"role": role}).scalar_one() is False
            connection.exec_driver_sql("RESET ROLE")
            assert connection.execute(text(
                "SELECT current_user=session_user AND "
                "NOT has_any_column_privilege(current_user,'public.users','SELECT')"
            )).scalar_one() is True
        finally:
            transaction.rollback()


def test_signed_runtime_real_login_pool_reuse_and_concurrency(monkeypatch):
    """Separate disposable CI database; real password login, no impersonation."""
    import os
    import secrets
    import json
    import math
    from time import perf_counter
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from pydantic import SecretStr
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.config.settings import settings
    from app.database.base import Base
    from app.database.connection import bind_authenticated_tenant, get_db
    from app.database import connection as connection_module
    from app.auth.security import create_access_token, hash_password
    from app.api.auth import router as auth_router
    from sqlalchemy.orm import sessionmaker
    from app.api.documents import router as document_router
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.services.user_service import get_tenant_user_by_id

    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Dedicated committed role fixture requires isolated CI PostgreSQL")
    url = test_engine.url
    assert url.host in ("localhost", "127.0.0.1", "::1")
    assert url.database == "aqlyra_rag_ai_test" and url.username == "postgres"
    dbname = "aqlyra_rls_pool_" + uuid4().hex
    service_roles = {
        "aqlyra_auth_login": "aqlyra_auth_runtime",
        "aqlyra_recovery_login": "aqlyra_recovery_runtime",
        "aqlyra_enrollment_login": "aqlyra_enrollment_runtime",
        "aqlyra_google_login": "aqlyra_google_runtime",
        "aqlyra_admin_login": "aqlyra_admin_runtime",
        "aqlyra_worker_login": "aqlyra_worker_runtime",
        "aqlyra_quota_login": "aqlyra_quota_runtime",
        "aqlyra_migration_login": "aqlyra_migration_owner",
    }
    roles = ("aqlyra_api_login", *service_roles, "aqlyra_tenant_runtime",
             "aqlyra_identity_verifier", "aqlyra_metrics_owner", "aqlyra_queue_owner", "aqlyra_quota_owner", *service_roles.values())
    one, two = str(uuid4()), str(uuid4())
    key = secrets.token_bytes(32)
    password = secrets.token_hex(32)
    quoted = test_engine.dialect.identifier_preparer.quote(dbname)
    owner_engine = tenant_engine = auth_engine = recovery_engine = enrollment_engine = google_engine = admin_engine = worker_engine = quota_engine = None
    created = installed = False
    try:
        with test_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
            assert admin.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname=session_user")).scalar_one()
            assert admin.execute(text(
                "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'aqlyra_%'"
            )).scalar_one() == 0, "CI fixture must not reuse pre-existing roles"
            admin.exec_driver_sql("CREATE DATABASE " + quoted)
            created = True
        owner_engine = create_engine(url.set(database=dbname), hide_parameters=True)
        with owner_engine.begin() as owner:
            owner.exec_driver_sql("CREATE EXTENSION vector")
            Base.metadata.create_all(bind=owner)
            install_signed_fixture(owner, one, two, key=key)
            synthetic_password = secrets.token_urlsafe(24)
            for subject in (one,two):
                owner.execute(text(
                    "UPDATE public.users SET email=:email,hashed_password=:password,email_verified_at=now() WHERE id=:subject"
                ), {"email":subject+"@example.com","password":hash_password(synthetic_password),"subject":subject})
            # Synthetic document/chunk volume; no production content copied.
            for subject in (one, two):
                owner.execute(text(
                    "INSERT INTO public.documents (id,user_id,original_filename,stored_filename,"
                    "storage_path,content_type,file_extension,file_size,checksum_sha256,status,created_at,updated_at) "
                    "SELECT :subject || '-doc-' || i,:subject,:subject || '-marker-' || i || '.txt',"
                    "'synthetic.txt','synthetic/path','text/plain','txt',128,"
                    "encode(sha256(convert_to(:subject || i::text,'UTF8')),'hex'),"
                    "'ready',now(),now() FROM generate_series(1,20) AS i"
                ), {"subject":subject})
                owner.execute(text(
                    "INSERT INTO public.document_chunks (id,document_id,chunk_index,source_label,"
                    "content,embedding_content,content_hash,created_at,updated_at) "
                    "SELECT d.id || '-chunk-' || i,d.id,i,'synthetic',:subject || '-marker',"
                    ":subject || '-marker',encode(sha256(convert_to(d.id || i::text,'UTF8')),'hex'),"
                    "now(),now() FROM public.documents d CROSS JOIN generate_series(1,25) AS i "
                    "WHERE d.user_id=:subject"
                ), {"subject":subject})
            # Identical vectors across both tenants deliberately maximize
            # retrieval overlap. No model call or production content is used.
            vector = "[" + ",".join(["1"] + ["0"] * 383) + "]"
            owner.execute(text(
                "INSERT INTO public.embedding_records "
                "(id,chunk_id,provider_name,model_name,embedding,content_hash,created_at,updated_at) "
                "SELECT id || '-vec',id,'synthetic','identical',CAST(:vector AS vector),"
                "content_hash,now(),now() FROM public.document_chunks WHERE chunk_index=1"
            ), {"vector":vector})
            owner.exec_driver_sql("ANALYZE public.documents")
            owner.exec_driver_sql("ANALYZE public.document_chunks")
            # Generated hex has a restricted alphabet; never log this test credential.
            owner.exec_driver_sql("ALTER ROLE aqlyra_api_login PASSWORD '" + password + "'")
            service_passwords = {login: secrets.token_hex(32) for login in service_roles}
            for login, secret in service_passwords.items():
                owner.exec_driver_sql("ALTER ROLE " + login + " PASSWORD '" + secret + "'")
            # Migration ownership is rehearsed only on this random disposable DB.
            # No application-service login may assume the owner role.
            owner.exec_driver_sql("ALTER SCHEMA public OWNER TO aqlyra_migration_owner")
            for table in Base.metadata.sorted_tables:
                name = owner.dialect.identifier_preparer.quote(table.name)
                owner.exec_driver_sql("ALTER TABLE public." + name + " OWNER TO aqlyra_migration_owner")
            owner.exec_driver_sql("ALTER TABLE public.alembic_version OWNER TO aqlyra_migration_owner")
        installed = True
        # Each service authenticates independently. It can SET only its
        # own role, and has no unreviewed access to tenant rows or signing keys.
        for login, own_role in service_roles.items():
            service_engine = create_engine(
                url.set(database=dbname, username=login, password=service_passwords[login]),
                pool_size=1, max_overflow=0, hide_parameters=True,
            )
            try:
                with service_engine.connect() as service:
                    assert service.execute(text("SELECT session_user")).scalar_one() == login
                    assert service.execute(text(
                        "SELECT count(*) FROM pg_roles WHERE pg_has_role(session_user,oid,'MEMBER') "
                        "AND (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)"
                    )).scalar_one() == 0
                    assert service.execute(text(
                        "SELECT pg_has_role(session_user,'aqlyra_tenant_runtime','MEMBER')"
                    )).scalar_one() is False
                    service.exec_driver_sql("SET LOCAL ROLE " + own_role)
                    assert service.execute(text("SELECT current_user")).scalar_one() == own_role
                    if login != "aqlyra_migration_login":
                        assert service.execute(text(
                            "SELECT has_table_privilege(current_user,'public.documents','SELECT')"
                        )).scalar_one() is False
                        assert service.execute(text(
                            "SELECT has_schema_privilege(current_user,'public','CREATE')"
                        )).scalar_one() is False
                        assert service.execute(text(
                            "SELECT pg_has_role(session_user,'aqlyra_migration_owner','MEMBER')"
                        )).scalar_one() is False
                    else:
                        assert service.execute(text(
                            "SELECT pg_has_role(current_user,c.relowner,'MEMBER') "
                            "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                            "WHERE n.nspname='public' AND c.relname='documents'"
                        )).scalar_one() is True
                    service.rollback()
            finally:
                service_engine.dispose()

        tenant_engine = create_engine(
            url.set(database=dbname, username="aqlyra_api_login", password=password),
            pool_size=2, max_overflow=0, pool_timeout=5, hide_parameters=True,
        )
        monkeypatch.setattr(settings, "TENANT_RLS_ENABLED", True)
        monkeypatch.setattr(settings, "TENANT_RLS_SIGNED_ASSERTIONS", True)
        monkeypatch.setattr(settings, "TENANT_ASSERTION_KEY_HEX", SecretStr(key.hex()))

        def inspect(subject, barrier=None, rollback=False):
            with Session(tenant_engine) as session:
                bind_authenticated_tenant(session, subject)
                pid = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
                assert session.execute(text("SELECT session_user")).scalar_one() == "aqlyra_api_login"
                assert session.execute(text(
                    "SELECT pg_has_role(session_user,'aqlyra_migration_owner','MEMBER')"
                )).scalar_one() is False
                assert session.execute(text(
                    "SELECT has_schema_privilege(current_user,'public','CREATE')"
                )).scalar_one() is False
                assert session.execute(text("SELECT aqlyra_identity.current_tenant()")).scalar_one() == subject
                assert session.execute(text("SELECT id FROM public.users")).scalars().all() == [subject]
                assert get_tenant_user_by_id(session, subject).id == subject
                other = two if subject == one else one
                assert get_tenant_user_by_id(session, other) is None
                if barrier is not None:
                    barrier.wait(timeout=10)
                    assert session.execute(text("SELECT id FROM public.users")).scalars().all() == [subject]
                assertion = session.execute(text(
                    "SELECT current_setting('aqlyra.tenant_assertion',true)"
                )).scalar_one()
                if rollback:
                    session.rollback()
                else:
                    session.commit()
                return pid, assertion

        # Detect real direct and transitive membership drift before a single
        # tenant query is allowed. Even non-SET/non-INHERIT edges count as
        # MEMBER; do not narrow the security check to effective privileges.
        graph_sql = text(
            "WITH RECURSIVE reach(oid) AS (SELECT oid FROM pg_roles WHERE rolname=session_user "
            "UNION SELECT m.roleid FROM pg_auth_members m JOIN reach r ON r.oid=m.member) "
            "SELECT (SELECT array_agg(oid ORDER BY oid) FROM reach) = "
            "(SELECT array_agg(oid ORDER BY oid) FROM pg_roles "
            "WHERE pg_has_role(session_user,oid,'MEMBER'))"
        )
        closed_set_sql = text(
            "WITH allowed AS (SELECT oid FROM pg_roles "
            "WHERE rolname IN ('aqlyra_api_login','aqlyra_tenant_runtime')) "
            "SELECT NOT EXISTS (SELECT 1 FROM pg_auth_members m "
            "JOIN allowed a ON a.oid=m.member "
            "WHERE NOT EXISTS (SELECT 1 FROM allowed b WHERE b.oid=m.roleid))"
        )
        with tenant_engine.connect() as raw:
            assert raw.execute(graph_sql).scalar_one() is True
            assert raw.execute(closed_set_sql).scalar_one() is True
        # The database owner has implicit pg_database_owner membership.
        # This is not recorded as an ordinary pg_auth_members edge.
        with owner_engine.begin() as raw:
            raw.exec_driver_sql("ALTER DATABASE "+quoted+" OWNER TO aqlyra_api_login")
        try:
            with tenant_engine.connect() as raw:
                assert raw.execute(text(
                    "SELECT pg_has_role(session_user,'pg_database_owner','MEMBER')"
                )).scalar_one() is True
            with pytest.raises(RuntimeError,match="isolated API login"):
                inspect(one)
        finally:
            with owner_engine.begin() as raw:
                raw.exec_driver_sql("ALTER DATABASE "+quoted+" OWNER TO postgres")
        with owner_engine.begin() as raw:
            raw.exec_driver_sql(
                "GRANT pg_read_all_data TO aqlyra_tenant_runtime WITH INHERIT FALSE, SET FALSE"
            )
        try:
            with tenant_engine.connect() as raw:
                assert raw.execute(graph_sql).scalar_one() is True
                assert raw.execute(closed_set_sql).scalar_one() is False
                assert raw.execute(text(
                    "SELECT pg_has_role(session_user,'pg_read_all_data','MEMBER')"
                )).scalar_one() is True
            with pytest.raises(RuntimeError,match="isolated API login"):
                inspect(one)
        finally:
            with owner_engine.begin() as raw:
                raw.exec_driver_sql("REVOKE pg_read_all_data FROM aqlyra_tenant_runtime")
        with owner_engine.begin() as raw:
            raw.exec_driver_sql("GRANT pg_read_all_data TO aqlyra_api_login")
        try:
            with pytest.raises(RuntimeError, match="isolated API login"):
                inspect(one)
            with tenant_engine.connect() as raw:
                assert raw.execute(graph_sql).scalar_one() is True
                assert raw.execute(closed_set_sql).scalar_one() is False
                drift = raw.execute(text((RLS / "tenant_isolation_catalog_audit.sql").read_text())).mappings().one()
                assert drift["unexpected_reachable_roles"] > 0
                assert drift["trusted_catalog_shape_met"] is False
        finally:
            with owner_engine.begin() as raw:
                raw.exec_driver_sql("REVOKE pg_read_all_data FROM aqlyra_api_login")
        with owner_engine.begin() as raw:
            raw.exec_driver_sql("GRANT SELECT (email) ON public.users TO aqlyra_api_login")
            raw.exec_driver_sql("GRANT UPDATE (email) ON public.users TO aqlyra_tenant_runtime")
        try:
            with tenant_engine.connect() as raw:
                drift = raw.execute(text((RLS / "tenant_isolation_catalog_audit.sql").read_text())).mappings().one()
                assert drift["direct_login_public_data_grants"] > 0
                assert drift["unexpected_user_write_columns"] > 0
                assert drift["trusted_catalog_shape_met"] is False
        finally:
            with owner_engine.begin() as raw:
                raw.exec_driver_sql("REVOKE SELECT (email) ON public.users FROM aqlyra_api_login")
                raw.exec_driver_sql("REVOKE UPDATE (email) ON public.users FROM aqlyra_tenant_runtime")

        # Single active connection: QueuePool must return the same backend.
        first_pid, first_assertion = inspect(one)
        with tenant_engine.connect() as raw:
            assert raw.execute(text("SELECT pg_backend_pid()")).scalar_one() == first_pid
            assert raw.execute(text("SELECT current_user=session_user")).scalar_one()
            assert raw.execute(text(
                "SELECT NULLIF(current_setting('aqlyra.tenant_assertion',true),'') IS NULL"
            )).scalar_one()
        second_pid, _ = inspect(two, rollback=True)
        assert second_pid == first_pid
        with tenant_engine.connect() as raw:
            assert raw.execute(text("SELECT current_user=session_user")).scalar_one()
            assert raw.execute(text(
                "SELECT NULLIF(current_setting('aqlyra.tenant_assertion',true),'') IS NULL"
            )).scalar_one()
        with Session(tenant_engine) as session:
            bind_authenticated_tenant(session, two)
            session.execute(text("SELECT set_config('aqlyra.tenant_assertion', :token, true)"),
                            {"token": first_assertion})
            assert session.execute(text("SELECT id FROM public.users")).scalars().all() == []
            session.rollback()

        for _ in range(4):
            barrier = Barrier(2)
            with ThreadPoolExecutor(max_workers=2) as executor:
                a = executor.submit(inspect, one, barrier)
                b = executor.submit(inspect, two, barrier, True)
                assert a.result(timeout=20)[0] != b.result(timeout=20)[0]

        # Actual retrieval service, deterministic embeddings, no provider calls.
        from types import SimpleNamespace
        from app.retrieval.types import RetrievalQuery
        from app.services.retrieval_service import search_similar_chunks, score_specific_chunks

        class NoExternalProvider:
            info = SimpleNamespace(provider_name="synthetic",model_name="identical",dimension=384)
            def embed_query(self, _text):
                pytest.fail("Retrieval must not send this test query to an external provider")

        provider = NoExternalProvider()
        query_vector = [1.0] + [0.0]*383
        for subject, other in ((one,two),(two,one)):
            with Session(tenant_engine) as session:
                bind_authenticated_tenant(session,subject)
                own = RetrievalQuery(user_id=subject,text="synthetic",top_k=40)
                hits = search_similar_chunks(session,own,provider,query_vector)
                assert len(hits)==20
                assert all(h.document_id.startswith(subject) and h.content==subject+"-marker" for h in hits)
                foreign_doc = RetrievalQuery(user_id=subject,text="synthetic",
                                             document_ids=(other+"-doc-1",))
                assert search_similar_chunks(session,foreign_doc,provider,query_vector)==[]
                assert set(score_specific_chunks(session,own,
                    (subject+"-doc-1-chunk-1",other+"-doc-1-chunk-1"),
                    provider,query_vector)) == {subject+"-doc-1-chunk-1"}
                forged = RetrievalQuery(user_id=other,text="synthetic")
                with pytest.raises(PermissionError,match="authenticated tenant"):
                    search_similar_chunks(session,forged,provider)
                with pytest.raises(PermissionError,match="authenticated tenant"):
                    score_specific_chunks(session,forged,(other+"-doc-1-chunk-1",),provider)
            with Session(tenant_engine) as unbound:
                with pytest.raises(PermissionError,match="authenticated tenant"):
                    search_similar_chunks(unbound,own,provider)
                assert not unbound.in_transaction()

        # Data-layer tests intentionally omit application tenant predicates.
        # Identical vectors must not make another tenant's content retrievable.
        for subject, other in ((one,two),(two,one)):
            with Session(tenant_engine) as session:
                bind_authenticated_tenant(session,subject)
                query = text(
                    "SELECT e.id,c.content FROM public.embedding_records e "
                    "JOIN public.document_chunks c ON c.id=e.chunk_id "
                    "ORDER BY e.embedding <=> CAST(:vector AS vector),e.id LIMIT 40"
                )
                rows = session.execute(query,{"vector":vector}).all()
                assert len(rows) == 20
                assert all(row.id.startswith(subject) and row.content==subject+"-marker" for row in rows)
                assert session.execute(text(
                    "SELECT id FROM public.embedding_records WHERE id=:id"
                ),{"id":other+"-doc-1-chunk-1-vec"}).scalar_one_or_none() is None
                # Neither a visible embedding's relationship nor a foreign
                # embedding can be modified to escape the owner scope.
                with pytest.raises(DBAPIError) as error:
                    with session.begin_nested():
                        session.execute(text(
                            "UPDATE public.embedding_records SET chunk_id=:foreign "
                            "WHERE id=:own"
                        ),{"foreign":other+"-doc-1-chunk-2","own":subject+"-doc-1-chunk-1-vec"})
                assert error.value.orig.sqlstate=="42501"
                assert session.execute(text(
                    "DELETE FROM public.embedding_records WHERE id=:foreign"
                ),{"foreign":other+"-doc-1-chunk-1-vec"}).rowcount==0
                child = subject+"-doc-1-chunk-2"
                parent = subject+"-doc-1-chunk-1"
                session.execute(text(
                    "UPDATE public.document_chunks SET parent_chunk_id=:parent WHERE id=:child"
                ),{"parent":parent,"child":child})
                for foreign in (other+"-doc-1-chunk-1",subject+"-doc-2-chunk-1"):
                    with pytest.raises(DBAPIError) as error:
                        with session.begin_nested():
                            session.execute(text(
                                "UPDATE public.document_chunks SET parent_chunk_id=:parent WHERE id=:child"
                            ),{"parent":foreign,"child":child})
                    assert error.value.orig.sqlstate == "23503"
                # Unit relationship is now enforced on write by validated FK,
                # so the signed read predicate can avoid the nested RLS lookup.
                # Seed temporary units with owner context; rollback below.
                unit = subject+"-doc-1-unit"
                other_doc_unit = subject+"-doc-2-unit"
                for doc_id, unit_id in ((subject+"-doc-1",unit),(subject+"-doc-2",other_doc_unit)):
                    session.execute(text(
                        "INSERT INTO public.document_units "
                        "(id,document_id,unit_index,unit_type,source_label,content,content_hash,"
                        "char_count,word_count,created_at,updated_at) "
                        "VALUES (:unit,:doc,1,'text','synthetic','marker',"
                        "encode(sha256(convert_to('marker','UTF8')),'hex'),6,1,now(),now())"
                    ),{"unit":unit_id,"doc":doc_id})
                session.execute(text(
                    "UPDATE public.document_chunks SET document_unit_id=:unit WHERE id=:child"
                ),{"unit":unit,"child":child})
                for invalid_unit in (other_doc_unit,other+"-doc-1-unit"):
                    with pytest.raises(DBAPIError) as error:
                        with session.begin_nested():
                            session.execute(text(
                                "UPDATE public.document_chunks SET document_unit_id=:unit WHERE id=:child"
                            ),{"unit":invalid_unit,"child":child})
                    assert error.value.orig.sqlstate=="23503"
                assert session.execute(text(
                    "SELECT document_unit_id FROM public.document_chunks WHERE id=:child"
                ),{"child":child}).scalar_one()==unit
                # Parent deletion clears only parent reference, never document_id.
                session.execute(text("DELETE FROM public.document_chunks WHERE id=:id"),{"id":parent})
                relation = session.execute(text(
                    "SELECT document_id,parent_chunk_id FROM public.document_chunks WHERE id=:id"
                ),{"id":child}).one()
                assert relation.document_id==subject+"-doc-1" and relation.parent_chunk_id is None
                session.execute(text("DELETE FROM public.document_units WHERE id=:unit"),{"unit":unit})
                assert session.execute(text("SELECT id FROM public.document_chunks WHERE id=:child"),
                                       {"child":child}).scalar_one_or_none() is None
                session.rollback()
        with owner_engine.connect() as raw:
            assert raw.execute(text("SELECT count(*) FROM public.embedding_records")).scalar_one()==40

        # Exercise actual password login, refresh/logout and tenant document API
        # with independent real credentials. No external services or paid calls.
        auth_url = url.set(database=dbname, username="aqlyra_auth_login",
                           password=service_passwords["aqlyra_auth_login"])
        auth_engine = create_engine(auth_url, pool_size=2,max_overflow=0,hide_parameters=True)
        monkeypatch.setattr(settings, "TENANT_RLS_AUTH_DATABASE_URL",
                            SecretStr(auth_url.render_as_string(hide_password=False)))
        monkeypatch.setattr(connection_module, "_auth_session_factory",
                            lambda: sessionmaker(bind=auth_engine,autoflush=False))
        recovery_url = url.set(database=dbname, username="aqlyra_recovery_login",
                               password=service_passwords["aqlyra_recovery_login"])
        recovery_engine = create_engine(recovery_url,pool_size=1,max_overflow=0,hide_parameters=True)
        monkeypatch.setattr(settings,"TENANT_RLS_RECOVERY_DATABASE_URL",
                            SecretStr(recovery_url.render_as_string(hide_password=False)))
        monkeypatch.setattr(connection_module,"_recovery_session_factory",
                            lambda: sessionmaker(bind=recovery_engine,autoflush=False))
        from app.api import auth as auth_api
        reset_codes = {}
        monkeypatch.setattr(auth_api,"send_password_reset_email",
                            lambda recipient_email,code: reset_codes.update({recipient_email:code}))
        enrollment_url = url.set(database=dbname, username="aqlyra_enrollment_login",
                                 password=service_passwords["aqlyra_enrollment_login"])
        enrollment_engine = create_engine(enrollment_url,pool_size=1,max_overflow=0,hide_parameters=True)
        monkeypatch.setattr(settings,"TENANT_RLS_ENROLLMENT_DATABASE_URL",
                            SecretStr(enrollment_url.render_as_string(hide_password=False)))
        monkeypatch.setattr(connection_module,"_enrollment_session_factory",
                            lambda: sessionmaker(bind=enrollment_engine,autoflush=False))
        verification_codes = {}
        monkeypatch.setattr(auth_api,"send_verification_email",
                            lambda recipient_email,code: verification_codes.update({recipient_email:code}))
        google_url = url.set(database=dbname, username="aqlyra_google_login",
                             password=service_passwords["aqlyra_google_login"])
        google_engine = create_engine(google_url,pool_size=1,max_overflow=0,hide_parameters=True)
        monkeypatch.setattr(settings,"TENANT_RLS_GOOGLE_DATABASE_URL",
                            SecretStr(google_url.render_as_string(hide_password=False)))
        monkeypatch.setattr(connection_module,"_google_session_factory",
                            lambda: sessionmaker(bind=google_engine,autoflush=False,expire_on_commit=False))
        # This matrix makes many login requests; dedicated rate-limit tests
        # remain required and this fixture does not claim rate-limit evidence.
        monkeypatch.setattr(settings,"RATE_LIMIT_LOGIN_IP_LIMIT",50)
        admin_url = url.set(database=dbname, username="aqlyra_admin_login",
                            password=service_passwords["aqlyra_admin_login"])
        admin_engine = create_engine(admin_url,pool_size=1,max_overflow=0,hide_parameters=True)
        monkeypatch.setattr(settings,"TENANT_RLS_ADMIN_DATABASE_URL",
                            SecretStr(admin_url.render_as_string(hide_password=False)))
        monkeypatch.setattr(connection_module,"_admin_session_factory",
                            lambda: sessionmaker(bind=admin_engine,autoflush=False))
        from app.api.admin import router as admin_router
        test_app = FastAPI()
        test_app.include_router(admin_router,prefix="/api/v1")
        test_app.include_router(document_router, prefix="/api/v1")
        test_app.include_router(auth_router, prefix="/api/v1")
        def get_restricted_db():
            with Session(tenant_engine) as session:
                yield session
        test_app.dependency_overrides[get_db] = get_restricted_db
        with TestClient(test_app) as client:
            for subject, other in ((one,two),(two,one)):
                login = client.post("/api/v1/auth/login",json={
                    "email":subject+"@example.com","password":synthetic_password,
                })
                assert login.status_code == 200
                token = login.json()["access_token"]
                refresh = client.post("/api/v1/auth/refresh",json={"refresh_token":login.json()["refresh_token"]})
                assert refresh.status_code == 200
                headers = {"Authorization":"Bearer " + refresh.json()["access_token"]}
                listing = client.get("/api/v1/documents", headers=headers)
                assert listing.status_code == 200
                assert listing.json()["total"] == 20
                assert all(item["id"].startswith(subject) for item in listing.json()["items"])
                assert other not in listing.text
                own = client.get("/api/v1/documents/" + subject + "-doc-1", headers=headers)
                assert own.status_code == 200
                forged = {**headers, "X-Tenant-Assertion": "forged", "X-Tenant-ID":other}
                foreign = client.get("/api/v1/documents/" + other + "-doc-1", headers=forged)
                assert foreign.status_code == 404 and other not in foreign.text
                foreign_file = client.get("/api/v1/documents/" + other + "-doc-1/content",headers=headers)
                assert foreign_file.status_code == 404 and other not in foreign_file.text
                assert "location" not in foreign_file.headers
                denied = client.delete("/api/v1/documents/" + other + "-doc-1", headers=headers)
                assert denied.status_code == 404
                logout = client.post("/api/v1/auth/logout",headers=headers)
                assert logout.status_code == 200
                assert client.get("/api/v1/documents",headers={"Authorization":"Bearer "+token}).status_code == 401
            assert client.get("/api/v1/documents").status_code == 401
            email=one+"@example.com"
            other_email=two+"@example.com"
            prior_login=client.post("/api/v1/auth/login",json={"email":email,"password":synthetic_password})
            assert prior_login.status_code==200
            assert client.post("/api/v1/auth/request-password-reset",json={"email":email}).status_code==200
            assert email in reset_codes and other_email not in reset_codes
            code=reset_codes[email]
            new_password=secrets.token_urlsafe(24)
            wrong=client.post("/api/v1/auth/reset-password",json={
                "email":other_email,"code":code,"new_password":new_password})
            assert wrong.status_code==400
            payload={"email":email,"code":code,"new_password":new_password}
            assert client.post("/api/v1/auth/reset-password",json=payload).status_code==200
            assert client.post("/api/v1/auth/reset-password",json=payload).status_code==400
            old_headers={"Authorization":"Bearer "+prior_login.json()["access_token"]}
            assert client.get("/api/v1/documents",headers=old_headers).status_code==401
            assert client.post("/api/v1/auth/refresh",json={
                "refresh_token":prior_login.json()["refresh_token"]}).status_code==401
            assert client.post("/api/v1/auth/login",json={"email":email,"password":synthetic_password}).status_code==401
            assert client.post("/api/v1/auth/login",json={"email":email,"password":new_password}).status_code==200
            assert client.post("/api/v1/auth/login",json={"email":other_email,"password":synthetic_password}).status_code==200
            # Signup remains pending until mailbox OTP and password proof.
            monkeypatch.setattr(settings,"EMAIL_VERIFICATION_REQUIRED",True)
            signup_email="enroll-"+uuid4().hex+"@example.com"
            signup_password=secrets.token_urlsafe(24)
            signup={"email":signup_email,"username":"enroll_"+uuid4().hex[:12],"password":signup_password}
            registered=client.post("/api/v1/auth/register",json=signup)
            assert registered.status_code==201
            assert registered.json()["email_verified_at"] is None
            assert signup_email in verification_codes
            assert client.post("/api/v1/auth/login",json={"email":signup_email,"password":signup_password}).status_code==403
            payload={"verification_token":registered.json()["verification_token"],
                     "code":verification_codes[signup_email],"password":signup_password}
            wrong_proof={**payload,"password":"incorrect-synthetic-password"}
            assert client.post("/api/v1/auth/verify-email",json=wrong_proof).status_code==400
            verified=client.post("/api/v1/auth/verify-email",json=payload)
            assert verified.status_code==200
            assert verified.json()["user"]["email_verified_at"] is not None
            assert client.post("/api/v1/auth/verify-email",json=payload).status_code==400
            enrolled_headers={"Authorization":"Bearer "+verified.json()["access_token"]}
            empty=client.get("/api/v1/documents",headers=enrolled_headers)
            assert empty.status_code==200 and empty.json()["total"]==0
            assert client.post("/api/v1/auth/refresh",json={
                "refresh_token":verified.json()["refresh_token"]}).status_code==200
            # Mail delivery failure leaves only a recoverable, unverified account.
            failure_email="pending-"+uuid4().hex+"@example.com"
            failure_signup={"email":failure_email,"username":"pending_"+uuid4().hex[:12],"password":signup_password}
            def fail_mail(**kwargs):
                raise auth_api.EmailDeliveryError("synthetic")
            monkeypatch.setattr(auth_api,"send_verification_email",fail_mail)
            assert client.post("/api/v1/auth/register",json=failure_signup).status_code==503
            monkeypatch.setattr(auth_api,"send_verification_email",
                                lambda recipient_email,code: verification_codes.update({recipient_email:code}))
            resend=client.post("/api/v1/auth/resend-verification",json={"email":failure_email})
            assert resend.status_code==200 and resend.json()["verification_token"]
            claimed=client.post("/api/v1/auth/claim-pending-email",json={
                "verification_token":resend.json()["verification_token"],
                "code":verification_codes[failure_email],"username":"claim_"+uuid4().hex[:12],
                "new_password":secrets.token_urlsafe(24)})
            assert claimed.status_code==200

            # Real Google route and real restricted database; only external
            # token verification is stubbed, no network or real accounts.
            from app.services.google_identity_service import GoogleIdentity, InvalidGoogleCredentialError
            identities = {}
            def fake_google(credential):
                if credential not in identities:
                    raise InvalidGoogleCredentialError("synthetic invalid credential")
                return identities[credential]
            monkeypatch.setattr(auth_api,"verify_google_credential",fake_google)
            def google_call(identity):
                credential=secrets.token_urlsafe(32)
                identities[credential]=identity
                return client.post("/api/v1/auth/google",json={"credential":credential})
            assert client.post("/api/v1/auth/google",json={
                "credential":"invalid-synthetic-google-token"}).status_code==401
            assert google_call(GoogleIdentity("synthetic-foreign","third-party@example.com",False)).status_code==409
            # Never silently attach Google to an existing verified password account.
            assert google_call(GoogleIdentity("synthetic-link",email,True)).status_code==409
            google_email="google-"+uuid4().hex+"@gmail.com"
            fresh_identity=GoogleIdentity("synthetic-"+uuid4().hex,google_email,True)
            fresh_google=google_call(fresh_identity)
            assert fresh_google.status_code==200
            google_user=fresh_google.json()["user"]["id"]
            assert google_call(fresh_identity).json()["user"]["id"]==google_user
            assert client.get("/api/v1/documents",headers={
                "Authorization":"Bearer "+fresh_google.json()["access_token"]}).json()["total"]==0
            assert client.post("/api/v1/auth/refresh",json={
                "refresh_token":fresh_google.json()["refresh_token"]}).status_code==200
            pending_email="pending-google-"+uuid4().hex+"@gmail.com"
            pending=client.post("/api/v1/auth/register",json={
                "email":pending_email,"username":"goog_"+uuid4().hex[:12],"password":signup_password})
            assert pending.status_code==201
            reclaimed=google_call(GoogleIdentity("synthetic-"+uuid4().hex,pending_email,True))
            assert reclaimed.status_code==200 and reclaimed.json()["user"]["id"]==pending.json()["id"]
            assert client.post("/api/v1/auth/login",json={
                "email":pending_email,"password":signup_password}).status_code==401
            # Real admin API using only a separately allowlisted immutable ID.
            monkeypatch.setattr(settings,"ADMIN_USER_IDS",one)
            monkeypatch.setattr(settings,"ADMIN_OWNER_EMAIL",other_email)
            with owner_engine.connect() as raw:
                epochs = dict(raw.execute(text(
                    "SELECT id,auth_epoch FROM public.users WHERE id IN (:one,:two)"
                ),{"one":one,"two":two}).all())
                account_count = raw.execute(text("SELECT count(*) FROM public.users")).scalar_one()
            def bearer(subject):
                return {"Authorization":"Bearer "+create_access_token(subject=subject,token_version=epochs[subject])}
            for route in ("/overview","/rag-coverage"):
                assert client.get("/api/v1/admin"+route).status_code==401
                assert client.get("/api/v1/admin"+route,headers=bearer(two)).status_code==403
            overview=client.get("/api/v1/admin/overview",headers=bearer(one))
            assert overview.status_code==200
            assert overview.json()["users"]["registered_total"]==account_count
            assert overview.json()["users"]["documents_total"]==40
            assert len(overview.json()["users"]["signups_last_7_days"])==7
            assert "no-store" in overview.headers["cache-control"]
            coverage=client.get("/api/v1/admin/rag-coverage",headers=bearer(one))
            assert coverage.status_code==200
            assert coverage.json()["semantic_index"]["eligible_chunks"]==1000
            assert coverage.json()["semantic_index"]["indexed_chunks"]==0
            assert one not in overview.text and two not in overview.text
            assert one not in coverage.text and two not in coverage.text

            # Same real authenticated router, matched serial pools and fixtures.
            # Local ASGI timing only; no production configuration or external calls.
            from evaluation.rls_latency import percentile
            request_samples = {}
            request_headers = {subject: bearer(subject) for subject in (one,two)}
            baseline_engine = create_engine(
                url.set(database=dbname), pool_size=2, max_overflow=0,
                pool_timeout=5, hide_parameters=True,
            )
            try:
                for scenario in ("list", "own_detail", "foreign_detail"):
                    samples = {"baseline": [], "signed": []}
                    for i in range(48):
                        subject = (one,two)[(i // 2) % 2]
                        other = two if subject == one else one
                        path = "/api/v1/documents?limit=20" if scenario == "list" else (
                            "/api/v1/documents/" + (subject if scenario == "own_detail" else other) + "-doc-1"
                        )
                        responses = {}
                        order = ("baseline","signed") if i % 2 == 0 else ("signed","baseline")
                        for arm in order:
                            signed = arm == "signed"
                            engine = tenant_engine if signed else baseline_engine
                            with monkeypatch.context() as scope:
                                scope.setattr(settings,"TENANT_RLS_ENABLED",signed)
                                scope.setattr(settings,"TENANT_RLS_SIGNED_ASSERTIONS",signed)
                                def benchmark_db():
                                    with Session(engine) as session:
                                        yield session
                                scope.setitem(test_app.dependency_overrides,get_db,benchmark_db)
                                started = perf_counter()
                                response = client.get(path,headers=request_headers[subject])
                                elapsed = (perf_counter()-started)*1000
                            expected_status = 404 if scenario == "foreign_detail" else 200
                            assert response.status_code == expected_status, (scenario,arm)
                            assert other not in response.text, (scenario,arm)
                            payload = response.json()
                            if scenario == "list":
                                assert payload["total"] == 20 and len(payload["items"]) == 20
                                assert all(item["id"].startswith(subject) for item in payload["items"])
                            elif scenario == "own_detail":
                                assert payload["id"] == subject+"-doc-1"
                            responses[arm] = payload
                            if i >= 8:
                                samples[arm].append(elapsed)
                        assert responses["baseline"] == responses["signed"], scenario
                    result = {arm: {"p50":percentile(values,.5),"p95":percentile(values,.95)}
                              for arm,values in samples.items()}
                    baseline = result["baseline"]["p95"]
                    signed = result["signed"]["p95"]
                    result["p95_added_ms"] = round(signed-baseline,3)
                    result["p95_regression_pct"] = round((signed/max(baseline,.001)-1)*100,2)
                    request_samples[scenario] = result
            finally:
                baseline_engine.dispose()
            print("RLS_AUTHENTICATED_REQUEST_EVIDENCE "+json.dumps({
                "environment":"disposable_local_asgi_ci_not_provider",
                "routes":request_samples,"warmups_per_arm":8,"samples_per_arm":40,
                "synthetic_documents":40,"synthetic_chunks":1000,
                "paired_response_equality":True,"two_account_isolation":True,
                "original_sql_gate_unchanged":True,"production_approved":False,
                "network_latency_included":False,"request_gate_approved":False,
            },sort_keys=True),flush=True)
        with admin_engine.connect() as admin:
            admin.exec_driver_sql("SET LOCAL ROLE aqlyra_admin_runtime")
            assert admin.execute(text("SELECT aqlyra_admin_metrics.overview()")).scalar_one()["users"]["documents_total"]==40
            for forbidden in (
                "SELECT hashed_password FROM public.users",
                "SELECT content FROM public.document_chunks",
                "SELECT object_key FROM public.cloud_upload_intents",
                "SELECT id FROM public.documents",
                "UPDATE public.users SET auth_epoch=0",
                "SET ROLE aqlyra_metrics_owner",
            ):
                with pytest.raises(DBAPIError) as error:
                    with admin.begin_nested():
                        admin.exec_driver_sql(forbidden)
                assert error.value.orig.sqlstate=="42501"
            admin.rollback()
        with Session(tenant_engine) as session:
            bind_authenticated_tenant(session,one)
            with pytest.raises(DBAPIError) as error:
                session.execute(text("SELECT aqlyra_admin_metrics.overview()"))
            assert error.value.orig.sqlstate=="42501"
        with google_engine.connect() as google:
            google.exec_driver_sql("SET LOCAL ROLE aqlyra_google_runtime")
            assert google.execute(text(
                "UPDATE public.users SET google_subject='forged-link' WHERE id=:id"
            ),{"id":one}).rowcount==0
            assert google.execute(text(
                "UPDATE public.users SET google_subject='forged-relink' WHERE id=:id"
            ),{"id":google_user}).rowcount==0
            for forbidden in ("SELECT hashed_password FROM public.users","DELETE FROM public.users",
                              "SELECT id FROM public.documents","SELECT session_id FROM public.refresh_sessions",
                              "SELECT user_id FROM public.password_reset_codes"):
                with pytest.raises(DBAPIError) as error:
                    with google.begin_nested():
                        google.exec_driver_sql(forbidden)
                assert error.value.orig.sqlstate=="42501"
            google.rollback()
        with enrollment_engine.connect() as enrollment:
            enrollment.exec_driver_sql("SET LOCAL ROLE aqlyra_enrollment_runtime")
            # Existing verified accounts are outside UPDATE policy, including
            # attempted password/epoch changes; no user deletion or token table reads.
            assert enrollment.execute(text(
                "UPDATE public.users SET auth_epoch=auth_epoch+1 WHERE id=:id"
            ),{"id":one}).rowcount==0
            for forbidden in ("DELETE FROM public.users","SELECT id FROM public.documents",
                              "SELECT session_id FROM public.refresh_sessions",
                              "SELECT user_id FROM public.password_reset_codes"):
                with pytest.raises(DBAPIError) as error:
                    with enrollment.begin_nested():
                        enrollment.exec_driver_sql(forbidden)
                assert error.value.orig.sqlstate=="42501"
            enrollment.rollback()
        with recovery_engine.connect() as recovery:
            recovery.exec_driver_sql("SET LOCAL ROLE aqlyra_recovery_runtime")
            for table in ("public.documents","public.refresh_sessions","public.email_verification_codes"):
                assert recovery.execute(text("SELECT has_table_privilege(current_user,:table,'SELECT')"),{"table":table}).scalar_one() is False
            assert recovery.execute(text("SELECT has_column_privilege(current_user,'public.users','hashed_password','SELECT')")).scalar_one() is False
            assert recovery.execute(text("SELECT has_column_privilege(current_user,'public.users','email','UPDATE')")).scalar_one() is False
            # Actual SQL denial, not merely introspection; keep privileges tight.
            for forbidden in (
                "SELECT hashed_password FROM public.users",
                "SELECT google_subject FROM public.users",
                "SELECT id FROM public.documents",
                "SELECT session_id FROM public.refresh_sessions",
            ):
                with pytest.raises(DBAPIError) as error:
                    with recovery.begin_nested():
                        recovery.exec_driver_sql(forbidden)
                assert error.value.orig.sqlstate=="42501"
            recovery.rollback()
        with Session(recovery_engine) as wrong_service:
            wrong_service.info[connection_module._AUTH_INFO_KEY] = True
            with pytest.raises(RuntimeError,match="isolated auth login"):
                wrong_service.execute(text("SELECT 1"))
        with Session(auth_engine) as wrong_service:
            wrong_service.info[connection_module._RECOVERY_INFO_KEY] = True
            with pytest.raises(RuntimeError,match="isolated auth login"):
                wrong_service.execute(text("SELECT 1"))
        # Actual auth login cannot read private documents or change credentials.
        with auth_engine.connect() as auth:
            auth.exec_driver_sql("SET LOCAL ROLE aqlyra_auth_runtime")
            assert auth.execute(text("SELECT has_table_privilege(current_user,'public.documents','SELECT')")).scalar_one() is False
            assert auth.execute(text("SELECT has_column_privilege(current_user,'public.users','hashed_password','UPDATE')")).scalar_one() is False
            assert auth.execute(text("SELECT has_table_privilege(current_user,'public.users','DELETE')")).scalar_one() is False

        # Real queue login: atomic concurrent claims, no raw private data.
        from app.services import knowledge_index_queue as queue
        from datetime import timedelta
        worker_url = url.set(database=dbname,username="aqlyra_worker_login",
                             password=service_passwords["aqlyra_worker_login"])
        worker_engine = create_engine(worker_url,pool_size=2,max_overflow=0,hide_parameters=True)
        monkeypatch.setattr(settings,"TENANT_RLS_WORKER_DATABASE_URL",
                            SecretStr(worker_url.render_as_string(hide_password=False)))
        monkeypatch.setattr(connection_module,"_worker_queue_session_factory",
                            lambda: sessionmaker(bind=worker_engine,autoflush=False))
        monkeypatch.setattr(queue,"SessionLocal",sessionmaker(bind=tenant_engine,autoflush=False))
        with owner_engine.begin() as raw:
            for subject in (one,two):
                raw.execute(text("UPDATE public.documents SET status='queued',file_extension='.txt',"
                                 "storage_path='cloud://synthetic/'||id WHERE id=:id"),
                            {"id":subject+"-doc-1"})
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims=list(pool.map(lambda _:queue._claim_signed_document(),range(2)))
        assert all(claims)
        assert {c[0] for c in claims}=={one+"-doc-1",two+"-doc-1"}
        assert queue._claim_signed_document() is None
        for document_id,owner_id,claim_time in claims:
            other=two if owner_id==one else one
            with Session(tenant_engine) as db:
                bind_authenticated_tenant(db,other)
                with pytest.raises(PermissionError):
                    queue._load_signed_claim(db,document_id,owner_id,claim_time)
                assert queue._load_signed_claim(db,document_id,other,claim_time) is None
            with Session(tenant_engine) as db:
                bind_authenticated_tenant(db,owner_id)
                assert queue._load_signed_claim(db,document_id,owner_id,claim_time-timedelta(seconds=1)) is None
                assert queue._load_signed_claim(db,document_id,owner_id,claim_time).user_id==owner_id
        with worker_engine.connect() as raw:
            raw.exec_driver_sql("SET LOCAL ROLE aqlyra_worker_runtime")
            for forbidden in ("SELECT storage_path FROM public.documents","SELECT content FROM public.document_chunks",
                              "UPDATE public.documents SET status='ready'","SET ROLE aqlyra_queue_owner",
                              "SELECT aqlyra_admin_metrics.overview()"):
                with pytest.raises(DBAPIError) as error:
                    with raw.begin_nested():
                        raw.exec_driver_sql(forbidden)
                assert error.value.orig.sqlstate=="42501"
            raw.rollback()
        with Session(tenant_engine) as db:
            bind_authenticated_tenant(db,one)
            with pytest.raises(DBAPIError) as error:
                db.execute(text("SELECT * FROM aqlyra_worker_queue.claim_next()"))
            assert error.value.orig.sqlstate=="42501"
        with owner_engine.begin() as raw:
            raw.execute(text("UPDATE public.documents SET updated_at=now()-interval '31 minutes' WHERE id=:id"),
                        {"id":one+"-doc-1"})
        assert queue._reclaim_signed_documents()==1
        reclaimed=queue._claim_signed_document()
        assert reclaimed[0:2]==(one+"-doc-1",one)
        assert reclaimed[2]!=next(c[2] for c in claims if c[1]==one)
        with owner_engine.begin() as raw:
            raw.execute(text("UPDATE public.documents SET status='ready',file_extension='txt',storage_path='synthetic/path' "
                             "WHERE id IN (:a,:b)"),{"a":one+"-doc-1","b":two+"-doc-1"})

        # Real quota service: positive, idempotent, atomic usage events.
        from decimal import Decimal
        from datetime import datetime, timezone
        from app.services.agent_harness_service import _record_daily_usage, AgentBudgetUnavailable
        quota_url = url.set(database=dbname,username="aqlyra_quota_login",
                            password=service_passwords["aqlyra_quota_login"])
        quota_engine = create_engine(quota_url,pool_size=2,max_overflow=0,hide_parameters=True)
        monkeypatch.setattr(settings,"TENANT_RLS_QUOTA_DATABASE_URL",
                            SecretStr(quota_url.render_as_string(hide_password=False)))
        monkeypatch.setattr(connection_module,"_quota_session_factory",
                            lambda: sessionmaker(bind=quota_engine,autoflush=False))
        day = datetime.now(timezone.utc).date()
        event = str(uuid4())
        event_sql = text("SELECT aqlyra_quota.record_usage(CAST(:run AS uuid),CAST(:owner AS uuid),"
                         "CAST(:day AS date),:in_tokens,:out_tokens,CAST(:cost AS numeric))")
        values={"run":event,"owner":one,"day":day,"in_tokens":10,"out_tokens":5,"cost":Decimal("0.00001000")}
        def submit_usage(_):
            with quota_engine.begin() as quota:
                quota.exec_driver_sql("SET LOCAL ROLE aqlyra_quota_runtime")
                return quota.execute(event_sql,values).scalar_one()
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(submit_usage,range(2)))==[False,True]
        with quota_engine.connect() as quota:
            quota.exec_driver_sql("SET LOCAL ROLE aqlyra_quota_runtime")
            for bad in ({**values,"owner":two},
                        {**values,"run":str(uuid4()),"cost":Decimal("-1")},
                        {**values,"run":str(uuid4()),"in_tokens":-1},
                        {**values,"run":str(uuid4()),"day":day+timedelta(days=1)}):
                with pytest.raises(DBAPIError) as error:
                    with quota.begin_nested():
                        quota.execute(event_sql,bad)
                assert error.value.orig.sqlstate=="22023"
            for forbidden in ("SELECT * FROM public.agent_daily_usage",
                              "DELETE FROM aqlyra_quota.usage_events",
                              "UPDATE public.agent_daily_usage SET cost_usd=0",
                              "SELECT content FROM public.document_chunks",
                              "SET ROLE aqlyra_quota_owner"):
                with pytest.raises(DBAPIError) as error:
                    with quota.begin_nested():
                        quota.exec_driver_sql(forbidden)
                assert error.value.orig.sqlstate=="42501"
            quota.rollback()
        second_event = str(uuid4())
        with Session(tenant_engine) as db:
            bind_authenticated_tenant(db,two)
            with pytest.raises(PermissionError):
                _record_daily_usage(db,user_id=one,usage_date=day.isoformat(),
                                    input_tokens=10,output_tokens=5,cost=Decimal("0.01"),run_id=second_event)
            _record_daily_usage(db,user_id=two,usage_date=day.isoformat(),
                                input_tokens=10,output_tokens=5,cost=Decimal("0.01"),run_id=second_event)
            with pytest.raises(AgentBudgetUnavailable,match="already settled"):
                _record_daily_usage(db,user_id=two,usage_date=day.isoformat(),
                                    input_tokens=10,output_tokens=5,cost=Decimal("0.01"),run_id=second_event)
            usage=db.execute(text("SELECT user_id,request_count,cost_usd FROM public.agent_daily_usage")).all()
            assert usage==[(two,1,Decimal("0.01"))]
            for forbidden in (event_sql, text("UPDATE public.agent_daily_usage SET cost_usd=0")):
                with pytest.raises(DBAPIError) as error:
                    with db.begin_nested():
                        db.execute(forbidden,values if forbidden is event_sql else {})
                assert error.value.orig.sqlstate=="42501"
        with owner_engine.connect() as raw:
            usage=dict(raw.execute(text("SELECT user_id,request_count FROM public.agent_daily_usage")).all())
            assert usage=={one:1,two:1}
            assert raw.execute(text("SELECT count(*) FROM aqlyra_quota.usage_events")).scalar_one()==2

        # Paired warmed local queries on the same synthetic dataset. Baseline
        # is owner-filtered application SQL; restricted samples include the
        # real signed transaction hook. This is a diagnostic, not provider SLA.
        query = text("SELECT count(*) FROM public.document_chunks c JOIN public.documents d "
                     "ON d.id=c.document_id WHERE d.user_id=:subject")
        from evaluation.rls_latency import measure_count_latency, percentile
        report = measure_count_latency(owner_engine, tenant_engine, (one,two), bind_authenticated_tenant)
        report["signed_policy_expression"] = "statement_initplan_chunk_unit_embedding_semijoins_validated_unit_fk"
        # Bounded falsification experiment: preserve original gate and frozen
        # runtime. Try pipelining the second v1 exchange with the read-only
        # count, and compare against sequential transport and owner baseline.
        from evaluation.rls_pipeline_probe import measure_pipeline_probe
        pipeline_report = measure_pipeline_probe(
            owner_engine, tenant_engine, (one,two), bind_authenticated_tenant,
            connection_module._install_scoped_tenant_role,
        )
        print("RLS_PIPELINE_PROBE_EVIDENCE "+json.dumps(pipeline_report,sort_keys=True),flush=True)
        # Report a bounded EXPLAIN ANALYZE diagnostic, outside timed samples.
        # No query text, private rows or full plan is logged.
        with Session(tenant_engine) as session:
            bind_authenticated_tenant(session,one)
            plan = session.execute(text("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "+str(query)),
                                   {"subject":one}).scalar_one()[0]
            report["signed_plan_diagnostic"] = {
                "planning_ms":plan["Planning Time"],"execution_ms":plan["Execution Time"],
                "root_node":plan["Plan"]["Node Type"],
                "shared_hit_blocks":plan["Plan"].get("Shared Hit Blocks",0),
                "shared_read_blocks":plan["Plan"].get("Shared Read Blocks",0),
            }
        report["transaction_setup_sql_calls"] = 2
        # Keep original end-to-end comparison and >20% warning unchanged.
        report["performance_gate_met"] = not report["regression_over_20_pct"]
        report["synthetic_documents"] = 40
        report["synthetic_chunks"] = 1000
        report["environment"] = "disposable_local_ci_not_provider"

        # Additional diagnostic: actual dense SQL over identical synthetic
        # vectors, two retrieval statements per transaction. The original
        # single-query gate above stays unchanged and authoritative.
        dense_sql = text(
            "SELECT e.id FROM public.embedding_records e "
            "JOIN public.document_chunks c ON c.id=e.chunk_id "
            "JOIN public.documents d ON d.id=c.document_id "
            "WHERE d.user_id=:subject AND d.status='ready' "
            "AND e.content_hash=c.content_hash AND e.provider_name='synthetic' "
            "AND e.model_name='identical' AND e.dimension=384 "
            "ORDER BY e.embedding <=> CAST(:vector AS vector),e.id LIMIT 8"
        )
        dense_samples = {"baseline_ms": [], "signed_ms": []}
        for i in range(35):
            subject = one if i % 2 == 0 else two
            params = {"subject":subject,"vector":vector}
            # Alternate the arm order to reduce fixed-order warm-cache bias.
            arms = ("baseline_ms","signed_ms") if i % 2 == 0 else ("signed_ms","baseline_ms")
            for label in arms:
                start = perf_counter()
                if label == "baseline_ms":
                    with owner_engine.connect() as raw:
                        for _ in range(2):
                            ids = raw.execute(dense_sql,params).scalars().all()
                            assert len(ids)==8 and all(x.startswith(subject) for x in ids)
                else:
                    with Session(tenant_engine) as session:
                        bind_authenticated_tenant(session,subject)
                        for _ in range(2):
                            ids = session.execute(dense_sql,params).scalars().all()
                            assert len(ids)==8 and all(x.startswith(subject) for x in ids)
                if i >= 5:
                    dense_samples[label].append((perf_counter()-start)*1000)
        report["dense_two_queries_diagnostic"] = {
            label:{"p50":percentile(values,.5),"p95":percentile(values,.95)}
            for label,values in dense_samples.items()
        }
        dense_report = report["dense_two_queries_diagnostic"]
        dense_report["p95_regression_pct"] = round(
            (dense_report["signed_ms"]["p95"]/max(dense_report["baseline_ms"]["p95"],.001)-1)*100,2)
        dense_report["samples_per_arm"] = 30
        dense_report["queries_per_transaction"] = 2
        dense_report["not_a_release_gate"] = True

        # Time transactional migration rollback on isolated data. No policy
        # disabling or permissive changes are committed. Compare complete
        # policy fingerprints and row counts before and after.
        audit_sql = (RLS / "tenant_isolation_catalog_audit.sql").read_text()
        with tenant_engine.connect() as raw:
            prior = raw.execute(text(audit_sql)).mappings().one()
            assert prior["trusted_catalog_shape_met"] is True, dict(prior)
            assert prior["same_document_parent_fk_validated"] is True
            assert prior["same_document_unit_fk_validated"] is True
            assert prior["production_approved"] is False
            # Candidate fingerprints for independent review, not self-approved manifest.
            print("RLS_CATALOG_CANDIDATE " + json.dumps({
                "server_major":prior["server_major"],
                "policies":prior["policy_fingerprints"],
                "account_challenge_policies":prior["account_challenge_policy_fingerprints"],
                "service_roles":prior["service_role_fingerprints"],
                "service_memberships":prior["service_membership_inventory"],
                "metrics_functions":prior["metrics_function_fingerprints"],
                "queue_functions":prior["queue_function_fingerprints"],
                "quota_functions":prior["quota_function_fingerprints"],
                "verifier_sha256":prior["verifier_definition_sha256"],
                "assertion_installer_sha256":prior["assertion_installer_sha256"],
                "trusted_catalog_shape_met":prior["trusted_catalog_shape_met"],
                "reviewed_definition_match_proven":False,
                "production_approved":False,
            },sort_keys=True),flush=True)
        migration_engine = create_engine(
            url.set(database=dbname, username="aqlyra_migration_login",
                    password=service_passwords["aqlyra_migration_login"]),
            hide_parameters=True,
        )
        try:
            start = perf_counter()
            with migration_engine.connect() as migration:
                tx = migration.begin()
                migration.exec_driver_sql("SET LOCAL ROLE aqlyra_migration_owner")
                migration.exec_driver_sql(
                    "ALTER TABLE public.documents NO FORCE ROW LEVEL SECURITY"
                )
                assert migration.execute(text(
                    "SELECT relforcerowsecurity FROM pg_class WHERE oid='public.documents'::regclass"
                )).scalar_one() is False
                tx.rollback()
            with tenant_engine.connect() as raw:
                after = raw.execute(text(audit_sql)).mappings().one()
            assert after["forced_private_tables"] == 20
            assert after["same_document_parent_fk_validated"] is True
            assert after["same_document_unit_fk_validated"] is True
            assert after["policy_fingerprints"] == prior["policy_fingerprints"]
            for field in ("account_challenge_policy_fingerprints","service_role_fingerprints",
                          "service_membership_inventory"):
                assert after[field] == prior[field]
            assert after["assertion_installer_sha256"] == prior["assertion_installer_sha256"]
            assert after["metrics_function_fingerprints"] == prior["metrics_function_fingerprints"]
            assert after["queue_function_fingerprints"] == prior["queue_function_fingerprints"]
            assert after["quota_function_fingerprints"] == prior["quota_function_fingerprints"]
            assert after["verifier_definition_sha256"] == prior["verifier_definition_sha256"]
            inspect(one)
            inspect(two)
            with owner_engine.connect() as raw:
                assert raw.execute(text("SELECT count(*) FROM public.documents")).scalar_one() == 40
                assert raw.execute(text("SELECT count(*) FROM public.document_chunks")).scalar_one() == 1000
            report["transactional_rollback_seconds"] = round(perf_counter()-start,3)
            assert report["transactional_rollback_seconds"] < 900
        finally:
            migration_engine.dispose()
        print("RLS_REHEARSAL_EVIDENCE " + json.dumps(report,sort_keys=True),flush=True)

        # Actual logical restore into a second new database. Use the client
        # inside this job's service container so its major matches PG16/18.
        # Preserve ownership and ACLs; the legacy backup script intentionally
        # strips them and is NOT a signed-RLS recovery procedure.
        import hashlib
        import re
        import subprocess
        import tempfile
        from app.services.user_service import authenticate_user

        container_id = os.environ.get("AQ_RLS_CI_POSTGRES_CONTAINER", "")
        assert re.fullmatch(r"[0-9a-f]{64}", container_id), "CI service container required"
        assert re.fullmatch(r"aqlyra_rls_pool_[0-9a-f]{32}", dbname)
        restore_name = "aqlyra_rls_restore_" + uuid4().hex
        restore_quoted = test_engine.dialect.identifier_preparer.quote(restore_name)
        restore_created = False
        restored_owner = restored_tenant = restored_auth = restored_quota = None
        # Random synthetic database principals; never provision on a provider.
        principal_roles = tuple("aqlyra_probe_" + uuid4().hex for _ in range(2))
        lease_roles = []  # track every disposable role, including partial failures

        def service_command(args, **kwargs):
            # Do not include command output in failures: a dump/restore error
            # may contain synthetic credential or document material.
            result = subprocess.run(
                ["docker", "exec", "-i", container_id, *args],
                stderr=subprocess.DEVNULL, timeout=180, check=False, **kwargs,
            )
            assert result.returncode == 0, "disposable PostgreSQL utility failed"
            return result

        try:
            # Prove the selected service sees the uniquely generated source,
            # not some other PostgreSQL cluster on the runner.
            identity = service_command([
                "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-U", "postgres",
                "-d", dbname, "-c", "SELECT count(*) FROM public.documents"
            ], stdout=subprocess.PIPE).stdout.strip()
            assert identity == b"40"
            started_restore = perf_counter()
            with tempfile.TemporaryDirectory(prefix="aqlyra-rls-restore-") as directory:
                archive = Path(directory) / "database.dump"
                # Private ephemeral directory; never upload this archive.
                with archive.open("xb") as output:
                    archive.chmod(0o600)
                    service_command(["pg_dump", "-U", "postgres", "-d", dbname,
                                     "--format=custom"], stdout=output)
                archive_size = archive.stat().st_size
                assert archive_size > 0
                with archive.open("rb") as source:
                    archive_digest = hashlib.file_digest(source, "sha256").hexdigest()
                with test_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
                    admin.exec_driver_sql("CREATE DATABASE " + restore_quoted + " TEMPLATE template0")
                    restore_created = True
                with archive.open("rb") as source:
                    service_command(["pg_restore", "-U", "postgres", "-d", restore_name,
                                     "--exit-on-error", "--single-transaction"],
                                    stdin=source, stdout=subprocess.DEVNULL)
                with archive.open("rb") as source:
                    assert hashlib.file_digest(source, "sha256").hexdigest() == archive_digest

            restored_owner = create_engine(url.set(database=restore_name),hide_parameters=True)
            restored_tenant = create_engine(
                url.set(database=restore_name,username="aqlyra_api_login",password=password),
                pool_size=1,max_overflow=0,hide_parameters=True)
            restored_auth = create_engine(auth_url.set(database=restore_name),
                                          pool_size=1,max_overflow=0,hide_parameters=True)
            restored_quota = create_engine(quota_url.set(database=restore_name),
                                           pool_size=1,max_overflow=0,hide_parameters=True)
            with restored_tenant.connect() as raw:
                restored = raw.execute(text(audit_sql)).mappings().one()
                assert restored["trusted_catalog_shape_met"] is True
                assert restored["production_approved"] is False
                for field in (
                    "policy_fingerprints","account_challenge_policy_fingerprints",
                    "service_role_fingerprints","service_membership_inventory","verifier_definition_sha256",
                    "assertion_installer_sha256","metrics_function_fingerprints",
                    "queue_function_fingerprints","quota_function_fingerprints",
                    "same_document_parent_fk_validated","same_document_unit_fk_validated","forced_private_tables",
                    "forced_account_challenge_tables",
                ):
                    assert restored[field] == prior[field], field
            with restored_owner.connect() as raw, owner_engine.connect() as source:
                # Compare bounded synthetic row counts and actual data, not
                # just pg_restore's exit code or a successful health check.
                for statement in (
                    "SELECT id,user_id,checksum_sha256,status FROM public.documents ORDER BY id",
                    "SELECT id,document_id,content_hash FROM public.document_chunks ORDER BY id",
                    "SELECT id,chunk_id,content_hash FROM public.embedding_records ORDER BY id",
                    "SELECT user_id,usage_date,request_count,input_tokens,output_tokens,cost_usd FROM public.agent_daily_usage ORDER BY user_id,usage_date",
                    "SELECT run_id,user_id,usage_date,input_tokens,output_tokens,cost_usd FROM aqlyra_quota.usage_events ORDER BY run_id",
                    "SELECT id,auth_epoch,email_verified_at FROM public.users ORDER BY id",
                    "SELECT session_id,generation,user_id,consumed_at,revoked_at FROM public.refresh_sessions ORDER BY session_id,generation",
                ):
                    assert raw.execute(text(statement)).all() == source.execute(text(statement)).all()
            # Restored credentials, signing key and RLS must actually work
            # together through real restricted logins.
            with Session(restored_auth) as auth:
                auth.info[connection_module._AUTH_INFO_KEY] = True
                assert authenticate_user(db=auth,email=two+"@example.com",password=synthetic_password).id == two
            for subject,other in ((one,two),(two,one)):
                with Session(restored_tenant) as session:
                    bind_authenticated_tenant(session,subject)
                    assert session.execute(text("SELECT id FROM public.users")).scalars().all() == [subject]
                    assert session.execute(text("SELECT count(*) FROM public.documents")).scalar_one() == 20
                    assert session.execute(query,{"subject":subject}).scalar_one() == 500
                    assert session.execute(query,{"subject":other}).scalar_one() == 0
                    assert session.execute(text("SELECT count(*) FROM public.agent_daily_usage")).scalar_one() == 1
                    with pytest.raises(DBAPIError) as error:
                        with session.begin_nested():
                            session.execute(text("SELECT hashed_password FROM public.users"))
                    assert error.value.orig.sqlstate == "42501"
            with restored_quota.begin() as quota:
                quota.exec_driver_sql("SET LOCAL ROLE aqlyra_quota_runtime")
                assert quota.execute(event_sql,values).scalar_one() is False
            restore_seconds = round(perf_counter()-started_restore,3)
            assert restore_seconds < 900
            print("RLS_LOGICAL_RESTORE_EVIDENCE " + json.dumps({
                "environment":"disposable_same_cluster_not_provider",
                "server_major":prior["server_major"],
                "archive_bytes":archive_size,"restore_seconds":restore_seconds,
                "policy_and_function_fingerprints_match":True,
                "synthetic_rows_match":True,"restricted_login_and_isolation_pass":True,
                "quota_replay_denied":True,
                "cluster_roles_reused_not_restored":True,
                "offsite_backup_verified":False,"production_approved":False,
            },sort_keys=True),flush=True)
            # A real restricted login can create ordinary temporary tables.
            # Both the runtime guard and the read-only catalog audit must use
            # the actual system relations rather than these caller-owned names.
            shadow_names = (
                "pg_roles", "pg_auth_members", "pg_class", "pg_namespace",
                "pg_proc", "pg_policy", "pg_depend", "pg_policies",
                "pg_constraint", "pg_attribute",
            )
            with restored_tenant.begin() as raw:
                before_shadow = dict(raw.execute(text(audit_sql)).mappings().one())
                assert before_shadow["trusted_catalog_shape_met"] is True
                for name in shadow_names:
                    raw.exec_driver_sql("CREATE TEMP TABLE " + name + " (bogus integer)")
            try:
                with restored_tenant.connect() as raw:
                    after_shadow = dict(raw.execute(text(audit_sql)).mappings().one())
                    assert after_shadow == before_shadow
                with Session(restored_tenant) as session:
                    bind_authenticated_tenant(session,one)
                    assert session.execute(query,{"subject":one}).scalar_one()==500
                    assert session.execute(query,{"subject":two}).scalar_one()==0
                print("RLS_CATALOG_SHADOW_EVIDENCE " + json.dumps({
                    "real_restricted_login": True, "shadowed_catalog_names": len(shadow_names),
                    "strict_audit_unchanged": True, "runtime_isolation_unchanged": True,
                    "production_approved": False,
                },sort_keys=True),flush=True)
            finally:
                with restored_tenant.begin() as raw:
                    raw.exec_driver_sql("DROP TABLE " + ",".join("pg_temp."+name for name in shadow_names))
            # Alternative identity architecture diagnostic, after canonical restore
            # evidence. Only the random restored database is modified. Original
            # signed fixture, policies, benchmark and release gate remain intact.
            # Database-authenticated session_user cannot be forged by a SQL
            # caller without the other principal's login credential.
            principal_engines = []
            try:
                secrets_by_role = {name: secrets.token_hex(32) for name in principal_roles}
                # Capture the canonical signed verifier/policy before the principal-only probe.
                with restored_owner.connect() as operator:
                    canonical_verifier = operator.execute(text(
                        "SELECT pg_get_functiondef('aqlyra_identity.current_tenant()'::regprocedure)"
                    )).scalar_one()
                    canonical_chunk_policy = operator.execute(text(
                        "SELECT pg_get_expr(polqual,polrelid),pg_get_expr(polwithcheck,polrelid) "
                        "FROM pg_policy WHERE polrelid='public.document_chunks'::regclass "
                        "AND polname='aqlyra_tenant_scope'"
                    )).one()
                    assert all(canonical_chunk_policy)
                with restored_owner.begin() as operator:
                    for name in principal_roles:
                        assert re.fullmatch(r"aqlyra_probe_[0-9a-f]{32}", name)
                        operator.exec_driver_sql(
                            "CREATE ROLE " + name + " LOGIN INHERIT NOSUPERUSER NOCREATEDB "
                            "NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '" + secrets_by_role[name] + "'"
                        )
                        operator.exec_driver_sql(
                            "GRANT aqlyra_tenant_runtime TO " + name + " WITH INHERIT TRUE, SET FALSE"
                        )
                    for subject in (one, two):
                        assert re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", subject)
                    # Existing policies retain their expressions and FORCE flags.
                    # The test-only mapping is hardcoded for the two synthetic
                    # identities; no production provisioning/mapping is proposed.
                    operator.exec_driver_sql(
                        "CREATE OR REPLACE FUNCTION aqlyra_identity.current_tenant() "
                        "RETURNS text LANGUAGE sql STABLE SECURITY DEFINER "
                        "SET search_path = pg_catalog, pg_temp AS $principal_probe$ "
                        "SELECT CASE session_user::text WHEN '" + principal_roles[0] +
                        "' THEN '" + one + "'::text WHEN '" + principal_roles[1] +
                        "' THEN '" + two + "'::text ELSE NULL::text END $principal_probe$"
                    )
                for name in principal_roles:
                    principal_engines.append(create_engine(
                        url.set(database=restore_name, username=name, password=secrets_by_role[name]),
                        pool_size=1, max_overflow=0, hide_parameters=True,
                    ))
                for i, principal in enumerate(principal_engines):
                    subject, other = (one, two) if i == 0 else (two, one)
                    for _ in range(2):
                        with principal.connect() as raw:
                            assert raw.execute(text("SELECT session_user")).scalar_one() == principal_roles[i]
                            assert raw.execute(text("SELECT aqlyra_identity.current_tenant()")).scalar_one() == subject
                            # A caller can forge a custom setting but not the
                            # authenticated login. Rollback and pooled reuse
                            # must still resolve to the same principal.
                            raw.execute(text("SELECT set_config('aqlyra.tenant_assertion',:fake,true)"), {"fake":other})
                            raw.execute(text("SELECT set_config('aqlyra.tenant_user_id',:fake,true)"), {"fake":other})
                            assert raw.execute(query,{"subject":subject}).scalar_one() == 500
                            assert raw.execute(query,{"subject":other}).scalar_one() == 0
                            assert raw.execute(text("SELECT count(*) FROM public.document_chunks")).scalar_one() == 500
                            assert raw.execute(text("SELECT id FROM public.users")).scalars().all() == [subject]
                            assert raw.execute(text(
                                "DELETE FROM public.documents WHERE user_id=:subject"
                            ), {"subject":other}).rowcount == 0
                            for forbidden in (
                                "SET ROLE " + principal_roles[1-i],
                                "SET SESSION AUTHORIZATION " + principal_roles[1-i],
                                "SET ROLE aqlyra_tenant_runtime",
                                "SELECT hashed_password FROM public.users",
                                "SELECT secret FROM aqlyra_identity.signing_key",
                            ):
                                with pytest.raises(DBAPIError) as error:
                                    with raw.begin_nested():
                                        raw.exec_driver_sql(forbidden)
                                assert error.value.orig.sqlstate == "42501"
                            raw.rollback()
                # Shared API login has no mapped principal even after its
                # permitted SET ROLE. The alternative does not trust old GUCs.
                with restored_tenant.connect() as raw:
                    raw.exec_driver_sql("SET LOCAL ROLE aqlyra_tenant_runtime")
                    assert raw.execute(text("SELECT aqlyra_identity.current_tenant()")).scalar_one() is None
                    assert raw.execute(text("SELECT count(*) FROM public.documents")).scalar_one() == 0
                # Same count query, 5 warmups, 30 paired measured transactions,
                # both include acquisition/query/rollback. Candidate uses a
                # dedicated pool per synthetic identity: provisioning and
                # connection scaling costs are not measured.
                principal_samples = {"owner_ms": [], "principal_ms": []}
                for i in range(35):
                    subject = (one, two)[i % 2]
                    for label, candidate_engine in (
                        ("owner_ms", restored_owner),
                        ("principal_ms", principal_engines[i % 2]),
                    ):
                        start = perf_counter()
                        with candidate_engine.connect() as raw:
                            assert raw.execute(query,{"subject":subject}).scalar_one() == 500
                        if i >= 5:
                            principal_samples[label].append((perf_counter()-start)*1000)
                principal_report = {
                    label:{"p50":percentile(values,.5),"p95":percentile(values,.95)}
                    for label,values in principal_samples.items()
                }
                principal_report.update({
                    "environment":"disposable_restored_local_ci_only",
                    "p95_regression_pct":round((principal_report["principal_ms"]["p95"] /
                        max(principal_report["owner_ms"]["p95"],.001)-1)*100,2),
                    "samples_per_arm":30,"synthetic_tenants":2,
                    "separate_pools_per_principal":True,"sql_role_escape_and_forgery_denied":True,
                    "not_a_release_gate":True,"original_signed_gate_unchanged":True,
                    "production_approved":False,
                })
                print("RLS_PRINCIPAL_PROBE_EVIDENCE "+json.dumps(principal_report,sort_keys=True),flush=True)
                # Isolate the remaining policy cost: direct tenant ownership
                # on chunks, enforced by a validated composite FK. Only this
                # random restored CI database is changed. No app migration,
                # no production role/pool architecture or gate change.
                with restored_owner.begin() as operator:
                    owner_type = operator.execute(text(
                        "SELECT format_type(atttypid,atttypmod) FROM pg_attribute "
                        "WHERE attrelid='public.documents'::regclass AND attname='user_id' "
                        "AND NOT attisdropped"
                    )).scalar_one()
                    assert re.fullmatch(r"text|uuid|character varying(?:[(][0-9]+[)])?", owner_type)
                    operator.exec_driver_sql(
                        "ALTER TABLE public.document_chunks ADD COLUMN probe_tenant_id " + owner_type
                    )
                    operator.exec_driver_sql(
                        "UPDATE public.document_chunks c SET probe_tenant_id=d.user_id "
                        "FROM public.documents d WHERE d.id=c.document_id"
                    )
                    operator.exec_driver_sql(
                        "ALTER TABLE public.document_chunks ALTER COLUMN probe_tenant_id SET NOT NULL"
                    )
                    operator.exec_driver_sql(
                        "ALTER TABLE public.documents ADD CONSTRAINT uq_probe_document_tenant "
                        "UNIQUE (id,user_id)"
                    )
                    operator.exec_driver_sql(
                        "ALTER TABLE public.document_chunks ADD CONSTRAINT fk_probe_chunk_tenant "
                        "FOREIGN KEY (document_id,probe_tenant_id) "
                        "REFERENCES public.documents(id,user_id) ON DELETE CASCADE"
                    )
                    operator.exec_driver_sql(
                        "CREATE INDEX ix_probe_chunk_tenant ON public.document_chunks(probe_tenant_id,document_id)"
                    )
                    operator.exec_driver_sql(
                        "ALTER POLICY aqlyra_tenant_scope ON public.document_chunks "
                        "USING (probe_tenant_id=(SELECT aqlyra_identity.current_tenant())) "
                        "WITH CHECK (probe_tenant_id=(SELECT aqlyra_identity.current_tenant()))"
                    )
                    operator.exec_driver_sql("ANALYZE public.documents")
                    operator.exec_driver_sql("ANALYZE public.document_chunks")
                    assert operator.execute(text(
                        "SELECT convalidated FROM pg_constraint "
                        "WHERE conrelid='public.document_chunks'::regclass "
                        "AND conname='fk_probe_chunk_tenant'"
                    )).scalar_one() is True
                with restored_owner.connect() as operator:
                    assert operator.execute(text("SELECT count(*) FROM public.document_chunks WHERE chunk_index=100000")).scalar_one() == 0
                for i, principal in enumerate(principal_engines):
                    subject, other = (one,two) if i == 0 else (two,one)
                    with principal.connect() as raw:
                        assert raw.execute(query,{"subject":subject}).scalar_one() == 500
                        assert raw.execute(query,{"subject":other}).scalar_one() == 0
                        assert raw.execute(text("SELECT count(*) FROM public.document_chunks")).scalar_one() == 500
                        assert raw.execute(text(
                            "DELETE FROM public.document_chunks WHERE probe_tenant_id=:other"
                        ),{"other":other}).rowcount == 0
                        own_chunk = subject+"-doc-1-chunk-1"
                        # A unique-index collision can mask the intended composite FK check.
                        # Reserve an unused chunk index in the foreign document, verified by owner below.
                        # Change the parent but retain own tenant -> FK denial;
                        # change the tenant too -> RLS WITH CHECK denial.
                        for sql, code in (
                            ("UPDATE public.document_chunks SET document_id=:foreign_doc,chunk_index=:unused_index WHERE id=:id","23503"),
                            ("UPDATE public.document_chunks SET document_id=:foreign_doc,probe_tenant_id=:other,chunk_index=:unused_index WHERE id=:id","42501"),
                            ("UPDATE public.document_chunks SET probe_tenant_id=NULL WHERE id=:id","42501"),
                        ):
                            with pytest.raises(DBAPIError) as error:
                                with raw.begin_nested():
                                    raw.execute(text(sql),{"id":own_chunk,"foreign_doc":other+"-doc-1","other":other,"unused_index":100000})
                            # PostgreSQL may check NOT NULL before the RLS
                            # expression; either fail-closed outcome is valid.
                            allowed = ("42501","23502") if "NULL" in sql else (code,)
                            assert error.value.orig.sqlstate in allowed
                            if code == "23503":
                                assert error.value.orig.diag.constraint_name == "fk_probe_chunk_tenant"
                        assert raw.execute(text(
                            "UPDATE public.document_chunks SET probe_tenant_id=:subject WHERE id=:id"
                        ),{"subject":subject,"id":own_chunk}).rowcount == 1
                        raw.rollback()
                direct_samples = {"owner_ms": [], "direct_ms": []}
                for i in range(35):
                    subject = (one,two)[i % 2]
                    arms = [("owner_ms",restored_owner),("direct_ms",principal_engines[i % 2])]
                    if i % 2:
                        arms.reverse()
                    for label, candidate_engine in arms:
                        start = perf_counter()
                        with candidate_engine.connect() as raw:
                            assert raw.execute(query,{"subject":subject}).scalar_one() == 500
                        if i >= 5:
                            direct_samples[label].append((perf_counter()-start)*1000)
                direct_report = {
                    label:{"p50":percentile(values,.5),"p95":percentile(values,.95)}
                    for label,values in direct_samples.items()
                }
                direct_report.update({
                    "environment":"disposable_restored_local_ci_only",
                    "p95_regression_pct":round((direct_report["direct_ms"]["p95"] /
                        max(direct_report["owner_ms"]["p95"],.001)-1)*100,2),
                    "samples_per_arm":30,"synthetic_tenants":2,
                    "validated_composite_fk":True,"foreign_reassignment_denied":True,
                    "owner_baseline_remeasured_after_schema_change":True,
                    "not_a_release_gate":True,"original_signed_gate_unchanged":True,
                    "production_approved":False,
                })
                print("RLS_DIRECT_OWNER_PROBE_EVIDENCE "+json.dumps(direct_report,sort_keys=True),flush=True)
                # Factorial diagnostic: reuse the already validated direct-owner
                # column/FK but restore the real signed verifier. Do not confuse
                # a principal-only timing win with a signed-transaction win.
                # Compare both policies on the same physical restored schema.
                direct_predicate = "probe_tenant_id=(SELECT aqlyra_identity.current_tenant())"
                direct_policy = (direct_predicate, direct_predicate)

                def set_probe_chunk_policy(operator, predicates):
                    using, check = predicates
                    operator.exec_driver_sql(
                        "ALTER POLICY aqlyra_tenant_scope ON public.document_chunks "
                        "USING (" + using + ") WITH CHECK (" + check + ")"
                    )

                with restored_owner.begin() as operator:
                    principal_verifier = operator.execute(text(
                        "SELECT pg_get_functiondef('aqlyra_identity.current_tenant()'::regprocedure)"
                    )).scalar_one()
                    assert principal_verifier != canonical_verifier
                    operator.exec_driver_sql(canonical_verifier)
                try:
                    # The actual shared API login and application after_begin
                    # hook must still enforce signed subject, not a writable GUC.
                    prior_assertion = None
                    for subject, other in ((one,two),(two,one)):
                        with Session(restored_tenant) as session:
                            bind_authenticated_tenant(session,subject)
                            assert session.execute(query,{"subject":subject}).scalar_one() == 500
                            assert session.execute(query,{"subject":other}).scalar_one() == 0
                            assert session.execute(text(
                                "SELECT count(*) FROM public.document_chunks"
                            )).scalar_one() == 500
                            assert session.execute(text(
                                "DELETE FROM public.document_chunks WHERE probe_tenant_id=:other"
                            ),{"other":other}).rowcount == 0
                            own_chunk = subject+"-doc-1-chunk-1"
                            for sql, code in (
                                ("UPDATE public.document_chunks SET document_id=:foreign_doc,chunk_index=100000 WHERE id=:id","23503"),
                                ("UPDATE public.document_chunks SET document_id=:foreign_doc,probe_tenant_id=:other,chunk_index=100000 WHERE id=:id","42501"),
                            ):
                                with pytest.raises(DBAPIError) as error:
                                    with session.begin_nested():
                                        session.execute(text(sql),{"id":own_chunk,
                                            "foreign_doc":other+"-doc-1","other":other})
                                assert error.value.orig.sqlstate == code
                                if code == "23503":
                                    assert error.value.orig.diag.constraint_name == "fk_probe_chunk_tenant"
                            valid_assertion = session.execute(text(
                                "SELECT current_setting('aqlyra.tenant_assertion',true)"
                            )).scalar_one()
                            assert valid_assertion
                            session.execute(text(
                                "SELECT set_config('aqlyra.tenant_assertion',:value,true)"
                            ),{"value":prior_assertion or "invalid"})
                            assert session.execute(text(
                                "SELECT count(*) FROM public.document_chunks"
                            )).scalar_one() == 0
                            prior_assertion = valid_assertion
                    # Check replay/forgery did not poison the same pooled login.
                    with Session(restored_tenant) as session:
                        bind_authenticated_tenant(session,one)
                        assert session.execute(query,{"subject":one}).scalar_one() == 500
                    signed_direct_batches = []
                    for batch in range(3):
                        variants = [("semijoin",canonical_chunk_policy),("direct",direct_policy)]
                        if batch % 2:
                            variants.reverse()
                        for variant, predicates in variants:
                            with restored_owner.begin() as operator:
                                set_probe_chunk_policy(operator,predicates)
                            measured = measure_count_latency(
                                restored_owner,restored_tenant,(one,two),bind_authenticated_tenant
                            )
                            signed_direct_batches.append({"batch":batch,"variant":variant,**measured})
                    print("RLS_SIGNED_DIRECT_OWNER_PROBE_EVIDENCE "+json.dumps({
                        "environment":"disposable_restored_local_ci_only",
                        "batches":signed_direct_batches,
                        "shared_api_login":True,"original_signed_hook":True,
                        "same_physical_schema":True,"all_variants_reported":True,
                        "validated_composite_fk":True,"foreign_reassignment_denied":True,
                        "forgery_and_rollback_replay_denied":True,
                        "not_a_release_gate":True,"original_signed_gate_unchanged":True,
                        "production_approved":False,
                    },sort_keys=True),flush=True)
                finally:
                    # The existing principal/invoker/registry probes follow;
                    # return them to their exact expected diagnostic state.
                    with restored_owner.begin() as operator:
                        operator.exec_driver_sql(principal_verifier)
                        set_probe_chunk_policy(operator,direct_policy)
                # A principal-derived identity needs no elevated privileges:
                # this exact synthetic SQL body only reads session_user and
                # uses literal mappings. Unlike signed v1, it has no private
                # key or table lookup. Test whether removing the definer and
                # per-function GUC barrier enables a cheaper policy plan.
                # Never apply this to the actual signed verifier.
                invoker_batches = []
                for batch in range(3):
                    variants = ("definer", "invoker") if batch % 2 == 0 else ("invoker", "definer")
                    for variant in variants:
                        with restored_owner.begin() as operator:
                            if variant == "invoker":
                                operator.exec_driver_sql(
                                    "ALTER FUNCTION aqlyra_identity.current_tenant() SECURITY INVOKER"
                                )
                                operator.exec_driver_sql(
                                    "ALTER FUNCTION aqlyra_identity.current_tenant() RESET ALL"
                                )
                            else:
                                operator.exec_driver_sql(
                                    "ALTER FUNCTION aqlyra_identity.current_tenant() SECURITY DEFINER"
                                )
                                operator.exec_driver_sql(
                                    "ALTER FUNCTION aqlyra_identity.current_tenant() SET search_path TO pg_catalog, pg_temp"
                                )
                            mode = operator.execute(text(
                                "SELECT prosecdef,proconfig FROM pg_proc "
                                "WHERE oid='aqlyra_identity.current_tenant()'::regprocedure"
                            )).one()
                            assert mode[0] is (variant == "definer")
                            if variant == "invoker":
                                assert mode[1] is None
                        for i, principal in enumerate(principal_engines):
                            subject, other = (one,two) if i == 0 else (two,one)
                            with principal.connect() as raw:
                                raw.execute(text("SELECT set_config('aqlyra.tenant_user_id',:fake,true)"),{"fake":other})
                                raw.execute(text("SELECT set_config('aqlyra.tenant_assertion',:fake,true)"),{"fake":other})
                                # Hostile search_path cannot affect the literal
                                # SQL identity expression or qualified policy calls.
                                raw.exec_driver_sql("SET LOCAL search_path TO pg_temp, public, pg_catalog")
                                assert raw.execute(text("SELECT aqlyra_identity.current_tenant()")).scalar_one() == subject
                                assert raw.execute(query,{"subject":subject}).scalar_one() == 500
                                assert raw.execute(query,{"subject":other}).scalar_one() == 0
                                assert raw.execute(text("SELECT count(*) FROM public.document_chunks")).scalar_one() == 500
                                assert raw.execute(text(
                                    "DELETE FROM public.document_chunks WHERE probe_tenant_id=:other"
                                ),{"other":other}).rowcount == 0
                                for forbidden in (
                                    "SET ROLE " + principal_roles[1-i],
                                    "SET SESSION AUTHORIZATION " + principal_roles[1-i],
                                    "SELECT secret FROM aqlyra_identity.signing_key",
                                ):
                                    with pytest.raises(DBAPIError) as error:
                                        with raw.begin_nested():
                                            raw.exec_driver_sql(forbidden)
                                    assert error.value.orig.sqlstate == "42501"
                                raw.rollback()
                        with restored_tenant.connect() as raw:
                            raw.exec_driver_sql("SET LOCAL ROLE aqlyra_tenant_runtime")
                            assert raw.execute(text("SELECT aqlyra_identity.current_tenant()")).scalar_one() is None
                            assert raw.execute(text("SELECT count(*) FROM public.document_chunks")).scalar_one() == 0
                        timings = {"owner_ms": [], "principal_ms": []}
                        for i in range(35):
                            subject = (one,two)[i % 2]
                            arms = [("owner_ms",restored_owner),("principal_ms",principal_engines[i % 2])]
                            if (i+batch) % 2:
                                arms.reverse()
                            for label,candidate_engine in arms:
                                start = perf_counter()
                                with candidate_engine.connect() as raw:
                                    assert raw.execute(query,{"subject":subject}).scalar_one() == 500
                                if i >= 5:
                                    timings[label].append((perf_counter()-start)*1000)
                        result = {label:{"p50":percentile(values,.5),"p95":percentile(values,.95)}
                                  for label,values in timings.items()}
                        result.update({"batch":batch,"variant":variant,
                            "p95_regression_pct":round((result["principal_ms"]["p95"] /
                                max(result["owner_ms"]["p95"],.001)-1)*100,2)})
                        invoker_batches.append(result)
                print("RLS_INVOKER_PROBE_EVIDENCE "+json.dumps({
                    "environment":"disposable_restored_local_ci_only",
                    "batches":invoker_batches,"samples_per_arm_per_batch":30,
                    "synthetic_tenants":2,"security_probes_passed":True,
                    "not_a_release_gate":True,"original_signed_gate_unchanged":True,
                    "production_approved":False,
                },sort_keys=True),flush=True)
                # Move beyond literal two-tenant mappings: protected registry
                # prototype, still restricted to the disposable restored DB.
                # OID and name are both required, so ordinary role recreation
                # or rename cannot silently rebind an old mapping.
                with restored_owner.begin() as operator:
                    operator.exec_driver_sql(
                        "CREATE TABLE aqlyra_identity.probe_principals ("
                        "role_oid oid PRIMARY KEY, role_name name UNIQUE NOT NULL, "
                        "tenant_id text UNIQUE NOT NULL, enabled boolean NOT NULL DEFAULT false)"
                    )
                    operator.exec_driver_sql(
                        "ALTER TABLE aqlyra_identity.probe_principals OWNER TO aqlyra_identity_verifier"
                    )
                    operator.exec_driver_sql(
                        "REVOKE ALL ON aqlyra_identity.probe_principals FROM PUBLIC, aqlyra_tenant_runtime, aqlyra_api_login"
                    )
                    for name, subject in zip(principal_roles,(one,two)):
                        assert operator.execute(text(
                            "INSERT INTO aqlyra_identity.probe_principals "
                            "SELECT oid,rolname,:subject,true FROM pg_catalog.pg_roles WHERE rolname=:role"
                        ),{"role":name,"subject":subject}).rowcount == 1
                    # Disabled registry rows model index cardinality only, NOT
                    # real provider login count or connection-pool scalability.
                    operator.exec_driver_sql(
                        "INSERT INTO aqlyra_identity.probe_principals "
                        "SELECT (1000000000+i)::oid, ('probe_disabled_'||i)::name, "
                        "md5('synthetic-registry-'||i)::uuid::text,false "
                        "FROM generate_series(1,10000) AS i"
                    )
                    operator.exec_driver_sql("ANALYZE aqlyra_identity.probe_principals")
                    operator.exec_driver_sql(
                        "CREATE OR REPLACE FUNCTION aqlyra_identity.current_tenant() "
                        "RETURNS text LANGUAGE sql STABLE SECURITY DEFINER "
                        "SET search_path = pg_catalog, pg_temp AS $registry_probe$ "
                        "SELECT p.tenant_id FROM aqlyra_identity.probe_principals p "
                        "JOIN pg_catalog.pg_roles r ON r.oid=p.role_oid AND r.rolname=p.role_name "
                        "WHERE r.rolname=session_user AND p.enabled $registry_probe$"
                    )
                for i,principal in enumerate(principal_engines):
                    subject,other = (one,two) if i == 0 else (two,one)
                    with principal.connect() as raw:
                        assert raw.execute(text("SELECT aqlyra_identity.current_tenant()")).scalar_one() == subject
                        assert raw.execute(query,{"subject":subject}).scalar_one() == 500
                        assert raw.execute(query,{"subject":other}).scalar_one() == 0
                        for forbidden in (
                            "SELECT * FROM aqlyra_identity.probe_principals",
                            "UPDATE aqlyra_identity.probe_principals SET enabled=true",
                            "SELECT secret FROM aqlyra_identity.signing_key",
                            "SET ROLE "+principal_roles[1-i],
                            "SET SESSION AUTHORIZATION "+principal_roles[1-i],
                        ):
                            with pytest.raises(DBAPIError) as error:
                                with raw.begin_nested():
                                    raw.exec_driver_sql(forbidden)
                                assert error.value.orig.sqlstate == "42501"
                        raw.rollback()
                with restored_tenant.connect() as raw:
                    raw.exec_driver_sql("SET LOCAL ROLE aqlyra_tenant_runtime")
                    assert raw.execute(text("SELECT aqlyra_identity.current_tenant()")).scalar_one() is None
                    assert raw.execute(text("SELECT count(*) FROM public.document_chunks")).scalar_one() == 0
                # Test revocation against an already-open READ COMMITTED
                # transaction and pooled reuse. Long-lived snapshot isolation
                # can retain stale registry visibility; production revocation
                # additionally requires trusted termination/drain of sessions.
                with principal_engines[0].connect().execution_options(isolation_level="READ COMMITTED") as raw:
                    assert raw.execute(query,{"subject":one}).scalar_one() == 500
                    with restored_owner.begin() as operator:
                        assert operator.execute(text(
                            "UPDATE aqlyra_identity.probe_principals SET enabled=false WHERE role_name=:role"
                        ),{"role":principal_roles[0]}).rowcount == 1
                    assert raw.execute(text("SELECT aqlyra_identity.current_tenant()")).scalar_one() is None
                    assert raw.execute(query,{"subject":one}).scalar_one() == 0
                    raw.rollback()
                with principal_engines[0].connect() as raw:
                    assert raw.execute(query,{"subject":one}).scalar_one() == 0
                with principal_engines[1].connect() as raw:
                    assert raw.execute(query,{"subject":two}).scalar_one() == 500
                with restored_owner.begin() as operator:
                    assert operator.execute(text(
                        "UPDATE aqlyra_identity.probe_principals SET enabled=true WHERE role_name=:role"
                    ),{"role":principal_roles[0]}).rowcount == 1
                # An old registry entry with the wrong OID cannot authorize
                # the same login name. Restore the real OID before measuring.
                with restored_owner.begin() as operator:
                    assert operator.execute(text(
                        "UPDATE aqlyra_identity.probe_principals SET role_oid=999999999::oid WHERE role_name=:role"
                    ),{"role":principal_roles[0]}).rowcount == 1
                with principal_engines[0].connect() as raw:
                    assert raw.execute(query,{"subject":one}).scalar_one() == 0
                with restored_owner.begin() as operator:
                    assert operator.execute(text(
                        "UPDATE aqlyra_identity.probe_principals p SET role_oid=r.oid "
                        "FROM pg_catalog.pg_roles r WHERE p.role_name=:role AND r.rolname=p.role_name"
                    ),{"role":principal_roles[0]}).rowcount == 1
                registry_batches = []
                for batch in range(3):
                    timings = {"owner_ms": [], "registry_ms": []}
                    for i in range(35):
                        subject=(one,two)[i%2]
                        arms=[("owner_ms",restored_owner),("registry_ms",principal_engines[i%2])]
                        if (i+batch)%2:
                            arms.reverse()
                        for label,candidate_engine in arms:
                            start=perf_counter()
                            with candidate_engine.connect() as raw:
                                assert raw.execute(query,{"subject":subject}).scalar_one()==500
                            if i>=5:
                                timings[label].append((perf_counter()-start)*1000)
                    result={label:{"p50":percentile(values,.5),"p95":percentile(values,.95)}
                            for label,values in timings.items()}
                    result["p95_regression_pct"]=round((result["registry_ms"]["p95"] /
                        max(result["owner_ms"]["p95"],.001)-1)*100,2)
                    registry_batches.append(result)
                print("RLS_REGISTRY_PROBE_EVIDENCE "+json.dumps({
                    "environment":"disposable_restored_local_ci_only",
                    "batches":registry_batches,"samples_per_arm_per_batch":30,
                    "registry_rows":10002,"real_synthetic_logins":2,
                    "read_committed_revocation_passed":True,"wrong_role_oid_denied":True,
                    "registry_acl_passed":True,"long_snapshot_revocation_not_proven":True,
                    "provider_role_or_pool_scalability_not_proven":True,
                    "not_a_release_gate":True,"original_signed_gate_unchanged":True,
                    "production_approved":False,
                },sort_keys=True),flush=True)
                # PG16 registry overhead is materially higher than PG18.
                # Resolve the authenticated role name through PostgreSQL's
                # regrole lookup rather than joining the pg_roles view.
                # Both OID and exact name remain mandatory, and the registry
                # must be read on every statement. No identity caching.
                with restored_owner.begin() as operator:
                    operator.exec_driver_sql(
                        "CREATE OR REPLACE FUNCTION aqlyra_identity.current_tenant() "
                        "RETURNS text LANGUAGE sql STABLE SECURITY DEFINER "
                        "SET search_path = pg_catalog, pg_temp AS $registry_oid_probe$ "
                        "SELECT p.tenant_id FROM aqlyra_identity.probe_principals p "
                        "WHERE p.role_oid=pg_catalog.to_regrole(pg_catalog.quote_ident(session_user::text))::oid "
                        "AND p.role_name=session_user AND p.enabled $registry_oid_probe$"
                    )
                for i,principal in enumerate(principal_engines):
                    subject,other = (one,two) if i == 0 else (two,one)
                    with principal.connect() as raw:
                        assert raw.execute(text("SELECT aqlyra_identity.current_tenant()")).scalar_one()==subject
                        raw.execute(text("SELECT set_config('aqlyra.tenant_user_id',:fake,true)"),{"fake":other})
                        raw.exec_driver_sql("SET LOCAL search_path TO pg_temp,public,pg_catalog")
                        assert raw.execute(query,{"subject":subject}).scalar_one()==500
                        assert raw.execute(query,{"subject":other}).scalar_one()==0
                        for forbidden in (
                            "SELECT * FROM aqlyra_identity.probe_principals",
                            "UPDATE aqlyra_identity.probe_principals SET enabled=true",
                            "SET ROLE "+principal_roles[1-i],
                            "SET SESSION AUTHORIZATION "+principal_roles[1-i],
                        ):
                            with pytest.raises(DBAPIError) as error:
                                with raw.begin_nested():
                                    raw.exec_driver_sql(forbidden)
                                assert error.value.orig.sqlstate=="42501"
                        raw.rollback()
                with restored_tenant.connect() as raw:
                    raw.exec_driver_sql("SET LOCAL ROLE aqlyra_tenant_runtime")
                    assert raw.execute(text("SELECT aqlyra_identity.current_tenant()")).scalar_one() is None
                    assert raw.execute(text("SELECT count(*) FROM public.document_chunks")).scalar_one()==0
                with principal_engines[0].connect().execution_options(isolation_level="READ COMMITTED") as raw:
                    assert raw.execute(query,{"subject":one}).scalar_one()==500
                    with restored_owner.begin() as operator:
                        assert operator.execute(text(
                            "UPDATE aqlyra_identity.probe_principals SET enabled=false WHERE role_name=:role"
                        ),{"role":principal_roles[0]}).rowcount==1
                    assert raw.execute(query,{"subject":one}).scalar_one()==0
                    raw.rollback()
                with principal_engines[0].connect() as raw:
                    assert raw.execute(query,{"subject":one}).scalar_one()==0
                with restored_owner.begin() as operator:
                    assert operator.execute(text(
                        "UPDATE aqlyra_identity.probe_principals SET enabled=true,role_oid=999999999::oid "
                        "WHERE role_name=:role"
                    ),{"role":principal_roles[0]}).rowcount==1
                with principal_engines[0].connect() as raw:
                    assert raw.execute(query,{"subject":one}).scalar_one()==0
                with principal_engines[1].connect() as raw:
                    assert raw.execute(query,{"subject":two}).scalar_one()==500
                with restored_owner.begin() as operator:
                    assert operator.execute(text(
                        "UPDATE aqlyra_identity.probe_principals p SET role_oid=r.oid "
                        "FROM pg_catalog.pg_roles r WHERE p.role_name=:role AND r.rolname=p.role_name"
                    ),{"role":principal_roles[0]}).rowcount==1
                # Explicitly expose the revocation limitation under a retained
                # transaction snapshot. This is a diagnostic, not a fix.
                with principal_engines[0].connect().execution_options(isolation_level="REPEATABLE READ") as raw:
                    assert raw.execute(query,{"subject":one}).scalar_one()==500
                    with restored_owner.begin() as operator:
                        assert operator.execute(text(
                            "UPDATE aqlyra_identity.probe_principals SET enabled=false WHERE role_name=:role"
                        ),{"role":principal_roles[0]}).rowcount==1
                    stale_snapshot_rows=raw.execute(query,{"subject":one}).scalar_one()
                    assert stale_snapshot_rows==500
                    raw.rollback()
                with principal_engines[0].connect() as raw:
                    assert raw.execute(query,{"subject":one}).scalar_one()==0
                with restored_owner.begin() as operator:
                    assert operator.execute(text(
                        "UPDATE aqlyra_identity.probe_principals SET enabled=true WHERE role_name=:role"
                    ),{"role":principal_roles[0]}).rowcount==1
                oid_registry_batches=[]
                for batch in range(3):
                    timings={"owner_ms":[],"registry_ms":[]}
                    for i in range(35):
                        subject=(one,two)[i%2]
                        arms=[("owner_ms",restored_owner),("registry_ms",principal_engines[i%2])]
                        if (i+batch)%2:
                            arms.reverse()
                        for label,candidate_engine in arms:
                            start=perf_counter()
                            with candidate_engine.connect() as raw:
                                assert raw.execute(query,{"subject":subject}).scalar_one()==500
                            if i>=5:
                                timings[label].append((perf_counter()-start)*1000)
                    result={label:{"p50":percentile(values,.5),"p95":percentile(values,.95)}
                            for label,values in timings.items()}
                    result["p95_regression_pct"]=round((result["registry_ms"]["p95"] /
                        max(result["owner_ms"]["p95"],.001)-1)*100,2)
                    oid_registry_batches.append(result)
                print("RLS_OID_REGISTRY_PROBE_EVIDENCE "+json.dumps({
                    "environment":"disposable_restored_local_ci_only",
                    "batches":oid_registry_batches,"samples_per_arm_per_batch":30,
                    "registry_rows":10002,"real_synthetic_logins":2,
                    "read_committed_revocation_passed":True,"wrong_role_oid_denied":True,
                    "registry_acl_passed":True,"repeatable_read_stale_rows":stale_snapshot_rows,
                    "long_snapshot_revocation_requires_session_drain":True,
                    "provider_role_or_pool_scalability_not_proven":True,
                    "not_a_release_gate":True,"original_signed_gate_unchanged":True,
                    "production_approved":False,
                },sort_keys=True),flush=True)
                # Compare an enabled-only covering index against the existing
                # PK/name indexes using the same OID verifier and count query.
                # The generated disabled names have no real login credentials.
                # Treat them as enabled only for cardinality stress, not as
                # proof of 10,002 active database connections.
                with restored_owner.begin() as operator:
                    assert operator.execute(text(
                        "UPDATE aqlyra_identity.probe_principals SET enabled=true "
                        "WHERE role_name::text LIKE 'probe_disabled_%'"
                    )).rowcount==10000
                with restored_owner.connect().execution_options(isolation_level="AUTOCOMMIT") as operator:
                    operator.exec_driver_sql("VACUUM (ANALYZE) aqlyra_identity.probe_principals")
                covering_batches=[]
                for batch in range(3):
                    variants=("existing","covering") if batch%2==0 else ("covering","existing")
                    for variant in variants:
                        with restored_owner.begin() as operator:
                            if variant=="covering":
                                operator.exec_driver_sql(
                                    "CREATE INDEX IF NOT EXISTS ix_probe_enabled_principal "
                                    "ON aqlyra_identity.probe_principals(role_oid,role_name) "
                                    "INCLUDE (tenant_id) WHERE enabled"
                                )
                            else:
                                operator.exec_driver_sql(
                                    "DROP INDEX IF EXISTS aqlyra_identity.ix_probe_enabled_principal"
                                )
                            # Function-level EXPLAIN would conceal its internal
                            # plan; inspect the equivalent indexed lookup as
                            # the test operator, without disabling seq scans.
                            plan=operator.execute(text(
                                "EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) "
                                "SELECT tenant_id FROM aqlyra_identity.probe_principals "
                                "WHERE role_oid=pg_catalog.to_regrole(pg_catalog.quote_ident(CAST(:role AS text)))::oid "
                                "AND role_name=CAST(:role AS name) AND enabled"
                            ),{"role":principal_roles[0]}).scalar_one()
                            if isinstance(plan,str):
                                plan=json.loads(plan)
                            lookup_plan=plan[0]["Plan"]
                        for i,principal in enumerate(principal_engines):
                            subject,other=(one,two) if i==0 else (two,one)
                            with principal.connect() as raw:
                                assert raw.execute(text(
                                    "SELECT aqlyra_identity.current_tenant()"
                                )).scalar_one()==subject
                                assert raw.execute(query,{"subject":subject}).scalar_one()==500
                                assert raw.execute(query,{"subject":other}).scalar_one()==0
                        timings={"owner_ms":[],"registry_ms":[]}
                        for i in range(65):
                            subject=(one,two)[i%2]
                            arms=[("owner_ms",restored_owner),("registry_ms",principal_engines[i%2])]
                            if (i+batch)%2:
                                arms.reverse()
                            for label,candidate_engine in arms:
                                start=perf_counter()
                                with candidate_engine.connect() as raw:
                                    assert raw.execute(query,{"subject":subject}).scalar_one()==500
                                if i>=5:
                                    timings[label].append((perf_counter()-start)*1000)
                        result={label:{"p50":percentile(values,.5),"p95":percentile(values,.95)}
                                for label,values in timings.items()}
                        result.update({
                            "batch":batch,"variant":variant,
                            "p95_regression_pct":round((result["registry_ms"]["p95"] /
                                max(result["owner_ms"]["p95"],.001)-1)*100,2),
                            "lookup_node":lookup_plan["Node Type"],
                            "lookup_index":lookup_plan.get("Index Name"),
                            "lookup_heap_fetches":lookup_plan.get("Heap Fetches"),
                            "lookup_actual_total_ms":lookup_plan.get("Actual Total Time"),
                        })
                        covering_batches.append(result)
                # Preserve the original disabled-fixture state before session
                # drain. The covering index does not cache stale identity.
                with restored_owner.begin() as operator:
                    assert operator.execute(text(
                        "UPDATE aqlyra_identity.probe_principals SET enabled=false "
                        "WHERE role_name::text LIKE 'probe_disabled_%'"
                    )).rowcount==10000
                print("RLS_COVERING_REGISTRY_PROBE_EVIDENCE "+json.dumps({
                    "environment":"disposable_restored_local_ci_only",
                    "batches":covering_batches,"samples_per_arm_per_batch":60,
                    "registry_rows":10002,"enabled_rows_during_benchmark":10002,
                    "real_synthetic_logins":2,"all_variants_reported":True,
                    "not_a_release_gate":True,"original_signed_gate_unchanged":True,
                    "production_approved":False,
                },sort_keys=True),flush=True)
                # Revocation is not complete until new logins are denied AND
                # existing snapshots are drained. Demonstrate the ordered
                # lifecycle on our two disposable roles, never on live Neon.
                # All termination predicates are restricted to the random
                # restored database, the exact generated role and known PID.
                revoked_role=principal_roles[0]
                assert re.fullmatch(r"aqlyra_probe_[0-9a-f]{32}",revoked_role)
                with principal_engines[0].connect().execution_options(
                    isolation_level="REPEATABLE READ"
                ) as revoked, principal_engines[1].connect() as unaffected:
                    revoked_pid=revoked.execute(text("SELECT pg_backend_pid()")).scalar_one()
                    unaffected_pid=unaffected.execute(text("SELECT pg_backend_pid()")).scalar_one()
                    assert revoked_pid!=unaffected_pid
                    assert revoked.execute(query,{"subject":one}).scalar_one()==500
                    assert unaffected.execute(query,{"subject":two}).scalar_one()==500
                    with restored_owner.begin() as operator:
                        assert operator.execute(text("SELECT current_database()")).scalar_one()==restore_name
                        assert operator.execute(text(
                            "UPDATE aqlyra_identity.probe_principals SET enabled=false WHERE role_name=:role"
                        ),{"role":revoked_role}).rowcount==1
                        operator.exec_driver_sql("ALTER ROLE "+revoked_role+" NOLOGIN")
                    # NOLOGIN and registry disable must commit before drain.
                    # A fresh direct login may not sneak in between these steps.
                    fresh=create_engine(
                        url.set(database=restore_name,username=revoked_role,password=secrets_by_role[revoked_role]),
                        pool_size=1,max_overflow=0,hide_parameters=True,
                    )
                    try:
                        with pytest.raises(DBAPIError) as error:
                            with fresh.connect():
                                pytest.fail("revoked principal obtained a fresh database login")
                        # Startup errors may not expose SQLSTATE through libpq.
                        assert (
                            getattr(error.value.orig,"sqlstate",None)=="28000"
                            or "not permitted to log in" in str(error.value.orig).lower()
                        )
                    finally:
                        fresh.dispose()
                    # Disabling future auth alone does not invalidate an old snapshot.
                    assert revoked.execute(query,{"subject":one}).scalar_one()==500
                    with restored_owner.begin() as operator:
                        assert operator.execute(text(
                            "SELECT pg_terminate_backend(pid,5000) FROM pg_catalog.pg_stat_activity "
                            "WHERE pid=:pid AND datname=:db AND usename=:role "
                            "AND pid<>pg_backend_pid() AND backend_type='client backend'"
                        ),{"pid":revoked_pid,"db":restore_name,"role":revoked_role}).scalar_one() is True
                    with pytest.raises(DBAPIError) as error:
                        revoked.execute(query,{"subject":one})
                    assert error.value.connection_invalidated or getattr(
                        error.value.orig,"sqlstate",None
                    ) in ("57P01","08003","08006")
                    revoked.rollback()
                    assert unaffected.execute(text("SELECT pg_backend_pid()")).scalar_one()==unaffected_pid
                    assert unaffected.execute(query,{"subject":two}).scalar_one()==500
                    assert unaffected.execute(query,{"subject":one}).scalar_one()==0
                principal_engines[0].dispose()
                with pytest.raises(DBAPIError) as error:
                    with principal_engines[0].connect():
                        pytest.fail("revoked pooled principal reconnected")
                assert (
                    getattr(error.value.orig,"sqlstate",None)=="28000"
                    or "not permitted to log in" in str(error.value.orig).lower()
                )
                with restored_owner.connect() as operator:
                    assert operator.execute(text(
                        "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE datname=:db AND usename=:role"
                    ),{"db":restore_name,"role":revoked_role}).scalar_one()==0
                    assert operator.execute(text(
                        "SELECT rolcanlogin FROM pg_catalog.pg_roles WHERE rolname=:role"
                    ),{"role":revoked_role}).scalar_one() is False
                print("RLS_SESSION_DRAIN_PROBE_EVIDENCE "+json.dumps({
                    "environment":"disposable_restored_local_ci_only",
                    "registry_disabled_before_drain":True,"new_login_denied":True,
                    "retained_snapshot_connection_terminated":True,
                    "revoked_pool_reconnect_denied":True,"other_tenant_unaffected":True,
                    "remaining_revoked_sessions":0,"synthetic_logins":2,
                    "provider_termination_privilege_not_proven":True,
                    "production_broker_not_implemented":True,
                    "not_a_release_gate":True,"production_approved":False,
                },sort_keys=True),flush=True)
                # Bounded ephemeral-principal architecture: never reassign an
                # authenticated role name/OID to another subject. A capacity-one
                # slot must retire its entire old identity before acquiring a new
                # one. This tests a NEW lease lifecycle, not a warmed per-tenant
                # pool or the previous revocation-only diagnostic.
                from time import perf_counter_ns
                from evaluation.rls_latency import summarize_count_samples

                principal_engines[1].dispose()
                with restored_owner.begin() as operator:
                    assert operator.execute(text(
                        "SELECT current_database()"
                    )).scalar_one() == restore_name
                    operator.exec_driver_sql("ALTER ROLE "+principal_roles[1]+" NOLOGIN")
                    assert operator.execute(text(
                        "DELETE FROM aqlyra_identity.probe_principals "
                        "WHERE role_name IN (:first,:second)"
                    ),{"first":principal_roles[0],"second":principal_roles[1]}).rowcount == 2
                with restored_owner.connect() as operator:
                    assert operator.execute(text(
                        "SELECT count(*) FROM pg_catalog.pg_stat_activity "
                        "WHERE datname=:db AND usename IN (:first,:second)"
                    ),{"db":restore_name,"first":principal_roles[0],"second":principal_roles[1]}).scalar_one()==0

                def run_ephemeral_lease(subject, *, verify=False, retired=None):
                    name = "aqlyra_probe_" + uuid4().hex
                    assert re.fullmatch(r"aqlyra_probe_[0-9a-f]{32}", name)
                    lease_roles.append(name)
                    password = secrets.token_hex(32)
                    engine = None
                    created = False
                    try:
                        # Atomic provisioning; do not publish a login before its
                        # protected, immutable subject mapping is committed.
                        with restored_owner.begin() as operator:
                            assert operator.execute(text(
                                "SELECT count(*) FROM aqlyra_identity.probe_principals WHERE enabled"
                            )).scalar_one() == 0
                            operator.exec_driver_sql(
                                "CREATE ROLE "+name+" LOGIN INHERIT NOSUPERUSER NOCREATEDB "
                                "NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '"+password+"'"
                            )
                            operator.exec_driver_sql(
                                "GRANT aqlyra_tenant_runtime TO "+name+" WITH INHERIT TRUE, SET FALSE"
                            )
                            assert operator.execute(text(
                                "INSERT INTO aqlyra_identity.probe_principals "
                                "SELECT oid,rolname,:subject,true FROM pg_catalog.pg_roles WHERE rolname=:role"
                            ),{"subject":subject,"role":name}).rowcount == 1
                        created = True
                        engine = create_engine(url.set(database=restore_name,username=name,password=password),
                            pool_size=1,max_overflow=0,hide_parameters=True)
                        with engine.connect() as raw:
                            assert raw.execute(query,{"subject":subject}).scalar_one()==500
                            if verify:
                                other = two if subject==one else one
                                assert raw.execute(text("SELECT session_user")).scalar_one()==name
                                assert raw.execute(text("SELECT aqlyra_identity.current_tenant()")).scalar_one()==subject
                                raw.execute(text("SELECT set_config('aqlyra.tenant_assertion',:fake,true)"),{"fake":other})
                                assert raw.execute(query,{"subject":other}).scalar_one()==0
                                assert raw.execute(text("SELECT count(*) FROM public.document_chunks")).scalar_one()==500
                                for forbidden in (
                                    "SELECT * FROM aqlyra_identity.probe_principals",
                                    "SELECT secret FROM aqlyra_identity.signing_key",
                                    "SET ROLE aqlyra_tenant_runtime",
                                ):
                                    with pytest.raises(DBAPIError) as error:
                                        with raw.begin_nested():
                                            raw.exec_driver_sql(forbidden)
                                    assert error.value.orig.sqlstate=="42501"
                                if retired is not None:
                                    stale_name, stale_password = retired
                                    assert stale_name != name
                                    stale = create_engine(url.set(database=restore_name,username=stale_name,
                                        password=stale_password),pool_size=1,max_overflow=0,hide_parameters=True)
                                    try:
                                        with pytest.raises(DBAPIError):
                                            with stale.connect():
                                                pytest.fail("Retired lease credential authenticated")
                                    finally:
                                        stale.dispose()
                    finally:
                        if engine is not None:
                            engine.dispose()
                        if created:
                            # Disable new login and mapping first, then require
                            # zero sessions before deleting the never-reused role.
                            with restored_owner.begin() as operator:
                                operator.exec_driver_sql("ALTER ROLE "+name+" NOLOGIN")
                                assert operator.execute(text(
                                    "UPDATE aqlyra_identity.probe_principals SET enabled=false WHERE role_name=:role"
                                ),{"role":name}).rowcount==1
                            with restored_owner.begin() as operator:
                                assert operator.execute(text(
                                    "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE datname=:db AND usename=:role"
                                ),{"db":restore_name,"role":name}).scalar_one()==0
                                assert operator.execute(text(
                                    "DELETE FROM aqlyra_identity.probe_principals WHERE role_name=:role"
                                ),{"role":name}).rowcount==1
                                operator.exec_driver_sql("DROP ROLE "+name)
                            lease_roles.remove(name)
                    return name,password

                retired = run_ephemeral_lease(one,verify=True)
                run_ephemeral_lease(two,verify=True,retired=retired)
                del retired
                lease_samples = {"baseline_ms":[],"signed_ms":[]}
                for i in range(35):
                    subject = (one,two)[i%2]
                    for arm in ("baseline_ms","signed_ms"):
                        started = perf_counter_ns()
                        if arm=="baseline_ms":
                            with restored_owner.connect() as raw:
                                assert raw.execute(query,{"subject":subject}).scalar_one()==500
                        else:
                            # Includes provisioning, direct authentication,
                            # count, rollback, disconnect and complete retirement.
                            run_ephemeral_lease(subject)
                        if i>=5:
                            lease_samples[arm].append(perf_counter_ns()-started)
                lease_result = summarize_count_samples(lease_samples)
                print("RLS_BOUNDED_EPHEMERAL_LEASE_EVIDENCE "+json.dumps({
                    "environment":"disposable_restored_local_ci_only",
                    "capacity":1,"synthetic_tenants":2,"lease_switch_every_transaction":True,
                    "owner_ms":lease_result["baseline_ms"],"lease_ms":lease_result["signed_ms"],
                    "p95_regression_pct":lease_result["p95_regression_pct"],
                    "p95_exact_ns":lease_result["p95_exact_ns"],
                    "diagnostic_within_20_pct":lease_result["performance_gate_met"],
                    "samples_per_arm":30,"provision_connect_query_rollback_retire_included":True,
                    "retired_credential_denied":True,"foreign_read_and_registry_access_denied":True,
                    "no_role_identity_reuse":True,"provider_broker_privileges_not_proven":True,
                    "original_signed_gate_unchanged":True,"not_a_release_gate":True,
                    "production_approved":False,
                },sort_keys=True),flush=True)
            finally:
                for principal in principal_engines:
                    principal.dispose()
        finally:
            for restored_engine in (restored_quota,restored_auth,restored_tenant,restored_owner):
                if restored_engine is not None:
                    restored_engine.dispose()
            if restore_created:
                with test_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
                    admin.exec_driver_sql("DROP DATABASE " + restore_quoted)
                    for name in (*principal_roles, *lease_roles):
                        admin.exec_driver_sql("DROP ROLE IF EXISTS " + name)
    finally:
        # Only the explicitly created, random disposable database is removed.
        if quota_engine is not None:
            quota_engine.dispose()
        if worker_engine is not None:
            worker_engine.dispose()
        if admin_engine is not None:
            admin_engine.dispose()
        if google_engine is not None:
            google_engine.dispose()
        if enrollment_engine is not None:
            enrollment_engine.dispose()
        if recovery_engine is not None:
            recovery_engine.dispose()
        if auth_engine is not None:
            auth_engine.dispose()
        if tenant_engine is not None:
            tenant_engine.dispose()
        if owner_engine is not None:
            owner_engine.dispose()
        with test_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
            if created:
                admin.exec_driver_sql("DROP DATABASE " + quoted)
            if installed:
                for role in roles:
                    admin.exec_driver_sql("DROP ROLE " + test_engine.dialect.identifier_preparer.quote(role))
