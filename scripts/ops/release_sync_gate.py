#!/usr/bin/env python3
"""Read-only, exact-commit synchronization gate for Aqlyra's two live services.

A pass verifies public deployment identity at one point in time, not security,
provider acceptance, feature availability, or authorization to promote.
"""
import argparse
import json
import re
from urllib.error import URLError
from urllib.request import build_opener

from staging_smoke import NoRedirect, fetch, validate_base_url


def valid_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def check(opener, frontend, backend, expected, timeout):
    errors = []
    observed = {}
    for label, origin, path, fields in (
        ("frontend", frontend, "/api/health", ("frontend_git_sha", "backend_git_sha")),
        ("backend", backend, "/api/v1/readiness", ("deployment_git_sha",)),
    ):
        try:
            status, headers, raw = fetch(opener, origin + path, timeout)
        except (URLError, TimeoutError, OSError) as exc:
            errors.append(f"{label}: request failed ({type(exc).__name__})")
            continue
        if status != 200 or len(raw) > 65536:
            errors.append(f"{label}: readiness HTTP {status} or oversized response")
            continue
        if label == "frontend" and "no-store" not in headers.get("Cache-Control", "").lower():
            errors.append("frontend: missing no-store readiness header")
        if headers.get("Age", "0").strip() != "0":
            errors.append(f"{label}: cached readiness response")
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeError):
            errors.append(f"{label}: invalid readiness JSON")
            continue
        if not isinstance(payload, dict) or payload.get("status") != "ready":
            errors.append(f"{label}: not ready")
            continue
        if label == "backend" and payload.get("service") != "aqlyra-rag-ai":
            errors.append("backend: unexpected service identity")
        for field in fields:
            value = payload.get(field)
            if not valid_sha(value):
                errors.append(f"{label}: missing or malformed {field}")
                continue
            observed[field] = value
            if value != expected:
                errors.append(f"{label}: {field} does not match reviewed SHA")
    return {
        "expected_sha": expected,
        "observed": observed,
        "release_synchronized": not errors,
        "production_approved": False,
        "errors": errors,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frontend-origin", required=True)
    parser.add_argument("--backend-origin", required=True)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--timeout", type=float, default=12)
    parser.add_argument("--allow-http-loopback", action="store_true")
    args = parser.parse_args(argv)
    if not valid_sha(args.expected_sha):
        parser.error("--expected-sha must be the reviewed full lowercase 40-character SHA")
    if not 0 < args.timeout <= 60:
        parser.error("--timeout must be between 0 and 60 seconds")
    try:
        frontend = validate_base_url(args.frontend_origin, args.allow_http_loopback)
        backend = validate_base_url(args.backend_origin, args.allow_http_loopback)
    except ValueError as exc:
        parser.error(str(exc))
    report = check(build_opener(NoRedirect()), frontend, backend, args.expected_sha, args.timeout)
    print(json.dumps(report, indent=2))
    return 0 if report["release_synchronized"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
