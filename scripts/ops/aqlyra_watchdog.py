"""Bounded public Aqlyra Watchcat; never sends credentials or writes user data."""
import json
import os
import time
from datetime import datetime, timezone
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

FRONTEND = "https://aqlyra-ai.vercel.app"
API = "https://aqlyra-api-free-launch.onrender.com/api/v1"
MAX_BYTES = 512_000
ATTEMPTS = 6
TIMEOUT = 12
RETRY_DELAYS = (3, 7, 12, 20, 25)
TERMINAL_HTTP = {400, 401, 403, 404, 405, 429}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def get(url):
    request = Request(url, headers={
        "Accept": "application/json, text/html",
        "User-Agent": "Aqlyra-Watchcat/2.0",
        "Cache-Control": "no-cache, no-store",
    }, method="GET")
    with build_opener(NoRedirect()).open(request, timeout=TIMEOUT) as response:
        if response.status != 200:
            raise ValueError("unexpected HTTP status")
        body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("response too large")
        return body


def frontend_ready(body):
    payload = json.loads(body)
    return isinstance(payload, dict) and payload.get("status") == "ready"


def api_ready(body):
    payload = json.loads(body)
    if not isinstance(payload, dict):
        return False
    checks = payload.get("checks")
    return (
        payload.get("status") == "ready"
        and payload.get("service") == "aqlyra-rag-ai"
        and isinstance(checks, dict)
        and checks.get("database") == "ready"
        and ("redis" not in checks or checks["redis"] == "ready")
    )


def probe(label, url, validate, *, fetch=get, sleep=time.sleep, clock=time.monotonic, evidence=None, max_attempts=ATTEMPTS):
    if not 1 <= max_attempts <= ATTEMPTS:
        raise ValueError("invalid attempt budget")
    start = clock()
    outcome = "unavailable"
    first_latency = None
    first_outcome = None
    for attempt in range(1, max_attempts + 1):
        before = clock()
        request_started = datetime.now(timezone.utc).isoformat()
        terminal = False
        try:
            if validate(fetch(url)):
                outcome = "first_attempt_ready" if attempt == 1 else "recovered"
            else:
                outcome = "not_ready"
        except HTTPError as exc:
            outcome = "http_" + str(exc.code)
            terminal = exc.code in TERMINAL_HTTP
            print(f"HTTP {label} status={exc.code}", flush=True)
        except (URLError, OSError, HTTPException, ValueError) as exc:
            outcome = "invalid_response" if isinstance(exc, ValueError) else "transport_error"
            print(f"ERROR {label} type={type(exc).__name__}", flush=True)
        # A completed attempt is evidence of a request attempt, not proof Render received it.
        print("WATCHCAT_REQUEST " + json.dumps({"label": label, "attempt": attempt,
              "started_at": request_started, "outcome": outcome}, sort_keys=True), flush=True)
        if attempt == 1:
            first_latency = round((clock() - before) * 1000)
            first_outcome = outcome
        ready = outcome in {"first_attempt_ready", "recovered"}
        if ready or terminal or attempt == max_attempts:
            elapsed = round((clock() - start) * 1000)
            record = {"label": label, "ready": ready, "first_attempt_ready": attempt == 1 and ready,
                      "attempts": attempt, "outcome": outcome, "first_outcome": first_outcome, "terminal": terminal, "first_latency_ms": first_latency,
                      "elapsed_ms": elapsed}
            if evidence is not None:
                evidence.append(record)
            print("WATCHCAT " + json.dumps(record, sort_keys=True), flush=True)
            return ready
        sleep(RETRY_DELAYS[attempt - 1])
    return False


def main():
    # Observe the public user path before deliberately probing the origin.
    # Do not ping other Render services: workspace free hours are shared.
    evidence = []
    initial = probe("Frontend initial user path", FRONTEND + "/api/health", frontend_ready,
                    evidence=evidence, max_attempts=1)
    initial_record = evidence[0] if evidence else {}
    terminal_initial = bool(initial_record.get("terminal"))
    if initial_record.get("outcome") == "http_429":
        print("WATCHCAT initial frontend rate limited; origin probe skipped", flush=True)
        return 1
    direct_index = len(evidence)
    direct = probe("API dependency readiness", API + "/readiness", api_ready, evidence=evidence)
    direct_record = evidence[direct_index] if len(evidence) > direct_index else {}
    terminal_direct = bool(direct_record.get("terminal"))
    # The frontend readiness proxy also calls the API. Do not amplify a 429.
    rate_limited = direct_record.get("outcome") == "http_429"
    frontend = False if rate_limited else (initial if direct else False)
    if not frontend and not terminal_initial and not terminal_direct and not rate_limited:
        frontend = probe("Frontend post-origin recovery", FRONTEND + "/api/health", frontend_ready, evidence=evidence)
    # A free instance can finish waking during the frontend probe.
    # One bounded final direct check avoids a false outage in that case.
    if not direct and frontend and not terminal_direct:
        direct = probe("API dependency readiness after warmup", API + "/readiness", api_ready, evidence=evidence, max_attempts=1)
    ready = direct and frontend
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as output:
            output.write("### Aqlyra Watchcat\n")
            output.write(f"- Initial user-path readiness: {'PASS' if initial else 'FAIL'}\n")
            output.write(f"- API readiness: {'PASS' if direct else 'FAIL'}\n")
            output.write(f"- Frontend readiness: {'PASS' if frontend else 'FAIL'}\n")
            for item in evidence:
                output.write(f"- {item['label']}: {item['outcome']}; "
                             f"first={item.get('first_outcome', 'unknown')}; "
                             f"{item['attempts']} attempts; {item['elapsed_ms']} ms total.\n")
            if rate_limited:
                output.write("- Frontend probe skipped to respect backend rate limit.\n")
            output.write("- Retry recovery is not first-attempt availability.\n")
            output.write("- No authenticated requests or production data mutations.\n")
    return 0 if ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
