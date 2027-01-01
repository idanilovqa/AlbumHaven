"""Serve compressible static assets gzip-encoded from a content-checked cache."""
from __future__ import annotations

import gzip
import hashlib
import mimetypes
import os
import threading
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qsl

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.staticfiles import NotModifiedResponse, StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from music_app.services.http_compression import accepts_gzip
from music_app.services.runtime_asset_versions import INTERIM_VERSION_PREFIX, NAMED_IMAGES

_COMPRESSIBLE_MEDIA_TYPES = (
    "text/",
    "application/javascript",
    "application/json",
    "image/svg+xml",
)
_MIN_COMPRESS_BYTES = 1024
WARMUP_THREAD_NAME = "static-gzip-warmup"


def _is_compressible(media_type: str | None, size: int) -> bool:
    return size >= _MIN_COMPRESS_BYTES and (media_type or "").startswith(
        _COMPRESSIBLE_MEDIA_TYPES
    )


class _GzipCache:
    """Per-process gzip bodies, reused only while the file content is unchanged.

    The key is the file's content digest, not its size or timestamp, so
    same-size edits and restored timestamps still invalidate the entry.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._bodies: dict[str, tuple[bytes, bytes]] = {}
        self._warmed_roots: set[str] = set()

    def body(self, path: str) -> bytes:
        key = os.path.normcase(os.path.realpath(path))
        raw = Path(key).read_bytes()
        digest = hashlib.blake2b(raw, digest_size=16).digest()
        with self._lock:
            cached = self._bodies.get(key)
        if cached is not None and cached[0] == digest:
            return cached[1]
        body = gzip.compress(raw, compresslevel=6, mtime=0)
        with self._lock:
            self._bodies[key] = (digest, body)
        return body

    def warm(self, root: Path) -> None:
        for path in sorted(root.rglob("*")):
            try:
                if path.is_file() and _is_compressible(
                    mimetypes.guess_type(path.name)[0], path.stat().st_size
                ):
                    self.body(str(path))
            except OSError:
                continue

    def warm_in_background(self, root: Path) -> None:
        """Compress once per process so a cold first load never waits on gzip."""
        key = os.path.normcase(os.path.realpath(root))
        with self._lock:
            if key in self._warmed_roots:
                return
            self._warmed_roots.add(key)
        threading.Thread(
            target=self.warm,
            args=(root,),
            name=WARMUP_THREAD_NAME,
            daemon=True,
        ).start()


static_gzip_cache = _GzipCache()


class CompressedStaticFiles(StaticFiles):
    """StaticFiles that gzip-encodes text assets for clients that accept it.

    Range requests, HEAD requests and already-compressed media keep the plain
    file response.
    """

    def __init__(self, *args, **kwargs) -> None:
        # The media-type table loads once per process on first use; on Windows that reads the registry
        # (about 300 ms). The app builds this before it serves, so the first static request never waits on it.
        if mimetypes._db is None:
            mimetypes.init()
        super().__init__(*args, **kwargs)

    def get_path(self, scope: Scope) -> str:
        # On Windows a backslash or colon can name a network share, a drive or an alternate stream,
        # and looking such a path up is already a visit. No asset has one in its address.
        if any(character in scope["path"] for character in "\\:\0"):
            raise HTTPException(status_code=404)
        return super().get_path(scope)

    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        if not isinstance(response, FileResponse) or response.status_code != 200:
            return response
        if not _is_compressible(
            response.media_type, int(response.headers["content-length"])
        ):
            return response
        response.headers["Vary"] = "Accept-Encoding"
        request_headers = Headers(scope=scope)
        if (
            scope["method"] != "GET"
            or "range" in request_headers
            or not accepts_gzip(request_headers.get("accept-encoding", ""))
        ):
            return response
        body = await run_in_threadpool(static_gzip_cache.body, str(response.path))
        headers = {
            key: value
            for key, value in response.headers.items()
            if key not in {"content-length", "accept-ranges"}
        }
        headers["content-encoding"] = "gzip"
        if "etag" in headers:
            headers["etag"] = headers["etag"][:-1] + '-gzip"'
            if self.is_not_modified(Headers(headers), request_headers):
                return NotModifiedResponse(Headers(headers))
        return Response(body, headers=headers)


_IMMUTABLE_NESTED_JAVASCRIPT_PATHS = frozenset({
    "/static/js/audio-worklets/gapless-playback-processor.js",
    "/static/js/runtime/alert-components.js",
})


def _is_versioned_live_asset(path: str) -> bool:
    if path == "/static/app.js" or path.startswith("/static/css/"):
        return True
    if path.removeprefix("/static/") in NAMED_IMAGES:
        return True
    if path in _IMMUTABLE_NESTED_JAVASCRIPT_PATHS:
        return True
    if not path.startswith("/static/js/"):
        return False
    return "/" not in path.removeprefix("/static/js/")


def runtime_asset_cache_control(
    path: str, status_code: int, query_string: bytes, runtime_asset_version: str
) -> str | None:
    """The Cache-Control of a runtime script, stylesheet or named image; None leaves other assets alone.

    Only the exact current ``?v=`` of a live asset is immutable; every other runtime
    asset response must be revalidated so a page never runs a stale script.
    """
    if not (
        path == "/static/app.js"
        or path.startswith(("/static/js/", "/static/css/"))
        or path.removeprefix("/static/") in NAMED_IMAGES
    ):
        return None
    if (
        status_code == 200
        and _is_versioned_live_asset(path)
        and runtime_asset_version != "missing"
        # A rebuild's interim token may outlive more edits; only a settled digest is immutable.
        and not runtime_asset_version.startswith(INTERIM_VERSION_PREFIX)
        and parse_qsl(query_string.decode("latin-1"), keep_blank_values=True)
        == [("v", runtime_asset_version)]
    ):
        return "public, max-age=31536000, immutable"
    return "no-store, max-age=0"


class StaticAssetFastPath:
    """Serves public ``/static/`` reads before the per-request application middleware.

    A first page load requests dozens of assets; none of them needs the session,
    capability, reference-boundary or app-copy work, which only slowed each one.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        static_app: ASGIApp,
        runtime_asset_version: Callable[[], str],
    ) -> None:
        self.app = app
        self.static_app = static_app
        self.runtime_asset_version = runtime_asset_version

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if not path.startswith("/static/") or scope["method"] not in {"GET", "HEAD"}:
            await self.app(scope, receive, send)
            return

        async def send_with_cache_control(message: Message) -> None:
            if message["type"] == "http.response.start":
                cache_control = runtime_asset_cache_control(
                    path,
                    message["status"],
                    scope.get("query_string", b""),
                    self.runtime_asset_version(),
                )
                if cache_control:
                    MutableHeaders(raw=message["headers"])["Cache-Control"] = cache_control
            await send(message)

        static_scope = {**scope, "root_path": scope.get("root_path", "") + "/static"}
        try:
            await self.static_app(static_scope, receive, send_with_cache_control)
        except HTTPException as exc:
            # The same body FastAPI's default handler gives a missing asset behind the mount.
            await JSONResponse(
                {"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers
            )(scope, receive, send_with_cache_control)
