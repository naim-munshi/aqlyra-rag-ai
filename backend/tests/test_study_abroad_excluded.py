"""Core release regression: Study Abroad is deliberately not exposed.

Historical Study Abroad tables may still exist in an upgraded customer
database. This test checks the API/model surface only and never drops or
mutates those tables.
"""
from app.database.base import Base


def test_study_abroad_api_is_not_registered(client):
    cases = (
        ("get", "/api/v1/study-abroad/workflows", None),
        ("get", "/api/v1/study-abroad/cases", None),
        ("post", "/api/v1/study-abroad/cases", {"workflow": "student"}),
    )
    for method, path, payload in cases:
        request = getattr(client, method)
        response = (
            request(path, json=payload)
            if payload is not None
            else request(path)
        )
        assert response.status_code == 404, response.text


def test_study_abroad_models_are_not_registered():
    deferred_tables = {
        "study_cases",
        "study_case_documents",
        "study_research_reports",
        "study_universities",
    }
    assert deferred_tables.isdisjoint(Base.metadata.tables)
