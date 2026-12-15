"""Seek tables: the server's one index of an encoded stream, which every client looks up."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable
from music_app.services.mp3_stream_map import read_mp3_start_window, read_mp3_stream_map
from music_app.services.playback_encoded import read_flac_layout
from music_app.services.playback_seek_table import (
    FLAC_HEADER_BYTES,
    MP3_PREROLL_FRAMES,
    SeekTable,
    lookup,
    mp3_seek_table,
    read_flac_seek_table,
    scanned_mp3_seek_table,
    whole_through,
)


FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "playback-seek-table-v1.json"
NOISE = "anoisesrc=color=pink:amplitude=0.3:duration={seconds}:sample_rate={rate}:seed=7"


@pytest.fixture(scope="module")
def ffmpeg() -> str:
    executable = resolve_ffmpeg_executable() or shutil.which("ffmpeg")
    assert executable, "seek table tests generate audio with ffmpeg"
    return executable


def _generate(ffmpeg: str, path: Path, seconds: int, *encoding: str) -> Path:
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", NOISE.format(seconds=seconds, rate=44_100),
         *encoding, str(path)],
        check=True,
    )
    return path


def test_a_local_mp3_seek_is_the_servers_own_window(ffmpeg, tmp_path):
    source = _generate(ffmpeg, tmp_path / "a.mp3", 20, "-ac", "2", "-c:a", "libmp3lame", "-b:a", "192k")
    stream_map = read_mp3_stream_map(source)
    window = stream_map.window(0)
    table = mp3_seek_table(stream_map, window)
    assert table.preroll_frames == MP3_PREROLL_FRAMES * stream_map.samples_per_frame
    received = window.end_byte - window.start_byte
    for target in (0, 1, 4_000, 123_456, window.total_frames // 2, window.total_frames - 1):
        expected = stream_map.window(target)
        local = lookup(table, initial_skip=window.skip_frames, initial_total=window.total_frames,
                       stream_start=0, target=target, received_bytes=received, ended=True)
        # Every frame is in a short track's table, so the window is exactly the server's.
        assert local.byte_offset == expected.start_byte - window.start_byte
        assert local.skip_frames == expected.skip_frames
        assert local.total_frames == expected.total_frames


def _mp3_variants(ffmpeg: str, folder: Path) -> list[Path]:
    """CBR (an Info frame), VBR (a Xing frame), and each with the trailers a tagger appends."""
    cbr = _generate(ffmpeg, folder / "cbr.mp3", 30, "-ac", "2", "-c:a", "libmp3lame", "-b:a", "320k")
    vbr = _generate(ffmpeg, folder / "vbr.mp3", 30, "-ac", "2", "-c:a", "libmp3lame", "-q:a", "0")
    id3v1 = folder / "id3v1.mp3"
    id3v1.write_bytes(vbr.read_bytes() + b"TAG" + b"\0" * 125)
    ape = folder / "ape.mp3"
    footer = b"APETAGEX" + (2000).to_bytes(4, "little") + (32).to_bytes(4, "little") + b"\0" * 16
    ape.write_bytes(cbr.read_bytes() + footer)
    return [cbr, vbr, id3v1, ape]


def test_an_open_from_the_head_sends_exactly_the_full_maps_window(ffmpeg, tmp_path):
    for path in _mp3_variants(ffmpeg, tmp_path):
        stream_map = read_mp3_stream_map(path)
        data = path.read_bytes()
        early = MP3_PREROLL_FRAMES * stream_map.samples_per_frame - stream_map.first_sample
        for start_frame in (0, 1, 1_000, early):
            start = read_mp3_start_window(path, start_frame)
            window = stream_map.window(start_frame)
            assert (start.sample_rate, start.window, start.stream_map) == (stream_map.sample_rate, window, None), (
                path.name, start_frame)
            # The bytes the head read already holds are the window's own first bytes.
            assert len(start.first_bytes) > 16_384
            assert start.first_bytes == data[window.start_byte:window.start_byte + len(start.first_bytes)]
        # A later start sends from a later frame, which only the frames' map knows.
        assert read_mp3_start_window(path, early + stream_map.samples_per_frame) is None


def test_an_open_from_the_head_reads_its_head_and_tail_once_each(ffmpeg, tmp_path, monkeypatch):
    from music_app.services import mp3_stream_map as maps

    path = _generate(ffmpeg, tmp_path / "long.mp3", 600, "-ac", "2", "-c:a", "libmp3lame", "-b:a", "320k")
    read = []
    original_open = Path.open

    class Counted:
        def __init__(self, source):
            self._source = source

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._source.close()

        def read(self, *args):
            data = self._source.read(*args)
            read.append(len(data))
            return data

        def __getattr__(self, name):
            return getattr(self._source, name)

    def no_scan(_path):
        raise AssertionError("an open from the head never scans every frame")

    maps.forget_stream_maps()
    monkeypatch.setattr(Path, "open", lambda self, *args, **kwargs: Counted(original_open(self, *args, **kwargs)))
    monkeypatch.setattr(maps, "read_mp3_stream_map", no_scan)
    start = maps.mp3_stream_start(path)
    maps.forget_stream_maps()

    assert path.stat().st_size > 20_000_000
    assert start is not None and start.stream_map is None and start.sample_rate == 44_100
    # Two reads (each blocking call waits its turn for the GIL under load): 64 KiB, and the end.
    assert len(read) == 2 and sum(read) <= 64 * 1024 + 136, read


def test_a_head_that_cannot_prove_the_window_leaves_the_open_to_the_frame_map(ffmpeg, tmp_path):
    cbr, vbr, *_ = _mp3_variants(ffmpeg, tmp_path)
    truncated = tmp_path / "truncated.mp3"
    truncated.write_bytes(vbr.read_bytes()[:-5_000])
    joined = tmp_path / "joined.mp3"
    joined.write_bytes(cbr.read_bytes() + vbr.read_bytes())
    no_header = _generate(ffmpeg, tmp_path / "plain.mp3", 5, "-ac", "2", "-c:a", "libmp3lame", "-b:a", "128k",
                          "-write_xing", "0")
    for path in (truncated, joined, no_header):
        assert read_mp3_start_window(path) is None, path.name
    assert read_mp3_start_window(tmp_path / "missing.mp3") is None


def test_a_stream_opened_from_its_head_gets_the_seek_table_of_its_frames(ffmpeg, tmp_path):
    from music_app.services import mp3_stream_map as maps

    path = _generate(ffmpeg, tmp_path / "a.mp3", 20, "-ac", "2", "-c:a", "libmp3lame", "-b:a", "192k")
    maps.forget_stream_maps()
    start = maps.mp3_stream_start(path)
    try:
        assert start.stream_map is None
        table = scanned_mp3_seek_table(path, 0, start.window)
        stream_map = read_mp3_stream_map(path)
        assert table == mp3_seek_table(stream_map, stream_map.window(0))
        # Once mapped, an open reads the map and its table comes with it.
        again = maps.mp3_stream_start(path)
        assert again.stream_map is not None and again.window == start.window
        # A map that disagrees with the window already sent gives no table.
        assert scanned_mp3_seek_table(path, 0, replace(start.window, end_byte=start.window.end_byte - 1)) is None
    finally:
        maps.forget_stream_maps()


def test_a_long_tracks_table_stays_small_and_only_adds_preroll(ffmpeg, tmp_path):
    source = _generate(ffmpeg, tmp_path / "long.mp3", 120, "-ac", "1", "-c:a", "libmp3lame", "-b:a", "32k")
    stream_map = read_mp3_stream_map(source)
    window = stream_map.window(0)
    table = mp3_seek_table(stream_map, window)
    assert len(table.offsets) <= 2049
    target = 3_000_000
    local = lookup(table, initial_skip=window.skip_frames, initial_total=window.total_frames,
                   stream_start=0, target=target, received_bytes=10**9, ended=True)
    server = stream_map.window(target)
    # An earlier frame than the server's, so more preroll, but the kept samples are the same ones.
    assert local.byte_offset <= server.start_byte - window.start_byte
    assert local.skip_frames >= server.skip_frames
    assert (local.skip_frames - server.skip_frames) % stream_map.samples_per_frame == 0
    assert local.total_frames == server.total_frames


def test_a_target_whose_bytes_have_not_arrived_has_no_window(ffmpeg, tmp_path):
    source = _generate(ffmpeg, tmp_path / "a.mp3", 20, "-ac", "2", "-c:a", "libmp3lame", "-b:a", "192k")
    stream_map = read_mp3_stream_map(source)
    window = stream_map.window(0)
    table = mp3_seek_table(stream_map, window)
    arguments = dict(initial_skip=window.skip_frames, initial_total=window.total_frames, stream_start=0)
    assert lookup(table, **arguments, target=800_000, received_bytes=50_000, ended=False) is None
    assert lookup(table, **arguments, target=800_000, received_bytes=10**9, ended=False) is not None
    assert lookup(table, **arguments, target=window.total_frames, received_bytes=10**9, ended=True) is None


def test_flac_entries_start_real_frames_after_the_streams_header(ffmpeg, tmp_path):
    source = _generate(ffmpeg, tmp_path / "a.flac", 20, "-ac", "2", "-c:a", "flac")
    header, first_audio_byte, end_byte, _rate, total = read_flac_layout(source)
    table = read_flac_seek_table(source, first_audio_byte, end_byte)
    data = source.read_bytes()
    assert table.prefix_bytes == FLAC_HEADER_BYTES == len(header)
    assert table.samples[0] == 0 and table.samples[-1] == total
    for offset in table.offsets[:-1]:
        file_offset = offset - FLAC_HEADER_BYTES + first_audio_byte
        assert data[file_offset] == 0xFF and data[file_offset + 1] in (0xF8, 0xF9)
    assert table.samples == tuple(sorted(table.samples))
    local = lookup(table, initial_skip=0, initial_total=total, stream_start=0, target=300_000,
                   received_bytes=10**9, ended=True)
    assert 0 <= local.skip_frames < 8192


def test_the_shared_client_vectors_are_the_reference_lookups_answers():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for section in (fixture, fixture["flac"], fixture["seekStream"]):
        raw = section["table"]
        table = SeekTable(raw["prefixBytes"], raw["prerollFrames"], tuple(raw["offsets"]), tuple(raw["samples"]))
        for case in section["cases"]:
            window = lookup(table, initial_skip=section["initialSkip"], initial_total=section["initialTotal"],
                            stream_start=section["streamStart"], target=case["target"],
                            received_bytes=case["receivedBytes"], ended=case["ended"])
            assert (None if window is None else {
                "prefixBytes": window.prefix_bytes,
                "byteOffset": window.byte_offset,
                "skipFrames": window.skip_frames,
                "totalFrames": window.total_frames,
            }) == case["window"], case


def test_a_stream_open_waits_for_the_scan_already_running_instead_of_reading_the_file_again(tmp_path, monkeypatch):
    import threading
    import time

    from music_app.services import mp3_stream_map as module

    path = tmp_path / "track.mp3"
    path.write_bytes(b"x" * 16)
    reads = []

    def slow_read(_path):
        reads.append(_path)
        time.sleep(0.2)
        return None

    module.forget_stream_maps()
    monkeypatch.setattr(module, "read_mp3_stream_map", slow_read)
    threads = [threading.Thread(target=module.mp3_stream_map, args=(path,)) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    module.forget_stream_maps()

    assert len(reads) == 1
    assert module._scans == {}


def test_the_shared_splice_vectors_are_the_reference_whole_through_answers():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for section in (fixture, fixture["flac"], fixture["seekStream"]):
        raw = section["table"]
        table = SeekTable(raw["prefixBytes"], raw["prerollFrames"], tuple(raw["offsets"]), tuple(raw["samples"]))
        assert section["wholeThroughCases"]
        for case in section["wholeThroughCases"]:
            frame = whole_through(table, initial_skip=section["initialSkip"], initial_total=section["initialTotal"],
                                  stream_start=section["streamStart"], received_bytes=case["receivedBytes"])
            assert frame == case["frame"], case


def test_playback_refs_stream_preparation_contract_reads_only_the_issued_batch(tmp_path, monkeypatch):
    import asyncio

    from music_app.routes import playback_control_asgi
    from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    batch_size = 10

    def run(library_tracks: int) -> OperationCounts:
        folder = tmp_path / f"library-{library_tracks}"
        folder.mkdir()
        tracks = []
        for index in range(library_tracks):
            path = folder / f"{index:05d}.mp3"
            path.write_bytes(b"not an mp3 frame")
            tracks.append(path)
        counts = OperationCounts()

        async def prepare_batch() -> None:
            playback_control_asgi._prepare_streams([*tracks[:batch_size], folder / "cover.flac"])
            await asyncio.gather(*playback_control_asgi._preparing)

        with count_filesystem_and_media(monkeypatch, counts):
            asyncio.run(prepare_batch())
        return counts

    small, production = measure_scale_pair(
        interaction_id="py:routes/playback_control_asgi.py#playback_refs",
        small=20,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 0, "stat_calls": batch_size, "open_calls": batch_size},
        growth=("stat_calls", 0),
    )
    assert small == production


def test_a_claim_naming_its_song_by_path_prepares_only_that_songs_stream(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from music_app.routes import playback_control_asgi
    from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    class References:
        """issue_batch over [library]: each named file is issued a reference and heard by on_media."""

        library: dict[str, Path] = {}

        def __init__(self, _config):
            pass

        def issue_batch(self, _actor, tracks, *, on_media=None):
            issued = []
            for track in tracks:
                on_media(References.library[track["path"]])
                issued.append({"clientKey": track["clientKey"], "playbackRef": "ref", "resumeToken": "resume"})
            return {"tracks": issued, "expiresAt": "later"}

    class Claims:
        def __init__(self, _config):
            pass

        def acquire(self, _actor, **_claim):
            return {"protocol": 1, "claimToken": "claim-token"}

    request = SimpleNamespace(
        state=SimpleNamespace(current_actor=object()),
        app=SimpleNamespace(state=SimpleNamespace(config={}, auth_policy_config={})),
    )
    monkeypatch.setattr(playback_control_asgi, "PlaybackReferenceService", References)
    monkeypatch.setattr(playback_control_asgi, "PostgresPlaybackClaims", Claims)

    def run(library_tracks: int) -> OperationCounts:
        folder = tmp_path / f"library-{library_tracks}"
        folder.mkdir()
        References.library = {}
        for index in range(library_tracks):
            path = folder / f"{index:05d}.mp3"
            path.write_bytes(b"not an mp3 frame")
            References.library[f"song-{index}"] = path
        payload = {"protocol": 1, "state": "playing", "clientId": "client", "clientSurface": "private_web",
                   "track": {"path": f"song-{library_tracks - 1}", "title": "Song"}}

        async def payload_of(_request):
            return payload

        monkeypatch.setattr(playback_control_asgi, "playback_payload", payload_of)
        counts = OperationCounts()

        async def press() -> None:
            response = await playback_control_asgi.acquire_playback(request)
            assert response.status_code == 200
            await asyncio.gather(*playback_control_asgi._preparing)

        with count_filesystem_and_media(monkeypatch, counts):
            asyncio.run(press())
        return counts

    small, production = measure_scale_pair(
        interaction_id="py:routes/playback_control_asgi.py#acquire_playback",
        small=20,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 0, "stat_calls": 1, "open_calls": 1},
        growth=("stat_calls", 0),
    )
    assert small == production
