import itertools
from typing import Any

_counter = itertools.count(1)


def event(**overrides: Any) -> dict[str, Any]:
    """A valid event body. Distinct event_id/sequence unless overridden."""
    n = next(_counter)
    body = {
        "source": "acme",
        "external_call_id": "call-1",
        "agent_id": "agent-7",
        "event_id": f"evt-{n}",
        "sequence": n,
        "event_type": "utterance",
        "speaker": "agent",
        "occurred_at": "2026-12-05T09:30:00Z",
        "payload": {"text": f"hello {n}"},
    }
    body.update(overrides)
    return body


def post(client, body: dict[str, Any], key: str | None = None, headers: dict | None = None):
    h = {"Idempotency-Key": key if key is not None else f"key-{body['event_id']}"}
    h.update(client.auth)
    h.update(headers or {})
    return client.post("/api/v1/events", json=body, headers=h)
