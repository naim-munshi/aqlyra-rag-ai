from fastapi.testclient import TestClient

from app.config.settings import settings


USER_DATA = {
    "username": "processinguser",
    "email": "processinguser@example.com",
    "password": "TestPass123!",
}


def create_auth_headers(
    client: TestClient,
) -> dict[str, str]:
    register_response = client.post(
        "/api/v1/auth/register",
        json=USER_DATA,
    )

    assert register_response.status_code == 201

    login_response = client.post(
        "/api/v1/auth/login",
        json={
            "email": USER_DATA["email"],
            "password": USER_DATA["password"],
        },
    )

    assert login_response.status_code == 200

    token = login_response.json()["access_token"]

    return {
        "Authorization": f"Bearer {token}",
    }


def upload_test_document(
    client: TestClient,
    headers: dict[str, str],
    *,
    text: str | None = None,
):
    if text is None:
        text = (
            "# Introduction\n\n"
            "Aqlyra RAG AI securely processes documents.\n\n"
            "# Retrieval\n\n"
            "Relevant evidence is retrieved with citations.\n"
        )
    content = text.encode("utf-8")

    return client.post(
        "/api/v1/documents/upload",
        headers=headers,
        files={
            "file": (
                "processing-test.md",
                content,
                "text/markdown",
            ),
        },
    )


def test_revised_upload_is_auto_queued_and_preserves_previous_version(
    client: TestClient,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        settings,
        "KNOWLEDGE_AUTO_INDEX_ENABLED",
        True,
    )
    headers = create_auth_headers(client)

    first = upload_test_document(client=client, headers=headers)
    assert first.status_code == 201
    first_id = first.json()["id"]

    revised = upload_test_document(
        client=client,
        headers=headers,
        text=(
            "# Revised Knowledge\n\n"
            "The revised policy now sets the retention period to 90 days.\n"
        ),
    )
    assert revised.status_code == 201
    revised_payload = revised.json()

    assert revised_payload["id"] != first_id
    assert revised_payload["status"] == "queued"

    listing = client.get("/api/v1/documents", headers=headers)
    assert listing.status_code == 200
    listed_ids = {item["id"] for item in listing.json()["items"]}
    assert first_id in listed_ids
    assert revised_payload["id"] in listed_ids


def test_document_can_be_processed(
    client: TestClient,
) -> None:
    headers = create_auth_headers(client)

    upload_response = upload_test_document(
        client=client,
        headers=headers,
    )

    assert upload_response.status_code == 201

    document_id = upload_response.json()["id"]

    process_response = client.post(
        f"/api/v1/documents/{document_id}/process",
        headers=headers,
    )

    assert process_response.status_code == 200

    payload = process_response.json()

    assert payload["id"] == document_id
    assert payload["status"] == "ready"
    assert payload["word_count"] > 0
    assert payload["requires_ocr"] is False
    assert payload["processed_at"] is not None


def test_processed_document_has_units(
    client: TestClient,
) -> None:
    headers = create_auth_headers(client)

    upload_response = upload_test_document(
        client=client,
        headers=headers,
    )

    assert upload_response.status_code == 201

    document_id = upload_response.json()["id"]

    process_response = client.post(
        f"/api/v1/documents/{document_id}/process",
        headers=headers,
    )

    assert process_response.status_code == 200

    units_response = client.get(
        f"/api/v1/documents/{document_id}/units",
        headers=headers,
    )

    assert units_response.status_code == 200

    payload = units_response.json()

    assert payload["document_id"] == document_id
    assert payload["document_status"] == "ready"
    assert payload["total"] >= 2
    assert len(payload["items"]) >= 2

    combined_content = " ".join(
        unit["content"]
        for unit in payload["items"]
    )

    assert "securely processes documents" in combined_content
    assert "retrieved with citations" in combined_content


def test_ready_document_cannot_be_processed_again(
    client: TestClient,
) -> None:
    headers = create_auth_headers(client)

    upload_response = upload_test_document(
        client=client,
        headers=headers,
    )

    assert upload_response.status_code == 201

    document_id = upload_response.json()["id"]

    first_process_response = client.post(
        f"/api/v1/documents/{document_id}/process",
        headers=headers,
    )

    second_process_response = client.post(
        f"/api/v1/documents/{document_id}/process",
        headers=headers,
    )

    assert first_process_response.status_code == 200
    assert second_process_response.status_code == 409



def test_missing_uploaded_original_returns_safe_conflict(
    client: TestClient, monkeypatch,
) -> None:
    """Missing ephemeral originals are a user-fixable 409, not an HTTP 500.

    Simulate the stored file disappearing without deleting any real upload.
    The endpoint must not expose internal filesystem paths in its response.
    """
    import app.services.document_processing_service as processing
    from app.services.document_processing_service import StoredDocumentNotFoundError

    headers = create_auth_headers(client)
    uploaded = upload_test_document(client, headers)
    assert uploaded.status_code == 201
    document_id = uploaded.json()["id"]

    def lost_original(_path):
        raise StoredDocumentNotFoundError(
            "private/internal/uploads/path/missing-document.pdf"
        )

    monkeypatch.setattr(processing, "_resolve_stored_document_path", lost_original)
    response = client.post(
        f"/api/v1/documents/{document_id}/process",
        headers=headers,
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == (
        "Original document file is unavailable. Please upload it again."
    )
    assert "private/internal" not in response.text

    # Processing records the error; it must never mark a missing file ready.
    documents = client.get("/api/v1/documents", headers=headers)
    assert documents.status_code == 200
    record = next(
        item for item in documents.json()["items"]
        if item["id"] == document_id
    )
    assert record["status"] == "failed"
