"""0979 on real isolated PostgreSQL: a statement that changes songs marks each of their albums once to be compared
again, and marks exactly the albums the two triggers before it (0260 and 0428, once per song) marked."""
from __future__ import annotations

import re
from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_discogs_corrections_postgres import DISCOGS, _artist_fallback, _lookup, _store_discogs
from tests.py.test_musicbrainz_corrections_postgres import _corrections, _decide

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "postgres"
SONGS = 40
# What each album is compared with.
ALBUMS = ("marks-musicbrainz", "marks-discogs", "marks-looked-up", "marks-both", "marks-neither")
OF = "where album_id in (select id from library.local_albums where album_key like 'marks-%')"
STATEMENTS = {
    "title": f"update library.local_tracks set title = title || ' again' {OF}",
    "artist": f"update library.local_tracks set artist_id = (select id from library.local_artists"
              f" where artist_key = 'marks-other') {OF}",
    "disc": f"update library.local_tracks set disc_number = 2 {OF}",
    "number": f"update library.local_tracks set track_number = track_number + 100 {OF}",
    "length": f"update library.local_tracks set duration_seconds = 251 {OF}",
    "nothing": f"update library.local_tracks set title = title, last_seen_at = now() {OF}",
    "one song": "update library.local_tracks set title = 'Alone' where track_key = 'marks-both-7'",
    "no album before": "update library.local_tracks set album_id = null where track_key = 'marks-both-8'",
    "no album after": "update library.local_tracks set album_id = (select id from library.local_albums"
                      " where album_key = 'marks-discogs') where track_key = 'marks-both-8'",
    "another album": "update library.local_tracks set album_id = (select id from library.local_albums"
                     " where album_key = 'marks-looked-up') where track_key like 'marks-musicbrainz-%'",
}


def _former_triggers():
    """The two triggers as their migrations made them, in place of the new one."""
    statements = ["drop trigger correction_songs_update on library.local_tracks;"]
    for name, trigger in (("0260_bound_musicbrainz_correction_reads.sql", "musicbrainz_correction_track_update"),
                          ("0428_keep_discogs_artist_header_details.sql", "discogs_correction_track_update")):
        source = (MIGRATIONS / name).read_text(encoding="utf-8")
        statements.append(re.search(rf"create trigger {trigger}\n.*?;", source, re.S)[0])
    return "\n".join(statements)


def _marks(connection):
    """The album of each mark each statement leaves, from none."""
    seen = {}
    # It marks an album whose songs move too, for its other local editions (0766).
    connection.execute("alter table library.local_tracks disable trigger local_tracks_other_edition_moved")
    for name, statement in STATEMENTS.items():
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(statement)
        seen[name] = [row["album_key"] for row in connection.execute(
            "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
            " join library.local_albums albums on albums.id = marks.album_id order by 1")]
    return seen


def test_a_statement_marks_the_albums_of_its_changed_songs_once(monkeypatch):
    setup_url, _repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into library.local_artists (library_id, artist_key, name) select library_id,"
                           " 'marks-other', 'Marks Other' from library.local_albums where album_key = 'rel-cedar'")
        connection.execute("insert into library.local_albums (library_id, artist_id, album_key, title)"
                           " select library_id, artist_id, key, key from library.local_albums, unnest(%s::text[]) key"
                           " where album_key = 'rel-cedar'", (list(ALBUMS),))
        connection.execute("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title,"
                           " disc_number, track_number, duration_seconds) select library_id, id, artist_id,"
                           " album_key || '-' || n, 'Song ' || n, 1, n, 200 from library.local_albums,"
                           " generate_series(1, %s) n where album_key like 'marks-%%'", (SONGS,))
        _store_discogs(connection, DISCOGS, "Amber Cedar", "Amberline", ["Song 1", "Song 2"])
        for album_key in ("marks-musicbrainz", "marks-both"):
            _decide(connection, album_key)
        _artist_fallback(connection, "marks-discogs", DISCOGS)
        for album_key in ("marks-looked-up", "marks-both"):
            _lookup(connection, album_key, DISCOGS)
        connection.commit()
        now = _marks(connection)
        connection.rollback()
        connection.execute(_former_triggers())
        before = _marks(connection)
        connection.rollback()

    assert len(before["title"]) == SONGS * 5, "one mark per song and trigger"
    for name in STATEMENTS:
        assert now[name] == sorted(set(before[name])), name
    assert now["title"] == now["artist"] == now["disc"] == now["number"] == [
        "marks-both", "marks-discogs", "marks-looked-up", "marks-musicbrainz"]
    assert now["length"] == ["marks-both", "marks-discogs", "marks-looked-up"]
    assert now["nothing"] == [] and now["one song"] == ["marks-both"]
    assert now["another album"] == [
        "marks-looked-up", "marks-musicbrainz"], "the album left and the album joined"
