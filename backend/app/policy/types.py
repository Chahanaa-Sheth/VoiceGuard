"""Shared types for the deterministic policy engine (no I/O, no database)."""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class Severity(str, Enum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return list(Severity).index(self)


class Outcome(str, Enum):
    VIOLATION = "violation"      # deterministic evidence of a breach
    COMPLIANT = "compliant"      # evidence the requirement was met
    SIGNAL = "signal"            # an observed fact (e.g. a customer request), not a verdict
    NEEDS_REVIEW = "needs_review"  # ambiguous or unattributable; a human must decide
    PENDING = "pending"          # not enough of the call observed yet


def max_severity(*values: Severity) -> Severity:
    return max(values, key=lambda s: s.rank)


@dataclass(frozen=True)
class EventView:
    """The only thing the engine knows about a stored event."""

    event_id: str
    sequence: int
    event_type: str
    speaker: str | None
    occurred_at: datetime
    text: str | None  # payload["text"] for utterances, else None


@dataclass(frozen=True)
class FindingDraft:
    policy_id: str
    policy_version: str
    severity: Severity
    outcome: Outcome
    summary: str  # fixed wording; never contains matched content
    evidence_event_ids: tuple[str, ...]

    @property
    def fingerprint(self) -> str:
        """Identity of a finding, used to make re-evaluation idempotent.

        Severity is deliberately NOT part of it: if a finding already exists, the
        stored severity is kept, so it can never be replaced by a lower one.
        PENDING findings ignore evidence so a still-open call yields one pending
        record per policy, not one per new event.
        """
        evidence = [] if self.outcome is Outcome.PENDING else sorted(self.evidence_event_ids)
        material = [self.policy_id, self.policy_version, self.outcome.value, evidence]
        return hashlib.sha256(json.dumps(material, separators=(",", ":")).encode()).hexdigest()
