"""The loop that moves old files (recycle_bin_pass), the held question and this server's own pass. No real Recycle Bin
is asked and nothing is moved: every Windows call is the test's own."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from music_app.routes import recycle_bin_helper_asgi as routes
from music_app.services import (
    foreground_requests, old_files_waiting, recycle_bin, recycle_bin_mover, recycle_bin_pass, replaced_files_postgres)
from music_app.services.recycle_bin_pass import AGAIN_SECONDS, PAUSE_SECONDS, PassStopped, keep_running


def _page(*steps, after=None):
    return {"files": [{"step_id": step, "path": f"C:\\Library\\{step}.ape"} for step in steps], "next_after": after,
            "open": bool(steps)}


class _Rounds:
    """An app that answers from a list, on a clock of its own; the loop ends with the list."""

    def __init__(self, *answers):
        self.answers, self.now, self.asked, self.told, self.said = list(answers), 0.0, [], [], []
        self.ended = False

    def files(self, after, *, again, wait):
        self.asked.append((self.now, again, wait))
        held, answer = self.answers.pop(0)
        self.now += held
        if isinstance(answer, Exception):
            raise answer
        return answer

    def report(self, file, state, reason):
        self.told.append((file["step_id"], state, reason))
        return True

    # The loop's stop event.
    def is_set(self):
        return not self.answers

    def wait(self, seconds):
        self.now += seconds

    def run(self, take=lambda _file: ("in_bin", None)):
        keep_running(lambda: self, take, self, say=self.said.append, clock=lambda: self.now)


def test_a_file_recorded_while_it_waits_is_taken_at_once():
    app = _Rounds((0, _page()), (25, _page()), (3, _page(7)), (25, _page()))
    app.run()
    assert app.told == [(7, "in_bin", None)]
    # No pause anywhere: the next question follows the file.
    assert app.asked == [(0, True, False), (0, False, True), (25, False, True), (28, False, True)]


def test_a_file_in_use_is_tried_again_after_a_while_and_holds_up_no_new_one():
    app = _Rounds((0, _page(1)), *[(25, _page())] * 5, (0, _page(1)), (0, _page(2)), (25, _page()))
    results = iter([("not_moved", "in_use"), ("in_bin", None), ("in_bin", None)])
    app.run(lambda _file: next(results))
    assert app.told == [(1, "not_moved", "in_use"), (1, "in_bin", None), (2, "in_bin", None)]
    again = [at for at, again, _wait in app.asked if again]
    assert again[0] == 0 and AGAIN_SECONDS <= again[1] <= AGAIN_SECONDS + 25 and len(again) == 2


@pytest.mark.parametrize("answer", [_page(1), _page()])
def test_a_file_left_waiting_and_a_question_never_held_do_not_make_it_ask_without_a_pause(answer):
    app = _Rounds((0, _page()), (0, answer), (0, answer), (0, answer))
    app.run(lambda _file: None)
    assert [at for at, _again, _wait in app.asked] == [0, 0, PAUSE_SECONDS, 2 * PAUSE_SECONDS]


def test_one_strange_file_holds_up_no_other():
    def take(file):
        if file["step_id"] == 1:
            raise OSError(5, "refused", "C:\\Library\\1.ape")
        return "in_bin", None

    app = _Rounds((0, _page(1, 2)))
    app.run(take)
    assert app.told == [(2, "in_bin", None)] and app.said == []


def test_a_server_that_went_away_is_asked_again_and_everything_waiting_is_taken_then():
    gone = PassStopped("the app did not answer")
    app = _Rounds((0, _page()), (2, gone), (0, gone), (0, OSError("C:\\Library\\1.ape")), (0, _page(3)), (0, gone))
    app.run()
    assert app.told == [(3, "in_bin", None)]
    assert app.asked[-2][1:] == (True, False), "the first question after a failure is about every open file"
    # Said once each time it changes, and never with a path.
    assert app.said == ["the app did not answer", "OSError", "the app did not answer"]


def test_another_session_in_front_stops_the_pass_and_reports_nothing():
    def take(_file):
        raise recycle_bin.NotHere("not the desktop session a person is using")

    app = _Rounds((0, _page(1)))
    app.run(take)
    assert app.told == [] and app.said == ["not the desktop session a person is using"]


# The held question.
@pytest.fixture
def looks(monkeypatch):
    """What each look at the waiting files finds, and how many connections are open."""
    seen = SimpleNamespace(pages=[], open=0, count=0)

    @contextmanager
    def connection(_config):
        seen.open += 1
        try:
            yield None
        finally:
            seen.open -= 1

    def page(_connection, _config, _library, **_options):
        seen.count += 1
        return seen.pages.pop(0) if seen.pages else _page()

    monkeypatch.setattr(routes, "_connection", connection)
    monkeypatch.setattr(routes, "_library", lambda _connection, _request: 7)
    monkeypatch.setattr(routes, "file_writes_enabled", lambda _config: True)
    monkeypatch.setattr(replaced_files_postgres, "cannot_be_handed", lambda _config: None)
    monkeypatch.setattr(replaced_files_postgres, "page", page)
    monkeypatch.setattr(old_files_waiting, "_helper_seen_at", None)
    monkeypatch.setattr(old_files_waiting, "_held", old_files_waiting.LibraryChangeBroker())
    return seen


def _hold(looks, meanwhile):
    """One held question with ``meanwhile`` run once it is held: its answer, how long it took."""
    app = FastAPI()
    app.state.config = {}
    app.include_router(routes.router)
    wrapped = foreground_requests.ForegroundRequestMiddleware(app)

    async def ask():
        body, started = [], asyncio.Event()
        never = asyncio.Event()

        async def receive():
            await never.wait()

        async def send(message):
            if message["type"] == "http.response.start":
                started.set()
            body.append(message.get("body", b""))

        scope = {"type": "http", "method": "GET", "path": "/api/recycle-bin/files", "raw_path": b"", "headers": [],
                 "query_string": b"wait=true", "http_version": "1.1", "scheme": "http", "app": app, "root_path": "",
                 "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 5000), "state": {}, "asgi": {"spec_version": "2.4"}}
        began = time.monotonic()
        request = asyncio.create_task(wrapped(scope, receive, send))
        await asyncio.wait_for(started.wait(), 5)
        await asyncio.sleep(0.05)
        held = not request.done()
        assert not held or (looks.open == 0 and not foreground_requests.busy())
        meanwhile()
        await asyncio.wait_for(request, 5)
        return held, json.loads(b"".join(body)), time.monotonic() - began

    return asyncio.run(ask())


def test_a_held_question_is_answered_when_a_file_is_recorded_and_holds_nothing_meanwhile(looks):
    def record():
        looks.pages.append(_page(4))
        threading.Thread(target=old_files_waiting.announce).start()

    held, answer, seconds = _hold(looks, record)
    assert held and [file["step_id"] for file in answer["files"]] == [4] and seconds < 3 and looks.count == 2
    assert old_files_waiting.being_moved()


def test_a_held_question_ends_by_itself_and_reads_nothing_more(looks, monkeypatch):
    monkeypatch.setattr(routes, "_HELD_SECONDS", 0.2)
    held, answer, _seconds = _hold(looks, lambda: None)
    assert held and answer == {"files": [], "next_after": None} and looks.count == 1


def test_a_held_question_ends_when_the_server_stops(looks):
    held, answer, seconds = _hold(looks, old_files_waiting._held.stop)
    assert held and answer["files"] == [] and seconds < 3


def test_a_file_that_waits_already_is_answered_at_once(looks):
    looks.pages.append(_page(4))
    held, answer, _seconds = _hold(looks, lambda: None)
    assert not held and [file["step_id"] for file in answer["files"]] == [4]


def test_a_helper_not_heard_of_for_a_while_is_not_there(monkeypatch):
    monkeypatch.setattr(old_files_waiting, "_own_pass", None)
    monkeypatch.setattr(old_files_waiting, "_helper_seen_at", None)
    assert not old_files_waiting.being_moved()
    old_files_waiting.note_helper(lambda: 100.0)
    assert old_files_waiting.being_moved(lambda: 189.0) and not old_files_waiting.being_moved(lambda: 190.0)


# This server's own pass.
class _Windows:
    def __init__(self, here=True):
        self.here = here

    def signed_in(self):
        return self.here


@pytest.fixture
def own(monkeypatch):
    """The server's pass over one list of files: (started mover, the list, what was reported)."""
    seen = SimpleNamespace(files=[], told=[], looks=0, threads=set(), windows=_Windows())
    changed = threading.Condition()

    class _Connection:
        def execute(self, _sql):
            return SimpleNamespace(fetchone=lambda: {"library_id": 7})

    @contextmanager
    def lease(_config):
        yield _Connection()

    def page(_connection, _config, library_id, **options):
        assert library_id == 7 and options["may_write"]
        with changed:
            seen.looks += 1
            seen.threads.add(threading.current_thread())
            changed.notify_all()
            found = _page(*seen.files)
            seen.files.clear()
            return found

    def report(_connection, _library, step_id, _path, state, reason):
        with changed:
            seen.told.append((step_id, state, reason))
            changed.notify_all()

    def until(condition):
        with changed:
            assert changed.wait_for(condition, 5)

    monkeypatch.setattr(replaced_files_postgres, "cannot_be_handed", lambda _config: None)
    monkeypatch.setattr(replaced_files_postgres, "page", page)
    monkeypatch.setattr(replaced_files_postgres, "report", report)
    monkeypatch.setattr(recycle_bin, "take", lambda _file, windows: ("in_bin", None) if windows.here else None)
    monkeypatch.setattr(old_files_waiting, "_helper_seen_at", None)
    seen.until = until
    seen.mover = recycle_bin_mover.RecycleBinMover({}, lambda _config: True, windows=seen.windows, lease=lease)
    yield seen
    seen.mover.stop()


