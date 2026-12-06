from datetime import datetime, timezone

from app.policy.config import PolicyConfig
from app.policy.engine import evaluate_events
from app.policy.types import EventView, Outcome

T0 = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
CFG = PolicyConfig()


def ev(seq, speaker, text, event_id=None, event_type="utterance"):
    return EventView(event_id or f"e{seq}", seq, event_type, speaker, T0, text)


def agent(seq, text, **kw):
    return ev(seq, "agent", text, **kw)


def cust(seq, text, **kw):
    return ev(seq, "customer", text, **kw)


# Opening that satisfies both mandatory disclosures, so tests can focus on one policy.
OPENING = [
    agent(1, "Hello, I'm an AI assistant calling from Acme."),
    agent(2, "This call is being recorded for quality purposes."),
]


def run(events, status="in_progress", config=CFG):
    return evaluate_events(events, status, config)


def by_policy(drafts, policy_id):
    return [d for d in drafts if d.policy_id == policy_id]


def outcomes(drafts, policy_id):
    return {d.outcome for d in by_policy(drafts, policy_id)}


CONTINUED = "consent.agent_continued_after_opt_out"
