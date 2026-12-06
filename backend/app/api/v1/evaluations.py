"""Evaluate a call against the deterministic policies; read findings."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.schemas.evaluation import EvaluateResponse, EvaluationOut, FindingOut, FindingsResponse, Summary
from app.security import ApiKeyAuth
from app.services.evaluation import call_findings, evaluate_call, summarize

router = APIRouter(tags=["evaluations"], dependencies=[ApiKeyAuth])


def _finding(f, current_ids) -> FindingOut:
    return FindingOut(
        id=f.id, evaluation_id=f.evaluation_id, policy_id=f.policy_id, policy_version=f.policy_version,
        severity=f.severity, outcome=f.outcome, summary=f.summary,
        evidence_event_ids=list(f.evidence_event_ids), created_at=f.created_at,
        current=f.id in current_ids,
    )


@router.post(
    "/calls/{call_id}/evaluate",
    response_model=EvaluateResponse,
    status_code=201,
    responses={200: {"description": "Identical input was already evaluated; existing result returned"}},
)
def evaluate(
    call_id: uuid.UUID, request: Request, response: Response,
    session: Annotated[Session, Depends(get_session)],
) -> EvaluateResponse:
    result = evaluate_call(session, call_id, request.app.state.policy_config)
    if result.reused:
        response.status_code = 200
    # Summary spans every stored finding for the call, not just this run's.
    _, all_findings, _ = call_findings(session, call_id)
    current = {f.id for f in result.findings}
    ev = result.evaluation
    return EvaluateResponse(
        evaluation=EvaluationOut(
            id=ev.id, call_id=ev.call_id, policy_version=ev.policy_version, call_status=ev.call_status,
            event_count=ev.event_count, last_sequence=ev.last_sequence, evaluated_at=ev.evaluated_at,
            reused=result.reused,
        ),
        summary=Summary(**summarize(all_findings)),
        findings=[_finding(f, current) for f in result.findings],
    )


@router.get("/calls/{call_id}/findings", response_model=FindingsResponse)
def get_findings(call_id: uuid.UUID, session: Annotated[Session, Depends(get_session)]) -> FindingsResponse:
    latest, findings, current = call_findings(session, call_id)
    return FindingsResponse(
        call_id=call_id,
        latest_evaluation_id=latest.id if latest else None,
        summary=Summary(**summarize(findings)),
        findings=[_finding(f, current) for f in findings],
    )
