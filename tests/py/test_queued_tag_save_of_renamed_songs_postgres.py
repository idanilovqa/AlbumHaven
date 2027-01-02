"""A tag save writes only into the songs the user edited, also when files are renamed after the user pressed Save
or while the editor was open. Otherwise the user's tags land in another song's file.

The real app and its save route, tagged MP3 files, a throwaway database. The files at two paths change places on
disk; the library learns of it before the save, or while the save waits its turn, or not at all.
"""
from __future__ import annotations

import logging
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_always_save_rows_postgres import (  # noqa: F401 (live fixture)
    ALBUM, _file_title, _persisted_title, _post_edit, _rows, _write_mp3, edit_route,
)

# The queue the saves wait in and the check at the write are part of what is tested, so nothing stands in for them.
pytestmark = pytest.mark.real_media_write_reservations

NEW_TITLE = "Written By The Save"
BROKEN_ARTIST = "\u00cf\u00e5\u00f1\u00ed\u00ff \u00ee \u00e4\u00ee\u00ec\u00e5"  # Cyrillic read as Western


def _entry(path):
    """The library's entry of the file now at this path, as a scan or the watcher reads it."""
    from music_app.services.metadata import read_metadata_for_file

    stat = Path(path).stat()
    return {**read_metadata_for_file(Path(path)), "path": str(path), "mtime": stat.st_mtime, "size": stat.st_size,
            "library_root_id": "rows-root", "library_root_category": "main_library", "exception_type": None}


def _publish(route, *paths):
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    PostgresScanCacheAdapter(route.config, connect=isolatedPostgres._connect).persist_targeted_inventory_mutation(
        root_id="rows-root", active_file_entries={str(path): _entry(path) for path in paths}, caller="reconciliation")


def _file_number(path):
    from music_app.services.storage_devices import file_identity

    volume, number = file_identity(path, Path(path).stat())
    return f"{volume}:{number}"


def _shown_tracks(route):
    """The album's songs as an open page holds them: the app's own Album Details answer."""
    from tests.py.asgi_testing import decode_json, run_asgi_request

    status, _headers, body = run_asgi_request(route.app, "GET", "/album-details", query={"album_id": route.album["id"]})
    answer = decode_json(body)
    tracks = (answer.get("album") or answer).get("tracks")
    shown = {track["file_name"] for track in tracks}  # a page names a song by a reference, not by its path
    assert status == 200 and shown == {Path(path).name for path in route.entries}, (status, answer)
    return tracks


def _exchange(first, second):
    """The files at two paths change places, as a renumbering does."""
    parked = Path(first).with_suffix(".parked")
    Path(first).rename(parked)
    Path(second).rename(first)
    parked.rename(second)


def _nine_seconds(tmp_path):
    """The album's own files are too short for a length to be read from them."""
    import imageio_ffmpeg

    longer = tmp_path / "longer.mp3"
    subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "sine=frequency=440:duration=9:sample_rate=44100", "-codec:a", "libmp3lame", "-q:a", "9",
         str(longer)], check=True, capture_output=True)
    return longer


@pytest.fixture(autouse=True)
def own_waiting_saves(monkeypatch):
    """A save that waits for the library waits in this process, and a later test's publication would look at it."""
    from music_app.services import tag_edit_catch_up

    monkeypatch.setattr(tag_edit_catch_up, "_WAITING", {})
    yield
    tag_edit_catch_up._EXECUTOR.submit(lambda: None).result(timeout=60)


@pytest.fixture(params=("other-length", "same-length"))
def songs(request, edit_route, tmp_path, monkeypatch):  # noqa: F811
    """Two songs of one album, known to the library by their file numbers, and what an open page shows of them."""
    monkeypatch.setenv("ALBUM_HAVEN_AUTH_HMAC_SECRET", "a made-up key of a test, long enough to sign with")
    first, second, _third = edit_route.entries
    if request.param == "other-length":
        _write_mp3(_nine_seconds(tmp_path), Path(second), title=edit_route.entries[second]["title"], number=2)
    _publish(edit_route, first, second)
    stored = _rows(
        edit_route.setup_url, "select file_object_id from library.local_track_files where private_path = any(%s)",
        ([first, second],))
    assert len(stored) == 2 and all(row["file_object_id"] is not None for row in stored), "the files need their numbers"
    return edit_route, first, second, _shown_tracks(edit_route)


def _hold(path):
    """What the watcher holds while it reads and records changed files."""
    from music_app.services.file_lock_keys import path_lock_key
    from music_app.services.save_tasks import acquire_structural_tag_edit_reservation

    return acquire_structural_tag_edit_reservation({path_lock_key(path)}, caller="watcher")


