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


def test_a_file_renamed_only_in_case_keeps_its_track_under_the_new_spelling(monkeypatch):
    setup_url, *_rest = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        (first, second), _library_id = _files(connection)
        assert repoint_renamed(connection, [{**_swap()[0], "target": f"{FOLDER}\\01.FLAC"}]) == 1
        assert _paths(connection, [first, second]) == [
            (first, f"{FOLDER}\\01.FLAC", "Swap\\01.FLAC", f"{FOLDER}\\01.FLAC"),
            (second, f"{FOLDER}\\02.flac", "Swap\\02.flac", f"{FOLDER}\\02.flac")]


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


def test_live_a_step_tried_and_left_open_goes_behind_the_others_and_a_fresh_one_is_left_to_its_request(monkeypatch):
    from music_app.services.musicbrainz_file_steps import touch_steps

    setup_url, *_rest = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _ids, library_id = _files(connection)
        steps = [record_step(connection, library_id=library_id, album_key="rel-cedar", kind="rename", moves=_swap(),
                             request_id=None) for _ in range(3)]
        connection.execute("update library.musicbrainz_file_steps set updated_at = now() - interval '10 minutes' "
                           "where id = any(%s)", (steps,))
        assert [step["id"] for step in planned_steps(connection, idle_seconds=120)] == steps
        # One pass tried the first and left it open (an offline drive, a locked file): the next pass starts with
        # the others, so open steps never hold the queue's first places.
        touch_steps(connection, [steps[0]])
        assert [step["id"] for step in planned_steps(connection)] == [steps[1], steps[2], steps[0]]
        assert [step["id"] for step in planned_steps(connection, limit=2)] == [steps[1], steps[2]]
        # The periodic retry leaves a step touched within its idle time to whoever is making it.
        assert [step["id"] for step in planned_steps(connection, idle_seconds=120)] == [steps[1], steps[2]]
        finish_step(connection, steps[1], "done")
        touch_steps(connection, steps)
        state = connection.execute("select state from library.musicbrainz_file_steps where id = %s",
                                   (steps[1],)).fetchone()["state"]
        assert state == "done"


