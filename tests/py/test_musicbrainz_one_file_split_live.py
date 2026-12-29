"""Live: an album held in one file split into its songs on real Postgres, from real audio.

The file is three tones made by FFmpeg with a short silence between them, indexed by the production scan, measured
by the levels lane, matched to a three-track release and approved as the Split dialog approves it. One Write to files
then writes its CUE sheet first (indexed and published as a step of its own), cuts it at that sheet's songs and
publishes the parts in one file change; the original goes to the root's trash folder (the Recycle Bin is forced off,
so no test file reaches a real one).
"""
from __future__ import annotations

import asyncio
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from config import Config
from music_app.services.ffmpeg_runtime import hidden_subprocess_creation_flags, resolve_ffmpeg_executable
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _finish_live_startup, watcher_repair_inventory  # noqa: F401
from tests.py.test_lossless_formats_live import _scan_and_publish
from tests.py.test_musicbrainz_corrections_postgres import _credit, _decide, _medium, _store_release

ARTIST, ALBUM = "Marlow Kite", "Tidewater Hours"
SONGS = ["Harbor Gate", "Low Tide Signal", "Copper Morning"]
RELEASE = "00000000-0000-4000-8000-0000000000e1"
# Each song: 3 s of its tone, then 0.6 s of silence (the gap the levels lane finds).
TONE_SECONDS, SONG_SECONDS = 3.0, 3.6
SAMPLE_RATE = 44100
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def split_inventory(watcher_repair_inventory, monkeypatch):
    from music_app.services import gallery_membership_catch_up
    from tests.py.live_route_scans import settle_background_writes

    fixture = watcher_repair_inventory
    fixture.config.update({
        "SUPPORTED_EXTENSIONS": set(Config.SUPPORTED_EXTENSIONS), "ALBUM_HAVEN_MB_FILE_WRITES_ENABLED": True,
        "hmac": {"secret": "live-split-playback-key-for-tests-only", "key_version": 1}})
    # Every original is in use here: it stays in its folder, and no Recycle Bin is asked.
    monkeypatch.setattr("music_app.services.replaced_files_postgres.move_to_bin",
                        lambda _config, _file: ("not_moved", "in_use"))
    yield SimpleNamespace(**vars(fixture), folder=Path(fixture.roots[0]["path"]) / ARTIST / ALBUM)
    # What a step queued for the Gallery ends here, never in a later test.
    settle_background_writes()
    gallery_membership_catch_up.wait_for_background_work()


def _ffmpeg(*arguments: str) -> bytes:
    ffmpeg = resolve_ffmpeg_executable()
    assert ffmpeg, "the live split needs ffmpeg"
    return subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *arguments], check=True,
                          capture_output=True, timeout=120, creationflags=hidden_subprocess_creation_flags()).stdout


def _write_album_file(folder: Path, extension: str, encoder: str, album: str = ALBUM) -> tuple[Path, bytes]:
    """The whole album in one file (each song its own tone, then silence), and its decoded sound. A disc image
    (".iso.wv") wraps its WavPack stream as an ISO image does."""
    from tests.py.lossless_formats_testing import wrap_in_iso_image

    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (f"{album}{extension}" if extension != ".iso.wv" else "stream.wv")
    tone = (f"0.5*lt(mod(t\\,{SONG_SECONDS})\\,{TONE_SECONDS})"
            f"*sin(2*PI*(440+220*floor(t/{SONG_SECONDS}))*t)")
    _ffmpeg("-f", "lavfi", "-i",
            f"aevalsrc={tone}|{tone}:s={SAMPLE_RATE}:d={SONG_SECONDS * len(SONGS)}",
            # Whole-number samples, as a disc has: the tones are made as floating-point ones, which WavPack would keep.
            "-c:a", encoder, *(("-sample_fmt", "s16p") if encoder == "wavpack" else ()), "-metadata", f"artist={ARTIST}", "-metadata", f"album_artist={ARTIST}",
            "-metadata", f"album={album}", "-metadata", f"title={album}", "-metadata", "date=2011", str(path))
    sound = _pcm(path)
    if extension == ".iso.wv":
        image = wrap_in_iso_image(path, folder / f"{album}{extension}")
        path.unlink()
        path = image
    return path, sound


