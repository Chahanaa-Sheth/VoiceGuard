import pytest

from app.policy.config import PolicyConfig
from app.policy.types import Outcome, Severity
from tests.unit.policy_helpers import agent, by_policy, cust, outcomes, run

AI, REC = "disclosure.ai_identity", "disclosure.call_recording"


def test_both_disclosures_present_is_compliant_with_evidence():
    events = [agent(1, "Hello, this is an automated assistant from Acme."),
              agent(2, "Please note this call is being recorded.")]
    drafts = run(events)
    assert outcomes(drafts, AI) == {Outcome.COMPLIANT} and outcomes(drafts, REC) == {Outcome.COMPLIANT}
    assert by_policy(drafts, AI)[0].evidence_event_ids == ("e1",)
    assert by_policy(drafts, REC)[0].evidence_event_ids == ("e2",)


def test_missing_disclosures_after_window_is_a_high_violation():
    events = [agent(i, f"Let me discuss item {i}.") for i in range(1, 4)]
    drafts = run(events)
    for pid in (AI, REC):
        (d,) = by_policy(drafts, pid)
        assert d.outcome is Outcome.VIOLATION and d.severity is Severity.HIGH
        assert d.evidence_event_ids == ("e1", "e2", "e3")


def test_disclosure_given_too_late_does_not_satisfy_the_requirement():
    events = [agent(i, "Let me discuss pricing.") for i in range(1, 4)] + [agent(4, "By the way this call is recorded.")]
    assert outcomes(run(events), REC) == {Outcome.VIOLATION}


def test_open_call_with_few_agent_utterances_is_pending_not_violation():
    drafts = run([agent(1, "Hello there.")], "in_progress")
    assert outcomes(drafts, AI) == {Outcome.PENDING}


def test_ended_call_with_short_agent_speech_and_no_disclosure_is_a_violation():
    assert outcomes(run([agent(1, "Hello there.")], "completed"), AI) == {Outcome.VIOLATION}


def test_ended_call_with_no_agent_speech_needs_review():
    drafts = run([cust(1, "Hello?")], "completed")
    (d,) = by_policy(drafts, AI)
    assert d.outcome is Outcome.NEEDS_REVIEW and d.evidence_event_ids == ()


def test_pending_findings_share_a_fingerprint_regardless_of_evidence():
    a = by_policy(run([agent(1, "Hi")]), AI)[0]
    b = by_policy(run([agent(1, "Hi"), agent(2, "Still talking")]), AI)[0]
    assert a.fingerprint == b.fingerprint


def test_negated_ai_statement_is_not_a_disclosure():
    events = [agent(1, "I am not an AI."), agent(2, "ok"), agent(3, "ok")]
    assert outcomes(run(events), AI) == {Outcome.VIOLATION}


def test_negated_recording_statement_is_not_a_disclosure():
    events = [agent(1, "This call is not being recorded."), agent(2, "ok"), agent(3, "ok")]
    assert outcomes(run(events), REC) == {Outcome.VIOLATION}


def test_customer_saying_the_disclosure_words_does_not_count():
    events = [cust(1, "Is this call recorded? Are you an AI assistant?"), agent(2, "ok"), agent(3, "ok"), agent(4, "ok")]
    drafts = run(events)
    assert outcomes(drafts, AI) == {Outcome.VIOLATION} and outcomes(drafts, REC) == {Outcome.VIOLATION}


def test_window_size_is_configurable():
    cfg = PolicyConfig(disclosure_window=1)
    events = [agent(1, "Hello."), agent(2, "I'm an AI assistant."), agent(3, "x")]
    assert outcomes(run(events, config=cfg), AI) == {Outcome.VIOLATION}


def test_configured_severity_cannot_go_below_the_floor():
    cfg = PolicyConfig.model_validate({"disclosures": [
        {"id": "ai_identity", "description": "d", "patterns": ["ai assistant"], "severity": "low"}]})
    events = [agent(i, "nothing") for i in range(1, 4)]
    (d,) = by_policy(run(events, config=cfg), AI)
    assert d.severity is Severity.HIGH  # floor for disclosure.ai_identity


def test_configured_severity_can_be_raised():
    cfg = PolicyConfig.model_validate({"disclosures": [
        {"id": "ai_identity", "description": "d", "patterns": ["ai assistant"], "severity": "critical"}]})
    (d,) = by_policy(run([agent(i, "nothing") for i in range(1, 4)], config=cfg), AI)
    assert d.severity is Severity.CRITICAL
