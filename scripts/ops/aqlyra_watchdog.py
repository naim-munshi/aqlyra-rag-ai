"""Bounded public Aqlyra watchdog; never sends credentials or writes user data."""
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

FRONTEND = "https://aqlyra-ai.vercel.app"
API = "https://aqlyra-api-free-launch.onrender.com/api/v1"
MAX_BYTES = 512_000
ATTEMPTS = 6
TIMEOUT = 15
RETRY_DELAY = 15


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def get(url):
    request = Request(url, headers={
        "Accept": "application/json, text/html",
        "User-Agent": "Aqlyra-Uptime-Watchdog/1.0",
        "Cache-Control": "no-cache",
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


def probe(label, url, validate, *, fetch=get, sleep=time.sleep):
    for attempt in range(1, ATTEMPTS + 1):
        try:
            if validate(fetch(url)):
                print(f"PASS {label} attempt={attempt}", flush=True)
                return True
        except HTTPError as exc:
            print(f"HTTP {label} status={exc.code}", flush=True)
        except (URLError, OSError, ValueError) as exc:
            # Only class name; never log URLs, payloads or exception text.
            print(f"ERROR {label} type={type(exc).__name__}", flush=True)
        print(f"RETRY {label} attempt={attempt}/{ATTEMPTS}", flush=True)
        if attempt < ATTEMPTS:
            sleep(RETRY_DELAY)
    print(f"FAIL {label}", flush=True)
    return False


def main():
    # Warm the API and validate real dependencies before the frontend proxy.
    # Do not ping the other Render services: workspace free hours are shared.
    direct = probe("API dependency readiness", API + "/readiness", api_ready)
    frontend = probe("Frontend readiness proxy", FRONTEND + "/api/health", frontend_ready)
    # A free instance can finish waking during the frontend probe.
    # One bounded final direct check avoids a false outage in that case.
    if not direct and frontend:
        direct = probe("API dependency readiness after warmup", API + "/readiness", api_ready)
    ready = direct and frontend
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as output:
            output.write("### Aqlyra uptime watchdog\n")
            output.write(f"- API readiness: {'PASS' if direct else 'FAIL'}\n")
            output.write(f"- Frontend readiness: {'PASS' if frontend else 'FAIL'}\n")
            output.write("- No authenticated requests or production data mutations.\n")
    return 0 if ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
