"""A full relation publication writes the library in pages, never as one parameter.

The facts of every album went to the server as one JSON parameter. On a synthetic library of 14,673 albums that one statement
took 4 s, and reads beside it waited up to 1.4 s. Counted here without a database: the size of the largest parameter
does not grow with the library, and every row is sent exactly once. That pages publish the same rows as a full rebuild
is shown with a database by test_full_rescan_relation_publication_diff.py.
"""
from __future__ import annotations

import json

import pytest

from music_app.services import scoped_relation_projection as publication
from tests.py.fake_server_cursor import NamedCursors

_LARGEST_PARAMETER = 300_000


class _Connection(NamedCursors):
    """Answers the read of the stored keys and keeps every parameter it is sent."""

    def __init__(self, stored_keys=()):
        self.stored = list(stored_keys)
        self.sent = []

    def execute(self, sql, params=None):
        statement = " ".join(str(sql).split())
        self.sent.append((statement, dict(params or {})))
        rows = self.stored if statement.startswith("select") else []
        return type("Cursor", (), {"fetchall": lambda _self: rows, "fetchone": lambda _self: {"changed": 0},
                                   "rowcount": len((params or {}).get("row_ids", []))})()

    def rows_sent(self):
        return [row for _statement, params in self.sent for row in json.loads(_text(params.get("rows")) or "[]")]

    def largest_parameter(self):
        return max(len(_text(value)) for _statement, params in self.sent for value in params.values())


def _text(value):
    if value is None:
        return ""
    if hasattr(value, "obj"):
        return json.dumps(value.obj)
    return value if isinstance(value, str) else json.dumps(value)


def _facts(count):
    return [{"album_id": number, "album_key": f"album {number}", "source_rows": [{"title": "t" * 60}] * 12,
             "connection_keys": [f"artist:{number}"], "low_value_keys": [], "low_value_artists": []}
            for number in range(1, count + 1)]


def _entries(count):
    return [{"section": "artists", "entry_key": f"artist {number}", "payload": f"artist {number}",
             "sort_key": f"artist {number}", "artist_names": [f"artist {number}"], "connection_keys": [],
             "low_value_keys": []} for number in range(1, count + 1)]


@pytest.mark.parametrize("count", [20, 15_000])
def test_no_parameter_of_a_publication_grows_with_the_library(count):
    facts, entries = _facts(count), _entries(count)
    connection = _Connection()
    publication._write_facts_diff(connection, 1, facts)
    assert connection.rows_sent() == facts
    assert connection.largest_parameter() <= _LARGEST_PARAMETER

    connection = _Connection()
    publication._write_entries_diff(connection, 1, entries)
    assert connection.rows_sent() == entries
    assert connection.largest_parameter() <= _LARGEST_PARAMETER


def test_one_album_larger_than_a_page_is_sent_alone():
    facts = _facts(3)
    facts[1]["source_rows"] = [{"title": "t" * 1000}] * 1000
    connection = _Connection()
    publication._write_facts_diff(connection, 1, facts)
    pages = [json.loads(_text(params["rows"])) for _statement, params in connection.sent if "rows" in params]
    assert pages == [facts[:1], facts[1:2], facts[2:]]


def test_only_stored_rows_that_are_no_longer_wanted_are_deleted_in_pages():
    """15,000 stored albums, of which the 2,500 beyond the wanted 12,500 go."""
    connection = _Connection([{"album_id": number, "ctid": f"(7,{number})"} for number in range(1, 15_001)])
    publication._write_facts_diff(connection, 1, _facts(12_500))
    deleted = [params["row_ids"] for statement, params in connection.sent if statement.startswith("delete")]
    assert [row_id for page in deleted for row_id in page] == [f"(7,{number})" for number in range(12_501, 15_001)]
    assert len(deleted) > 1 and connection.largest_parameter() <= _LARGEST_PARAMETER
