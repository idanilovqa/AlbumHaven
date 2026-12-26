"""An album held as one file of its whole release, in the Edits Queue on real isolated PostgreSQL (0459).

Each test owns a freshly migrated isolated database; no file is written (the CUE sheet's record is stored as the
writer stores it)."""
from __future__ import annotations

import hashlib
import json

import pytest

from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from music_app.services.musicbrainz_one_file import CUE_EXISTS
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_postgres import _corrections, _decide, _medium, _store_release, _credit
from tests.py.test_musicbrainz_release_identity_postgres import NOW
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

WHOLE = "00000000-0000-4000-8000-0000000000d3"
TRACKS = [("Harbor Gate", "Amberline"), ("Low Tide", "Amberline"), ("Copper Morning", "Amberline")]
FLAC = "Amber Cedar.flac"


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


# An MP3 in one file: its CUE sheet applies by itself, its split waits for approval.
MP3_ROWS = [("one_file_cue", "cue", "Amber Cedar.mp3", "3", "auto", "applied"),
            ("one_file_split", "split", "Amber Cedar.mp3", "3", "review", "pending")]


def _one_file_rows(repository):
    return [(row["kind"], row["field"], row["current_value"], row["proposed_value"], row["mode"], row["state"])
            for row in repository.album_rows(album_key="rel-cedar") if row["kind"].startswith("one_file")]


def test_an_mp3_in_one_file_gets_its_sheet_applied_and_one_split_waiting(monkeypatch):
    _setup_url, repository, _library_id = _one_file_album(monkeypatch)
    repository.refresh(observed_at=NOW)

    assert sorted(_one_file_rows(repository)) == MP3_ROWS


def test_a_leftover_track_whose_only_file_is_stale_leaves_the_one_file_row_with_its_plain_name(monkeypatch):
    """A track row left behind by files moved away long ago (its only file stale, of the same name) is not one of
    the album's files: the album is still one file, its row shows the plain name, and its plan is the live file's."""
    setup_url, repository, _library_id = _one_file_album(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, track_number,"
            " duration_seconds, metadata) select library_id, album_id, artist_id, 'rel-cedar-left', 'Harbor Gate',"
            " 1, 600, '{}'::jsonb from library.local_tracks where track_key = 'rel-cedar-1'")
        connection.execute(
            # Stale as the scan cache marks it: the stale flag is generated from the file's metadata (0021).
            "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
            " select tracks.id, files.library_root_id, '/fixture-library/Old Copy/Amber Cedar.mp3',"
            " '{\"scan_cache\": {\"stale\": true}}'::jsonb"
            " from library.local_tracks tracks, library.local_track_files files"
            " join library.local_tracks live on live.id = files.track_id and live.track_key = 'rel-cedar-1'"
            " where tracks.track_key = 'rel-cedar-left'")
    repository.refresh(observed_at=NOW)

    assert sorted(_one_file_rows(repository)) == MP3_ROWS
    assert repository.one_file_plan(library_id=None, album_key="rel-cedar", part=0)["path"] == \
        "/fixture-library/Amberline/Amber Cedar/Amber Cedar.mp3"


def test_the_songs_of_an_album_in_one_file_are_read_by_key_and_any_other_album_has_none(monkeypatch):
    _setup_url, repository, _library_id = _one_file_album(monkeypatch)

    songs = repository.album_songs(library_id=None, album_key="rel-cedar")

    assert [(song["part"], song["track_number"], song["title"], song["artist"], song["length_ms"], song["start"],
             song["best_guess"]) for song in songs] == [
        (0, 1, "Harbor Gate", "Amberline", 200_000, 0, True), (0, 2, "Low Tide", "Amberline", 200_000, 15_000, True),
        (0, 3, "Copper Morning", "Amberline", 200_000, 30_000, True)]
    assert {song["path"] for song in songs} == {"/fixture-library/Amberline/Amber Cedar/Amber Cedar.mp3"}
    assert repository.album_songs(library_id=None, album_key="rel-harbor") == [], "an album of a file per song"
    assert repository.album_songs(library_id=None, album_key="no-such-album") == []


def test_the_split_plan_carries_the_librarys_convert_rare_lossless_formats_choice(monkeypatch):
    setup_url, repository, library_id = _one_file_album(monkeypatch)
    assert repository.one_file_plan(library_id=None, album_key="rel-cedar")["format"] is None, "nothing stored: FLAC"
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.library_root_settings (library_id, settings_payload) values (%s, %s::jsonb)"
            " on conflict (library_id) do update set settings_payload ="
            " library.library_root_settings.settings_payload || excluded.settings_payload",
            (library_id, json.dumps({"rare_lossless_format": "mp3"})))
    assert repository.one_file_plan(library_id=None, album_key="rel-cedar")["format"] == "mp3"


