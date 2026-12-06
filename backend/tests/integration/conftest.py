"""Integration test infrastructure: real PostgreSQL + real Alembic migrations.

If PostgreSQL is unreachable the whole run aborts with a clear message. It never
silently skips. The target database must be named ``*_test``: the schema is
dropped and recreated at session start.
"""

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from app.config import REPO_ROOT, Settings
from app.main import create_app
from tests.integration.db_guard import UnsafeTestDatabaseError, ensure_safe_test_database

BACKEND_DIR = Path(__file__).resolve().parents[2]
FALLBACK_URL = "postgresql+psycopg://voiceguard:voiceguard_dev@127.0.0.1:5433/voiceguard_test"
API_KEY = "integration-test-key"


def pytest_collection_modifyitems(items):
    for item in items:
        if "tests/integration" in str(item.fspath).replace("\\", "/"):
            item.add_marker(pytest.mark.integration)


def _test_url() -> str:
    return (
        os.environ.get("VOICEGUARD_TEST_DATABASE_URL")
        or dotenv_values(REPO_ROOT / ".env").get("VOICEGUARD_TEST_DATABASE_URL")
        or FALLBACK_URL
    )


@pytest.fixture(scope="session")
def test_db_url() -> str:
    return _test_url()


def alembic_config(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.attributes["url"] = url
    return cfg


@pytest.fixture(scope="session", autouse=True)
def migrated_database(test_db_url):
    # Guard first: nothing (not even a connection) happens before this passes.
    try:
        ensure_safe_test_database(test_db_url)
    except UnsafeTestDatabaseError as exc:
        pytest.exit(str(exc), returncode=2)
    url = make_url(test_db_url)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": url.database}
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    except SQLAlchemyError as exc:
        pytest.exit(
            "PostgreSQL is not reachable for integration tests "
            f"({url.render_as_string(hide_password=True)}): {type(exc).__name__}.\n"
            "Start it with:  docker compose up -d --wait db\n"
            "Integration tests are required and are never skipped.",
            returncode=2,
        )
    finally:
        admin.dispose()

    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    command.upgrade(alembic_config(test_db_url), "head")  # real migrations
    yield


@pytest.fixture(scope="session")
def db_engine(test_db_url, migrated_database):
    engine = create_engine(test_db_url)
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def clean_tables(db_engine):
    with db_engine.begin() as conn:
        # TRUNCATE does not fire the append-only row triggers.
        conn.execute(text("TRUNCATE calls, conversation_events RESTART IDENTITY CASCADE"))
    yield


def make_settings(url: str, **overrides) -> Settings:
    values = {"database_url": url, "api_key": API_KEY, "db_pool_size": 20, **overrides}
    return Settings(_env_file=None, **values)


@pytest.fixture
def settings(test_db_url) -> Settings:
    return make_settings(test_db_url)


class AuthedClient(TestClient):
    auth = {"X-API-Key": API_KEY}


@pytest.fixture
def client(settings):
    with AuthedClient(create_app(settings)) as c:
        yield c
