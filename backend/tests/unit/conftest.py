import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

# Port 1 is never a PostgreSQL server: unit tests must not need a database, and
# any accidental connection attempt fails fast.
DEAD_DB_URL = "postgresql+psycopg://u:p@127.0.0.1:1/none"
API_KEY = "unit-test-key"


def make_settings(**overrides) -> Settings:
    values = {"database_url": DEAD_DB_URL, "api_key": API_KEY, **overrides}
    return Settings(_env_file=None, **values)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture
def auth() -> dict[str, str]:
    return {"X-API-Key": API_KEY}