def test_a_one_file_approval_keeps_its_plan_until_unapproved_and_a_new_approval_keeps_the_new_one(monkeypatch):
    import psycopg

    setup_url, repository, _library_id = _one_file_album(monkeypatch, name="Amber Cedar.iso.wv")
    repository.refresh(observed_at=NOW)
    split = {"album_key": "rel-cedar", "field": "split", "disc_number": 0, "track_number": 0,
             "current_value": "Amber Cedar.iso.wv", "proposed_value": "3"}

    def decide(decision, states, plan=None):
        return repository.decide(decision=decision, from_states=states, rows=[split], actor_account_id=None,
                                 observed_at=NOW, plan=plan)

    def kept():
        found = repository.one_file_plan(library_id=None, album_key="rel-cedar")
        return found["format"], found["approved"]

    mtime = 1_700_000_000_123_456_789
    assert decide("approved", ("pending",), {"split_format": "mp3", "approved_starts": [0, 15000, 30000],
                                             "file_size_bytes": 1234, "file_mtime_ns": mtime}) == 1
    assert kept() == ("mp3", {"approved_starts": [0, 15000, 30000], "file_size_bytes": 1234, "file_mtime_ns": mtime})
    assert decide(None, ("approved",)) == 1
    assert kept() == (None, None), "unapproved: its plan went with it"
    assert decide("approved", ("pending",), {"split_format": "flac", "approved_starts": None,
                                             "file_size_bytes": 99, "file_mtime_ns": 5}) == 1
    assert kept() == ("flac", {"approved_starts": None, "file_size_bytes": 99, "file_mtime_ns": 5})

    # What 0467 refuses: another format, starts not from 0, starts without their file, half a file.
    for change in ("split_format = 'wav'", "approved_starts = array[5, 150]",
                   "approved_starts = array[0, 150], file_size_bytes = null, file_mtime_ns = null",
                   "file_mtime_ns = null"):
        with isolatedPostgres._connect(setup_url) as connection, pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(f"update library.local_album_musicbrainz_correction_decisions set {change}"
                               " where album_key = 'rel-cedar' and field = 'split'")


def test_an_approval_cleared_for_a_changed_file_is_left_alone_by_the_next_write_to_files(monkeypatch):
    _setup_url, repository, _library_id = _one_file_album(monkeypatch, name="Amber Cedar.iso.wv")
    repository.refresh(observed_at=NOW)
    split = {"album_key": "rel-cedar", "field": "split", "disc_number": 0, "track_number": 0,
             "current_value": "Amber Cedar.iso.wv", "proposed_value": "3"}
    assert repository.decide(decision="approved", from_states=("pending",), rows=[split], actor_account_id=None,
                             observed_at=NOW, plan={"split_format": "flac", "approved_starts": None,
                                                    "file_size_bytes": 99, "file_mtime_ns": 5}) == 1
    assert [album["album_key"] for album in repository.write_albums(after=None, limit=5)] == ["rel-cedar"]
    # The writer's answer to a file changed before or during its step (musicbrainz_corrections_writer_asgi).
    assert repository.decide(decision=None, from_states=("approved",), rows=[split], actor_account_id=None,
                             observed_at=NOW) == 1
    assert repository.write_albums(after=None, limit=5) == [], "the next Write to files leaves it alone"
    assert repository.one_file_plan(library_id=None, album_key="rel-cedar")["approved"] is None


def test_a_flac_in_one_file_gets_its_cue_sheet_applied_by_itself(monkeypatch):
    _setup_url, repository, _library_id = _one_file_album(monkeypatch, name=FLAC)
    repository.refresh(observed_at=NOW)
    assert _one_file_rows(repository) == [("one_file_cue", "cue", FLAC, "3", "auto", "applied")]


def test_the_sheet_migration_marks_each_album_with_a_one_file_row_once_and_nothing_without_one(monkeypatch):
    """0485: albums stored with a one-file row are marked for the keyed refresh, once however often it runs, and a
    library with no such row gets no mark. It changes no stored row."""
    from pathlib import Path

    migration = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
                 / "0485_mark_albums_in_one_file_for_their_cue_sheet.sql").read_text(encoding="utf-8")
    setup_url, repository, _library_id = _one_file_album(monkeypatch)
    marks = ("select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
             " join library.local_albums albums on albums.id = marks.album_id order by 1")
    rows = "select kind, mode from library.local_album_musicbrainz_correction_rows where kind like 'one_file%' order by 1"
    with isolatedPostgres._connect(setup_url) as connection:
        waiting = connection.execute(marks).fetchall()
        connection.execute(migration)
        assert connection.execute(marks).fetchall() == waiting, "no stored one-file row: nothing more is marked"
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        stored = [tuple(row.values()) for row in connection.execute(rows).fetchall()]
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(migration)
        connection.execute(migration)
        assert [row["album_key"] for row in connection.execute(marks).fetchall()] == ["rel-cedar"]
        assert [tuple(row.values()) for row in connection.execute(rows).fetchall()] == stored


def test_without_the_whole_release_signal_the_album_gets_no_one_file_row(monkeypatch):
    _setup_url, repository, _library_id = _one_file_album(monkeypatch, signals=("durations",))
    repository.refresh(observed_at=NOW)
    assert _one_file_rows(repository) == []


def test_approve_all_never_approves_a_split_row_and_it_is_approved_alone(monkeypatch):
    name, kind, field = "Amber Cedar.mp3", "one_file_split", "split"
    _setup_url, repository, _library_id = _one_file_album(monkeypatch, name=name)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)

    service.decide_rows(action="approve", section="review", rows=None, actor_account_id=None)
    # The sheet row never waits for approval; the split row is left to its Split dialog.
    assert dict((row[0], row[-1]) for row in _one_file_rows(repository)) == {
        "one_file_cue": "applied", kind: "pending"}

    split = {"album_key": "rel-cedar", "field": field, "disc_number": 0, "track_number": 0,
             "current_value": name, "proposed_value": "3"}
    title = {"album_key": "rel-cedar", "field": "title", "disc_number": 1, "track_number": 1,
             "current_value": "Song 1", "proposed_value": "Harbor Gate"}
    service.decide_rows(action="approve", section="review", rows=[split, title], actor_account_id=None)
    assert dict((row[0], row[-1]) for row in _one_file_rows(repository))[kind] == "pending", \
        "a selection of several rows never approves it"
    # Album details read an approved row "applied" (the queue's own listing reads it "approved").
    assert service.decide_rows(action="approve", section="review", rows=[split], actor_account_id=None) == 1
    assert dict((row[0], row[-1]) for row in _one_file_rows(repository))[kind] == "applied"
    service.decide_rows(action="unapprove", section="review", rows=None, actor_account_id=None)
    assert dict((row[0], row[-1]) for row in _one_file_rows(repository))[kind] == "applied", \
        "nor does Approve all's unapprove clear it"


