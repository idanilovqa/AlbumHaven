"""A WAV or AIFF press starts no process (Sandbox1, 2026-12-09).

Owner: "on album haven test album 4th track cannot even start" and "CUE playing always stalls at the end of
the cue track". The test album is one WAV image with a CUE sheet. Each start probed the file with FFmpeg,
then started FFmpeg again to encode it: 3.3 s to the encoder's start and 5.6 s to the first frame, and the
next CUE track's stream was ready only seconds after the boundary. Here the header is read in Python, the
samples from the exact frame, and an encoder started before the press encodes them.
"""

from __future__ import annotations

import asyncio
import multiprocessing
import os
from pathlib import Path
import random
import struct
import subprocess
import time

import pytest

from music_app.services import playback_encoded, playback_pcm_files
from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable
from music_app.services.playback_encoded import open_encoded_stream
from music_app.services.playback_pcm import PcmOpenCommand, SampleRateMismatch
from music_app.services.playback_pcm_files import (
    WarmEncoders,
    flac_encoding,
    pcm_feed,
    read_pcm_file_layout,
)

RATE = 48_000
TRACK_FRAMES = 2 * RATE
TRACKS = 4
# FTC-PLAYER-026's click-to-sound budget is 1000 ms for the whole press; the server's share is far less.
FIRST_AUDIO_BUDGET_SECONDS = 1.0


def _samples(frame_count: int, channels: int, width: int, seed: int = 5) -> bytes:
    return random.Random(seed).randbytes(frame_count * channels * width)


