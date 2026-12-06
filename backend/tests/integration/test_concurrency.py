"""Simultaneous requests against real PostgreSQL.

Each request goes through its own TestClient (own event-loop thread) and all
workers are released together by a barrier, so the inserts genuinely overlap in
the database.
"""

import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import create_app
from tests.integration.conftest import AuthedClient, make_settings
from tests.integration.helpers import event

N = 12
ROUNDS = 5  # repeated so a race-condition false pass is very unlikely


@pytest.fixture
def app(test_db_url):
    application = create_app(make_settings(test_db_url, db_pool_size=N + 4))
    with TestClient(application):  # run lifespan
        yield application


def fire(app, requests):
    """requests: list of (body, idempotency_key). Returns the responses."""
    barrier = threading.Barrier(len(requests))

    def worker(item):
        body, key = item
        client = AuthedClient(app)
        headers = {"Idempotency-Key": key, **AuthedClient.auth}
        barrier.wait(timeout=30)
        return client.post("/api/v1/events", json=body, headers=headers)

    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        return list(pool.map(worker, requests))


def rows(db_engine, table):
    with db_engine.connect() as conn:
        return conn.execute(text(f"SELECT count(*) FROM {table}")).scalar()


def codes(responses):
    return dict(Counter(r.status_code for r in responses))


@pytest.mark.parametrize("round_", range(ROUNDS))
def test_identical_simultaneous_requests_create_exactly_one_event(app, db_engine, round_):
    body = event(external_call_id=f"conc-{round_}")  # new call: also races the call upsert
    responses = fire(app, [(body, "same-key")] * N)
    assert codes(responses) == {201: 1, 200: N - 1}
    assert len({r.json()["id"] for r in responses}) == 1
    assert sum(r.json()["duplicate"] is False for r in responses) == 1
    assert rows(db_engine, "conversation_events") == 1
    assert rows(db_engine, "calls") == 1


@pytest.mark.parametrize("round_", range(ROUNDS))
def test_same_event_with_different_keys_simultaneously_creates_one_event(app, db_engine, round_):
    body = event(external_call_id=f"conc-{round_}")
    responses = fire(app, [(body, f"key-{i}") for i in range(N)])
    assert codes(responses) == {201: 1, 200: N - 1}
    assert rows(db_engine, "conversation_events") == 1


@pytest.mark.parametrize("round_", range(ROUNDS))
def test_same_sequence_different_events_exactly_one_wins(app, db_engine, round_):
    reqs = [(event(external_call_id="c", sequence=7), f"key-{i}") for i in range(N)]
    responses = fire(app, reqs)
    assert codes(responses) == {201: 1, 409: N - 1}
    assert {r.json()["error"]["code"] for r in responses if r.status_code == 409} == {"sequence_conflict"}
    assert rows(db_engine, "conversation_events") == 1


@pytest.mark.parametrize("round_", range(ROUNDS))
def test_same_key_different_events_exactly_one_wins(app, db_engine, round_):
    reqs = [(event(external_call_id="c", sequence=100 + i), "shared-key") for i in range(N)]
    responses = fire(app, reqs)
    assert codes(responses) == {201: 1, 409: N - 1}
    assert {r.json()["error"]["code"] for r in responses if r.status_code == 409} == {"idempotency_conflict"}
    assert rows(db_engine, "conversation_events") == 1


def test_same_event_id_different_payloads_exactly_one_wins(app, db_engine):
    reqs = []
    for i in range(N):
        body = event(external_call_id="c", event_id="same-event", sequence=1)
        body["payload"] = {"text": f"variant {i}"}
        reqs.append((body, f"key-{i}"))
    responses = fire(app, reqs)
    assert codes(responses) == {201: 1, 409: N - 1}
    assert rows(db_engine, "conversation_events") == 1


def test_many_distinct_events_on_a_new_call_all_succeed_with_one_call_row(app, db_engine):
    reqs = [(event(external_call_id="busy"), f"k-{i}") for i in range(N)]
    responses = fire(app, reqs)
    assert codes(responses) == {201: N}  # no deadlocks, no spurious conflicts
    assert rows(db_engine, "conversation_events") == N
    assert rows(db_engine, "calls") == 1


def test_concurrent_lifecycle_events_do_not_lose_updates(app, db_engine):
    reqs = [
        (event(external_call_id="life", event_type="call_started", occurred_at="2026-12-05T09:00:00Z"), "k0"),
        (event(external_call_id="life", event_type="call_ended", occurred_at="2026-12-05T09:10:00Z"), "k1"),
    ] + [(event(external_call_id="life", event_type="utterance"), f"u{i}") for i in range(8)]
    responses = fire(app, reqs)
    assert codes(responses) == {201: len(reqs)}
    with db_engine.connect() as conn:
        status, started, ended = conn.execute(text("SELECT status, started_at, ended_at FROM calls")).one()
    assert status == "completed"
    assert started is not None and ended is not None and ended >= started
