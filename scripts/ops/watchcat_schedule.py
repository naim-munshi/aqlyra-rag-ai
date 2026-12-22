"""Measure scheduler coverage, not uptime, using public workflow run timestamps."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import sys

IDLE_SECONDS = 900
TARGET_GAP_SECONDS = 720


def summarize(runs, now, hours):
    start = now - timedelta(hours=hours)
    points = set()
    conclusions = {}
    pending = set()
    for run in runs:
        if run.get("event") != "schedule":
            continue
        try:
            t = datetime.fromisoformat(run["run_started_at"].replace("Z", "+00:00"))
        except (KeyError, AttributeError, ValueError, TypeError):
            continue
        if t.tzinfo is None:
            continue
        if start <= t <= now:
            key = (run.get("id", t), run.get("run_attempt", 1))
            if run.get("status") != "completed":
                pending.add(key)
                continue
            conclusion = run.get("conclusion") or "unknown"
            conclusions[key] = conclusion
            if conclusion in {"success", "failure", "timed_out"}:
                points.add(t)
    boundaries = [start, *sorted(points), now]
    gaps = [(right - left).total_seconds() for left, right in zip(boundaries, boundaries[1:])]
    return {"window_hours": hours, "completed_scheduled_runs": len(points),
            "successful_workflows": sum(v == "success" for v in conclusions.values()),
            "failed_or_timed_out_workflows": sum(v in {"failure", "timed_out"} for v in conclusions.values()),
            "cancelled_skipped_or_unknown_workflows": sum(v not in {"success", "failure", "timed_out"} for v in conclusions.values()),
            "pending_started_workflows": len(pending - set(conclusions)),
            "first_attempt_availability": None,
            "max_run_start_gap_seconds": round(max(gaps)),
            "gaps_over_12_minutes": sum(gap > TARGET_GAP_SECONDS for gap in gaps),
            "gaps_over_15_minutes": sum(gap > IDLE_SECONDS for gap in gaps),
            "excess_gap_seconds": round(sum(max(0, gap - IDLE_SECONDS) for gap in gaps)),
            "coverage_warning": not points or any(gap > TARGET_GAP_SECONDS for gap in gaps)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--hours", type=int, choices=[24], default=24)
    args = parser.parse_args()
    runs = json.load(sys.stdin)
    if not isinstance(runs, list):
        raise ValueError("expected run list")
    report = summarize(runs, datetime.now(timezone.utc), args.hours)
    line = json.dumps(report, sort_keys=True)
    print("WATCHCAT_SCHEDULE " + line)
    if report["coverage_warning"]:
        print("::warning::Watchcat schedule has gaps over 12-minute target; not proof of uptime.")
    if report["gaps_over_15_minutes"]:
        print("::error::Watchcat scheduler gap exceeded Render idle window; investigate delivery and startup logs.")
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as out:
            out.write("\n### Watchcat scheduler coverage (not uptime)\n\n")
            out.write("`" + line + "`\n")
            out.write("- Workflow success may include retry recovery; first-attempt availability requires individual probe evidence.\n")
    return 1 if report["gaps_over_15_minutes"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
