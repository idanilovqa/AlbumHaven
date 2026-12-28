from __future__ import annotations

import gzip
import os
from pathlib import Path

import pytest

from starlette.responses import PlainTextResponse
from starlette.staticfiles import StaticFiles

from music_app.services.compressed_static_files import CompressedStaticFiles, StaticAssetFastPath
from tests.py.asgi_testing import run_asgi_request

SCRIPT = ("const value = 'album haven';\n" * 200).encode("utf-8")


@pytest.fixture
def static_root(tmp_path):
    (tmp_path / "app.js").write_bytes(SCRIPT)
    (tmp_path / "tiny.css").write_bytes(b"body{}")
    (tmp_path / "cover.png").write_bytes(b"\x89PNG" + bytes(4096))
    return tmp_path


def _get(root: Path, path: str, **headers: str):
    return run_asgi_request(
        CompressedStaticFiles(directory=str(root)), "GET", path, headers=headers, stays_connected=True,
    )


def test_text_assets_are_gzip_encoded_with_their_own_etag(static_root):
    _status, plain_headers, plain_body = _get(static_root, "/app.js")
    status, headers, body = _get(static_root, "/app.js", **{"accept-encoding": "br, gzip"})

    assert status == 200
    assert headers["content-encoding"] == "gzip"
    assert headers["vary"] == "Accept-Encoding"
    assert headers["content-type"] == plain_headers["content-type"]
    assert int(headers["content-length"]) == len(body) < len(SCRIPT)
    assert "accept-ranges" not in headers
    assert gzip.decompress(body) == plain_body == SCRIPT
    assert headers["etag"] != plain_headers["etag"]
    assert headers["etag"].endswith('-gzip"')


@pytest.mark.parametrize("accept_encoding", [None, "identity", "gzip;q=0", "br"])
def test_clients_that_refuse_gzip_receive_the_plain_file(static_root, accept_encoding):
    headers = {"accept-encoding": accept_encoding} if accept_encoding else {}

    status, response_headers, body = _get(static_root, "/app.js", **headers)

    assert status == 200
    assert "content-encoding" not in response_headers
    assert response_headers["vary"] == "Accept-Encoding"
    assert body == SCRIPT


@pytest.mark.parametrize("path", ["/cover.png", "/tiny.css"])
def test_media_and_tiny_files_are_never_compressed(static_root, path):
    status, headers, body = _get(static_root, path, **{"accept-encoding": "gzip"})

    assert status == 200
    assert "content-encoding" not in headers
    assert "vary" not in headers
    assert body == (static_root / path.lstrip("/")).read_bytes()


def test_range_requests_keep_the_plain_partial_response(static_root):
    status, headers, body = _get(
        static_root, "/app.js", **{"accept-encoding": "gzip", "range": "bytes=0-9"}
    )

    assert status == 206
    assert "content-encoding" not in headers
    assert body == SCRIPT[:10]


def test_compressed_etag_revalidates_to_not_modified(static_root):
    _status, headers, _body = _get(static_root, "/app.js", **{"accept-encoding": "gzip"})

    status, revalidated, body = _get(
        static_root,
        "/app.js",
        **{"accept-encoding": "gzip", "if-none-match": headers["etag"]},
    )

    assert status == 304
    assert revalidated["etag"] == headers["etag"]
    assert body == b""


def test_same_size_edit_with_restored_timestamp_serves_the_new_content(static_root):
    asset = static_root / "app.js"
    original = asset.stat()
    _get(static_root, "/app.js", **{"accept-encoding": "gzip"})
    edited = SCRIPT.replace(b"album haven", b"ALBUM HAVEN")
    assert len(edited) == len(SCRIPT)
    asset.write_bytes(edited)
    os.utime(asset, ns=(original.st_atime_ns, original.st_mtime_ns))

    _status, _headers, body = _get(static_root, "/app.js", **{"accept-encoding": "gzip"})

    assert gzip.decompress(body) == edited


def test_app_serves_versioned_runtime_bundle_gzip_encoded_and_immutable(asgi_app):
    status, headers, body = run_asgi_request(
        asgi_app,
        "GET",
        "/static/js/runtime-bundle.js",
        query={"v": asgi_app.state.runtime_asset_version},
        headers={"accept-encoding": "gzip, deflate"},
    )
    bundle = Path(__file__).resolve().parents[2] / "music_app/static/js/runtime-bundle.js"

    assert status == 200
    assert headers["content-encoding"] == "gzip"
    assert headers["cache-control"] == "public, max-age=31536000, immutable"
    assert gzip.decompress(body) == bundle.read_bytes()