def test_a_written_cue_sheet_reads_written_marks_its_album_and_undo_returns_it_to_one_file(monkeypatch):
    setup_url, repository, library_id = _one_file_album(monkeypatch, name=FLAC)
    repository.refresh(observed_at=NOW)
    content = b"\xef\xbb\xbfFILE \"Amber Cedar.flac\" WAVE\r\n"
    tracks = [{"disc_number": 1, "track_number": n, "title": title, "artist": "", "length_ms": 200_000}
              for n, (title, _artist) in enumerate(TRACKS, start=1)]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(
            "insert into library.musicbrainz_written_cue_sheets (library_id, album_key, cue_path, audio_path, content,"
            " content_sha256, tracks, written_at) values (%s, 'rel-cedar', %s, %s, %s, %s, %s, now())",
            (library_id, "/fixture-library/Amberline/Amber Cedar/Amber Cedar.cue",
             f"/fixture-library/Amberline/Amber Cedar/{FLAC}", content, hashlib.sha256(content).hexdigest(),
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
            " values (%s, 'rel-cedar', 'cue', 0, 0, %s, '3', 'undone', %s)", (library_id, FLAC, NOW))
    repository.refresh(observed_at=NOW)
    rows = dict((row[0], row[-1]) for row in _one_file_rows(repository))
    assert rows == {"one_file_cue": "undone"}, "undone, never written again"


def test_the_row_undone_and_its_log_history_entry_commit_in_one_statement(monkeypatch):
    from music_app.services import musicbrainz_history as history
    from music_app.services.log_history_postgres import append_params
    from music_app.services.musicbrainz_one_file_steps import _UNDONE_CUE_SQL

    setup_url, _repository, library_id = _one_file_album(monkeypatch, name=FLAC)
    logged = append_params(history.entry("cue_sheet_write_undo", album={"album_title": "Amber Cedar",
                                                                        "artist_name": "Amberline"},
                                         files=["/fixture-library/Amberline/Amber Cedar/Amber Cedar.cue"],
                                         message=f"{FLAC} → one file"),
                           scope=history.scope(library_id=library_id, account_id=None))
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(_UNDONE_CUE_SQL, {"library_id": library_id, "album_key": "rel-cedar", "field": "cue",
                                             "cue_path": "/fixture-library/Amberline/Amber Cedar/Amber Cedar.cue",
                                             "part": 0, "current": FLAC, "proposed": "3", "actor": None,
                                             "undo_ref": "cue_sheet:1", **logged})
        decision = connection.execute(
            "select decision from library.local_album_musicbrainz_correction_decisions"
            " where library_id = %s and album_key = 'rel-cedar' and field = 'cue'", (library_id,)).fetchone()
        event = connection.execute("select payload from ops.log_history_events where library_id = %s"
                                   " and event_id = %s", (library_id, logged["log_event_id"])).fetchone()
    assert decision["decision"] == "undone"
    assert (event["payload"]["action"], event["payload"]["file_names"]) == (
        "MusicBrainz CUE sheet removed", ["Amber Cedar.cue"])


def _album_ids(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        root_id = connection.execute("select id from library.library_roots where root_path = '/fixture-library'"
                                     ).fetchone()["id"]
        album_id = connection.execute("select id from library.local_albums where album_key = 'rel-cedar'"
                                      ).fetchone()["id"]
    return root_id, album_id


def test_release_lengths_that_do_not_fit_the_file_get_no_cue_sheet_row(monkeypatch):
    # Three tracks of 300 s: the third would start at the file's end (600 s).
    _setup_url, repository, _library_id = _one_file_album(monkeypatch, name=FLAC, length=300_000)
    repository.refresh(observed_at=NOW)
    assert _one_file_rows(repository) == []


def test_a_sheet_the_scan_indexed_beside_the_file_waits_as_its_replacement(monkeypatch):
    setup_url, repository, library_id = _one_file_album(monkeypatch, name=FLAC)
    root_id, _album_id = _album_ids(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.cue_programs (library_id, library_root_id, source_kind, source_identity,"
            " source_bytes, revision_sha256, is_valid, is_active, source_status)"
            " values (%s, %s, 'external', 'Amberline/Amber Cedar/Amber Cedar.cue', %s, %s, false, false, 'invalid')",
            (library_id, root_id, b"FILE \"Other.wav\" WAVE", "b" * 64))
    repository.refresh(observed_at=NOW)
    assert _one_file_rows(repository) == [("one_file_cue", "cue_replace", FLAC, "3", "auto", "applied")]


def test_a_sheet_found_when_writing_waits_as_its_replacement_without_a_failure_reason(monkeypatch):
    setup_url, repository, library_id = _one_file_album(monkeypatch, name=FLAC)
    _root_id, album_id = _album_ids(setup_url)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.musicbrainz_file_steps (library_id, album_key, kind, moves, state, reason)"
            " values (%s, 'rel-cedar', 'cue', '[]', 'failed', %s)", (library_id, CUE_EXISTS))
    repository.refresh(album_ids=[album_id], observed_at=NOW)
    rows = [row for row in repository.album_rows(album_key="rel-cedar") if row["kind"] == "one_file_cue"]
    assert [(row["field"], row["mode"], row["state"], row.get("reason")) for row in rows] == [
        ("cue_replace", "auto", "applied", None)]


def test_a_replaced_sheet_reads_written_as_its_replacement(monkeypatch):
    setup_url, repository, library_id = _one_file_album(monkeypatch, name=FLAC)
    repository.refresh(observed_at=NOW)
    content = b"FILE \"Amber Cedar.flac\" WAVE\r\n"
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.musicbrainz_written_cue_sheets (library_id, album_key, cue_path, audio_path, content,"
            " content_sha256, previous_content, tracks, written_at) values (%s, 'rel-cedar', %s, %s, %s, %s, %s, '[]',"
            " now())",
            (library_id, "/fixture-library/Amberline/Amber Cedar/Amber Cedar.cue",
             f"/fixture-library/Amberline/Amber Cedar/{FLAC}", content, hashlib.sha256(content).hexdigest(),
             b"FILE \"Other.wav\" WAVE"))
    repository.refresh(observed_at=NOW)
    assert [(row[1], row[-1]) for row in _one_file_rows(repository) if row[0] == "one_file_cue"] == [
        ("cue_replace", "written")]



def test_an_undone_replacement_stays_undone_though_the_sheet_put_back_is_not_indexed(monkeypatch):
    setup_url, repository, library_id = _one_file_album(monkeypatch, name=FLAC)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_decisions (library_id, album_key, field,"
            " disc_number, track_number, current_value, proposed_value, decision, decided_at)"
            " values (%s, 'rel-cedar', 'cue_replace', 0, 0, %s, '3', 'undone', %s)", (library_id, FLAC, NOW))
    repository.refresh(observed_at=NOW)
    assert [(row[1], row[-1]) for row in _one_file_rows(repository) if row[0] == "one_file_cue"] == [
        ("cue_replace", "undone")]


def test_a_replacement_records_its_inactive_copy_and_both_undos_read_exactly_that_name(monkeypatch):
    from music_app.services import musicbrainz_history_undo, musicbrainz_one_file_steps as steps

    setup_url, _repository, library_id = _one_file_album(monkeypatch, name=FLAC)
    folder = "/fixture-library/Amberline/Amber Cedar"
    content, previous = b"\xef\xbb\xbfFILE \"Amber Cedar.flac\" WAVE\r\n", b"FILE \"Other.wav\" WAVE\r\n"
    with isolatedPostgres._connect(setup_url) as connection:
        written = connection.execute(steps._RECORD_CUE_SQL, {"root_id": None, "root_path": None, 
            "library_id": library_id, "album_key": "rel-cedar", "part": 0, "cue_path": f"{folder}/Amber Cedar.cue",
            "audio_path": f"{folder}/{FLAC}", "content": content, "sha256": hashlib.sha256(content).hexdigest(),
            "previous": previous, "inactive_path": f"{folder}/Amber Cedar.cue.2.inactive",
            "tracks": json.dumps([])}).fetchone()
        active = connection.execute(steps._ACTIVE_WRITTEN_CUE_SQL, {"album_key": "rel-cedar", "part": 0,
                                                                     "file": None}).fetchone()
        # As Log History's load() reads it: by the entry's ids and its undo_ref.
        logged = connection.execute(musicbrainz_history_undo._CUE_SHEET_SQL, {
            "ids": [written["id"]], "undo_ref": f"cue_sheet:{written['id']}"}).fetchone()
    assert active["inactive_path"] == logged["inactive_path"] == f"{folder}/Amber Cedar.cue.2.inactive"
    assert bytes(active["previous"]) == previous
    with isolatedPostgres._connect(setup_url) as connection, pytest.raises(Exception, match="inactive_path"):
        connection.execute("update library.musicbrainz_written_cue_sheets set inactive_path = '' where id = %s",
                           (written["id"],))


def test_a_waiting_cue_sheet_row_is_read_for_the_writer_alone_and_never_once_undone(monkeypatch):
    setup_url, repository, library_id = _one_file_album(monkeypatch, name=FLAC)
    repository.refresh(observed_at=NOW)
    assert [row["field"] for row in repository.album_write(album_key="rel-cedar", picked=True)["rows"]] == ["cue"]
    # Write to files leaves a waiting row alone.
    assert repository.album_write(album_key="rel-cedar")["rows"] == []
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_decisions (library_id, album_key, field,"
            " disc_number, track_number, current_value, proposed_value, decision, decided_at)"
            " values (%s, 'rel-cedar', 'cue', 0, 0, %s, '3', 'undone', %s)", (library_id, FLAC, NOW))
    repository.refresh(observed_at=NOW)
    assert repository.album_write(album_key="rel-cedar", picked=True)["rows"] == []


def test_the_catch_up_pages_the_sheet_rows_by_key_and_keeps_how_far_it_got(monkeypatch):
    setup_url, repository, _library_id = _one_file_album(monkeypatch, name=FLAC)
    repository.refresh(observed_at=NOW)
    assert repository.one_file_sheet_albums(after="", limit=20) == ["rel-cedar"]
    assert repository.one_file_sheet_albums(after="rel-cedar", limit=20) == []
    assert repository.sheet_catch_up() is None
    repository.save_sheet_catch_up(after="rel-cedar", observed_at=NOW)
    assert repository.sheet_catch_up() == "rel-cedar"
    repository.save_sheet_catch_up(after=None, observed_at=NOW)
    assert repository.sheet_catch_up() is None
    with isolatedPostgres._connect(setup_url) as connection:
        row = connection.execute("select after_album_key, finished_at from ops.musicbrainz_one_file_sheet_catch_up"
                                 ).fetchone()
    assert row["after_album_key"] is None and row["finished_at"] == NOW
    # The page is an index range of the rows' kind index, not a walk of every row.
    with isolatedPostgres._connect(setup_url) as connection:
        from music_app.services.musicbrainz_corrections_postgres import _SHEET_ALBUMS_SQL

        connection.execute("set enable_seqscan = off")
        plan = "\n".join(str(next(iter(row.values()))) for row in connection.execute(
            "explain " + _SHEET_ALBUMS_SQL, {"after": "", "limit": 20}).fetchall())
    assert "local_album_musicbrainz_correction_rows_kind_idx" in plan


def test_a_refresh_hands_its_albums_with_a_cue_sheet_row_to_the_writer(monkeypatch):
    from music_app.services import one_file_sheet_requests

    setup_url, repository, _library_id = _one_file_album(monkeypatch, name=FLAC)
    handed: list[list[str]] = []
    one_file_sheet_requests.listen(handed.append)
    try:
        repository.refresh(observed_at=NOW)  # The marked albums, a batch at a time.
        _root_id, album_id = _album_ids(setup_url)
        repository.refresh(album_ids=[album_id], observed_at=NOW)  # A decision's own albums.
    finally:
        one_file_sheet_requests.listen(None)
    assert [keys for keys in handed if keys] == [["rel-cedar"], ["rel-cedar"]]


def test_corrections_written_into_a_sheet_record_its_inactive_copy_for_undo(monkeypatch):
    from psycopg.types.json import Jsonb

    from music_app.services import cue_corrections, musicbrainz_history_undo

    setup_url, _repository, library_id = _one_file_album(monkeypatch, name=FLAC)
    cue_path = "/fixture-library/Amberline/Amber Cedar/Amber Cedar.cue"
    with isolatedPostgres._connect(setup_url) as connection:
        written = connection.execute(cue_corrections._RECORD_SHEET_WRITE_SQL, (
            library_id, "rel-cedar", cue_path, b"old sheet", b"corrected sheet", f"{cue_path}.inactive", [],
            Jsonb({}))).fetchone()
        # As Log History's load() reads it: by the entry's ids and its undo_ref.
        read = connection.execute(musicbrainz_history_undo._CUE_TAGS_SQL, {
            "ids": [written["id"]], "undo_ref": f"cue_tags:{written['id']}"}).fetchone()
    assert (read["inactive_path"], bytes(read["previous"])) == (f"{cue_path}.inactive", b"old sheet")
    with isolatedPostgres._connect(setup_url) as connection, pytest.raises(Exception, match="inactive_path"):
        connection.execute("update library.musicbrainz_cue_sheet_writes set inactive_path = '' where id = %s",
                           (written["id"],))


def test_a_sheet_counts_as_the_apps_own_only_while_it_holds_the_apps_last_write(monkeypatch):
    from psycopg.types.json import Jsonb

    from music_app.services import cue_corrections, musicbrainz_history_undo, musicbrainz_one_file_steps as steps

    setup_url, _repository, library_id = _one_file_album(monkeypatch, name=FLAC)
    folder = "/fixture-library/Amberline/Amber Cedar"
    cue_path, other = f"{folder}/Amber Cedar.cue", f"{folder}/Amber Cedar (Disc 2).cue"

    def written_by_app(connection, content, path=cue_path):
        return connection.execute(cue_corrections._WRITTEN_BY_APP_SQL, {
            "library_id": library_id, "album_key": "rel-cedar", "cue_path": path, "content": content}).fetchone()[
            "written"]

    with isolatedPostgres._connect(setup_url) as connection:
        assert written_by_app(connection, b"the user's own sheet") is False
        connection.execute(steps._RECORD_CUE_SQL, {"root_id": None, "root_path": None, 
            "library_id": library_id, "album_key": "rel-cedar", "part": 0, "cue_path": cue_path,
            "audio_path": f"{folder}/{FLAC}",
            "content": b"app sheet", "sha256": hashlib.sha256(b"app sheet").hexdigest(), "previous": None,
            "inactive_path": None, "tracks": json.dumps([])})
        # The one-file album's own sheet, as the app wrote it; not once edited, nor under another name.
        assert written_by_app(connection, b"app sheet") is True
        assert written_by_app(connection, b"edited by hand") is False
        assert written_by_app(connection, b"app sheet", other) is False
        # Its latest correction counts while not undone; an earlier one no longer does. A write recorded before
        # 0474 has no copy, and its Undo reads none.
        record = cue_corrections._RECORD_SHEET_WRITE_SQL
        first = connection.execute(record, (library_id, "rel-cedar", cue_path, b"app sheet", b"corrected once", None,
                                            [], Jsonb({}))).fetchone()["id"]
        latest = connection.execute(record, (library_id, "rel-cedar", cue_path, b"corrected once", b"corrected twice",
                                             None, [], Jsonb({}))).fetchone()["id"]
        assert written_by_app(connection, b"corrected twice") is True
        assert written_by_app(connection, b"corrected once") is False
        connection.execute("update library.musicbrainz_cue_sheet_writes set undone_at = now() where id = %s",
                           (latest,))
        assert written_by_app(connection, b"corrected twice") is False
        read = connection.execute(musicbrainz_history_undo._CUE_TAGS_SQL, {
            "ids": [first], "undo_ref": f"cue_tags:{first}"}).fetchone()
    assert read["inactive_path"] is None and bytes(read["previous"]) == b"app sheet"


def test_live_a_sheet_the_app_writes_for_an_image_on_a_disc_keeps_its_tracks_on_that_disc(
        watcher_repair_inventory, monkeypatch):
    """The sheet write_cue creates is indexed as a scan indexes it (reconcile_external_cue): each track on the disc
    of the image it plays."""
    from pathlib import Path

    from music_app.services import scan_cache_persistence
    from music_app.services.cue_external_writer import create_external_cue, reconcile_external_cue
    from music_app.services.musicbrainz_one_file import cue_path_for, render_release_cue
    from tests.py.test_cue_image_disc_postgres import _cue_tracks

    fixture = watcher_repair_inventory
    image = fixture.entry("Harbor Ensemble/Tide Hours/Tide Hours (CD2).flac", album="Tide Hours", artist="Harbor Ensemble")
    image.update(disc_number=2, duration_seconds=120)
    fixture.seed(image)
    sheet = Path(cue_path_for(image["path"]))
    create_external_cue(sheet, render_release_cue(
        audio_name=Path(image["path"]).name, album_title="Tide Hours", album_artist="Harbor Ensemble",
        tracks=[{"disc_number": 2, "track_number": number, "title": title, "artist": "", "length_ms": 60_000}
                for number, title in enumerate(["Gull", "Heron"], start=1)], starts=[0, 4500]))
    monkeypatch.setattr(scan_cache_persistence, "select_scan_cache_adapter", lambda _config: fixture.adapter)
    reconcile_external_cue(fixture.config, root_path=Path(fixture.roots[0]["path"]), root_id=fixture.roots[0]["id"],
                           source_path=sheet, media_durations={image["path"]: 120.0})
    assert [(row["disc_number"], row["track_number"], row["title"]) for row in _cue_tracks(fixture)] == [
        (2, 1, "Gull"), (2, 2, "Heron")]


def test_an_album_of_several_long_files_gets_a_row_a_plan_and_a_sheet_record_per_file(monkeypatch):
    """Two MP3s of 1412 s and 611 s, each a run of a 7-song release (5 songs of 281 s, 2 of 304.5 s): a split row
    per file under its part, each file's plan its own run, and each file's written sheet kept under its part."""
    from music_app.services import musicbrainz_one_file_steps as steps

    setup_url, repository, _ids = _corrections(monkeypatch)
    folder = "/fixture-library/Amberline/Amber Cedar"
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_musicbrainz_releases where album_key = 'rel-cedar'")
        library_id = connection.execute("select library_id from library.local_albums where album_key = 'rel-cedar'"
                                        ).fetchone()["library_id"]
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, '/fixture-library', 'main_library', true) returning id", (library_id,)).fetchone()["id"]
        ids = {}
        for key, name, seconds in (("rel-cedar-1", "Side A.mp3", 1412), ("rel-cedar-2", "Side B.mp3", 611)):
            ids[name] = connection.execute(
                "update library.local_tracks set duration_seconds = %s where track_key = %s returning id",
                (seconds, key)).fetchone()["id"]
            connection.execute("insert into library.local_track_files (track_id, library_root_id, private_path)"
                               " values (%s, %s, %s)", (ids[name], root_id, f"{folder}/{name}"))
        songs = [(f"Lantern Suite {n}", "Amberline") for n in range(1, 6)] + \
                [(f"Ferry Song {n}", "Amberline") for n in range(1, 3)]
        media = [_medium(1, *songs)]
        for index, track in enumerate(media[0]["tracks"]):
            track["length"] = 281_000 if index < 5 else 304_500
        _store_release(connection, WHOLE, "Amber Cedar", _credit("Amberline"), media)
        _decide(connection, "rel-cedar", release=WHOLE, signals=("durations", "release_in_several_files"))
        connection.execute(
            "update library.local_album_musicbrainz_releases set file_runs = %s where album_key = 'rel-cedar'",
            (json.dumps([{"local_track_id": ids["Side A.mp3"], "release_disc": 1, "release_position": 1, "count": 5},
                         {"local_track_id": ids["Side B.mp3"], "release_disc": 1, "release_position": 6,
                          "count": 2}]),))
    repository.refresh(observed_at=NOW)

    rows = sorted((row["track_number"], row["kind"], row["current_value"], row["proposed_value"])
                  for row in repository.album_rows(album_key="rel-cedar") if row["kind"].startswith("one_file"))
    assert rows == [(1, "one_file_cue", "Side A.mp3", "5"), (1, "one_file_split", "Side A.mp3", "5"),
                    (2, "one_file_cue", "Side B.mp3", "2"), (2, "one_file_split", "Side B.mp3", "2")]
    plan = repository.one_file_plan(library_id=None, album_key="rel-cedar", part=2)
    assert (plan["path"], plan["part"], [track["title"] for track in plan["tracks"]]) == (
        f"{folder}/Side B.mp3", 2, ["Ferry Song 1", "Ferry Song 2"])
    assert repository.one_file_plan(library_id=None, album_key="rel-cedar", part=3) is None
    # The album's songs for any reader: each file's run in the release's order, starts added up from its lengths.
    heard = repository.album_songs(library_id=None, album_key="rel-cedar")
    assert [(song["part"], song["path"].rsplit("/", 1)[1], song["title"], song["start"]) for song in heard] == [
        *((1, "Side A.mp3", f"Lantern Suite {n}", (n - 1) * 21_075) for n in range(1, 6)),
        (2, "Side B.mp3", "Ferry Song 1", 0), (2, "Side B.mp3", "Ferry Song 2", round(304_500 * 75 / 1000))]
    assert all(song["best_guess"] for song in heard), "nothing approved, written or measured yet"
    with isolatedPostgres._connect(setup_url) as connection:
        for part, name in ((1, "Side A"), (2, "Side B")):
            content = f'FILE "{name}.mp3" MP3\r\n'.encode()
            connection.execute(steps._RECORD_CUE_SQL, {"root_id": None, "root_path": None, 
                "library_id": library_id, "album_key": "rel-cedar", "part": part, "cue_path": f"{folder}/{name}.cue",
                "audio_path": f"{folder}/{name}.mp3", "content": content, "sha256": hashlib.sha256(content).hexdigest(),
                "previous": None, "inactive_path": None, "tracks": json.dumps([])})
        second = connection.execute(steps._ACTIVE_WRITTEN_CUE_SQL, {"album_key": "rel-cedar", "part": 2,
                                                                     "file": "Side B.mp3"}).fetchone()
        assert (second["part"], second["cue_path"]) == (2, f"{folder}/Side B.cue")
        connection.execute(steps._FORGET_CUE_SQL, {"library_id": library_id, "album_key": "rel-cedar",
                                                   "cue_path": f"{folder}/Side A.cue"})
        # A later match lists Side B first: its sheet, written as part 2, is the sheet of part 1 now, and Side A
        # (part 2) has none.
        connection.execute(
            "update library.local_album_musicbrainz_releases set file_runs = %s where album_key = 'rel-cedar'",
            (json.dumps([{"local_track_id": ids["Side B.mp3"], "release_disc": 1, "release_position": 6, "count": 2},
                         {"local_track_id": ids["Side A.mp3"], "release_disc": 1, "release_position": 1,
                          "count": 5}]),))
    repository.refresh(observed_at=NOW)
    assert repository.one_file_plan(library_id=None, album_key="rel-cedar", part=1)["written"]["cue_path"] == \
        f"{folder}/Side B.cue"
    assert repository.one_file_plan(library_id=None, album_key="rel-cedar", part=2)["written"] is None
    rows = sorted((row["track_number"], row["kind"], row["current_value"], row["state"])
                  for row in repository.album_rows(album_key="rel-cedar") if row["kind"].startswith("one_file"))
    assert rows == [(1, "one_file_cue", "Side B.mp3", "written"), (1, "one_file_split", "Side B.mp3", "pending"),
                    (2, "one_file_cue", "Side A.mp3", "applied"), (2, "one_file_split", "Side A.mp3", "pending")]


def test_two_files_of_one_album_with_the_same_name_show_and_undo_by_their_folder(monkeypatch):
    """CD1/Image.flac and CD2/Image.flac, two songs each: their rows show their folder, and each file's sheet is read
    by the name its row shows, never the other's."""
    from music_app.services import musicbrainz_one_file_steps as steps

    setup_url, repository, _ids = _corrections(monkeypatch)
    folder = "/fixture-library/Amberline/Amber Cedar"
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_musicbrainz_releases where album_key = 'rel-cedar'")
        library_id = connection.execute("select library_id from library.local_albums where album_key = 'rel-cedar'"
                                        ).fetchone()["library_id"]
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, '/fixture-library', 'main_library', true) returning id", (library_id,)).fetchone()["id"]
        ids = {}
        for key, disc in (("rel-cedar-1", "CD1"), ("rel-cedar-2", "CD2")):
            ids[disc] = connection.execute(
                "update library.local_tracks set duration_seconds = 600 where track_key = %s returning id",
                (key,)).fetchone()["id"]
            connection.execute("insert into library.local_track_files (track_id, library_root_id, private_path)"
                               " values (%s, %s, %s)", (ids[disc], root_id, f"{folder}/{disc}/Image.flac"))
        media = [_medium(1, *[(f"Lantern Suite {n}", "Amberline") for n in range(1, 5)])]
        for track in media[0]["tracks"]:
            track["length"] = 281_000
        _store_release(connection, WHOLE, "Amber Cedar", _credit("Amberline"), media)
        _decide(connection, "rel-cedar", release=WHOLE, signals=("durations", "release_in_several_files"))
        connection.execute(
            "update library.local_album_musicbrainz_releases set file_runs = %s where album_key = 'rel-cedar'",
            (json.dumps([{"local_track_id": ids["CD1"], "release_disc": 1, "release_position": 1, "count": 2},
                         {"local_track_id": ids["CD2"], "release_disc": 1, "release_position": 3, "count": 2}]),))
    repository.refresh(observed_at=NOW)

    rows = [(row["track_number"], row["current_value"], row["proposed_value"])
            for row in repository.album_rows(album_key="rel-cedar") if row["kind"].startswith("one_file")]
    assert rows == [(1, "CD1/Image.flac", "2"), (2, "CD2/Image.flac", "2")]
    with isolatedPostgres._connect(setup_url) as connection:
        for part, disc in ((1, "CD1"), (2, "CD2")):
            content = b'FILE "Image.flac" WAVE\r\n'
            connection.execute(steps._RECORD_CUE_SQL, {"root_id": None, "root_path": None, 
                "library_id": library_id, "album_key": "rel-cedar", "part": part,
                "cue_path": f"{folder}/{disc}/Image.cue", "audio_path": f"{folder}/{disc}/Image.flac",
                "content": content, "sha256": hashlib.sha256(content).hexdigest(), "previous": None,
                "inactive_path": None, "tracks": json.dumps([])})
        # Asked for by the name its row shows, at either place: always that file's sheet, shown the same way.
        for part in (1, 2):
            sheet = connection.execute(steps._ACTIVE_WRITTEN_CUE_SQL, {"album_key": "rel-cedar", "part": part,
                                                                        "file": "CD2/Image.flac"}).fetchone()
            assert (sheet["cue_path"], sheet["shown"]) == (f"{folder}/CD2/Image.cue", "CD2/Image.flac")
    plans = [repository.one_file_plan(library_id=None, album_key="rel-cedar", part=part) for part in (1, 2)]
    assert [plan["written"]["cue_path"] for plan in plans] == [f"{folder}/CD1/Image.cue", f"{folder}/CD2/Image.cue"]


