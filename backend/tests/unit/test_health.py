import pytest
from fastapi.testclient import TestClient

from app import main
from app.main import create_app
from tests.unit.conftest import make_settings


@pytest.mark.parametrize("prefix", ["", "/api/v1"])
def test_health_is_independent_of_database(client, prefix):
    # The configured database is unreachable; /health must still be 200.
    r = client.get(f"{prefix}/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": client.app.version}


@pytest.mark.parametrize("prefix", ["", "/api/v1"])
def test_ready_ok_when_database_check_passes(client, monkeypatch, prefix):
    monkeypatch.setattr(main, "check_database", lambda engine: True)
    r = client.get(f"{prefix}/ready")
    assert r.status_code == 200
    assert r.json() == {"status": "ready"}


def test_ready_503_when_database_check_fails(client, monkeypatch):
    monkeypatch.setattr(main, "check_database", lambda engine: False)
    r = client.get("/ready")
    assert r.status_code == 503
    assert r.json() == {"status": "not_ready"}


def test_ready_503_before_startup(monkeypatch):
    monkeypatch.setattr(main, "check_database", lambda engine: True)
    c = TestClient(create_app(make_settings()))  # lifespan not started
    assert c.get("/ready").status_code == 503


def test_ready_503_against_unreachable_database(client):
    # Real check_database against a dead port: no mocking.
    assert client.get("/ready").status_code == 503


def test_startup_and_shutdown_toggle_ready_flag():
    app = create_app(make_settings())
    with TestClient(app):
        assert app.state.ready is True
    assert app.state.ready is False


def test_app_creation_opens_no_connection():
    # Would raise/hang if create_app tried to connect to the dead port.
    create_app(make_settings())
