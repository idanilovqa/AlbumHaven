"""The app stops in the middle of a tag save, and the songs are moved outside the app before the next start.

The save's record moves along with the songs, like everything the user gave them, and the stopped save is settled as if
nothing had moved: at the start when the move is known by then, otherwise as soon as it is found. Whatever lies at the
old path by then is never written. Real tagged files, a throwaway database.
"""
import logging
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from mutagen.flac import FLAC

from tests.py.test_isolated_postgres_live import _finish_live_reconciliation, watcher_repair_inventory  # noqa: F401
from tests.py.test_missing_album_reachability_postgres import _scan
from tests.py.test_moved_song_keeps_its_users_data_postgres import (  # noqa: F401 (live fixture)
    ALBUM, SONG, _connect, _entries, _read_plays, _read_preference, _rename, _reconcile, _save_exception, _save_play,
    _save_preference, _seed, _song_row, _write_song, library,
)
from tests.py.test_queued_tag_save_of_renamed_songs_postgres import own_waiting_saves  # noqa: F401 (every test)

SECOND = "02 Second.flac"


def _stop_in_a_save(library, folder, field, requested):  # noqa: F811
    """Its first song is written, its second not yet."""
    from music_app.services.library_roots import library_root_cache_identity
    from music_app.services.metadata import apply_text_repairs_to_file
    from music_app.services.storage_devices import file_identity
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository

    changes = []
    for name in (SONG, SECOND):
        path = folder / name
        held = FLAC(path)[field][0]
        found = path.stat()
        volume, number = file_identity(path, found)
        changes.append({
            "path": str(path), "old_values": {field: held}, "requested_values": {field: requested},
            "held_tags": {field: [held]}, "file_number": f"{volume}:{number}",
            "file_before": [found.st_size, found.st_mtime]})
    PostgresTagEditIntentRepository(library.config).prepare_intent(
        library_root_identity=library_root_cache_identity(library.config), changes=changes)
    assert apply_text_repairs_to_file(folder / SONG, {field: requested})[0]


def _write_a_song_of_another_length(path):
    """61 seconds, the album's songs have 60: at the same length it could be the moved song saved anew, and then
    nothing is joined (moved_track_files._replaced_by_a_song)."""
    _write_song(path, "Another song", 7)
    content = path.read_bytes()
    seconds = [((44100 << 44) | (1 << 41) | (15 << 36) | (44100 * length)).to_bytes(8, "big") for length in (60, 61)]
    assert content.count(seconds[0]) == 1
    path.write_bytes(content.replace(*seconds))
    assert FLAC(path).info.length == 61


def _recover(library):  # noqa: F811
    from music_app.services.tag_edit_recovery import reconcile_unfinished_tag_edit_intents_on_startup

    return reconcile_unfinished_tag_edit_intents_on_startup(
        SimpleNamespace(config=library.config, logger=logging.getLogger(__name__)))


def _find_the_move(library):  # noqa: F811
    from music_app.services.library_event_coordinator import TargetedReconciliationRequest

    root = Path(library.roots[0]["path"])
    _reconcile(library, TargetedReconciliationRequest(
        root_id=library.roots[0]["id"], paths=frozenset({root}), deleted_subtrees=frozenset({root})))
    _finish_live_reconciliation(library.config)


def _find_the_move_in_a_full_rescan(library):  # noqa: F811
    folders = {path.parent for path in Path(library.roots[0]["path"]).rglob("*.flac")}
    _scan(library, [{**entry, "cover_path": None}
                    for folder in sorted(folders) for entry in _entries(library.roots[0], folder)])


def _records(library):  # noqa: F811
    with _connect(library) as connection:
        return [(row["status"], sorted(change["path"] for change in row["changes"])) for row in connection.execute(
            "select status, changes from library.tag_edit_intents").fetchall()]


def _settled(library):  # noqa: F811
    """The catch-up settles it on its own thread."""
    for _attempt in range(100):
        if all(status not in ("prepared", "recovery_failed") for status, _paths in _records(library)):
            break
        time.sleep(0.1)
    return _records(library)


@pytest.mark.parametrize("steps", [
    (_recover, _find_the_move), (_find_the_move, _recover), (_recover, _find_the_move_in_a_full_rescan),
], ids=["recovery first", "move found first", "recovery first, then a full rescan"])
@pytest.mark.parametrize("another_song_there", [False, True], ids=["old place empty", "another song there"])
@pytest.mark.parametrize(("field", "requested", "outcome", "tags"), [
    # The first song has it and the second not: a save the songs keep in part, their album stays one.
    ("title", "New", "completed", ("New", "Second")),
    # An album must not be split: the first song gets its old one back.
    ("album", "New Album", "rolled_back", (ALBUM, ALBUM)),
])
def test_live_a_stopped_save_is_settled_on_the_moved_songs(
        library, steps, another_song_there, field, requested, outcome, tags):  # noqa: F811
    folder = _seed(library, library.roots[0], "Owner/Old Folder")
    old_path = str(folder / SONG)
    track_id = _song_row(library, old_path)["track_id"]
    _save_preference(library, old_path, rating=4, love_tier="loved")
    _save_play(library, old_path)
    _stop_in_a_save(library, folder, field, requested)

    moved = _rename(folder)
    if another_song_there:
        _write_a_song_of_another_length(folder / SONG)
        other = (folder / SONG).read_bytes()
    for step in steps:
        step(library)

    assert _settled(library) == [(outcome, sorted(str(moved / name) for name in (SONG, SECOND)))]
    assert (FLAC(moved / SONG)[field], FLAC(moved / SECOND)[field]) == ([tags[0]], [tags[1]])
    if another_song_there:
        assert (folder / SONG).read_bytes() == other
        assert _read_preference("rating")(library, old_path) is None and _read_plays(library, old_path) == 0
    else:
        assert not folder.exists()

    new_path = str(moved / SONG)
    row = _song_row(library, new_path)
    assert row is not None and row["track_id"] == track_id, "the moved song keeps its record"
    entries = library.adapter.load_file_entries({new_path, str(moved / SECOND)})
    assert (entries[new_path][field], entries[str(moved / SECOND)][field]) == tags
    assert _read_preference("rating")(library, new_path) == 4
    assert _read_preference("love_tier")(library, new_path) == "loved"
    assert _read_plays(library, new_path) == 1


