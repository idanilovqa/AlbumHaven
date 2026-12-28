"""Headers that tell the browser what an answer of this app may never be used for."""

from __future__ import annotations

from collections.abc import Callable

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Receive, Scope, Send

# No other site may show the app in a frame, and markup that slipped into a page can neither move its
# relative addresses, nor send its forms elsewhere, nor start a plugin.
_PAGE_POLICY = "frame-ancestors 'self'; base-uri 'self'; form-action 'self'; object-src 'none'"
# An SVG opened by its own address is a document that could run scripts as this app.
_SVG_POLICY = "default-src 'none'; style-src 'unsafe-inline'; sandbox"


class ResponseProtection:
    """`hsts_seconds` is the operator's choice: a browser that saw it refuses plain HTTP and any certificate
    it does not trust for that whole host, so it is only for a server that always has a trusted one."""

    def __init__(self, app: ASGIApp, hsts_seconds: Callable[[], int]) -> None:
        self.app = app
        self.hsts_seconds = hsts_seconds

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def protected_send(message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                content_type = headers.get("content-type", "").lower()
                if content_type.startswith("text/html"):
                    headers.setdefault("Content-Security-Policy", _PAGE_POLICY)
                    headers.setdefault("Referrer-Policy", "same-origin")
                if not scope["path"].startswith("/static/"):
                    headers.setdefault("X-Content-Type-Options", "nosniff")
                    if content_type.startswith("image/svg"):
                        headers.setdefault("Content-Security-Policy", _SVG_POLICY)
                if seconds := self.hsts_seconds():
                    headers.setdefault("Strict-Transport-Security", f"max-age={seconds}")
            await send(message)

        await self.app(scope, receive, protected_send)
