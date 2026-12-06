"""Determinism, order-independence, duplicates, missing evidence."""

import random

from app.policy.config import PolicyConfig
from app.policy.types import Outcome
from tests.unit.policy_helpers import CONTINUED, OPENING, agent, by_policy, cust, ev, run

SCENARIO = OPENING + [
    cust(3, "Stop calling me."), agent(4, "We have a loan offer for you."),
    agent(5, "Your card is 4111 1111 1111 1111."), agent(6, "We will arrest you."),
]


def fingerprints(drafts):
    return [d.fingerprint for d in drafts]


def test_same_input_gives_identical_output():
    assert run(SCENARIO) == run(SCENARIO)


def test_arrival_order_does_not_change_the_result():
    baseline = run(SCENARIO, "completed")
    for seed in range(20):
        shuffled = SCENARIO[:]
        random.Random(seed).shuffle(shuffled)
        assert run(shuffled, "completed") == baseline


def test_duplicate_deliveries_of_the_same_event_do_not_duplicate_findings():
    doubled = SCENARIO + SCENARIO  # same event ids delivered twice
    assert fingerprints(run(doubled)) == fingerprints(run(SCENARIO))


def test_output_is_sorted_and_fingerprints_unique():
    fps = fingerprints(run(SCENARIO))
    assert fps == sorted(fps) and len(fps) == len(set(fps))


def test_empty_call_produces_only_pending_disclosures_or_review():
    drafts = run([], "in_progress")
    assert {d.outcome for d in drafts} == {Outcome.PENDING}
    assert {d.outcome for d in run([], "completed")} == {Outcome.NEEDS_REVIEW}


def test_missing_text_events_are_skipped_not_crashed():
    events = [ev(1, "agent", None), ev(2, "agent", ""), ev(3, "customer", None, event_type="tool_call")]
    assert all(d.outcome in (Outcome.PENDING,) for d in run(events))


def test_gaps_in_sequence_numbers_do_not_matter():
    events = [agent(10, "I'm an AI assistant."), cust(500, "stop calling me"), agent(9000, "Here is an offer.")]
    assert by_policy(run(events), CONTINUED)[0].outcome is Outcome.VIOLATION


def test_sequence_not_occurred_at_defines_order():
    # The agent line has an EARLIER timestamp but a LATER sequence than the opt-out.
    from datetime import timedelta
    early = ev(4, "agent", "Here is an offer.")
    early = type(early)(early.event_id, 4, early.event_type, early.speaker,
                        early.occurred_at - timedelta(hours=1), early.text)
    events = OPENING + [cust(3, "Stop calling me."), early]
    assert by_policy(run(events), CONTINUED)[0].outcome is Outcome.VIOLATION


def test_policy_version_changes_with_config_but_not_with_input():
    a, b = PolicyConfig(), PolicyConfig(disclosure_window=4)
    assert a.policy_version != b.policy_version
    assert {d.policy_version for d in run(SCENARIO)} == {a.policy_version}


def test_finding_summaries_never_contain_customer_or_agent_text():
    secret = "ZEBRA-TOKEN-XYZ"
    drafts = run(OPENING + [cust(3, f"stop calling me {secret}"), agent(4, f"offer {secret} 4111 1111 1111 1111")])
    assert all(secret.lower() not in d.summary.lower() for d in drafts)
