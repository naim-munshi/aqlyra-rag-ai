"""Disposable CI only: component cost ledger, never an alternate RLS runtime.

Isolated statements are diagnostic controls, not security enforcement. All
tenant-data reads use the canonical full signed guard and installer.
"""
import os
import re
from time import perf_counter_ns

from sqlalchemy import text

from app.database.role_guard import GUARD_CTE, V1_GUARD_SQL
from app.database.tenant_assertion import sign_tenant_assertion
from evaluation.rls_latency import COUNT_QUERY


def _guard_controls():
    # Derive controls from the actual production candidate string, not a
    # parallel handwritten approximation. Fail on unrecognized guard shape.
    prefix, sep, checked = GUARD_CTE.partition("checked AS MATERIALIZED (SELECT ")
    if not sep or not prefix.endswith(", "):
        raise ValueError("Unexpected guard CTE")
    predicates, sep, _ = checked.partition(" AS safe, ")
    if not sep:
        raise ValueError("Unexpected guard predicate boundary")
    markers = (
        " AND NOT pg_catalog.pg_has_role(session_user,'pg_database_owner','MEMBER')",
        " AND EXISTS (SELECT 1 FROM allowed WHERE rolname=session_user",
        " AND EXISTS (SELECT 1 FROM allowed WHERE rolname='aqlyra_tenant_runtime'",
        " AND NOT EXISTS (SELECT 1 FROM allowed WHERE ",
        " AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members",
        " AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class",
    )
    starts = [predicates.index(marker) for marker in markers]
    if starts != sorted(starts):
        raise ValueError("Unexpected guard predicate ordering")
    parts = [predicates[:starts[0]]] + [
        predicates[a+5:b] for a,b in zip(starts, starts[1:]+[len(predicates)])
    ]
    if " AND ".join(parts) != predicates:
        raise ValueError("Guard predicate reconstruction mismatch")
    names = ("identity", "database_owner", "login_shape", "runtime_membership",
             "elevated_flags", "membership_graph", "relation_ownership")
    return {
        **{name: text(prefix[:-2] + " SELECT " + part)
           for name, part in zip(names, parts)},
        "guard_all_predicates": text(prefix[:-2] + " SELECT " + predicates),
        "guard_with_coordinates_no_switch": text(GUARD_CTE+"SELECT safe,xid,pid,epoch FROM checked"),
    }


def _summary(values):
    if len(values)!=30 or any(type(x) is not int or x<=0 for x in values):
        raise ValueError("Invalid diagnostic samples")
    ordered=sorted(values)
    return {"p50_ns":ordered[14],"p95_ns":ordered[28]}


