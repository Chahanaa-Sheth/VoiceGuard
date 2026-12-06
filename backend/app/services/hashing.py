"""Canonical hashing of events.

The payload hash lets the service tell a harmless retry (same content) from a
reuse of an identity for different content. It covers every client-controlled
field of the event itself. It deliberately excludes the idempotency key (which
identifies the delivery, not the event) and the call attributes.
"""

import hashlib
import json
from datetime import UTC
from typing import Any

from app.schemas.events import EventIn


def canonical_json(value: Any) -> bytes:
    """Deterministic JSON: sorted keys, no whitespace, UTF-8, no NaN/Infinity."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def payload_size_bytes(event: EventIn) -> int:
    return len(canonical_json(event.payload))


def event_hash(event: EventIn) -> str:
    material = {
        "event_id": event.event_id,
        "event_type": event.event_type.value,
        "sequence": event.sequence,
        "speaker": event.speaker.value if event.speaker else None,
        # Normalized to UTC so the same instant in two offsets hashes equally.
        "occurred_at": event.occurred_at.astimezone(UTC).isoformat(),
        "payload": event.payload,
    }
    return hashlib.sha256(canonical_json(material)).hexdigest()