def _pcm(path: Path) -> bytes:
    return _ffmpeg("-i", str(path), "-f", "s16le", "-ac", "2", "-ar", str(SAMPLE_RATE), "-")


def _seconds(path: Path) -> float:
    return len(_pcm(path)) / (SAMPLE_RATE * 4)


def _connect(fixture):
    return isolatedPostgres._connect(fixture.setup_url)


def _album(fixture) -> dict:
    with _connect(fixture) as connection:
        return connection.execute(
            "select id, album_key, library_id from library.local_albums where title = %s", (ALBUM,)).fetchone()


def _tracks(fixture, album_id: int) -> list[dict]:
    """The album's live tracks in order, with the file each plays (its own, or for a song of a sheet the sheet's
    audio) and, for a song of a sheet, its start. A track whose every file is gone is none; one with no file row at
    all is listed, as the matcher counts it."""
    with _connect(fixture) as connection:
        return [dict(row) for row in connection.execute(
            """
            select tracks.id, tracks.title, coalesce(files.private_path, sources.private_path) as file,
                   segments.start_frame
            from library.local_tracks tracks
            left join library.local_track_files files on files.track_id = tracks.id
             and files.scan_cache_stale is false
            left join library.cue_track_segments segments on segments.track_id = tracks.id
            left join library.cue_media_sources sources on sources.id = segments.media_source_id
            where tracks.album_id = %s
              and (files.id is not null or segments.track_id is not null
                   or not exists (select 1 from library.local_track_files gone where gone.track_id = tracks.id))
            order by coalesce(tracks.track_number, 0), tracks.id
            """, (album_id,)).fetchall()]


def _listener(fixture, library_id: int) -> int:
    with _connect(fixture) as connection:
        return connection.execute(
            """
            insert into app.accounts (display_name, account_kind, username_display, username_normalized,
                                      contact_email, contact_email_normalized)
            values ('Split Listener', 'managed_user', 'split-listener', 'split-listener',
                    'split-listener@example.test', 'split-listener@example.test') returning id
            """).fetchone()["id"]


def _rate_love_and_play(fixture, account_id: int, library_id: int, tracks: list[dict]) -> None:
    """A listener rates, loves and plays the sheet's songs before the file is cut."""
    with _connect(fixture) as connection:
        for rating, track in enumerate(tracks, start=3):
            key = connection.execute("select track_key from library.local_tracks where id = %s",
                                     (track["id"],)).fetchone()["track_key"]
            connection.execute(
                "insert into app.track_preferences (account_id, library_id, track_id, track_key, rating, love_tier)"
                " values (%s, %s, %s, %s, %s, 'loved')", (account_id, library_id, track["id"], key, rating))
            connection.execute(
                "insert into integration.listen_history (library_id, account_id, track_id, track_key, played_at)"
                " values (%s, %s, %s, %s, %s)", (library_id, account_id, track["id"], key, NOW))


def _kept(fixture, account_id: int) -> list[tuple]:
    with _connect(fixture) as connection:
        return [tuple(row.values()) for row in connection.execute(
            """
            select tracks.id, preferences.rating, preferences.love_tier,
                   (select count(*) from integration.listen_history listens
                    where listens.track_id = tracks.id and listens.account_id = %(account)s) as listens
            from library.local_tracks tracks
            join app.track_preferences preferences on preferences.track_id = tracks.id
             and preferences.account_id = %(account)s
            order by tracks.id
            """, {"account": account_id}).fetchall()]


def _measure(fixture, album_id: int) -> None:
    """The levels lane measures the album's one file, as after the matcher queued it."""
    from music_app.services.one_file_levels_jobs import (OneFileLevelsJobs, OneFileLevelsProcessor,
                                                         queue_one_file_levels)
    from music_app.services.one_file_gaps import measure_levels
    from music_app.services.one_file_levels_postgres import PostgresOneFileLevels

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert queue_one_file_levels(connection, album_ids=[album_id], now=NOW) == 1
    processor = OneFileLevelsProcessor(jobs=OneFileLevelsJobs(fixture.config),
                                       store=PostgresOneFileLevels(fixture.config),
                                       ffmpeg_executable=resolve_ffmpeg_executable())
    processor._measure = measure_levels
    assert processor.process_next(worker_id="live-split")["processed"] is not False