def _wait_until_queued(route):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if _rows(route.setup_url, "select 1 from library.media_write_reservations where granted_at is null"):
            return
        time.sleep(0.02)
    raise AssertionError("The save never queued behind the held file.")


def _save_while_held(route, path, page, meanwhile):
    held, answer = _hold(path), []
    save = threading.Thread(
        target=lambda: answer.append(_post_edit(route, {path: {"title": NEW_TITLE}}, tracks=page)), daemon=True)
    save.start()
    try:
        _wait_until_queued(route)
        meanwhile()
    finally:
        held.release()
        save.join(60)
    assert answer, "The save gave no answer."
    status, payload, _elapsed = answer[0]
    return status, payload


def _assert_refused_and_nothing_written(route, first, second, status, payload):
    titles = {path: _file_title(path) for path in (first, second)}
    assert titles == {first: route.entries[second]["title"], second: route.entries[first]["title"]}, (
        f"The save wrote the user's tags into another song: {titles}")
    assert payload.get("ok") is False and status in (409, 500), (status, payload)
    assert "so nothing was saved" in str(payload.get("error")), payload


def test_live_an_ordinary_save_from_the_open_page_is_written(songs):
    """The set-up's own case: with no file moved, what the page shows is enough to save one of its songs. If this one
    fails, the other cases of this file say nothing."""
    route, first, second, page = songs
    shown = next(track for track in page if track["file_name"] == Path(first).name)
    status, payload, _elapsed = _post_edit(route, {shown["path"]: {"title": NEW_TITLE}}, tracks=page)
    assert status == 200 and payload.get("ok") is True, (status, payload)
    assert (_file_title(first), _persisted_title(route, first)) == (NEW_TITLE, NEW_TITLE)
    assert _file_title(second) == route.entries[second]["title"]


def test_live_a_save_waiting_while_its_songs_are_renamed_never_writes_into_another_song(songs):
    route, first, second, page = songs

    def rename():
        _exchange(first, second)
        _publish(route, first, second)

    status, payload = _save_while_held(route, first, page, rename)
    _assert_refused_and_nothing_written(route, first, second, status, payload)


def test_live_a_save_waiting_while_its_songs_are_renamed_unseen_never_writes_into_another_song(songs):
    route, first, second, page = songs
    status, payload = _save_while_held(route, first, page, lambda: _exchange(first, second))
    _assert_refused_and_nothing_written(route, first, second, status, payload)


def test_live_an_editor_opened_before_a_rename_never_writes_into_another_song(songs):
    route, first, second, page = songs
    _exchange(first, second)
    _publish(route, first, second)
    status, payload, _elapsed = _post_edit(route, {first: {"title": NEW_TITLE}}, tracks=page)
    _assert_refused_and_nothing_written(route, first, second, status, payload)


def test_live_a_page_from_before_an_update_never_writes_into_another_song(songs):
    """It holds no mark of its files. The number noted when the save joined the queue stands in for it."""
    route, first, second, page = songs

    def rename():
        _exchange(first, second)
        _publish(route, first, second)

    unmarked = [{key: value for key, value in track.items() if key != "file_mark"} for track in page]
    status, payload = _save_while_held(route, first, unmarked, rename)
    _assert_refused_and_nothing_written(route, first, second, status, payload)


def test_live_one_exchanged_song_keeps_the_whole_save_from_being_written(songs):
    route, first, second, page = songs
    third = next(path for path in route.entries if path not in (first, second))
    _exchange(first, second)
    _publish(route, first, second)
    status, payload, _elapsed = _post_edit(
        route, {third: {"genre": "Jazz"}, first: {"title": NEW_TITLE}}, tracks=page)
    _assert_refused_and_nothing_written(route, first, second, status, payload)
    assert _entry(third)["genre"] != "Jazz", "the save is refused as a whole"


def _a_song_without_a_number_and_with_a_wrong_stored_length(route, first, tmp_path, monkeypatch):
    """The library knows the song by path alone, as on a drive that numbers no files, and holds a wrong length of
    it. Answers the paths the library is asked to read again."""
    from music_app.services import save_tasks

    _write_mp3(_nine_seconds(tmp_path), Path(first), title=route.entries[first]["title"], number=1)
    _publish(route, first)
    _rows(route.setup_url, "update library.local_track_files set file_volume_id = null, file_object_id = null "
                           "where private_path = %s", (first,))
    _rows(route.setup_url, "update library.local_tracks set duration_seconds = 90 where id = "
                           "(select track_id from library.local_track_files where private_path = %s)", (first,))
    asked = []
    monkeypatch.setattr(save_tasks, "_media_write_reconcile", asked.append)
    return asked


