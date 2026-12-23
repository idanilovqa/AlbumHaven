"""Open live-update streams end as soon as the server's stop begins, whichever way it was asked to stop (owner
Q57 part C, 2026-12-21). Production stops through its control pipe, which sets uvicorn's `should_exit` and sends no
signal; at 0.12.189 and 0.12.198 the open streams then held the stop until uvicorn cancelled them."""

from __future__ import annotations

import asyncio
import logging

import uvicorn
from starlette.applications import Starlette
from starlette.responses import StreamingResponse
from starlette.routing import Route

from music_app.services.library_change_broker import (
    LibraryChangeBroker,
    close_streams_on_exit_signal,
    stream_library_changes,
)
from music_app.services.library_change_events_postgres import LibraryChangePage

GRACEFUL_SECONDS = 5


def _app(broker: LibraryChangeBroker) -> Starlette:
    async def read_page(_cursor):
        return LibraryChangePage(events=(), head=1, resync=False)

    async def events(request):
        async def frames():
            with broker.subscribe() as wait_for_change:
                async for frame in stream_library_changes(
                    since=1, read_page=read_page, wait_for_change=wait_for_change,
                    authorized=lambda: asyncio.sleep(0, True), is_disconnected=request.is_disconnected,
                    closing=lambda: broker.closing, keepalive_seconds=60.0,
                ):
                    yield frame

        return StreamingResponse(frames(), media_type="text/event-stream")

    return Starlette(routes=[Route("/events", events)])


def test_a_stop_without_a_signal_ends_open_streams_before_the_graceful_timeout(caplog):
    caplog.set_level(logging.INFO)

    async def scenario():
        broker = LibraryChangeBroker()
        close_streams_on_exit_signal(broker, asyncio.get_running_loop())
        server = uvicorn.Server(uvicorn.Config(
            _app(broker), host="127.0.0.1", port=0, lifespan="off", log_level="info",
            timeout_graceful_shutdown=GRACEFUL_SECONDS,
        ))
        serving = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.02)
        port = server.servers[0].sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /events HTTP/1.1\r\nHost: test\r\n\r\n")
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b": connected\n\n"), 5)
        assert b"200 OK" in head

        loop = asyncio.get_running_loop()
        started = loop.time()
        server.should_exit = True  # what the production control pipe does
        await asyncio.wait_for(serving, GRACEFUL_SECONDS + 5)
        elapsed = loop.time() - started
        rest = await asyncio.wait_for(reader.read(), 5)
        writer.close()
        return elapsed, rest

    elapsed, rest = asyncio.run(scenario())

    assert elapsed < GRACEFUL_SECONDS - 1, f"the stop waited {elapsed:.1f} s for an open stream"
    assert b"0\r\n\r\n" in rest, "the stream must end with its terminating chunk, not a cut connection"
    assert "timeout graceful shutdown exceeded" not in caplog.text