def _steps_service(setup_url, tmp_path, published, check):
    from music_app.services.musicbrainz_file_steps import FileStepsPostgres

    return FileStepsPostgres({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
                             connect=lambda _url: isolatedPostgres._connect(setup_url),
                             roots=[{"id": "main", "path": str(tmp_path)}],
                             retire=lambda root_id, path: published.append((root_id, path)),
                             check=check)


def _trash_steps(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return [(row["state"], row["reason"]) for row in connection.execute(
            "select state, reason from library.musicbrainz_file_steps where kind = 'trash' order by id").fetchall()]


def _bin(monkeypatch, *outcomes):
    """What becomes of each old file in turn; the files as given. No Recycle Bin is asked."""
    from music_app.services import replaced_files_postgres

    given, left = [], list(outcomes)
    monkeypatch.setattr(replaced_files_postgres, "move_to_bin", lambda _config, file: given.append(file) or left.pop(0))
    return given


def test_a_removed_broken_file_is_retired_then_moved_and_one_in_use_is_tried_again(monkeypatch, tmp_path):
    setup_url, *_rest = _seed(monkeypatch)
    (tmp_path / "Album").mkdir()
    path = tmp_path / "Album" / "02.flac"
    path.write_bytes(b"no audio")
    published, removed = [], []
    service = _steps_service(setup_url, tmp_path, published, removed.append)
    given = _bin(monkeypatch, ("not_moved", "in_use"), None, ("in_bin", None))

    assert service.remove_broken(library_id=1, album_key="rel-cedar",
                                 track={"path": str(path), "disc_number": 1, "track_number": 2}) is None
    assert published == [("main", str(path))] and _trash_steps(setup_url) == [("planned", None)]
    [move] = removed
    assert (move["disc_number"], move["track_number"], move["root_id"]) == (1, 2, "main")
    assert (given[0]["source"], given[0]["root_id"], given[0]["root_path"], given[0]["size"]) == (
        str(path), "main", str(tmp_path), 8)

    def stored():
        with isolatedPostgres._connect(setup_url) as connection:
            return [tuple(row.values()) for row in connection.execute(
                "select files.kind, files.state, files.reason, handoffs.kind as handoff from library.replaced_files files"
                " left join library.track_file_handoffs handoffs using (library_id, path_key, step_id)").fetchall()]

    # In use: it stays in its folder, its path left alone by scans, and its step stays open for the writer's retry.
    assert stored() == [("broken", "not_moved", "in_use", "original")]
    service.recover()  # Its drive does not answer now.
    assert _trash_steps(setup_url) == [("planned", None)] and stored()[0][2] == "in_use"
    service.recover()
    assert _trash_steps(setup_url) == [("done", None)] and stored() == [("broken", "in_bin", None, None)]
    assert len(published) == 1 and len(given) == 3, "retired once"


def test_a_server_stopped_after_the_move_finishes_the_broken_files_step(monkeypatch, tmp_path):
    from music_app.services import library_file_changes
    from music_app.services.musicbrainz_file_steps import plan_removal, record_step

    setup_url, *_rest = _seed(monkeypatch)
    path = tmp_path / "02.flac"
    path.write_bytes(b"no audio")
    with isolatedPostgres._connect(setup_url) as connection:
        step = record_step(connection, library_id=1, album_key="rel-cedar", kind="trash", request_id=None,
                           moves=[{**plan_removal(str(path)), "root_id": "main", "disc_number": 1, "track_number": 2}])
        library_file_changes.ignore_original(connection, 1, step, str(path))
    path.unlink()  # In the bin already, nothing recorded.
    given, published = _bin(monkeypatch, ("in_bin", None)), []
    _steps_service(setup_url, tmp_path, published, None).recover()
    assert given[0]["object_id"] and published == [("main", str(path))] and _trash_steps(setup_url) == [("done", None)]


def test_a_broken_file_that_stays_keeps_its_reason_on_its_step(monkeypatch, tmp_path):
    from music_app.services.musicbrainz_file_steps import FileStepFailed

    setup_url, *_rest = _seed(monkeypatch)
    path = tmp_path / "02.flac"
    path.write_bytes(b"audio")

    def plays(_move):
        raise FileStepFailed("02.flac plays now, so it was not removed.")

    published = []
    service = _steps_service(setup_url, tmp_path, published, plays)
    track = {"path": str(path), "disc_number": 1, "track_number": 2}
    assert service.remove_broken(library_id=1, album_key="rel-cedar", track=track) == \
        "02.flac plays now, so it was not removed."
    assert published == [] and _trash_steps(setup_url) == [("failed", "02.flac plays now, so it was not removed.")]
    outside = _steps_service(setup_url, tmp_path / "elsewhere", published, plays)
    assert outside.remove_broken(library_id=1, album_key="rel-cedar", track=track) == \
        "02.flac is not in a library folder, so it was not removed."


def test_recovery_retires_a_file_moved_out_before_a_crash_and_cancels_one_never_moved(monkeypatch, tmp_path):
    from music_app.services.musicbrainz_file_steps import record_step

    setup_url, *_rest = _seed(monkeypatch)
    kept = tmp_path / "01.flac"
    kept.write_bytes(b"still here")
    with isolatedPostgres._connect(setup_url) as connection:
        for path in (tmp_path / "gone.flac", kept):
            record_step(connection, library_id=1, album_key="rel-cedar", kind="trash", request_id=None,
                        moves=[{"source": str(path), "root_id": "main", "recycle": False, "trash_folder": "",
                                "volume_id": None, "object_id": None, "disc_number": 1, "track_number": 1}])
    published = []
    _steps_service(setup_url, tmp_path, published, None).recover()
    assert published == [("main", str(tmp_path / "gone.flac"))]
    assert _trash_steps(setup_url) == [("done", None), ("cancelled", None)]


def test_files_moved_into_disc_folders_keep_their_tracks_with_the_new_relative_paths(monkeypatch):
    setup_url, *_rest = _seed(monkeypatch)
    moves = [{"source": f"{FOLDER}\\0{number}.flac", "target": f"{FOLDER}\\CD{number} - Side\\0{number}.flac",
              "temp": f"{FOLDER}\\.t{number}.flac", "volume_id": 7, "object_id": number} for number in (1, 2)]
    with isolatedPostgres._connect(setup_url) as connection:
        (first, second), _library_id = _files(connection)
        assert repoint_renamed(connection, moves) == 2
        assert _paths(connection, [first, second]) == [
            (first, f"{FOLDER}\\CD1 - Side\\01.flac", "Swap\\CD1 - Side\\01.flac", f"{FOLDER}\\CD1 - Side\\01.flac"),
            (second, f"{FOLDER}\\CD2 - Side\\02.flac", "Swap\\CD2 - Side\\02.flac", f"{FOLDER}\\CD2 - Side\\02.flac")]


def test_a_found_track_moves_into_the_named_album_folder_and_its_old_path_names_its_track(monkeypatch, tmp_path):
    setup_url, *_rest = _seed(monkeypatch)
    shared, scores = tmp_path / "Shared Album", tmp_path / "Scores"
    shared.mkdir()
    scores.mkdir()
    source = shared / "05 - Lantern.flac"
    source.write_bytes(b"lantern audio")
    with isolatedPostgres._connect(setup_url) as connection:
        track = connection.execute(
            "select tracks.id, tracks.library_id from library.local_tracks tracks join library.local_albums albums"
            " on albums.id = tracks.album_id where albums.album_key = 'rel-cedar' order by tracks.track_number"
            " limit 1").fetchone()
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active, metadata)"
            " values (%s, %s, 'main_library', true, '{\"root_id\": \"main\"}'::jsonb) returning id",
            (track["library_id"], str(tmp_path))).fetchone()["id"]
        connection.execute("update library.local_tracks set track_key = %s where id = %s", (str(source), track["id"]))
        connection.execute(
            "insert into library.local_track_files (track_id, library_root_id, private_path, relative_path, metadata)"
            " values (%s, %s, %s, %s, '{}'::jsonb)",
            (track["id"], root_id, str(source), "Shared Album\\05 - Lantern.flac"))
    counted = []
    service = _steps_service(setup_url, tmp_path, [], None)
    service._count = counted.extend
    move = {"track_id": int(track["id"]), "source": str(source), "parent_path": str(scores),
            "folder_name": "2019 - Various Artists - Northern Tales", "file_name": "07 - Lantern Song.flac"}

    assert service.relocate(library_id=int(track["library_id"]), album_key="rel-cedar", move=move) is None

    target = scores / "2019 - Various Artists - Northern Tales" / "07 - Lantern Song.flac"
    assert target.read_bytes() == b"lantern audio" and not source.exists()
    with isolatedPostgres._connect(setup_url) as connection:
        assert _paths(connection, [int(track["id"])]) == [(int(track["id"]), str(target),
            "Scores\\2019 - Various Artists - Northern Tales\\07 - Lantern Song.flac", str(target))]
        moved = connection.execute(
            "select track_id from library.local_track_file_moves where old_path_key = library.local_path_key(%s)",
            (str(source),)).fetchall()
        steps = connection.execute(
            "select state from library.musicbrainz_file_steps where kind = 'relocate'").fetchall()
    assert [row["track_id"] for row in moved] == [int(track["id"])]
    assert [row["state"] for row in steps] == ["done"]
    assert counted == [(str(source), str(target))], "both folders' file counts follow the move"