def test_live_a_stopped_save_of_deleted_songs_ends_at_the_start_after_they_were_missed(library):  # noqa: F811
    folder = _seed(library, library.roots[0], "Owner/Old Folder")
    _stop_in_a_save(library, folder, "title", "New")
    paths = sorted(str(folder / name) for name in (SONG, SECOND))
    shutil.rmtree(folder)

    assert _recover(library)["waiting"] == 1
    assert _records(library) == [("recovery_failed", paths)], "its page has an answer, as before"
    _find_the_move(library)
    assert _records(library) == [("recovery_failed", paths)], "the songs may still turn up elsewhere"
    assert _recover(library)["rolled_back"] == 1
    assert _records(library) == [("rolled_back", paths)]


def test_live_a_stopped_save_waits_for_its_drive_and_is_finished_when_it_is_back(library):  # noqa: F811
    folder = _seed(library, library.roots[0], "Owner/Old Folder")
    _stop_in_a_save(library, folder, "title", "New")
    paths = sorted(str(folder / name) for name in (SONG, SECOND))
    root = Path(library.roots[0]["path"])
    away = root.rename(root.with_name(root.name + " unplugged"))
    files = {path: path.read_bytes() for path in away.rglob("*.flac")}
    try:
        for _start in range(2):
            summary = _recover(library)
            assert summary["completed"] == summary["rolled_back"] == 0
            assert _records(library) == [("recovery_failed", paths)]
        assert files == {path: path.read_bytes() for path in away.rglob("*.flac")}, "nothing is written"
    finally:
        away.rename(root)

    assert _recover(library)["completed"] == 1
    assert _records(library) == [("completed", paths)]
    assert (FLAC(folder / SONG)["title"], FLAC(folder / SECOND)["title"]) == (["New"], ["Second"])


def test_live_a_waiting_save_never_replaces_what_another_program_wrote_since(library):  # noqa: F811
    folder = _seed(library, library.roots[0], "Owner/Old Folder")
    _stop_in_a_save(library, folder, "album", "New Album")
    moved = _rename(folder)
    assert _recover(library)["waiting"] == 1
    song = FLAC(moved / SONG)
    song["album"] = "Newer Album"
    song.save()

    _find_the_move(library)

    # Whether the stopped save's own write of that song was whole cannot be known: it is left alone and stays named.
    for _attempt in range(100):
        if _records(library) == [("recovery_failed", [str(moved / SONG)])]:
            break
        time.sleep(0.1)
    assert _records(library) == [("recovery_failed", [str(moved / SONG)])]
    assert (FLAC(moved / SONG)["album"], FLAC(moved / SECOND)["album"]) == (["Newer Album"], [ALBUM])


@pytest.mark.parametrize("newer", ["Newer Album", "New Album"], ids=["another value", "the same value again"])
def test_live_a_save_finished_late_never_replaces_a_newer_save(library, newer):  # noqa: F811
    """The page said "not saved", so the user saves again, here one song of the two."""
    from music_app.services.library_roots import library_root_cache_identity
    from music_app.services.metadata import apply_text_repairs_to_file
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository

    folder = _seed(library, library.roots[0], "Owner/Old Folder")
    _stop_in_a_save(library, folder, "album", "New Album")
    with _connect(library) as connection:
        stopped = str(connection.execute("select id from library.tag_edit_intents").fetchone()["id"])
    root = Path(library.roots[0]["path"])
    away = root.rename(root.with_name(root.name + " unplugged"))
    try:
        _recover(library)
    finally:
        away.rename(root)
    repository = PostgresTagEditIntentRepository(library.config)
    assert repository.request_status(stopped) == "recovery_failed"
    assert repository.files_saved_since(stopped) == {} and repository.exceptions_set_since(stopped) == {}

    song = str(folder / SONG)
    later = repository.prepare_intent(
        library_root_identity=library_root_cache_identity(library.config),
        changes=[{"path": song, "old_values": {"album": ALBUM}, "requested_values": {"album": newer}}])
    apply_text_repairs_to_file(folder / SONG, {"album": newer})
    repository.mark_terminal(later, status="completed")
    _save_exception(library, song)
    assert repository.files_saved_since(stopped) == {song: True}
    assert set(repository.exceptions_set_since(stopped)) == {song}

    _recover(library)

    assert repository.request_status(stopped) == "reconciled_external"
    assert (FLAC(folder / SONG)["album"], FLAC(folder / SECOND)["album"]) == ([newer], [ALBUM])


def test_live_a_record_that_is_being_saved_is_not_changed_by_a_move(library):  # noqa: F811
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository

    folder = _seed(library, library.roots[0], "Owner/Old Folder")
    _stop_in_a_save(library, folder, "title", "New")
    with _connect(library) as connection:
        intent_id = str(connection.execute("select id from library.tag_edit_intents").fetchone()["id"])
    lease = PostgresTagEditIntentRepository(library.config).intent_lease()
    assert lease._acquire(intent_id, wait=False)
    try:
        _rename(folder)
        _find_the_move(library)
        assert _records(library) == [("prepared", sorted(str(folder / name) for name in (SONG, SECOND)))]
    finally:
        lease.release()
