"""One field of an album is undone in the Edits Queue and the others are written. The written title gives the songs'
album another key, or puts them on a new album row. The undone field stays undone there: the comparison finds the
decision, and nothing writes the value. Real tagged MP3 files, the real writer, a throwaway database."""
from __future__ import annotations

import asyncio
from pathlib import Path

from mutagen.id3 import ID3, TALB
import pytest

from music_app.routes.musicbrainz_corrections_writer_asgi import MusicBrainzCorrectionsWriter
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_always_save_rows_postgres import (  # noqa: F401 (live fixture)
    ALBUM, ARTIST, TITLES, _rows, edit_route)
from tests.py.test_edits_queue_writes_its_own_song_postgres import _publish
from tests.py.test_musicbrainz_corrections_postgres import (
    BOX, _credit, _decide, _medium, _propose, _store_release)
from tests.py.test_musicbrainz_release_identity_postgres import NOW

CORRECTED = "Row Album Restored"


def _tags(route, frame):
    return {str(ID3(path).get(frame)) for path in route.entries}


def _matched(route, album_key):
    """What the matcher stores for the album: its release, and the year that release proposes."""
    with isolatedPostgres._connect(route.setup_url) as connection:
        if connection.execute("select 1 from library.local_album_musicbrainz_releases where album_key = %s",
                              (album_key,)).fetchone() is None:
            _decide(connection, album_key, release=BOX)
        if connection.execute("select 1 from library.local_album_musicbrainz_proposals where album_key = %s",
                              (album_key,)).fetchone() is None:
            _propose(connection, album_key, "year", "2026", "1977", "original_year")


@pytest.mark.parametrize("title_written_by", ["the corrections writer", "another program"])
def test_a_year_undone_alone_stays_undone_once_the_title_is_written(edit_route, title_written_by):  # noqa: F811
    route = edit_route
    _publish(route, *route.entries)
    key = route.album["album_key"]
    with isolatedPostgres._connect(route.setup_url) as connection:
        _store_release(connection, BOX, CORRECTED, _credit(ARTIST),
                       [_medium(1, *((title, ARTIST) for title in TITLES))])
    _matched(route, key)
    repository = MusicBrainzCorrectionsPostgresRepository(route.config)
    repository.refresh(observed_at=NOW)

    def states(album_key):
        return {row["field"]: row["state"] for row in repository.album_rows(album_key=album_key)
                if row["field"] in ("album", "year")}

    assert states(key) == {"album": "applied", "year": "applied"}
    year = {"album_key": key, "field": "year", "disc_number": 0, "track_number": 0,
            "current_value": "2026", "proposed_value": "1977"}
    assert MusicBrainzCorrectionService(repository, now=lambda: NOW).decide_rows(
        action="undo", section="applied", rows=[year], actor_account_id=None) == 1
    assert states(key) == {"album": "applied", "year": "undone"}

    writer = MusicBrainzCorrectionsWriter(route.app, now=lambda: NOW)
    if title_written_by == "another program":
        for path in route.entries:
            tags = ID3(path)
            tags.setall("TALB", [TALB(encoding=3, text=[CORRECTED])])
            tags.save(path)
        _publish(route, *route.entries)
    else:
        picked = [{**row, "album_key": key} for row in repository.album_write(album_key=key, picked=True)["rows"]
                  if row["field"] == "album"]
        assert asyncio.run(writer._write_album(key, picked, None)) == 1
    assert (_tags(route, "TALB"), _tags(route, "TDRC")) == ({CORRECTED}, {"2026"})

    albums = _rows(route.setup_url, """select distinct albums.album_key, albums.title from library.local_tracks tracks
        join library.local_albums albums on albums.id = tracks.album_id""")
    assert [row["title"] for row in albums] == [CORRECTED]
    corrected = albums[0]["album_key"]
    assert corrected != key and not _rows(
        route.setup_url, "select 1 from library.local_albums where title = %s", (ALBUM,))
    decided = _rows(route.setup_url, """select field, decision from library.local_album_musicbrainz_correction_decisions
        where album_key = %s and field = 'year'""", (corrected,))
    assert [tuple(row.values()) for row in decided] == [("year", "undone")], "there before any comparison"

    _matched(route, corrected)
    repository.refresh(observed_at=NOW)
    assert states(corrected) == {"year": "undone"}
    asyncio.run(writer._write_album(corrected, None, None))
    assert _tags(route, "TDRC") == {"2026"}, "nothing wrote the year"
    assert all(Path(path).is_file() for path in route.entries)
