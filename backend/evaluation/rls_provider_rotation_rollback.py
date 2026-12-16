"""Manual, rollback-only synthetic Neon definer-owner rotation proof.

Never commits DDL, changes production, or prints credentials/key material.
Only run after a separate eligible reviewer approves this exact revision and
the user explicitly authorizes the four-role rollback rehearsal. A successful
result is NOT strict provider acceptance: the real API sees the old catalog
until a separate reviewed migration is committed.
"""
import json
import os
from pathlib import Path

from sqlalchemy import create_engine, text

from evaluation.rls_bootstrap_candidate import (
    DEFINER_OWNERS, projected_api_audit, rotate_existing_definer_owners,
    verify_rotation_delta,
)
from evaluation.rls_provider_benchmark import DATABASE, guarded_url
from evaluation.rls_provider_catalog import check_operator_diagnostic


def _role_oids(connection):
    return dict(connection.execute(text(
        "SELECT rolname::text,oid::bigint FROM pg_catalog.pg_roles"
        " WHERE rolname=ANY(:roles)"
    ), {"roles":list(DEFINER_OWNERS)}).all())


def _read_real_api(engine, audit):
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as raw:
        raw.exec_driver_sql("SET TRANSACTION READ ONLY")
        if raw.execute(text("SELECT current_database(),session_user,current_user")).one() != (
                DATABASE, "aqlyra_api_login", "aqlyra_api_login"):
            raise RuntimeError("Unexpected restricted rehearsal identity")
        report = dict(raw.execute(text(audit)).mappings().one())
        check_operator_diagnostic(raw, audit, report)
        return report, _role_oids(raw)


def main():
    stage = "configuration"
    owner_engine = tenant_engine = None
    try:
        if os.environ.get("APP_ENV","").strip().lower() == "production":
            raise RuntimeError("Production forbidden")
        if os.environ.get("AQ_RLS_ROTATION_ROLLBACK_ONLY") != "REVIEWED-SYNTHETIC-ROLLBACK":
            raise RuntimeError("Explicit rollback-only rehearsal authorization required")
        owner = guarded_url(os.environ["AQ_RLS_REHEARSAL_OWNER_URL"], "rehearsal_owner")
        tenant = guarded_url(os.environ["AQ_RLS_REHEARSAL_API_URL"], "aqlyra_api_login")
        if owner.host != tenant.host or "-pooler" in owner.host:
            raise RuntimeError("Matched dedicated direct endpoints required")
        opts = dict(pool_size=1,max_overflow=0,pool_pre_ping=True,pool_timeout=5,
                    hide_parameters=True,connect_args={"connect_timeout":10})
        owner_engine, tenant_engine = create_engine(owner,**opts), create_engine(tenant,**opts)
        rls = Path(__file__).resolve().parents[1] / "security/rls"
        audit = (rls/"tenant_isolation_catalog_audit.sql").read_text()
        canonical = (rls/"trusted_tenant_identity.sql").read_text()
        stage = "actual restricted preflight"
        before, old_oids = _read_real_api(tenant_engine,audit)
        if len(old_oids) != 4:
            raise RuntimeError("Unexpected old role inventory")
        stage = "owner preflight"
        owner_failure_stage = None
        rollback_completed = False
        # A failed probe is still a rollback proof obligation. Never silently
        # skip the actual-login postcheck because DDL or a later audit failed.
        try:
            with owner_engine.connect().execution_options(isolation_level="REPEATABLE READ") as raw:
                transaction = raw.begin()
                try:
                    raw.exec_driver_sql("SET LOCAL lock_timeout='5s'")
                    raw.exec_driver_sql("SET LOCAL statement_timeout='15s'")
                    if raw.execute(text("SELECT current_database(),session_user,current_user")).one() != (
                            DATABASE,"rehearsal_owner","rehearsal_owner"):
                        raise RuntimeError("Unexpected rehearsal owner")
                    shape = raw.execute(text(
                        "SELECT (SELECT count(*) FROM public.users),"
                        "(SELECT count(*) FROM public.documents),"
                        "(SELECT count(*) FROM public.document_chunks),"
                        "(SELECT count(*) FROM public.embedding_records),"
                        "(SELECT count(*) FROM public.users WHERE email=id||'@example.com')"
                    )).one()
                    if shape != (2,40,1000,40,2):
                        raise RuntimeError("Not the dedicated synthetic fixture")
                    if _role_oids(raw) != old_oids:
                        raise RuntimeError("Role inventory changed")
                    projected = projected_api_audit(audit)
                    if dict(raw.execute(text(projected)).mappings().one()) != before:
                        raise RuntimeError("Projection does not match real preflight")
                    stage = "uncommitted owner rotation"
                    rotate_existing_definer_owners(raw,canonical,provider_rollback=True)
                    after = dict(raw.execute(text(projected)).mappings().one())
                    verify_rotation_delta(before,after)
                    new_oids = _role_oids(raw)
                    if set(new_oids) != set(old_oids) or any(new_oids[k]==old_oids[k] for k in old_oids):
                        raise RuntimeError("Unexpected replacement role identity")
                finally:
                    # Intentionally no commit branch, even on success.
                    transaction.rollback()
                    rollback_completed = True

        except Exception:
            owner_failure_stage = stage
        # Dispose the owner pool before the separate API observes the catalog.
        # If the transaction rollback itself failed, matching old catalog
        # snapshots alone cannot prove the transaction was closed.
        stage = "owner connection disposal"
        owner_engine.dispose()
        owner_engine = None
        stage = "actual restricted rollback verification"
        restored, restored_oids = _read_real_api(tenant_engine, audit)
        if restored != before or restored_oids != old_oids:
            raise RuntimeError("Rollback verification failed")
        if owner_failure_stage is not None:
            print("RLS_PROVIDER_ROTATION_BLOCKED stage="+owner_failure_stage+
                  " actual_catalog_restored=true rollback_completed="+
                  str(rollback_completed).lower(), flush=True)
            return 1
        if not rollback_completed:
            raise RuntimeError("Rollback completion not confirmed")
        print("RLS_PROVIDER_OWNER_ROTATION_ROLLBACK_EVIDENCE "+json.dumps({
            "environment":"dedicated_neon_synthetic_rehearsal",
            "provider_rollback_only":True,
            "strict_projected_catalog_after_rotation":True,
            "actual_restricted_catalog_restored":True,
            "original_role_oids_restored":True,
            "dependencies_preserved":67,
            "not_a_release_gate":True,
            "provider_strict_acceptance":False,
            "production_approved":False,
        },sort_keys=True),flush=True)
        return 0
    except Exception:
        print("RLS_PROVIDER_ROTATION_BLOCKED stage="+stage,flush=True)
        return 1
    finally:
        for engine in (tenant_engine,owner_engine):
            if engine is not None:
                engine.dispose()


if __name__=="__main__":
    raise SystemExit(main())
