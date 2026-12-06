"""Atomicity and failure handling."""

import logging

import pytest
from sqlalchemy import text

from app.main import create_app
from app.services import ingestion
from tests.integration.conftest import AuthedClient, make_settings
from tests.integration.helpers import event, post

SECRET = "SECRET-TRANSCRIPT-DO-NOT-LEAK"


def counts(db_engine):
    with db_engine.connect() as conn:
        return (
            conn.execute(text("SELECT count(*) FROM calls")).scalar(),
            conn.execute(text("SELECT count(*) FROM conversation_events")).scalar(),
        )


def _raise(message):
    def boom(*args, **kwargs):
        raise RuntimeError(message)

    return boom


def test_failure_after_call_upsert_rolls_back_the_call(test_db_url, db_engine, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(ingestion, "_insert_event", _raise("insert failed"))
    with AuthedClient(create_app(make_settings(test_db_url)), raise_server_exceptions=False) as c:
        r = post(c, event(payload={"text": SECRET}))
    assert r.status_code == 500
    assert r.json() == {"error": {"code": "internal_error", "message": "Internal server error"}}
    assert SECRET not in r.text
    assert counts(db_engine) == (0, 0)  # the call upsert did not survive
    assert SECRET not in caplog.text


def test_failure_after_event_insert_rolls_back_event_and_call(test_db_url, db_engine, monkeypatch):
    monkeypatch.setattr(ingestion, "_apply_lifecycle", _raise("lifecycle failed"))
    with AuthedClient(create_app(make_settings(test_db_url)), raise_server_exceptions=False) as c:
        r = post(c, event(event_type="call_ended"))
    assert r.status_code == 500
    assert counts(db_engine) == (0, 0)


def test_failed_request_can_be_retried_successfully(test_db_url, db_engine, monkeypatch):
    body = event()
    with monkeypatch.context() as m:
        m.setattr(ingestion, "_apply_lifecycle", _raise("x"))
        with AuthedClient(create_app(make_settings(test_db_url)), raise_server_exceptions=False) as c:
            assert post(c, body, key="k").status_code == 500
    with AuthedClient(create_app(make_settings(test_db_url))) as c:
        assert post(c, body, key="k").status_code == 201
    assert counts(db_engine) == (1, 1)


def test_database_down_returns_503_without_details():
    dead = "postgresql+psycopg://u:secretpw@127.0.0.1:1/none"
    with AuthedClient(create_app(make_settings(dead, db_connect_timeout_seconds=1))) as c:
        r = post(c, event(payload={"text": SECRET}))
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "database_unavailable"
    assert r.headers["retry-after"] == "1"
    for leaked in ("secretpw", "127.0.0.1", "psycopg", "SELECT", "INSERT", SECRET):
        assert leaked not in r.text


def test_statement_timeout_is_applied_to_connections(test_db_url):
    from sqlalchemy.exc import OperationalError

    from app.db.session import create_db_engine

    engine = create_db_engine(make_settings(test_db_url, db_statement_timeout_ms=300))
    with engine.connect() as conn:
        assert conn.execute(text("SHOW statement_timeout")).scalar() == "300ms"
        with pytest.raises(OperationalError):
            conn.execute(text("SELECT pg_sleep(3)"))
    engine.dispose()


def test_database_errors_do_not_embed_bound_parameters(test_db_url):
    from sqlalchemy.exc import DBAPIError

    from app.db.session import create_db_engine

    engine = create_db_engine(make_settings(test_db_url))
    with pytest.raises(DBAPIError) as exc:
        with engine.connect() as conn:
            conn.execute(text("SELECT :v::int"), {"v": SECRET})
    assert SECRET not in str(exc.value)
    engine.dispose()
