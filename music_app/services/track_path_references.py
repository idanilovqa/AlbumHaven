"""The edge where library file paths become opaque track references for anyone who may not read paths.

COL-07 (owner, 2026-11-29): a member sees no library path anywhere and receives none. Server code and path
readers keep working with paths. For everyone else every JSON and HTML response leaves through
`publish_track_references`, which replaces each string that is a library path with a reference that names
the same file in every response (so the player and the lists still agree) and reveals nothing but the file's
extension (formats). Every request (query string, JSON body, WebSocket text frame) passes through
`resolve_track_references`, which turns such references back into paths, so playback, waveforms and
listens keep working. A reference is an AES-SIV encryption of the path under a key derived from the
server's auth HMAC secret: it cannot be read, guessed or forged.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterable
import hashlib
import hmac
import json
from pathlib import Path, PureWindowsPath
import re
from urllib.parse import parse_qsl, urlencode

from cryptography.hazmat.primitives.ciphers.aead import AESSIV
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection, Request

PREFIX = "ahtrack1."
_KEY_DOMAIN = b"album-haven.track-path-reference.v1"
_REFERENCE = re.compile(r"ahtrack1\.([A-Za-z0-9_-]{22,})(?:\.[A-Za-z0-9]{1,8})?")
_JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')
# Windows drive or UNC paths, in JSON (`\\` escaped) or plain text.
_WINDOWS_PATH_MARKER = re.compile(r'[A-Za-z]:(?:\\\\|/)|\\\\\\\\')
_EXTENSION = re.compile(r"\.([A-Za-z0-9]{1,8})$")
_REWRITTEN_CONTENT_TYPES = ("application/json", "text/html")
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class TrackPathReferences:
    def __init__(self, secret: str):
        if not isinstance(secret, str) or len(secret.encode("utf-8")) < 32:
            raise ValueError("Track path references need the server's auth HMAC secret.")
        self._siv = AESSIV(hmac.new(secret.encode("utf-8"), _KEY_DOMAIN, hashlib.sha512).digest())

    def reference(self, path: str) -> str:
        sealed = base64.urlsafe_b64encode(self._siv.encrypt(path.encode("utf-8"), None)).decode().rstrip("=")
        extension = _EXTENSION.search(PureWindowsPath(path).name)
        return PREFIX + sealed + (f".{extension.group(1).lower()}" if extension else "")

    def path(self, reference: str) -> str | None:
        match = _REFERENCE.fullmatch(reference)
        if match is None:
            return None
        sealed = match.group(1)
        try:
            return self._siv.decrypt(base64.urlsafe_b64decode(sealed + "=" * (-len(sealed) % 4)), None).decode("utf-8")
        except Exception:
            return None


def _is_library_path(value: str, posix_roots: Callable[[], tuple[str, ...]]) -> bool:
    if len(value) < 4:
        return False
    if re.match(r"[A-Za-z]:[\\/]", value) or value.startswith("\\\\"):
        return True
    return value.startswith("/") and any(
        value == root or value.startswith(root.rstrip("/") + "/") for root in posix_roots())


def publish_track_references(
    text: str, references: TrackPathReferences, posix_roots: Callable[[], tuple[str, ...]],
) -> str:
    """`text` (JSON or HTML) with every JSON string that is a library path replaced by its reference."""
    roots_needed = _WINDOWS_PATH_MARKER.search(text) is None
    if roots_needed and not any(f'"{root}' in text for root in posix_roots()):
        return text

    def replace(match: re.Match) -> str:
        literal = match.group(0)
        if "\\" not in literal and "/" not in literal:
            return literal
        try:
            value = json.loads(literal)
        except ValueError:
            return literal
        if not isinstance(value, str) or not _is_library_path(value, posix_roots):
            return literal
        return json.dumps(references.reference(value))

    return _JSON_STRING.sub(replace, text)


def resolve_track_references(text: str, references: TrackPathReferences) -> str:
    """A JSON text with every string that is a reference replaced by the path it names."""
    if PREFIX not in text:
        return text

    def replace(match: re.Match) -> str:
        literal = match.group(0)
        if PREFIX not in literal:
            return literal
        try:
            value = json.loads(literal)
        except ValueError:
            return literal
        path = references.path(value) if isinstance(value, str) else None
        return json.dumps(path) if path is not None else literal

    return _JSON_STRING.sub(replace, text)


def resolve_query_references(query_string: bytes, references: TrackPathReferences) -> bytes:
    if PREFIX.encode() not in query_string:
        return query_string
    pairs = parse_qsl(query_string.decode("latin-1"), keep_blank_values=True)
    return urlencode([(key, references.path(value) or value) for key, value in pairs]).encode("latin-1")


def _header(headers: Iterable[tuple[bytes, bytes]], name: bytes) -> str:
    return next((value.decode("latin-1") for key, value in headers if key.lower() == name), "")


def _with_length(headers: list[tuple[bytes, bytes]], length: int) -> list[tuple[bytes, bytes]]:
    return [(key, value) for key, value in headers if key.lower() != b"content-length"] + [
        (b"content-length", str(length).encode("latin-1"))
    ]


class TrackPathReferenceBoundary:
    """Pure ASGI middleware over every HTTP request and response and WebSocket frame the client sends;
    installed inside the private route boundary, where the actor is resolved."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        app = scope["app"]
        references = _references(scope)
        if references is None:
            await self.app(scope, receive, send)
            return
        query = scope.get("query_string") or b""
        resolved_query = resolve_query_references(query, references)
        if resolved_query is not query:
            scope = {**scope, "query_string": resolved_query}
        if scope["type"] == "websocket":
            client_receive = receive

            async def receive():
                message = await client_receive()
                if message.get("type") == "websocket.receive" and isinstance(message.get("text"), str):
                    message = {**message, "text": resolve_track_references(message["text"], references)}
                return message

            await self.app(scope, receive, send)
            return

        headers = list(scope.get("headers") or [])
        if scope["method"] in _BODY_METHODS and "application/json" in _header(headers, b"content-type").lower():
            chunks = []
            while True:
                message = await receive()
                if message["type"] != "http.request":
                    break
                chunks.append(message.get("body", b""))
                if not message.get("more_body"):
                    break
            body = b"".join(chunks)
            text = body.decode("utf-8", errors="surrogateescape")
            resolved = resolve_track_references(text, references)
            if resolved is not text:
                body = resolved.encode("utf-8", errors="surrogateescape")
                scope = {**scope, "headers": _with_length(headers, len(body))}
            replayed = False
            client_receive = receive

            async def receive():
                nonlocal replayed
                if replayed:
                    return await client_receive()
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}

        start = None
        response_chunks: list[bytes] = []

        async def send_published(message):
            nonlocal start
            if message["type"] == "http.response.start":
                message_headers = list(message.get("headers") or [])
                content_type = _header(message_headers, b"content-type").lower()
                if content_type.startswith(_REWRITTEN_CONTENT_TYPES) and not _header(
                        message_headers, b"content-encoding") and not await _reads_paths(scope):
                    start = message
                    return
                await send(message)
                return
            if start is None or message["type"] != "http.response.body":
                await send(message)
                return
            response_chunks.append(message.get("body", b""))
            if message.get("more_body"):
                return
            body = b"".join(response_chunks)
            text = body.decode("utf-8", errors="surrogateescape")
            published = await run_in_threadpool(
                publish_track_references, text, references, lambda: _posix_roots(app))
            response_headers = list(start.get("headers") or [])
            if published is not text:
                body = published.encode("utf-8", errors="surrogateescape")
                response_headers = _with_length(response_headers, len(body))
            await send({**start, "headers": response_headers})
            await send({"type": "http.response.body", "body": body, "more_body": False})

        await self.app(scope, receive, send_published)