def test_live_a_split_reads_its_songs_tracks_its_waiting_parts_and_notes_a_steps_reason_once(
        watcher_repair_inventory, monkeypatch):
    """On real Postgres: the sheet write_cue creates, indexed as a scan indexes it, gives each song its track at its
    start (what a split cuts at); a handed-off part reads as waiting until it is released; and an open step's reason
    is noted once."""
    from pathlib import Path

    from music_app.services import library_file_changes, scan_cache_persistence
    from music_app.services.cue_external_writer import (
        create_external_cue, discover_external_cue, reconcile_external_cue)
    from music_app.services.musicbrainz_file_steps import finish_step, note_step, record_step
    from music_app.services.musicbrainz_one_file import cue_path_for, render_release_cue
    from music_app.services.musicbrainz_one_file_steps import _HANDOFF_STATE_SQL, OneFileSteps

    fixture = watcher_repair_inventory
    image = fixture.entry("Harbor Ensemble/Tide Hours/Tide Hours.mp3", album="Tide Hours", artist="Harbor Ensemble")
    image.update(duration_seconds=120)
    fixture.seed(image)
    tracks = [{"disc_number": 1, "track_number": number, "title": title, "artist": "", "length_ms": 60_000}
              for number, title in enumerate(["Gull", "Heron"], start=1)]
    sheet = Path(cue_path_for(image["path"]))
    create_external_cue(sheet, render_release_cue(audio_name=Path(image["path"]).name, album_title="Tide Hours",
                                                  album_artist="Harbor Ensemble", tracks=tracks, starts=[0, 4500]))
    monkeypatch.setattr(scan_cache_persistence, "select_scan_cache_adapter", lambda _config: fixture.adapter)
    sheet_read = {"root_path": Path(fixture.roots[0]["path"]), "root_id": fixture.roots[0]["id"],
                  "source_path": sheet, "media_durations": {image["path"]: 120.0}}
    # The inventory fixture's library plays FLAC only; this album is an MP3, so its sheet is read by a library that
    # plays MP3 too (a sheet naming a format the library does not play is refused).
    config = {**fixture.config, "SUPPORTED_EXTENSIONS": {".flac", ".mp3"}}
    # The sheet as a scan reads it, said in full when it is not one clean sheet: the indexing below refuses it then.
    read = discover_external_cue(config, checked=False, **sheet_read)
    assert [candidate.program.problems for candidate in read.candidates] == [()], (
        f"{len(read.candidates)} sheet(s) read; their audio {[candidate.media_paths for candidate in read.candidates]}"
        f" against the length given for {image['path']}; in the folder {sorted(p.name for p in sheet.parent.iterdir())}")
    reconcile_external_cue(config, **sheet_read)
    steps = OneFileSteps(config, connect=lambda _url: isolatedPostgres._connect(fixture.runtime_url))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        library_id = connection.execute("select id from library.libraries order by id limit 1").fetchone()["id"]

    segments = steps._segments(library_id, image["path"])
    assert [segment["start_frame"] for segment in segments] == [0, 4500]
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        titles = [connection.execute("select title from library.local_tracks where id = %s",
                                     (segment["track_id"],)).fetchone()["title"] for segment in segments]
    assert titles == ["Gull", "Heron"]
    plan = {"library_id": library_id, "path": image["path"], "tracks": tracks}
    assert steps.sheet_needed(plan) is None
    assert steps.sheet_needed({**plan, "tracks": [*tracks, {**tracks[0], "track_number": 3}]}) == "replace"

    part = str(Path(image["path"]).with_name("01 - Gull.mp3"))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        step = record_step(connection, library_id=library_id, album_key="tide", kind="split", moves=[], request_id=None)
        library_file_changes.hand_off(connection, library_id, step, None,
                                      [(segments[0]["track_id"], part, 0.0, image["path"])])
        def state():
            row = connection.execute(_HANDOFF_STATE_SQL, {"library_id": library_id, "step_id": step}).fetchone()
            return row["waiting"], row["published"]

        assert state() == (True, False)
        # An open step's reason is noted once: the same reason again answers nothing, a new one is noted.
        assert note_step(connection, step, "tries again") is True
        assert note_step(connection, step, "tries again") is False
        assert note_step(connection, step, "another reason") is True
        # Released unpublished: neither waiting nor published, so recovery moves nothing for it.
        library_file_changes.release_step(connection, library_id, step)
        assert state() == (False, False)
        # Published: the apply hands off its original's path.
        connection.execute(library_file_changes._ORIGINALS_SQL, {
            "library_id": library_id, "step_id": step, "album_id": None, "gone": [image["path"]]})
        assert state() == (False, True)
        finish_step(connection, step, "done")
        assert note_step(connection, step, "after it was done") is False
