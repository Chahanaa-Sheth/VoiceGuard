from datetime import datetime, timedelta, timezone

import pytest

from app.schemas.events import EventIn
from app.services.hashing import canonical_json, event_hash, payload_size_bytes


def make(**overrides) -> EventIn:
    data = {
        "source": "s", "external_call_id": "c", "agent_id": "a", "event_id": "e1",
        "sequence": 0, "event_type": "utterance", "speaker": "agent",
        "occurred_at": "2026-12-05T09:30:00Z", "payload": {"text": "hi", "n": 1},
    }
    data.update(overrides)
    return EventIn(**data)


def test_hash_is_deterministic_and_key_order_independent():
    a = make(payload={"a": 1, "b": {"x": 1, "y": 2}})
    b = make(payload={"b": {"y": 2, "x": 1}, "a": 1})
    assert event_hash(a) == event_hash(b)
    assert len(event_hash(a)) == 64


def test_same_instant_in_different_offsets_hashes_equally():
    utc = make(occurred_at="2026-12-05T09:30:00Z")
    ist = make(occurred_at="2026-12-05T15:00:00+05:30")
    assert event_hash(utc) == event_hash(ist)


@pytest.mark.parametrize(
    "change",
    [
        {"event_id": "e2"}, {"sequence": 1}, {"event_type": "tool_call"},
        {"speaker": "customer"}, {"speaker": None},
        {"occurred_at": "2026-12-05T09:30:01Z"}, {"payload": {"text": "hi", "n": 2}},
        {"payload": {}},
    ],
)
def test_any_content_change_changes_hash(change):
    assert event_hash(make()) != event_hash(make(**change))


def test_hash_ignores_call_attributes():
    assert event_hash(make()) == event_hash(make(source="other", agent_id="z"))


def test_canonical_json_is_compact_sorted_utf8():
    assert canonical_json({"b": 1, "a": "é"}) == '{"a":"é","b":1}'.encode()


def test_payload_size_counts_bytes():
    assert payload_size_bytes(make(payload={"t": "é"})) == len('{"t":"é"}'.encode())