def _save_from_a_reopened_editor(route, path):
    page = _shown_tracks(route)
    shown = next(track for track in page if track["file_name"] == Path(path).name)
    assert round(float(shown["duration_seconds"])) == 90, "the page shows the wrongly stored length"
    status, payload, _elapsed = _post_edit(route, {shown["path"]: {"title": NEW_TITLE}}, tracks=page)
    return status, payload


def _stored_length(route, path):
    return float(_rows(route.setup_url, """select tracks.duration_seconds from library.local_track_files files
        join library.local_tracks tracks on tracks.id = files.track_id where files.private_path = %s""", (path,))[0][
            "duration_seconds"])


def test_live_a_wrong_stored_length_does_not_keep_a_save_from_being_written(songs, monkeypatch, tmp_path):
    """Nobody replaced the file: its tags are the ones the page showed, so the save is written at the first try.
    The save asks for the file to be read again, and that read stores its real length."""
    route, first, _second, _page = songs
    asked = _a_song_without_a_number_and_with_a_wrong_stored_length(route, first, tmp_path, monkeypatch)

    status, payload = _save_from_a_reopened_editor(route, first)
    assert status == 200 and payload.get("ok") is True, (status, payload)
    assert (_file_title(first), _persisted_title(route, first)) == (NEW_TITLE, NEW_TITLE)
    assert [Path(path) for path in asked] == [Path(first)], "the save asks for this file to be read again"

    _publish(route, first)  # the read of the path that was asked for, as the watcher makes it
    assert round(_stored_length(route, first)) == 9


def test_live_other_tags_at_the_path_of_a_song_with_a_wrong_stored_length_are_not_overwritten(
        songs, monkeypatch, tmp_path):
    """A tag the page showed has another value in the file: someone changed it elsewhere, or it is another song."""
    route, first, _second, _page = songs
    _a_song_without_a_number_and_with_a_wrong_stored_length(route, first, tmp_path, monkeypatch)
    from mutagen.id3 import ID3, TDRC

    tags = ID3(first)
    tags.add(TDRC(encoding=3, text=["2025"]))  # the page shows the year the library holds, 2026
    tags.save(first)

    status, payload = _save_from_a_reopened_editor(route, first)
    assert (status, payload.get("code")) == (409, "file_replaced"), (status, payload)
    assert payload.get("error") == "Another file has taken this song's place, so nothing was saved."
    assert _file_title(first) == route.entries[first]["title"], "a refused save writes nothing"


def test_live_an_exception_is_never_set_on_another_song(songs):
    """An exception is not in the file: the app keeps it by path, so it would land on the song lying there now."""
    route, first, second, page = songs
    _exchange(first, second)
    _publish(route, first, second)
    status, payload, _elapsed = _post_edit(route, {first: {"exception_type": "Non-album rarity"}}, tracks=page)
    _assert_refused_and_nothing_written(route, first, second, status, payload)
    assert not _rows(route.setup_url, "select 1 from library.exception_overrides"), "no exception is stored"


def test_live_a_song_another_program_saved_as_a_new_file_is_still_written(songs):
    """Many tag programs write a new file and put it in the old one's place: another number, the same song."""
    route, first, _second, page = songs
    copy = Path(first).with_suffix(".new")
    copy.write_bytes(Path(first).read_bytes())
    copy.replace(first)
    status, payload, _elapsed = _post_edit(route, {first: {"title": NEW_TITLE}}, tracks=page)
    assert status == 200 and payload.get("ok") is True, (status, payload)
    assert _file_title(first) == NEW_TITLE


def test_live_songs_saved_as_new_files_and_exchanged_are_never_written(songs):
    """Neither the number nor the path names the edited song any more."""
    route, first, second, page = songs
    for path in (first, second):
        copy = Path(path).with_suffix(".new")
        copy.write_bytes(Path(path).read_bytes())
        copy.replace(path)
    _exchange(first, second)
    status, payload, _elapsed = _post_edit(route, {first: {"title": NEW_TITLE}}, tracks=page)
    _assert_refused_and_nothing_written(route, first, second, status, payload)


def test_live_a_save_waiting_behind_another_save_of_the_same_song_is_still_written(songs):
    """The other side: an earlier save changes the song's tags, size and time, and it is still the same song."""
    route, first, _second, page = songs

    def earlier_save():
        from music_app.services.metadata import apply_text_repairs_to_file

        apply_text_repairs_to_file(Path(first), {"title": "Earlier Save", "track_number": "7", "genre": "Jazz"})
        _publish(route, first)

    status, payload = _save_while_held(route, first, page, earlier_save)
    assert status == 200 and payload.get("ok") is True, (status, payload)
    assert _file_title(first) == NEW_TITLE


