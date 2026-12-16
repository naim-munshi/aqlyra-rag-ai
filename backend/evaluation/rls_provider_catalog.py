"""Synthetic Neon-only operator-edge diagnostic; never a production acceptance gate.

Keep the original SQL audit intact. Permit exactly the observed provider-created
ADMIN-only incoming edges for a diagnostic copy of three predicates, and prove
the rest of the catalog and all nine CI fingerprint groups are unchanged.
The privileged deployment operator remains in the trusted control-plane
boundary: ADMIN can regrant membership. This is not independent approval.
"""
import json
from pathlib import Path

from sqlalchemy import text


STRICT_CLAUSE = "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.roleid=o.oid)"
DIAGNOSTIC_CLAUSE = (
    "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m "
    "JOIN pg_catalog.pg_roles member ON member.oid=m.member "
    "JOIN pg_catalog.pg_roles grantor ON grantor.oid=m.grantor WHERE m.roleid=o.oid "
    "AND NOT (member.rolname='rehearsal_owner' AND grantor.rolname='cloud_admin' "
    "AND m.admin_option AND NOT m.inherit_option AND NOT m.set_option "
    "AND member.rolcanlogin AND member.rolbypassrls AND member.rolcreaterole))"
)
OWNER_EDGE_SQL = text(
    "SELECT target.rolname::pg_catalog.text AS target,member.rolname::pg_catalog.text AS member,"
    "grantor.rolname::pg_catalog.text AS grantor,m.admin_option,m.inherit_option,m.set_option,"
    "member.rolcanlogin AS member_login,member.rolbypassrls AS member_bypass,"
    "member.rolcreaterole AS member_createrole FROM pg_catalog.pg_auth_members m "
    "JOIN pg_catalog.pg_roles target ON target.oid=m.roleid "
    "JOIN pg_catalog.pg_roles member ON member.oid=m.member "
    "JOIN pg_catalog.pg_roles grantor ON grantor.oid=m.grantor "
    "WHERE target.rolname IN ('aqlyra_identity_verifier','aqlyra_metrics_owner',"
    "'aqlyra_queue_owner','aqlyra_quota_owner') ORDER BY 1,2,3"
)
EXPECTED_OWNERS = frozenset({
    "aqlyra_identity_verifier", "aqlyra_metrics_owner",
    "aqlyra_queue_owner", "aqlyra_quota_owner",
})
EXPECTED_EDGE = {
    "member": "rehearsal_owner", "grantor": "cloud_admin",
    "admin_option": True, "inherit_option": False, "set_option": False,
    "member_login": True, "member_bypass": True, "member_createrole": True,
}
EXPECTED_COUNTS = {
    "isolated_metrics_function_candidates": 2,
    "isolated_queue_function_candidates": 2,
    "isolated_quota_function_candidates": 1,
}
FINGERPRINT_KEYS = frozenset({
    "policy_fingerprints","service_role_fingerprints","service_membership_inventory",
    "verifier_definition_sha256","assertion_installer_sha256","metrics_function_fingerprints",
    "queue_function_fingerprints","quota_function_fingerprints","account_challenge_policy_fingerprints",
})


def diagnostic_sql(original):
    if original.count(STRICT_CLAUSE) != 3:
        raise RuntimeError("Strict audit shape changed; diagnostic must be reviewed")
    return original.replace(STRICT_CLAUSE, DIAGNOSTIC_CLAUSE)


def canonical(value):
    # psycopg normally decodes JSONB; support serialized connector evidence too.
    if isinstance(value, str) and value.startswith(("[", "{")):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    if isinstance(value, list):
        return sorted((canonical(item) for item in value),
                      key=lambda item: json.dumps(item, sort_keys=True))
    if isinstance(value, dict):
        return {key: canonical(item) for key, item in value.items()}
    return value


def validate_operator_diagnostic(strict, candidate, edges, manifest):
    """Fail closed on any change other than the five expected definer counts."""
    if (strict.get("server_major") != 18 or candidate.get("server_major") != 18
            or strict.get("trusted_catalog_shape_met") is not False
            or strict.get("catalog_prerequisites_met") is not True
            or candidate.get("trusted_catalog_shape_met") is not True
            or strict.get("production_approved") is not False
            or candidate.get("production_approved") is not False
            or strict.get("reviewed_definition_match_proven") is not False
            or candidate.get("reviewed_definition_match_proven") is not False):
        raise RuntimeError("Unexpected catalog acceptance shape")
    edges = [dict(edge) for edge in edges]
    if len(edges) != len(EXPECTED_OWNERS) or {edge.get("target") for edge in edges} != EXPECTED_OWNERS:
        raise RuntimeError("Unexpected definer-owner membership inventory")
    for edge in edges:
        if set(edge) != {"target", *EXPECTED_EDGE} or any(
                edge.get(key) != value for key, value in EXPECTED_EDGE.items()):
            raise RuntimeError("Unexpected operator membership privileges")
    for name, expected in EXPECTED_COUNTS.items():
        if strict.get(name) != 0 or candidate.get(name) != expected:
            raise RuntimeError("Unexpected definer function counts")
    changed = {"trusted_catalog_shape_met", *EXPECTED_COUNTS}
    if canonical({k:v for k,v in strict.items() if k not in changed}) != canonical(
            {k:v for k,v in candidate.items() if k not in changed}):
        raise RuntimeError("Diagnostic changed unrelated catalog evidence")
    expected = manifest.get("fingerprints", {})
    if (manifest.get("server_major") != 18 or manifest.get("independently_approved") is not False
            or set(expected) != FINGERPRINT_KEYS):
        raise RuntimeError("Candidate manifest is missing or invalid")
    for name in FINGERPRINT_KEYS:
        if name not in strict or canonical(strict[name]) != canonical(expected[name]):
            raise RuntimeError("CI fingerprint mismatch: "+name)


def check_operator_diagnostic(connection, original, strict):
    # The caller enforces the exact rehearsal hostname/database/login and TLS.
    # Read all evidence within the same repeatable-read, read-only transaction.
    candidate = connection.execute(text(diagnostic_sql(original))).mappings().one()
    edges = connection.execute(OWNER_EDGE_SQL).mappings().all()
    manifest = json.loads(Path(__file__).with_name("rls_provider_pg18_candidate.json").read_text())
    validate_operator_diagnostic(strict, candidate, edges, manifest)
