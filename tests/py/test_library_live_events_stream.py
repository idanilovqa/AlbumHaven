from __future__ import annotations

import asyncio
from functools import partial
import queue
import threading
from types import SimpleNamespace

from fastapi import HTTPException

from music_app.routes import live_events_asgi
from music_app.services.library_change_broker import (
    LibraryChangeBroker,
    close_streams_on_exit_signal,
    stream_library_changes,
)
from music_app.services.library_change_events_postgres import LibraryChangeEvent, LibraryChangePage
from music_app.services.private_route_boundary import private_action_for_route


def _page(*revisions, head=None, resync=False):
    events = tuple(LibraryChangeEvent(revision, ("inventory",), {}) for revision in revisions)
    return LibraryChangePage(events=events, head=head or (revisions[-1] if revisions else 0), resync=resync)


async def _collect(*, pages, changes, authorized=(True,), disconnect_after=None, clock_step=0.0):
    reads, frames = [], []
    pages, changes, authorized = list(pages), list(changes), list(authorized)
    now = [0.0]

    async def read_page(cursor):
        reads.append(cursor)
        return pages.pop(0) if pages else _page(head=cursor)

    async def wait_for_change(_timeout):
        now[0] += clock_step
        return changes.pop(0)

    async def is_disconnected():
        return disconnect_after is not None and len(reads) >= disconnect_after

    async def is_authorized():
        return authorized.pop(0) if authorized else True

    async for frame in stream_library_changes(
        since=10, read_page=read_page, wait_for_change=wait_for_change, authorized=is_authorized,
        is_disconnected=is_disconnected, reauthorize_seconds=100.0, clock=lambda: now[0],
    ):
        frames.append(frame)
    return reads, frames


def test_stream_replays_from_the_cursor_then_follows_each_announced_change():
    reads, frames = asyncio.run(_collect(
        pages=[_page(11, 12), _page(), _page(13)],
        changes=[True, False, True],
        disconnect_after=3,
    ))

    assert reads == [10, 12, 12]
    assert frames[0] == "retry: 3000\n: connected\n\n"
    assert frames[1:3] == [
        'id: 11\nevent: change\ndata: {"kinds":["inventory"],"refs":{}}\n\n',
        'id: 12\nevent: change\ndata: {"kinds":["inventory"],"refs":{}}\n\n',
    ]
    assert frames[3] == ": keepalive\n\n"
    assert frames[4].startswith("id: 13\nevent: change\n")


def test_stream_sends_resync_and_continues_from_the_head():
    reads, frames = asyncio.run(_collect(
        pages=[_page(head=40, resync=True), _page(41)],
        changes=[True, True],
        disconnect_after=2,
    ))

    assert frames[1] == 'id: 40\nevent: resync\ndata: {"head": 40}\n\n'
    assert reads == [10, 40]


def test_stream_closes_when_the_reader_loses_library_access():
    reads, frames = asyncio.run(_collect(
        pages=[_page(), _page()],
        changes=[False, False, False, False],
        authorized=[True, False],
        clock_step=60.0,
    ))

    # Rechecked once per 100 s interval (at 120 s and 240 s), never per event.
    assert frames[-1] == "event: unauthorized\ndata: {}\n\n"
    assert len(reads) == 4


def test_stream_ends_as_soon_as_the_server_starts_shutting_down():
    closing = [False]

    async def scenario():
        frames = []

        async def read_page(cursor):
            return _page(head=cursor)

        async def wait_for_change(_timeout):
            closing[0] = True
            return True

        async def never():
            return False

        async for frame in stream_library_changes(
            since=3, read_page=read_page, wait_for_change=wait_for_change, authorized=never,
            is_disconnected=never, closing=lambda: closing[0],
        ):
            frames.append(frame)
        return frames

    assert asyncio.run(scenario()) == ["retry: 3000\n: connected\n\n"]


def test_exit_signal_ends_open_streams_before_the_servers_own_handler_runs(monkeypatch):
    import signal

    handled, installed = [], {}
    server_handler = lambda signum, frame: handled.append(("server", signum))
    monkeypatch.setattr(signal, "getsignal", lambda number: server_handler)
    monkeypatch.setattr(signal, "signal", lambda number, handler: installed.__setitem__(number, handler))

    async def scenario():
        broker = LibraryChangeBroker()
        close_streams_on_exit_signal(broker, asyncio.get_running_loop())
        with broker.subscribe() as wait:
            installed[signal.SIGINT](signal.SIGINT, None)
            woke = await wait(1.0)
        return broker.closing, woke

    assert asyncio.run(scenario()) == (True, True)
    assert handled == [("server", signal.SIGINT)]