def test_live_an_editor_opened_before_another_save_of_the_same_song_is_still_written(songs):
    route, first, _second, page = songs
    status, payload, _elapsed = _post_edit(route, {first: {"title": "Earlier Save", "track_number": "7"}}, tracks=page)
    assert status == 200 and payload.get("ok") is True, (status, payload)
    status, payload, _elapsed = _post_edit(route, {first: {"title": NEW_TITLE}}, tracks=page)
    assert status == 200 and payload.get("ok") is True, (status, payload)
    assert _file_title(first) == NEW_TITLE


def test_live_repair_album_never_writes_into_another_song(songs):
    """A repair is worked out from the library's entry of a path. The file there may be another song by now."""
    from music_app.services.metadata import apply_text_repairs_to_file, build_text_repairs_for_entry
    from tests.py.asgi_testing import decode_json, run_asgi_request

    route, first, second, page = songs
    apply_text_repairs_to_file(Path(first), {"artist": BROKEN_ARTIST})
    assert "artist" in build_text_repairs_for_entry(_entry(first)), "the library must offer a repair of this artist"
    _publish(route, first)
    _exchange(first, second)

    status, _headers, body = run_asgi_request(route.app, "POST", "/utilities/repair-album", json_body={
        "confirmed": True, "selected_rows": [f"{first}::artist"],
        "album": {"album_id": route.album["id"], "key": route.album["album_key"], "name": ALBUM, "tracks": page}})

    artists = {path: _entry(path)["artist"] for path in (first, second)}
    assert artists == {first: route.entries[second]["artist"], second: BROKEN_ARTIST}, (
        f"The repair of one song was written into another: {artists}")
    payload = decode_json(body)
    assert payload.get("ok") is False and "so nothing was saved" in str(payload.get("error")), (status, payload)


def _is_free(path, *, within_seconds):
    """Whether the next save of this file gets its turn, or waits behind a reservation nobody released."""
    from music_app.services.file_lock_keys import path_lock_key
    from music_app.services.save_tasks import acquire_structural_tag_edit_reservation

    waited = threading.Event()
    timer = threading.Timer(within_seconds, waited.set)
    timer.start()
    try:
        held = acquire_structural_tag_edit_reservation({path_lock_key(path)}, cancel_event=waited)
    finally:
        timer.cancel()
    if held is not None:
        held.release()
    return held is not None


@pytest.mark.parametrize("end", ("nothing-to-write", "refused", "failed-before-its-save-task", "written"))
def test_live_repair_album_releases_its_songs_however_it_ends(songs, monkeypatch, end):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services.metadata import apply_text_repairs_to_file
    from tests.py.asgi_testing import decode_json, run_asgi_request

    route, first, second, page = songs
    if end != "nothing-to-write":
        apply_text_repairs_to_file(Path(first), {"artist": BROKEN_ARTIST})
        _publish(route, first)
    if end == "refused":
        _exchange(first, second)
    acquired, failures = [], []
    acquire = routes.acquire_structural_tag_edit_reservation_async

    async def counted(*args, **kwargs):
        acquired.append(await acquire(*args, **kwargs))
        return acquired[-1]

    monkeypatch.setattr(routes, "acquire_structural_tag_edit_reservation_async", counted)
    if end == "failed-before-its-save-task":
        def no_task(_kind):
            failures.append("no save task")
            raise RuntimeError("no save task")

        monkeypatch.setattr(routes, "create_save_task", no_task)

    try:
        status, _headers, body = run_asgi_request(route.app, "POST", "/utilities/repair-album", json_body={
            "confirmed": True, "selected_rows": [f"{first}::artist"],
            "album": {"album_id": route.album["id"], "key": route.album["album_key"], "name": ALBUM, "tracks": page}})
    except RuntimeError as error:
        assert end == "failed-before-its-save-task" and "no save task" in str(error)
    else:
        if end == "failed-before-its-save-task":
            assert status >= 500, (status, body)
        else:
            payload = decode_json(body)
            assert payload.get("ok") is (end == "written"), (status, payload)
            if end == "written":
                assert payload["changed_count"] == 1, payload
            elif end == "nothing-to-write":
                # A repair that changed no file says so; it does not answer as if it had worked.
                assert (status, payload["error"]) == (409, "Nothing was repaired. No file was changed."), payload

    assert len(acquired) == 1 and bool(failures) is (end == "failed-before-its-save-task")
    assert all(_is_free(path, within_seconds=20) for path in route.entries), "the repair still holds its songs"


