"""A full publication hands the gallery function only the albums that differ, counted without a database."""
from __future__ import annotations

import pytest

from music_app.services import gallery_projection_postgres as gallery


def _membership(number, *, artist="artist", year=2000):
    return {"artist_id": artist, "album_key": f"album {number:06d}", "artist_sort": [artist], "artist_display": artist,
            "album_year": year, "album_sort": "title", "payload": {"track_count": 1}}


class _Stored:
    def __init__(self, rows):
        self.rows, self.statements = list(rows), 0

    def execute(self, _sql, params):
        self.statements += 1
        page, self.rows = self.rows[:params["page_rows"]], self.rows[params["page_rows"]:]
        return type("Cursor", (), {"fetchall": lambda _self: page})()


@pytest.mark.parametrize("count", [20, 15_000])
def test_only_the_albums_that_differ_are_named_whatever_the_librarys_size(count):
    stored = [_membership(number) for number in range(count)]
    desired = [_membership(number) for number in range(1, count)]  # album 0 is gone
    desired[0] = _membership(1, year=2001)  # a changed column
    desired[1] = {**desired[1], "payload": {"track_count": 2}}
    desired[2] = _membership(3, artist="another artist")
    desired.append(_membership(count))  # a new album
    connection = _Stored(stored)
    assert gallery._album_keys_that_differ(connection, 1, "scope", desired) == {
        f"album {number:06d}" for number in (0, 1, 2, 3, count)}
    assert connection.statements == count // gallery._MEMBERSHIP_PAGE_ROWS + 1


def test_an_unchanged_scope_names_no_album():
    rows = [_membership(number) for number in range(1500)]
    assert gallery._album_keys_that_differ(_Stored(rows), 1, "scope", rows) == set()