def test_broker_wakes_subscribers_from_the_listener_thread_and_tracks_the_head():
    async def scenario():
        broker = LibraryChangeBroker()
        with broker.subscribe() as wait:
            assert await wait(0.01) is False
            threading.Thread(target=lambda: (broker.note_head(7), broker.publish())).start()
            assert await wait(2.0) is True
            assert await wait(0.01) is False  # one announcement wakes once
        broker.note_head(3)
        return broker.head

    assert asyncio.run(scenario()) == 7


def test_broker_listener_announces_payload_revisions_prunes_and_reconnects_after_failure():
    attempts, pruned = [], []
    stop_after_second = threading.Event()

    def listen(stop):
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("connection lost")
        yield SimpleNamespace(payload="15")
        yield None
        stop.set()
        stop_after_second.set()

    broker = LibraryChangeBroker(listen=listen, prune=lambda: pruned.append(1))
    broker._run()  # runs until the listener sets stop

    assert stop_after_second.is_set()
    assert len(attempts) == 2
    assert broker.head == 15
    assert pruned == [1]


class _ListenConnection:
    """A LISTEN connection as the broker reads it: ``notifies(timeout=...)`` blocks for notices and, like
    psycopg's, keeps yielding them until its timeout, which here is long enough that a stop waiting it out
    would never end in time."""

    def __init__(self, *, timeout=60.0):
        self.notices = queue.Queue()
        self.timeout = timeout
        self.listening = threading.Event()
        self.closed = threading.Event()

    def notify(self, payload):
        self.notices.put(SimpleNamespace(payload=payload))

    def listen(self, stop):
        try:
            yield SimpleNamespace(payload="1")
            self.listening.set()
            while not stop.is_set():
                try:
                    yield self.notices.get(timeout=self.timeout)
                except queue.Empty:
                    yield None
        finally:
            self.closed.set()


def _stopped(broker):
    """Stops the broker and returns its listener thread, to check that it ended before stop returned."""
    thread = broker._thread
    broker.stop()
    return thread


def _wait_until(condition, seconds=5.0):
    ended = threading.Event()
    for _ in range(int(seconds / 0.01)):
        if condition():
            return True
        ended.wait(0.01)
    return condition()


def test_broker_stop_wakes_its_idle_listener_and_returns_with_the_listener_ended():
    connection = _ListenConnection()
    broker = LibraryChangeBroker(listen=connection.listen, wake=lambda: connection.notify("stop"))
    broker.start()
    assert connection.listening.wait(5)

    thread = _stopped(broker)

    assert not thread.is_alive(), "stop returned before its listener ended"
    assert connection.closed.is_set(), "the listener's connection is closed once stop returns"
    assert broker.head == 1, "the wake's notice is not a revision"


def test_broker_stop_ends_without_a_wake_when_the_database_is_gone():
    attempts = []

    def listen(_stop):
        attempts.append(1)
        raise OSError("database is gone")
        yield  # pragma: no cover

    def wake():
        raise OSError("database is gone")

    broker = LibraryChangeBroker(listen=listen, wake=wake)
    broker.start()
    assert _wait_until(lambda: attempts)

    thread = _stopped(broker)  # neither hangs nor raises

    assert not thread.is_alive()


def test_broker_stop_ends_while_a_real_change_arrives_with_its_wake():
    connection = _ListenConnection()

    def wake():
        connection.notify("42")
        connection.notify("stop")

    broker = LibraryChangeBroker(listen=connection.listen, wake=wake)
    broker.start()
    assert connection.listening.wait(5)

    thread = _stopped(broker)

    assert not thread.is_alive()
    assert connection.closed.is_set()
    assert broker.head in (1, 42)


def test_broker_stop_wakes_open_streams_before_it_waits_for_its_listener():
    connection = _ListenConnection()
    order = []
    broker = LibraryChangeBroker(listen=connection.listen, wake=lambda: (order.append("wake"), connection.notify("stop")))
    broker.start()
    assert connection.listening.wait(5)
    publish, join = broker.publish, broker._thread.join
    broker.publish = lambda: (order.append("publish"), publish())
    broker._thread.join = lambda timeout=None: (order.append("join"), join(timeout))

    broker.stop()

    # Streams learn of the end before the stop waits for its listener, not up to a join later. (The listener
    # publishes again once it hears the wake.)
    assert order[:2] == ["publish", "wake"] and "join" in order