def test_a_server_in_the_desktop_session_takes_the_files_itself_on_a_thread_of_its_own(own):
    own.files.append(1)  # Left by the last run.
    own.mover.start()
    own.until(lambda: own.told == [(1, "in_bin", None)])
    assert old_files_waiting.being_moved()
    own.files.append(2)
    began = time.monotonic()
    old_files_waiting.announce()
    own.until(lambda: len(own.told) == 2)
    assert own.told[1] == (2, "in_bin", None) and time.monotonic() - began < 3
    assert len(own.threads) == 1 and threading.main_thread() not in own.threads
    own.mover.stop()
    assert not old_files_waiting.being_moved() and not any(thread.is_alive() for thread in own.threads)


def test_with_nothing_open_it_reads_nothing_until_a_file_is_recorded(own, monkeypatch):
    monkeypatch.setattr(recycle_bin_mover, "_HELD_SECONDS", 0.01)
    own.mover.start()
    own.until(lambda: own.looks == 1)
    time.sleep(0.2)
    assert own.looks == 1


def test_a_server_outside_the_desktop_session_moves_nothing_itself(own):
    own.windows.here = False
    own.files.append(1)
    own.mover.start()
    old_files_waiting.announce()
    assert own.mover._thread is None and own.looks == 0 and not old_files_waiting.being_moved()


@pytest.mark.parametrize("cannot,may_write", [("switched_off", True), ("unsupported", True), (None, False)])
def test_no_pass_runs_where_the_app_may_move_nothing(own, monkeypatch, cannot, may_write):
    monkeypatch.setattr(replaced_files_postgres, "cannot_be_handed", lambda _config: cannot)
    own.mover._may_write = lambda _config: may_write
    own.mover.start()
    assert own.mover._thread is None


def test_the_helper_and_the_server_run_the_same_loop_and_the_same_checks():
    import inspect

    from tests.py.test_recycle_bin_helper import program

    for source in (inspect.getsource(program.main), inspect.getsource(recycle_bin_mover.RecycleBinMover._run)):
        assert "recycle_bin_pass.keep_running(" in source and "recycle_bin.take" in source
