"""Regression tests for the complete multipart ingress envelope limit."""
import asyncio

from app.middleware.multipart_body_limit import MultipartBodyLimitMiddleware


def _run_request(*, headers, chunks, path="/api/v1/documents/upload", method="POST"):
    events = [
        {
            "type": "http.request",
            "body": chunk,
            "more_body": index < len(chunks) - 1,
        }
        for index, chunk in enumerate(chunks)
    ]
    responses = []

    async def receive():
        if events:
            return events.pop(0)
        return {"type": "http.disconnect"}

    async def send(message):
        responses.append(message)

    async def downstream(scope, inner_receive, inner_send):
        while True:
            message = await inner_receive()
            if message.get("type") != "http.request" or not message.get("more_body", False):
                break
        await inner_send({"type": "http.response.start", "status": 200, "headers": []})
        await inner_send({"type": "http.response.body", "body": b"ok", "more_body": False})

    app = MultipartBodyLimitMiddleware(
        downstream,
        max_body_bytes=10,
        upload_path="/api/v1/documents/upload",
    )
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "headers": headers,
    }
    asyncio.run(app(scope, receive, send))
    return responses


def _status(responses):
    return next(item["status"] for item in responses if item["type"] == "http.response.start")


def test_declared_oversized_multipart_body_rejected_before_parser():
    responses = _run_request(
        headers=[
            (b"content-type", b"multipart/form-data; boundary=test"),
            (b"content-length", b"11"),
        ],
        chunks=[],
    )
    assert _status(responses) == 413


def test_chunked_multipart_body_without_content_length_is_bounded():
    responses = _run_request(
        headers=[(b"content-type", b"multipart/form-data; boundary=test")],
        chunks=[b"12345", b"678901"],
    )
    assert _status(responses) == 413
    body = next(item["body"] for item in responses if item["type"] == "http.response.body")
    assert b"Multipart upload body is too large" in body


def test_forged_small_content_length_does_not_bypass_multipart_cap():
    responses = _run_request(
        headers=[
            (b"content-type", b"multipart/form-data; boundary=test"),
            (b"content-length", b"1"),
        ],
        chunks=[b"123456", b"78901"],
    )
    assert _status(responses) == 413


def test_non_upload_routes_keep_existing_request_handling():
    responses = _run_request(
        headers=[(b"content-type", b"multipart/form-data; boundary=test")],
        chunks=[b"x" * 40],
        path="/api/v1/other",
    )
    assert _status(responses) == 200

def test_fastapi_multipart_parser_returns_413_for_chunked_overflow():
    from fastapi import FastAPI, File, UploadFile
    from fastapi.testclient import TestClient

    app = FastAPI()
    called = []

    @app.post("/api/v1/documents/upload")
    async def upload(file: UploadFile = File(...)):
        called.append(True)
        return {"size": len(await file.read())}

    app.add_middleware(
        MultipartBodyLimitMiddleware,
        max_body_bytes=256,
        upload_path="/api/v1/documents/upload",
    )
    boundary = "aqlyra-test"
    prefix = (
        "--" + boundary + "\r\n"
        'Content-Disposition: form-data; name="file"; filename="test.txt"\r\n'
        "Content-Type: text/plain\r\n\r\n"
    ).encode()
    suffix = ("\r\n--" + boundary + "--\r\n").encode()
    headers = {"Content-Type": "multipart/form-data; boundary=" + boundary}
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/documents/upload",
            headers=headers,
            content=iter([prefix, b"x" * 512, suffix]),
        )
        assert response.status_code == 413
        assert response.json() == {"detail": "Multipart upload body is too large"}
        assert response.headers["cache-control"] == "private, no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert called == []

        response = client.post(
            "/api/v1/documents/upload",
            headers=headers,
            content=iter([prefix, b"ok", suffix]),
        )
        assert response.status_code == 200
        assert response.json() == {"size": 2}
        assert called == [True]