def test_a_found_track_whose_folder_is_gone_stays_with_the_reason(monkeypatch, tmp_path):
    setup_url, *_rest = _seed(monkeypatch)
    source = tmp_path / "05 - Lantern.flac"
    source.write_bytes(b"lantern audio")
    service = _steps_service(setup_url, tmp_path, [], None)
    move = {"track_id": 1, "source": str(source), "parent_path": str(tmp_path / "Gone"),
            "folder_name": "Northern Tales", "file_name": "07 - Lantern Song.flac"}

    assert service.relocate(library_id=1, album_key="rel-cedar", move=move) == "That folder doesn't exist"
    assert source.exists()


def test_a_list_of_files_moves_as_one_step_and_publishing_it_again_changes_no_row(monkeypatch, tmp_path):
    # Two tracks' files in an outside folder move into the album folder under the caller's reservation; one step,
    # one publication. The same moves published again (as a caller's own inventory publication would) match no row.
    from music_app.services.moved_track_files import repoint_track_files

    setup_url, *_rest = _seed(monkeypatch)
    kept, other = tmp_path / "Ember Season", tmp_path / "Ember Season (bonus tracks)"
    kept.mkdir()
    other.mkdir()
    with isolatedPostgres._connect(setup_url) as connection:
        tracks = connection.execute(
            "select tracks.id, tracks.library_id from library.local_tracks tracks join library.local_albums albums"
            " on albums.id = tracks.album_id where albums.album_key = 'rel-cedar' order by tracks.track_number"
            " limit 2").fetchall()
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active, metadata)"
            " values (%s, %s, 'main_library', true, '{\"root_id\": \"main\"}'::jsonb) returning id",
            (tracks[0]["library_id"], str(tmp_path))).fetchone()["id"]
        sources = []
        for index, track in enumerate(tracks, start=1):
            source = other / f"{index:02} - Song {index}.flac"
            source.write_bytes(b"audio %d" % index)
            sources.append(source)
            connection.execute("update library.local_tracks set track_key = %s where id = %s",
                               (str(source), track["id"]))
            connection.execute(
                "insert into library.local_track_files (track_id, library_root_id, private_path, relative_path,"
                " metadata) values (%s, %s, %s, %s, '{}'::jsonb)",
                (track["id"], root_id, str(source), f"Ember Season (bonus tracks)\\{source.name}"))
    counted = []
    service = _steps_service(setup_url, tmp_path, [], None)
    service._count = counted.extend
    moves = [{"source": str(source), "target": str(kept / source.name), "track_id": int(track["id"])}
             for source, track in zip(sources, tracks)]

    service.relocate_many(library_id=int(tracks[0]["library_id"]), album_key="rel-cedar", moves=moves,
                          reserved=True)

    ids = [int(track["id"]) for track in tracks]
    with isolatedPostgres._connect(setup_url) as connection:
        assert _paths(connection, ids) == [(track_id, str(kept / source.name), f"Ember Season\\{source.name}",
                                            str(kept / source.name)) for track_id, source in zip(ids, sources)]
        steps = connection.execute("select id, state, jsonb_array_length(moves) as files"
                                   " from library.musicbrainz_file_steps where kind = 'relocate'").fetchall()
        assert [(row["state"], row["files"]) for row in steps] == [("done", 2)]
        moved = connection.execute("select count(*) as n from library.local_track_file_moves").fetchone()["n"]
        assert moved == 2
        again = connection.execute(
            "select count(*) as n from library.local_track_files where private_path = any(%s)",
            ([str(source) for source in sources],)).fetchone()["n"]
        assert again == 0
        assert repoint_track_files(connection, [{"old_path": move["source"], "new_path": move["target"]}
                                                for move in moves]) == 0, "a second publication matches no row"
    assert counted == [(move["source"], move["target"]) for move in moves]


