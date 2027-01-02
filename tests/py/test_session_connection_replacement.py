"""A returned session connection is closed at once; the one that takes its place opens when no request runs.

A save returns two of them at its end. Opened right then, both took processor time from the request beside it: /status
beside a title save took 73 ms in the median instead of 50 (run 53326251971, 16 pairs)."""
import mmap
import threading
import time
from contextlib import contextmanager

import pytest

from music_app.services import foreground_requests, postgres_connections
from tests.py.test_postgres_connections import _URL, _open_connections, _wait_until, driver  # noqa: F401 (fixture)

LONGEST_WAIT_SECONDS = 2.0


@contextmanager
def _held(count: int):
    """`count` session connections lent at once, each to a thread of its own: a thread's second would be a deeper pool's."""
    lent, done, failures = threading.Semaphore(0), threading.Event(), []

    def hold():
        try:
            with postgres_connections.session_connection(_URL):
                lent.release()
                done.wait(20)
        except Exception as error:
            failures.append(error)
            lent.release()

    threads = [threading.Thread(target=hold, daemon=True) for _ in range(count)]
    for thread in threads:
        thread.start()
    try:
        for _thread in threads:
            assert lent.acquire(timeout=10)
        assert not failures
        yield
    finally:
        done.set()
        for thread in threads:
            thread.join(5)


@contextmanager
def _listener():
    """The job listener: one session connection for the app's whole life."""
    with _held(1):
        _wait_until(lambda: _idle() == 2)
        yield


def _pool(workload="session"):
    return postgres_connections._pools[(_URL, workload)]


def _idle() -> int:
    return _pool().get_stats()["pool_available"]


def _save() -> None:
    """A save holds two at once and returns both."""
    with _held(2):
        pass


def test_the_place_of_a_returned_connection_stays_empty_until_no_request_has_run_for_a_moment(driver):  # noqa: F811
    with _listener():
        with foreground_requests.foreground_request():
            opened = driver.attempts
            _save()
            assert len(_open_connections(driver)) == 1, "a returned one is closed, and its lock ends, at once"
            time.sleep(0.5)
            assert driver.attempts == opened, "a request is in flight"
        time.sleep(0.03)
        assert driver.attempts == opened, "the page's next request comes right after an answer"
        _wait_until(lambda: _idle() == 2)
        assert driver.attempts == opened + 2


def test_under_steady_requests_the_places_are_filled_after_the_longest_wait(driver):  # noqa: F811
    with _listener(), foreground_requests.foreground_request():
        _save()
        started = time.monotonic()
        _wait_until(lambda: _idle() == 2)
        assert LONGEST_WAIT_SECONDS - 0.2 < time.monotonic() - started < LONGEST_WAIT_SECONDS + 1


def test_they_open_one_after_the_other_and_a_request_in_between_holds_the_next_one_back(driver, monkeypatch):  # noqa: F811
    with _listener():
        connect, opening, requests = driver.connect, threading.Semaphore(1), []

        def one_at_a_time(*args, **options):
            assert opening.acquire(blocking=False), "two connections were being opened at once"
            try:
                if not requests:  # a request arrives while the first one opens
                    foreground_requests._started()
                    requests.append(1)
                time.sleep(0.05)
                return connect(*args, **options)
            finally:
                opening.release()

        monkeypatch.setattr(driver, "connect", one_at_a_time)
        _save()
        _wait_until(lambda: _idle() == 1)
        time.sleep(0.4)
        held_back = _idle()
        foreground_requests._finished()
        assert held_back == 1
        _wait_until(lambda: _idle() == 2)


def test_a_lease_that_finds_none_has_one_opened_at_once(driver):  # noqa: F811
    with _listener(), foreground_requests.foreground_request():
        _save()
        assert _idle() == 0
        opened = driver.attempts
        started = time.monotonic()
        _save()
        assert time.monotonic() - started < 0.5
        time.sleep(0.3)
        assert driver.attempts == opened + 2, "one for each of the save's two leases"
        assert _pool().get_stats()["pool_size"] == 3, "and the pool did not grow for them"


def test_a_full_pool_with_empty_places_still_serves_at_once(driver):  # noqa: F811
    with foreground_requests.foreground_request():
        with _held(8):
            pass
        assert _pool().get_stats()["pool_size"] == 8, "the empty places count as its connections"
        started = time.monotonic()
        with _held(8):
            assert time.monotonic() - started < 0.5


def test_a_pool_left_without_any_connection_serves_the_next_lease_at_once(driver, monkeypatch):  # noqa: F811
    monkeypatch.setitem(postgres_connections._SAVE_POOLS, ("session", 0), 1)
    with foreground_requests.foreground_request():
        with postgres_connections.session_connection(_URL):
            pass
        started = time.monotonic()
        with postgres_connections.session_connection(_URL):
            pass
        assert time.monotonic() - started < 0.5


@pytest.mark.parametrize("server_answers", [None, False, True])
def test_the_worker_process_fills_them_too_even_while_its_server_never_falls_quiet(driver, monkeypatch, server_answers):  # noqa: F811
    """The worker answers no requests. It sees one byte of its server's, or nothing where it runs without one."""
    if server_answers is not None:
        byte = mmap.mmap(-1, 1)
        byte[0] = server_answers
        monkeypatch.setattr(foreground_requests, "_server", byte)
    with _listener():
        _save()
        started = time.monotonic()
        _wait_until(lambda: _idle() == 2)
        took = time.monotonic() - started
    assert LONGEST_WAIT_SECONDS - 0.2 < took < LONGEST_WAIT_SECONDS + 1 if server_answers else 0.05 < took < 1


def test_closing_the_pools_neither_waits_for_an_empty_place_nor_fills_it(driver):  # noqa: F811
    with foreground_requests.foreground_request():
        with _listener():
            _save()
        opened = driver.attempts
        started = time.monotonic()
        postgres_connections.close_pools()
        assert time.monotonic() - started < 1
        time.sleep(0.3)
        assert driver.attempts == opened


def test_connections_that_are_reused_are_still_replaced_at_once(driver):  # noqa: F811
    with foreground_requests.foreground_request():
        with postgres_connections.pooled_connection(_URL) as connection:
            connection.close()
        started = time.monotonic()
        _wait_until(lambda: _pool("default").get_stats()["pool_available"] == 1)
        assert time.monotonic() - started < 0.5
