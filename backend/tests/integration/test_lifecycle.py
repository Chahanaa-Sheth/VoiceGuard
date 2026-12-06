"""Call state machine: in_progress -> completed | failed, never reverting."""

from sqlalchemy import text

from tests.integration.helpers import event, post


def call_state(client, call_id):
    return client.get(f"/api/v1/calls/{call_id}", headers=client.auth).json()


def test_first_event_not_call_started_leaves_started_at_null(client):
    r = post(client, event(event_type="utterance"))
    state = call_state(client, r.json()["call_id"])
    assert state["status"] == "in_progress"
    assert state["started_at"] is None  # never invented
    assert state["ended_at"] is None


def test_call_started_sets_started_at_from_event_time(client):
    r = post(client, event(event_type="call_started", occurred_at="2026-12-05T09:00:00Z"))
    state = call_state(client, r.json()["call_id"])
    assert state["started_at"].startswith("2026-12-05T09:00:00")
    assert state["status"] == "in_progress"


def test_call_started_arriving_late_fills_started_at(client):
    r = post(client, event(event_type="utterance"))
    post(client, event(event_type="call_started", occurred_at="2026-12-05T09:00:00Z"))
    assert call_state(client, r.json()["call_id"])["started_at"].startswith("2026-12-05T09:00:00")


def test_second_call_started_does_not_overwrite(client):
    r = post(client, event(event_type="call_started", occurred_at="2026-12-05T09:00:00Z"))
    post(client, event(event_type="call_started", occurred_at="2026-12-05T09:05:00Z"))
    assert call_state(client, r.json()["call_id"])["started_at"].startswith("2026-12-05T09:00:00")


def test_call_ended_completes_the_call(client):
    post(client, event(event_type="call_started", occurred_at="2026-12-05T09:00:00Z"))
    r = post(client, event(event_type="call_ended", occurred_at="2026-12-05T09:10:00Z"))
    state = call_state(client, r.json()["call_id"])
    assert state["status"] == "completed"
    assert state["ended_at"].startswith("2026-12-05T09:10:00")


def test_call_failed_fails_the_call(client):
    r = post(client, event(event_type="call_failed", occurred_at="2026-12-05T09:10:00Z"))
    state = call_state(client, r.json()["call_id"])
    assert state["status"] == "failed" and state["ended_at"] is not None


def test_late_events_never_revert_a_completed_call(client):
    r = post(client, event(event_type="call_ended", occurred_at="2026-12-05T09:10:00Z"))
    cid = r.json()["call_id"]
    for etype in ("utterance", "tool_call", "call_started"):
        post(client, event(event_type=etype, occurred_at="2026-12-05T09:01:00Z"))
    state = call_state(client, cid)
    assert state["status"] == "completed"
    assert state["ended_at"].startswith("2026-12-05T09:10:00")
    assert state["started_at"].startswith("2026-12-05T09:01:00")  # late start still recorded


def test_terminal_status_is_sticky_first_terminal_event_wins(client):
    r = post(client, event(event_type="call_ended", occurred_at="2026-12-05T09:10:00Z"))
    post(client, event(event_type="call_failed", occurred_at="2026-12-05T09:20:00Z"))
    post(client, event(event_type="call_ended", occurred_at="2026-12-05T09:30:00Z"))
    state = call_state(client, r.json()["call_id"])
    assert state["status"] == "completed"
    assert state["ended_at"].startswith("2026-12-05T09:10:00")


def test_duplicate_delivery_does_not_reapply_lifecycle(client, db_engine):
    body = event(event_type="call_ended", occurred_at="2026-12-05T09:10:00Z")
    r = post(client, body, key="k")
    with db_engine.connect() as conn:
        t1 = conn.execute(text("SELECT updated_at FROM calls")).scalar()
    assert post(client, body, key="k").status_code == 200
    with db_engine.connect() as conn:
        t2 = conn.execute(text("SELECT updated_at FROM calls")).scalar()
    assert t1 == t2
    assert call_state(client, r.json()["call_id"])["status"] == "completed"


def test_end_before_start_is_rejected_atomically(client, db_engine):
    # The call already ended at 09:10; a call_started at 09:30 would make it
    # end before it started.
    r = post(client, event(event_type="call_ended", occurred_at="2026-12-05T09:10:00Z"))
    bad = event(event_type="call_started", occurred_at="2026-12-05T09:30:00Z")
    resp = post(client, bad)
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "inconsistent_call_timeline"
    with db_engine.connect() as conn:
        n = conn.execute(
            text("SELECT count(*) FROM conversation_events WHERE event_id = :e"),
            {"e": bad["event_id"]},
        ).scalar()
    assert n == 0  # the event insert was rolled back with the failed lifecycle update
    assert call_state(client, r.json()["call_id"])["started_at"] is None


# ---------------------------------------------------------------------------
# Explicit lifecycle specification (review round).
#
#  * Events are append-only. Every accepted event is stored and listed, whatever
#    its effect on call state.
#  * Call state moves only in_progress -> completed|failed. A terminal status is
#    never changed or reverted; the first terminal event wins.
#  * call_started fills started_at only if it is NULL; ended_at is set only by the
#    first terminal event.
#  * An event is rejected (422 inconsistent_call_timeline, nothing stored, call
#    unchanged) only if applying it would make the call end before it started.
#    The rejection is explicit and atomic; the producer is told and nothing is
#    silently dropped.
# ---------------------------------------------------------------------------


