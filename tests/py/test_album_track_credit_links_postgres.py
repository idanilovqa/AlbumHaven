"""Album Details links each name on a track's credit line to that artist's gallery (owner, 2026-12-14; mock6, approved
2026-12-15): one keyed read of the album's credited names, never more statements on a bigger library."""

from __future__ import annotations

from pathlib import Path

from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    watcher_repair_inventory,
)


def _album(fixture, folder: str, *, artist: str, titles: list[str], track_artists: list[str] | None = None):
    entries = []
    for number, title in enumerate(titles, start=1):
        entry = fixture.entry(f"{artist}/{folder}/{number:02d}.flac", artist=(track_artists or [artist] * len(titles))[number - 1],
                              album=folder)
        entry.update(album_artist=artist, year=2001, track_number=number, title=title)
        entries.append(entry)
    return entries


def _album_key(fixture, entry) -> str:
    from tests.e2e.support import isolatedPostgres

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return connection.execute(
            """select albums.album_key from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id
               join library.local_albums albums on albums.id = tracks.album_id
               where files.private_path = %s""", (str(Path(entry["path"])),),
        ).fetchone()["album_key"]


def test_live_album_details_link_each_credited_name_that_has_a_gallery(watcher_repair_inventory):
    from music_app.services import library_browse_postgres as browse

    fixture = watcher_repair_inventory
    album = _album(fixture, "Harbour Night", artist="Haven Band",
                   titles=["Signal (feat. Ada North)", "Plain", "Duet"],
                   track_artists=["Haven Band", "Haven Band", "Haven Band; Ada North; Nobody Listed"])
    guest_album = _album(fixture, "North Songs", artist="Ada North", titles=["Alone"])
    # A name with tracks in the library but no album of its own has no gallery to open.
    elsewhere = _album(fixture, "Other Night", artist="Third Band", titles=["Guest Spot"], track_artists=["Nobody Listed"])
    fixture.seed(*album, *guest_album, *elsewhere)

    payload = browse.PostgresLibraryBrowseRepository(fixture.config).build_album_detail_payload(_album_key(fixture, album[0]))

    rows = {row["title"]: row for row in payload["track_rows"]}
    assert rows["Signal"]["secondary_artist"] == "feat. Ada North"
    assert rows["Signal"]["secondary_credit"] == [{"lead": "feat. ", "name": "Ada North", "join": "", "artist": "Ada North"}]
    assert rows["Plain"]["secondary_credit"] is None
    assert rows["Duet"]["secondary_artist"] == "feat. Ada North, Nobody Listed"
    assert rows["Duet"]["secondary_credit"] == [
        {"lead": "feat. ", "name": "Ada North", "join": ", ", "artist": "Ada North"},
        {"name": "Nobody Listed", "join": "", "artist": None},
    ]
