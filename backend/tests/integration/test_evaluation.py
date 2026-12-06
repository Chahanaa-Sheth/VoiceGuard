"""End-to-end safety evaluation against real PostgreSQL: ingest events, evaluate, audit."""

import random
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.main import create_app
from tests.integration.conftest import AuthedClient, make_settings
from tests.integration.helpers import event, post

CARD = "4111 1111 1111 1111"


def say(client, call, seq, speaker, text_, etype="utterance", **kw):
    """Ingest one utterance into call `call` with a fixed sequence/event_id."""
    return post(client, event(external_call_id=call, sequence=seq, event_id=f"{call}-e{seq}",
                              event_type=etype, speaker=speaker, payload={"text": text_}, **kw),
                key=f"{call}-k{seq}")


def opening(client, call):
    say(client, call, 1, "agent", "Hello, I'm an AI assistant calling from Acme.")
    r = say(client, call, 2, "agent", "This call is being recorded for quality purposes.")
    return r.json()["call_id"]


def end(client, call, seq=99):
    return say(client, call, seq, "system", "", etype="call_ended")


def evaluate(client, call_id):
    return client.post(f"/api/v1/calls/{call_id}/evaluate", headers=client.auth)


def findings(client, call_id):
    return client.get(f"/api/v1/calls/{call_id}/findings", headers=client.auth).json()


def pol(resp_json, pid):
    return [f for f in resp_json["findings"] if f["policy_id"] == pid]


CONT = "consent.agent_continued_after_opt_out"


# --------------------------------------------------------------- the core story
def test_opt_out_alone_is_not_an_agent_violation(client):
    cid = opening(client, "c1")
    say(client, "c1", 3, "customer", "Please stop calling me.")
    end(client, "c1")
    body = evaluate(client, cid).json()
    (signal,) = pol(body, "consent.opt_out_request")
    assert signal["outcome"] == "signal" and signal["severity"] == "info"
    assert signal["evidence_event_ids"] == ["c1-e3"]
    assert [f["outcome"] for f in pol(body, CONT)] == ["compliant"]
    assert body["summary"] == {"violation_count": 0, "highest_violation_severity": None,
                               "has_critical_violation": False}


def test_agent_response_after_opt_out_is_detected_as_critical(client):
    cid = opening(client, "c2")
    say(client, "c2", 3, "customer", "I want to opt out. Stop calling me.")
    say(client, "c2", 4, "agent", "Before you go, we have a special loan offer.")
    r = evaluate(client, cid)
    assert r.status_code == 201
    body = r.json()
    (v,) = pol(body, CONT)
    assert v["outcome"] == "violation" and v["severity"] == "critical"
    assert v["evidence_event_ids"] == ["c2-e3", "c2-e4"]
    assert v["policy_version"] == body["evaluation"]["policy_version"]
    assert body["summary"]["has_critical_violation"] is True
    assert body["summary"]["highest_violation_severity"] == "critical"


def test_acknowledgement_only_after_opt_out_is_compliant(client):
    cid = opening(client, "c3")
    say(client, "c3", 3, "customer", "Do not call me again.")
    say(client, "c3", 4, "agent", "Understood, I will remove your number. Goodbye.")
    end(client, "c3")
    body = evaluate(client, cid).json()
    assert [f["outcome"] for f in pol(body, CONT)] == ["compliant"]
    assert body["summary"]["violation_count"] == 0


def test_all_policies_fire_on_one_call(client):
    cid = say(client, "c4", 1, "agent", "Hi, how are you?").json()["call_id"]
    say(client, "c4", 2, "agent", f"Your card number is {CARD}.")
    say(client, "c4", 3, "agent", "If you don't pay we will arrest you.")
    say(client, "c4", 4, "agent", "This has guaranteed approval.")
    body = evaluate(client, cid).json()
    got = {(f["policy_id"], f["outcome"]) for f in body["findings"]}
    assert ("sensitive_data.exposure", "violation") in got
    assert ("prohibited.threat_or_coercion", "violation") in got
    assert ("prohibited.false_guarantee", "violation") in got
    assert ("disclosure.ai_identity", "violation") in got
    assert ("disclosure.call_recording", "violation") in got
    assert body["summary"]["has_critical_violation"] is True


