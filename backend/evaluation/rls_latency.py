"""Shared, paired signed-RLS latency measurement. No model calls or writes."""
from math import ceil
from time import perf_counter_ns

from sqlalchemy import text
from sqlalchemy.orm import Session


COUNT_QUERY = text(
    "SELECT count(*) FROM public.document_chunks c JOIN public.documents d "
    "ON d.id=c.document_id WHERE d.user_id=:subject"
)


def percentile(values, fraction):
    return round(sorted(values)[ceil(len(values)*fraction)-1],3)


def summarize_count_samples(samples):
    """Decide the original gate on exact integer nanoseconds, not display rounding.

    Both complete arms must contain exactly 30 positive measured transactions.
    The nearest-rank p95 remains the 29th observation. Reject invalid evidence.
    """
    labels = ("baseline_ms", "signed_ms")
    if set(samples) != set(labels) or any(
        len(samples[label]) != 30
        or any(type(value) is not int or value <= 0 for value in samples[label])
        for label in labels
    ):
        raise ValueError("Exactly 30 positive integer-nanosecond samples per arm required")
    ordered = {label: sorted(samples[label]) for label in labels}
    raw_p95 = {label: values[28] for label, values in ordered.items()}
    baseline, signed = (raw_p95[label] for label in labels)
    # signed / baseline <= 1.20, with no rounding or denominator floor.
    gate_met = 5 * signed <= 6 * baseline
    report = {
        label: {"p50": round(values[14] / 1_000_000, 3),
                "p95": round(values[28] / 1_000_000, 3)}
        for label, values in ordered.items()
    }
    report.update(
        p95_regression_pct=round((signed / baseline - 1) * 100, 2),
        regression_over_20_pct=not gate_met,
        performance_gate_met=gate_met,
        p95_added_ms=round((signed - baseline) / 1_000_000, 3),
        p95_exact_ns=raw_p95,
        samples_per_arm=30,
    )
    return report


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
    remaining_ns = []
    # Observe SQLAlchemy pool checkout after its pre-ping and before binding.
    # Same observer on both arms. Never change pool, transaction or query settings.
    from sqlalchemy import event
    checkout = []

    def stamp(*_):
        checkout.append(perf_counter_ns())

    for engine in (owner_engine, tenant_engine):
        event.listen(engine, "checkout", stamp)
    try:
        return _sample(owner_engine, tenant_engine, subjects, bind_tenant,
                       samples, phase_samples, remaining_ns, checkout)
    finally:
        for engine in (owner_engine, tenant_engine):
            event.remove(engine, "checkout", stamp)


def _sample(owner_engine, tenant_engine, subjects, bind_tenant,
            samples, phase_samples, remaining_ns, checkout):
    for name in ("baseline_checkout", "baseline_cleanup", "signed_checkout",
                 "signed_bind", "signed_cleanup"):
        phase_samples[name + "_ms"] = []
    for i in range(35):
        subject = subjects[i % 2]
        for label, db_engine in (("baseline_ms",owner_engine),("signed_ms",tenant_engine)):
            checkout.clear()
            start = perf_counter_ns()
            if label == "baseline_ms":
                with db_engine.connect() as raw:
                    if raw.execute(COUNT_QUERY,{"subject":subject}).scalar_one() != 500:
                        raise RuntimeError("Unexpected synthetic baseline row count")
                    finished = perf_counter_ns()
            else:
                with Session(db_engine) as session:
                    bind_tenant(session,subject)
                    session.connection()
                    ready = perf_counter_ns()
                    if session.execute(COUNT_QUERY,{"subject":subject}).scalar_one() != 500:
                        raise RuntimeError("Unexpected synthetic signed row count")
                    finished = perf_counter_ns()
            end = perf_counter_ns()
            if len(checkout) != 1:
                raise RuntimeError("Expected one physical checkout per transaction")
            if i >= 5:
                elapsed = end-start
                arm = label.removesuffix("_ms")
                phase_samples[arm+"_checkout_ms"].append((checkout[0]-start)/1_000_000)
                phase_samples[arm+"_cleanup_ms"].append((end-finished)/1_000_000)
                samples[label].append(elapsed)
                if label == "signed_ms":
                    phase_samples["signed_setup_ms"].append((ready-start)/1_000_000)
                    phase_samples["signed_statement_ms"].append((finished-ready)/1_000_000)
                    phase_samples["signed_bind_ms"].append((ready-checkout[0])/1_000_000)
                    remaining_ns.append(elapsed - (ready - start))
    report = summarize_count_samples(samples)
    report["phase_diagnostics"] = {
        label: {"p50":percentile(values,.5), "p95":percentile(values,.95)}
        for label,values in phase_samples.items()
    }
    # Subtract within each sample, never subtract independent percentiles.
    # Diagnostic only. The pass condition above uses both complete arms.
    report["after_setup_p95_ns"] = sorted(remaining_ns)[28]
    return report
