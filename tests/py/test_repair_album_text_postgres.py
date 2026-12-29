"""Repair Album writes the readable text into the files' tags, for every field Problematic Files offers it for.

The library stores a title and an album artist already made readable, so a repair worked out from those finds
nothing to do. The real app and its repair route, tagged MP3 files, a throwaway database.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from tests.py.test_edits_always_save_rows_postgres import (  # noqa: F401 (live fixture)
    ALBUM, _file_title, _persisted_title, _rows, edit_route,
)
from tests.py.test_queued_tag_save_of_renamed_songs_postgres import _entry, _publish

# The repair asks its reservation for the stored file numbers and to have a file read again; the in-process stand-in
# answers neither.
pytestmark = pytest.mark.real_media_write_reservations

READABLE = "\u041f\u0435\u0441\u043d\u044f \u041e \u0414\u043e\u043c\u0435"
MISREAD = READABLE.encode("cp1251").decode("latin-1")
FRAMES = {"title": "TIT2", "album_artist": "TPE2", "artist": "TPE1"}


def _tag(path, field):
    from mutagen.id3 import ID3

    return str(ID3(path).get(FRAMES[field]))


def _misread(route, field, paths):
    from music_app.services.metadata import apply_text_repairs_to_file, build_text_repairs_for_entry

    for path in paths:
        apply_text_repairs_to_file(Path(path), {field: MISREAD})
        assert build_text_repairs_for_entry(_entry(path)) == {field: READABLE}, "the page must offer this repair"
    _publish(route, *paths)


def _repair(route, field, paths):
    from music_app.services.save_tasks import save_task_result
    from tests.py.asgi_testing import decode_json, run_asgi_request

    album = _rows(route.setup_url, """select albums.id, albums.album_key from library.local_track_files files
        join library.local_tracks tracks on tracks.id = files.track_id
        join library.local_albums albums on albums.id = tracks.album_id where files.private_path = %s""", (paths[0],))[0]
    status, _headers, body = run_asgi_request(route.app, "POST", "/utilities/repair-album", json_body={
        "confirmed": True, "selected_rows": [f"{path}::{field}" for path in paths],
        "album": {"album_id": album["id"], "key": album["album_key"], "name": ALBUM,
                  "tracks": [{"path": path} for path in route.entries]}})
    payload = decode_json(body)
    if payload.get("save_task_id"):
        deadline = time.monotonic() + 30
        while (task := save_task_result(payload["save_task_id"]))["status"] not in ("completed", "failed"):
            assert time.monotonic() < deadline, task
            time.sleep(0.02)
        assert task["status"] == "completed", task
    return status, payload


def _corrected_by_another_program(path, title):
    """In place, as a tag editor does: the file keeps its number."""
    from mutagen.id3 import TIT2, ID3

    tags = ID3(path)
    tags.add(TIT2(encoding=3, text=[title]))
    tags.save(path)
    now = Path(path).stat()
    os.utime(path, (now.st_atime, now.st_mtime + 5))


@pytest.fixture
def read_again(edit_route, monkeypatch):  # noqa: F811
    """The paths a request has the library read again; the watcher does that in the running app."""
    from music_app.services.media_write_reservations import MediaWriteReservation

    paths = []
    # The app's start names its own queue; what the request asks of its reservation is what counts here.
    monkeypatch.setattr(MediaWriteReservation, "read_again", lambda _reservation, path: paths.append(path))
    return paths


def _scanned(route, path, field):
    return _rows(route.setup_url, "select metadata #>> array['scan_cache', 'file_entry', %s] as value "
                 "from library.local_track_files where private_path = %s", (field, path))[0]["value"]


@pytest.mark.parametrize("field", ("title", "album_artist"))
def test_live_repair_album_writes_the_readable_text_into_the_files(edit_route, field):  # noqa: F811
    paths = list(edit_route.entries)[:1] if field == "title" else list(edit_route.entries)
    _misread(edit_route, field, paths)

    status, payload = _repair(edit_route, field, paths)

    assert status == 200 and payload["ok"] is True and payload["changed_count"] == len(paths), (status, payload)
    assert {_tag(path, field) for path in paths} == {READABLE}
    assert {_scanned(edit_route, path, field) for path in paths} == {READABLE}


def test_live_a_repair_of_one_field_leaves_a_misread_title_to_be_repaired_later(edit_route):  # noqa: F811
    first = next(iter(edit_route.entries))
    _misread(edit_route, "title", [first])
    from music_app.services.metadata import apply_text_repairs_to_file

    apply_text_repairs_to_file(Path(first), {"artist": MISREAD})
    _publish(edit_route, first)

    status, payload = _repair(edit_route, "artist", [first])

    assert status == 200 and payload["changed_count"] == 1, (status, payload)
    assert (_tag(first, "artist"), _file_title(first)) == (READABLE, MISREAD)
    assert _scanned(edit_route, first, "title") == MISREAD, "the title in the file is still misread, so it stays listed"
    assert _persisted_title(edit_route, first) == READABLE


def test_live_a_repair_that_changes_no_file_does_not_answer_as_if_it_had(edit_route):  # noqa: F811
    first = next(iter(edit_route.entries))
    before = Path(first).read_bytes()

    status, payload = _repair(edit_route, "title", [first])

    assert Path(first).read_bytes() == before
    assert status == 409 and payload["ok"] is False and payload["error"], (status, payload)


def test_live_a_title_another_program_already_corrected_is_taken_over(edit_route):  # noqa: F811
    first = next(iter(edit_route.entries))
    _misread(edit_route, "title", [first])
    _corrected_by_another_program(first, READABLE)
    before = Path(first).read_bytes()

    status, payload = _repair(edit_route, "title", [first])

    assert status == 200 and payload["changed_count"] == 1, (status, payload)
    assert Path(first).read_bytes() == before
    assert _scanned(edit_route, first, "title") == READABLE, "the repair is no longer offered"


@pytest.mark.parametrize("forget, still_held", [
    pytest.param("file_volume_id = null, file_object_id = null",
                 "file_volume_id is not null or file_object_id is not null", id="number"),
    pytest.param("metadata = metadata #- '{scan_cache,file_entry,size}' #- '{scan_cache,file_entry,mtime}'",
                 "(metadata #> '{scan_cache,file_entry}') ?| array['size', 'mtime']", id="size-and-time"),
])
def test_live_a_corrected_title_is_kept_when_the_library_does_not_know_the_file(
    edit_route, read_again, forget, still_held,  # noqa: F811
):
    """Nothing stored to tell that the file changed: its own title decides, never the library's reading of it."""
    first = next(iter(edit_route.entries))
    _misread(edit_route, "title", [first])
    _rows(edit_route.setup_url, f"update library.local_track_files set {forget} where private_path = %s", (first,))
    assert _rows(edit_route.setup_url, f"select ({still_held}) as held from library.local_track_files "
                                       "where private_path = %s", (first,))[0]["held"] is False
    _corrected_by_another_program(first, "Corrected Elsewhere")
    before = Path(first).read_bytes()

    status, payload = _repair(edit_route, "title", [first])

    assert Path(first).read_bytes() == before, "the repair wrote over the title the user had corrected"
    assert (status, payload["ok"]) == (409, False), (status, payload)
    assert read_again == [first], (status, payload)


