"""The app stops in the middle of a tag save, and the songs are moved outside the app before the next start.

The save's record names the old paths, the library's records move along with the songs. What the user gave the song
stays with it, recovery writes to no file, whatever lies at the old path by then, and it closes the record and says
why. The song keeps the tags it had when the save stopped. Real tagged files, a throwaway database.
"""
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from mutagen.flac import FLAC

from tests.py.test_isolated_postgres_live import _finish_live_reconciliation, watcher_repair_inventory  # noqa: F401
from tests.py.test_moved_song_keeps_its_users_data_postgres import (  # noqa: F401 (live fixture)
    SONG, _connect, _read_plays, _read_preference, _rename, _reconcile, _save_play, _save_preference, _seed,
    _song_row, _write_song, library,
)

SECOND = "02 Second.flac"


def _stop_in_a_save(library, folder):  # noqa: F811
    """Its first song is written, its second not yet."""
    from music_app.services.library_roots import library_root_cache_identity
    from music_app.services.metadata import apply_text_repairs_to_file
    from music_app.services.storage_devices import file_identity
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository

    changes = []
    for name, title in ((SONG, "First"), (SECOND, "Second")):
        path = folder / name
        found = path.stat()
        volume, number = file_identity(path, found)
        changes.append({
            "path": str(path), "old_values": {"title": title}, "requested_values": {"title": "New"},
            "held_tags": {"title": [title]}, "file_number": f"{volume}:{number}",
            "file_before": [found.st_size, found.st_mtime]})
    PostgresTagEditIntentRepository(library.config).prepare_intent(
        library_root_identity=library_root_cache_identity(library.config), changes=changes)
    assert apply_text_repairs_to_file(folder / SONG, {"title": "New"})[0]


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

    summary = reconcile_unfinished_tag_edit_intents_on_startup(
        SimpleNamespace(config=library.config, logger=logging.getLogger(__name__)))
    assert (summary["rolled_back"], summary["completed"], summary["failed"]) == (1, 0, 0), summary


def _find_the_move(library):  # noqa: F811
    from music_app.services.library_event_coordinator import TargetedReconciliationRequest

    root = Path(library.roots[0]["path"])
    _reconcile(library, TargetedReconciliationRequest(
        root_id=library.roots[0]["id"], paths=frozenset({root}), deleted_subtrees=frozenset({root})))
    _finish_live_reconciliation(library.config)


@pytest.mark.parametrize("steps", [(_recover, _find_the_move), (_find_the_move, _recover)],
                         ids=["recovery first", "move found first"])
@pytest.mark.parametrize("another_song_there", [False, True], ids=["old place empty", "another song there"])
def test_live_a_song_moved_after_a_stopped_save_keeps_its_users_data_and_nothing_is_written(
        library, steps, another_song_there):  # noqa: F811
    folder = _seed(library, library.roots[0], "Owner/Old Folder")
    old_path = str(folder / SONG)
    track_id = _song_row(library, old_path)["track_id"]
    _save_preference(library, old_path, rating=4, love_tier="loved")
    _save_play(library, old_path)
    _stop_in_a_save(library, folder)

    moved = _rename(folder)
    if another_song_there:
        _write_a_song_of_another_length(folder / SONG)
    files = {path: path.read_bytes() for place in (moved, folder) for path in place.glob("*.flac")}
    assert len(files) == (3 if another_song_there else 2)

    for step in steps:
        step(library)

    assert [path.name for path, before in files.items() if path.read_bytes() != before] == []
    assert not another_song_there or FLAC(folder / SONG)["title"] == ["Another song"]
    assert another_song_there or not folder.exists()
    assert (FLAC(moved / SONG)["title"], FLAC(moved / SECOND)["title"]) == (["New"], ["Second"])

    new_path = str(moved / SONG)
    row = _song_row(library, new_path)
    assert row is not None and row["track_id"] == track_id, "the moved song keeps its record"
    assert _read_preference("rating")(library, new_path) == 4
    assert _read_preference("love_tier")(library, new_path) == "loved"
    assert _read_plays(library, new_path) == 1
    if another_song_there:
        assert _read_preference("rating")(library, old_path) is None and _read_plays(library, old_path) == 0

    with _connect(library) as connection:
        records = connection.execute("select status, last_error from library.tag_edit_intents").fetchall()
    assert [(record["status"], record["last_error"]) for record in records] == [
        ("rolled_back", "Every file of this tag edit is missing or has another file in its place.")]
