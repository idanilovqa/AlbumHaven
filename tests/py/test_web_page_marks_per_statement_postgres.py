"""0984 on real isolated PostgreSQL: a statement that changes songs marks an album compared with a web page only once to
be compared again, as the triggers before 0979 marked it once per song."""
from __future__ import annotations

import json

from tests.e2e.support import isolatedPostgres
from tests.py.test_correction_marks_per_statement_postgres import SONGS, _former_triggers, _marks
from tests.py.test_musicbrainz_corrections_postgres import _corrections
from tests.py.test_musicbrainz_release_identity_postgres import NOW


def test_a_statement_marks_an_album_that_only_a_web_page_is_compared_with_once(monkeypatch):
    setup_url, _repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into library.local_artists (library_id, artist_key, name) select library_id,"
                           " 'marks-other', 'Marks Other' from library.local_albums where album_key = 'rel-cedar'")
        connection.execute("insert into library.local_albums (library_id, artist_id, album_key, title)"
                           " select library_id, artist_id, key, key from library.local_albums,"
                           " unnest(array['marks-paired', 'marks-unpaired']) key where album_key = 'rel-cedar'")
        connection.execute("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title,"
                           " disc_number, track_number, duration_seconds) select library_id, id, artist_id,"
                           " album_key || '-' || n, 'Song ' || n, 1, n, 200 from library.local_albums,"
                           " generate_series(1, %s) n where album_key like 'marks-%%'", (SONGS,))
        # Two pages of one album still leave one mark.
        for album_key, page, paired in (("marks-paired", 1, True), ("marks-paired", 2, True), ("marks-unpaired", 1, False)):
            pairs = [{"local_track_id": row["id"], "disc": 1, "number": row["track_number"], "artist": None}
                     for row in connection.execute(
                         "select tracks.id, tracks.track_number from library.local_tracks tracks"
                         " join library.local_albums albums on albums.id = tracks.album_id where albums.album_key = %s"
                         " order by tracks.track_number", (album_key,)).fetchall()]
            connection.execute(
                "insert into library.web_release_pages (library_id, album_key, url, site, title, artist, proves_album,"
                " observed_at, file_pairs, decided_by, file_count) select library_id, album_key, %s, 'example.com', 'Marks',"
                " 'Amberline', true, %s, %s::jsonb, %s, %s from library.local_albums where album_key = %s",
                (f"https://example.com/release/{page}", NOW, json.dumps(pairs) if paired else None,
                 "m" if paired else None, len(pairs), album_key))
        assert connection.execute(
            "select not exists (select 1 from library.local_album_musicbrainz_releases where album_key like 'marks-%')"
            " and not exists (select 1 from library.local_album_discogs_releases where album_key like 'marks-%')"
            " and not exists (select 1 from library.local_album_discogs_lookups where album_key like 'marks-%') as alone"
        ).fetchone()["alone"], "nothing but its page"
        connection.commit()
        now = _marks(connection)
        connection.rollback()
        connection.execute(_former_triggers())
        before = _marks(connection)
        connection.rollback()

    assert before["title"] == before["length"] == ["marks-paired"] * SONGS, "one mark per song"
    for name, albums in now.items():
        assert albums == sorted(set(before[name])), name
    for name in ("title", "artist", "disc", "number", "length"):
        assert now[name] == ["marks-paired"], name
    assert now["nothing"] == []
