import os

import pytest

from app.config import DEFAULT_DATABASE_URL, Settings


@pytest.fixture(autouse=True)
def clean_voiceguard_env(monkeypatch):
    """Settings(_env_file=None) skips the .env file but still reads OS environment
    variables. Remove every VOICEGUARD_* variable (whatever the developer's shell
    exports, e.g. a 5434 database URL) so these tests see genuinely clean settings.
    monkeypatch restores them afterwards. Tests below set what they need themselves."""
    for name in [n for n in os.environ if n.startswith("VOICEGUARD_")]:
        monkeypatch.delenv(name, raising=False)



def test_defaults_are_local_and_fail_closed():
    s = Settings(_env_file=None)
    assert s.host == "127.0.0.1"
    assert s.database_url == DEFAULT_DATABASE_URL
    assert "127.0.0.1:5433" in s.database_url
    assert s.api_key is None
    assert s.max_payload_bytes == 64 * 1024


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("VOICEGUARD_API_V1_PREFIX", "/api/v2")
    monkeypatch.setenv("VOICEGUARD_MAX_PAYLOAD_BYTES", "1024")
    monkeypatch.setenv("VOICEGUARD_API_KEY", "abc")
    s = Settings(_env_file=None)
    assert s.api_v1_prefix == "/api/v2"
    assert s.max_payload_bytes == 1024
    assert s.api_key.get_secret_value() == "abc"


def test_blank_api_key_means_unset(monkeypatch):
    monkeypatch.setenv("VOICEGUARD_API_KEY", "   ")
    assert Settings(_env_file=None).api_key is None


def test_secrets_not_in_repr():
    s = Settings(_env_file=None, api_key="super-secret-key", database_url="postgresql+psycopg://u:hunter2@h/d")
    text = repr(s) + str(s)
    assert "super-secret-key" not in text
    assert "hunter2" not in text