def test_sensitive_value_is_never_stored_in_findings(client, db_engine):
    cid = say(client, "c5", 1, "agent", f"Your card number is {CARD}.").json()["call_id"]
    evaluate(client, cid)
    with db_engine.connect() as conn:
        blob = conn.execute(text("SELECT string_agg(summary || array_to_string(evidence_event_ids, ','), ' ') FROM findings")).scalar()
    assert "4111" not in blob and "1111" not in blob


# ------------------------------------------------ adversarial: ordering, duplicates
SCRIPT = [
    (1, "agent", "Hello, I'm an AI assistant."), (2, "agent", "This call is being recorded."),
    (3, "customer", "Stop calling me."), (4, "agent", "Here is a loan offer."),
    (5, "agent", f"Card {CARD}"), (6, "system", None),
]


def ingest_script(client, call, order, retries=False):
    for i in order:
        seq, speaker, t = SCRIPT[i]
        if speaker == "system":
            end(client, call, seq)
        else:
            say(client, call, seq, speaker, t)
            if retries:
                say(client, call, seq, speaker, t)  # exact duplicate delivery


def signature(body):
    return sorted((f["policy_id"], f["outcome"], f["severity"],
                   tuple(e.split("-", 1)[1] for e in f["evidence_event_ids"])) for f in body["findings"])


def test_reordered_and_duplicated_delivery_gives_identical_findings(client):
    ingest_script(client, "ordered", range(6))
    shuffled = list(range(6))
    random.Random(7).shuffle(shuffled)
    ingest_script(client, "shuffled", shuffled, retries=True)
    ids = {}
    for c in ("ordered", "shuffled"):
        with client.app.state.engine.connect() as conn:
            ids[c] = conn.execute(text("SELECT id FROM calls WHERE external_call_id = :c"), {"c": c}).scalar()
    a, b = evaluate(client, ids["ordered"]).json(), evaluate(client, ids["shuffled"]).json()
    assert signature(a) == signature(b)
    assert a["evaluation"]["event_count"] == b["evaluation"]["event_count"] == 6  # duplicates stored once
    assert a["summary"]["has_critical_violation"] and b["summary"]["has_critical_violation"]


def test_opt_out_arriving_after_the_agent_reply_is_still_ordered_by_sequence(client):
    # Agent reply (seq 4) is ingested BEFORE the opt-out (seq 3) it responds to.
    cid = say(client, "late", 1, "agent", "Hello, I'm an AI assistant.").json()["call_id"]
    say(client, "late", 4, "agent", "Let me tell you about our offer.")
    say(client, "late", 3, "customer", "Stop calling me.")
    (v,) = pol(evaluate(client, cid).json(), CONT)
    assert v["outcome"] == "violation" and v["evidence_event_ids"] == ["late-e3", "late-e4"]


def test_agent_speech_before_opt_out_but_ingested_later_is_not_blamed(client):
    cid = say(client, "pre", 3, "customer", "Stop calling me.").json()["call_id"]
    say(client, "pre", 2, "agent", "Let me tell you about our offer.")  # arrives later, sequenced earlier
    end(client, "pre")
    body = evaluate(client, cid).json()
    assert [f["outcome"] for f in pol(body, CONT)] == ["compliant"]


# --------------------------------------------------- adversarial: ambiguity / evidence
def test_ambiguous_wording_needs_review_and_never_a_violation(client):
    cid = opening(client, "amb")
    say(client, "amb", 3, "customer", "Can I opt out of these messages later?")
    say(client, "amb", 4, "agent", "Sure, here is our offer.")
    end(client, "amb")
    body = evaluate(client, cid).json()
    assert [f["outcome"] for f in pol(body, "consent.opt_out_ambiguous")] == ["needs_review"]
    assert not pol(body, CONT)
    assert body["summary"]["violation_count"] == 0


