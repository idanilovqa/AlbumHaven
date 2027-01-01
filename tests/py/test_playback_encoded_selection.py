"""Which compressed form a whole file streams in (owner decision 2026-12-08: PCM only as a fallback)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from music_app.services import playback_encoded
from music_app.services.playback_encoded import CODECS, EncodedStream, open_encoded_stream
from music_app.services.playback_pcm import PcmOpenCommand, SampleRateMismatch


SECONDS = 6.0


def _open(
    path: Path, sample_rate: int, *, quality: str = "original", codecs=("mp3", "flac"), start_frame=0,
    decoded_lengths=None,
):
    command = PcmOpenCommand(
        generation=1, stream_id=1, role="current", path=path, start_frame=start_frame,
        sample_rate=sample_rate, provisional_duration_seconds=SECONDS,
    )

    async def scenario():
        return await open_encoded_stream(
            command, codecs=frozenset(codecs), quality=quality, decoded_lengths=decoded_lengths,
        )

    return asyncio.run(scenario())


@pytest.fixture
def source(monkeypatch):
    """A file of the given ffmpeg codec and rate; the encoder's arguments land in `started`."""
    started: list[tuple[str, ...]] = []

    class Process:
        returncode = 0

    async def start(_executable, *arguments):
        started.append(arguments)
        return Process()

    def describe(codec: str, rate: int, length: float | None = SECONDS) -> list[tuple[str, ...]]:
        monkeypatch.setattr(playback_encoded, "read_native_audio", lambda _path, **_kwargs: (codec, rate, length))
        monkeypatch.setattr(playback_encoded, "_start_process", start)
        monkeypatch.setattr(playback_encoded, "resolve_ffmpeg_executable", lambda: "ffmpeg")
        return started

    return describe


def _encoder(arguments: tuple[str, ...]) -> tuple[str, ...]:
    index = arguments.index("-c:a")
    codec = arguments[index + 1]
    return (codec, arguments[arguments.index("-b:a") + 1]) if codec == "libmp3lame" else (codec,)


@pytest.mark.parametrize("suffix, codec", [
    (".ape", "ape"), (".wv", "wavpack"), (".m4a", "alac"), (".wav", "pcm_s16le"),
    (".aiff", "pcm_s24be"), (".tta", "tta"), (".tak", "tak"),
])
def test_a_whole_lossless_file_streams_as_flac(source, suffix, codec):
    started = source(codec, 44_100)
    stream = _open(Path(f"album{suffix}"), 44_100)
    assert stream.codec == "flac"
    assert stream.total_frames == round(SECONDS * 44_100)
    assert _encoder(started[0]) == ("flac",)


def test_a_dsd_stream_file_streams_as_flac_at_the_rate_ffmpeg_decodes_it(source):
    # FFmpeg decodes DSD64 (2.8224 MHz, one bit) to PCM at an eighth of its rate.
    started = source("dsd_lsbf_planar", 352_800)
    stream = _open(Path("album.dsf"), 352_800)
    assert stream.codec == "flac"
    assert stream.total_frames == round(SECONDS * 352_800)
    assert _encoder(started[0]) == ("flac",)


def test_a_seek_in_a_whole_lossless_file_is_encoded_from_its_frame(source):
    started = source("ape", 44_100)
    stream = _open(Path("album.ape"), 44_100, start_frame=88_200)
    assert stream.codec == "flac"
    assert stream.total_frames == round(SECONDS * 44_100) - 88_200
    assert "-ss" in started[0]


@pytest.mark.parametrize("quality, bitrate", [("320", "320k"), ("192", "192k"), ("128", "128k")])
def test_a_whole_lossless_file_steps_down_at_the_fallback_rate(source, quality, bitrate):
    started = source("ape", 96_000)
    stream = _open(Path("album.ape"), 48_000, quality=quality)
    assert stream.codec == "mp3"
    assert stream.total_frames == round(SECONDS * 48_000)
    assert _encoder(started[0]) == ("libmp3lame", bitrate)


def test_a_step_down_at_the_native_rate_is_refused_with_the_rates(source):
    source("ape", 96_000)
    with pytest.raises(SampleRateMismatch) as refused:
        _open(Path("album.ape"), 96_000, quality="320")
    assert refused.value.native_rate == 96_000


@pytest.mark.parametrize("suffix, codec", [(".ogg", "vorbis"), (".opus", "opus"), (".m4a", "aac"), (".wma", "wmav2")])
def test_a_lossy_file_the_client_cannot_decode_streams_as_flac_of_its_audio(source, suffix, codec):
    # Owner decision (2026-12-08): FLAC of the decoded audio, never MP3, at the top step.
    started = source(codec, 48_000 if codec == "opus" else 44_100)
    stream = _open(Path(f"song{suffix}"), 48_000 if codec == "opus" else 44_100)
    assert stream.codec == "flac"
    assert _encoder(started[0]) == ("flac",)


