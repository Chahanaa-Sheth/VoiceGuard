"""Centralized configuration.

All settings are read from environment variables prefixed with ``VOICEGUARD_``
(or from a ``.env`` file in the repository root). Defaults are safe for local
development: loopback binding, a local-only Postgres URL, and ingestion
authentication that fails closed until an API key is configured.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/app/config.py -> repository root. Resolved absolutely so the .env file
# is found regardless of the directory uvicorn/pytest/alembic is started from.
REPO_ROOT = Path(__file__).resolve().parents[2]

# Room for the non-payload event fields in the raw request body.
REQUEST_ENVELOPE_ALLOWANCE_BYTES = 16 * 1024

DEFAULT_DATABASE_URL = (
    "postgresql+psycopg://voiceguard:voiceguard_dev@127.0.0.1:5433/voiceguard"
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VOICEGUARD_",
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "VoiceGuard"
    app_version: str = "0.3.0"
    environment: str = "local"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"
    # Bind to loopback by default so a dev server is not exposed on the network.
    host: str = "127.0.0.1"
    port: int = 8000

    # --- Database -----------------------------------------------------------
    # repr=False keeps the credentials out of accidental Settings dumps.
    database_url: str = Field(default=DEFAULT_DATABASE_URL, repr=False)
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=5, ge=0)
    db_pool_timeout_seconds: float = Field(default=5.0, gt=0)
    db_connect_timeout_seconds: int = Field(default=5, ge=1)
    db_statement_timeout_ms: int = Field(default=5000, ge=1)
    db_lock_timeout_ms: int = Field(default=5000, ge=1)

    # Optional JSON file overriding the built-in policy rules (see docs/architecture.md).
    policy_file: str | None = None

    # --- Ingestion ----------------------------------------------------------
    # Minimal development credential. None means "not configured": protected
    # endpoints then refuse every request (fail closed) with a 503.
    api_key: SecretStr | None = Field(default=None, repr=False)
    # Upper bound on the serialized JSON ``payload`` of a single event.
    max_payload_bytes: int = Field(default=64 * 1024, ge=1)

    @property
    def max_request_body_bytes(self) -> int:
        """Cap on the raw HTTP request body, enforced before buffering.

        The payload limit applies to canonical JSON. A client may legally send
        it with \\uXXXX escapes (up to 6 bytes per character), so the raw cap is
        6x the payload limit plus room for the other event fields.
        """
        return self.max_payload_bytes * 6 + REQUEST_ENVELOPE_ALLOWANCE_BYTES

    @field_validator("api_key", mode="before")
    @classmethod
    def _blank_api_key_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings (cached)."""
    return Settings()
