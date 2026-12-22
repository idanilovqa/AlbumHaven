from __future__ import annotations

import pytest

from tests.e2e.support import isolatedPostgres


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0]


class _Connection:
    """A role's connection: lists its sessions, ends the ones asked, and reports what remains."""

    def __init__(self, sessions, lingering_polls):
        self.sessions = sessions
        self.lingering_polls = lingering_polls
        self.terminated: list[int] = []
        self.autocommit = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, statement, params=()):
        if "application_name like" in statement:
            assert params == ("album-haven-e2e:isolated-app:%",)
            return _Result([{"pid": pid, "application_name": name} for pid, name in self.sessions])
        if "pg_terminate_backend" in statement:
            assert self.autocommit
            self.terminated.append(params[0])
            return _Result([{"pg_terminate_backend": True}])
        if "pid = any" in statement:
            remaining = len(params[0]) if self.lingering_polls > 0 else 0
            self.lingering_polls -= 1
            return _Result([{"remaining": remaining}])
        raise AssertionError(statement)


def _connector(connections):
    return lambda url: connections[url]


def test_only_sessions_of_an_isolated_app_that_has_exited_are_ended_and_awaited():
    setup = _Connection([
        (101, "album-haven-e2e:isolated-app:7176"),  # exited app
        (102, "album-haven-e2e:isolated-app:9000"),  # app still running
    ], lingering_polls=2)
    runtime = _Connection([
        (201, "album-haven-e2e:isolated-app:7176"),
        (202, "album-haven-e2e:isolated-app:8000"),  # state unknown: left alone
        (203, "album-haven-e2e:isolated-app:not-a-pid"),
    ], lingering_polls=0)
    states = {7176: "absent", 9000: "present", 8000: "unknown"}
    sleeps = []

    ended = isolatedPostgres.end_sessions_of_exited_isolated_apps(
        ("setup", "runtime"),
        connect=_connector({"setup": setup, "runtime": runtime}),
        process_state=states.__getitem__,
        sleep=sleeps.append,
    )

    assert ended == [101, 201]
    assert setup.terminated == [101] and runtime.terminated == [201]
    assert len(sleeps) == 2  # waited while the ended backend was still leaving


def test_a_session_that_will_not_end_fails_the_cleanup_once_the_wait_runs_out():
    clock = iter(range(100))
    stuck = _Connection([(101, "album-haven-e2e:isolated-app:7176")], lingering_polls=1_000)

    with pytest.raises(RuntimeError, match=r"1 session\(s\) of a stopped isolated app did not end within 3 s"):
        isolatedPostgres.end_sessions_of_exited_isolated_apps(
            ("setup",),
            wait_seconds=3,
            connect=_connector({"setup": stuck}),
            process_state=lambda pid: "absent",
            sleep=lambda seconds: None,
            monotonic=lambda: next(clock),
        )


def test_no_session_of_an_exited_app_means_no_wait():
    quiet = _Connection([(102, "album-haven-e2e:isolated-app:9000")], lingering_polls=1_000)

    assert isolatedPostgres.end_sessions_of_exited_isolated_apps(
        ("setup",),
        connect=_connector({"setup": quiet}),
        process_state=lambda pid: "present",
        sleep=lambda seconds: pytest.fail("nothing to wait for"),
    ) == []
    assert quiet.terminated == []