def test_another_processs_stop_notice_is_harmless_to_a_listening_broker():
    connection = _ListenConnection()
    broker = LibraryChangeBroker(listen=connection.listen, wake=lambda: connection.notify("stop"))
    broker.start()
    assert connection.listening.wait(5)
    try:
        connection.notify("stop")  # what another process's stop sends on the shared channel
        connection.notify("8")
        assert _wait_until(lambda: broker.head == 8), "the listener keeps hearing changes after another process's stop notice"
        assert broker._thread.is_alive() and not broker.closing
    finally:
        broker.stop()


def test_live_events_route_is_a_library_read():
    assert private_action_for_route("GET", "/api/live/library-events") == "library.browse.read"


def _request(state, *, headers=None, query=None):
    async def is_disconnected():
        return False

    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(**state)),
        headers=headers or {},
        query_params=query or {},
        is_disconnected=is_disconnected,
    )


def _use_actor(monkeypatch, actor):
    async def current_actor(_request, refresh=False):
        return actor

    monkeypatch.setattr(live_events_asgi, "current_actor_from_request", current_actor)


def test_live_events_route_is_unavailable_without_the_change_log_or_before_its_listener_connects(monkeypatch):
    _use_actor(monkeypatch, SimpleNamespace(current_library_id=7, account_id=3))
    connecting = {"library_change_repository": object(), "library_change_broker": LibraryChangeBroker()}

    for state in ({}, connecting):
        response = asyncio.run(live_events_asgi.library_events(_request(state, query={"since": "4"})))
        assert response.status_code == 503


def test_live_events_route_reads_the_actors_scope_from_the_cursor_and_closes_on_lost_access(monkeypatch):
    calls = []

    class Repository:
        def read_since(self, **kwargs):
            calls.append(kwargs)
            return _page(head=9, resync=True)

    def deny(_action, **_kwargs):
        async def dependency(_request):
            raise HTTPException(status_code=403)
        return dependency

    _use_actor(monkeypatch, SimpleNamespace(current_library_id=7, account_id=3))
    monkeypatch.setattr(live_events_asgi, "require_action", deny)
    monkeypatch.setattr(live_events_asgi, "stream_library_changes", partial(
        stream_library_changes, keepalive_seconds=0.01, reauthorize_seconds=0.0,
    ))
    broker = LibraryChangeBroker()
    broker.note_head(9)
    request = _request(
        {"library_change_repository": Repository(), "library_change_broker": broker},
        headers={"last-event-id": "5"},
        query={"since": "1"},
    )

    async def scenario():
        response = await live_events_asgi.library_events(request)
        return response, "".join([chunk async for chunk in response.body_iterator])

    response, body = asyncio.run(scenario())

    assert response.media_type == "text/event-stream"
    assert response.headers["cache-control"] == "no-store"
    assert calls == [{"library_id": 7, "account_id": 3, "since": 5}]
    assert body.index('event: resync\ndata: {"head": 9}') < body.index("event: unauthorized")


def test_missing_or_malformed_cursor_is_no_cursor():
    def request(headers=None, query=None):
        return SimpleNamespace(headers=headers or {}, query_params=query or {})

    assert live_events_asgi._cursor(request(query={"since": "12"})) == 12
    assert live_events_asgi._cursor(request(headers={"last-event-id": "13"}, query={"since": "12"})) == 13
    assert live_events_asgi._cursor(request()) is None
    assert live_events_asgi._cursor(request(query={"since": "-4"})) is None


def test_a_page_without_a_cursor_follows_from_the_current_head_without_a_resync():
    async def scenario():
        reads, frames = [], []

        async def read_page(cursor):
            reads.append(cursor)
            return _page(head=50, resync=True) if cursor == -1 else _page(51)

        async def wait_for_change(_timeout):
            return True

        async def is_disconnected():
            return len(reads) >= 2

        async def allowed():
            return True

        async for frame in stream_library_changes(
            since=None, read_page=read_page, wait_for_change=wait_for_change,
            authorized=allowed, is_disconnected=is_disconnected,
        ):
            frames.append(frame)
        return reads, frames

    reads, frames = asyncio.run(scenario())

    assert reads == [-1, 50]
    assert not any("event: resync" in frame for frame in frames)
    assert any(frame.startswith("id: 51\n") for frame in frames)
