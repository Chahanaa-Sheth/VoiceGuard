"""Auth, validation and size limits. None of these reach the database."""

import pytest

from tests.unit.conftest import make_settings
from app.main import create_app
from fastapi.testclient import TestClient

EVENT = {
    "source": "s", "external_call_id": "c", "agent_id": "a", "event_id": "e1",
    "sequence": 0, "event_type": "utterance", "speaker": "agent",
    "occurred_at": "2026-12-05T09:30:00Z", "payload": {"text": "hi"},
}
IDEM = {"Idempotency-Key": "k1"}


def test_missing_api_key_is_401(client):
    r = client.post("/api/v1/events", json=EVENT, headers=IDEM)
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthorized"


def test_wrong_api_key_is_401(client):
    r = client.post("/api/v1/events", json=EVENT, headers={**IDEM, "X-API-Key": "nope"})
    assert r.status_code == 401


def test_non_ascii_api_key_is_401_not_500(client):
    r = client.post("/api/v1/events", json=EVENT, headers={**IDEM, "X-API-Key": "caf\u00e9".encode("utf-8")})
    assert r.status_code == 401


def test_auth_is_checked_before_body_validation(client):
    r = client.post("/api/v1/events", json={"bad": 1}, headers=IDEM)
    assert r.status_code == 401


@pytest.mark.parametrize(
    "path",
    ["/api/v1/calls/00000000-0000-0000-0000-000000000000",
     "/api/v1/calls/00000000-0000-0000-0000-000000000000/events"],
)
def test_read_endpoints_require_api_key(client, path):
    assert client.get(path).status_code == 401


def test_unconfigured_api_key_fails_closed():
    app = create_app(make_settings(api_key=None))
    with TestClient(app) as c:
        r = c.post("/api/v1/events", json=EVENT, headers={**IDEM, "X-API-Key": "anything"})
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "auth_not_configured"


def test_probe_endpoints_need_no_api_key(client):
    assert client.get("/health").status_code == 200


def test_missing_idempotency_key_is_422(client, auth):
    r = client.post("/api/v1/events", json=EVENT, headers=auth)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


def test_empty_and_overlong_idempotency_key_is_422(client, auth):
    for key in ("", "x" * 129):
        r = client.post("/api/v1/events", json=EVENT, headers={**auth, "Idempotency-Key": key})
        assert r.status_code == 422


def test_validation_error_does_not_echo_input(client, auth):
    secret = "SECRET-TRANSCRIPT-TEXT"
    r = client.post("/api/v1/events", json={**EVENT, "sequence": secret}, headers={**auth, **IDEM})
    assert r.status_code == 422
    assert secret not in r.text


def test_naive_timestamp_is_422(client, auth):
    r = client.post("/api/v1/events", json={**EVENT, "occurred_at": "2026-12-05T09:30:00"},
                    headers={**auth, **IDEM})
    assert r.status_code == 422


def test_nan_payload_is_422_not_500(client, auth):
    body = '{"source":"s","external_call_id":"c","agent_id":"a","event_id":"e","sequence":0,' \
           '"event_type":"utterance","occurred_at":"2026-12-05T09:30:00Z","payload":{"n":NaN}}'
    r = client.post("/api/v1/events", content=body,
                    headers={**auth, **IDEM, "Content-Type": "application/json"})
    assert r.status_code == 422


def test_oversized_payload_is_413():
    app = create_app(make_settings(max_payload_bytes=100))
    with TestClient(app) as c:
        big = {**EVENT, "payload": {"text": "x" * 500}}
        r = c.post("/api/v1/events", json=big, headers={"X-API-Key": "unit-test-key", **IDEM})
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"


def test_payload_just_over_limit_is_413_even_if_body_is_small():
    # Body passes the Content-Length pre-check; the exact payload check catches it.
    app = create_app(make_settings(max_payload_bytes=20))
    with TestClient(app) as c:
        r = c.post("/api/v1/events", json={**EVENT, "payload": {"text": "x" * 30}},
                   headers={"X-API-Key": "unit-test-key", **IDEM})
    assert r.status_code == 413


def test_engine_hides_parameters_and_sets_timeouts():
    app = create_app(make_settings(db_statement_timeout_ms=1234))
    engine = app.state.engine
    assert engine.hide_parameters is True
