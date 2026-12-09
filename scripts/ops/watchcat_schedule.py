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
    for run in runs:
        if run.get("event") != "schedule" or run.get("status") != "completed":
            continue
        if run.get("conclusion") in {"cancelled", "skipped", "action_required", "stale"}:
            continue
        try:
            t = datetime.fromisoformat(run["run_started_at"].replace("Z", "+00:00"))
        except (KeyError, AttributeError, ValueError, TypeError):
            continue
        if t.tzinfo is None:
            continue
        if start <= t <= now:
            points.add(t)
    boundaries = [start, *sorted(points), now]
    gaps = [(right - left).total_seconds() for left, right in zip(boundaries, boundaries[1:])]
    return {"window_hours": hours, "completed_scheduled_runs": len(points),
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
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as out:
            out.write("\n### Watchcat scheduler coverage (not uptime)\n\n")
            out.write("`" + line + "`\n")


if __name__ == "__main__":
    main()
