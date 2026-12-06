"""Run the policy engine for a call and persist the result as audit records.

Persistence rules:
  * An evaluation is keyed by (call, input_hash). Re-evaluating identical input
    returns the existing evaluation; nothing new is written.
  * A finding is keyed by (call, fingerprint). A finding already stored is never
    rewritten, so its severity can never be lowered or its evidence replaced;
    later evaluations simply link to it.
  * Findings, evaluations and their links are append-only in the database.
"""

import hashlib
import json
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.db.models import Call, ConversationEvent, Evaluation, EvaluationFinding, Finding
from app.errors import ApiError
from app.policy.config import PolicyConfig
from app.policy.engine import evaluate_events
from app.policy.types import EventView, Outcome, Severity

MAX_EVENTS_PER_EVALUATION = 10_000


@dataclass(frozen=True)
class EvaluationResult:
    evaluation: Evaluation
    findings: list[Finding]  # reported by this evaluation
    reused: bool


def _views(rows) -> list[EventView]:
    return [
        EventView(
            event_id=r.event_id, sequence=r.sequence, event_type=r.event_type,
            speaker=r.speaker, occurred_at=r.occurred_at,
            text=r.payload.get("text") if isinstance(r.payload.get("text"), str) else None,
        )
        for r in rows
    ]


def _input_hash(config: PolicyConfig, status: str, rows) -> str:
    material = {
        "policy_version": config.policy_version,
        "status": status,
        # Ordered by sequence: arrival order cannot change the hash.
        "events": [[r.event_id, r.sequence, r.payload_hash] for r in rows],
    }
    return hashlib.sha256(json.dumps(material, separators=(",", ":")).encode()).hexdigest()


def _load_call(session: Session, call_id: uuid.UUID) -> Call:
    call = session.get(Call, call_id)
    if call is None:
        raise ApiError(404, "call_not_found", "Call not found")
    return call


def evaluate_call(session: Session, call_id: uuid.UUID, config: PolicyConfig) -> EvaluationResult:
    with session.begin():
        call = _load_call(session, call_id)
        rows = session.execute(
            select(ConversationEvent.event_id, ConversationEvent.sequence, ConversationEvent.event_type,
                   ConversationEvent.speaker, ConversationEvent.occurred_at, ConversationEvent.payload,
                   ConversationEvent.payload_hash)
            .where(ConversationEvent.call_id == call_id)
            .order_by(ConversationEvent.sequence)
            .limit(MAX_EVENTS_PER_EVALUATION + 1)
        ).all()
        if len(rows) > MAX_EVENTS_PER_EVALUATION:
            raise ApiError(422, "call_too_large", "Call has too many events to evaluate in one request")

        status = call.status
        drafts = evaluate_events(_views(rows), status, config)
        input_hash = _input_hash(config, status, rows)

        created = session.execute(
            pg_insert(Evaluation)
            .values(call_id=call_id, input_hash=input_hash, policy_version=config.policy_version,
                    call_status=status, event_count=len(rows),
                    last_sequence=rows[-1].sequence if rows else None)
            .on_conflict_do_nothing(index_elements=["call_id", "input_hash"])
            .returning(Evaluation)
        ).scalar_one_or_none()

        if created is None:  # identical input already evaluated (possibly concurrently)
            evaluation = session.execute(
                select(Evaluation).where(Evaluation.call_id == call_id, Evaluation.input_hash == input_hash)
            ).scalar_one()
            return EvaluationResult(evaluation, _linked_findings(session, evaluation.id), reused=True)

        # Drafts are sorted by fingerprint, so concurrent evaluations insert in the
        # same order and cannot deadlock.
        for d in drafts:
            session.execute(
                pg_insert(Finding)
                .values(call_id=call_id, evaluation_id=created.id, policy_id=d.policy_id,
                        policy_version=d.policy_version, severity=d.severity.value,
                        outcome=d.outcome.value, summary=d.summary,
                        evidence_event_ids=list(d.evidence_event_ids), fingerprint=d.fingerprint)
                .on_conflict_do_nothing(index_elements=["call_id", "fingerprint"])
            )
        finding_ids = session.execute(
            select(Finding.id).where(Finding.call_id == call_id,
                                     Finding.fingerprint.in_([d.fingerprint for d in drafts]))
        ).scalars().all()
        if finding_ids:
            session.execute(
                pg_insert(EvaluationFinding),
                [{"evaluation_id": created.id, "finding_id": fid} for fid in finding_ids],
            )
        return EvaluationResult(created, _linked_findings(session, created.id), reused=False)


def _linked_findings(session: Session, evaluation_id: uuid.UUID) -> list[Finding]:
    return list(session.execute(
        select(Finding)
        .join(EvaluationFinding, EvaluationFinding.finding_id == Finding.id)
        .where(EvaluationFinding.evaluation_id == evaluation_id)
        .order_by(Finding.policy_id, Finding.fingerprint)
    ).scalars())


def call_findings(session: Session, call_id: uuid.UUID) -> tuple[Evaluation | None, list[Finding], set[uuid.UUID]]:
    """(latest evaluation, all findings, ids reported by the latest evaluation)."""
    _load_call(session, call_id)
    latest = session.execute(
        select(Evaluation).where(Evaluation.call_id == call_id)
        .order_by(Evaluation.evaluated_at.desc(), Evaluation.id.desc()).limit(1)
    ).scalar_one_or_none()
    findings = list(session.execute(
        select(Finding).where(Finding.call_id == call_id)
        .order_by(Finding.created_at, Finding.policy_id, Finding.fingerprint)
    ).scalars())
    current = {f.id for f in _linked_findings(session, latest.id)} if latest else set()
    return latest, findings, current


def summarize(findings: list[Finding]) -> dict:
    violations = [Severity(f.severity) for f in findings if f.outcome == Outcome.VIOLATION.value]
    highest = max(violations, key=lambda s: s.rank) if violations else None
    return {
        "violation_count": len(violations),
        "highest_violation_severity": highest,
        "has_critical_violation": highest is Severity.CRITICAL,
    }