def test_a_rename_that_fails_after_its_files_moved_keeps_its_step_and_recovery_repoints_the_tracks(monkeypatch, tmp_path):
    # The files are renamed on disk before their tracks are repointed. A failure there rolls the repoint back and leaves
    # the step planned, so the files sit at their new names while their rows still name the old ones. The next recovery
    # pass (the tag save completed) finds each file at its new name by its identity and repoints the tracks once.
    from music_app.services import gallery_projection_postgres, musicbrainz_file_steps as steps
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository

    setup_url, *_rest = _seed(monkeypatch)
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", lambda _config: None)
    monkeypatch.setattr(PostgresTagEditIntentRepository, "request_statuses",
                        lambda _self, ids: {request_id: "completed" for request_id in ids})
    folder = tmp_path / "Swap"
    folder.mkdir()
    sources = [folder / "01.flac", folder / "02.flac"]
    for index, path in enumerate(sources, start=1):
        path.write_bytes(b"audio %d" % index)
    with isolatedPostgres._connect(setup_url) as connection:
        tracks = connection.execute(
            "select tracks.id, tracks.library_id from library.local_tracks tracks join library.local_albums albums"
            " on albums.id = tracks.album_id where albums.album_key = 'rel-cedar' order by tracks.track_number").fetchall()
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, %s, 'main_library', true) returning id", (tracks[0]["library_id"], str(tmp_path))).fetchone()["id"]
        for track, path in zip(tracks, sources):
            connection.execute("update library.local_tracks set track_key = %s where id = %s", (str(path), track["id"]))
            connection.execute(
                "insert into library.local_track_files (track_id, library_root_id, private_path, relative_path, metadata)"
                " values (%s, %s, %s, %s, '{}'::jsonb)", (track["id"], root_id, str(path), f"Swap\\{path.name}"))
        ids = [int(track["id"]) for track in tracks]
        moves = []
        for number, path in enumerate(sources, start=1):
            volume_id, object_id = steps._identity(str(path))
            moves.append({"source": str(path), "target": str(folder / f"CD{number} - Side" / path.name),
                          "temp": str(folder / f".t{number}.flac"), "volume_id": volume_id, "object_id": object_id})
        step_id = record_step(connection, library_id=int(tracks[0]["library_id"]), album_key="rel-cedar",
                              kind="rename", moves=moves, request_id="00000000-0000-4000-8000-00000000e1a1")
    service = _steps_service(setup_url, tmp_path, [], None)
    before = [(track_id, str(path), f"Swap\\{path.name}", str(path)) for track_id, path in zip(ids, sources)]

    def fails(_connection, _moves, **_options):
        raise RuntimeError("repoint failed")

    monkeypatch.setattr(steps, "repoint_renamed", fails)
    try:
        service.rename(step_id, moves)
    except RuntimeError:
        pass
    else:
        raise AssertionError("the failure reaches the caller")
    targets = [folder / f"CD{number} - Side" / path.name for number, path in enumerate(sources, start=1)]
    assert [path.exists() for path in (*sources, *targets)] == [False, False, True, True], "the files moved on disk"
    with isolatedPostgres._connect(setup_url) as connection:
        assert _paths(connection, ids) == before, "the rows still name the old paths"
        assert [int(step["id"]) for step in planned_steps(connection)] == [step_id], "the step stays planned"

    monkeypatch.setattr(steps, "repoint_renamed", repoint_renamed)
    assert service.recover() == [(step_id, None)]
    with isolatedPostgres._connect(setup_url) as connection:
        assert _paths(connection, ids) == [(track_id, str(target), f"Swap\\{target.parent.name}\\{target.name}", str(target))
                                           for track_id, target in zip(ids, targets)]
        assert planned_steps(connection) == []
        assert connection.execute("select state from library.musicbrainz_file_steps where id = %s",
                                  (step_id,)).fetchone()["state"] == "done"
    assert [path.read_bytes() for path in targets] == [b"audio 1", b"audio 2"]


