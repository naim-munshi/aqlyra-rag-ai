"""Audit actual logged request attempts; absent evidence is unknown, not uptime."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import json
import os
import re
import subprocess
import sys

from watchcat_schedule import summarize, IDLE_SECONDS, TARGET_GAP_SECONDS

MAX_RUNS = 300
LOG_LIMIT = 2_000_000
READY_OUTCOMES = {"first_attempt_ready", "recovered"}
MIN_INITIAL_READY_RATE = 0.95
LABELS = {"Frontend initial user path", "API dependency readiness",
          "Frontend post-origin recovery", "API dependency readiness after warmup"}

def parse_log(log):
    rows = []
    for line in log.splitlines():
        marker = "WATCHCAT_REQUEST "
        if marker not in line:
            continue
        try:
            row = json.loads(line.split(marker, 1)[1])
            t = datetime.fromisoformat(row["started_at"].replace("Z", "+00:00"))
            if t.tzinfo is None or row["label"] not in LABELS:
                continue
            if type(row["attempt"]) is not int or not 1 <= row["attempt"] <= 6:
                continue
            if not isinstance(row["outcome"], str):
                continue
            rows.append({**row, "started_at": t})
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return rows

def report_evidence(rows, now, hours=24):
    start = now - timedelta(hours=hours)
    valid = [r for r in rows if start <= r["started_at"] <= now]
    # An HTTP response can be from the platform; never claim origin receipt.
    origin = [r for r in valid if r["label"].startswith("API dependency readiness")]
    points = sorted({r["started_at"] for r in origin})
    gaps = [(b-a).total_seconds() for a,b in zip([start,*points],[*points,now])]
    initial = [r for r in valid if r["label"] == "Frontend initial user path" and r["attempt"] == 1]
    ready = sum(r["outcome"] == "first_attempt_ready" for r in initial)
    origin_ready = sum(r["outcome"] in READY_OUTCOMES for r in origin)
    initial_rate = ready / len(initial) if initial else None
    # Origin retries can fill the gap even if user-path observations are
    # sparse. Require independent coverage of initial frontend attempts.
    initial_points = sorted({r["started_at"] for r in initial})
    initial_gaps = [(b-a).total_seconds() for a,b in
                    zip([start,*initial_points],[*initial_points,now])]
    initial_coverage_warning = not initial_points or any(
        gap > TARGET_GAP_SECONDS for gap in initial_gaps)
    return {"observed_origin_attempts":len(origin), "origin_ready_attempts":origin_ready, "max_observed_attempt_gap_seconds":round(max(gaps)),
            "gaps_over_12_minutes":sum(g > TARGET_GAP_SECONDS for g in gaps),
            "gaps_over_15_minutes":sum(g > IDLE_SECONDS for g in gaps),
            "initial_user_path_observed":len(initial), "initial_user_path_ready":ready,
            "initial_user_path_observed_rate":initial_rate,
            "readiness_warning": origin_ready == 0 or initial_rate is None or initial_rate < MIN_INITIAL_READY_RATE,
            "max_initial_user_path_gap_seconds":round(max(initial_gaps)),
            "initial_user_path_gaps_over_12_minutes":sum(g > TARGET_GAP_SECONDS for g in initial_gaps),
            "initial_user_path_coverage_warning":initial_coverage_warning,
            "coverage_warning":not points or any(g > TARGET_GAP_SECONDS for g in gaps) or initial_coverage_warning}

def run_readiness(rows, conclusion):
    """A successful job must contain both user-path and origin readiness evidence."""
    initial = [r for r in rows if r["label"] == "Frontend initial user path" and r["attempt"] == 1]
    direct = [r for r in rows if r["label"] == "API dependency readiness" and r["attempt"] == 1]
    if len(initial) != 1 or len(direct) != 1:
        # A terminal initial 429 intentionally prevents origin traffic.
        if len(initial) == 1 and initial[0]["outcome"] == "http_429" and not direct:
            return "failed"
        return "incomplete"
    origin_ready = any(r["label"].startswith("API dependency readiness") and
                       r["outcome"] in READY_OUTCOMES for r in rows)
    frontend_ready = any(r["label"].startswith("Frontend ") and
                         r["outcome"] in READY_OUTCOMES for r in rows)
    return "ready" if conclusion == "success" and origin_ready and frontend_ready else "failed"

def audit_exit(report):
    return int(bool(report["coverage_warning"] or report["readiness_warning"] or
                    report["missing_run_evidence"] or report["failed_probe_runs"] or
                    report["incomplete_probe_runs"] or report["truncated"]))

def api(path):
    # gh follows GitHub's authenticated log-download redirect. No user URL input.
    result = subprocess.run(["gh","api",path], capture_output=True, timeout=8, check=True)
    if len(result.stdout) > LOG_LIMIT:
        raise ValueError("response too large")
    return result.stdout.decode("utf-8")

def read_run(repo, run):
    try:
        rid = int(run["id"])
        attempt = int(run.get("run_attempt", 1))
        jobs = json.loads(api(f"repos/{repo}/actions/runs/{rid}/attempts/{attempt}/jobs?per_page=100"))["jobs"]
        matches = [j for j in jobs if j.get("name") == "Public frontend and backend readiness" and j.get("status") == "completed" and j.get("conclusion") != "skipped"]
        if len(matches) != 1:
            return None
        rows = parse_log(api(f"repos/{repo}/actions/jobs/{int(matches[0]['id'])}/logs"))
        return (rows, run_readiness(rows, matches[0].get("conclusion"))) if rows else None
    except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError):
        return None

def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",repo):
        raise ValueError("invalid repo")
    now = datetime.now(timezone.utc)
    with open(sys.argv[1],encoding="utf-8") as source:
        runs = json.load(source)
    # Audit only completed scheduled runs in the observed window; missing
    # or pending runs never become proof of delivery.
    selected = {}
    for r in runs:
        try:
            t = datetime.fromisoformat(r["run_started_at"].replace("Z","+00:00"))
            if r["event"] == "schedule" and r["status"] == "completed" and now-timedelta(hours=24) <= t <= now:
                selected[(int(r["id"]),int(r.get("run_attempt",1)))] = r
        except (ValueError,KeyError,TypeError,AttributeError):
            continue
    items = list(selected.values())
    truncated = len(items) > MAX_RUNS
    rows = []
    missing = 0
    failed = 0
    incomplete = 0
    ready_runs = 0
    # At most 600 read-only API calls per daily audit; no application requests.
    # Outer workflow cap is 8 minutes; timeout or missing evidence fails closed.
    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = [pool.submit(read_run,repo,r) for r in items[:MAX_RUNS]]
        for future in as_completed(futures):
            value = future.result()
            if value is None:
                missing += 1
            else:
                attempts, status = value
                rows.extend(attempts)
                failed += status == "failed"
                incomplete += status == "incomplete"
                ready_runs += status == "ready"
    report = report_evidence(rows, now)
    report.update({"selected_runs":len(items),"missing_run_evidence":missing,
                   "failed_probe_runs":failed,"incomplete_probe_runs":incomplete,
                   "ready_probe_runs":ready_runs,"truncated":truncated,"scheduler":summarize(runs,now,24)})
    line = json.dumps(report,sort_keys=True)
    print("WATCHCAT_EVIDENCE "+line)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary,"a",encoding="utf-8") as out:
            out.write("### Actual probe attempt evidence (not uptime)\n\n`"+line+"`\n")
    if audit_exit(report):
        print("::error::Watchcat coverage or readiness gate failed; inspect failed/missing probes and quota.")
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
