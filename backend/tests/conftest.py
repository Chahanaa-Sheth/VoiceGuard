"""Suite-wide test isolation."""

import os

import pytest

# Read deliberately by the integration session fixtures to locate the test database.
_KEEP = {"VOICEGUARD_TEST_DATABASE_URL"}


@pytest.fixture(autouse=True)
def isolate_voiceguard_env(monkeypatch):
    """Settings(_env_file=None) skips the .env file but still reads OS environment
    variables, and test helpers only override some fields. Remove every other
    VOICEGUARD_* variable the developer's shell exports so results never depend on it.
    monkeypatch restores them after each test."""
    for name in [n for n in os.environ if n.startswith("VOICEGUARD_") and n not in _KEEP]:
        monkeypatch.delenv(name, raising=False)