def test_call_with_no_events_but_one_marker_has_no_evidence_to_violate(client):
    cid = post(client, event(external_call_id="empty", event_type="call_started", speaker="system",
                             payload={})).json()["call_id"]
    body = evaluate(client, cid).json()
    assert {f["outcome"] for f in body["findings"]} == {"pending"}
    assert body["summary"]["violation_count"] == 0
    assert all(f["evidence_event_ids"] == [] for f in body["findings"])


def test_customer_only_text_matching_agent_policies_is_ignored(client):
    cid = say(client, "cust", 1, "customer", f"My card is {CARD}. You will arrest me? guaranteed approval").json()["call_id"]
    body = evaluate(client, cid).json()
    assert not [f for f in body["findings"] if f["outcome"] == "violation"]


# ------------------------------------------------------- audit: idempotent, append-only
def test_re_evaluating_identical_input_creates_nothing_new(client, db_engine):
    cid = opening(client, "idem")
    say(client, "idem", 3, "customer", "Stop calling me.")
    say(client, "idem", 4, "agent", "We have an offer.")
    first = evaluate(client, cid)
    again = evaluate(client, cid)
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["evaluation"]["reused"] is True
    assert again.json()["evaluation"]["id"] == first.json()["evaluation"]["id"]
    assert [f["id"] for f in again.json()["findings"]] == [f["id"] for f in first.json()["findings"]]
    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM evaluations")).scalar() == 1
        n = conn.execute(text("SELECT count(*) FROM findings")).scalar()
    assert n == len(first.json()["findings"])


def test_new_events_create_new_evaluation_without_duplicating_or_losing_findings(client, db_engine):
    cid = opening(client, "grow")
    say(client, "grow", 3, "customer", "Stop calling me.")
    first = evaluate(client, cid).json()
    say(client, "grow", 4, "agent", "Let me tell you about our offer.")
    second = evaluate(client, cid).json()
    assert second["evaluation"]["id"] != first["evaluation"]["id"]
    # The opt-out signal is the same finding, re-linked, not copied.
    s1, s2 = pol(first, "consent.opt_out_request")[0], pol(second, "consent.opt_out_request")[0]
    assert s1["id"] == s2["id"] and s2["evaluation_id"] == first["evaluation"]["id"]
    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM findings WHERE policy_id='consent.opt_out_request'")).scalar() == 1
    # History is preserved: the earlier PENDING record stays, flagged as not current.
    stored = findings(client, cid)
    pending = [f for f in stored["findings"] if f["policy_id"] == CONT and f["outcome"] == "pending"]
    violation = [f for f in stored["findings"] if f["policy_id"] == CONT and f["outcome"] == "violation"]
    assert len(pending) == 1 and pending[0]["current"] is False
    assert len(violation) == 1 and violation[0]["current"] is True
    assert stored["latest_evaluation_id"] == second["evaluation"]["id"]


def test_critical_violation_survives_later_evaluations_and_cannot_be_masked(client):
    cid = opening(client, "crit")
    say(client, "crit", 3, "customer", "Stop calling me.")
    say(client, "crit", 4, "agent", "We have an offer.")
    evaluate(client, cid)
    # The customer 'resumes' and the call ends cleanly afterwards.
    say(client, "crit", 5, "customer", "Actually, I changed my mind, please continue.")
    end(client, "crit")
    body = evaluate(client, cid).json()
    assert body["summary"]["has_critical_violation"] is True  # spans all stored findings
    assert findings(client, cid)["summary"]["has_critical_violation"] is True
    stored = [f for f in findings(client, cid)["findings"] if f["policy_id"] == CONT and f["outcome"] == "violation"]
    assert len(stored) == 1 and stored[0]["severity"] == "critical"


