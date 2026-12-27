"""Stops a scan's publication early once its scan was cancelled.

A cancelled scan's publication is never committed: the commit guard refuses it. This makes the refusal arrive
between the publication's steps and inside a long statement, so a stop or a Cancel does not wait for work that
is thrown away.

The publication binds its own connection for the time before its commit. A cancel request reaches only that
connection, and only while it is bound: it is unbound before the commit and before the connection is handed
back to its pool, so a late request sends nothing to the connection's next user.
"""
from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any, Iterator


class PublicationCancellation:
    """`cancelled()` says whether the scan was cancelled; `error()` builds what the publication raises then."""

    def __init__(self, cancelled: Callable[[], bool], error: Callable[[], BaseException]):
        self._cancelled = cancelled
        self._error = error
        self._lock = threading.Lock()
        self._connection: Any = None

    def check(self) -> None:
        """Between two steps of the publication: raises once the scan was cancelled."""
        if self._cancelled():
            raise self._error()

    def request(self) -> None:
        """Called by whoever cancelled the scan, after it did: ends the statement the publication is running."""
        with self._lock:  # held while the request is sent, so `unbind` waits for it
            if self._connection is not None:
                self._connection.cancel()

    def unbind(self) -> None:
        """Before the commit: from here a request sends nothing."""
        with self._lock:
            self._connection = None

    @contextmanager
    def bound(self, connection: Any) -> Iterator[None]:
        """The publication's work on `connection`. While it is bound, a statement ended by a request raises the
        cancel error; a statement cancelled for any other reason, or after `unbind`, keeps its own error."""
        with self._lock:
            self._connection = connection
        try:
            yield
        except Exception as exc:
            with self._lock:
                still_bound = self._connection is not None
            if still_bound and _is_cancelled_statement(exc) and self._cancelled():
                raise self._error() from exc
            raise
        finally:
            self.unbind()


class _NoCancellation:
    """A publication nobody can cancel (a save, a watcher update): every call does nothing."""

    def check(self) -> None:
        return None

    def unbind(self) -> None:
        return None

    @contextmanager
    def bound(self, _connection: Any) -> Iterator[None]:
        yield


NO_CANCELLATION = _NoCancellation()


def _is_cancelled_statement(exc: BaseException) -> bool:
    return getattr(exc, "sqlstate", None) == "57014"  # query_canceled
