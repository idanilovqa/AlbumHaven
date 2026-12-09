"""Which compressed form a whole file streams in (owner decision 2026-12-08: PCM only as a fallback)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from music_app.services import playback_encoded
from music_app.services.playback_encoded import open_encoded_stream
from music_app.services.playback_pcm import PcmOpenCommand, SampleRateMismatch


SECONDS = 6.0


def _open(path: Path, sample_rate: int, *, quality: str = "original", codecs=("mp3", "flac"), start_frame=0):
    command = PcmOpenCommand(
        generation=1, stream_id=1, role="current", path=path, start_frame=start_frame,
        sample_rate=sample_rate, provisional_duration_seconds=SECONDS,
    )

    async def scenario():
        return await open_encoded_stream(command, codecs=frozenset(codecs), quality=quality)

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


@pytest.mark.parametrize("codecs", [(), ("mp3",)])
def test_a_whole_lossless_file_decodes_to_pcm_only_without_a_decoder_for_its_quality(source, codecs):
    started = source("ape", 44_100)
    assert _open(Path("album.ape"), 44_100, codecs=codecs) is None
    assert started == []


def test_a_file_of_unknown_length_decodes_to_pcm(source):
    started = source("ape", 44_100, length=None)
    assert _open(Path("album.ape"), 44_100) is None
    assert started == []


@pytest.mark.parametrize("codecs", [("mp3", "flac"), ("mp3", "flac", "opus")])
def test_a_lossy_file_steps_down_even_above_its_rate_when_its_top_step_would_be_flac(source, codecs):
    # Without its decoder its top step is FLAC of the audio, far above any MP3 step.
    started = source("wmav2", 44_100)
    stream = _open(Path("song.wma"), 44_100, quality="320", codecs=codecs)
    assert stream.codec == "mp3"
    assert _encoder(started[0]) == ("libmp3lame", "320k")
