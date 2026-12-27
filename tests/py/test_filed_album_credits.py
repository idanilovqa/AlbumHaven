"""A publication's owner credits for an album a saved release files under its band: left out before the write, with
one read for all the albums, and no read where no owner credit is written."""
from __future__ import annotations

from music_app.services import scan_cache_persistence as persistence


class _Connection:
    def __init__(self, filed):
        self.filed, self.asked = filed, []

    def execute(self, sql, params):
        assert sql is persistence._FILED_ALBUM_KEYS_SQL
        self.asked.append(params["album_keys"])
        return self

    def fetchall(self):
        return [{"album_key": key} for key in self.filed]


def _credit(album, artist, kind="owner"):
    return {"album_key": album, "artist_key": artist, "featured_kind": kind, "metadata": "{}"}


def test_the_filed_albums_are_read_once_and_only_their_owner_credits_are_left_out():
    rows = [_credit("ada north::tidewater", "ada north"), _credit("ada north::tidewater", "ben south", "featured"),
            _credit("ada north::saltwind", "ada north"), _credit("ada north::saltwind", "cy west", "featured"),
            _credit("ada north::saltwind", "ben south")]
    connection = _Connection(["ada north::saltwind"])
    assert persistence._unfiled_credits(connection, rows) == [rows[0], rows[1], rows[3]]
    assert connection.asked == [["ada north::saltwind", "ada north::tidewater"]]


def test_no_owner_credit_asks_nothing_and_no_filed_album_keeps_every_row():
    featured = [_credit("ada north::tidewater", "ben south", "featured")]
    connection = _Connection([])
    assert persistence._unfiled_credits(connection, featured) is featured and connection.asked == []
    rows = [_credit("ada north::tidewater", "ada north"), *featured]
    assert persistence._unfiled_credits(connection, rows) is rows and len(connection.asked) == 1


def test_the_upsert_itself_reads_no_filing_per_credit():
    assert "filed_by_choice" not in persistence._upsert_local_album_featured_artist_sql()
    assert "filed_by_choice" in persistence._FILED_ALBUM_KEYS_SQL
