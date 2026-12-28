"""An approved folder move of the Edits Queue changes where a song's file is, not which song it is: the album, the
song and its file stay the same database records under the new path, so what the user gave them stays. The queue's own
move on real files and a throwaway database, then the scan that finds the files at their new place."""
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _finish_live_reconciliation, watcher_repair_inventory  # noqa: F401
from tests.py.test_missing_album_reachability_postgres import _scan


def _song(library, folder, number, album):
    return {**library.entry(f"Owner/{folder}/{number:02d}.flac", album=album), "title": f"{album} {number}",
            "track_number": number}


def _records(library):
    """Each stored file's path, with its own, its song's and its album's id."""
    with isolatedPostgres._connect(library.setup_url) as connection:
        rows = connection.execute(
            "select files.private_path, files.id as file, tracks.id as song, tracks.album_id as album, tracks.track_key,"
            " albums.album_key from library.local_track_files files"
            " join library.local_tracks tracks on tracks.id = files.track_id"
            " left join library.local_albums albums on albums.id = tracks.album_id"
            " where files.scan_cache_stale is false").fetchall()
        songs = connection.execute("select count(*) as songs from library.local_tracks").fetchone()["songs"]
    assert len({row["private_path"] for row in rows}) == len(rows) == songs, "one record of each song"
    return {row["private_path"]: row for row in rows}


def _move(library, moves, album_key):
    from music_app.services.musicbrainz_file_steps import FileStepsPostgres

    with isolatedPostgres._connect(library.setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
    steps = FileStepsPostgres(library.config, roots=library.roots)
    for move in moves:
        assert steps.relocate(library_id=library_id, album_key=album_key, move=move) is None
    _finish_live_reconciliation(library.config)


@pytest.fixture
def library(watcher_repair_inventory, monkeypatch):  # noqa: F811
    from music_app.services import gallery_projection_postgres, state

    # The journal is drained in the test, not by a background thread that outlives it.
    for owner in (gallery_projection_postgres, state):
        monkeypatch.setattr(owner, "queue_journaled_relation_drain", lambda *_args, **_kwargs: None)
    return watcher_repair_inventory


def test_live_an_albums_songs_moved_into_its_folder_stay_the_same_records(library):
    from music_app.services.musicbrainz_corrections_write import album_folder_moves

    entries = [_song(library, "Ember" if number < 4 else "Ember extra", number, "Ember") for number in range(1, 6)]
    library.seed(*entries)
    before = _records(library)
    old = [entry["path"] for entry in entries[3:]]
    [album_key] = {row["album_key"] for row in before.values()}
    row = {"field": "folder", "kind": "album_folder", "disc_number": 0, "track_number": 0,
           "current_value": "Ember extra", "proposed_value": "Ember", "local_track_id": before[old[0]]["song"]}
    moves = album_folder_moves({"rows": [row], "tracks": [
        {"track_id": before[entry["path"]]["song"], "disc_number": 1, "track_number": entry["track_number"],
         "title": entry["title"], "path": entry["path"]} for entry in entries]})
    assert [move["source"] for move in moves] == old

    _move(library, moves, album_key)

    new_path = {path: path.replace("Ember extra", "Ember") for path in before}
    moved = [{**entry, "path": new_path[entry["path"]]} for entry in entries]
    for when in ("moved", "found by a Full Rescan"):
        after = _records(library)
        assert set(after) == set(new_path.values()), f"{when}: every song under its new path, none under its old one"
        for path, target in new_path.items():
            kept = {name: after[target][name] == before[path][name] for name in ("album", "song", "file")}
            assert kept == {"album": True, "song": True, "file": True}, f"{when}: {Path(target).name}"
            assert after[target]["track_key"] == target, when
        if when == "moved":
            assert all(Path(target).exists() for target in new_path.values()) and not any(Path(path).exists() for path in old)
            _scan(library, moved)
            _finish_live_reconciliation(library.config)


def test_live_a_song_moved_to_its_own_releases_folder_stays_the_same_song_and_file(library):
    from music_app.services.musicbrainz_corrections_write import folder_moves

    others = [_song(library, "Shared", number, "Harbor") for number in range(1, 4)]
    found = _song(library, "Shared", 7, "Northern Tales")
    library.seed(*others, found)
    before = _records(library)
    record = before[found["path"]]
    parent = Path(library.roots[0]["path"]) / "Scores"
    parent.mkdir(parents=True)
    row = {"field": "folder", "kind": "release_folder", "disc_number": 1, "track_number": 7, "current_value": "shared",
           "proposed_value": "1:7", "local_track_id": record["song"], "move_parent": str(parent),
           "move_folder": "2026 - Owner - Northern Tales"}
    [move] = folder_moves({"rows": [row], "tracks": [
        {"track_id": record["song"], "title": found["title"], "path": found["path"]}]})
    target = str(parent / "2026 - Owner - Northern Tales" / move["file_name"])

    _move(library, [move], record["album_key"])

    for when in ("moved", "found by a Full Rescan"):
        after = _records(library)
        assert set(after) == {*(entry["path"] for entry in others), target}, f"{when}: none under the old path"
        assert (after[target]["song"], after[target]["file"]) == (record["song"], record["file"]), when
        for entry in others:
            assert after[entry["path"]]["album"] == before[entry["path"]]["album"], f"{when}: the shared folder's album"
        if when == "moved":
            _scan(library, [*others, {**found, "path": target}])
            _finish_live_reconciliation(library.config)
