"""The background work on songs' sound against real Postgres (migration 0734): the matcher asks, the job makes a few,
the artists are matched again, and a changed file is made anew. Each test owns its library and asserts on its rows."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from music_app.services import lastfm_fingerprints as fingerprints
from music_app.services import lastfm_history_store as store
from music_app.services.audio_fingerprint import FingerprintUnavailable
from music_app.services.scrobble_matching import PlayMatcher
from music_app.services.lastfm_popularity import recalculate_artist
from music_app.worker.runner import JobStopped
from tests.py.test_background_jobs_postgres import connect, runtime_url  # noqa: F401 (live fixtures)
from tests.py.test_lastfm_history_import_postgres import _add_album, library  # noqa: F401 (live fixture)
from tests.py.test_scrobble_matching import _sound


@pytest.fixture
def songs(library, monkeypatch):
    """One title on two albums and one of its own; `sounds` says what each song's file sounds like."""
    library.first = _add_album(library, "Artist", "First", ["Harbour", "Alone"])
    library.second = _add_album(library, "Artist", "Collected", ["Harbour"])
    library.sounds, library.asked = {}, []
    with library.owner_connect() as connection:
        for track_id in (*library.first, *library.second):
            connection.execute(
                "insert into library.local_track_files (track_id, private_path, file_size_bytes, modified_at) "
                "values (%s, %s, 1000, '2026-01-01')", (track_id, _path(library, track_id)))
        # Too far apart for lengths to call them one recording, near enough for their sound to.
        for track_id, length in ((library.first[0], 240), (library.second[0], 250)):
            connection.execute("update library.local_tracks set duration_seconds = %s where id = %s", (length, track_id))
        connection.execute("delete from integration.lastfm_changed_artists where library_id = %s", (library.library_id,))
        connection.commit()

    def fingerprint_file(path, _executable, _checkpoint):
        library.asked.append(path)
        found = library.sounds.get(path)
        if found is None:
            raise FingerprintUnavailable("the file could not be decoded")
        return found

    monkeypatch.setattr(fingerprints, "fingerprint_file", fingerprint_file)
    monkeypatch.setattr("music_app.services.ffmpeg_runtime.resolve_ffmpeg_executable", lambda: "some-ffmpeg")
    library.config["ALBUM_HAVEN_BACKGROUND_MODE"] = "worker"
    return library


def _path(library, track_id: int) -> str:
    return f"/{library.library_id}/{track_id}.flac"


def _run(library, checkpoint=lambda: None) -> float:
    """One run of the job; how long it rests before the next."""
    del library.queued[:]
    fingerprints.run_fingerprint_job(SimpleNamespace(
        payload={}, config=library.config, checkpoint=checkpoint, progress=lambda **_fields: None,
        logger=logging.getLogger(__name__)))
    [(kind, options)] = library.queued
    assert (kind, options["dedupe_key"]) == (fingerprints.FINGERPRINT_JOB_KIND, "all")
    return options["delay_seconds"]


def _ask(library) -> None:
    with library.connect() as connection:
        found, _artists = store.read_songs(connection, library.library_id)
        store.want_fingerprints(connection, PlayMatcher(found).songs_to_compare())
        connection.commit()


def _rows(library) -> dict[int, dict]:
    with library.connect() as connection:
        return {row["track_id"]: row for row in connection.execute(
            """select files.track_id, sound.*, sound.due_at <= now() as is_due
               from integration.lastfm_track_fingerprints sound
               join library.local_track_files files on files.id = sound.track_file_id
               join library.local_tracks tracks on tracks.id = files.track_id where tracks.library_id = %s""",
            (library.library_id,)).fetchall()}


def _recordings(library) -> int:
    """How many recordings the two songs of one title are."""
    with library.connect() as connection:
        matcher = PlayMatcher(store.read_songs(connection, library.library_id)[0])
    return len({matcher.recording(library.first[0]), matcher.recording(library.second[0])})


def _changed_artists(library) -> int:
    with library.connect() as connection:
        return connection.execute("select count(*) as n from integration.lastfm_changed_artists where library_id = %s",
                                  (library.library_id,)).fetchone()["n"]


def test_only_the_songs_sharing_a_title_are_made_and_their_artist_is_matched_again(songs):
    sound = _sound(1)
    songs.sounds = {_path(songs, songs.first[0]): sound, _path(songs, songs.second[0]): sound}
    _ask(songs)
    assert set(_rows(songs)) == {songs.first[0], songs.second[0]}
    assert _changed_artists(songs) == 0 and _recordings(songs) == 2

    assert _run(songs) < fingerprints.IDLE_SECONDS
    assert all(row["due_at"] is None and bytes(row["fingerprint"]) == sound for row in _rows(songs).values())
    assert _changed_artists(songs) == 1 and _recordings(songs) == 1

    # Nothing is asked for or made twice.
    _ask(songs)
    del songs.asked[:]
    _run(songs)
    assert songs.asked == []