def _match_and_approve(fixture, album: dict, split_format: str | None) -> None:
    """The album matched to its three-song release in one file, and its split approved by the Split dialog."""
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
    from music_app.services.one_file_levels_postgres import file_identity

    with _connect(fixture) as connection:
        media = [_medium(1, *[(song, ARTIST) for song in SONGS])]
        for track in media[0]["tracks"]:
            track["length"] = int(SONG_SECONDS * 1000)
        _store_release(connection, RELEASE, ALBUM, _credit(ARTIST), media)
        _decide(connection, album["album_key"], release=RELEASE, signals=("durations", "whole_release_in_one_file"))
    _measure(fixture, int(album["id"]))
    repository = MusicBrainzCorrectionsPostgresRepository(fixture.config)
    repository.refresh(album_ids=[int(album["id"])], observed_at=NOW)
    [row] = [row for row in repository.album_rows(album_key=album["album_key"]) if row["kind"] == "one_file_split"]
    assert (row["state"], row["proposed_value"]) == ("pending", "3")
    source = fixture.folder / row["current_value"]
    identity = file_identity(source)
    assert repository.decide(
        decision="approved", from_states=("pending",), actor_account_id=None, observed_at=NOW,
        rows=[{name: row[name] for name in ("field", "disc_number", "track_number", "current_value",
                                            "proposed_value")} | {"album_key": album["album_key"]}],
        plan={"split_format": split_format, "approved_starts": None,
              "file_size_bytes": identity["file_size_bytes"], "file_mtime_ns": identity["modified_at_ns"]}) == 1


def _write_to_files(fixture, album_key: str, account_id: int, monkeypatch, before_cut=None) -> int | None:
    """One Write to files of the album, as the writer's task runs it; ``before_cut`` runs between the album's sheet
    and its split."""
    from music_app.routes.musicbrainz_corrections_writer_asgi import MusicBrainzCorrectionsWriter
    from music_app.services import musicbrainz_one_file_steps

    if before_cut is not None:
        real_split = musicbrainz_one_file_steps.OneFileSteps.split

        def split(steps, plan):
            before_cut()
            return real_split(steps, plan)

        monkeypatch.setattr(musicbrainz_one_file_steps.OneFileSteps, "split", split)
    writer = MusicBrainzCorrectionsWriter(SimpleNamespace(state=SimpleNamespace(
        config=fixture.config, library_state={"scan_in_progress": False})))
    return asyncio.run(writer._write_album(album_key, None, account_id))


def _history(fixture, library_id: int) -> list[tuple]:
    with _connect(fixture) as connection:
        return [(row["payload"].get("event_type"), row["payload"].get("action"), row["payload"].get("message"))
                for row in connection.execute(
                    "select payload from ops.log_history_events where library_id = %s order by revision",
                    (library_id,)).fetchall()]


def _replaced(fixture) -> list[dict]:
    with _connect(fixture) as connection:
        return [dict(row) for row in connection.execute(
            "select library_id, step_id, path, kind, state, reason, size_bytes from library.replaced_files"
            " order by step_id").fetchall()]