def test_live_a_page_from_before_the_sign_in_key_was_replaced_still_saves(songs, monkeypatch):
    """Its marks fit no file any more. The file's length, title and track number say that it is the shown song."""
    route, first, _second, page = songs
    shown = next(track for track in page if track["file_name"] == Path(first).name)
    monkeypatch.setenv("ALBUM_HAVEN_AUTH_HMAC_SECRET", "another made-up key of a test, long enough to sign with")
    marks = {track["path"]: track["file_mark"] for track in _shown_tracks(route)}
    assert shown["file_mark"] and shown["file_mark"] != marks[shown["path"]], "the key must change the marks"

    status, payload, _elapsed = _post_edit(route, {shown["path"]: {"title": NEW_TITLE}}, tracks=page)

    assert status == 200 and payload.get("ok") is True, (status, payload)
    assert _file_title(first) == NEW_TITLE


def test_live_a_page_from_before_the_sign_in_key_was_replaced_never_writes_into_another_song(songs, monkeypatch):
    route, first, second, page = songs
    monkeypatch.setenv("ALBUM_HAVEN_AUTH_HMAC_SECRET", "another made-up key of a test, long enough to sign with")
    _exchange(first, second)
    _publish(route, first, second)
    status, payload, _elapsed = _post_edit(route, {first: {"title": NEW_TITLE}}, tracks=page)
    _assert_refused_and_nothing_written(route, first, second, status, payload)


def test_live_recovery_settles_a_save_whose_every_file_is_gone(songs):
    """The app stopped in a save and the album was deleted before the next start. The files may only have been moved, so
    the record is closed at the start after the library missed them, with its files still named in it."""
    from music_app.services.library_roots import library_root_cache_identity
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository
    from music_app.services.tag_edit_recovery import reconcile_unfinished_tag_edit_intents_on_startup

    route, first, second, _page = songs
    PostgresTagEditIntentRepository(route.config).prepare_intent(
        library_root_identity=library_root_cache_identity(route.config),
        changes=[{"path": path, "old_values": {"title": "Old"}, "requested_values": {"title": NEW_TITLE},
                  "file_number": _file_number(path)} for path in (first, second)])
    for path in (first, second):
        Path(path).unlink()

    def start():
        summary = reconcile_unfinished_tag_edit_intents_on_startup(
            SimpleNamespace(config=route.config, logger=logging.getLogger(__name__)))
        records = _rows(
            route.setup_url, "select status, jsonb_array_length(changes) as files from library.tag_edit_intents")
        return summary, [(row["status"], row["files"]) for row in records]

    summary, records = start()
    assert summary["waiting"] == 1 and summary["failed"] == 0, summary
    assert records == [("recovery_failed", 2)], "its page has an answer, as before"

    _rows(route.setup_url, "update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}',"
                           " 'true') where private_path = any(%s)", ([first, second],))
    summary, records = start()
    assert summary["rolled_back"] == 1 and summary["failed"] == 0, summary
    assert records == [("rolled_back", 2)]


def test_live_recovery_after_a_stop_never_puts_old_tags_into_another_song(songs):
    """The app stopped in a save that exchanges two track numbers, after its first file. The files change places
    before the next start: each path then holds a number the save knows, in the other song."""
    from music_app.services.library_roots import library_root_cache_identity
    from music_app.services.metadata import apply_text_repairs_to_file
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository
    from music_app.services.tag_edit_recovery import reconcile_unfinished_tag_edit_intents_on_startup

    route, first, second, _page = songs
    PostgresTagEditIntentRepository(route.config).prepare_intent(
        library_root_identity=library_root_cache_identity(route.config),
        changes=[{"path": path, "old_values": {"track_number": old}, "requested_values": {"track_number": new},
                  "file_number": _file_number(path),
                  "file_before": [Path(path).stat().st_size, Path(path).stat().st_mtime]}
                 for path, old, new in ((first, "1", "2"), (second, "2", "1"))])
    apply_text_repairs_to_file(Path(first), {"track_number": "2"})
    _exchange(first, second)
    before = {path: Path(path).read_bytes() for path in (first, second)}

    summary = reconcile_unfinished_tag_edit_intents_on_startup(
        SimpleNamespace(config=route.config, logger=logging.getLogger(__name__)))

    written = [Path(path).name for path in before if Path(path).read_bytes() != before[path]]
    assert written == [], f"Recovery wrote one song's old tags into another: {written} {summary}"
