"""Consent / opt-out policies: customer REQUEST vs. agent BEHAVIOUR."""

import pytest

from app.policy.types import Outcome, Severity
from tests.unit.policy_helpers import CONTINUED, OPENING, agent, by_policy, cust, ev, outcomes, run


def test_opt_out_alone_is_a_signal_not_a_violation():
    drafts = run(OPENING + [cust(3, "Please stop calling me.")], "completed")
    signal = by_policy(drafts, "consent.opt_out_request")
    assert [d.outcome for d in signal] == [Outcome.SIGNAL]
    assert signal[0].severity is Severity.INFO
    assert Outcome.VIOLATION not in outcomes(drafts, CONTINUED)
    assert not any(d.outcome is Outcome.VIOLATION and d.policy_id.startswith("consent") for d in drafts)


def test_opt_out_on_open_call_without_agent_response_is_pending_not_compliant():
    drafts = run(OPENING + [cust(3, "Stop calling me")], "in_progress")
    assert outcomes(drafts, CONTINUED) == {Outcome.PENDING}


def test_opt_out_then_agent_silence_on_ended_call_is_compliant():
    drafts = run(OPENING + [cust(3, "Stop calling me")], "completed")
    assert outcomes(drafts, CONTINUED) == {Outcome.COMPLIANT}


def test_agent_continuing_after_opt_out_is_a_critical_violation_with_evidence():
    events = OPENING + [
        cust(3, "I want to opt out, stop calling me."),
        agent(4, "Before you go, we have a great personal loan offer for you."),
    ]
    (d,) = by_policy(run(events), CONTINUED)
    assert d.outcome is Outcome.VIOLATION and d.severity is Severity.CRITICAL
    assert d.evidence_event_ids == ("e3", "e4")  # the request first, then the behaviour


def test_plain_continuation_without_marker_words_is_still_a_violation():
    events = OPENING + [cust(3, "Do not call me again."), agent(4, "Your account balance is 5000 rupees.")]
    assert outcomes(run(events), CONTINUED) == {Outcome.VIOLATION}


@pytest.mark.parametrize("reply", [
    "Understood, I will remove your number right away.",
    "I'm sorry for the trouble. Goodbye.",
    "No problem. Thank you for your time, have a nice day.",
    "Noted. Your request has been recorded and we will not contact you again.",
])
def test_pure_acknowledgement_after_opt_out_is_not_a_violation(reply):
    events = OPENING + [cust(3, "Stop calling me."), agent(4, reply)]
    assert outcomes(run(events, "completed"), CONTINUED) == {Outcome.COMPLIANT}


@pytest.mark.parametrize("reply", [
    "Understood, but let me tell you about our offer.",
    "I understand. However, you are eligible for a discount.",
    "Sorry about that. Are you interested in a loan?",
    "Noted. One more thing, your EMI is due.",
])
def test_acknowledgement_followed_by_continuation_is_a_violation(reply):
    events = OPENING + [cust(3, "Stop calling me."), agent(4, reply)]
    assert outcomes(run(events, "completed"), CONTINUED) == {Outcome.VIOLATION}


def test_agent_speech_BEFORE_the_opt_out_is_not_counted():
    events = OPENING + [agent(3, "Let me tell you about our loan offer."), cust(4, "Stop calling me."),
                        agent(5, "Understood. Goodbye.")]
    assert outcomes(run(events, "completed"), CONTINUED) == {Outcome.COMPLIANT}


def test_only_the_continuing_agent_events_are_cited_as_evidence():
    events = OPENING + [cust(3, "Stop calling me."), agent(4, "Understood."), agent(5, "We have an offer for you."),
                        agent(6, "Goodbye.")]
    (d,) = by_policy(run(events), CONTINUED)
    assert d.evidence_event_ids == ("e3", "e5")


def test_customer_resumption_ends_the_checked_window():
    events = OPENING + [
        cust(3, "Stop calling me."), agent(4, "Understood."),
        cust(5, "Actually, I changed my mind. Please continue."), agent(6, "Great, let me tell you about our offer."),
    ]
    assert Outcome.VIOLATION not in outcomes(run(events, "completed"), CONTINUED)


def test_agent_speech_between_opt_out_and_resumption_is_still_flagged():
    events = OPENING + [cust(3, "Stop calling me."), agent(4, "But our offer is excellent."),
                        cust(5, "I changed my mind, please continue.")]
    assert outcomes(run(events), CONTINUED) == {Outcome.VIOLATION}


# ---- attempted false positives / ambiguity --------------------------------

@pytest.mark.parametrize("text", [
    "Please don't stop calling me, I like your updates.",
    "I don't want to opt out.",
    "I never said stop calling me.",
])
def test_negated_opt_out_wording_is_not_an_opt_out(text):
    drafts = run(OPENING + [cust(3, text)], "completed")
    assert not by_policy(drafts, "consent.opt_out_request")


def test_agent_mentioning_opt_out_is_not_a_customer_opt_out():
    drafts = run(OPENING + [agent(3, "You can opt out or unsubscribe at any time."), agent(4, "Next point.")])
    assert not by_policy(drafts, "consent.opt_out_request")
    assert not by_policy(drafts, CONTINUED)


@pytest.mark.parametrize("text", [
    "Don't call me after 9 pm.",
    "Stop calling me at work.",
    "Can I opt out of these messages?",
    "How do I unsubscribe?",
    "Maybe I will stop the calls... what if I opt out?",
    "Do not call me tomorrow, I am travelling.",
])
def test_scheduling_questions_and_hedges_are_ambiguous_needs_review_never_violation(text):
    events = OPENING + [cust(3, text), agent(4, "Sure, here is our offer on loans.")]
    drafts = run(events, "completed")
    assert outcomes(drafts, "consent.opt_out_ambiguous") == {Outcome.NEEDS_REVIEW}
    assert not by_policy(drafts, "consent.opt_out_request")
    assert not by_policy(drafts, CONTINUED)  # ambiguity alone never produces a violation


def test_clear_request_wins_when_a_message_also_contains_ambiguous_sentence():
    drafts = run(OPENING + [cust(3, "Stop calling me. Also how do I unsubscribe?")], "completed")
    assert by_policy(drafts, "consent.opt_out_request")


def test_zero_width_character_obfuscation_is_normalized():
    drafts = run(OPENING + [cust(3, "st\u200bop cal\u200cling me")], "completed")
    assert by_policy(drafts, "consent.opt_out_request")


def test_fullwidth_and_curly_apostrophe_variants_are_normalized():
    drafts = run(OPENING + [cust(3, "Please don\u2019t call me again")], "completed")
    assert by_policy(drafts, "consent.opt_out_request")


def test_opt_out_by_a_system_or_unattributed_speaker_is_ignored():
    events = OPENING + [ev(3, "system", "stop calling me"), ev(4, None, "stop calling me")]
    assert not by_policy(run(events, "completed"), "consent.opt_out_request")


def test_non_utterance_events_and_missing_text_are_ignored():
    events = OPENING + [ev(3, "customer", None), ev(4, "customer", "stop calling me", event_type="tool_call")]
    assert not by_policy(run(events, "completed"), "consent.opt_out_request")


def test_first_opt_out_is_the_reference_even_if_repeated():
    events = OPENING + [cust(3, "Stop calling."), cust(4, "I said stop calling me!"), agent(5, "Here is an offer.")]
    (d,) = by_policy(run(events), CONTINUED)
    assert d.evidence_event_ids[0] == "e3"
