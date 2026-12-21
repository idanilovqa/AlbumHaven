"""An album held as one file of its whole release, in the Edits Queue on real isolated PostgreSQL (0459).

Each test owns a freshly migrated isolated database; no file is written (the CUE sheet's record is stored as the
writer stores it)."""
from __future__ import annotations

import hashlib
import json

from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from music_app.services.musicbrainz_one_file import CUE_EXISTS
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_postgres import _corrections, _decide, _medium, _store_release, _credit
from tests.py.test_musicbrainz_release_identity_postgres import NOW

WHOLE = "00000000-0000-4000-8000-0000000000d3"
TRACKS = [("Harbor Gate", "Amberline"), ("Low Tide", "Amberline"), ("Copper Morning", "Amberline")]


def _one_file_album(monkeypatch, *, name="Amber Cedar.mp3", signals=("durations", "whole_release_in_one_file"),
                    length=200_000):
    """rel-cedar as one file (600 s) of a three-track release, decided with the whole-release signal."""
    setup_url, repository, ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_musicbrainz_releases where album_key = 'rel-cedar'")
        connection.execute("delete from library.local_tracks where track_key = 'rel-cedar-2'")
        library_id = connection.execute("select library_id from library.local_albums where album_key = 'rel-cedar'"
                                        ).fetchone()["library_id"]
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, '/fixture-library', 'main_library', true) returning id", (library_id,)).fetchone()["id"]
        connection.execute(
            "insert into library.local_track_files (track_id, library_root_id, private_path)"
            " select id, %s, %s from library.local_tracks where track_key = 'rel-cedar-1'",
            (root_id, f"/fixture-library/Amberline/Amber Cedar/{name}"))
        connection.execute("update library.local_tracks set duration_seconds = 600 where track_key = 'rel-cedar-1'")
        media = [_medium(1, *TRACKS)]
        for track in media[0]["tracks"]:
            track["length"] = length
        _store_release(connection, WHOLE, "Amber Cedar", _credit("Amberline"), media)
        _decide(connection, "rel-cedar", release=WHOLE, signals=signals)
    return setup_url, repository, library_id


def _one_file_rows(repository):
    return [(row["kind"], row["field"], row["current_value"], row["proposed_value"], row["mode"], row["state"])
            for row in repository.album_rows(album_key="rel-cedar") if row["kind"].startswith("one_file")]


def test_an_mp3_in_one_file_gets_its_cue_sheet_applied_and_its_split_waiting(monkeypatch):
    _setup_url, repository, _library_id = _one_file_album(monkeypatch)
    repository.refresh(observed_at=NOW)

    assert _one_file_rows(repository) == [
        ("one_file_cue", "cue", "Amber Cedar.mp3", "3", "auto", "applied"),
        ("one_file_split", "split", "Amber Cedar.mp3", "3", "review", "pending")]


def test_a_flac_in_one_file_gets_the_cue_sheet_alone(monkeypatch):
    _setup_url, repository, _library_id = _one_file_album(monkeypatch, name="Amber Cedar.flac")
    repository.refresh(observed_at=NOW)
    assert [row[0] for row in _one_file_rows(repository)] == ["one_file_cue"]


def test_without_the_whole_release_signal_the_album_gets_no_one_file_row(monkeypatch):
    _setup_url, repository, _library_id = _one_file_album(monkeypatch, signals=("durations",))
    repository.refresh(observed_at=NOW)
    assert _one_file_rows(repository) == []


def test_approve_all_never_approves_a_split_and_the_split_is_approved_alone(monkeypatch):
    _setup_url, repository, _library_id = _one_file_album(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)

    service.decide_rows(action="approve", section="review", rows=None, actor_account_id=None)
    assert dict((row[0], row[-1]) for row in _one_file_rows(repository))["one_file_split"] == "pending"

    split = {"album_key": "rel-cedar", "field": "split", "disc_number": 0, "track_number": 0,
             "current_value": "Amber Cedar.mp3", "proposed_value": "3"}
    title = {"album_key": "rel-cedar", "field": "title", "disc_number": 1, "track_number": 1,
             "current_value": "Song 1", "proposed_value": "Harbor Gate"}
    service.decide_rows(action="approve", section="review", rows=[split, title], actor_account_id=None)
    assert dict((row[0], row[-1]) for row in _one_file_rows(repository))["one_file_split"] == "pending", \
        "a selection of several rows never approves a split"
    assert service.decide_rows(action="approve", section="review", rows=[split], actor_account_id=None) == 1
    assert dict((row[0], row[-1]) for row in _one_file_rows(repository))["one_file_split"] == "approved"


