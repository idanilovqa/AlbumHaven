"""The background job listener ends with its stop instead of at the end of its LISTEN wait."""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from music_app.services import postgres_connections
from music_app.worker.announcement_parts import PartAssembler
from music_app.worker import listener as listener_module
from music_app.worker.runner import BackgroundRunner


class _ListenConnection:
    """A LISTEN connection as the listener reads it: ``notifies`` yields each notice as it arrives, like
    psycopg's, until a timeout that here is far longer than any stop may take."""

    def __init__(self):
        self.notices: queue.Queue = queue.Queue()
        self.executed: list[str] = []
        self.autocommit = False

    def execute(self, statement, parameters=None):
        self.executed.append(statement)

    def notify(self, channel, payload):
        self.notices.put(SimpleNamespace(channel=channel, payload=payload))

    def notifies(self, *, timeout, stop_after):
        while True:
            try:
                yield self.notices.get(timeout=60.0)
            except queue.Empty:
                return


class _Runner:
    logger = logging.getLogger("test.worker.listener")

    def __init__(self, *, jobs=True, announcements=None):
        self._jobs = jobs
        self.announcements = announcements or {}
        self.woken: list[str] = []
        self.heard: list[str] = []

    def claims_jobs(self):
        return self._jobs

    def wake_all(self):
        pass

    def wake_kind(self, kind):
        self.woken.append(kind)

    def announced(self, payload):
        self.heard.append(payload)


@pytest.fixture
def database(monkeypatch):
    """One LISTEN connection, and a pool whose notices reach it as Postgres would deliver them."""
    connection = _ListenConnection()
    sent: list[tuple[str, str]] = []
    state = SimpleNamespace(connection=connection, sent=sent, gone=False)

    @contextmanager
    def session_connection(_url):
        yield connection

    @contextmanager
    def pooled_connection(_url, **options):
        if state.gone:
            raise TimeoutError("no connection")
        assert options["checkout_timeout_seconds"] == listener_module.WAKE_CHECKOUT_SECONDS

        def execute(statement, parameters):
            assert statement == "select pg_notify(%s, %s)"
            sent.append(tuple(parameters))
            connection.notify(*parameters)

        yield SimpleNamespace(execute=execute)

    monkeypatch.setattr(postgres_connections, "session_connection", session_connection)
    monkeypatch.setattr(postgres_connections, "pooled_connection", pooled_connection)
    return state


def _started(runner):
    listener = listener_module.JobNotificationListener(runner, "postgresql://unused").start()
    assert listener.listening.wait(5)
    return listener


def test_an_idle_listener_ends_with_its_stop_and_closes_its_listen(database):
    runner = _Runner()
    listener = _started(runner)

    started = time.monotonic()
    listener.stop(5.0)

    assert not listener._thread.is_alive()
    assert time.monotonic() - started < 2.0
    assert database.sent == [(listener_module.CHANNEL, listener_module.STOP_PAYLOAD)]
    assert database.connection.executed[-1] == "unlisten *"
    assert runner.woken == []


def test_a_listener_of_announcements_only_is_woken_on_its_own_channel(database):
    runner = _Runner(jobs=False, announcements={"inventory": lambda message: None})
    listener = _started(runner)

    listener.stop(5.0)

    assert not listener._thread.is_alive()
    assert database.sent == [(listener_module.WEB_CHANNEL, listener_module.STOP_ANNOUNCEMENT)]
    assert runner.heard == []


def test_a_stop_that_cannot_send_its_notice_returns_within_its_join_with_only_a_debug_line(database, caplog):
    """The shutdown order may close the pool first, or the database may be gone: the stop is bounded by its join."""
    listener = _started(_Runner())
    database.gone = True

    started = time.monotonic()
    with caplog.at_level(logging.DEBUG, logger=_Runner.logger.name):
        listener.stop(0.2)

    assert time.monotonic() - started < 2.0
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("DEBUG", "Background job listener could not be woken for its stop."),
    ]
    database.connection.notify(listener_module.CHANNEL, "anything")  # lets the test's thread end
    listener._thread.join(5)
    assert not listener._thread.is_alive()


def test_a_listener_that_lost_its_connection_is_stopped_without_a_notice(database, monkeypatch):
    @contextmanager
    def no_connection(_url):
        raise OSError("connection refused")
        yield

    monkeypatch.setattr(postgres_connections, "session_connection", no_connection)
    runner = _Runner()
    runner.logger = logging.getLogger("test.worker.listener.lost")
    runner.logger.disabled = True  # the listener's own warning about the lost connection
    listener = listener_module.JobNotificationListener(runner, "postgresql://unused").start()
    for _ in range(500):
        if not listener.listening.is_set() and listener._thread.is_alive():
            break
        time.sleep(0.01)

    started = time.monotonic()
    listener.stop(5.0)

    assert not listener._thread.is_alive()
    assert time.monotonic() - started < 2.0
    assert database.sent == []


def test_another_process_stop_notice_leaves_a_running_listener_listening(database):
    runner = _Runner(announcements={"inventory": lambda message: None})
    listener = _started(runner)
    try:
        database.connection.notify(listener_module.CHANNEL, listener_module.STOP_PAYLOAD)
        database.connection.notify(listener_module.WEB_CHANNEL, listener_module.STOP_ANNOUNCEMENT)
        database.connection.notify(listener_module.CHANNEL, "covers.refresh")
        for _ in range(500):
            if "covers.refresh" in runner.woken:
                break
            time.sleep(0.01)
        assert runner.woken == [listener_module.STOP_PAYLOAD, "covers.refresh"]
        assert runner.heard == [listener_module.STOP_ANNOUNCEMENT]
        assert listener._thread.is_alive()
    finally:
        listener.stop(5.0)
    assert not listener._thread.is_alive()


def test_a_real_runner_ignores_a_stop_notice_without_a_warning(caplog):
    """What the two calls above do in a runner that is not stopping: no lane is woken and nothing is logged."""
    lane = SimpleNamespace(wake=threading.Event())
    runner = SimpleNamespace(
        registry=SimpleNamespace(kinds={}), lanes={"maintenance": lane},
        announcements={"inventory": lambda message: pytest.fail("a stop notice is not an announcement")},
        logger=logging.getLogger("test.worker.listener.runner"), _announcement_parts=PartAssembler(),
    )
    with caplog.at_level(logging.WARNING):
        BackgroundRunner.wake_kind(runner, listener_module.STOP_PAYLOAD)
        BackgroundRunner.announced(runner, listener_module.STOP_ANNOUNCEMENT)
    assert not lane.wake.is_set()
    assert caplog.records == []
    assert "kind" in json.loads(listener_module.STOP_ANNOUNCEMENT)