def test_the_apps_own_sheet_is_read_by_its_files_path_and_its_record_follows_the_carried_sheet(monkeypatch, tmp_path):
    """The sheet the app wrote for a renamed file is read as its own by the file's path, carried with it, and its
    record repointed to the sheet's new place, with its new bytes, in the step's transaction."""
    import hashlib
    import json

    from music_app.services.moved_cue_sheets import carry_sheets, plan_moved_sheets, record_moved_sheets

    setup_url, *_rest = _seed(monkeypatch)
    folder = tmp_path / "Swap"
    folder.mkdir()
    content = b'FILE "01.flac" WAVE\r\n  TRACK 01 AUDIO\r\n    INDEX 01 00:00:00\r\n'
    (folder / "01.cue").write_bytes(content)
    with isolatedPostgres._connect(setup_url) as connection:
        tracks = connection.execute(
            "select tracks.id, tracks.library_id from library.local_tracks tracks join library.local_albums albums"
            " on albums.id = tracks.album_id where albums.album_key = 'rel-cedar' order by tracks.track_number"
        ).fetchall()
        library_id = int(tracks[0]["library_id"])
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, %s, 'main_library', true) returning id", (library_id, str(tmp_path))).fetchone()["id"]
        connection.execute("insert into library.local_track_files (track_id, library_root_id, private_path)"
                           " values (%s, %s, %s)", (tracks[0]["id"], root_id, str(folder / "01.flac")))
        connection.execute(
            "insert into library.musicbrainz_written_cue_sheets (library_id, album_key, part, cue_path, audio_path,"
            " content, content_sha256, tracks, written_at) values (%s, 'rel-cedar', 0, %s, %s, %s, %s, '[]'::jsonb, now())",
            (library_id, str(folder / "01.cue"), str(folder / "01.flac"), content,
             hashlib.sha256(content).hexdigest()))
        moves = [{"source": str(folder / "01.flac"), "target": str(folder / "Opening.flac")}]
        plan_moved_sheets(connection, library_id, moves)
        assert json.loads(json.dumps(moves))[0]["sheets"][0]["own"] is True
        (folder / "01.flac").write_bytes(b"audio")
        (folder / "01.flac").rename(folder / "Opening.flac")
        carried = carry_sheets(moves[0]["sheets"])
        for entry in carried:
            entry["album_key"] = "rel-cedar"
        record_moved_sheets({}, connection, library_id, (carried, [], []))
        row = connection.execute("select cue_path, audio_path, content from library.musicbrainz_written_cue_sheets"
                                 " where album_key = 'rel-cedar'").fetchone()
    assert (row["cue_path"], row["audio_path"], bytes(row["content"])) == (
        str(folder / "Opening.cue"), str(folder / "Opening.flac"), content.replace(b"01.flac", b"Opening.flac"))
    assert not (folder / "01.cue").exists() and not (folder / "Opening.cue.inactive").exists()


