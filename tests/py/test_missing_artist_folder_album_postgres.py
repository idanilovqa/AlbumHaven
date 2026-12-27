"""Songs without an artist tag among one album's songs, in real Postgres: a full scan, a repeated one and a small save
put them on that album under one key; a song whose number is taken stays off it, and no tag as read is changed."""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation,
    watcher_repair_inventory,
)

LACKING = (4, 5)


def _entries(fixture, numbers, *, artist="Owner", suffix=""):
    entries = []
    for number in numbers:
        entry = fixture.entry(f"Library/Harbour Lights/CD1/{number:02}{suffix}.flac", artist=artist,
                              album="Harbour Lights")
        entry.update(album_artist=artist, title=f"Harbour song {number}{suffix}", track_number=number,
                     duration_seconds=200 + number)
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
    assert stored == {**{f"{number:02}.flac": (key, "Owner", None) for number in named},
                      **{f"{number:02}.flac": (key, "Unknown Artist", None) for number in lacking}}


def test_live_a_scan_and_its_repeat_put_them_on_their_folder_s_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    entries = _entries(fixture, (1, 2, 3, 6)) + _entries(fixture, LACKING, artist="Unknown Artist")
    fixture.seed(*entries)
    first = _stored(fixture)
    key = first["01.flac"][0]
    assert key.startswith("owner::harbour lights")
    _expect(first, key, named=(1, 2, 3, 6), lacking=LACKING)

    fixture.seed(*entries)
    assert _stored(fixture) == first
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        cards = connection.execute("select distinct album_key from library.gallery_membership_entries"
                                   " where album_key like '%harbour lights%'").fetchall()
    assert [card["album_key"] for card in cards] == [key], "one card, none under Unknown Artist"


def test_live_a_small_save_puts_them_there_and_leaves_a_taken_number_alone(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.seed(*_entries(fixture, (1, 2, 3, 6)))
    key = _stored(fixture)["01.flac"][0]
    for added in (_entries(fixture, LACKING, artist="Unknown Artist"),
                  _entries(fixture, (3,), artist="Unknown Artist", suffix="b")):
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries={entry["path"]: entry for entry in added})
        _finish_live_reconciliation(fixture.config)

    stored = _stored(fixture)
    album_key, artist, problem = stored.pop("03b.flac")
    assert album_key != key and (artist, problem) == ("Unknown Artist", "Missing artist")
    _expect(stored, key, named=(1, 2, 3, 6), lacking=LACKING)
