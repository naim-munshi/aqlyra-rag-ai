"""Fail-closed, time-bounded approval; not a live Render usage API."""
from datetime import datetime, timedelta, timezone
import json
import math
import os

RESERVE_HOURS = 24
MAX_WINDOW = timedelta(days=7)
MIN_KNOWN_FREE_INSTANCES = 5

def timestamp(value):
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("timezone required")
    return t.astimezone(timezone.utc)

def check_budget(raw, now):
    try:
        cfg = json.loads(raw)
        start = timestamp(cfg["snapshot_at"])
        end = timestamp(cfg["expires_at"])
        hours = cfg["remaining_hours"]
        count = cfg["free_instances"]
        if type(count) is not int or count < MIN_KNOWN_FREE_INSTANCES:
            return False
        if type(hours) not in (int, float) or not math.isfinite(hours) or not 0 < hours <= 750:
            return False
        if not start <= now < end or end - start > MAX_WINDOW:
            return False
        # Reserve worst-case hours for every reported instance for the full
        # window plus final idle tail and 24h headroom. No live quota promise.
        if (start.year, start.month) != (end.year, end.month):
            return False
        # Leave room for the 10-minute outer probe job and 15-minute idle tail.
        if now + timedelta(minutes=25) >= end:
            return False
        worst = count * ((end - start).total_seconds() / 3600 + .25) + RESERVE_HOURS
        return worst <= hours
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        return False

def main():
    raw = os.environ.get("WATCHCAT_BUDGET", "")
    ok = check_budget(raw, datetime.now(timezone.utc))
    reason = "invalid, expired or insufficient approval" if raw.strip() else "WATCHCAT_BUDGET missing"
    print("Watchcat approved bounded budget: " + ("PASS" if ok else f"DENIED ({reason})"))
    if not ok:
        print(f"::error::{reason}. Probe blocked before network access. Verify current Render workspace hours "
              "and instance count before renewing WATCHCAT_BUDGET.")
    return 0 if ok else 1

if __name__ == "__main__":
    raise SystemExit(main())
