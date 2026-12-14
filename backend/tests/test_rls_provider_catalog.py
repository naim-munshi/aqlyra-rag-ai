"""Offline tests of a narrowly scoped provider diagnostic, not release approval."""
from copy import deepcopy
import json
from pathlib import Path

import pytest
from evaluation.rls_provider_catalog import (
    EXPECTED_COUNTS, EXPECTED_EDGE, EXPECTED_OWNERS, STRICT_CLAUSE,
    diagnostic_sql, validate_operator_diagnostic,
)


def fixture():
    from evaluation import rls_provider_catalog as module
    manifest = json.loads(Path(module.__file__).with_name("rls_provider_pg18_candidate.json").read_text())
    strict = dict(manifest["fingerprints"], server_major=18, trusted_catalog_shape_met=False,
                  catalog_prerequisites_met=True, production_approved=False,
                  reviewed_definition_match_proven=False, forced_private_tables=20)
    strict.update({key:0 for key in EXPECTED_COUNTS})
    candidate = dict(strict, trusted_catalog_shape_met=True, **EXPECTED_COUNTS)
    edges = [dict(EXPECTED_EDGE, target=owner) for owner in EXPECTED_OWNERS]
    return deepcopy(strict), deepcopy(candidate), edges, manifest


def test_only_three_predicates_are_changed():
    original = (Path(__file__).resolve().parents[1] / "security/rls/tenant_isolation_catalog_audit.sql").read_text()
    modified = diagnostic_sql(original)
    assert original.count(STRICT_CLAUSE) == 3
    assert modified.count("grantor.rolname='cloud_admin'") == 3
    with pytest.raises(RuntimeError):
        diagnostic_sql(original + STRICT_CLAUSE)


def test_exact_operator_candidate():
    validate_operator_diagnostic(*fixture())


@pytest.mark.parametrize("field,value",[
    ("member","aqlyra_api_login"),("grantor","rehearsal_owner"),
    ("admin_option",False),("set_option",True),("inherit_option",True),
    ("member_bypass",False),("member_login",False),("member_createrole",False),
])
def test_unexpected_edge_rejected(field,value):
    strict,candidate,edges,manifest = fixture()
    edges[0][field] = value
    with pytest.raises(RuntimeError):
        validate_operator_diagnostic(strict,candidate,edges,manifest)


@pytest.mark.parametrize("change",["extra_edge","missing_edge","other_catalog_drift","fingerprint_drift","approval","strict_pass"])
def test_drift_rejected(change):
    strict,candidate,edges,manifest = fixture()
    if change == "extra_edge":
        edges.append(dict(edges[0]))
    elif change == "missing_edge":
        edges.pop()
    elif change == "other_catalog_drift":
        candidate["forced_private_tables"] = 19
    elif change == "fingerprint_drift":
        strict["verifier_definition_sha256"] = candidate["verifier_definition_sha256"] = "drift"
    elif change == "approval":
        candidate["production_approved"] = True
    else:
        strict["trusted_catalog_shape_met"] = True
    with pytest.raises(RuntimeError):
        validate_operator_diagnostic(strict,candidate,edges,manifest)
