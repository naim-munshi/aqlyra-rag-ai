"""Core release regression: Study Abroad is deliberately not exposed.

Historical Study Abroad tables may still exist in an upgraded customer
database. This test checks the API/model surface only and never drops or
mutates those tables.
"""
from app.database.base import Base


def test_study_abroad_api_is_not_registered(client):
    for method, path, payload in (
        ("get", "/api/v1/study-abroad/workflows", None),
        ("get", "/api/v1/study-abroad/cases", None),
        ("post", "/api/v1/study-abroad/cases", {"workflow": "student"}),
    ):
        response = getattr(client, method)(path, json=payload) if payload is not None else getattr(client, method)(path)
        assert response.status_code == 404, response.text


def test_study_abroad_models_are_not_registered():
    forbidden = {
        "study_cases",
        "study_case_documents",
        "study_research_reports",
        "study_universities",
    }
    assert forbidden.isdisjoint(Base.metadata.tables)
