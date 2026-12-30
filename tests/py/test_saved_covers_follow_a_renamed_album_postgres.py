"""Covers saved in Cover Look Up stay with the songs of an album that is renamed outside the app.

On real isolated PostgreSQL, by a full scan and by a watcher pass. When the album's last song has left it, the
album that took the songs shows the saved covers in their order. A choice of its own stays, and nothing saved is lost.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from uuid import uuid4

import pytest

from music_app.services import ordered_cover_sources, scan_cache_persistence, storage_devices
from music_app.services.ordered_cover_references import OrderedCoverSelectionConflict
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_missing_album_reachability_postgres import _files, _scan
from tests.py.test_moved_album_cover_path_postgres import (
    _assert_listed_as_missing_cover_art, _ready_problematic_files,
)
from tests.py.test_moved_file_reconciliation_postgres import _read
from tests.py.test_renamed_album_with_selected_covers_postgres import _album_of, _publish, _retagged
from tests.py.test_shared_folder_cover_choice_postgres import _jpeg

RENAMED = {"title": {"album": "Lantern Fields"},
           "artist": {"album_artist": "Marrow Coast", "artist": "Marrow Coast"}}
publications = pytest.mark.parametrize("publication", ["full_scan", "watcher"])


def _songs(fixture, title="Quiet Harbour"):
    return [{**fixture.entry(f"Owner/{title}/0{number}.flac", album=title), "track_number": number}
            for number in (1, 2)]


def _pictures(songs, *names):
    folder = Path(songs[0]["path"]).parent
    for number, name in enumerate(names):
        (folder / name).write_bytes(_jpeg(name, 600 + 100 * number))
    return [str(folder / name) for name in names]


def _save(fixture, songs, album_id, pictures, revision):
    """The save of Cover Look Up, opened on ``album_id`` when its covers had ``revision``."""
    adapter = scan_cache_persistence.PostgresScanCacheAdapter(
        {**fixture.config, "IMAGE_EXTENSIONS": {".jpg"},
         "_library_root_paths_snapshot": (Path(fixture.roots[0]["path"]),)}, connect=isolatedPostgres._connect)
    return adapter.persist_ordered_cover_selection(
        track_paths={song["path"] for song in songs}, album_root=Path(songs[0]["path"]).parent,
        expected_album_id=album_id, expected_revision=revision, mutation_id=str(uuid4()),
        references=[{"kind": "local", "path": picture} for picture in pictures])


def _with_saved_covers(fixture, *others, names=("front.jpg", "back.jpg")):
    """An album of two songs whose pictures are saved, the last one first."""
    songs = _songs(fixture)
    fixture.seed(*songs, *others)
    pictures = _pictures(songs, *names)[::-1]
    _save(fixture, songs, _album_of(fixture, songs[0]["path"])["id"], pictures, 0)
    return songs, pictures


def _row(fixture, album_id):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute(
            "select id, title, cover_path, metadata from library.local_albums where id = %s", (album_id,)).fetchone()


def _covers(fixture, song):
    """What the song's album has saved, its main cover, and the cover the song's own entry shows."""
    album = _row(fixture, _album_of(fixture, song["path"])["id"])
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        entry = connection.execute(
            """select metadata #>> '{scan_cache,file_entry,cover_path}' as cover_path
               from library.local_track_files where private_path = %s""", (song["path"],)).fetchone()
    return _saved(album), album["cover_path"], entry["cover_path"]


def _saved(album):
    covers = album["metadata"].get("selected_covers")
    return "nothing saved" if covers is None else [cover["path"] for cover in covers]


def _owners(fixture, picture):
    """The albums asked before the picture is replaced or deleted (a source saved just now asks for every picture)."""
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return {row["album_id"] for row in ordered_cover_sources.load_source_owners(connection, [Path(picture)])}


@publications
@pytest.mark.parametrize("tags", RENAMED.values(), ids=RENAMED)
@pytest.mark.parametrize("names", [("front.jpg",), ("front.jpg", "back.jpg"), ("front.jpg", "back.jpg", "disc.jpg")],
                         ids=["1 cover", "2 covers", "3 covers"])
def test_live_the_renamed_album_has_the_saved_covers_in_their_order(
        watcher_repair_inventory, publication, tags, names):  # noqa: F811
    fixture = watcher_repair_inventory
    songs, pictures = _with_saved_covers(fixture, names=names)
    old = _album_of(fixture, songs[0]["path"])

    renamed = [_retagged(song, **tags) for song in songs]
    assert _publish(fixture, publication, renamed, renamed) is None

    new = _album_of(fixture, songs[0]["path"])
    assert _album_of(fixture, songs[1]["path"])["id"] == new["id"] != old["id"]
    for song in songs:
        assert _covers(fixture, song) == (pictures, pictures[0], pictures[0])
    assert _row(fixture, old["id"]) is None, "no album without songs is left behind"
    assert _owners(fixture, pictures[0]) == {new["id"]}


@publications
def test_live_an_explicit_no_cover_goes_along(watcher_repair_inventory, publication):  # noqa: F811
    fixture = watcher_repair_inventory
    songs, _pictures_saved = _with_saved_covers(fixture)
    _save(fixture, songs, _album_of(fixture, songs[0]["path"])["id"], [], 1)

    renamed = [_retagged(song, **RENAMED["title"]) for song in songs]
    assert _publish(fixture, publication, renamed, renamed) is None

    assert _album_of(fixture, songs[0]["path"])["title"] == "Lantern Fields"
    assert _covers(fixture, songs[0]) == ([], None, None)


@publications
@pytest.mark.parametrize("own", [False, True], ids=["without a choice", "with its own choice"])
def test_live_onto_an_existing_album(watcher_repair_inventory, publication, own):  # noqa: F811
    fixture = watcher_repair_inventory
    existing = _songs(fixture, "Lantern Fields")
    songs, pictures = _with_saved_covers(fixture, *existing)
    old, target = (_album_of(fixture, album[0]["path"]) for album in (songs, existing))
    own_pictures = _pictures(existing, "own.jpg")
    if own:
        _save(fixture, existing, target["id"], own_pictures, 0)

    renamed = [{**_retagged(song, **RENAMED["title"]), "track_number": number}
               for number, song in enumerate(songs, start=3)]
    assert _publish(fixture, publication, renamed, [*renamed, *existing]) is None

    assert {_album_of(fixture, song["path"])["id"] for song in [*songs, *existing]} == {target["id"]}
    expected = own_pictures if own else pictures
    for song in [songs[0], existing[0]]:
        assert _covers(fixture, song) == (expected, expected[0], expected[0])
    left = _row(fixture, old["id"])
    assert (left and _saved(left)) == (pictures if own else None), "a choice nobody took over is kept"


@publications
@pytest.mark.parametrize("opened_on", ["the renamed album", "the receiving album"])
def test_live_a_save_open_during_the_rename_is_refused_and_writes_nothing(
        watcher_repair_inventory, publication, opened_on):  # noqa: F811
    fixture = watcher_repair_inventory
    existing = _songs(fixture, "Lantern Fields")
    songs, pictures = _with_saved_covers(fixture, *existing)
    saver, revision = (songs, 1) if opened_on == "the renamed album" else (existing, 0)
    album_id = _album_of(fixture, saver[0]["path"])["id"]
    opened = _pictures(saver, "opened.jpg")

    renamed = [{**_retagged(song, **RENAMED["title"]), "track_number": number}
               for number, song in enumerate(songs, start=3)]
    assert _publish(fixture, publication, renamed, [*renamed, *existing]) is None

    with pytest.raises(OrderedCoverSelectionConflict):
        _save(fixture, saver, album_id, opened, revision)
    assert _covers(fixture, existing[0]) == (pictures, pictures[0], pictures[0])
    metadata = _album_of(fixture, existing[0]["path"])["metadata"]
    assert metadata["selected_covers_revision"] > 1 and "selected_covers_last_request" not in metadata


def test_live_covers_stay_until_the_last_song_has_left(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    songs, pictures = _with_saved_covers(fixture)
    old = _album_of(fixture, songs[0]["path"])
    renamed = [_retagged(song, **RENAMED["title"]) for song in songs]

    assert _publish(fixture, "watcher", renamed[:1], None) is None
    assert _covers(fixture, songs[1]) == (pictures, pictures[0], pictures[0]), "one song is still there"
    assert _album_of(fixture, songs[0]["path"])["title"] == "Lantern Fields"

    assert _publish(fixture, "watcher", renamed[1:], None) is None
    assert _covers(fixture, songs[0]) == (pictures, pictures[0], pictures[0])
    assert _row(fixture, old["id"]) is None


@publications
def test_live_each_of_two_new_albums_has_the_covers(watcher_repair_inventory, publication):  # noqa: F811
    fixture = watcher_repair_inventory
    songs, pictures = _with_saved_covers(fixture)
    renamed = [_retagged(song, album=title) for song, title in zip(songs, ("Lantern Fields", "Paper Lamps"))]

    assert _publish(fixture, publication, renamed, renamed) is None

    assert [_album_of(fixture, song["path"])["title"] for song in songs] == ["Lantern Fields", "Paper Lamps"]
    for song in songs:
        assert _covers(fixture, song) == (pictures, pictures[0], pictures[0])


@pytest.mark.parametrize("deleted", [False, True], ids=["picture there", "picture deleted meanwhile"])
def test_live_a_row_without_songs_locks_no_picture_and_shows_none_that_is_gone(
        watcher_repair_inventory, deleted):  # noqa: F811
    """The joined album kept its own cover, so the old row keeps the choice. Its songs then get the old name back.
    A main cover deleted meanwhile leaves the album without a picture, listed under "Missing cover art"."""
    fixture = watcher_repair_inventory
    existing = _songs(fixture, "Lantern Fields")
    songs, pictures = _with_saved_covers(fixture, *existing)
    old, target = (_album_of(fixture, album[0]["path"]) for album in (songs, existing))
    _save(fixture, existing, target["id"], _pictures(existing, "own.jpg"), 0)
    renamed = [{**_retagged(song, **RENAMED["title"]), "track_number": number}
               for number, song in enumerate(songs, start=3)]
    assert _publish(fixture, "full_scan", None, [*renamed, *existing]) is None

    assert _saved(_row(fixture, old["id"])) == pictures
    assert old["id"] not in _owners(fixture, pictures[0]), "an album nobody can see keeps no picture from being replaced"
    _ready_problematic_files(fixture)
    if deleted:
        Path(pictures[0]).unlink()
    back = [_retagged(song, album="Quiet Harbour") for song in songs]
    assert _publish(fixture, "full_scan", None, [*back, *existing]) is None

    assert _album_of(fixture, songs[0]["path"])["id"] == old["id"]
    saved, shown, in_the_song = _covers(fixture, songs[0])
    assert saved == pictures, "the saved order is the user's"
    assert (shown, in_the_song) == ((None, None) if deleted else (pictures[0], pictures[0]))
    if deleted:
        _assert_listed_as_missing_cover_art(fixture, "Quiet Harbour")


@pytest.mark.parametrize("tag_program", ["changes the file", "writes a new file"])
@publications
def test_live_tags_and_file_names_changed_together(
        watcher_repair_inventory, monkeypatch, publication, tag_program):  # noqa: F811
    """KNOWN-LIMIT-RETAGGED-AS-A-NEW-FILE: a new file under a new name is not recognised as the old song, so the old
    album misses its files and keeps what was chosen for it, its covers too. That is so with or without saved covers."""
    monkeypatch.setattr(storage_devices, "volume_supports_file_ids", lambda path, device: True)
    fixture = watcher_repair_inventory
    songs = [_read(song) for song in _songs(fixture)]
    fixture.seed(*songs)
    pictures = _pictures(songs, "front.jpg", "back.jpg")
    old = _album_of(fixture, songs[0]["path"])
    _save(fixture, songs, old["id"], pictures, 0)

    renamed = []
    for song in songs:
        source = Path(song["path"])
        target = source.with_name(f"Lantern {source.name}")
        if tag_program == "changes the file":
            os.replace(source, target)
        else:
            shutil.copyfile(source, target)
            source.unlink()
        renamed.append(_read(_retagged({**song, "path": str(target)}, **RENAMED["title"])))
    if publication == "watcher":
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries={song["path"]: song for song in renamed},
            deleted_paths=tuple(song["path"] for song in songs))
    else:
        _scan(fixture, renamed)

    new = _album_of(fixture, renamed[0]["path"])
    assert new["title"] == "Lantern Fields"
    if tag_program == "changes the file":
        assert _covers(fixture, renamed[0]) == (pictures, pictures[0], pictures[0])
        assert _row(fixture, old["id"]) is None and songs[0]["path"] not in _files(fixture)
    else:
        assert _files(fixture)[songs[0]["path"]][:2] == (True, "deleted")
        assert _saved(_row(fixture, old["id"])) == pictures
        assert "selected_covers" not in new["metadata"]


def test_live_a_drive_that_is_off_takes_no_cover_away(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    other = {**fixture.entry("Owner/Salt Road/01.flac", root=1, album="Salt Road")}
    songs, pictures = _with_saved_covers(fixture, other)
    old = _album_of(fixture, songs[0]["path"])

    other = _retagged(other, album="Salt Road Revisited")
    _scan(fixture, [other], unreachable_root_ids=["repair-main"])

    assert _files(fixture)[songs[0]["path"]][:2] == (True, "unreachable")
    assert _saved(_row(fixture, old["id"])) == pictures
    assert "selected_covers" not in _album_of(fixture, other["path"])["metadata"]

    renamed = [_retagged(song, **RENAMED["title"]) for song in songs]
    _scan(fixture, [*renamed, other])
    assert _covers(fixture, songs[0]) == (pictures, pictures[0], pictures[0])
    assert "selected_covers" not in _album_of(fixture, other["path"])["metadata"]


@publications
def test_live_a_publication_that_fails_halfway_leaves_the_covers_where_they_were(
        watcher_repair_inventory, monkeypatch, publication):  # noqa: F811
    fixture = watcher_repair_inventory
    songs, pictures = _with_saved_covers(fixture)
    old = _album_of(fixture, songs[0]["path"])
    renamed = [_retagged(song, **RENAMED["title"]) for song in songs]

    def fails(*_arguments, **_options):
        raise RuntimeError("stopped after the songs moved")

    with monkeypatch.context() as patch:
        patch.setattr(scan_cache_persistence, "_seed_missing_tag_ratings", fails)
        assert "stopped after the songs moved" in str(_publish(fixture, publication, renamed, renamed))
    assert _album_of(fixture, songs[0]["path"])["id"] == old["id"]
    assert _covers(fixture, songs[0]) == (pictures, pictures[0], pictures[0])

    assert _publish(fixture, publication, renamed, renamed) is None
    assert _album_of(fixture, songs[0]["path"])["title"] == "Lantern Fields"
    assert _covers(fixture, songs[0]) == (pictures, pictures[0], pictures[0])