def measure_component_costs(owner, restricted, subjects, key):
    if (os.environ.get("GITHUB_ACTIONS")!="true"
            or owner.url.host not in ("localhost","127.0.0.1","::1")
            or restricted.url.host != owner.url.host
            or restricted.url.port != owner.url.port
            or restricted.url.database != owner.url.database
            or not re.fullmatch(r"aqlyra_rls_pool_[0-9a-f]{32}",owner.url.database or "")
            or restricted.url.username!="aqlyra_api_login"
            or owner.url.username!="postgres"
            or len(subjects)!=2 or subjects[0]==subjects[1]):
        raise ValueError("Disposable signed CI fixture only")
    controls={
        "select_one":text("SELECT 1"),
        "xid_pid_clock":text("SELECT pg_catalog.pg_current_xact_id()::text, "
            "pg_catalog.pg_backend_pid(), floor(extract(epoch FROM pg_catalog.statement_timestamp()))::bigint"),
        **_guard_controls(),
        "role_switch_only":text("SELECT pg_catalog.set_config('role','aqlyra_tenant_runtime',true)"),
        "canonical_guard_switch":V1_GUARD_SQL,
    }
    install=text("SELECT aqlyra_identity.install_assertion(:token)")
    set_only=text("SELECT pg_catalog.set_config('aqlyra.tenant_assertion',:token,true)")
    verify=text("SELECT aqlyra_identity.current_tenant()")
    # Three HMACs, as in v1; use a separate public synthetic key, no signing
    # key access, no grants, no verifier or policy replacement.
    hmac_control=text(
        "WITH input AS MATERIALIZED (SELECT "
        "pg_catalog.convert_to('synthetic-ledger-' || pg_catalog.pg_backend_pid()::text,'UTF8') AS p, "
        "pg_catalog.decode(repeat('ab',32),'hex') AS k), mac AS MATERIALIZED ("
        "SELECT aqlyra_identity_crypto.hmac(p,k,'sha256') AS m,k FROM input) "
        "SELECT aqlyra_identity_crypto.hmac(m,k,'sha256') = "
        "aqlyra_identity_crypto.hmac(m,k,'sha256') FROM mac"
    )
    # Rotate controls in three independent 5 warmup + 30 sample batches.
    # Time only the individual statement, with acquisition/rollback reported
    # separately by the canonical full gate. No sum of marginal percentiles.
    batches=[]
    for batch in range(3):
        names=list(controls)
        samples={name:[] for name in names+["set_config_only","verifier_only",
            "canonical_install","python_sign","owner_three_hmac_control",
            "full_signed_tx","owner_count_tx"]}
        paired={}
        def timed(name, fn, measured):
            start=perf_counter_ns()
            value=fn()
            elapsed=perf_counter_ns()-start
            if measured:
                samples[name].append(elapsed)
            return value
        for i in range(35):
            measured=i>=5
            subject=subjects[i%2]
            shift=(i+batch)%len(names)
            order=names[shift:]+names[:shift]
            if (i+batch)%2:
                order.reverse()
            for name in order:
                with restricted.connect() as raw:
                    row=timed(name,lambda:raw.execute(controls[name]).one(),measured)
                    if name not in ("select_one","xid_pid_clock","role_switch_only"):
                        assert row[0] is True
                    elif name=="role_switch_only":
                        assert row[0]=="aqlyra_tenant_runtime"
            with owner.connect() as raw:
                assert timed("owner_three_hmac_control",
                    lambda:raw.execute(hmac_control).scalar_one(),measured) is True
            # The controls below all retain the canonical role guard. Split
            # the actual set_config and full verifier into separate statements,
            # then independently time the actual combined installer.
            with restricted.connect() as raw:
                safe,xid,pid,epoch,role=raw.execute(V1_GUARD_SQL).one()
                assert safe is True and role=="aqlyra_tenant_runtime"
                token=timed("python_sign",lambda:sign_tenant_assertion(
                    key=key,tenant_id=subject,transaction_id=xid,
                    backend_pid=pid,expires_at=epoch+90),measured)
                assert timed("set_config_only",lambda:raw.execute(set_only,{"token":token}).scalar_one(),measured)==token
                assert timed("verifier_only",lambda:raw.execute(verify).scalar_one(),measured)==subject
            def signed():
                with restricted.connect() as raw:
                    safe,xid,pid,epoch,role=raw.execute(V1_GUARD_SQL).one()
                    assert safe is True and role=="aqlyra_tenant_runtime"
                    token=sign_tenant_assertion(key=key,tenant_id=subject,transaction_id=xid,
                                               backend_pid=pid,expires_at=epoch+90)
                    assert timed("canonical_install",
                        lambda:raw.execute(install,{"token":token}).scalar_one(),measured)==subject
                    assert raw.execute(COUNT_QUERY,{"subject":subject}).scalar_one()==500
            def baseline():
                with owner.connect() as raw:
                    assert raw.execute(COUNT_QUERY,{"subject":subject}).scalar_one()==500
            arms=[("owner_count_tx",baseline),("full_signed_tx",signed)]
            if (i+batch)%2:
                arms.reverse()
            for label,fn in arms:
                timed(label,fn,measured)
        report={name:_summary(values) for name,values in samples.items()}
        # Per-observation deltas are descriptive and can be negative; the
        # separate query shapes and planner effects prevent causal additivity.
        for name in ("guard_all_predicates","guard_with_coordinates_no_switch",
                     "canonical_guard_switch","set_config_only","verifier_only",
                     "canonical_install","owner_three_hmac_control"):
            deltas=sorted(a-b for a,b in zip(samples[name],samples["select_one"]))
            paired[name]={"p50_ns":deltas[14],"p95_ns":deltas[28]}
        report["paired_vs_select_one_ns"]=paired
        base=report["owner_count_tx"]["p95_ns"]
        report["allowed_extra_ns_floor"]=base//5
        report["full_signed_p95_overhead_pct"]=round(
            (report["full_signed_tx"]["p95_ns"]/base-1)*100,2)
        batches.append(report)
    return {"batches":batches,"samples_per_arm_per_batch":30,"warmups_per_arm":5,
        "statement_wall_time_includes_transport":True,
        "full_transaction_includes_acquire_rollback":True,
        "synthetic_hmac_owner_control_not_actual_verifier":True,
        "isolated_controls_not_security_enforcement":True,
        "no_tenant_data_without_canonical_guard_and_install":True,
        "canonical_release_gate_unchanged":True,"not_a_release_gate":True,
        "production_approved":False}


