"""POST /api/v1/events"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.errors import ApiError
from app.schemas.events import EventAccepted, EventIn
from app.security import ApiKeyAuth
from app.services.hashing import event_hash, payload_size_bytes
from app.services.ingestion import ingest_event

router = APIRouter(tags=["events"], dependencies=[ApiKeyAuth])

@router.post(
    "/events",
    response_model=EventAccepted,
    status_code=201,
    responses={
        200: {"description": "Exact retry of an already stored event"},
        409: {"description": "idempotency_conflict or sequence_conflict"},
    },
)
def post_event(
    body: EventIn,
    request: Request,
    response: Response,
    session: Annotated[Session, Depends(get_session)],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=128)
    ],
) -> EventAccepted:
    max_bytes = request.app.state.settings.max_payload_bytes
    if payload_size_bytes(body) > max_bytes:
        raise ApiError(
            413, "payload_too_large", f"payload exceeds {max_bytes} bytes"
        )
    result = ingest_event(session, body, idempotency_key, event_hash(body))
    if result.duplicate:
        response.status_code = 200
    stored = result.event
    return EventAccepted(
        id=stored.id,
        call_id=stored.call_id,
        event_id=stored.event_id,
        sequence=stored.sequence,
        occurred_at=stored.occurred_at,
        received_at=stored.received_at,
        duplicate=result.duplicate,
    )