@pytest.mark.parametrize("extension,encoder,split_format,made", [
    (".mp3", "libmp3lame", None, ".mp3"),
    (".iso.wv", "wavpack", "flac", ".flac"),
    (".iso.wv", "wavpack", "mp3", ".mp3"),
])
def test_live_an_album_in_one_file_is_split_at_its_sheets_songs_and_keeps_its_tracks(
        split_inventory, monkeypatch, extension, encoder, split_format, made):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = split_inventory
    source, original_pcm = _write_album_file(fixture.folder, extension, encoder)
    original = source.read_bytes()
    _scan_and_publish(fixture, monkeypatch)
    album = _album(fixture)
    _match_and_approve(fixture, album, split_format)
    library_id = int(album["library_id"])
    account_id = _listener(fixture, library_id)
    sheet_songs: list[dict] = []

    def rated_between():
        # The sheet is written, indexed and published before any cut: its songs are tracks a listener can rate.
        sheet_songs.extend(track for track in _tracks(fixture, int(_album(fixture)["id"]))
                           if track["start_frame"] is not None)
        assert [track["title"] for track in sheet_songs] == SONGS
        assert {track["file"] for track in sheet_songs} == {str(source)}
        _rate_love_and_play(fixture, account_id, library_id, sheet_songs)

    assert _write_to_files(fixture, album["album_key"], account_id, monkeypatch, before_cut=rated_between) == 1

    # The songs keep their tracks (ids, ratings, loves, listens), each now playing a file of its own.
    split_album = _album(fixture)
    tracks = _tracks(fixture, int(split_album["id"]))
    parts = [fixture.folder / f"{number:02} - {song}{made}" for number, song in enumerate(SONGS, start=1)]
    assert [(track["id"], track["title"], track["file"], track["start_frame"]) for track in tracks] == [
        (song["id"], song["title"], str(part), None) for song, part in zip(sheet_songs, parts)]
    assert _kept(fixture, account_id) == [(song["id"], rating, "loved", 1)
                                          for rating, song in enumerate(sheet_songs, start=3)]

    # The parts play the original's sound: sample for sample when lossless, its length otherwise.
    starts = [int(song["start_frame"]) * SAMPLE_RATE // 75 * 4 for song in sheet_songs] + [len(original_pcm)]
    if made == ".flac":
        assert [_pcm(part) for part in parts] == [original_pcm[start:end] for start, end in zip(starts, starts[1:])]
    else:
        lengths = [(end - start) / (SAMPLE_RATE * 4) for start, end in zip(starts, starts[1:])]
        assert [_seconds(part) for part in parts] == pytest.approx(lengths, abs=0.08)

    # The original, in use, stays in its folder untouched; the app's own sheet for it is out.
    assert source.read_bytes() == original
    [stored] = _replaced(fixture)
    assert (stored["path"], stored["kind"], stored["state"], stored["reason"], stored["size_bytes"]) == (
        str(source), "split", "not_moved", "in_use", len(original))
    assert sorted(path.name for path in fixture.folder.iterdir()) == sorted([source.name, *(p.name for p in parts)])
    # A full scan reads the folder and leaves the original out.
    _scan_and_publish(fixture, monkeypatch)
    assert [track["file"] for track in _tracks(fixture, int(_album(fixture)["id"]))] == [str(part) for part in parts]

    # Album details and search show the new files in the same step, with no scan after it.
    browse = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    details = browse.build_album_detail_payload(split_album["album_key"])
    assert [track["path"] for track in details["tracks"]] == [str(part) for part in parts]
    found = str(browse.build_search_payload(query_params={"q": ALBUM, "surface": "albums"}))
    assert ALBUM in found and str(source) not in found

    # Log History: the sheet first, then the split, with their texts.
    events = [entry for entry in _history(fixture, library_id) if entry[0] in ("cue_sheet_write", "file_split")]
    assert [entry[0] for entry in events] == ["cue_sheet_write", "file_split"]
    assert f"{source.name} → 3 files" in str(events[1][2])

    # A second Write to files finds nothing left to do.
    assert _write_to_files(fixture, split_album["album_key"], account_id, monkeypatch) == 0
    assert _tracks(fixture, int(split_album["id"])) == tracks


def test_live_an_albums_sheet_applies_by_itself_its_split_waits_and_survives_the_sheet_and_its_undo(
        split_inventory, monkeypatch):
    from music_app.routes.musicbrainz_corrections_writer_asgi import MusicBrainzCorrectionsWriter
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
    from music_app.services.musicbrainz_one_file_steps import OneFileSteps

    fixture = split_inventory
    source, _pcm_bytes = _write_album_file(fixture.folder, ".mp3", "libmp3lame")
    _scan_and_publish(fixture, monkeypatch)
    album = _album(fixture)
    key, library_id = album["album_key"], int(album["library_id"])
    repository = MusicBrainzCorrectionsPostgresRepository(fixture.config)
    writer = MusicBrainzCorrectionsWriter(SimpleNamespace(state=SimpleNamespace(
        config=fixture.config, library_state={"scan_in_progress": False})))
    with _connect(fixture) as connection:
        media = [_medium(1, *[(song, ARTIST) for song in SONGS])]
        for track in media[0]["tracks"]:
            track["length"] = int(SONG_SECONDS * 1000)
        _store_release(connection, RELEASE, ALBUM, _credit(ARTIST), media)
        _decide(connection, key, release=RELEASE, signals=("durations", "whole_release_in_one_file"))
    _measure(fixture, int(album["id"]))

    def one_file_rows():
        repository.refresh(album_ids=[int(_album(fixture)["id"])], observed_at=NOW)
        return {row["kind"]: row for row in repository.album_rows(album_key=key)
                if row["kind"] in ("one_file_cue", "one_file_split")}

    def identity(row):
        return tuple(row[name] for name in ("field", "disc_number", "track_number", "current_value", "proposed_value"))

    def sheet_songs():
        return [track["title"] for track in _tracks(fixture, int(_album(fixture)["id"]))
                if track["start_frame"] is not None]

    # Matched: the sheet applies by itself (it never waits for approval); the split waits.
    rows = one_file_rows()
    assert {kind: row["state"] for kind, row in rows.items()} == {"one_file_cue": "applied", "one_file_split": "pending"}
    split_key = identity(rows["one_file_split"])

    # The writer's sheet pass writes it on its own: the album shows its songs while the split still waits.
    asyncio.run(writer._write_sheet(key))
    assert sheet_songs() == SONGS and source.exists()
    rows = one_file_rows()
    assert {kind: row["state"] for kind, row in rows.items()} == {"one_file_cue": "written", "one_file_split": "pending"}
    assert identity(rows["one_file_split"]) == split_key, "the album of several songs keeps its split row"

    # Approved now, it stays approved through the next refresh, until its files are cut.
    _match_and_approve_split(fixture, repository, key, rows["one_file_split"])
    assert one_file_rows()["one_file_split"]["state"] == "approved"

    # The sheet undone: one song again, the split row still approved with its own key, and no sheet written again
    # by itself.
    assert OneFileSteps(fixture.config).undo_cue(album_key=key, actor_account_id=None, part=0, file=None) is None
    assert sheet_songs() == []
    rows = one_file_rows()
    assert "one_file_cue" not in rows or rows["one_file_cue"]["state"] == "undone"
    assert (identity(rows["one_file_split"]), rows["one_file_split"]["state"]) == (split_key, "approved")
    assert writer._sheet_rows(key) == []

    # Its Write to files still writes a sheet first, then cuts at its songs: one sheet entry, one split entry.
    before = len(_history(fixture, library_id))
    assert _write_to_files(fixture, _album(fixture)["album_key"], _listener(fixture, library_id), monkeypatch) == 1
    parts = [str(fixture.folder / f"{number:02} - {song}.mp3") for number, song in enumerate(SONGS, start=1)]
    assert [track["file"] for track in _tracks(fixture, int(_album(fixture)["id"]))] == parts
    # The original, in use, waits in its folder for the Recycle Bin; it is no song of the album.
    assert [(row["path"], row["kind"], row["state"]) for row in _replaced(fixture)] == [(str(source), "split", "not_moved")]
    assert [entry[0] for entry in _history(fixture, library_id)[before:]
            if entry[0] in ("cue_sheet_write", "file_split")] == ["cue_sheet_write", "file_split"]


def test_live_an_undone_sheet_takes_its_songs_from_the_album_and_can_be_written_again(split_inventory, monkeypatch):
    """The app's own sheet goes with Undo and so do its songs; the whole file is the album's song again. A song the user
    rated keeps its row for the next sheet. A sheet the user made for another album is left as it is."""
    from music_app.routes.musicbrainz_corrections_writer_asgi import MusicBrainzCorrectionsWriter
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
    from music_app.services.musicbrainz_one_file_steps import OneFileSteps

    fixture = split_inventory
    _write_album_file(fixture.folder, ".mp3", "libmp3lame")
    own_album, own_songs = "Lantern Ferry", ["Rope Walk", "Tin Weather"]
    own_folder = fixture.folder.parent / own_album
    _write_album_file(own_folder, ".mp3", "libmp3lame", own_album)
    own_sheet = own_folder / f"{own_album}.cue"
    own_sheet.write_text(f'PERFORMER "{ARTIST}"\nTITLE "{own_album}"\nFILE "{own_album}.mp3" MP3\n' + "".join(
        f'  TRACK {number:02d} AUDIO\n    TITLE "{song}"\n    INDEX 01 00:{start:02d}:00\n'
        for number, (song, start) in enumerate(zip(own_songs, (0, 5)), start=1)), encoding="utf-8")
    own_bytes = own_sheet.read_bytes()
    _scan_and_publish(fixture, monkeypatch)
    album = _album(fixture)
    key, library_id = album["album_key"], int(album["library_id"])
    browse = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)

    def page(album_key):
        return [track["title"] for track in browse.build_album_detail_payload(album_key)["tracks"]]

    def own():
        with _connect(fixture) as connection:
            own_key = connection.execute("select album_key from library.local_albums where title = %s",
                                         (own_album,)).fetchone()["album_key"]
            programs = [tuple(row.values()) for row in connection.execute(
                "select id, is_active, is_valid, source_status from library.cue_programs"
                " where source_identity like %s order by id", (f"%{own_album}.cue",)).fetchall()]
        return page(own_key), programs, own_sheet.read_bytes()

    own_before = own()
    assert own_before[0] == own_songs and own_before[1] and own_before[2] == own_bytes
    assert page(key) == [ALBUM]

    repository = MusicBrainzCorrectionsPostgresRepository(fixture.config)
    writer = MusicBrainzCorrectionsWriter(SimpleNamespace(state=SimpleNamespace(
        config=fixture.config, library_state={"scan_in_progress": False})))
    with _connect(fixture) as connection:
        media = [_medium(1, *[(song, ARTIST) for song in SONGS])]
        for track in media[0]["tracks"]:
            track["length"] = int(SONG_SECONDS * 1000)
        _store_release(connection, RELEASE, ALBUM, _credit(ARTIST), media)
        _decide(connection, key, release=RELEASE, signals=("durations", "whole_release_in_one_file"))
    _measure(fixture, int(album["id"]))
    repository.refresh(album_ids=[int(album["id"])], observed_at=NOW)
    asyncio.run(writer._write_sheet(key))
    assert page(key) == SONGS
    sheet_tracks = [track for track in _tracks(fixture, int(album["id"])) if track["start_frame"] is not None]
    listener = _listener(fixture, library_id)
    _rate_love_and_play(fixture, listener, library_id, sheet_tracks[:1])
    kept = _kept(fixture, listener)

    assert OneFileSteps(fixture.config).undo_cue(album_key=key, actor_account_id=None, part=0, file=None) is None
    assert page(key) == [ALBUM], "the whole file is the album's one song again"
    with _connect(fixture) as connection:
        left = [row["id"] for row in connection.execute(
            "select id from library.local_tracks where id = any(%s)",
            ([track["id"] for track in sheet_tracks],)).fetchall()]
        waiting = connection.execute("select count(*) as albums from library.local_relation_dirty_albums"
                                     " where library_id = %s", (library_id,)).fetchone()["albums"]
    assert left == [sheet_tracks[0]["id"]], "only the rated song keeps its row"
    assert _kept(fixture, listener) == kept
    assert waiting == 0, "the album is published with the Undo"
    assert own() == own_before

    # Asked for again: the sheet is written again, and the rated song is the same song.
    with _connect(fixture) as connection:
        connection.execute("delete from library.local_album_musicbrainz_correction_decisions where album_key = %s", (key,))
    repository.refresh(album_ids=[int(album["id"])], observed_at=NOW)
    writer._sheet_tried.clear()  # The writer does not repeat a try by itself.
    asyncio.run(writer._write_sheet(key))
    assert page(key) == SONGS
    again = [track for track in _tracks(fixture, int(album["id"])) if track["start_frame"] is not None]
    assert [track["title"] for track in again] == SONGS and again[0]["id"] == sheet_tracks[0]["id"]
    assert _kept(fixture, listener) == kept
    assert own() == own_before