def test_a_folder_moved_whole_takes_the_albums_chosen_covers_and_its_cover_before_the_join_along(monkeypatch, tmp_path):
    # A joined disc's folder moves with everything in it. The album's chosen cover and ordered covers lay in it, and
    # so did the cover the album showed before the join: each path follows its file, and what the join shows stays
    # what the row shows, so taking the join apart still gives the old cover back.
    import hashlib
    import json

    from music_app.services.disc_folder_moves import folder_file_moves, remove_emptied

    setup_url, *_rest = _seed(monkeypatch)
    disc, new = tmp_path / "Inbox" / "Harbour Nights", tmp_path / "Mira Vale" / "2002 - Glass Harbour" / "CD2"
    disc.mkdir(parents=True)
    (tmp_path / "Mira Vale").mkdir()
    cover, older = disc / "cover.jpg", disc / "older cover.jpg"
    cover.write_bytes(b"the chosen picture")
    older.write_bytes(b"the picture shown before the join")
    # A saved order of covers, as the app stores one: each with its id, and the order's revision.
    chosen = [{"selection_id": "chosen-1", "kind": "local", "path": str(cover)}]
    with isolatedPostgres._connect(setup_url) as connection:
        tracks = connection.execute(
            "select tracks.id, tracks.library_id, tracks.album_id from library.local_tracks tracks"
            " join library.local_albums albums on albums.id = tracks.album_id where albums.album_key = 'rel-cedar'"
            " order by tracks.track_number limit 2").fetchall()
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active, metadata)"
            " values (%s, %s, 'main_library', true, '{\"root_id\": \"main\"}'::jsonb) returning id",
            (tracks[0]["library_id"], str(tmp_path))).fetchone()["id"]
        songs = []
        for index, track in enumerate(tracks, start=1):
            source = disc / f"{index:02} - Song {index}.flac"
            source.write_bytes(b"audio %d" % index)
            songs.append({"track_id": int(track["id"]), "path": str(source)})
            connection.execute("update library.local_tracks set track_key = %s where id = %s", (str(source), track["id"]))
            connection.execute(
                "insert into library.local_track_files (track_id, library_root_id, private_path, relative_path,"
                " metadata) values (%s, %s, %s, %s, '{}'::jsonb)",
                (track["id"], root_id, str(source), f"Inbox\\Harbour Nights\\{source.name}"))
        connection.execute(
            "update library.local_albums set cover_path = %(cover)s, metadata = metadata || %(fields)s::jsonb"
            " where id = %(album_id)s",
            {"cover": str(cover), "album_id": tracks[0]["album_id"], "fields": json.dumps({
                "cover_selection_origin": "user", "cover_selection_provenance": "explicit",
                "cover_revision": hashlib.sha256(cover.read_bytes()).hexdigest(), "selected_covers": chosen,
                "selected_covers_revision": 1,
                "cover_before_join": {"join": "harbour-nights", "cover_path": str(older),
                                      "fields": {"selected_local_cover_source_path": str(older),
                                                 "selected_covers": [{"selection_id": "older-1", "kind": "local",
                                                                      "path": str(older)}]},
                                      "shown": [str(cover), None, chosen]}})})
    service = _steps_service(setup_url, tmp_path, [], None)
    service._count = lambda _moved: None
    moves = folder_file_moves({"source": str(disc), "target": str(new), "tracks": songs},
                              [song["path"] for song in songs])

    service.relocate_many(library_id=int(tracks[0]["library_id"]), album_key="rel-cedar", moves=moves, reserved=True)
    remove_emptied(str(disc))

    def album():
        with isolatedPostgres._connect(setup_url) as connection:
            return connection.execute("select cover_path, metadata from library.local_albums where id = %s",
                                      (tracks[0]["album_id"],)).fetchone()

    moved = album()
    there = [{"selection_id": "chosen-1", "kind": "local", "path": str(new / "cover.jpg")}]
    assert not disc.exists() and (new / "cover.jpg").read_bytes() == b"the chosen picture"
    assert moved["cover_path"] == str(new / "cover.jpg")
    assert moved["metadata"]["selected_covers"] == there
    before = moved["metadata"]["cover_before_join"]
    assert before["shown"] == [str(new / "cover.jpg"), None, there], "still what the row shows: the join can be taken apart"
    assert before["cover_path"] == str(new / "older cover.jpg")
    assert before["fields"] == {"selected_local_cover_source_path": str(new / "older cover.jpg"),
                                "selected_covers": [{"selection_id": "older-1", "kind": "local",
                                                     "path": str(new / "older cover.jpg")}]}
    assert before["join"] == "harbour-nights"

    # Undo: the same files back, and every path with them.
    back = [{"source": move["target"], "target": move["source"], "track_id": move["track_id"]} for move in moves]
    service.relocate_many(library_id=int(tracks[0]["library_id"]), album_key="rel-cedar", moves=back, reserved=True)
    again = album()
    assert again["cover_path"] == str(cover) and again["metadata"]["selected_covers"] == chosen
    assert again["metadata"]["cover_before_join"]["shown"] == [str(cover), None, chosen]
    assert again["metadata"]["cover_before_join"]["cover_path"] == str(older)
