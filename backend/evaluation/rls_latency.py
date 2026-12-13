"""Shared, paired signed-RLS latency measurement. No model calls or writes."""
from math import ceil
from time import perf_counter

from sqlalchemy import text
from sqlalchemy.orm import Session


COUNT_QUERY = text(
    "SELECT count(*) FROM public.document_chunks c JOIN public.documents d "
    "ON d.id=c.document_id WHERE d.user_id=:subject"
)


def percentile(values, fraction):
    return round(sorted(values)[ceil(len(values)*fraction)-1],3)


def measure_count_latency(owner_engine, tenant_engine, subjects, bind_tenant):
    """Exactly the original 5 warmups + 30 measured transactions per arm.

    The caller must verify its disposable fixture. Both arms include
    acquisition, execution and rollback; the restricted arm uses the real
    application after_begin hook. Keep the original <=20% relative gate.
    """
    if len(subjects) != 2 or subjects[0] == subjects[1]:
        raise ValueError("Two distinct synthetic tenants required")
    samples = {"baseline_ms": [], "signed_ms": []}
    phase_samples = {"signed_setup_ms": [], "signed_statement_ms": []}
    for i in range(35):
        subject = subjects[i % 2]
        for label, db_engine in (("baseline_ms",owner_engine),("signed_ms",tenant_engine)):
            start = perf_counter()
            if label == "baseline_ms":
                with db_engine.connect() as raw:
                    if raw.execute(COUNT_QUERY,{"subject":subject}).scalar_one() != 500:
                        raise RuntimeError("Unexpected synthetic baseline row count")
            else:
                with Session(db_engine) as session:
                    bind_tenant(session,subject)
                    session.connection()
                    ready = perf_counter()
                    if session.execute(COUNT_QUERY,{"subject":subject}).scalar_one() != 500:
                        raise RuntimeError("Unexpected synthetic signed row count")
                    finished = perf_counter()
                    if i >= 5:
                        phase_samples["signed_setup_ms"].append((ready-start)*1000)
                        phase_samples["signed_statement_ms"].append((finished-ready)*1000)
            if i >= 5:
                samples[label].append((perf_counter()-start)*1000)
    report = {label: {"p50":percentile(values,.5), "p95":percentile(values,.95)}
              for label,values in samples.items()}
    report["p95_regression_pct"] = round(
        (report["signed_ms"]["p95"]/max(report["baseline_ms"]["p95"],0.001)-1)*100,2)
    report["regression_over_20_pct"] = report["p95_regression_pct"] > 20
    report["performance_gate_met"] = not report["regression_over_20_pct"]
    report["p95_added_ms"] = round(report["signed_ms"]["p95"]-report["baseline_ms"]["p95"],3)
    report["phase_diagnostics"] = {
        label: {"p50":percentile(values,.5), "p95":percentile(values,.95)}
        for label,values in phase_samples.items()
    }
    report["samples_per_arm"] = 30
    return report
