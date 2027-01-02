"""Joining two albums by a save leaves one card: the emptied album is in no gallery page, artist page or search as soon
as the save has committed, before any background owner runs (real Postgres). So a reload in that moment shows one card
too. The number beside the artist in the tree follows with the gallery's publication, which the save queues at its end.

- "published": the save publishes its own albums.
- "deferred": another transaction's library-wide mark is not drained yet, so the save's publication waits.
- "behind": the gallery the reader opens is one generation behind, so the save's patch leaves it to the background.
"""
from __future__ import annotations

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_always_save_postgres import (  # noqa: F401 (live fixtures)
    ALBUM,
    _hold_background_owners,
    _hold_library_wide_marker,
    _lower_one_header,
    _rename,
    _rows,
    library,
    no_autovacuum,
)
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

TARGET = "Second Harbor"


def _shown(fixture):
    """The album names a reload shows: the gallery's cards, a search for either album, and the artist's tree count."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)

    def names(payload):
        return sorted(str(album.get("name")) for group in payload.get("artist_groups") or []
                      for album in group.get("albums") or [])

    gallery = repository.build_root_startup_preview_payload(query_params={"gallery_page_size": 50})
    artist = repository.build_selected_artist_payload(query_params={"artist": "Owner"})
    return {
        "gallery": names(gallery),
        "artist": names(artist),
        "search emptied": names(repository.build_search_payload(query_params={"q": ALBUM, "surface": "albums"})),
        "search joined": names(repository.build_search_payload(query_params={"q": TARGET, "surface": "albums"})),
        "tree": [(row.get("artist"), row.get("count")) for row in
                 repository.build_root_sidebar_payload()["artists_sidebar"]],
    }


@pytest.mark.parametrize("state", ["published", "deferred", "behind"])
def test_live_joining_two_albums_leaves_one_card_before_any_background_work(library, monkeypatch, state):
    fixture = library
    target = fixture.entry(f"Owner/{TARGET}/01.flac", album=TARGET)
    fixture.seed(*fixture.tracks, target)
    before = _shown(fixture)
    assert before["gallery"] == sorted([ALBUM, TARGET]), before
    if state == "behind":
        _lower_one_header(fixture)
    owners = (_hold_library_wide_marker(fixture, monkeypatch) if state == "deferred"
              else _hold_background_owners(monkeypatch))

    _rename(fixture, TARGET)

    # The renamed album's row may be kept, empty, for its songs' return: the albums are those that hold a song.
    [left] = _rows(fixture, "select title from library.local_albums where title = any(%s)"
                            " and exists (select 1 from library.local_tracks held"
                            "             where held.album_id = local_albums.id)", ([ALBUM, TARGET],))
    assert left["title"] == TARGET
    at_once = _shown(fixture)
    owners.run_owners()
    settled = _shown(fixture)
    assert before["tree"] == [("Owner", 2)], before
    assert settled["gallery"] == settled["artist"] == settled["search joined"] == [TARGET], settled
    assert settled["tree"] == [("Owner", 1)], settled
    assert [artist for artist, _count in at_once.pop("tree")] == ["Owner"]
    settled.pop("tree")
    assert at_once == settled, "a reload right after the save shows other cards than after the background work"


def _kept_without_songs(fixture):
    return [row["title"] for row in _rows(fixture, """
        select albums.title from library.local_albums_without_songs kept
        join library.local_albums albums
          on albums.library_id = kept.library_id and albums.album_key = kept.album_key
        order by albums.title""")]


def _joined(fixture, monkeypatch, *, after_seed=None):
    """The saved album renamed onto another that holds a song, and the background work of that save done: its row
    is kept without songs and no page shows its card."""
    target = fixture.entry(f"Owner/{TARGET}/01.flac", album=TARGET)
    fixture.seed(*fixture.tracks, target)
    if after_seed is not None:
        after_seed()
    owners = _hold_background_owners(monkeypatch)
    _rename(fixture, TARGET)
    assert _kept_without_songs(fixture) == [ALBUM]
    assert _shown(fixture)["gallery"] == [TARGET], "the card is gone with the save"
    owners.run_owners()
    assert _kept_without_songs(fixture) == [ALBUM], "a publication of an album without songs keeps the row"
    assert _shown(fixture)["gallery"] == [TARGET]
    return target, owners


def _assert_shown_again(fixture):
    assert _kept_without_songs(fixture) == [], "the album holds songs: the publication forgot it was kept"
    shown = _shown(fixture)
    assert shown["gallery"] == shown["artist"] == sorted([ALBUM, TARGET]), shown


def test_live_an_album_renamed_back_from_a_join_is_shown_again_by_the_saves_publication(library, monkeypatch):
    fixture = library
    _target, owners = _joined(fixture, monkeypatch)

    _rename(fixture, ALBUM)
    owners.run_owners()

    _assert_shown_again(fixture)


def test_live_a_new_file_of_an_album_kept_without_songs_shows_the_album_again(library, monkeypatch):
    """A watcher pass finds a file tagged with the kept album: the album holds a song and its card is back."""
    from tests.py.test_isolated_postgres_live import _finish_live_reconciliation

    fixture = library
    _target, owners = _joined(fixture, monkeypatch)
    found = fixture.entry(f"Owner/{ALBUM}/04.flac", album=ALBUM)

    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={found["path"]: found})
    owners.run_owners()
    _finish_live_reconciliation(fixture.config)

    _assert_shown_again(fixture)


def test_live_a_full_scan_that_finds_a_file_of_an_album_kept_without_songs_shows_the_album_again(
        library, monkeypatch):
    fixture = library
    target, _owners = _joined(fixture, monkeypatch)
    found = fixture.entry(f"Owner/{ALBUM}/04.flac", album=ALBUM)

    fixture.seed(*fixture.tracks, target, found)

    _assert_shown_again(fixture)


def test_live_a_save_whose_album_is_merged_into_one_kept_without_songs_shows_that_album_again(library, monkeypatch):
    """The kept album's stored key is not the one its tags give (an album stored by an earlier key rule), so a save
    that names it writes a second row of the same identity, and the save's merge of the two gives the song to
    the older row: the one kept without songs."""
    from tests.py.test_isolated_postgres_live import _finish_live_reconciliation

    fixture = library
    kept = {}

    def store_by_an_earlier_key():
        [row] = _rows(fixture, "update library.local_albums set album_key = album_key || '::canonical-artist'"
                               " where title = %s returning id, album_key", (ALBUM,))
        kept.update(row)
        _finish_live_reconciliation(fixture.config)
        assert _shown(fixture)["gallery"] == sorted([ALBUM, TARGET]), "the fixture: both albums are shown"

    target, owners = _joined(fixture, monkeypatch, after_seed=store_by_an_earlier_key)
    previous = {target["path"]: dict(target)}
    updated = {target["path"]: {**target, "album": ALBUM}}
    options = dict(changed_paths=set(previous), previous_file_entries=previous, updated_file_entries=updated,
                   changed_field_names={"album"})

    fixture.adapter.validate_structural_tag_edit(**options)
    fixture.adapter.persist_structural_tag_edit(**options)
    owners.run_owners()

    albums = _rows(fixture, """
        select albums.id, albums.album_key, count(tracks.id) as songs from library.local_albums albums
        left join library.local_tracks tracks on tracks.album_id = albums.id
        where albums.title = %s group by albums.id""", (ALBUM,))
    assert [(row["id"], row["album_key"], row["songs"]) for row in albums] == [(kept["id"], kept["album_key"], 1)], (
        "the two rows of one identity were merged into the older one, which was kept without songs")


_ALBUM_FILES_SQL = """
    select albums.library_id, albums.album_key, files.private_path as path, tracks.id as track_id, tracks.title,
           tracks.track_number, tracks.disc_number
    from library.local_albums albums
    join library.local_tracks tracks on tracks.library_id = albums.library_id and tracks.album_id = albums.id
    join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
    where albums.title = %s
    order by files.private_path"""


def _songs_by_album(fixture):
    return {row["title"]: row["songs"] for row in _rows(fixture, """
        select albums.title, count(*) as songs from library.local_tracks tracks
        join library.local_albums albums on albums.id = tracks.album_id group by albums.title""")}


def _combine_into_the_joined_albums_folder(fixture, target, *, reread_album):
    """Problematic Files' Combine on the joined album, which now lies in its own folder and in the folder of the
    album kept without songs: the real recorded relocation on the real files, Combine's own publication and the
    drain it queues. ``reread_album``: the album name the reread of the moved files finds in their tags."""
    from functools import partial
    from pathlib import Path
    from types import SimpleNamespace

    from music_app.services.album_folder_combine import AlbumFolderCombineService, folder_sources
    from music_app.services.musicbrainz_file_steps import FileStepsPostgres, follow_file_step

    stored = {entry["path"]: entry for entry in fixture.tracks}
    listed = _rows(fixture, _ALBUM_FILES_SQL, (TARGET,))
    [(library_id, album_key)] = {(row["library_id"], row["album_key"]) for row in listed}
    kept_folder = str(Path(target["path"]).parent)

    def sources():
        return folder_sources([dict(row) for row in _rows(fixture, _ALBUM_FILES_SQL, (TARGET,))])

    def reread(moves):
        entries = {}
        for source, destination in moves.items():
            file = Path(destination).stat()
            entries[destination] = {**stored[source], "path": destination, "mtime": file.st_mtime,
                                    "size": file.st_size, "album": reread_album}
        return entries

    def paths_of(source):
        return sorted(str(track["path"]) for track in source["tracks"])

    folders = sources()
    assert sorted(len(source["tracks"]) for source in folders) == [1, 3], "the joined album lies in two folders"
    [keep] = [source for source in folders if str(source["folder_path"]) == kept_folder]
    service = AlbumFolderCombineService(
        fixture.config,
        load_detail=lambda _key: {"folder_sources": sources()},
        references=SimpleNamespace(matches=lambda token, *, library_id, album_key, paths: (
            sorted(str(path) for path in paths) == token)),
        publish=lambda **values: fixture.adapter.persist_moved_album_inventory(**values),
        refresh_entries=reread,
        root_for_path=lambda _path: "repair-main",
        relocate=partial(FileStepsPostgres(fixture.config, roots=fixture.roots).relocate_many, publish=False),
        track_ids=lambda paths: {str(row["path"]): int(row["track_id"]) for row in listed
                                 if str(row["path"]) in set(paths)},
        queue_drain=partial(follow_file_step, fixture.config),
    )

    result = service.combine(library_id=library_id, album_key=album_key, keep_ref=paths_of(keep))

    assert result["moved"] == 3 and result["kept_folders"] == [], result
    assert len(list(Path(kept_folder).glob("*.flac"))) == 4, "every file of the album is in the kept folder"


def test_live_combining_the_joined_albums_folders_moves_files_and_gives_the_kept_album_no_song(
        library, monkeypatch):
    """Combine moves files, never songs between albums: the moved files keep the joined album's name, so the
    album kept without songs stays kept and no page shows its card."""
    from tests.py.test_isolated_postgres_live import _finish_live_reconciliation

    fixture = library
    target, owners = _joined(fixture, monkeypatch)

    _combine_into_the_joined_albums_folder(fixture, target, reread_album=TARGET)
    owners.run_owners()
    _finish_live_reconciliation(fixture.config)

    assert _songs_by_album(fixture) == {TARGET: 4}
    assert _kept_without_songs(fixture) == [ALBUM]
    shown = _shown(fixture)
    assert shown["gallery"] == shown["artist"] == [TARGET], shown


def test_live_a_combine_whose_reread_finds_the_kept_albums_name_shows_the_album_again(library, monkeypatch):
    """The one way Combine gives an album songs: its publication rereads the moved files' tags. Files whose tags
    were changed back outside the app, unseen until then, are reread under the kept album's name: the album
    holds songs again, and the publication Combine queues shows its card."""
    from tests.py.test_isolated_postgres_live import _finish_live_reconciliation

    fixture = library
    target, owners = _joined(fixture, monkeypatch)

    _combine_into_the_joined_albums_folder(fixture, target, reread_album=ALBUM)
    owners.run_owners()
    _finish_live_reconciliation(fixture.config)

    assert _songs_by_album(fixture) == {ALBUM: 3, TARGET: 1}
    _assert_shown_again(fixture)
