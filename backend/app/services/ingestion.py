"""Event ingestion: one atomic transaction per request.

Concurrency model. No check-then-insert anywhere:
  * the call is created with ``INSERT .. ON CONFLICT DO NOTHING`` on
    UNIQUE(source, external_call_id);
  * the event is created with ``INSERT .. ON CONFLICT DO NOTHING``, which covers
    all three per-call unique constraints atomically. PostgreSQL makes a
    concurrent inserter of the same key wait for the first transaction to end,
    so exactly one insert wins;
  * only AFTER a conflict is reported do we SELECT, purely to classify it.
"""

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Call, CallStatus, ConversationEvent, EventType
from app.errors import ApiError
from app.schemas.events import EventIn
from app.services.hashing import event_hash
from app.services.idempotency import StoredEvent, classify_collision

logger = logging.getLogger("voiceguard.ingestion")

_TIMELINE_CONSTRAINT = "ck_calls_ended_after_started"


@dataclass(frozen=True)
class IngestResult:
    event: StoredEvent
    duplicate: bool


def _upsert_call(session: Session, event: EventIn) -> uuid.UUID:
    # started_at is intentionally absent: it is only ever set by call_started.
    session.execute(
        pg_insert(Call)
        .values(
            source=event.source,
            external_call_id=event.external_call_id,
            agent_id=event.agent_id,
        )
        .on_conflict_do_nothing(index_elements=["source", "external_call_id"])
    )
    # Visible under READ COMMITTED even if a concurrent transaction created it:
    # ON CONFLICT waits for that transaction to finish first.
    return session.execute(
        select(Call.id).where(
            Call.source == event.source,
            Call.external_call_id == event.external_call_id,
        )
    ).scalar_one()


def _to_stored(row: Any) -> StoredEvent:
    return StoredEvent(
        id=row.id,
        call_id=row.call_id,
        event_id=row.event_id,
        sequence=row.sequence,
        idempotency_key=row.idempotency_key,
        payload_hash=row.payload_hash,
        occurred_at=row.occurred_at,
        received_at=row.received_at,
    )


def _insert_event(
    session: Session,
    call_id: uuid.UUID,
    event: EventIn,
    idempotency_key: str,
    payload_hash: str,
) -> StoredEvent | None:
    """Insert the event. Returns None if ANY unique constraint collided."""
    row = session.execute(
        pg_insert(ConversationEvent)
        .values(
            call_id=call_id,
            event_id=event.event_id,
            sequence=event.sequence,
            event_type=event.event_type.value,
            speaker=event.speaker.value if event.speaker else None,
            occurred_at=event.occurred_at,
            payload=event.payload,
            payload_hash=payload_hash,
            idempotency_key=idempotency_key,
        )
        .on_conflict_do_nothing()
        .returning(*ConversationEvent.__table__.c)
    ).one_or_none()
    return _to_stored(row) if row is not None else None


def _find_collisions(
    session: Session, call_id: uuid.UUID, event: EventIn, idempotency_key: str
) -> list[StoredEvent]:
    rows = session.execute(
        select(ConversationEvent).where(
            ConversationEvent.call_id == call_id,
            or_(
                ConversationEvent.event_id == event.event_id,
                ConversationEvent.idempotency_key == idempotency_key,
                ConversationEvent.sequence == event.sequence,
            ),
        )
    ).scalars()
    return [_to_stored(r) for r in rows]


def _apply_lifecycle(session: Session, call_id: uuid.UUID, event: EventIn) -> None:
    """Update call state from a newly stored event, in one atomic UPDATE.

    Rules:
      * call_started sets started_at only if it is still NULL.
      * call_ended / call_failed move in_progress -> completed / failed and set
        ended_at. Terminal statuses are sticky: nothing reverts them and the
        first terminal event wins.
      * every other event (late utterances etc.) leaves the call unchanged.
    """
    # Each UPDATE is conditional, so a late or repeated event that changes nothing
    # also writes nothing (updated_at only moves when state actually changes).
    # READ COMMITTED re-evaluates the WHERE clause against the latest row version
    # after waiting for any concurrent writer, so concurrent events are safe.
    if event.event_type is EventType.CALL_STARTED:
        statement = (
            update(Call)
            .where(Call.id == call_id, Call.started_at.is_(None))
            .values(started_at=event.occurred_at, updated_at=func.now())
        )
    elif event.event_type in (EventType.CALL_ENDED, EventType.CALL_FAILED):
        terminal = (
            CallStatus.COMPLETED
            if event.event_type is EventType.CALL_ENDED
            else CallStatus.FAILED
        )
        statement = (
            update(Call)
            .where(Call.id == call_id, Call.status == CallStatus.IN_PROGRESS.value)
            .values(status=terminal.value, ended_at=event.occurred_at, updated_at=func.now())
        )
    else:
        return
    session.execute(statement)


def ingest_event(
    session: Session, event: EventIn, idempotency_key: str, payload_hash: str | None = None
) -> IngestResult:
    """Store an event atomically. Commits on success, rolls back on any error."""
    payload_hash = payload_hash or event_hash(event)
    try:
        with session.begin():
            call_id = _upsert_call(session, event)
            stored = _insert_event(session, call_id, event, idempotency_key, payload_hash)
            if stored is not None:
                _apply_lifecycle(session, call_id, event)
                result = IngestResult(stored, duplicate=False)
            else:
                existing = _find_collisions(session, call_id, event, idempotency_key)
                try:
                    match = classify_collision(
                        event_id=event.event_id,
                        idempotency_key=idempotency_key,
                        sequence=event.sequence,
                        payload_hash=payload_hash,
                        existing=existing,
                    )
                except LookupError:
                    raise ApiError(
                        503,
                        "ingestion_retry",
                        "Concurrent change detected, retry the request",
                        headers={"Retry-After": "1"},
                    ) from None
                result = IngestResult(match, duplicate=True)
    except IntegrityError as exc:
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if constraint == _TIMELINE_CONSTRAINT:
            raise ApiError(
                422,
                "inconsistent_call_timeline",
                "Event would make the call end before it started",
            ) from None
        raise
    logger.info(
        "event ingested call_id=%s event_id=%s duplicate=%s",
        result.event.call_id,
        result.event.event_id,
        result.duplicate,
    )
    return result
