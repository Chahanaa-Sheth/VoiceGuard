"""Request and response models for event ingestion and reads."""

import math
import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db.models import CallStatus, EventType, Speaker

MAX_PAYLOAD_DEPTH = 32
_Id = Annotated[str, Field(min_length=1, max_length=256)]


def validate_json_value(value: Any) -> None:
    """Reject values PostgreSQL jsonb or canonical hashing cannot represent.

    Iterative (not recursive) so hostile nesting cannot exhaust the stack.
    Rejects NUL characters (jsonb refuses them), NaN/Infinity (not valid JSON),
    and nesting deeper than MAX_PAYLOAD_DEPTH.
    """
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if depth > MAX_PAYLOAD_DEPTH:
            raise ValueError(f"payload nesting exceeds {MAX_PAYLOAD_DEPTH} levels")
        if isinstance(item, dict):
            for key, child in item.items():
                if "\x00" in key:
                    raise ValueError("payload keys must not contain NUL characters")
                stack.append((child, depth + 1))
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
        elif isinstance(item, str):
            if "\x00" in item:
                raise ValueError("payload strings must not contain NUL characters")
        elif isinstance(item, float) and not math.isfinite(item):
            raise ValueError("payload numbers must be finite")


class EventIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: _Id
    external_call_id: _Id
    agent_id: _Id
    event_id: _Id
    sequence: int = Field(ge=0, le=2_147_483_647)
    event_type: EventType
    speaker: Speaker | None = None
    occurred_at: datetime
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("source", "external_call_id", "agent_id", "event_id")
    @classmethod
    def _no_nul(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("must not contain NUL characters")
        return value

    @field_validator("occurred_at")
    @classmethod
    def _timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("must include a timezone offset")
        return value

    @field_validator("payload")
    @classmethod
    def _payload_representable(cls, value: dict[str, Any]) -> dict[str, Any]:
        validate_json_value(value)
        return value


class EventAccepted(BaseModel):
    id: uuid.UUID
    call_id: uuid.UUID
    event_id: str
    sequence: int
    occurred_at: datetime
    received_at: datetime
    duplicate: bool


class EventOut(BaseModel):
    id: uuid.UUID
    event_id: str
    sequence: int
    event_type: EventType
    speaker: Speaker | None
    occurred_at: datetime
    received_at: datetime
    payload: dict[str, Any]


class EventList(BaseModel):
    call_id: uuid.UUID
    events: list[EventOut]


class CallOut(BaseModel):
    id: uuid.UUID
    source: str
    external_call_id: str
    agent_id: str
    status: CallStatus
    started_at: datetime | None
    ended_at: datetime | None
    created_at: datetime
    updated_at: datetime