def _references(scope) -> TrackPathReferences | None:
    from music_app.services.current_actor_asgi import _policy_config

    app = scope["app"]
    cached = getattr(app.state, "track_path_references", None)
    if cached is not None:
        return cached
    # The first request after start-up may be a WebSocket; `Request` accepts only http scopes.
    secret = (_policy_config(HTTPConnection(scope)).get("hmac") or {}).get("secret")
    try:
        app.state.track_path_references = TrackPathReferences(secret)
    except ValueError:
        return None
    return app.state.track_path_references


async def _reads_paths(scope) -> bool:
    """Whether the request's actor may read library paths; anyone who cannot be resolved may not."""
    from music_app.services.current_actor_asgi import current_actor_from_request
    from music_app.services.policy_asgi import allowed_actions_for_request

    request = Request(scope)
    try:
        if getattr(request.state, "current_actor", None) is None:
            await current_actor_from_request(request)
        return bool(allowed_actions_for_request(request, ("library.paths.read",)).as_payload().get("library.paths.read"))
    except Exception:
        return False


def _posix_roots(app) -> tuple[str, ...]:
    from music_app.services.library_roots import configured_library_root_paths_snapshot

    try:
        roots = configured_library_root_paths_snapshot(app.state.config)
    except Exception:
        return ()
    return tuple(str(Path(root)).replace("\\", "/") for root in roots if str(root).startswith("/"))