def _match_and_approve_split(fixture, repository, album_key: str, row) -> None:
    from music_app.services.one_file_levels_postgres import file_identity

    identity = file_identity(fixture.folder / row["current_value"])
    assert repository.decide(
        decision="approved", from_states=("pending",), actor_account_id=None, observed_at=NOW,
        rows=[{name: row[name] for name in ("field", "disc_number", "track_number", "current_value",
                                            "proposed_value")} | {"album_key": album_key}],
        plan={"split_format": None, "approved_starts": None, "file_size_bytes": identity["file_size_bytes"],
              "file_mtime_ns": identity["modified_at_ns"]}) == 1


def _gallery_songs(fixture, library_id: int, album_key: str) -> set[int]:
    """How many songs each of the Gallery's cards of the album shows."""
    with _connect(fixture) as connection:
        return {row["songs"] for row in connection.execute(
            "select distinct (payload ->> 'track_count')::integer as songs from library.gallery_membership_entries"
            " where library_id = %s and album_key = %s", (library_id, album_key)).fetchall()}


def _scan_the_gallery_has_not_taken_in(fixture, title: str) -> None:
    """A full scan that read another album's file with a new ``title``, published to the relations: the Gallery is
    behind it."""
    from music_app.services.relation_projection_postgres import ensure_relation_projection_ready

    entries, _last_scan, _relations, _built_at, error = fixture.adapter.load_snapshot("lossless-formats")
    assert error is None
    [other] = [path for path, entry in entries.items() if entry["album"] == "Lantern Ferry"]
    entries[other] = {**entries[other], "title": title, "mtime": float(entries[other]["mtime"]) + 5}
    fixture.adapter.save_snapshot(entries, "lossless-formats", 2.0,
                                  observed_library_root_ids={root["id"] for root in fixture.roots})
    assert ensure_relation_projection_ready(fixture.config).get("ready")


