import pytest
from pydantic import ValidationError

from app.schemas.events import EventIn

BASE = {
    "source": "s", "external_call_id": "c", "agent_id": "a", "event_id": "e1",
    "sequence": 0, "event_type": "utterance", "speaker": "agent",
    "occurred_at": "2026-12-05T09:30:00Z", "payload": {"text": "hi"},
}


def build(**overrides):
    return EventIn(**{**BASE, **overrides})


def test_valid_event():
    e = build()
    assert e.occurred_at.utcoffset() is not None


def test_speaker_and_payload_optional():
    data = {k: v for k, v in BASE.items() if k not in ("speaker", "payload")}
    e = EventIn(**data)
    assert e.speaker is None and e.payload == {}


@pytest.mark.parametrize(
    "overrides",
    [
        {"sequence": -1},
        {"sequence": 2_147_483_648},
        {"event_type": "bogus"},
        {"speaker": "robot"},
        {"occurred_at": "2026-12-05T09:30:00"},  # naive
        {"event_id": ""},
        {"event_id": "x" * 257},
        {"event_id": "a\x00b"},
        {"source": "a\x00"},
        {"payload": {"k": "a\x00b"}},
        {"payload": {"a\x00": 1}},
        {"payload": {"n": float("nan")}},
        {"payload": {"n": float("inf")}},
        {"payload": "not-an-object"},
        {"unknown_field": 1},
    ],
)
def test_invalid_events_rejected(overrides):
    with pytest.raises(ValidationError):
        build(**overrides)


def test_nesting_depth_limit():
    deep: dict = {}
    cur = deep
    for _ in range(40):
        cur["k"] = {}
        cur = cur["k"]
    with pytest.raises(ValidationError):
        build(payload=deep)


def test_nesting_at_limit_is_allowed():
    deep: dict = {}
    cur = deep
    for _ in range(30):
        cur["k"] = {}
        cur = cur["k"]
    build(payload=deep)
