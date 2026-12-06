"""Exhaustive truth table for collision classification (no database)."""

import uuid
from datetime import datetime, timezone

import pytest

from app.errors import ApiError
from app.services.idempotency import StoredEvent, classify_collision

NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)
CALL = uuid.uuid4()


def stored(event_id, key, seq, h="H"):
    return StoredEvent(uuid.uuid4(), CALL, event_id, seq, key, h, NOW, NOW)


def classify(existing, *, event_id="E1", key="K1", seq=1, h="H"):
    return classify_collision(
        event_id=event_id, idempotency_key=key, sequence=seq, payload_hash=h, existing=existing
    )


def code_of(existing, **kw):
    with pytest.raises(ApiError) as exc:
        classify(existing, **kw)
    assert exc.value.status_code == 409
    return exc.value.code


def test_same_event_same_payload_same_key_is_duplicate():
    row = stored("E1", "K1", 1)
    assert classify([row]) is row


def test_same_event_same_payload_different_unused_key_is_duplicate():
    row = stored("E1", "OLD-KEY", 1)
    assert classify([row], key="NEW-KEY") is row


def test_same_event_different_payload_is_idempotency_conflict():
    assert code_of([stored("E1", "K1", 1, h="OTHER")]) == "idempotency_conflict"


def test_same_event_different_payload_different_key_is_idempotency_conflict():
    assert code_of([stored("E1", "OLD", 1, h="OTHER")], key="NEW") == "idempotency_conflict"


def test_different_event_same_key_is_idempotency_conflict():
    assert code_of([stored("E-OTHER", "K1", 5)]) == "idempotency_conflict"


def test_different_event_same_sequence_is_sequence_conflict():
    assert code_of([stored("E-OTHER", "K-OTHER", 1)]) == "sequence_conflict"


def test_partial_identity_collision_event_matches_one_row_key_another():
    # event_id identifies row A (identical payload), key identifies row B.
    a = stored("E1", "KA", 1)
    b = stored("E2", "K1", 2)
    assert code_of([a, b]) == "idempotency_conflict"


def test_key_collision_takes_precedence_over_sequence_collision():
    assert code_of([stored("E2", "K1", 9), stored("E3", "KX", 1)]) == "idempotency_conflict"


def test_event_row_plus_other_row_on_sequence_is_sequence_conflict():
    a = stored("E1", "K1", 1)
    c = stored("E3", "KX", 1)  # defensive: should be impossible via the unique index
    assert code_of([a, c]) == "sequence_conflict"


def test_no_collision_found_is_lookup_error():
    with pytest.raises(LookupError):
        classify([])