def test_a_file_that_changed_is_left_out_and_made_anew(songs):
    paths = _path(songs, songs.first[0]), _path(songs, songs.second[0])
    songs.sounds = dict.fromkeys(paths, _sound(1))
    _ask(songs)
    _run(songs)
    with songs.owner_connect() as connection:
        # A scan that finds the file as it was changes nothing.
        connection.execute("update library.local_track_files set last_seen_at = now() where private_path = any(%s)",
                           (list(paths),))
        connection.commit()
        assert not any(row["is_due"] for row in _rows(songs).values())
        connection.execute("update library.local_track_files set file_size_bytes = 2000 where private_path = %s",
                           (paths[1],))
        connection.commit()
    assert [track_id for track_id, row in _rows(songs).items() if row["is_due"]] == [songs.second[0]]
    assert _recordings(songs) == 2

    songs.sounds[paths[1]] = _sound(2)
    del songs.asked[:]
    _run(songs)
    assert songs.asked == [paths[1]]
    assert _recordings(songs) == 2


def test_a_file_that_cannot_be_read_waits_longer_each_time(songs):
    _ask(songs)
    _run(songs)
    rows = _rows(songs).values()
    assert {(row["attempts"], row["last_error"], row["is_due"]) for row in rows} == {
        (1, "the file could not be decoded", False)}
    assert _changed_artists(songs) == 0
    # Asked for again, it still waits.
    _ask(songs)
    assert not any(row["is_due"] for row in _rows(songs).values())
    with songs.owner_connect() as connection:
        connection.execute("update integration.lastfm_track_fingerprints set due_at = now() where track_file_id = any(%s)",
                           ([row["track_file_id"] for row in rows],))
        connection.commit()
    _run(songs)
    with songs.connect() as connection:
        waits = connection.execute(
            "select extract(epoch from due_at - updated_at) as seconds from integration.lastfm_track_fingerprints "
            "where track_file_id = any(%s)", ([row["track_file_id"] for row in rows],)).fetchall()
    assert {round(row["seconds"]) for row in waits} == {24 * 60 * 60}


def test_a_stopped_run_keeps_what_it_finished(songs):
    songs.sounds = {_path(songs, track_id): _sound(1) for track_id in (songs.first[0], songs.second[0])}
    _ask(songs)

    def stop_after_one():
        if songs.asked:
            raise JobStopped()

    with pytest.raises(JobStopped):
        _run(songs, stop_after_one)
    assert sorted(row["due_at"] is None for row in _rows(songs).values()) == [False, True]
    assert _changed_artists(songs) == 1
    _run(songs)
    assert len(songs.asked) == 2


def test_the_process_that_serves_pages_never_does_this_work(songs):
    songs.config["ALBUM_HAVEN_BACKGROUND_MODE"] = "inprocess"
    _ask(songs)
    del songs.queued[:]
    fingerprints.run_fingerprint_job(SimpleNamespace(config=songs.config))
    assert songs.queued == [] and songs.asked == []


def test_an_artists_listens_ask_for_the_sound_of_the_songs_they_are_divided_between(songs):
    with songs.connect() as connection:
        artist_id = connection.execute("select id from library.local_artists where library_id = %s",
                                       (songs.library_id,)).fetchone()["id"]
        recalculate_artist(connection, artist_id)
        connection.commit()
    assert set(_rows(songs)) == {songs.first[0], songs.second[0]}


def test_the_work_is_found_by_its_index(songs):
    with songs.connect() as connection:
        connection.execute("set local enable_seqscan = off")
        plan = "\n".join(next(iter(row.values())) for row in connection.execute(
            "explain select track_file_id, attempts, due_at from integration.lastfm_track_fingerprints "
            "where due_at <= now() order by due_at, track_file_id limit 25").fetchall())
    assert "lastfm_track_fingerprints_due_idx" in plan and "Sort" not in plan


def test_copies_of_one_file_are_one_recording_before_any_fingerprint_is_made(songs, monkeypatch):
    first, second = _path(songs, songs.first[0]), _path(songs, songs.second[0])
    digests = {first: b"one sound", second: b"one sound"}
    monkeypatch.setattr(fingerprints, "audio_digest", digests.__getitem__)
    # No fingerprint can be made: ffmpeg is not there.
    monkeypatch.setattr("music_app.services.ffmpeg_runtime.resolve_ffmpeg_executable", lambda: None)
    _ask(songs)
    assert _run(songs) < fingerprints.IDLE_SECONDS
    assert _recordings(songs) == 1 and _changed_artists(songs) == 1

    # A changed file is read again, and until then says nothing.
    digests[second] = b"another sound"
    with songs.owner_connect() as connection:
        connection.execute("update library.local_track_files set file_size_bytes = 2000 where private_path = %s", (second,))
        connection.commit()
    assert _recordings(songs) == 2
    _run(songs)
    assert _recordings(songs) == 2
    assert {bytes(row["sound_hash"]) for row in _rows(songs).values()} == {b"one sound", b"another sound"}


def test_a_drive_that_is_away_does_not_hold_up_the_other_files(songs, monkeypatch):
    away, here = _path(songs, songs.first[0]), _path(songs, songs.second[0])

    def digest(path):
        if path == away:
            raise FileNotFoundError(path)
        return b"a sound"

    monkeypatch.setattr(fingerprints, "audio_digest", digest)
    monkeypatch.setattr(fingerprints, "DIGEST_FILES", 1)
    monkeypatch.setattr("music_app.services.ffmpeg_runtime.resolve_ffmpeg_executable", lambda: None)
    _ask(songs)
    _run(songs)
    _run(songs)
    rows = _rows(songs)
    assert rows[songs.first[0]]["sound_hash"] is None
    assert bytes(rows[songs.second[0]]["sound_hash"]) == b"a sound"
