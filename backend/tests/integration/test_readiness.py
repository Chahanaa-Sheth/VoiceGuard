import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.integration.conftest import make_settings


@pytest.mark.parametrize("prefix", ["", "/api/v1"])
def test_ready_200_with_real_database(client, prefix):
    r = client.get(f"{prefix}/ready")
    assert r.status_code == 200
    assert r.json() == {"status": "ready"}


def test_ready_503_but_health_200_when_database_unreachable():
    dead = "postgresql+psycopg://u:p@127.0.0.1:1/none"
    with TestClient(create_app(make_settings(dead, db_connect_timeout_seconds=1))) as c:
        assert c.get("/health").status_code == 200
        r = c.get("/ready")
        assert r.status_code == 503
        assert r.json() == {"status": "not_ready"}