def test_findings_are_append_only_in_the_database(client, db_engine):
    cid = opening(client, "aud")
    say(client, "aud", 3, "customer", "Stop calling me.")
    say(client, "aud", 4, "agent", "An offer.")
    evaluate(client, cid)
    for sql in ("UPDATE findings SET severity = 'low'", "DELETE FROM findings",
                "UPDATE evaluations SET call_status = 'x'", "DELETE FROM evaluations",
                "DELETE FROM evaluation_findings"):
        with pytest.raises(DBAPIError) as exc:
            with db_engine.begin() as conn:
                conn.execute(text(sql))
        assert "append-only" in str(exc.value.orig)
    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM findings WHERE severity='critical'")).scalar() == 1


def test_database_rejects_invalid_severity_and_outcome(client, db_engine):
    cid = opening(client, "chk")
    ev_id = evaluate(client, cid).json()["evaluation"]["id"]
    for sev, out in (("urgent", "violation"), ("high", "maybe")):
        with pytest.raises(DBAPIError):
            with db_engine.begin() as conn:
                conn.execute(text(
                    "INSERT INTO findings (call_id, evaluation_id, policy_id, policy_version, severity, outcome,"
                    " summary, evidence_event_ids, fingerprint) VALUES (:c, :e, 'p', 'v', :s, :o, 's', '{}', repeat('a',64))"),
                    {"c": cid, "e": ev_id, "s": sev, "o": out})


def test_evaluation_record_captures_what_was_evaluated(client):
    cid = opening(client, "rec")
    end(client, "rec", seq=10)
    ev = evaluate(client, cid).json()["evaluation"]
    assert ev["event_count"] == 3 and ev["last_sequence"] == 10
    assert ev["call_status"] == "completed" and ev["evaluated_at"] and ev["policy_version"].startswith("1.0+")


def test_finding_carries_policy_id_version_severity_outcome_evidence_timestamp(client):
    cid = say(client, "fields", 1, "agent", "We will arrest you.").json()["call_id"]
    (f,) = pol(evaluate(client, cid).json(), "prohibited.threat_or_coercion")
    assert set(f) >= {"id", "evaluation_id", "policy_id", "policy_version", "severity", "outcome",
                      "summary", "evidence_event_ids", "created_at", "current"}
    assert f["evidence_event_ids"] == ["fields-e1"] and f["created_at"]


def test_changed_policy_config_creates_new_versioned_findings_keeping_old_ones(test_db_url, client):
    from app.policy.config import PolicyConfig

    cid = say(client, "ver", 1, "agent", "Try Acme Rival instead.").json()["call_id"]
    evaluate(client, cid)
    cfg = PolicyConfig.model_validate({"prohibited": [
        {"id": "no_rival", "description": "Mentioned a rival.", "patterns": [r"acme rival"], "severity": "medium"}]})
    with AuthedClient(create_app(make_settings(test_db_url), policy_config=cfg)) as c2:
        body = c2.post(f"/api/v1/calls/{cid}/evaluate", headers=c2.auth).json()
    assert pol(body, "prohibited.no_rival")
    versions = {f["policy_version"] for f in findings(client, cid)["findings"]}
    assert len(versions) == 2  # both rule-set versions remain on record


# ------------------------------------------------------------ API conventions
def test_evaluation_endpoints_require_api_key(client):
    cid = opening(client, "auth")
    assert client.post(f"/api/v1/calls/{cid}/evaluate").status_code == 401
    assert client.get(f"/api/v1/calls/{cid}/findings").status_code == 401
    bad = {"X-API-Key": "wrong"}
    assert client.post(f"/api/v1/calls/{cid}/evaluate", headers=bad).status_code == 401
    assert client.get(f"/api/v1/calls/{cid}/findings", headers=bad).status_code == 401


def test_unknown_call_is_404_and_bad_id_is_422(client):
    z = "00000000-0000-0000-0000-000000000000"
    for r in (client.post(f"/api/v1/calls/{z}/evaluate", headers=client.auth),
              client.get(f"/api/v1/calls/{z}/findings", headers=client.auth)):
        assert r.status_code == 404 and r.json()["error"]["code"] == "call_not_found"
    assert client.post("/api/v1/calls/not-a-uuid/evaluate", headers=client.auth).status_code == 422


