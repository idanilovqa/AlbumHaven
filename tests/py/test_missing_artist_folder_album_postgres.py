"""Songs without an artist tag among one album's songs, in real Postgres: a full scan, a repeated one and a small save
put them on that album under one key; a song whose number is taken stays off it, and no tag as read is changed."""
from __future__ import annotations

from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation,
    watcher_repair_inventory,
)


def _entries(fixture, numbers, *, artist="Owner", suffix="", disc=1):
    folder = {1: "CD1_320", 2: "CD2_160"}[disc]
    entries = []
    for number in numbers:
        entry = fixture.entry(f"Library/Harbour Lights/{folder}/{disc}{number:02}{suffix}.flac", artist=artist,
                              album="Harbour Lights")
        entry.update(album_artist=artist, title=f"Harbour song {disc}-{number}{suffix}", track_number=number,
                     disc_number=disc, duration_seconds=200 * disc + number)
        entries.append(entry)
    return entries


def _stored(fixture):
    """Every stored song by file name: (its album's key, the album artist and the problem of its file entry)."""
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = connection.execute("""
            select files.private_path, albums.album_key,
              files.metadata #>> '{scan_cache,file_entry,album_artist}' as album_artist,
              files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' as problem
            from library.local_track_files files join library.local_tracks tracks on tracks.id = files.track_id
            left join library.local_albums albums on albums.id = tracks.album_id
            where files.scan_cache_stale is false""").fetchall()
    return {row["private_path"].replace("\\", "/").rsplit("/", 1)[-1]:
            (row["album_key"], row["album_artist"], row["problem"]) for row in rows}


def _expect(stored, key, *, named, lacking):
    assert stored == {**{f"{name}.flac": (key, "Owner", None) for name in named},
                      **{f"{name}.flac": (key, "Unknown Artist", None) for name in lacking}}


def _inventory(fixture):
    """The albums that hold songs, the songs, their files and the album's gallery rows, as stored."""
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return {name: [dict(row) for row in connection.execute(sql).fetchall()] for name, sql in {
            "albums": """select albums.id, albums.album_key, albums.title, albums.release_year, artists.name as artist,
                           albums.metadata ->> 'album_artist' as album_artist,
                           albums.metadata ->> 'featured_artists' as featured_artists
                         from library.local_albums albums
                         left join library.local_artists artists on artists.id = albums.artist_id
                         where exists (select from library.local_tracks tracks where tracks.album_id = albums.id)
                         order by albums.id""",
            "songs": """select id, album_id, track_key, title, disc_number, track_number, duration_seconds
                        from library.local_tracks order by id""",
            "files": "select id, track_id, private_path from library.local_track_files order by id",
            "gallery": """select distinct artist_id, artist_display, album_key, album_year, payload
                          from library.gallery_membership_entries where album_key like '%harbour lights%'
                          order by artist_id, album_key, payload""",
        }.items()}


def test_live_a_scan_puts_six_songs_on_their_album_and_a_second_scan_changes_nothing(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    entries = [*_entries(fixture, (1, 2, 3, 7, 10, 11)), *_entries(fixture, (1, 3, 4, 5, 6, 7, 8, 9, 10, 11), disc=2),
               *_entries(fixture, (4, 5, 6, 8, 9), artist="Unknown Artist"),
               *_entries(fixture, (2,), artist="Unknown Artist", disc=2)]
    fixture.seed(*entries)

    stored = _stored(fixture)
    key = stored["101.flac"][0]
    assert key.startswith("owner::harbour lights")
    lacking = ("104", "105", "106", "108", "109", "202")
    _expect(stored, key, lacking=lacking, named=[
        f"{disc}{number:02}" for disc in (1, 2) for number in range(1, 12) if f"{disc}{number:02}" not in lacking])
    first = _inventory(fixture)
    [album] = first["albums"]
    assert (album["artist"], album["album_artist"], album["featured_artists"]) == ("Owner", "Owner", "[]")
    assert len(first["songs"]) == len(first["files"]) == 22
    detail = PostgresLibraryBrowseRepository(fixture.config).build_album_detail_payload(key)
    shown = {(track["disc_number"], track["track_number"]): track["artist"] for track in detail["tracks"]}
    assert shown == {(int(name[0]), int(name[1:])): "Unknown Artist" if name in lacking else "Owner"
                     for name in (f"{disc}{number:02}" for disc in (1, 2) for number in range(1, 12))}, "all 22 are shown"
    assert first["gallery"] and {row["album_key"] for row in first["gallery"]} == {key}, "one card, none under Unknown Artist"

    fixture.seed(*entries)
    assert _stored(fixture) == stored
    assert _inventory(fixture) == first


def test_live_a_small_save_puts_them_there_and_leaves_a_taken_number_alone(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.seed(*_entries(fixture, (1, 2, 3, 6)))
    key = _stored(fixture)["101.flac"][0]
    for added in (_entries(fixture, (4, 5), artist="Unknown Artist"),
                  _entries(fixture, (3,), artist="Unknown Artist", suffix="b")):
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries={entry["path"]: entry for entry in added})
        _finish_live_reconciliation(fixture.config)

    stored = _stored(fixture)
    album_key, artist, problem = stored.pop("103b.flac")
    assert album_key != key and (artist, problem) == ("Unknown Artist", "Missing artist")
    _expect(stored, key, named=("101", "102", "103", "106"), lacking=("104", "105"))
