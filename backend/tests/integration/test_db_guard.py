"""Negative tests: the suite must refuse to touch a database not named *_test."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from tests.integration.db_guard import UnsafeTestDatabaseError, ensure_safe_test_database

BACKEND_DIR = Path(__file__).resolve().parents[2]
BASE = "postgresql+psycopg://u:p@127.0.0.1:5433/"


@pytest.mark.parametrize("name", ["voiceguard_test", "x_test", "my_app_test"])
def test_guard_accepts_test_database_names(name):
    assert ensure_safe_test_database(BASE + name) == name


@pytest.mark.parametrize(
    "name",
    ["voiceguard", "postgres", "test", "voiceguard_test_backup", "voiceguard_testing",
     "production", "_test", "VOICEGUARD_TEST_x", ""],
)
def test_guard_refuses_other_names(name):
    with pytest.raises(UnsafeTestDatabaseError):
        ensure_safe_test_database(BASE + name)


def test_guard_refuses_url_without_a_database():
    with pytest.raises(UnsafeTestDatabaseError):
        ensure_safe_test_database("postgresql+psycopg://u:p@127.0.0.1:5433")


def test_real_run_against_non_test_database_aborts_and_leaves_it_intact(test_db_url):
    """End to end: launch a real pytest session pointed at a non-_test database.

    It must exit with code 2 and must not drop or modify anything there. A scratch
    database is created for this, so the developer's real databases are not at risk.
    """
    url = make_url(test_db_url)
    scratch = "voiceguard_guard_scratch"  # deliberately NOT ending in _test
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{scratch}"'))
        conn.execute(text(f'CREATE DATABASE "{scratch}"'))
    victim = create_engine(url.set(database=scratch))
    try:
        with victim.begin() as conn:
            conn.execute(text("CREATE TABLE precious (v int)"))
            conn.execute(text("INSERT INTO precious VALUES (42)"))

        env = {**os.environ,
               "VOICEGUARD_TEST_DATABASE_URL": url.set(database=scratch).render_as_string(hide_password=False)}
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/integration/test_readiness.py", "-q", "-p", "no:cacheprovider"],
            cwd=BACKEND_DIR, env=env, capture_output=True, text=True, timeout=120,
        )
        assert proc.returncode == 2, proc.stdout + proc.stderr
        assert "must end with '_test'" in proc.stdout + proc.stderr

        with victim.connect() as conn:  # the scratch database is untouched
            assert conn.execute(text("SELECT v FROM precious")).scalar() == 42
            assert conn.execute(text("SELECT count(*) FROM pg_tables WHERE tablename = 'calls'")).scalar() == 0
    finally:
        victim.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{scratch}"'))
        admin.dispose()
