"""The named (server-side) cursor of a stand-in connection: its ``execute`` answers, ``fetchmany`` pages the answer."""
from __future__ import annotations


class FakeServerCursor:
    def __init__(self, connection):
        self._connection = connection

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        return False

    def execute(self, sql, params=None):
        self._rows = list(self._connection.execute(sql, params).fetchall())
        return self

    def fetchmany(self, size):
        page, self._rows = self._rows[:size], self._rows[size:]
        return page


class NamedCursors:
    """For a stand-in connection that has ``execute`` only."""

    def cursor(self, *, name):
        return FakeServerCursor(self)