def test_the_first_static_request_never_loads_the_media_type_table_on_the_event_loop(static_root, monkeypatch):
    """On Windows the first media-type lookup reads the registry (about 300 ms). The app loads the table
    when it builds its static files, before it serves, so the first request does not stall the loop."""
    import mimetypes
    import time

    load = mimetypes.init

    def slow_registry_read(*args, **kwargs):
        time.sleep(0.4)  # longer than the request's event-loop stall limit
        load(*args, **kwargs)

    monkeypatch.setattr(mimetypes, "_db", None)
    monkeypatch.setattr(mimetypes, "inited", False)
    monkeypatch.setattr(mimetypes, "init", slow_registry_read)
    static_files = CompressedStaticFiles(directory=str(static_root))
    assert mimetypes._db is not None, "the table loads when the app builds its static files"

    status, headers, body = run_asgi_request(static_files, "GET", "/app.js", stays_connected=True, headers={"accept-encoding": "gzip"})

    assert status == 200
    assert headers["content-encoding"] == "gzip"
    assert gzip.decompress(body) == SCRIPT


def test_static_reads_skip_the_application_middleware_and_keep_the_asset_cache_policy(static_root):
    inner_paths: list[str] = []

    async def application(scope, receive, send):
        inner_paths.append(scope["path"])
        await PlainTextResponse("application")(scope, receive, send)

    app = StaticAssetFastPath(
        application,
        static_app=CompressedStaticFiles(directory=str(static_root)),
        runtime_asset_version=lambda: "v1",
    )

    status, headers, body = run_asgi_request(app, "GET", "/static/app.js", stays_connected=True, query={"v": "v1"})
    assert (status, body) == (200, SCRIPT)
    assert headers["cache-control"] == "public, max-age=31536000, immutable"
    stale_status, stale_headers, _body = run_asgi_request(app, "GET", "/static/app.js", stays_connected=True, query={"v": "old"})
    assert (stale_status, stale_headers["cache-control"]) == (200, "no-store, max-age=0")
    image_status, image_headers, _body = run_asgi_request(app, "GET", "/static/cover.png", stays_connected=True)
    assert image_status == 200 and "cache-control" not in image_headers
    missing_status, missing_headers, missing_body = run_asgi_request(app, "GET", "/static/js/missing.js", stays_connected=True)
    assert (missing_status, missing_headers["cache-control"]) == (404, "no-store, max-age=0")
    assert missing_body == b'{"detail":"Not Found"}'
    assert inner_paths == []

    assert run_asgi_request(app, "POST", "/static/app.js")[2] == b"application"
    assert run_asgi_request(app, "GET", "/status", stays_connected=True)[2] == b"application"
    assert inner_paths == ["/static/app.js", "/status"]


def test_a_rebuilds_interim_asset_version_is_never_cached_as_immutable():
    from music_app.services.compressed_static_files import runtime_asset_cache_control
    from music_app.services.runtime_asset_versions import INTERIM_VERSION_PREFIX

    interim = f"{INTERIM_VERSION_PREFIX}18f1a2-1"
    assert runtime_asset_cache_control("/static/app.js", 200, f"v={interim}".encode(), interim) == (
        "no-store, max-age=0"
    )
    assert runtime_asset_cache_control("/static/app.js", 200, b"v=0123abcd", "0123abcd") == (
        "public, max-age=31536000, immutable"
    )


@pytest.mark.parametrize("path", [
    "/static/\\\\host.invalid\\share\\x", "/static/C:/Windows/win.ini", "/static/app.js:stream", "/static/a\0b",
])
def test_a_path_that_could_name_another_place_is_never_looked_up(static_root, monkeypatch, path):
    looked_up = []
    monkeypatch.setattr(StaticFiles, "lookup_path", lambda _self, value: looked_up.append(value) or ("", None))
    static = CompressedStaticFiles(directory=str(static_root))
    fast_path = StaticAssetFastPath(PlainTextResponse("app"), static_app=static, runtime_asset_version=lambda: "v")

    status, _headers, _body = run_asgi_request(fast_path, "GET", path)

    assert (status, looked_up) == (404, [])
