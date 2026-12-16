from __future__ import annotations

import ssl
import urllib.error
from concurrent.futures import ThreadPoolExecutor

import certifi
import pytest

from music_app.services import cover_provider_http, cover_remote_image_downloads


class _Response:
    status = 200
    url = "https://covers.test/cover"

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        return None

    def read(self, *_args) -> bytes:
        return b"cover"


@pytest.fixture
def context_builds(monkeypatch):
    """Starts the process without a built context and counts every build."""
    monkeypatch.setattr(cover_provider_http, "_HTTP_SSL_CONTEXT", None)
    builds: list[ssl.SSLContext] = []
    build = ssl.create_default_context

    def counted(*args, **kwargs):
        context = build(*args, **kwargs)
        builds.append(context)
        return context

    monkeypatch.setattr(cover_provider_http.ssl, "create_default_context", counted)
    return builds


def test_cover_requests_build_the_ssl_context_once_per_process(monkeypatch, context_builds):
    used: list[object] = []

    def urlopen(request, timeout, context):
        used.append(context)
        if request.full_url.endswith(".jpg"):
            raise urllib.error.URLError("offline")
        return _Response()

    # Both modules call the one urllib.request module, so one fake serves them both.
    monkeypatch.setattr(cover_provider_http.urllib.request, "urlopen", urlopen)

    def search() -> None:
        for _ in range(5):
            assert cover_provider_http._http_get_bytes("https://covers.test/cover", "Tests/1.0") == b"cover"
            result = cover_remote_image_downloads.fetch_remote_image("https://covers.test/cover.jpg", user_agent="Tests/1.0")
            assert result.reason == "candidate_download_failed"

    with ThreadPoolExecutor(max_workers=8) as executor:
        for search_done in [executor.submit(search) for _ in range(8)]:
            search_done.result()

    assert len(used) == 80
    assert len(context_builds) == 1
    assert all(context is context_builds[0] for context in used)


def test_the_shared_ssl_context_verifies_exactly_like_a_fresh_one(context_builds):
    shared = cover_provider_http._http_ssl_context()
    fresh = ssl.create_default_context(cafile=certifi.where())

    assert shared.verify_mode == ssl.CERT_REQUIRED
    assert shared.check_hostname is True
    assert shared.verify_flags == fresh.verify_flags
    assert shared.options == fresh.options
    assert shared.minimum_version == fresh.minimum_version
    assert shared.cert_store_stats() == fresh.cert_store_stats()
    assert shared.get_ca_certs() == fresh.get_ca_certs()
