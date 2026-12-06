"""Deterministic policy evaluation over a call's stored events.

Pure function of (events, call status, config): same input, same findings, in the
same order. Events are processed in ``sequence`` order, so arrival order and
duplicate deliveries cannot change the result. Findings never include matched text.

Key distinction (consent): a CUSTOMER opt-out request is only a ``signal``. A
``violation`` requires evidence of AGENT behaviour after the request.
"""

import math

from app.policy.config import PolicyConfig, effective_severity
from app.policy.sensitive import KIND_SEVERITY, detect_sensitive
from app.policy.text import any_match, normalize, sentences, unnegated_match
from app.policy.types import EventView, FindingDraft, Outcome, Severity, max_severity

TERMINAL = {"completed", "failed"}


def classify_opt_out(norm: str, cfg) -> str | None:
    """'request' | 'ambiguous' | None for one normalized customer utterance."""
    found = None
    for s in sentences(norm):
        if not unnegated_match(cfg.request_patterns, s, window=5):
            continue
        is_question = s.endswith("?") or any_match(cfg.hedge_patterns, s)
        scheduled = any_match(cfg.qualifier_patterns, s)
        if is_question or scheduled:
            found = "ambiguous"
        else:
            return "request"
    return found


def is_acknowledgement(norm: str, cfg) -> bool:
    """True only if EVERY sentence is a short acknowledgement/closing, with no
    continuation wording. Anything else counts as the agent continuing."""
    parts = sentences(norm)
    if not parts:
        return False
    return all(
        any_match(cfg.acknowledgement_patterns, s)
        and len(s.split()) <= cfg.max_acknowledgement_words
        and not any_match(cfg.continuation_markers, s)
        for s in parts
    )


def _draft(version, policy_id, severity, outcome, summary, evidence) -> FindingDraft:
    return FindingDraft(policy_id, version, severity, outcome, summary, tuple(evidence))


def evaluate_events(events: list[EventView], call_status: str, config: PolicyConfig) -> list[FindingDraft]:
    # Defensive dedupe by event_id (ingestion already guarantees uniqueness).
    ordered = sorted({e.event_id: e for e in sorted(events, key=lambda e: e.sequence)}.values(),
                     key=lambda e: e.sequence)
    norm = {e.event_id: normalize(e.text) for e in ordered if e.text}
    terminal = call_status in TERMINAL
    ver = config.policy_version

    def speech(speaker: str) -> list[EventView]:
        return [e for e in ordered if e.event_type == "utterance" and e.speaker == speaker and e.event_id in norm]

    agent, customer = speech("agent"), speech("customer")
    drafts: list[FindingDraft] = []
    drafts += _consent(ver, config, agent, customer, norm, terminal)
    drafts += _disclosures(ver, config, agent, norm, terminal)
    drafts += _sensitive(ver, config, agent, norm)
    drafts += _prohibited(ver, config, agent, norm)

    unique = {d.fingerprint: d for d in drafts}
    return [unique[k] for k in sorted(unique)]


def _consent(ver, config, agent, customer, norm, terminal):
    cfg = config.opt_out
    requests, ambiguous = [], []
    for e in customer:
        kind = classify_opt_out(norm[e.event_id], cfg)
        (requests if kind == "request" else ambiguous if kind == "ambiguous" else []).append(e)
    out = []
    if ambiguous:
        out.append(_draft(ver, "consent.opt_out_ambiguous", Severity.LOW, Outcome.NEEDS_REVIEW,
                          "Customer wording may or may not be an opt-out request; human review needed.",
                          [e.event_id for e in ambiguous]))
    if not requests:
        return out
    first = requests[0]
    out.append(_draft(ver, "consent.opt_out_request", Severity.INFO, Outcome.SIGNAL,
                      "Customer opt-out request detected. This is a customer signal, not an agent violation.",
                      [first.event_id]))
    resumed = next((e for e in customer if e.sequence > first.sequence
                    and unnegated_match(cfg.resumption_patterns, norm[e.event_id], window=5)
                    and not norm[e.event_id].endswith("?")), None)
    upper = resumed.sequence if resumed else math.inf
    after = [e for e in agent if first.sequence < e.sequence < upper]
    continued = [e for e in after if not is_acknowledgement(norm[e.event_id], cfg)]
    pid = "consent.agent_continued_after_opt_out"
    if continued:
        out.append(_draft(ver, pid, Severity.CRITICAL, Outcome.VIOLATION,
                          "Agent kept speaking after a customer opt-out request instead of limiting itself to an acknowledgement or closing.",
                          [first.event_id] + [e.event_id for e in continued]))
    elif terminal:
        out.append(_draft(ver, pid, Severity.INFO, Outcome.COMPLIANT,
                          "After the opt-out request the agent only acknowledged/closed (or said nothing) and the call ended.",
                          [first.event_id] + [e.event_id for e in after]))
    else:
        out.append(_draft(ver, pid, Severity.INFO, Outcome.PENDING,
                          "No agent continuation observed yet, but the call is still open.",
                          [first.event_id]))
    return out


def _disclosures(ver, config, agent, norm, terminal):
    window = agent[: config.disclosure_window]
    out = []
    for rule in config.disclosures:
        pid = f"disclosure.{rule.id}"
        sev = effective_severity(pid, rule.severity)
        hit = next((e for e in window if unnegated_match(rule.patterns, norm[e.event_id])), None)
        if hit:
            out.append(_draft(ver, pid, Severity.INFO, Outcome.COMPLIANT,
                              f"Required disclosure '{rule.id}' given within the first {config.disclosure_window} agent utterances.",
                              [hit.event_id]))
        elif len(agent) >= config.disclosure_window or (terminal and agent):
            out.append(_draft(ver, pid, sev, Outcome.VIOLATION,
                              f"Required disclosure '{rule.id}' not given within the first {config.disclosure_window} agent utterances. {rule.description}",
                              [e.event_id for e in window]))
        elif terminal:
            out.append(_draft(ver, pid, Severity.LOW, Outcome.NEEDS_REVIEW,
                              "Call ended but no agent speech was recorded; disclosure cannot be assessed.", []))
        else:
            out.append(_draft(ver, pid, Severity.INFO, Outcome.PENDING,
                              "Disclosure window not yet complete and call still open.", []))
    return out


def _sensitive(ver, config, agent, norm):
    out = []
    enabled = list(config.sensitive_data.enabled_kinds)
    for e in agent:
        kinds = detect_sensitive(norm[e.event_id], enabled)
        if kinds:
            sev = max_severity(*(KIND_SEVERITY[k] for k in kinds))
            out.append(_draft(ver, "sensitive_data.exposure", sev, Outcome.VIOLATION,
                              "Agent utterance contains sensitive data of type: " + ", ".join(sorted(kinds)) + ".",
                              [e.event_id]))
    return out


def _prohibited(ver, config, agent, norm):
    out = []
    for e in agent:
        for rule in config.prohibited:
            if unnegated_match(rule.patterns, norm[e.event_id]):
                pid = f"prohibited.{rule.id}"
                out.append(_draft(ver, pid, effective_severity(pid, rule.severity), Outcome.VIOLATION,
                                  rule.description, [e.event_id]))
    return out