@pytest.mark.parametrize("suffix, codec", [(".ogg", "vorbis"), (".opus", "opus"), (".m4a", "aac")])
def test_a_lossy_file_whose_frames_cannot_be_read_streams_as_flac_even_to_its_decoder(source, suffix, codec):
    started = source(codec, 48_000 if codec == "opus" else 44_100)
    stream = _open(Path(f"missing{suffix}"), 48_000 if codec == "opus" else 44_100, codecs=("mp3", "flac", codec))
    assert stream.codec == "flac"
    assert _encoder(started[0]) == ("flac",)


def test_a_lossy_file_above_the_mp3_rates_streams_as_flac_at_its_own_rate(source):
    started = source("vorbis", 96_000)
    stream = _open(Path("song.ogg"), 96_000)
    assert stream.codec == "flac"
    assert _encoder(started[0]) == ("flac",)


def test_a_lossy_file_takes_flac_when_the_client_decodes_no_mp3(source):
    source("vorbis", 44_100)
    assert _open(Path("song.ogg"), 44_100, codecs=("flac",)).codec == "flac"


# Owner decision (2026-12-08): raw, uncompressed audio is never sent, under any circumstances. Every
# client the app ships decodes FLAC, so a client that lists no codecs gets FLAC.
NO_PCM_CASES = {
    "no codecs, lossless file": ("ape", "album.ape", (), "original", "flac"),
    "no codecs, FLAC file": ("flac", "missing.flac", (), "original", "flac"),
    "no codecs, MP3 file": ("mp3", "song.mp3", (), "original", "flac"),
    "no codecs, lossy file": ("vorbis", "song.ogg", (), "original", "flac"),
    "MP3 only, lossless file": ("ape", "album.ape", ("mp3",), "original", "mp3"),
    "FLAC only, MP3 file": ("mp3", "song.mp3", ("flac",), "original", "flac"),
    "an MP3 its map cannot read": ("mp3", "unreadable.mp3", ("mp3", "flac"), "original", "flac"),
    "a FLAC its header cannot read": ("flac", "unreadable.flac", ("mp3", "flac"), "original", "flac"),
    "a lower step for no codecs": ("ape", "album.ape", (), "128", "flac"),
}


@pytest.mark.parametrize("case", NO_PCM_CASES)
def test_no_path_streams_raw_audio(source, case):
    codec, name, codecs, quality, expected = NO_PCM_CASES[case]
    source(codec, 44_100)
    stream = _open(Path(name), 44_100, codecs=codecs, quality=quality)
    assert isinstance(stream, EncodedStream), "an encoded stream, never PCM"
    assert stream.codec in CODECS
    assert stream.codec == expected


def test_a_start_past_the_end_sends_an_empty_encoded_stream(source):
    started = source("ape", 44_100)
    stream = _open(Path("album.ape"), 44_100, start_frame=round(SECONDS * 44_100) + 10)
    assert isinstance(stream, EncodedStream)
    assert stream.total_frames == 0
    assert started == []


class DecodedLengths:
    """The stored decoded lengths, keyed per file."""

    def __init__(self, stored=None):
        self.stored = dict(stored or {})
        self.reads = []
        self.writes = []

    def get(self, path):
        self.reads.append(path)
        return self.stored.get(path)

    def put(self, path, frames, rate):
        self.writes.append((path, frames, rate))
        self.stored[path] = (frames, rate)


def test_a_file_whose_header_gives_no_length_is_measured_once_and_stored(source, monkeypatch):
    started = source("tak", 44_100, length=None)
    measured = []

    def measure(path, *, ffmpeg_executable):
        measured.append(path)
        return 123_456, 44_100

    monkeypatch.setattr(playback_encoded, "measure_decoded_frames", measure)
    lengths = DecodedLengths()
    first = _open(Path("album.tak"), 44_100, decoded_lengths=lengths)
    second = _open(Path("album.tak"), 44_100, start_frame=1_000, decoded_lengths=lengths)
    assert first.codec == second.codec == "flac"
    assert first.total_frames == 123_456
    assert second.total_frames == 122_456
    assert measured == [Path("album.tak")], "measured at its first play only"
    assert lengths.writes == [(Path("album.tak"), 123_456, 44_100)]
    assert len(started) == 2


@pytest.mark.parametrize("codecs", [("mp3", "flac"), ("mp3", "flac", "opus")])
def test_a_lossy_file_steps_down_even_above_its_rate_when_its_top_step_would_be_flac(source, codecs):
    # Without its decoder its top step is FLAC of the audio, far above any MP3 step.
    started = source("wmav2", 44_100)
    stream = _open(Path("song.wma"), 44_100, quality="320", codecs=codecs)
    assert stream.codec == "mp3"
    assert _encoder(started[0]) == ("libmp3lame", "320k")
