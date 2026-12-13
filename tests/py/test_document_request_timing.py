import asyncio
import json
import logging

from starlette.applications import Starlette
from starlette.responses import PlainTextResponse, RedirectResponse
from starlette.routing import Route

from tests.py.asgi_testing import run_asgi_request

from music_app.services.document_request_timing import SERVER_TIMING_ENV, DocumentRequestTiming, mark_document_timing


def _fake_clock(step_ns=1_000_000):
    now = [0]

    def clock():
        now[0] += step_ns
        return now[0]

    return clock


def _run(app, path, method="GET"):
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": method, "path": path, "headers": [], "query_string": b""}
    asyncio.run(app(scope, receive, send))
    return scope, sent


def _timing_log(caplog):
    return [json.loads(record.getMessage()) for record in caplog.records
            if "Document request timing" in record.getMessage()]


def test_document_segments_are_recorded_in_order_from_arrival_to_first_byte(caplog):
    # Each clock read advances 1 ms: arrived 1, handler 2-3, rewrite 4-5, response start 6.
    async def inner(scope, receive, send):
        mark_document_timing(scope, "handler_started")
        mark_document_timing(scope, "handler_returned")
        mark_document_timing(scope, "rewrite_started")
        mark_document_timing(scope, "rewrite_finished")
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/html; charset=utf-8")]})
        await send({"type": "http.response.body", "body": b"<html></html>", "more_body": False})

    with caplog.at_level(logging.INFO, logger="music_app"):
        _scope, sent = _run(DocumentRequestTiming(inner, clock=_fake_clock(), server_timing=True), "/albums")

    start, body = sent
    assert start["status"] == 200
    assert start["headers"][0] == (b"content-type", b"text/html; charset=utf-8")
    assert start["headers"][-1] == (
        b"server-timing",
        b"before-handler;dur=1.0, handler;dur=1.0, after-handler;dur=3.0, cover-rewrite;dur=1.0, first-byte;dur=5.0",
    )
    assert body == {"type": "http.response.body", "body": b"<html></html>", "more_body": False}
    [logged] = _timing_log(caplog)
    assert logged == {
        "action": "Document request timing", "path": "/albums", "status": 200,
        "before_handler_ms": 1.0, "handler_ms": 1.0, "after_handler_ms": 3.0,
        "cover_rewrite_ms": 1.0, "first_byte_ms": 5.0,
    }


def test_a_response_without_handler_marks_still_names_its_first_byte(caplog):
    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 303, "headers": []})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    with caplog.at_level(logging.INFO, logger="music_app"):
        _scope, sent = _run(DocumentRequestTiming(inner, clock=_fake_clock(), server_timing=True), "/")

    assert sent[0]["headers"] == [(b"server-timing", b"first-byte;dur=1.0")]
    assert [entry["first_byte_ms"] for entry in _timing_log(caplog)] == [1.0]


def test_other_requests_pass_through_untimed(caplog):
    async def inner(scope, receive, send):
        mark_document_timing(scope, "handler_started")  # ignored: not a timed request
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}", "more_body": False})

    with caplog.at_level(logging.INFO, logger="music_app"):
        for path, method in (("/view-data", "GET"), ("/albums", "POST")):
            scope, sent = _run(DocumentRequestTiming(inner, clock=_fake_clock(), server_timing=True), path, method)
            assert sent[0]["headers"] == []
            assert "state" not in scope
    assert _timing_log(caplog) == []


def test_the_header_is_sent_only_under_the_e2e_flag_while_the_log_line_always_is(monkeypatch, caplog):
    # `/` and `/albums` are public: by default no visitor sees the server's timing split.
    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/html")]})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    headers = {}
    with caplog.at_level(logging.INFO, logger="music_app"):
        for flag in (None, "0", "1"):
            if flag is None:
                monkeypatch.delenv(SERVER_TIMING_ENV, raising=False)
            else:
                monkeypatch.setenv(SERVER_TIMING_ENV, flag)
            _scope, sent = _run(DocumentRequestTiming(inner, clock=_fake_clock()), "/albums")
            headers[flag] = sent[0]["headers"]

    assert headers[None] == headers["0"] == [(b"content-type", b"text/html")]
    assert headers["1"] == [(b"content-type", b"text/html"), (b"server-timing", b"first-byte;dur=1.0")]
    assert [entry["first_byte_ms"] for entry in _timing_log(caplog)] == [1.0, 1.0, 1.0]


def test_a_routed_redirect_is_unchanged_apart_from_its_server_timing(monkeypatch):
    monkeypatch.setenv(SERVER_TIMING_ENV, "1")
    async def index(request):
        mark_document_timing(request.scope, "handler_started")
        mark_document_timing(request.scope, "handler_returned")
        return RedirectResponse("/albums", status_code=307)

    async def albums(request):
        return PlainTextResponse("albums")

    routes = [Route("/", index), Route("/albums", albums)]
    plain_status, plain_headers, plain_body = run_asgi_request(
        Starlette(routes=routes), "GET", "/", query={"surface": "albums"})
    timed_app = Starlette(routes=routes)
    timed_app.add_middleware(DocumentRequestTiming)
    timed_status, timed_headers, timed_body = run_asgi_request(timed_app, "GET", "/", query={"surface": "albums"})

    assert (timed_status, timed_body) == (plain_status, plain_body) == (307, b"")
    timing = timed_headers.pop("server-timing")
    assert timed_headers == plain_headers
    assert [entry.split(";")[0] for entry in timing.split(", ")] == [
        "before-handler", "handler", "after-handler", "first-byte",
    ]
