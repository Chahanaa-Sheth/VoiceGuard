"""Idempotency matrix and data-integrity behavior through the real API + PostgreSQL."""

from sqlalchemy import text

from tests.integration.conftest import AuthedClient, make_settings
from tests.integration.helpers import event, post
from app.main import create_app


def count(db_engine, table="conversation_events"):
    with db_engine.connect() as conn:
        return conn.execute(text(f"SELECT count(*) FROM {table}")).scalar()


def test_first_event_is_201_and_stored(client, db_engine):
    body = event()
    r = post(client, body)
    assert r.status_code == 201
    data = r.json()
    assert data["duplicate"] is False
    assert data["event_id"] == body["event_id"]
    assert count(db_engine) == 1 and count(db_engine, "calls") == 1


def test_same_event_same_payload_same_key_is_200_duplicate(client, db_engine):
    body = event()
    first = post(client, body, key="k1")
    again = post(client, body, key="k1")
    assert again.status_code == 200
    assert again.json()["duplicate"] is True
    assert again.json()["id"] == first.json()["id"]
    # Original received_at is preserved, not refreshed.
    assert again.json()["received_at"] == first.json()["received_at"]
    assert count(db_engine) == 1


def test_same_event_same_payload_different_unused_key_is_200_duplicate(client, db_engine):
    body = event()
    first = post(client, body, key="k1")
    again = post(client, body, key="k2-unused")
    assert again.status_code == 200 and again.json()["duplicate"] is True
    assert again.json()["id"] == first.json()["id"]
    assert count(db_engine) == 1
    # The unused key must not have been recorded anywhere.
    with db_engine.connect() as conn:
        keys = conn.execute(text("SELECT idempotency_key FROM conversation_events")).scalars().all()
    assert keys == ["k1"]


def test_same_event_different_payload_is_409_idempotency_conflict(client, db_engine):
    body = event()
    post(client, body, key="k1")
    for key in ("k1", "k-other"):
        r = post(client, {**body, "payload": {"text": "CHANGED"}}, key=key)
        assert r.status_code == 409
        assert r.json()["error"]["code"] == "idempotency_conflict"
    assert count(db_engine) == 1


def test_changed_non_payload_field_is_also_a_conflict(client):
    body = event()
    post(client, body, key="k1")
    r = post(client, {**body, "speaker": "customer"}, key="k1")
    assert r.status_code == 409 and r.json()["error"]["code"] == "idempotency_conflict"


def test_different_event_same_key_is_409_idempotency_conflict(client, db_engine):
    post(client, event(), key="shared")
    r = post(client, event(), key="shared")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "idempotency_conflict"
    assert count(db_engine) == 1


def test_different_event_same_sequence_is_409_sequence_conflict(client, db_engine):
    post(client, event(sequence=5))
    r = post(client, event(sequence=5))
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "sequence_conflict"
    assert count(db_engine) == 1


def test_partial_identity_collision_is_never_a_retry(client, db_engine):
    a = event()
    b = event()
    post(client, a, key="KA")
    post(client, b, key="KB")
    # Exact content of A, but carrying B's key: event_id -> row A, key -> row B.
    # Must be 409, not a "harmless" duplicate.
    r = post(client, a, key="KB")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "idempotency_conflict"
    assert count(db_engine) == 2


def test_same_identifiers_in_different_calls_are_independent(client, db_engine):
    body1 = event(external_call_id="call-A", event_id="same", sequence=0)
    body2 = event(external_call_id="call-B", event_id="same", sequence=0)
    assert post(client, body1, key="same-key").status_code == 201
    assert post(client, body2, key="same-key").status_code == 201
    assert count(db_engine, "calls") == 2


def test_same_external_call_id_in_different_sources_are_different_calls(client, db_engine):
    assert post(client, event(source="acme")).status_code == 201
    assert post(client, event(source="globex")).status_code == 201
    assert count(db_engine, "calls") == 2


def test_gaps_and_out_of_order_events_are_accepted(client):
    r1 = post(client, event(sequence=10))
    r0 = post(client, event(sequence=3))  # late, earlier sequence, gap before it
    r2 = post(client, event(sequence=0))
    assert [r.status_code for r in (r1, r0, r2)] == [201, 201, 201]
    call_id = r1.json()["call_id"]
    got = client.get(f"/api/v1/calls/{call_id}/events", headers=client.auth).json()
    assert [e["sequence"] for e in got["events"]] == [0, 3, 10]


def test_conflicting_request_changes_nothing(client, db_engine):
    post(client, event(sequence=1))
    before = (count(db_engine, "calls"), count(db_engine))
    r = post(client, event(sequence=1))
    assert r.status_code == 409
    assert (count(db_engine, "calls"), count(db_engine)) == before


def test_received_at_is_server_time_and_occurred_at_preserved(client, db_engine):
    r = post(client, event(occurred_at="2020-01-01T00:00:00+02:00"))
    with db_engine.connect() as conn:
        occurred, received = conn.execute(
            text("SELECT occurred_at, received_at FROM conversation_events")
        ).one()
    assert occurred.isoformat() == "2019-12-31T22:00:00+00:00"
    assert received > occurred
    assert r.json()["received_at"]


def test_payload_roundtrips_exactly(client):
    payload = {"text": "héllo \u2603", "n": 1.5, "nested": {"a": [1, None, True]}}
    r = post(client, event(payload=payload))
    got = client.get(f"/api/v1/calls/{r.json()['call_id']}/events", headers=client.auth).json()
    assert got["events"][0]["payload"] == payload


def test_payload_at_limit_accepted_over_limit_rejected(test_db_url):
    overhead = len('{"t":""}')
    with AuthedClient(create_app(make_settings(test_db_url, max_payload_bytes=50))) as c:
        ok = post(c, event(payload={"t": "x" * (50 - overhead)}))
        too_big = post(c, event(payload={"t": "x" * (51 - overhead)}))
    assert ok.status_code == 201
    assert too_big.status_code == 413


def test_unknown_call_404(client):
    r = client.get("/api/v1/calls/00000000-0000-0000-0000-000000000000", headers=client.auth)
    assert r.status_code == 404 and r.json()["error"]["code"] == "call_not_found"


def test_events_pagination(client):
    first = post(client, event(sequence=1))
    for s in (2, 3, 4):
        post(client, event(sequence=s))
    cid = first.json()["call_id"]
    page = client.get(f"/api/v1/calls/{cid}/events?limit=2&after_sequence=1", headers=client.auth).json()
    assert [e["sequence"] for e in page["events"]] == [2, 3]


def test_auth_required_on_real_endpoints(client):
    assert client.post("/api/v1/events", json=event(), headers={"Idempotency-Key": "k"}).status_code == 401
    assert client.post(
        "/api/v1/events", json=event(),
        headers={"Idempotency-Key": "k", "X-API-Key": "wrong"},
    ).status_code == 401
