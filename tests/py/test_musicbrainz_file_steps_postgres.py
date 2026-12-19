"""The file step's record and repoint on a real isolated Postgres: renamed files keep their tracks."""
from __future__ import annotations

from music_app.services.musicbrainz_file_steps import finish_step, planned_steps, record_step, repoint_renamed
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import _seed

FOLDER = "C:\\fixture\\Swap"


def _files(connection):
    """rel-cedar's two tracks with files 01.flac and 02.flac under one library root."""
    tracks = connection.execute(
        "select tracks.id, tracks.library_id from library.local_tracks tracks join library.local_albums albums"
        " on albums.id = tracks.album_id where albums.album_key = 'rel-cedar' order by tracks.track_number").fetchall()
    root_id = connection.execute(
        "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
        " values (%s, 'C:\\fixture', 'main_library', true) returning id", (tracks[0]["library_id"],)).fetchone()["id"]
    for number, track in enumerate(tracks, start=1):
        connection.execute("update library.local_tracks set track_key = %s where id = %s",
                           (f"{FOLDER}\\0{number}.flac", track["id"]))
        connection.execute(
            "insert into library.local_track_files (track_id, library_root_id, private_path, relative_path, metadata)"
            " values (%s, %s, %s, %s, '{}'::jsonb)",
            (track["id"], root_id, f"{FOLDER}\\0{number}.flac", f"Swap\\0{number}.flac"))
    return [int(track["id"]) for track in tracks], int(tracks[0]["library_id"])


def _paths(connection, track_ids):
    rows = connection.execute(
        "select files.track_id, files.private_path, files.relative_path, tracks.track_key from library.local_track_files"
        " files join library.local_tracks tracks on tracks.id = files.track_id where files.track_id = any(%s)"
        " order by files.track_id", (track_ids,)).fetchall()
    return [(row["track_id"], row["private_path"], row["relative_path"], row["track_key"]) for row in rows]


def _swap():
    return [{"source": f"{FOLDER}\\01.flac", "target": f"{FOLDER}\\02.flac", "temp": f"{FOLDER}\\.t1.flac",
             "volume_id": 7, "object_id": 1},
            {"source": f"{FOLDER}\\02.flac", "target": f"{FOLDER}\\01.flac", "temp": f"{FOLDER}\\.t2.flac",
             "volume_id": 7, "object_id": 2}]


def test_files_that_swapped_names_keep_their_tracks_with_the_new_paths(monkeypatch):
    setup_url, *_rest = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        (first, second), _library_id = _files(connection)
        assert repoint_renamed(connection, _swap()) == 2
        assert _paths(connection, [first, second]) == [
            (first, f"{FOLDER}\\02.flac", "Swap\\02.flac", f"{FOLDER}\\02.flac"),
            (second, f"{FOLDER}\\01.flac", "Swap\\01.flac", f"{FOLDER}\\01.flac")]


def test_a_step_is_planned_until_it_is_done_failed_or_cancelled_once(monkeypatch):
    setup_url, *_rest = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _ids, library_id = _files(connection)
        steps = [record_step(connection, library_id=library_id, album_key="rel-cedar", kind="rename", moves=_swap(),
                             request_id=None) for _ in range(3)]
        assert [step["id"] for step in planned_steps(connection)] == steps
        assert planned_steps(connection)[0]["moves"] == _swap()
        assert finish_step(connection, steps[0], "done")
        assert finish_step(connection, steps[1], "failed", "Renaming 01.flac to 02.flac would replace another file.")
        assert not finish_step(connection, steps[1], "done"), "a step is finished once"
        assert [step["id"] for step in planned_steps(connection)] == [steps[2]]
        reason = connection.execute("select reason from library.musicbrainz_file_steps where id = %s",
                                    (steps[1],)).fetchone()["reason"]
        assert reason == "Renaming 01.flac to 02.flac would replace another file."
