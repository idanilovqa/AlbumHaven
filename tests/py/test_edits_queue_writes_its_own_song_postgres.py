"""An approved change that waits in the Edits Queue is written into its own song, also when the files at two paths
change places before its write: the library may have seen it, or not. Real tagged MP3 files, the real save, a throwaway
database."""
from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path

import pytest

from music_app.routes.musicbrainz_corrections_writer_asgi import MusicBrainzCorrectionsWriter
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_always_save_rows_postgres import (  # noqa: F401 (live fixture)
    ARTIST, TITLES, _file_title, _rows, edit_route)
from tests.py.test_musicbrainz_corrections_postgres import BOX, _credit, _decide, _medium, _store_release
from tests.py.test_musicbrainz_release_identity_postgres import NOW
from tests.py.test_queued_tag_save_of_renamed_songs_postgres import _hold, _wait_until_queued

WRITTEN = f"{TITLES[0]}!"


def _publish(route, *paths):
    """The library learns of the files now at ``paths``, as from the watcher."""
    from music_app.services.metadata import read_metadata_for_file
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    entries = {}
    for path in paths:
        stat = Path(path).stat()
        entries[path] = {**read_metadata_for_file(Path(path)), "path": path, "mtime": stat.st_mtime,
                         "size": stat.st_size, "library_root_id": "rows-root", "library_root_category": "main_library",
                         "exception_type": None}
    PostgresScanCacheAdapter(route.config, connect=isolatedPostgres._connect).persist_targeted_inventory_mutation(
        root_id="rows-root", active_file_entries=entries, caller="unnamed")


def _change_places(first, second):
    parked = Path(first).with_suffix(".parked")
    Path(first).rename(parked)
    Path(second).rename(first)
    parked.rename(second)


@pytest.fixture
def waiting(edit_route):  # noqa: F811
    """The album's first song with a title correction ready to be written; its file and the second song's."""
    first, second, _third = edit_route.entries
    _publish(edit_route, *edit_route.entries)
    key = edit_route.album["album_key"]
    with isolatedPostgres._connect(edit_route.setup_url) as connection:
        _store_release(connection, BOX, "Row Album", _credit(ARTIST),
                       [_medium(1, *((title, ARTIST) for title in (WRITTEN, *TITLES[1:])))])
        _decide(connection, key, release=BOX)
    repository = MusicBrainzCorrectionsPostgresRepository(edit_route.config)
    repository.refresh(observed_at=NOW)
    picked = [{**row, "album_key": key} for row in repository.album_write(album_key=key, picked=True)["rows"]
              if row["field"] == "title"]
    assert [(row["current_value"], row["proposed_value"]) for row in picked] == [(TITLES[0], WRITTEN)]
    writer = MusicBrainzCorrectionsWriter(edit_route.app, now=lambda: NOW)
    return edit_route, first, second, lambda: asyncio.run(writer._write_album(key, picked, None))


def test_an_unchanged_album_is_written(waiting):
    _route, first, second, write = waiting
    assert write() == 1
    assert (_file_title(first), _file_title(second)) == (WRITTEN, TITLES[1])


@pytest.mark.real_media_write_reservations
def test_a_tag_another_program_changed_is_kept_though_the_files_size_and_time_are_as_before(waiting):
    """Its spare room takes the longer title: only the tag tells. The library then opens the file again, whatever its
    time says."""
    from mutagen.id3 import ID3

    route, first, _second, write = waiting
    found = Path(first).stat()
    tags = ID3(first)
    if len(f"{TITLES[0]} (Live)") > len(TITLES[0]) + tags._padding:
        pytest.fail("the fixture's file has no spare room")
    tags["TIT2"].text = [f"{TITLES[0]} (Live)"]
    tags.save(first, padding=lambda info: info.padding)
    os.utime(first, ns=(found.st_atime_ns, found.st_mtime_ns))
    assert (Path(first).stat().st_size, Path(first).stat().st_mtime_ns) == (found.st_size, found.st_mtime_ns)
    before = {path: Path(path).read_bytes() for path in route.entries}

    assert write() is None

    assert {path: Path(path).read_bytes() for path in route.entries} == before, "no file was written"
    assert [row["reason"] for row in _rows(
        route.setup_url, "select reason from library.local_album_musicbrainz_correction_failures")] == [
            f"{Path(first).name} is no longer the file the library read, so nothing of this album was written."]
    assert [float(row["mtime"]) for row in _rows(route.setup_url, f"""
        select metadata #>> '{{scan_cache,file_entry,mtime}}' as mtime from library.local_track_files
        where private_path = '{first.replace("'", "''")}'""")] == [0.0]


def test_files_that_changed_places_unseen_leave_the_album_unwritten_and_say_why(waiting):
    route, first, second, write = waiting
    _change_places(first, second)
    before = {path: Path(path).read_bytes() for path in route.entries}

    assert write() is None

    assert {path: Path(path).read_bytes() for path in route.entries} == before, "no file was written"
    reasons = [row["reason"] for row in _rows(
        route.setup_url, "select reason from library.local_album_musicbrainz_correction_failures")]
    assert reasons and all(reason.startswith(f"{Path(first).name} is no longer the file the library read")
                           for reason in reasons), reasons


@pytest.mark.real_media_write_reservations
def test_files_that_change_places_while_the_save_waits_are_refused_in_its_words_and_tried_again(waiting):
    from music_app.services.media_write_reservations import REPLACED_ERROR

    route, first, second, write = waiting
    failures = "select reason from library.local_album_musicbrainz_correction_failures"
    before = {path: Path(path).read_bytes() for path in route.entries}
    held, written = _hold(first), []
    writing = threading.Thread(target=lambda: written.append(write()), daemon=True)
    writing.start()
    try:
        _wait_until_queued(route)  # past the writer's own look at the files
        _change_places(first, second)
    finally:
        held.release()
        writing.join(60)

    assert written == [None], "nothing counts as written"
    changed = {**before, first: before[second], second: before[first]}
    assert {path: Path(path).read_bytes() for path in route.entries} == changed, "no file was written"
    assert [row["reason"] for row in _rows(route.setup_url, failures)] == [REPLACED_ERROR]

    _change_places(first, second)
    assert write() == 1, "the change still waits, and is written once its own song is back"
    assert (_file_title(first), _file_title(second)) == (WRITTEN, TITLES[1])
    assert _rows(route.setup_url, failures) == []


def test_files_that_changed_places_and_are_not_compared_yet_are_compared_before_the_write(waiting):
    route, first, second, write = waiting
    _change_places(first, second)
    _publish(route, first, second)
    other = Path(first).read_bytes()

    write()

    assert Path(first).read_bytes() == other, "the other song keeps its own tags"
    assert _file_title(second) in (TITLES[0], WRITTEN), "the change is written into its own song, or not at all"


def test_a_song_changed_by_an_earlier_write_is_still_written(waiting):
    from music_app.services.metadata import apply_text_repairs_to_file

    route, first, _second, write = waiting
    apply_text_repairs_to_file(Path(first), {"genre": "Jazz"})
    _publish(route, first)
    assert write() == 1
    assert _file_title(first) == WRITTEN
