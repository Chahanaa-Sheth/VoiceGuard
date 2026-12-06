"""Response models for evaluation endpoints."""

import uuid
from datetime import datetime

from pydantic import BaseModel

from app.policy.types import Outcome, Severity


class FindingOut(BaseModel):
    id: uuid.UUID
    evaluation_id: uuid.UUID
    policy_id: str
    policy_version: str
    severity: Severity
    outcome: Outcome
    summary: str
    evidence_event_ids: list[str]
    created_at: datetime
    # True if the most recent evaluation reported this finding.
    current: bool


class EvaluationOut(BaseModel):
    id: uuid.UUID
    call_id: uuid.UUID
    policy_version: str
    call_status: str
    event_count: int
    last_sequence: int | None
    evaluated_at: datetime
    # True if an identical evaluation already existed and was returned as is.
    reused: bool


class Summary(BaseModel):
    """Computed over ALL stored findings, so a later 'compliant' can never mask a violation."""

    violation_count: int
    highest_violation_severity: Severity | None
    has_critical_violation: bool


class EvaluateResponse(BaseModel):
    evaluation: EvaluationOut
    summary: Summary
    findings: list[FindingOut]


class FindingsResponse(BaseModel):
    call_id: uuid.UUID
    latest_evaluation_id: uuid.UUID | None
    summary: Summary
    findings: list[FindingOut]