def test_live_a_title_corrected_otherwise_is_kept_and_read_again(edit_route, read_again):  # noqa: F811
    from music_app.services.metadata import build_text_repairs_for_entry

    first = next(iter(edit_route.entries))
    _misread(edit_route, "title", [first])
    _corrected_by_another_program(first, "Corrected Elsewhere")
    before = Path(first).read_bytes()

    status, payload = _repair(edit_route, "title", [first])

    assert Path(first).read_bytes() == before, "the repair wrote over the title the user had corrected"
    assert (status, payload["ok"]) == (409, False), (status, payload)
    assert read_again == [first], (status, payload)
    _publish(edit_route, first)
    assert _scanned(edit_route, first, "title") == _persisted_title(edit_route, first) == "Corrected Elsewhere"
    assert build_text_repairs_for_entry({"title": _scanned(edit_route, first, "title")}) == {}


def _touched(route, path):
    os.utime(path, (Path(path).stat().st_atime, Path(path).stat().st_mtime + 3600))


def _put_back_as_a_new_file(route, path):
    """As a restored backup or a copied folder: another file number and time, the same content."""
    copy = Path(path).with_suffix(".copy")
    copy.write_bytes(Path(path).read_bytes())
    os.replace(copy, path)
    _touched(route, path)


def _unknown_size_and_time(route, path):
    _rows(route.setup_url, "update library.local_track_files set metadata = metadata "
                           "#- '{scan_cache,file_entry,size}' #- '{scan_cache,file_entry,mtime}' "
                           "where private_path = %s", (path,))


@pytest.mark.parametrize("change", (_touched, _put_back_as_a_new_file, _unknown_size_and_time))
def test_live_a_file_that_differs_from_the_library_in_size_or_time_alone_is_repaired(
    edit_route, read_again, change,  # noqa: F811
):
    first = next(iter(edit_route.entries))
    _misread(edit_route, "title", [first])
    change(edit_route, first)

    status, payload = _repair(edit_route, "title", [first])

    assert status == 200 and payload["changed_count"] == 1, (status, payload)
    assert _tag(first, "title") == _scanned(edit_route, first, "title") == READABLE
    assert read_again == []
