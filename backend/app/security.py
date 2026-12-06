"""Minimal development API-key authentication.

NOT production-grade authentication and NOT tenant isolation: one shared static
key grants access to every call. It exists to keep the ingestion endpoint from
being open by default.
"""

import hmac
from typing import Annotated

from fastapi import Depends, Header, Request

from app.errors import ApiError


def require_api_key(
    request: Request,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> None:
    configured = request.app.state.settings.api_key
    if configured is None:
        # Fail closed: an unconfigured server must not accept traffic.
        raise ApiError(
            503, "auth_not_configured", "API key authentication is not configured"
        )
    if x_api_key is None:
        raise ApiError(401, "unauthorized", "Missing or invalid API key")
    # Constant-time comparison on bytes (compare_digest rejects non-ASCII str).
    expected = configured.get_secret_value().encode("utf-8")
    if not hmac.compare_digest(x_api_key.encode("utf-8"), expected):
        raise ApiError(401, "unauthorized", "Missing or invalid API key")


ApiKeyAuth = Depends(require_api_key)
