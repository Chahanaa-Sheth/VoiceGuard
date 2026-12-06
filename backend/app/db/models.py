"""ORM models for calls and their append-only conversation events."""

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    ForeignKey,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TIMESTAMP, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class CallStatus(str, enum.Enum):
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"


class EventType(str, enum.Enum):
    CALL_STARTED = "call_started"
    UTTERANCE = "utterance"
    TOOL_CALL = "tool_call"
    CALL_ENDED = "call_ended"
    CALL_FAILED = "call_failed"


class Speaker(str, enum.Enum):
    AGENT = "agent"
    CUSTOMER = "customer"
    SYSTEM = "system"


def _in_list(column: str, enum_cls: type[enum.Enum]) -> str:
    values = ", ".join(f"'{member.value}'" for member in enum_cls)
    return f"{column} IN ({values})"


class Call(Base):
    __tablename__ = "calls"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    source: Mapped[str] = mapped_column(Text)
    external_call_id: Mapped[str] = mapped_column(Text)
    agent_id: Mapped[str] = mapped_column(Text)
    # NULL until a call_started event arrives. A start time is never invented.
    started_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    status: Mapped[str] = mapped_column(
        Text, server_default=CallStatus.IN_PROGRESS.value
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=text("now()")
    )

    __table_args__ = (
        UniqueConstraint("source", "external_call_id", name="source_external_call_id"),
        CheckConstraint(_in_list("status", CallStatus), name="status_valid"),
        CheckConstraint(
            "started_at IS NULL OR ended_at IS NULL OR ended_at >= started_at",
            name="ended_after_started",
        ),
        # A terminal status and an end time go together.
        CheckConstraint(
            "(status = 'in_progress') = (ended_at IS NULL)",
            name="terminal_status_has_end",
        ),
    )


class ConversationEvent(Base):
    __tablename__ = "conversation_events"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    call_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("calls.id", ondelete="RESTRICT")
    )
    # Producer-assigned logical identity of the event, unique within a call.
    event_id: Mapped[str] = mapped_column(Text)
    sequence: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[str] = mapped_column(Text)
    speaker: Mapped[str | None] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    received_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=text("now()")
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    payload_hash: Mapped[str] = mapped_column(CHAR(64))
    # Identity of the delivery request (retry), unique within a call.
    idempotency_key: Mapped[str] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("call_id", "event_id", name="call_id_event_id"),
        UniqueConstraint("call_id", "sequence", name="call_id_sequence"),
        UniqueConstraint("call_id", "idempotency_key", name="call_id_idempotency_key"),
        CheckConstraint("sequence >= 0", name="sequence_non_negative"),
        CheckConstraint(_in_list("event_type", EventType), name="event_type_valid"),
        CheckConstraint(
            "speaker IS NULL OR " + _in_list("speaker", Speaker), name="speaker_valid"
        ),
        CheckConstraint("jsonb_typeof(payload) = 'object'", name="payload_is_object"),
        CheckConstraint("char_length(payload_hash) = 64", name="payload_hash_length"),
    )


class Evaluation(Base):
    """One evaluation run: an immutable record of exactly what was evaluated."""

    __tablename__ = "evaluations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    call_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("calls.id", ondelete="RESTRICT"))
    # Hash of (policy version + config digest + call status + ordered event ids/hashes).
    input_hash: Mapped[str] = mapped_column(CHAR(64))
    policy_version: Mapped[str] = mapped_column(Text)
    call_status: Mapped[str] = mapped_column(Text)
    event_count: Mapped[int] = mapped_column(Integer)
    last_sequence: Mapped[int | None] = mapped_column(Integer)
    evaluated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=text("now()")
    )

    __table_args__ = (
        UniqueConstraint("call_id", "input_hash", name="call_id_input_hash"),
        CheckConstraint("event_count >= 0", name="event_count_non_negative"),
    )


class Finding(Base):
    """An immutable finding. Never updated or deleted (database-enforced)."""

    __tablename__ = "findings"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    call_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("calls.id", ondelete="RESTRICT"))
    # The evaluation that FIRST produced this finding.
    evaluation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("evaluations.id", ondelete="RESTRICT")
    )
    policy_id: Mapped[str] = mapped_column(Text)
    policy_version: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    # Producer-assigned event_id values (not content) that support the finding.
    evidence_event_ids: Mapped[list[str]] = mapped_column(ARRAY(Text))
    fingerprint: Mapped[str] = mapped_column(CHAR(64))
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=text("now()")
    )

    __table_args__ = (
        UniqueConstraint("call_id", "fingerprint", name="call_id_fingerprint"),
        CheckConstraint(
            "severity IN ('info', 'low', 'medium', 'high', 'critical')", name="severity_valid"
        ),
        CheckConstraint(
            "outcome IN ('violation', 'compliant', 'signal', 'needs_review', 'pending')",
            name="outcome_valid",
        ),
    )


class EvaluationFinding(Base):
    """Which findings an evaluation reported (re-reported findings are linked, not copied)."""

    __tablename__ = "evaluation_findings"

    evaluation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("evaluations.id", ondelete="RESTRICT"), primary_key=True
    )
    finding_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("findings.id", ondelete="RESTRICT"), primary_key=True
    )
