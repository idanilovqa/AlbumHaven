"""library.mark_discogs_correction_album on the fully migrated database: a changed tag marks an album corrected by a
Discogs release, by a web page alone, and no other (real Postgres). Delivery 2 and Delivery 3 each replaced the function
whole, so the body applied last must hold both parts. The label inputs' both parts: test_musicbrainz_label_input_postgres.
"""
from __future__ import annotations

import re
from pathlib import Path

import psycopg
import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_discogs_corrections_postgres import _artist_fallback, _lookup, _store_discogs
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "postgres"
DISCOGS = 4401
ALBUM = "rel-none"  # MusicBrainz has no release of it, so nothing but this function marks it.
_OF_THE_ALBUM = "(select id from library.local_albums where album_key = 'rel-none')"
EDITS = {
    "a song retitled": f"update library.local_tracks set title = 'Sung' where track_number = 1 and album_id = {_OF_THE_ALBUM}",
    "a song added": "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                    " track_number, duration_seconds, metadata) select library_id, id, artist_id, 'rel-none-3', 'Song 3', 1, 3,"
                    " 200, '{}'::jsonb from library.local_albums where album_key = 'rel-none'",
    "a song removed": f"delete from library.local_tracks where track_number = 2 and album_id = {_OF_THE_ALBUM}",
    "the album retitled": "update library.local_albums set title = 'Nothing More' where album_key = 'rel-none'",
    "the artist renamed": "update library.local_artists set name = 'Nobody Else' where artist_key = 'rel-unmatched'",
}


def _page(connection, host, *, paired=True):
    connection.execute(
        "insert into library.web_release_pages (library_id, album_key, url, site, observed_at, file_pairs, decided_by)"
        " select library_id, album_key, %s, %s, %s, %s::jsonb, %s from library.local_albums where album_key = %s",
        (f"https://{host}/album", host, NOW, "[]" if paired else None, "m" if paired else None, ALBUM))


def _by_lookup(connection):
    _store_discogs(connection, DISCOGS, "Nothing", "Nobody", ["Song 1", "Song 2"])
    _lookup(connection, ALBUM, DISCOGS)


def _by_artist(connection):
    _store_discogs(connection, DISCOGS, "Nothing", "Nobody", ["Song 1", "Song 2"])
    _artist_fallback(connection, ALBUM, DISCOGS)


def _by_two_pages(connection):
    _page(connection, "tapes.example")
    _page(connection, "vinyl.example")


SOURCES = {
    "a Discogs release found for it": (_by_lookup, True),
    "a Discogs release of its artist": (_by_artist, True),
    "two web pages paired with its files": (_by_two_pages, True),
    "a web page that pairs nothing": (lambda connection: _page(connection, "tapes.example", paired=False), False),
    "nothing": (lambda _connection: None, False),
}


@pytest.fixture()
def connection(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as opened:
        yield opened


def test_a_changed_tag_marks_an_album_with_a_discogs_release_or_a_paired_page_and_no_other(connection):
    marked = {}
    for source, (give, _marks) in SOURCES.items():
        for edit, sql in EDITS.items():
            with connection.transaction():
                give(connection)
                connection.execute("delete from library.musicbrainz_correction_refresh_marks")
                changed = connection.execute(sql).rowcount
                assert changed == 1, edit
                marked[source, edit] = [row["album_key"] for row in connection.execute(
                    "select distinct albums.album_key from library.musicbrainz_correction_refresh_marks marks"
                    " join library.local_albums albums on albums.id = marks.album_id").fetchall()]
                raise psycopg.Rollback

    assert marked == {(source, edit): [ALBUM] if marks else [] for source, (_give, marks) in SOURCES.items() for edit in EDITS}


def test_the_last_definition_is_the_keyed_one_with_the_paired_page_beside_it():
    """0969's body word for word but for the page, so a match is still asked for by its key."""
    definition = re.compile(r"create or replace function library\.mark_discogs_correction_album\(.*?^\$\$;", re.S | re.M)
    bodies = {path.name[:4]: found.group(0) for path in sorted(MIGRATIONS.glob("*.sql"))
              if (found := definition.search(path.read_text(encoding="utf-8")))}
    page = re.compile(r",\s+\(select true from library\.web_release_pages pages\s+where pages\.library_id = (\w+)\.library_id"
                      r" and pages\.album_key = \1\.album_key\s+and pages\.file_pairs is not null limit 1\)")
    keyed, pages = page.subn("", bodies[max(bodies)])

    assert max(bodies) > "0969" and pages == 4 and keyed == bodies["0969"]
