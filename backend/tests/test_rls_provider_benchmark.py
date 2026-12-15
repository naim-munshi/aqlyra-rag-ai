"""Offline guards for the optional dedicated Neon benchmark."""
import pytest

from evaluation.rls_provider_benchmark import DATABASE, HOSTS, guarded_url
from evaluation.rls_latency import percentile


def test_provider_guard_accepts_only_explicit_rehearsal_endpoint():
    for host in HOSTS:
        url = guarded_url(f"postgresql://aqlyra_api_login:synthetic@{host}/{DATABASE}?sslmode=verify-full",
                          "aqlyra_api_login")
        assert url.drivername == "postgresql+psycopg"
        assert url.database == DATABASE


@pytest.mark.parametrize("value",[
    "postgresql://aqlyra_api_login:synthetic@localhost/aqlyra_rls_test?sslmode=verify-full",
    "postgresql://aqlyra_api_login:synthetic@ep-purple-cell-bi2j6ga8.c-5.ap-southeast-1.aws.neon.tech/neondb?sslmode=verify-full",
    "postgresql://rehearsal_owner:synthetic@ep-purple-cell-bi2j6ga8.c-5.ap-southeast-1.aws.neon.tech/aqlyra_rls_test?sslmode=verify-full",
    "postgresql://aqlyra_api_login:synthetic@ep-purple-cell-bi2j6ga8.c-5.ap-southeast-1.aws.neon.tech/aqlyra_rls_test?sslmode=require",
    "postgresql://aqlyra_api_login:synthetic@ep-purple-cell-bi2j6ga8.c-5.ap-southeast-1.aws.neon.tech/aqlyra_rls_test?sslmode=verify-full&host=other.example",
])
def test_provider_guard_rejects_wrong_target_or_tls(value):
    with pytest.raises(ValueError,match="dedicated"):
        guarded_url(value,"aqlyra_api_login")


def test_original_nearest_rank_quantile():
    assert percentile(list(range(1,31)),.95)==29


def test_provider_runner_cannot_silently_use_failed_ticket_protocol():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "evaluation/rls_provider_benchmark.py").read_text()
    assert 'TENANT_RLS_SESSION_TICKETS="false"' in source
    assert 'TENANT_RLS_SESSION_TICKET_PIPELINE="false"' in source