def test_a_written_cue_sheet_reads_written_marks_its_album_and_undo_returns_it_to_one_file(monkeypatch):
    setup_url, repository, library_id = _one_file_album(monkeypatch)
    repository.refresh(observed_at=NOW)
    content = b"\xef\xbb\xbfFILE \"Amber Cedar.mp3\" MP3\r\n"
    tracks = [{"disc_number": 1, "track_number": n, "title": title, "artist": "", "length_ms": 200_000}
              for n, (title, _artist) in enumerate(TRACKS, start=1)]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(
            "insert into library.musicbrainz_written_cue_sheets (library_id, album_key, cue_path, audio_path, content,"
            " content_sha256, tracks) values (%s, 'rel-cedar', %s, %s, %s, %s, %s)",
            (library_id, "/fixture-library/Amberline/Amber Cedar/Amber Cedar.cue",
             "/fixture-library/Amberline/Amber Cedar/Amber Cedar.mp3", content, hashlib.sha256(content).hexdigest(),
             json.dumps(tracks)))
        marked = connection.execute("select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
                                    " join library.local_albums albums on albums.id = marks.album_id").fetchall()
    assert [row["album_key"] for row in marked] == ["rel-cedar"], "the keyed trigger marks that album alone"

    repository.refresh(observed_at=NOW)
    assert dict((row[0], row[-1]) for row in _one_file_rows(repository))["one_file_cue"] == "written"
    plan = repository.one_file_plan(library_id=None, album_key="rel-cedar")
    assert plan["written"]["content"] == content and len(plan["written"]["tracks"]) == 3

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.musicbrainz_written_cue_sheets where album_key = 'rel-cedar'")
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_decisions (library_id, album_key, field,"
            " disc_number, track_number, current_value, proposed_value, decision, decided_at)"
            " values (%s, 'rel-cedar', 'cue', 0, 0, 'Amber Cedar.mp3', '3', 'undone', %s)", (library_id, NOW))
    repository.refresh(observed_at=NOW)
    rows = dict((row[0], row[-1]) for row in _one_file_rows(repository))
    assert rows == {"one_file_cue": "undone", "one_file_split": "pending"}, \
        "undone, never written again; the split is suggested again"


def _album_ids(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        root_id = connection.execute("select id from library.library_roots where root_path = '/fixture-library'"
                                     ).fetchone()["id"]
        album_id = connection.execute("select id from library.local_albums where album_key = 'rel-cedar'"
                                      ).fetchone()["id"]
    return root_id, album_id


def test_release_lengths_that_do_not_fit_the_file_get_no_cue_sheet_row(monkeypatch):
    # Three tracks of 300 s: the third would start at the file's end (600 s).
    _setup_url, repository, _library_id = _one_file_album(monkeypatch, length=300_000)
    repository.refresh(observed_at=NOW)
    assert [row[0] for row in _one_file_rows(repository)] == ["one_file_split"]


def test_a_sheet_the_scan_indexed_beside_the_file_waits_as_its_replacement(monkeypatch):
    setup_url, repository, library_id = _one_file_album(monkeypatch)
    root_id, _album_id = _album_ids(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.cue_programs (library_id, library_root_id, source_kind, source_identity,"
            " source_bytes, revision_sha256, is_valid, is_active, source_status)"
            " values (%s, %s, 'external', 'Amberline/Amber Cedar/Amber Cedar.cue', %s, %s, false, false, 'invalid')",
            (library_id, root_id, b"FILE \"Other.wav\" WAVE", "b" * 64))
    repository.refresh(observed_at=NOW)
    assert _one_file_rows(repository)[0] == ("one_file_cue", "cue_replace", "Amber Cedar.mp3", "3", "review",
                                             "pending")


def test_a_sheet_found_when_writing_waits_as_its_replacement_without_a_failure_reason(monkeypatch):
    setup_url, repository, library_id = _one_file_album(monkeypatch)
    _root_id, album_id = _album_ids(setup_url)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.musicbrainz_file_steps (library_id, album_key, kind, moves, state, reason)"
            " values (%s, 'rel-cedar', 'cue', '[]', 'failed', %s)", (library_id, CUE_EXISTS))
    repository.refresh(album_ids=[album_id], observed_at=NOW)
    rows = [row for row in repository.album_rows(album_key="rel-cedar") if row["kind"] == "one_file_cue"]
    assert [(row["field"], row["mode"], row["state"], row.get("reason")) for row in rows] == [
        ("cue_replace", "review", "pending", None)]


def test_a_replaced_sheet_reads_written_as_its_replacement(monkeypatch):
    setup_url, repository, library_id = _one_file_album(monkeypatch)
    repository.refresh(observed_at=NOW)
    content = b"FILE \"Amber Cedar.mp3\" MP3\r\n"
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.musicbrainz_written_cue_sheets (library_id, album_key, cue_path, audio_path, content,"
            " content_sha256, previous_content, tracks) values (%s, 'rel-cedar', %s, %s, %s, %s, %s, '[]')",
            (library_id, "/fixture-library/Amberline/Amber Cedar/Amber Cedar.cue",
             "/fixture-library/Amberline/Amber Cedar/Amber Cedar.mp3", content, hashlib.sha256(content).hexdigest(),
             b"FILE \"Other.wav\" WAVE"))
    repository.refresh(observed_at=NOW)
    assert [(row[1], row[-1]) for row in _one_file_rows(repository) if row[0] == "one_file_cue"] == [
        ("cue_replace", "written")]



def test_an_undone_replacement_stays_undone_though_the_sheet_put_back_is_not_indexed(monkeypatch):
    setup_url, repository, library_id = _one_file_album(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_decisions (library_id, album_key, field,"
            " disc_number, track_number, current_value, proposed_value, decision, decided_at)"
            " values (%s, 'rel-cedar', 'cue_replace', 0, 0, 'Amber Cedar.mp3', '3', 'undone', %s)", (library_id, NOW))
    repository.refresh(observed_at=NOW)
    assert [(row[1], row[-1]) for row in _one_file_rows(repository) if row[0] == "one_file_cue"] == [
        ("cue_replace", "undone")]

