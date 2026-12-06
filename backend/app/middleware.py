"""Request body size limit, enforced before the body is buffered.

A pure ASGI middleware (not ``BaseHTTPMiddleware``) so it sees the raw receive
stream:

* A declared ``Content-Length`` over the limit is rejected immediately, without
  invoking the application or reading any body bytes.
* Without a (trustworthy) Content-Length, e.g. chunked uploads, bytes are counted
  as they arrive. When the running total passes the limit the 413 is sent right
  away and the application is told the client disconnected, so no more of the
  body is consumed. The application's own late response is discarded.

FastAPI converts any exception raised while reading the body into a generic 400,
which is why this responds directly instead of raising from ``receive``.

Request contents are never logged; only the limit and the byte count are.
"""

import json
import logging

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("voiceguard.limits")

_BODY = json.dumps(
    {"error": {"code": "payload_too_large", "message": "Request body is too large"}}
).encode()


class BodySizeLimitMiddleware:
    def __init__(self, app: ASGIApp, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        declared = _content_length(scope)
        if declared is not None and declared > self.max_body_bytes:
            logger.warning("rejected request: declared body %d > limit %d", declared, self.max_body_bytes)
            await _send_413(send)
            return

        received = 0
        rejected = False

        async def limited_receive() -> Message:
            nonlocal received, rejected
            if rejected:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body_bytes:
                    rejected = True
                    logger.warning(
                        "rejected request: streamed body exceeded limit %d", self.max_body_bytes
                    )
                    await _send_413(send)
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            if rejected:
                return  # the 413 has already been sent; drop the app's response
            await send(message)

        await self.app(scope, limited_receive, guarded_send)


def _content_length(scope: Scope) -> int | None:
    for name, value in scope["headers"]:
        if name == b"content-length":
            return int(value) if value.isdigit() else None
    return None


async def _send_413(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(_BODY)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": _BODY})
