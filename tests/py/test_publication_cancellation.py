"""A cancelled scan's publication stops early, and its cancel reaches only its own connection, only before the
commit (music_app/services/publication_cancellation.py)."""
from __future__ import annotations

import pytest

from music_app.services.publication_cancellation import NO_CANCELLATION, PublicationCancellation


class ScanWasCancelled(RuntimeError):
    pass


class CancelledStatement(RuntimeError):
    sqlstate = "57014"


class Connection:
    def __init__(self):
        self.cancel_requests = 0

    def cancel(self):
        self.cancel_requests += 1


def _cancellation(cancelled=False):
    state = {"cancelled": cancelled}
    return state, PublicationCancellation(lambda: state["cancelled"], ScanWasCancelled)


def test_check_passes_until_the_scan_is_cancelled_and_raises_the_scan_error_after():
    state, cancellation = _cancellation()
    cancellation.check()
    state["cancelled"] = True
    with pytest.raises(ScanWasCancelled):
        cancellation.check()


def test_a_request_reaches_the_bound_connection_and_nothing_before_or_after():
    _state, cancellation = _cancellation()
    connection = Connection()

    cancellation.request()  # before the publication connected
    assert connection.cancel_requests == 0
    with cancellation.bound(connection):
        cancellation.request()
        assert connection.cancel_requests == 1
    cancellation.request()  # the publication ended
    assert connection.cancel_requests == 1


def test_after_unbind_before_the_commit_a_request_sends_nothing():
    _state, cancellation = _cancellation()
    connection = Connection()
    with cancellation.bound(connection):
        cancellation.unbind()  # the commit guard decides from here
        cancellation.request()
    assert connection.cancel_requests == 0


def test_a_request_after_a_failed_publication_sends_nothing():
    _state, cancellation = _cancellation()
    connection = Connection()
    with pytest.raises(ValueError):
        with cancellation.bound(connection):
            raise ValueError("the publication failed")
    cancellation.request()
    assert connection.cancel_requests == 0


def test_a_statement_ended_by_the_cancel_raises_the_scan_error():
    state, cancellation = _cancellation()
    with pytest.raises(ScanWasCancelled) as raised:
        with cancellation.bound(Connection()):
            state["cancelled"] = True
            raise CancelledStatement("canceling statement due to user request")
    assert isinstance(raised.value.__cause__, CancelledStatement)


def test_a_statement_cancelled_without_a_cancelled_scan_keeps_its_own_error():
    _state, cancellation = _cancellation()
    with pytest.raises(CancelledStatement):
        with cancellation.bound(Connection()):
            raise CancelledStatement("canceling statement due to statement timeout")


def test_a_cancelled_statement_after_unbind_keeps_its_own_error():
    state, cancellation = _cancellation()
    with pytest.raises(CancelledStatement):
        with cancellation.bound(Connection()):
            cancellation.unbind()
            state["cancelled"] = True
            raise CancelledStatement("the commit itself was cancelled by someone else")


def test_another_error_of_a_cancelled_scan_keeps_its_own_error():
    state, cancellation = _cancellation()
    with pytest.raises(ValueError):
        with cancellation.bound(Connection()):
            state["cancelled"] = True
            raise ValueError("not a cancelled statement")


def test_no_cancellation_never_raises_and_binds_nothing():
    connection = Connection()
    with NO_CANCELLATION.bound(connection):
        NO_CANCELLATION.check()
        NO_CANCELLATION.unbind()
    assert connection.cancel_requests == 0
    assert not hasattr(NO_CANCELLATION, "request")
