"""The record of album titles a user set in Edit Tags: what a save writes and what a build reads."""
from __future__ import annotations

from music_app.services.album_title_typos import titles_set_by_user
from music_app.services.user_titled_albums import (
    record_titles_set_by_a_save, title_identity, titles_set_by_user_for_build,
)


class _Connection:
    def __init__(self, rows=()):
        self.calls, self._rows = [], list(rows)

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        return self

    def fetchall(self):
        return self._rows


def _entry(album, artist="Singer One", edition=""):
    return {"album": album, "album_artist": artist, "edition": edition}


def test_a_save_records_only_the_titles_it_changed():
    connection = _Connection()
    previous = {"a": _entry("Gospel Of Poets"), "b": _entry("Gospel Of Poets"), "c": _entry("Gospel Of Poets")}
    updated = {"a": _entry("Gospel Of Peots"), "b": _entry("Gospel Of Peots"), "c": _entry("gospel of poets")}

    assert record_titles_set_by_a_save(connection, previous, updated, account_id=7) == 1

    ((sql, params),) = connection.calls
    assert "insert into library.user_titled_albums" in sql
    assert (params["artists"], params["titles"], params["editions"], params["account_id"]) == (
        [title_identity(_entry("Gospel Of Peots"))[0]], ["gospel of peots"], [""], 7)


def test_a_save_that_changes_no_title_or_blanks_it_writes_nothing():
    connection = _Connection()
    assert record_titles_set_by_a_save(
        connection, {"a": _entry("Gospel Of Poets"), "b": _entry("Gospel Of Poets")},
        {"a": _entry("Gospel Of Poets"), "b": _entry("")}, account_id=7) == 0
    assert connection.calls == []


def test_a_build_reads_its_own_titles_once_and_holds_them_only_while_it_runs():
    identity = title_identity(_entry("Gospel Of Peots"))
    connection = _Connection([identity])
    entries = [_entry("Gospel Of Peots"), _entry("Gospel Of Poets"), _entry("Gospel Of Poets"), _entry("")]

    with titles_set_by_user_for_build(connection, entries):
        assert titles_set_by_user.get() == frozenset({identity})
    assert titles_set_by_user.get() == frozenset()

    ((sql, params),) = connection.calls
    assert "title_key = any(" in sql
    assert params == {"titles": ["gospel of peots", "gospel of poets"]}


def test_a_build_of_untitled_files_reads_nothing():
    connection = _Connection()
    with titles_set_by_user_for_build(connection, [_entry("")]):
        assert titles_set_by_user.get() == frozenset()
    assert connection.calls == []
