"""The database itself must reject bad data, independent of application code."""

import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

H = "a" * 64


@pytest.fixture
def call_id(db_engine):
    with db_engine.begin() as conn:
        return conn.execute(
            text("INSERT INTO calls (source, external_call_id, agent_id) VALUES ('s','c','a') RETURNING id")
        ).scalar_one()


def add_event(conn, call_id, **o):
    p = {
        "call_id": call_id, "event_id": "e1", "sequence": 0, "event_type": "utterance",
        "speaker": "agent", "payload": json.dumps({}), "hash": H, "key": "k1", **o,
    }
    conn.execute(
        text(
            "INSERT INTO conversation_events (call_id,event_id,sequence,event_type,speaker,"
            "occurred_at,payload,payload_hash,idempotency_key) VALUES "
            "(:call_id,:event_id,:sequence,:event_type,:speaker,now(),CAST(:payload AS jsonb),:hash,:key)"
        ),
        p,
    )


def constraint_of(exc: IntegrityError) -> str:
    return exc.value.orig.diag.constraint_name


@pytest.mark.parametrize(
    "override,constraint",
    [
        ({"sequence": -1}, "ck_conversation_events_sequence_non_negative"),
        ({"event_type": "bogus"}, "ck_conversation_events_event_type_valid"),
        ({"speaker": "robot"}, "ck_conversation_events_speaker_valid"),
        ({"payload": json.dumps([1])}, "ck_conversation_events_payload_is_object"),
        ({"hash": "short"}, "ck_conversation_events_payload_hash_length"),
    ],
)
def test_event_check_constraints(db_engine, call_id, override, constraint):
    with pytest.raises(IntegrityError) as exc:
        with db_engine.begin() as conn:
            add_event(conn, call_id, **override)
    assert constraint_of(exc) == constraint


@pytest.mark.parametrize(
    "second,constraint",
    [
        ({"event_id": "e1", "sequence": 1, "key": "k2"}, "uq_conversation_events_call_id_event_id"),
        ({"event_id": "e2", "sequence": 0, "key": "k2"}, "uq_conversation_events_call_id_sequence"),
        ({"event_id": "e2", "sequence": 1, "key": "k1"}, "uq_conversation_events_call_id_idempotency_key"),
    ],
)
def test_event_unique_constraints(db_engine, call_id, second, constraint):
    with db_engine.begin() as conn:
        add_event(conn, call_id)
    with pytest.raises(IntegrityError) as exc:
        with db_engine.begin() as conn:
            add_event(conn, call_id, **second)
    assert constraint_of(exc) == constraint


def test_same_identifiers_allowed_in_different_calls(db_engine, call_id):
    with db_engine.begin() as conn:
        other = conn.execute(
            text("INSERT INTO calls (source, external_call_id, agent_id) VALUES ('s','c2','a') RETURNING id")
        ).scalar_one()
        add_event(conn, call_id)
        add_event(conn, other)


def test_event_requires_existing_call(db_engine):
    with pytest.raises(IntegrityError) as exc:
        with db_engine.begin() as conn:
            add_event(conn, uuid.uuid4())
    assert constraint_of(exc) == "fk_conversation_events_call_id_calls"


def test_call_unique_source_external_id(db_engine, call_id):
    with pytest.raises(IntegrityError) as exc:
        with db_engine.begin() as conn:
            conn.execute(text("INSERT INTO calls (source, external_call_id, agent_id) VALUES ('s','c','x')"))
    assert constraint_of(exc) == "uq_calls_source_external_call_id"


@pytest.mark.parametrize(
    "sql,constraint",
    [
        ("UPDATE calls SET status='bogus'", "ck_calls_status_valid"),
        ("UPDATE calls SET started_at='2026-01-02', ended_at='2026-01-01', status='completed'",
         "ck_calls_ended_after_started"),
        ("UPDATE calls SET status='completed'", "ck_calls_terminal_status_has_end"),
        ("UPDATE calls SET ended_at=now()", "ck_calls_terminal_status_has_end"),
    ],
)
def test_call_check_constraints(db_engine, call_id, sql, constraint):
    with pytest.raises(IntegrityError) as exc:
        with db_engine.begin() as conn:
            conn.execute(text(sql))
    assert constraint_of(exc) == constraint


def test_call_defaults(db_engine, call_id):
    with db_engine.connect() as conn:
        row = conn.execute(text("SELECT status, started_at, ended_at FROM calls")).one()
    assert row == ("in_progress", None, None)


def test_events_are_append_only(db_engine, call_id):
    with db_engine.begin() as conn:
        add_event(conn, call_id)
    for sql in ("UPDATE conversation_events SET payload_hash = repeat('b', 64)",
                "DELETE FROM conversation_events"):
        with pytest.raises(DBAPIError) as exc:
            with db_engine.begin() as conn:
                conn.execute(text(sql))
        assert "append-only" in str(exc.value.orig)
    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT payload_hash FROM conversation_events")).scalar() == H


def test_cannot_delete_call_with_events(db_engine, call_id):
    with db_engine.begin() as conn:
        add_event(conn, call_id)
    with pytest.raises(IntegrityError):
        with db_engine.begin() as conn:
            conn.execute(text("DELETE FROM calls"))


# ---- database-level lifecycle guard (migration 0002) ----

@pytest.fixture
def completed_call(db_engine):
    with db_engine.begin() as conn:
        return conn.execute(
            text(
                "INSERT INTO calls (source, external_call_id, agent_id, started_at, ended_at, status) "
                "VALUES ('s','done','a','2026-01-01','2026-01-02','completed') RETURNING id"
            )
        ).scalar_one()


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE calls SET status = 'in_progress', ended_at = NULL",   # revert a terminal call
        "UPDATE calls SET status = 'in_progress'",
        "UPDATE calls SET status = 'failed'",                         # completed -> failed
        "UPDATE calls SET ended_at = '2026-01-03'",
        "UPDATE calls SET started_at = '2025-12-31'",
    ],
)
def test_terminal_call_state_is_immutable_in_the_database(db_engine, completed_call, sql):
    with pytest.raises(DBAPIError) as exc:
        with db_engine.begin() as conn:
            conn.execute(text(sql))
    assert "immutable" in str(exc.value.orig) or "ck_calls" in str(exc.value.orig)
    with db_engine.connect() as conn:
        row = conn.execute(text("SELECT status, ended_at IS NOT NULL FROM calls")).one()
    assert tuple(row) == ("completed", True)


def test_open_call_may_progress_to_terminal(db_engine):
    with db_engine.begin() as conn:
        conn.execute(text("INSERT INTO calls (source, external_call_id, agent_id) VALUES ('s','o','a')"))
        conn.execute(text("UPDATE calls SET status='failed', ended_at=now()"))
        assert conn.execute(text("SELECT status FROM calls")).scalar() == "failed"