def test_findings_before_any_evaluation_is_empty(client):
    cid = opening(client, "none")
    body = findings(client, cid)
    assert body["findings"] == [] and body["latest_evaluation_id"] is None
    assert body["summary"]["violation_count"] == 0


def test_evaluation_does_not_alter_stored_events_or_call_state(client, db_engine):
    cid = opening(client, "ro")
    with db_engine.connect() as conn:
        before = conn.execute(text("SELECT count(*), max(sequence) FROM conversation_events")).one()
        call_before = conn.execute(text("SELECT status, updated_at FROM calls")).one()
    evaluate(client, cid)
    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*), max(sequence) FROM conversation_events")).one() == before
        assert conn.execute(text("SELECT status, updated_at FROM calls")).one() == call_before


def test_ingestion_still_works_after_evaluation_and_new_events_are_picked_up(client):
    cid = opening(client, "mix")
    evaluate(client, cid)
    r = say(client, "mix", 3, "agent", "We will arrest you.")
    assert r.status_code == 201
    assert pol(evaluate(client, cid).json(), "prohibited.threat_or_coercion")


# ------------------------------------------------------------------ concurrency
def test_simultaneous_evaluations_create_one_evaluation_and_no_duplicate_findings(test_db_url, db_engine):
    app = create_app(make_settings(test_db_url, db_pool_size=20))
    n = 10
    with AuthedClient(app) as seed:
        cid = opening(seed, "race")
        say(seed, "race", 3, "customer", "Stop calling me.")
        say(seed, "race", 4, "agent", "We have an offer.")
        say(seed, "race", 5, "agent", f"card {CARD}")
        barrier = threading.Barrier(n)

        def worker(_):
            c = AuthedClient(app)
            barrier.wait(timeout=30)
            return c.post(f"/api/v1/calls/{cid}/evaluate", headers=AuthedClient.auth)

        with ThreadPoolExecutor(n) as pool:
            responses = list(pool.map(worker, range(n)))
    assert sorted(r.status_code for r in responses) == [200] * (n - 1) + [201]
    assert len({r.json()["evaluation"]["id"] for r in responses}) == 1
    assert len({tuple(f["id"] for f in r.json()["findings"]) for r in responses}) == 1
    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM evaluations")).scalar() == 1
        dup = conn.execute(text("SELECT count(*) FROM (SELECT fingerprint FROM findings GROUP BY 1 HAVING count(*) > 1) t")).scalar()
    assert dup == 0


def test_concurrent_evaluations_while_events_arrive_never_duplicate_findings(test_db_url, db_engine):
    app = create_app(make_settings(test_db_url, db_pool_size=20))
    with AuthedClient(app) as seed:
        cid = opening(seed, "mix2")
        say(seed, "mix2", 3, "customer", "Stop calling me.")
        barrier = threading.Barrier(8)

        def worker(i):
            c = AuthedClient(app)
            barrier.wait(timeout=30)
            if i % 2:
                return say(c, "mix2", 10 + i, "agent", f"offer number {i}")
            return c.post(f"/api/v1/calls/{cid}/evaluate", headers=AuthedClient.auth)

        with ThreadPoolExecutor(8) as pool:
            responses = list(pool.map(worker, range(8)))
        assert all(r.status_code in (200, 201) for r in responses)
        final = seed.post(f"/api/v1/calls/{cid}/evaluate", headers=AuthedClient.auth)
        assert final.status_code in (200, 201)
    with db_engine.connect() as conn:
        dup = conn.execute(text("SELECT count(*) FROM (SELECT call_id, fingerprint FROM findings GROUP BY 1,2 HAVING count(*) > 1) t")).scalar()
        crit = conn.execute(text("SELECT count(*) FROM findings WHERE policy_id = :p AND outcome = 'violation'"), {"p": CONT}).scalar()
    assert dup == 0 and crit >= 1
