"""Request-body limit: enforced before buffering, for Content-Length and chunked bodies."""

import asyncio
import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.middleware import BodySizeLimitMiddleware
from tests.unit.conftest import make_settings

LIMIT = 1000
SECRET = "SECRET-TRANSCRIPT-DO-NOT-LOG"


# --------------------------------------------------------------- ASGI-level --
class Harness:
    """Runs the middleware around a recording app with a scripted receive stream."""

    def __init__(self, chunks, headers=()):
        self.chunks = list(chunks)
        self.headers = [(k.encode(), v.encode()) for k, v in headers]
        self.chunks_served = 0
        self.app_called = False
        self.app_bytes_read = 0
        self.sent = []

    async def app(self, scope, receive, send):
        self.app_called = True
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                break
            self.app_bytes_read += len(message["body"])
            if not message.get("more_body"):
                break
        # The app tries to answer 200 regardless; the middleware must discard it
        # if it already sent a 413.
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"app-response"})

    async def receive(self):
        i = self.chunks_served
        self.chunks_served += 1
        return {
            "type": "http.request",
            "body": self.chunks[i],
            "more_body": i < len(self.chunks) - 1,
        }

    async def send(self, message):
        self.sent.append(message)

    def run(self):
        mw = BodySizeLimitMiddleware(self.app, max_body_bytes=LIMIT)
        scope = {"type": "http", "headers": self.headers}
        asyncio.run(mw(scope, self.receive, self.send))
        return self

    @property
    def statuses(self):
        return [m["status"] for m in self.sent if m["type"] == "http.response.start"]


def test_declared_content_length_over_limit_is_rejected_without_reading_or_calling_app():
    h = Harness([b"x" * 10], headers=[("content-length", str(LIMIT + 1))]).run()
    assert h.statuses == [413]
    assert h.chunks_served == 0  # not a single body byte was read
    assert h.app_called is False


def test_chunked_body_over_limit_stops_reading_early_and_sends_single_413():
    chunks = [b"x" * 100 for _ in range(1000)]  # 100 KB total, limit is 1000 bytes
    h = Harness(chunks).run()  # no content-length header: chunked
    assert h.statuses == [413]
    assert h.chunks_served <= 11  # stopped right after crossing the limit
    assert h.app_bytes_read <= LIMIT  # the app never saw the excess
    body = b"".join(m.get("body", b"") for m in h.sent if m["type"] == "http.response.body")
    assert json.loads(body)["error"]["code"] == "payload_too_large"
    assert b"app-response" not in body  # the app's late 200 was discarded


def test_lying_content_length_is_still_enforced_while_streaming():
    chunks = [b"x" * 100 for _ in range(50)]
    h = Harness(chunks, headers=[("content-length", "10")]).run()
    assert h.statuses == [413]
    assert h.chunks_served <= 11


def test_body_exactly_at_limit_is_passed_to_the_app():
    h = Harness([b"x" * LIMIT], headers=[("content-length", str(LIMIT))]).run()
    assert h.app_called and h.statuses == [200]


def test_limit_crossed_in_the_last_chunk_is_rejected():
    h = Harness([b"x" * LIMIT, b"y"]).run()
    assert h.statuses == [413]


def test_non_http_scopes_pass_through():
    called = []

    async def app(scope, receive, send):
        called.append(scope["type"])

    mw = BodySizeLimitMiddleware(app, max_body_bytes=1)
    asyncio.run(mw({"type": "lifespan"}, None, None))
    assert called == ["lifespan"]


def test_rejection_never_logs_request_contents(caplog):
    caplog.set_level(logging.DEBUG)
    Harness([SECRET.encode() * 200]).run()
    Harness([b"x"], headers=[("content-length", "99999")]).run()
    assert SECRET not in caplog.text
    assert "rejected request" in caplog.text  # we do log the fact, with sizes only


# ------------------------------------------------------- full application ----
def _app_client():
    # max_payload_bytes=100 -> raw body cap = 100*6 + 16384 bytes
    settings = make_settings(max_payload_bytes=100)
    return TestClient(create_app(settings)), settings.max_request_body_bytes


def test_app_rejects_oversized_content_length_with_413():
    client, limit = _app_client()
    with client:
        r = client.post("/api/v1/events", content=b"x" * (limit + 1),
                        headers={"Content-Type": "application/json", "X-API-Key": "unit-test-key",
                                 "Idempotency-Key": "k"})
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"
    assert r.headers["connection"] == "close"


def test_app_rejects_oversized_chunked_body_with_413(caplog):
    caplog.set_level(logging.DEBUG)
    client, limit = _app_client()

    def body():  # a generator makes httpx send Transfer-Encoding: chunked
        for _ in range(60):
            yield SECRET.encode() * 500

    with client:
        r = client.post("/api/v1/events", content=body(),
                        headers={"Content-Type": "application/json", "X-API-Key": "unit-test-key",
                                 "Idempotency-Key": "k"})
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"
    assert SECRET not in caplog.text and SECRET not in r.text


def test_limit_applies_before_authentication():
    # An unauthenticated caller must not be able to make the server buffer a huge body.
    client, limit = _app_client()
    with client:
        r = client.post("/api/v1/events", content=b"x" * (limit + 1),
                        headers={"Content-Type": "application/json"})
    assert r.status_code == 413


def test_derived_limit_formula():
    s = make_settings(max_payload_bytes=65536)
    assert s.max_request_body_bytes == 65536 * 6 + 16 * 1024