def _write_wav(path: Path, data: bytes, *, channels: int, width: int, rate: int = RATE, tag: int = 1,
               extensible: bool = False, junk: bool = True) -> None:
    block = channels * width
    if extensible:
        fmt = struct.pack("<HHIIHHHHI", 0xFFFE, channels, rate, rate * block, block, width * 8, 22, width * 8, 3)
        fmt += struct.pack("<H", tag) + b"\x00\x00\x00\x00\x10\x00\x80\x00\x00\xaa\x00\x38\x9b\x71"
    else:
        fmt = struct.pack("<HHIIHH", tag, channels, rate, rate * block, block, width * 8)
    chunks = b"fmt " + struct.pack("<I", len(fmt)) + fmt
    if junk:
        chunks += b"LIST" + struct.pack("<I", 5) + b"INFOx\x00"
    chunks += b"data" + struct.pack("<I", len(data)) + data
    path.write_bytes(b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE" + chunks)


def _extended(rate: int) -> bytes:
    exponent = rate.bit_length() - 1
    return struct.pack(">HQ", 16383 + exponent, rate << (63 - exponent))


def _write_aiff(path: Path, data: bytes, *, channels: int, width: int, rate: int = RATE,
                compression: bytes | None = None) -> None:
    frames = len(data) // (channels * width)
    comm = struct.pack(">hIh", channels, frames, width * 8) + _extended(rate)
    if compression is not None:
        comm += compression + b"\x00\x00"
    ssnd = struct.pack(">II", 0, 0) + data
    chunks = (b"COMM" + struct.pack(">I", len(comm)) + comm + b"SSND" + struct.pack(">I", len(ssnd)) + ssnd)
    path.write_bytes(b"FORM" + struct.pack(">I", 4 + len(chunks)) + (b"AIFC" if compression else b"AIFF") + chunks)


def _swap(data: bytes, width: int) -> bytes:
    swapped = bytearray(len(data))
    for index in range(width):
        swapped[index::width] = data[width - 1 - index::width]
    return bytes(swapped)


@pytest.mark.parametrize("kind, channels, width", [
    ("wav", 2, 2), ("wav", 1, 3), ("wav-float", 2, 4), ("wav-extensible", 2, 3),
    ("aiff", 2, 2), ("aiff", 2, 3), ("aifc-sowt", 2, 2), ("aiff", 1, 1),
])
def test_the_header_names_the_samples_and_the_feed_carries_them_as_wav(tmp_path, kind, channels, width):
    data = _samples(1000, channels, width)
    path = tmp_path / ("image.aiff" if kind.startswith("aif") else "image.wav")
    if kind == "wav":
        _write_wav(path, data, channels=channels, width=width)
    elif kind == "wav-float":
        _write_wav(path, data, channels=channels, width=width, tag=3)
    elif kind == "wav-extensible":
        _write_wav(path, data, channels=channels, width=width, extensible=True)
    elif kind == "aifc-sowt":
        _write_aiff(path, data, channels=channels, width=width, compression=b"sowt")
    else:
        _write_aiff(path, data, channels=channels, width=width)

    layout = read_pcm_file_layout(path)

    assert layout is not None
    assert (layout.frame_count, layout.sample_rate, layout.channels, layout.sample_bytes) == (1000, RATE, channels, width)
    fed = b"".join(pcm_feed(path, layout, 100, 1000))
    header, samples = fed[:44], fed[44:]
    assert header[:4] == b"RIFF" and header[36:40] == b"data"
    assert struct.unpack("<I", header[40:44])[0] == 1000 * channels * width
    block = channels * width
    expected = data[100 * block:]
    if kind == "aiff" and width > 1:
        expected = _swap(expected, width)
    elif kind == "aiff":
        expected = bytes((value + 128) % 256 for value in expected)
    silence = b"\x80" if (width == 1) else b"\x00"
    assert samples == expected + silence * (100 * block)


@pytest.mark.parametrize("content", [b"decoder-boundary-fixture", b"RIFF\x00\x00\x00\x00WAVEfmt "])
def test_anything_but_a_readable_wav_or_aiff_header_is_left_to_ffmpeg(tmp_path, content):
    path = tmp_path / "track.wav"
    path.write_bytes(content)
    assert read_pcm_file_layout(path) is None
    assert read_pcm_file_layout(tmp_path / "missing.wav") is None


def _image(tmp_path: Path) -> tuple[Path, bytes]:
    data = _samples(TRACKS * TRACK_FRAMES, 2, 2)
    path = tmp_path / "AlbumHaven-CUE-4-Tone.wav"
    _write_wav(path, data, channels=2, width=2)
    return path, data


def _command(path: Path, start_frame: int, end_frame: int | None, *, rate: int = RATE, stream_id: int = 1):
    return PcmOpenCommand(
        generation=1, stream_id=stream_id, role="current" if stream_id == 1 else "continuity", path=path,
        start_frame=start_frame, sample_rate=rate, provisional_duration_seconds=2.0, end_frame=end_frame,
    )


class _StartPathWork:
    """What one press did before its stream was returned: probes, process starts and whose process it got."""

    def __init__(self, monkeypatch) -> None:
        self.probes = 0
        self.cold_starts = 0
        probe = playback_encoded.read_native_audio
        cold = playback_encoded._start_process

        def counted_probe(*args, **kwargs):
            self.probes += 1
            return probe(*args, **kwargs)

        async def counted_start(*args, **kwargs):
            self.cold_starts += 1
            return await cold(*args, **kwargs)

        monkeypatch.setattr(playback_encoded, "read_native_audio", counted_probe)
        monkeypatch.setattr(playback_encoded, "_start_process", counted_start)


async def _ready_encoder(encoders: WarmEncoders, encoding: tuple[str, ...] = flac_encoding()):
    encoders.warm(encoding)
    process = await encoders._ready[encoding]
    assert process is not None and process.returncode is None
    return process


async def _read_all(stream) -> tuple[bytes, float]:
    started_at = time.perf_counter()
    received = bytearray()
    first_audio_after = None
    while chunk := await stream._read(16 * 1024):
        received += chunk
        if first_audio_after is None and b"\xff\xf8" in received[42:]:
            first_audio_after = time.perf_counter() - started_at
    await stream.finish()
    return bytes(received), first_audio_after


def _decoded(encoded: bytes, output_format: str = "s16le") -> bytes:
    return subprocess.run(
        [resolve_ffmpeg_executable(), "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-f", output_format,
         "pipe:1"],
        input=encoded, capture_output=True, check=True,
    ).stdout


def test_each_cue_track_of_a_wav_image_streams_exact_flac_from_a_warm_encoder(tmp_path, monkeypatch):
    path, data = _image(tmp_path)
    work = _StartPathWork(monkeypatch)

    async def scenario():
        encoders = WarmEncoders()
        try:
            results = []
            for index in range(TRACKS):
                warmed = await _ready_encoder(encoders)
                start = index * TRACK_FRAMES
                pressed_at = time.perf_counter()
                stream = await open_encoded_stream(
                    _command(path, start, start + TRACK_FRAMES, stream_id=index + 1),
                    codecs=frozenset({"flac", "mp3"}), quality="original", encoders=encoders,
                )
                opened_after = time.perf_counter() - pressed_at
                assert stream._process is warmed
                encoded, first_audio_after = await _read_all(stream)
                results.append((stream, encoded, opened_after + first_audio_after))
            return results
        finally:
            await encoders.close()

    results = asyncio.run(scenario())

    assert (work.probes, work.cold_starts) == (0, 0)
    for index, (stream, encoded, first_audio_seconds) in enumerate(results):
        assert (stream.codec, stream.skip_frames, stream.total_frames) == ("flac", 0, TRACK_FRAMES)
        block = 4
        assert _decoded(encoded) == data[index * TRACK_FRAMES * block:(index + 1) * TRACK_FRAMES * block]
        assert first_audio_seconds < FIRST_AUDIO_BUDGET_SECONDS


def test_a_whole_aiff_and_a_seek_in_it_stream_its_exact_samples(tmp_path, monkeypatch):
    data = _samples(RATE, 2, 3)
    path = tmp_path / "album.aiff"
    _write_aiff(path, data, channels=2, width=3)
    work = _StartPathWork(monkeypatch)

    async def scenario():
        encoders = WarmEncoders()
        try:
            await _ready_encoder(encoders)
            whole = await open_encoded_stream(_command(path, 0, None), codecs=frozenset({"flac"}),
                                              quality="original", encoders=encoders)
            whole_bytes, _ = await _read_all(whole)
            await _ready_encoder(encoders)
            seek = await open_encoded_stream(_command(path, 12_345, None), codecs=frozenset({"flac"}),
                                             quality="original", encoders=encoders)
            seek_bytes, _ = await _read_all(seek)
            return whole, whole_bytes, seek, seek_bytes
        finally:
            await encoders.close()

    whole, whole_bytes, seek, seek_bytes = asyncio.run(scenario())

    assert (work.probes, work.cold_starts) == (0, 0)
    assert (whole.total_frames, seek.total_frames) == (RATE, RATE - 12_345)
    # 24-bit big-endian samples decode to the top three bytes of each little-endian 32-bit sample.
    little = _swap(data, 3)
    expected = b"".join(b"\x00" + little[i:i + 3] for i in range(0, len(little), 3))
    assert _decoded(whole_bytes, "s32le") == expected
    assert _decoded(seek_bytes, "s32le") == expected[12_345 * 8:]


def test_a_step_down_streams_mp3_at_the_fallback_rate_and_a_wrong_rate_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "hires.wav"
    _write_wav(path, _samples(96_000, 2, 3), channels=2, width=3, rate=96_000)
    work = _StartPathWork(monkeypatch)

    async def scenario():
        encoders = WarmEncoders()
        try:
            with pytest.raises(SampleRateMismatch) as refused:
                await open_encoded_stream(_command(path, 0, None, rate=96_000), codecs=frozenset({"mp3", "flac"}),
                                          quality="320", encoders=encoders)
            stream = await open_encoded_stream(_command(path, 0, None), codecs=frozenset({"mp3", "flac"}),
                                               quality="320", encoders=encoders)
            encoded, _ = await _read_all(stream)
            return refused.value, stream, encoded
        finally:
            await encoders.close()

    refused, stream, encoded = asyncio.run(scenario())

    assert refused.native_rate == 96_000
    assert (stream.codec, stream.total_frames) == ("mp3", RATE)
    assert stream.skip_frames == playback_encoded._LAME_ENCODER_START_SAMPLES
    assert encoded[:2] in (b"\xff\xfb", b"\xff\xfa") or encoded[:3] == b"ID3"
    assert len(_decoded(encoded)) >= (RATE + stream.skip_frames) * 4
    assert (work.probes, work.cold_starts) == (0, 0)


def _burn(seconds: float) -> None:
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        pass


def test_under_full_cpu_load_a_cue_album_plays_through_with_no_process_start_or_probe_on_any_press(
    tmp_path, monkeypatch,
):
    """Bounded, not only timed: every press (a start, then each next CUE track as its predecessor plays)
    takes an encoder that was already running, probes nothing and reads the image only for its own frames."""
    path, _data = _image(tmp_path)
    work = _StartPathWork(monkeypatch)
    reads: list[int] = []
    real_open = Path.open

    def counted_open(self, *args, **kwargs):
        handle = real_open(self, *args, **kwargs)
        if self == path:
            original_read = handle.read

            def read(size=-1):
                reads.append(size)
                return original_read(size)

            handle.read = read
        return handle

    monkeypatch.setattr(Path, "open", counted_open)

    async def scenario():
        encoders = WarmEncoders()
        try:
            await _ready_encoder(encoders)
            taken = []
            started_before = encoders.started
            for index in range(TRACKS):
                start = index * TRACK_FRAMES
                await encoders._ready[flac_encoding()]
                warmed = encoders._ready[flac_encoding()].result()
                stream = await open_encoded_stream(
                    _command(path, start, start + TRACK_FRAMES, stream_id=index + 1),
                    codecs=frozenset({"flac"}), quality="original", encoders=encoders,
                )
                taken.append(stream._process is warmed)
                await _read_all(stream)
            return taken, encoders.started - started_before
        finally:
            await encoders.close()

    burners = multiprocessing.get_context("spawn").Pool(max(2, os.cpu_count() or 2))
    try:
        burners.map_async(_burn, [30.0] * (os.cpu_count() or 2))
        taken, replacements = asyncio.run(scenario())
    finally:
        burners.terminate()
        burners.join()

    assert taken == [True] * TRACKS
    # One replacement per press, started in the background after the press took its encoder.
    assert replacements == TRACKS
    assert (work.probes, work.cold_starts) == (0, 0)
    # Each track's frames are read once, in feed-sized steps: header reads aside, never the whole image.
    sample_reads = [size for size in reads if size > 64]
    chunk = playback_pcm_files._FEED_CHUNK_FRAMES * 4
    assert sum(sample_reads) == TRACKS * TRACK_FRAMES * 4
    assert len(sample_reads) == TRACKS * -(-TRACK_FRAMES * 4 // chunk)


def test_warm_encoders_replace_a_dead_one_and_stop_every_one_at_close(monkeypatch):
    async def scenario():
        encoders = WarmEncoders()
        first = await _ready_encoder(encoders)
        first.kill()
        await first.wait()
        taken = await encoders.take(flac_encoding())
        assert taken is not first and taken.returncode is None
        replacement = await encoders._ready[flac_encoding()]
        taken.kill()
        await asyncio.wait_for(encoders.close(), 10)
        # Closed means exited: no warm encoder outlives the pool's close.
        assert replacement.returncode is not None
        await taken.wait()

    asyncio.run(scenario())


def test_the_player_socket_starts_the_encoder_before_its_first_press_and_shutdown_stops_it():
    from music_app.routes.playback_stream_asgi import PlaybackPcmRegistry

    class Encoders:
        warmed = closed = 0

        def warm(self):
            self.warmed += 1

        async def close(self):
            self.closed += 1

    async def scenario():
        registry = PlaybackPcmRegistry()
        registry.encoders = encoders = Encoders()
        connection = await registry.acquire_connection(object())
        assert connection is not None and encoders.warmed == 1
        await registry.release_connection(connection)
        await registry.shutdown()
        return encoders

    encoders = asyncio.run(scenario())
    assert (encoders.warmed, encoders.closed) == (1, 1)
