"""Classification of unique-constraint collisions (pure, database-free).

A conversation event has three independent identities within a call:
``event_id`` (logical), ``idempotency_key`` (delivery) and ``sequence``
(position). When an insert collides, ALL of them are examined together. A
request is a harmless retry only if every identity that matched points at the
same stored row AND the content hash is identical. Any partial collision is a
conflict.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from app.errors import ApiError


@dataclass(frozen=True)
class StoredEvent:
    id: uuid.UUID
    call_id: uuid.UUID
    event_id: str
    sequence: int
    idempotency_key: str
    payload_hash: str
    occurred_at: datetime
    received_at: datetime


def _conflict(code: str, message: str) -> ApiError:
    return ApiError(409, code, message)


def classify_collision(
    *,
    event_id: str,
    idempotency_key: str,
    sequence: int,
    payload_hash: str,
    existing: Sequence[StoredEvent],
) -> StoredEvent:
    """Return the stored event if the request is an exact retry; else raise 409."""
    by_event = [e for e in existing if e.event_id == event_id]
    by_key = [e for e in existing if e.idempotency_key == idempotency_key]
    by_seq = [e for e in existing if e.sequence == sequence]

    if by_event:
        match = by_event[0]
        if match.payload_hash != payload_hash:
            raise _conflict(
                "idempotency_conflict",
                "event_id was already used with different content",
            )
        # Every row matched by the other identities must be this same row.
        if any(e.id != match.id for e in by_key):
            raise _conflict(
                "idempotency_conflict",
                "Idempotency-Key was already used for a different event",
            )
        if any(e.id != match.id for e in by_seq):
            raise _conflict(
                "sequence_conflict", "sequence is already used by a different event"
            )
        return match

    if by_key:
        raise _conflict(
            "idempotency_conflict",
            "Idempotency-Key was already used for a different event",
        )
    if by_seq:
        raise _conflict(
            "sequence_conflict", "sequence is already used by a different event"
        )
    # Nothing matched: the caller must treat this as an unexpected state.
    raise LookupError("no colliding row found")