def probe_plan_lifecycle(restricted):
    """Harmless scalar controls on a fresh disposable direct connection.

    Confirm actual driver and SQL PREPARE lifecycle. Never prepare or
    execute a security decision by a mutable session-local statement name.
    """
    from sqlalchemy import create_engine

    if (os.environ.get("GITHUB_ACTIONS")!="true"
            or restricted.url.host not in ("localhost","127.0.0.1","::1")
            or not re.fullmatch(r"aqlyra_rls_pool_[0-9a-f]{32}",restricted.url.database or "")
            or restricted.url.username!="aqlyra_api_login"
            or restricted.dialect.driver!="psycopg"):
        raise ValueError("Disposable restricted psycopg CI fixture only")
    results={}
    for boundary in ("rollback","commit"):
        engine=create_engine(restricted.url,pool_size=1,max_overflow=0,
                             hide_parameters=True,connect_args={"prepare_threshold":0})
        try:
            with engine.connect() as raw:
                pid=raw.exec_driver_sql("SELECT pg_catalog.pg_backend_pid()").scalar_one()
                # Explicit SQL PREPARE and driver-protocol preparation are
                # distinct. Use only non-sensitive constants in both.
                raw.exec_driver_sql("PREPARE aqlyra_scalar_lifecycle AS SELECT 87317")
                assert raw.exec_driver_sql("EXECUTE aqlyra_scalar_lifecycle").scalar_one()==87317
                assert raw.execute(text("SELECT 87319")).scalar_one()==87319
                def counts():
                    row=raw.exec_driver_sql(
                        "SELECT count(*) FILTER (WHERE name='aqlyra_scalar_lifecycle'), "
                        "count(*) FILTER (WHERE NOT from_sql AND statement='SELECT 87319') "
                        "FROM pg_catalog.pg_prepared_statements"
                    ).one()
                    return {"explicit_sql":row[0],"driver_protocol":row[1]}
                before=counts()
                assert before=={"explicit_sql":1,"driver_protocol":1}
                if boundary=="rollback":
                    raw.rollback()
                else:
                    raw.commit()
                assert raw.exec_driver_sql("SELECT pg_catalog.pg_backend_pid()").scalar_one()==pid
                after=counts()
                # Never use an explicit prepared name as an authorization
                # boundary: the session itself can deallocate it.
                if after["explicit_sql"]:
                    raw.exec_driver_sql("DEALLOCATE aqlyra_scalar_lifecycle")
                raw.rollback()
                results[boundary]={"before":before,"after":after,"same_backend":True}
        finally:
            engine.dispose()
    assert results["rollback"]["after"]["driver_protocol"]==0
    assert results["commit"]["after"]["driver_protocol"]==1
    return {"boundaries":results,"scalar_only":True,
        "original_rollback_gate_unchanged":True,
        "no_security_decision_cached":True,"production_approved":False}


