"""Read endpoints used to inspect ingested data."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Call, ConversationEvent
from app.db.session import get_session
from app.errors import ApiError
from app.schemas.events import CallOut, EventList, EventOut
from app.security import ApiKeyAuth

router = APIRouter(tags=["calls"], dependencies=[ApiKeyAuth])


def _get_call(session: Session, call_id: uuid.UUID) -> Call:
    call = session.get(Call, call_id)
    if call is None:
        raise ApiError(404, "call_not_found", "Call not found")
    return call


@router.get("/calls/{call_id}", response_model=CallOut)
def get_call(
    call_id: uuid.UUID, session: Annotated[Session, Depends(get_session)]
) -> Call:
    return _get_call(session, call_id)


@router.get("/calls/{call_id}/events", response_model=EventList)
def list_events(
    call_id: uuid.UUID,
    session: Annotated[Session, Depends(get_session)],
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    after_sequence: Annotated[int, Query(ge=-1)] = -1,
) -> EventList:
    _get_call(session, call_id)
    rows = session.scalars(
        select(ConversationEvent)
        .where(
            ConversationEvent.call_id == call_id,
            ConversationEvent.sequence > after_sequence,
        )
        .order_by(ConversationEvent.sequence)
        .limit(limit)
    ).all()
    return EventList(
        call_id=call_id, events=[EventOut.model_validate(r, from_attributes=True) for r in rows]
    )
