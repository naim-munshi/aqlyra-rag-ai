# Aqlyra Watchcat — availability control

One workflow, no new service, no credential-bearing health probes. The existing workflow file and Python module names remain stable for compatibility; the operator-facing name is Aqlyra Watchcat.

## Architecture

- GitHub schedule targets six-minute intervals (nine-minute nominal margin before the 15-minute idle window), away from minute zero; job-level concurrency avoids overlapping probes without serializing daily browser/audit jobs.
- Fixed public HTTPS API readiness then frontend proxy readiness. No arbitrary URLs, redirects, auth, inference, document access, or data writes.
- Six bounded attempts with 12-second socket timeout and 3/7/12/20/25-second backoff; the workflow enforces an outer timeout. Terminal 400/401/403/404/405/429 responses stop the probe rather than amplify errors.
- Structured evidence separates first-attempt readiness, recovery, terminal errors, attempts and elapsed milliseconds. Daily Chromium smoke remains.
- Daily/manual scheduler audit uses at most three pages of read-only GitHub run metadata. Reports start-time gaps including observation-window edges; these are scheduler indicators, not exact traffic timestamps or user uptime. Unknown/missing runs never establish availability.

## Acceptance and rollback

Target >=95% first-attempt readiness and stretch >=99%, with <=12-minute scheduling gaps. Measure for at least seven days, include missing schedule slots as unknown, report coverage separately, and compare to an equivalent baseline before claiming cold-start reduction. A recovered readiness probe is not proof of a successful first request. Actual user traffic and dependency failures require independent evidence.

Render Free sleeps after 15 idle minutes and has 750 shared workspace instance-hours per month. GitHub schedules can be delayed or dropped. This best-effort mitigation cannot guarantee continuous uptime; always-on paid compute is the durable idle-spin-down fix and requires separate billing approval. Verify shared usage and do not warm other Render services. If schedule coverage is poor or quota pressure appears, revert the cadence change or disable the workflow and use provider-supported monitoring. No automatic deployment, restart, key rotation or plan change.

See [Render Free limits](https://render.com/docs/free) and [GitHub schedule limitations](https://docs.github.com/en/actions/how-tos/troubleshoot-workflows).

## December 11 incident and tighter monitoring

The verified 02:33 UTC scheduled run (48699030473) recorded five API 503s and recovery on attempt six after 68.694 seconds; Render application logs recorded shutdown at 01:36:43 UTC and a different instance starting Uvicorn at 02:34:08 UTC. This establishes a process restart, not its exact platform cause. The six-minute nominal schedule adds margin without a second keepalive workflow. Standard GitHub hosted runners are free for this public repository, but check quotas/terms before rollout; one continuously running Render instance uses up to 744 of the 750 monthly shared free hours in a 31-day month. No extra services or fabricated workload. Keep daily scheduler audit independent of the probe lock; report failed, cancelled, pending and successful workflows separately. Explicit first probe outcome and one bounded final recheck prevent confusing retry success with initial readiness. Missing history remains unknown. No guarantee of uptime; investigate platform restarts, dependency latency and actual scheduling gaps separately. Roll back cadence if provider policy, usage, or scheduler evidence requires it. Production cutover remains independently gated.