def measure_server_plan_costs(owner, restricted, *, full_hook_probe=None):
    """Catalog-only diagnostic of server-side PL/pgSQL plan reuse.

    The standalone catalog measurement is never authorization evidence.
    An optional disposable integration callback exercises the same protected
    function through the real hook; production code remains untouched.
    """
    from sqlalchemy import create_engine

    if (os.environ.get("GITHUB_ACTIONS")!="true"
            or owner.url.host not in ("localhost","127.0.0.1","::1")
            or restricted.url.host != owner.url.host
            or restricted.url.port != owner.url.port
            or restricted.url.database != owner.url.database
            or not re.fullmatch(r"aqlyra_rls_pool_[0-9a-f]{32}",owner.url.database or "")
            or owner.url.username!="postgres"
            or restricted.url.username!="aqlyra_api_login"
            or restricted.dialect.driver!="psycopg"):
        raise ValueError("Disposable local CI catalog diagnostic only")

    direct=_guard_controls()["guard_all_predicates"]
    wrapped=text("SELECT aqlyra_cost_probe.catalog_checks()")
    # Exact boolean predicates, not an independently maintained copy.
    body=str(direct)
    engine=None
    created=False
    try:
        with owner.begin() as operator:
            operator.exec_driver_sql("CREATE SCHEMA aqlyra_cost_probe")
            operator.exec_driver_sql("REVOKE ALL ON SCHEMA aqlyra_cost_probe FROM PUBLIC")
            operator.exec_driver_sql(
                "CREATE FUNCTION aqlyra_cost_probe.catalog_checks() RETURNS boolean "
                "LANGUAGE plpgsql VOLATILE SECURITY INVOKER "
                "SET search_path=pg_catalog,pg_temp AS $probe$ "
                "BEGIN RETURN ("+body+"); END; $probe$"
            )
            operator.exec_driver_sql(
                "REVOKE ALL ON FUNCTION aqlyra_cost_probe.catalog_checks() FROM PUBLIC"
            )
            operator.exec_driver_sql("GRANT USAGE ON SCHEMA aqlyra_cost_probe TO aqlyra_api_login")
            operator.exec_driver_sql(
                "GRANT EXECUTE ON FUNCTION aqlyra_cost_probe.catalog_checks() TO aqlyra_api_login"
            )
        created=True
        # Disable driver preparation equally in both arms. Only the
        # PostgreSQL function's internal cached plan is under evaluation.
        engine=create_engine(restricted.url,pool_size=1,max_overflow=0,
                             hide_parameters=True,connect_args={"prepare_threshold":None})
        with engine.connect() as raw:
            assert raw.execute(text(
                "SELECT NOT p.prosecdef AND p.provolatile='v' "
                "AND NOT pg_catalog.has_schema_privilege(session_user,n.oid,'CREATE') "
                "FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace "
                "WHERE n.nspname='aqlyra_cost_probe' AND p.proname='catalog_checks'"
            )).scalar_one() is True
            assert raw.execute(direct).scalar_one() is True
            assert raw.execute(wrapped).scalar_one() is True
        batches=[]
        for batch in range(3):
            transaction={name:[] for name in ("direct","server_function")}
            statement={name:[] for name in transaction}
            for i in range(35):
                arms=[("direct",direct),("server_function",wrapped)]
                if (i+batch)%2:
                    arms.reverse()
                for name,sql in arms:
                    start=perf_counter_ns()
                    with engine.connect() as raw:
                        query_start=perf_counter_ns()
                        assert raw.execute(sql).scalar_one() is True
                        query_elapsed=perf_counter_ns()-query_start
                    if i>=5:
                        transaction[name].append(perf_counter_ns()-start)
                        statement[name].append(query_elapsed)
            batches.append({
                "statement_ns":{name:_summary(values) for name,values in statement.items()},
                "transaction_ns":{name:_summary(values) for name,values in transaction.items()},
            })
        integration=None
        if full_hook_probe is not None:
            # Replace only the boolean expression. Keep the exact signing
            # coordinates, materialization and outer guarded role switch.
            # The function itself never changes role or accesses tenant data.
            _, sep, tail=GUARD_CTE.partition(" AS safe, ")
            original=str(V1_GUARD_SQL)
            if not sep or not original.startswith(GUARD_CTE):
                raise ValueError("Canonical guard shape changed")
            candidate=text(
                "WITH checked AS MATERIALIZED (SELECT "
                "aqlyra_cost_probe.catalog_checks() AS safe, "
                +tail+original[len(GUARD_CTE):]
            )
            integration=full_hook_probe(candidate)
        return {"integration":integration,"batches":batches,"samples_per_arm_per_batch":30,
            "warmups_per_arm":5,"same_canonical_boolean_predicates":True,
            "driver_preparation_disabled_both_arms":True,
            "server_function_invoker_volatile":True,
            "caller_cannot_modify_probe_schema":True,
            "catalog_only_no_protected_reads":True,
            "catalog_only_authorization_decision_not_cached_or_used":True,
            "canonical_release_gate_unchanged":True,
            "not_a_release_gate":True,"production_approved":False}
    finally:
        if engine is not None:
            engine.dispose()
        if created:
            with owner.begin() as operator:
                operator.exec_driver_sql("DROP FUNCTION aqlyra_cost_probe.catalog_checks()")
                operator.exec_driver_sql("DROP SCHEMA aqlyra_cost_probe")
