"""The outermost middleware: requests whose addressing headers no client sends go no further."""

from __future__ import annotations

import re

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

# A DNS name, an IPv4 address or a bracketed IPv6 address, with an optional port. Anything else could
# change the path or query of an address rebuilt from this header.
_HOST = re.compile(rb"(?:[A-Za-z0-9._-]{1,253}|\[[0-9A-Fa-f:.]{2,45}\])(?::[0-9]{1,5})?")
# Players and browsers ask for one range. Parsing cost grows with the square of a long list.
_MAX_RANGE_BYTES = 256


class RequestShapeGuard:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        headers = scope.get("headers") or []
        hosts = [value for name, value in headers if name.lower() == b"host"]
        if len(hosts) > 1 or (hosts and _HOST.fullmatch(hosts[0]) is None):
            if scope["type"] == "websocket":
                await receive()
                await send({"type": "websocket.close", "code": 1008})
                return
            await PlainTextResponse(
                "Bad Request", status_code=400, headers={"Cache-Control": "private, no-store"},
            )(scope, receive, send)
            return
        if any(name.lower() == b"range" and len(value) > _MAX_RANGE_BYTES for name, value in headers):
            # A server may ignore Range; the whole file is then the correct answer.
            scope = {**scope, "headers": [item for item in headers if item[0].lower() != b"range"]}
        await self.app(scope, receive, send)