def test_live_a_sheet_and_its_undo_reach_a_gallery_that_was_behind_a_scan(split_inventory, monkeypatch):
    """A step publishes its album in its own transaction, but a Gallery behind the last scan cannot take one album's
    change. What the step queues after its commit is the only thing that runs here, so only it brings the album there."""
    from music_app.services import gallery_membership_catch_up, gallery_projection_postgres
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
    from music_app.services.musicbrainz_one_file_steps import OneFileSteps
    from tests.py.live_route_scans import settle_background_writes

    fixture = split_inventory
    _write_album_file(fixture.folder, ".mp3", "libmp3lame")
    _write_album_file(fixture.folder.parent / "Lantern Ferry", ".mp3", "libmp3lame", "Lantern Ferry")
    _scan_and_publish(fixture, monkeypatch)
    album = _album(fixture)
    key, library_id = album["album_key"], int(album["library_id"])
    with _connect(fixture) as connection:
        media = [_medium(1, *[(song, ARTIST) for song in SONGS])]
        for track in media[0]["tracks"]:
            track["length"] = int(SONG_SECONDS * 1000)
        _store_release(connection, RELEASE, ALBUM, _credit(ARTIST), media)
        _decide(connection, key, release=RELEASE, signals=("durations", "whole_release_in_one_file"))
    _measure(fixture, int(album["id"]))
    repository = MusicBrainzCorrectionsPostgresRepository(fixture.config)
    repository.refresh(album_ids=[int(album["id"])], observed_at=NOW)
    settle_background_writes()
    gallery_membership_catch_up.wait_for_background_work()

    def write():
        plan = repository.one_file_plan(library_id=library_id, album_key=key, part=0)
        return OneFileSteps(fixture.config).write_cue(plan)

    def undo():
        return OneFileSteps(fixture.config).undo_cue(album_key=key, actor_account_id=None, part=0, file=None)

    for step, title, before, after in ((write, "Rope Walk", 1, len(SONGS)), (undo, "Tin Weather", len(SONGS), 1)):
        _scan_the_gallery_has_not_taken_in(fixture, title)
        queued = []
        with monkeypatch.context() as held:
            held.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", queued.append)
            assert step() is None
        assert _gallery_songs(fixture, library_id, key) == {before}, "the Gallery is behind the scan"
        assert queued == [fixture.config], "queued once"
        gallery_projection_postgres.queue_journaled_relation_drain(queued.pop())
        settle_background_writes()
        gallery_membership_catch_up.wait_for_background_work()
        assert _gallery_songs(fixture, library_id, key) == {after}
