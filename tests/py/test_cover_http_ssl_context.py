from __future__ import annotations

import ssl
import threading
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor

import certifi
import pytest

from music_app.services import cover_provider_http, cover_remote_image_downloads, foreground_requests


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


def test_every_request_waiting_for_the_first_context_says_so_in_its_steps(monkeypatch, context_builds):
    """Four cards of a first Cover Look Up: one build, and the slow-request log names it for each of them."""
    build, together = cover_provider_http.ssl.create_default_context, threading.Barrier(4)

    def slow_build(*args, **kwargs):
        time.sleep(0.2)
        return build(*args, **kwargs)

    monkeypatch.setattr(cover_provider_http.ssl, "create_default_context", slow_build)
    monkeypatch.setattr(cover_remote_image_downloads.urllib.request, "urlopen", lambda *_args, **_options: _Response())

    def request(number):
        steps = {"arrived": time.perf_counter()}  # before any of them can start the build
        foreground_requests._request_steps.set(steps)
        together.wait(timeout=10)
        cover_remote_image_downloads.fetch_remote_image(f"https://covers.test/{number}", user_agent="Tests/1.0")
        return steps["remote_cover_certificates_ready"] - steps["arrived"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        waited = list(pool.map(request, range(4)))
    assert len(context_builds) == 1
    assert min(waited) >= 0.19, waited


def test_a_failed_load_is_made_up_for_by_the_next_request(monkeypatch, context_builds):
    build = cover_provider_http._build_http_ssl_context

    def unreadable():
        raise OSError("the certificate file cannot be read now")

    monkeypatch.setattr(cover_provider_http, "_build_http_ssl_context", unreadable)
    with pytest.raises(OSError):
        cover_provider_http._http_ssl_context()
    monkeypatch.setattr(cover_provider_http, "_build_http_ssl_context", build)

    assert cover_provider_http._http_ssl_context() is cover_provider_http._http_ssl_context()
    assert len(context_builds) == 1