def stored_events(client, call_id):
    r = client.get(f"/api/v1/calls/{call_id}/events", headers=client.auth)
    return [(e["event_id"], e["event_type"]) for e in r.json()["events"]]


def test_call_ended_before_call_started_then_earlier_start_is_accepted(client):
    end = event(event_type="call_ended", occurred_at="2026-12-05T09:10:00Z")
    r = post(client, end)
    cid = r.json()["call_id"]
    mid = call_state(client, cid)
    assert mid["status"] == "completed" and mid["started_at"] is None  # no invented start

    start = event(event_type="call_started", occurred_at="2026-12-05T09:00:00Z")
    assert post(client, start).status_code == 201

    state = call_state(client, cid)
    assert state["status"] == "completed"  # never reverted to in_progress
    assert state["started_at"].startswith("2026-12-05T09:00:00")
    assert state["ended_at"].startswith("2026-12-05T09:10:00")
    assert {e for e, _ in stored_events(client, cid)} == {end["event_id"], start["event_id"]}


def test_call_started_at_exactly_ended_at_is_accepted(client):
    r = post(client, event(event_type="call_ended", occurred_at="2026-12-05T09:10:00Z"))
    assert post(client, event(event_type="call_started", occurred_at="2026-12-05T09:10:00Z")).status_code == 201
    state = call_state(client, r.json()["call_id"])
    assert state["started_at"] == state["ended_at"]


def test_late_call_started_after_ended_at_is_rejected_explicitly_and_changes_nothing(client, db_engine):
    end = event(event_type="call_ended", occurred_at="2026-12-05T09:10:00Z")
    r = post(client, end)
    cid = r.json()["call_id"]
    before = call_state(client, cid)

    bad = event(event_type="call_started", occurred_at="2026-12-05T09:30:00Z")
    first = post(client, bad, key="k-bad")
    assert first.status_code == 422
    assert first.json()["error"]["code"] == "inconsistent_call_timeline"

    # Rejection is explicit and consistent: retrying is rejected again (it was never
    # stored, so it is never reported as an accepted duplicate).
    assert post(client, bad, key="k-bad").status_code == 422

    after = call_state(client, cid)
    assert after == before  # status, started_at, ended_at, updated_at all untouched
    assert after["status"] == "completed" and after["started_at"] is None
    assert stored_events(client, cid) == [(end["event_id"], "call_ended")]  # nothing half-written


def test_call_ended_earlier_than_existing_start_is_rejected_and_call_stays_open(client):
    r = post(client, event(event_type="call_started", occurred_at="2026-12-05T09:30:00Z"))
    cid = r.json()["call_id"]
    resp = post(client, event(event_type="call_ended", occurred_at="2026-12-05T09:00:00Z"))
    assert resp.status_code == 422
    state = call_state(client, cid)
    assert state["status"] == "in_progress" and state["ended_at"] is None
    assert len(stored_events(client, cid)) == 1


def test_utterance_after_terminal_event_is_stored_and_state_unchanged(client):
    end = event(event_type="call_ended", occurred_at="2026-12-05T09:10:00Z")
    r = post(client, end)
    cid = r.json()["call_id"]
    before = call_state(client, cid)

    late = event(event_type="utterance", occurred_at="2026-12-05T09:11:00Z")  # after the end
    assert post(client, late).status_code == 201

    assert call_state(client, cid) == before
    assert before["status"] == "completed"
    assert (late["event_id"], "utterance") in stored_events(client, cid)  # not discarded


def test_duplicate_lifecycle_events(client, db_engine):
    start = event(event_type="call_started", occurred_at="2026-12-05T09:00:00Z")
    end = event(event_type="call_ended", occurred_at="2026-12-05T09:10:00Z")
    r = post(client, start, key="ks")
    cid = r.json()["call_id"]
    post(client, end, key="ke")
    settled = call_state(client, cid)

    # Exact retries (same key, and a fresh key): 200, nothing changes.
    for body, key in ((start, "ks"), (start, "ks-new"), (end, "ke"), (end, "ke-new")):
        again = post(client, body, key=key)
        assert again.status_code == 200 and again.json()["duplicate"] is True
    assert call_state(client, cid) == settled

    # A *different* second terminal event (new event_id) is a new event: stored,
    # but the first terminal event wins and state is unchanged.
    end2 = event(event_type="call_ended", occurred_at="2026-12-05T09:20:00Z")
    failed = event(event_type="call_failed", occurred_at="2026-12-05T09:25:00Z")
    start2 = event(event_type="call_started", occurred_at="2026-12-05T08:00:00Z")
    for body in (end2, failed, start2):
        assert post(client, body).status_code == 201
    assert call_state(client, cid) == settled
    assert settled["status"] == "completed"
    assert settled["started_at"].startswith("2026-12-05T09:00:00")
    assert settled["ended_at"].startswith("2026-12-05T09:10:00")

    ids = {e for e, _ in stored_events(client, cid)}
    assert ids == {b["event_id"] for b in (start, end, end2, failed, start2)}  # append-only, no loss
