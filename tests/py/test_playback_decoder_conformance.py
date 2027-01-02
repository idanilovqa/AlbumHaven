"""Release gate: the shipped client decoders must match the server reference decode."""

from __future__ import annotations

from array import array
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable
from music_app.services.mp3_stream_map import read_mp3_stream_map
from music_app.services.playback_encoded import open_encoded_stream, read_flac_layout
from music_app.services.playback_pcm import PcmOpenCommand


REPOSITORY = Path(__file__).resolve().parents[2]
DECODER_SCRIPT = REPOSITORY / "tests/js/support/decode-encoded-stream.cjs"
# The Android app's decoders, built for this host from the same C sources as the APK.
ANDROID_DECODER_SOURCE = REPOSITORY / "apps/android-shell/playback-engine/src/main/cpp/host"
# Different MP3 decoders round differently; this is about -60 dB below full scale.
SAMPLE_TOLERANCE = 0.001
SEEK_FRACTIONS = (0, 0.002, 0.13, 0.37, 0.5, 0.77, 0.97)
NOISE = "anoisesrc=color=pink:amplitude=0.3:duration=6:sample_rate={rate}:seed=7"
MP3_VARIANTS = {
    "cbr-320": (44_100, ("-ac", "2", "-c:a", "libmp3lame", "-b:a", "320k")),
    "cbr-128-48k": (48_000, ("-ac", "2", "-c:a", "libmp3lame", "-b:a", "128k")),
    "vbr": (44_100, ("-ac", "2", "-c:a", "libmp3lame", "-q:a", "2")),
    "no-xing": (44_100, ("-ac", "2", "-c:a", "libmp3lame", "-b:a", "192k", "-write_xing", "0")),
    "mono-mpeg2": (22_050, ("-ac", "1", "-c:a", "libmp3lame", "-q:a", "4")),
    "low-bitrate": (32_000, ("-ac", "2", "-c:a", "libmp3lame", "-b:a", "48k")),
}


@pytest.fixture(scope="module")
def tools() -> tuple[str, str]:
    ffmpeg = resolve_ffmpeg_executable()
    node = shutil.which("node")
    assert ffmpeg and node, "the decoder gate requires ffmpeg and node"
    return ffmpeg, node


def _generate(ffmpeg: str, path: Path, rate: int, *encoding: str) -> None:
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", NOISE.format(rate=rate),
         *encoding, str(path)],
        check=True,
    )


def _reference(ffmpeg: str, path: Path) -> array:
    decoded = subprocess.run(
        [ffmpeg, "-loglevel", "error", "-i", str(path), "-vn", "-f", "f32le",
         "-af", "pan=mono|c0=c0", "-c:a", "pcm_f32le", "pipe:1"],
        check=True,
        capture_output=True,
    ).stdout
    samples = array("f")
    samples.frombytes(decoded)
    return samples


@pytest.fixture(scope="module")
def android_decoder_tool(tmp_path_factory) -> Path:
    make = shutil.which("make")
    compiler = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    message = "the Android decoder gate builds a POSIX host tool with make and a C compiler"
    if os.name == "nt":
        # The Android suite runs this gate on Linux; Windows has no POSIX host tool build.
        pytest.skip(f"{message}; the Android suite runs it on Linux")
    if make is None or compiler is None:
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(f"{message}; CI runs it")
    build = tmp_path_factory.mktemp("android-decoders")
    subprocess.run(
        [make, "-C", str(ANDROID_DECODER_SOURCE), f"BUILD={build}", f"CC={compiler}", f"-j{os.cpu_count() or 2}"],
        check=True,
        capture_output=True,
    )
    return build / "ah-decode-tool"


@pytest.fixture(params=["web", "android"])
def decode_with_client(request, tools):
    """Every client that ships decoders must match the server reference the same way."""
    if request.param == "web":
        _ffmpeg, node = tools

        def run(codec: str, bytes_path: Path, output_path: Path) -> None:
            request_json = {"codec": codec, "bytesPath": str(bytes_path), "outputPath": str(output_path)}
            subprocess.run([node, str(DECODER_SCRIPT)], input=json.dumps(request_json).encode(),
                           check=True, capture_output=True)
    else:
        tool = request.getfixturevalue("android_decoder_tool")

        def run(codec: str, bytes_path: Path, output_path: Path) -> None:
            subprocess.run([str(tool), codec, str(bytes_path), str(output_path)], check=True, capture_output=True)

    def decode(codec: str, payload: bytes, work: Path) -> array:
        bytes_path = work / "stream.bin"
        output_path = work / "decoded.f32"
        bytes_path.write_bytes(payload)
        run(codec, bytes_path, output_path)
        samples = array("f")
        samples.frombytes(output_path.read_bytes())
        return samples

    return decode


def _assert_exact(kept: array, expected: array, label: str) -> None:
    assert len(kept) == len(expected), f"{label}: eaten or extra samples"
    worst = max((abs(left - right) for left, right in zip(kept, expected)), default=0)
    assert worst < SAMPLE_TOLERANCE, f"{label}: samples differ by {worst}"


@pytest.mark.parametrize("variant", MP3_VARIANTS)
def test_mp3_map_and_client_decoder_match_reference_at_every_seek(
    tools, decode_with_client, tmp_path, variant
):
    ffmpeg, _node = tools
    rate, encoding = MP3_VARIANTS[variant]
    source = tmp_path / f"{variant}.mp3"
    _generate(ffmpeg, source, rate, *encoding)
    reference = _reference(ffmpeg, source)
    stream_map = read_mp3_stream_map(source)
    assert stream_map is not None
    data = source.read_bytes()
    for fraction in SEEK_FRACTIONS:
        start = int(len(reference) * fraction)
        window = stream_map.window(start)
        decoded = decode_with_client("mp3", data[window.start_byte:window.end_byte], tmp_path)
        kept = decoded[window.skip_frames:window.skip_frames + window.total_frames]
        _assert_exact(kept, reference[start:], f"{variant} at {start}")


def _read_stream(
    command: PcmOpenCommand,
    *,
    quality: str = "original",
    codecs: frozenset[str] = frozenset({"mp3", "flac"}),
) -> tuple[object, bytes]:
    async def scenario():
        stream = await open_encoded_stream(
            command,
            codecs=codecs,
            quality=quality,
        )
        assert stream is not None
        stream.grant_credit(1 << 40)
        payload = bytearray()
        while True:
            chunk = await stream.read_credited_frames(max_frames=1 << 20)
            if not chunk.frame_count:
                await stream.finish()
                return stream, bytes(payload)
            payload += chunk.pcm

    return asyncio.run(scenario())


def _open_command(
    path: Path, start_frame: int, sample_rate: int, end_frame: int | None = None,
) -> PcmOpenCommand:
    return PcmOpenCommand(
        generation=1,
        stream_id=1,
        role="current",
        path=path,
        start_frame=start_frame,
        sample_rate=sample_rate,
        provisional_duration_seconds=6,
        end_frame=end_frame,
    )


SEGMENTS = ((0, 88_201), (44_101, 97_338), (200_000, 254_000))


@pytest.mark.parametrize("variant", ["cbr-320", "vbr", "no-xing"])
@pytest.mark.parametrize("start, end", SEGMENTS)
def test_cue_segment_of_an_mp3_streams_compressed_to_its_exact_end(
    tools, decode_with_client, tmp_path, variant, start, end
):
    ffmpeg, _node = tools
    rate, encoding = MP3_VARIANTS[variant]
    source = tmp_path / f"{variant}.mp3"
    _generate(ffmpeg, source, rate, *encoding)
    reference = _reference(ffmpeg, source)
    stream, payload = _read_stream(_open_command(source, start, rate, end))
    assert stream.codec == "mp3"
    assert stream.total_frames == end - start
    assert len(payload) < source.stat().st_size * ((end - start) / len(reference) + 0.2), "not the rest of the image"
    assert stream.seek_table.offsets[-1] == len(payload)
    decoded = decode_with_client("mp3", payload, tmp_path)
    kept = decoded[stream.skip_frames:stream.skip_frames + stream.total_frames]
    _assert_exact(kept, reference[start:end], f"{variant} {start}-{end}")


@pytest.mark.parametrize("start, end", SEGMENTS)
def test_cue_segment_of_a_flac_streams_lossless_to_its_exact_end(
    tools, decode_with_client, tmp_path, start, end
):
    ffmpeg, _node = tools
    source = tmp_path / "source.flac"
    _generate(ffmpeg, source, 44_100, "-ac", "2", "-c:a", "flac")
    reference = _reference(ffmpeg, source)
    stream, payload = _read_stream(_open_command(source, start, 44_100, end))
    assert stream.codec == "flac"
    assert stream.total_frames == end - start
    _assert_exact(decode_with_client("flac", payload, tmp_path), reference[start:end], f"flac {start}-{end}")


@pytest.mark.parametrize("rate", [44_100, 96_000])
def test_cue_segment_at_320_is_aligned_and_ends_on_its_sample(tools, decode_with_client, tmp_path, rate):
    ffmpeg, _node = tools
    source = tmp_path / "source.flac"
    _generate(ffmpeg, source, rate, "-ac", "2", "-c:a", "flac")
    output_rate = min(rate, 48_000)
    start, end = output_rate + 1, output_rate * 3
    stream, payload = _read_stream(_open_command(source, start, output_rate, end), quality="320")
    assert stream.codec == "mp3"
    assert stream.total_frames == end - start
    decoded = decode_with_client("mp3", payload, tmp_path)
    kept = decoded[stream.skip_frames:stream.skip_frames + stream.total_frames]
    assert len(kept) == end - start
    assert len(decoded) < stream.skip_frames + (end - start) + 3 * 1152, "encoded on through the image"
    if rate == output_rate:
        reference = _reference(ffmpeg, source)[start:end]
        span = range(1000, 1000 + 2048)
        energy = sum(reference[index] ** 2 for index in span)
        assert sum(kept[index] * reference[index] for index in span) / energy > 0.8, "not sample-aligned"


@pytest.mark.parametrize("sample_format", ["s16", "s32"])
@pytest.mark.parametrize("fraction", [0, 0.37, 0.77])
def test_flac_stream_keeps_every_source_sample_from_any_position(
    tools, decode_with_client, tmp_path, sample_format, fraction
):
    ffmpeg, _node = tools
    source = tmp_path / "source.flac"
    _generate(ffmpeg, source, 44_100, "-ac", "2", "-c:a", "flac", "-sample_fmt", sample_format)
    reference = _reference(ffmpeg, source)
    start = int(len(reference) * fraction)
    stream, payload = _read_stream(_open_command(source, start, 44_100))
    assert stream.codec == "flac"
    decoded = decode_with_client("flac", payload, tmp_path)
    _assert_exact(decoded[:stream.total_frames], reference[start:], f"flac at {start}")


@pytest.mark.parametrize("fraction", [0, 0.5])
def test_weak_connection_fallback_keeps_the_timeline_exact(
    tools, decode_with_client, tmp_path, fraction
):
    ffmpeg, _node = tools
    source = tmp_path / "source.flac"
    _generate(ffmpeg, source, 44_100, "-ac", "2", "-c:a", "flac")
    reference = _reference(ffmpeg, source)
    start = int(len(reference) * fraction)
    stream, payload = _read_stream(_open_command(source, start, 44_100), quality="320")
    assert stream.codec == "mp3"
    decoded = decode_with_client("mp3", payload, tmp_path)
    kept = decoded[stream.skip_frames:stream.skip_frames + stream.total_frames]
    assert len(kept) == len(reference) - start
    window = 2048
    correlation = sum(
        kept[index] * reference[start + index] for index in range(1000, 1000 + window)
    )
    energy = sum(reference[start + index] ** 2 for index in range(1000, 1000 + window))
    assert correlation / energy > 0.8, "the fallback is not sample-aligned with the source"


# Owner decision (2026-12-08): compressed streaming, PCM only as a fallback. A whole lossless file
# that is not FLAC streams as FLAC encoded on the fly; ffmpeg has no Monkey's Audio encoder, so APE is
# covered by its path selection in test_playback_encoded_selection.py.
LOSSLESS_SOURCES = {
    "wav": ("-c:a", "pcm_s16le"),
    "aiff": ("-c:a", "pcm_s16be"),
    "wv": ("-c:a", "wavpack"),
    "tta": ("-c:a", "tta"),
    "m4a": ("-c:a", "alac"),
}
LOSSY_SOURCES = {
    "ogg": ("-c:a", "libvorbis", "-q:a", "6"),
    "opus": ("-c:a", "libopus", "-b:a", "128k"),
    "aac.m4a": ("-c:a", "aac", "-b:a", "192k"),
}
PCM_BYTES_PER_SECOND = 44_100 * 8
STEP_BITS_PER_SECOND = {"320": 320_000, "192": 192_000, "128": 128_000}


def _assert_aligned(kept: array, reference: array, label: str) -> None:
    span = range(1000, 1000 + 2048)
    energy = sum(reference[index] ** 2 for index in span)
    assert sum(kept[index] * reference[index] for index in span) / energy > 0.8, f"{label}: not sample-aligned"


def _bytes_per_second(payload: bytes, frames: int, rate: int) -> float:
    return len(payload) / (frames / rate)


@pytest.mark.parametrize("suffix", LOSSLESS_SOURCES)
@pytest.mark.parametrize("fraction", [0, 0.37])
def test_a_whole_lossless_file_streams_as_flac_keeping_every_sample(
    tools, decode_with_client, tmp_path, suffix, fraction
):
    ffmpeg, _node = tools
    source = tmp_path / f"source.{suffix}"
    _generate(ffmpeg, source, 44_100, "-ac", "2", *LOSSLESS_SOURCES[suffix])
    reference = _reference(ffmpeg, source)
    start = int(len(reference) * fraction)
    stream, payload = _read_stream(_open_command(source, start, 44_100))
    assert stream.codec == "flac"
    assert stream.total_frames == len(reference) - start
    _assert_exact(decode_with_client("flac", payload, tmp_path), reference[start:], f"{suffix} at {start}")
    assert _bytes_per_second(payload, stream.total_frames, 44_100) < PCM_BYTES_PER_SECOND / 2, "not well below PCM"


# FFmpeg's FLAC encoder refuses fewer than 16 samples: a start in a file's last few samples once
# failed its stream (owner decision, 2026-12-08: raw audio, which played them, is never sent).
@pytest.mark.parametrize("suffix", ["flac", "wav", "m4a"])
@pytest.mark.parametrize("remaining", [1, 15])
def test_a_start_in_a_lossless_files_last_samples_streams_exactly_them(
    tools, decode_with_client, tmp_path, suffix, remaining
):
    ffmpeg, _node = tools
    source = tmp_path / f"source.{suffix}"
    _generate(ffmpeg, source, 44_100, "-ac", "2", *(("-c:a", "flac") if suffix == "flac" else LOSSLESS_SOURCES[suffix]))
    reference = _reference(ffmpeg, source)
    start = len(reference) - remaining
    stream, payload = _read_stream(_open_command(source, start, 44_100))
    assert stream.codec == "flac"
    assert stream.total_frames == remaining
    decoded = decode_with_client("flac", payload, tmp_path)
    _assert_exact(decoded[:stream.total_frames], reference[start:], f"{suffix} at {start}")


@pytest.mark.parametrize("suffix", ["wav", "wv"])
@pytest.mark.parametrize("quality", STEP_BITS_PER_SECOND)
def test_a_whole_lossless_file_steps_down_to_each_mp3_rate(
    tools, decode_with_client, tmp_path, suffix, quality
):
    ffmpeg, _node = tools
    source = tmp_path / f"source.{suffix}"
    _generate(ffmpeg, source, 44_100, "-ac", "2", *LOSSLESS_SOURCES[suffix])
    reference = _reference(ffmpeg, source)
    start = 44_101
    stream, payload = _read_stream(_open_command(source, start, 44_100), quality=quality)
    assert stream.codec == "mp3"
    assert stream.total_frames == len(reference) - start
    decoded = decode_with_client("mp3", payload, tmp_path)
    kept = decoded[stream.skip_frames:stream.skip_frames + stream.total_frames]
    assert len(kept) == len(reference) - start
    _assert_aligned(kept, reference[start:], f"{suffix} at {quality}")
    assert _bytes_per_second(payload, stream.total_frames, 44_100) <= STEP_BITS_PER_SECOND[quality] / 8 * 1.05


# Owner decision (2026-12-08): OGG, Opus and AAC stream as their own audio at the top step when the
# client lists their codec, and as FLAC of their decoded audio when it does not.
LOSSY_CODECS = {"ogg": "vorbis", "opus": "opus", "aac.m4a": "aac"}
# Tones, not noise: AAC and WMA code noise bands as noise the decoder makes up afresh (AAC's PNS),
# so noise never decodes the same twice from different starting points.
TONES = (
    "aevalsrc=0.3*sin(2*PI*(220+200*t)*t)+0.1*sin(2*PI*3000*t)"
    "|0.3*sin(2*PI*(330+150*t)*t)+0.1*sin(2*PI*5000*t):s={rate}:d={seconds}"
)


def _generate_tones(ffmpeg: str, path: Path, rate: int, *encoding: str, seconds: int = 6) -> None:
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", TONES.format(rate=rate, seconds=seconds),
         *encoding, str(path)],
        check=True,
    )


def _lossy_rate(suffix: str) -> int:
    return 48_000 if suffix == "opus" else 44_100


def _web_decode(tools, codec: str, payload: bytes, work: Path) -> array:
    """The web client's decode of a stream; the Android app does not list these codecs yet."""
    ffmpeg, node = tools
    if codec == "aac":
        # The web client decodes AAC with the browser's own decoder (WebCodecs), which Node lacks;
        # FFmpeg's decoder, the one Chromium uses, stands in for it on the same ADTS bytes.
        decoded = subprocess.run(
            [ffmpeg, "-loglevel", "error", "-f", "aac", "-i", "pipe:0", "-f", "f32le",
             "-af", "pan=mono|c0=c0", "-c:a", "pcm_f32le", "pipe:1"],
            input=payload, check=True, capture_output=True,
        ).stdout
    else:
        bytes_path = work / "stream.bin"
        output_path = work / "decoded.f32"
        bytes_path.write_bytes(payload)
        request_json = {"codec": codec, "bytesPath": str(bytes_path), "outputPath": str(output_path)}
        subprocess.run([node, str(DECODER_SCRIPT)], input=json.dumps(request_json).encode(),
                       check=True, capture_output=True)
        decoded = output_path.read_bytes()
    samples = array("f")
    samples.frombytes(decoded)
    return samples


@pytest.mark.parametrize("suffix", LOSSY_SOURCES)
@pytest.mark.parametrize("fraction", [0, 0.37])
def test_a_lossy_file_streams_its_own_audio_when_the_client_decodes_it(tools, tmp_path, suffix, fraction):
    ffmpeg, _node = tools
    codec = LOSSY_CODECS[suffix]
    rate = _lossy_rate(suffix)
    source = tmp_path / f"source.{suffix}"
    _generate_tones(ffmpeg, source, rate, *LOSSY_SOURCES[suffix])
    reference = _reference(ffmpeg, source)
    start = int(len(reference) * fraction)
    stream, payload = _read_stream(
        _open_command(source, start, rate), codecs=frozenset({"mp3", "flac", codec})
    )
    assert stream.codec == codec
    assert stream.total_frames == len(reference) - start
    decoded = _web_decode(tools, codec, payload, tmp_path)
    kept = decoded[stream.skip_frames:stream.skip_frames + stream.total_frames]
    _assert_exact(kept, reference[start:], f"{suffix} at {start}")
    # Its own bytes from about the start, nothing re-encoded: no more than the part of the file it
    # plays, plus the headers and the page or frames decoded before the start.
    assert len(payload) <= source.stat().st_size * (1 - fraction) + 8 * 1024, "nothing re-encoded"


@pytest.mark.parametrize("suffix", LOSSY_SOURCES)
def test_a_long_lossy_file_seeks_into_its_own_audio_reading_only_near_the_target(tools, tmp_path, suffix):
    ffmpeg, _node = tools
    codec = LOSSY_CODECS[suffix]
    rate = _lossy_rate(suffix)
    source = tmp_path / f"long.{suffix}"
    _generate_tones(ffmpeg, source, rate, *LOSSY_SOURCES[suffix], seconds=90)
    reference = _reference(ffmpeg, source)
    start = int(len(reference) * 0.81)
    stream, payload = _read_stream(
        _open_command(source, start, rate), codecs=frozenset({"mp3", "flac", codec})
    )
    decoded = _web_decode(tools, codec, payload, tmp_path)
    _assert_exact(decoded[stream.skip_frames:stream.skip_frames + stream.total_frames], reference[start:], suffix)
    # The last 19% of the file, its headers and at most a page (a second, as FFmpeg writes Ogg) or
    # two frames before the target; AAC frames travel as ADTS, 7 bytes each more.
    size = source.stat().st_size
    assert len(payload) <= size * 0.19 * 1.06 + size / 90 * 1.2 + 8 * 1024


# Owner decision (2026-12-09): WavPack and TTA stream as their own bytes at the top step to a client
# that decodes them (ALAC and APE stay FLAC of their audio). A start inside the file begins at the
# WavPack block or TTA frame holding it, so the client keeps every source sample.
OWN_LOSSLESS_SOURCES = {
    "wv-s16": ("wv", "wavpack", ("-ac", "2", "-c:a", "wavpack", "-sample_fmt", "s16p")),
    "wv-s32": ("wv", "wavpack", ("-ac", "2", "-c:a", "wavpack", "-sample_fmt", "s32p")),
    "wv-mono": ("wv", "wavpack", ("-ac", "1", "-c:a", "wavpack")),
    "tta-s16": ("tta", "tta", ("-ac", "2", "-c:a", "tta", "-sample_fmt", "s16")),
    "tta-s24": ("tta", "tta", ("-ac", "2", "-c:a", "tta", "-sample_fmt", "s32")),
}


def _generate_noise(ffmpeg: str, path: Path, seconds: int, *encoding: str) -> None:
    noise = f"anoisesrc=color=pink:amplitude=0.3:duration={seconds}:sample_rate=44100:seed=7"
    subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", noise, *encoding, str(path)], check=True)


@pytest.mark.parametrize("variant", OWN_LOSSLESS_SOURCES)
@pytest.mark.parametrize("fraction", [0, 0.37, 0.97])
def test_a_wavpack_or_tta_file_streams_its_own_bytes_keeping_every_sample(tools, tmp_path, variant, fraction):
    ffmpeg, _node = tools
    suffix, codec, encoding = OWN_LOSSLESS_SOURCES[variant]
    source = tmp_path / f"source.{suffix}"
    _generate_noise(ffmpeg, source, 6, *encoding)
    reference = _reference(ffmpeg, source)
    start = int(len(reference) * fraction)
    stream, payload = _read_stream(_open_command(source, start, 44_100), codecs=frozenset({"mp3", "flac", codec}))
    assert stream.codec == codec
    assert stream.total_frames == len(reference) - start
    decoded = _web_decode(tools, codec, payload, tmp_path)
    _assert_exact(decoded[stream.skip_frames:stream.skip_frames + stream.total_frames], reference[start:], variant)
    # Its own bytes from the block or frame holding the start (a second at most), and a header.
    assert len(payload) <= source.stat().st_size * (1 - fraction) + source.stat().st_size / 6 + 8 * 1024


@pytest.mark.parametrize("suffix, codec", [("wv", "wavpack"), ("tta", "tta")])
@pytest.mark.parametrize("remaining", [1, 15])
def test_a_start_in_a_wavpack_or_tta_files_last_samples_streams_exactly_them(
    tools, tmp_path, suffix, codec, remaining
):
    ffmpeg, _node = tools
    source = tmp_path / f"source.{suffix}"
    _generate_noise(ffmpeg, source, 6, "-ac", "2", "-c:a", codec)
    reference = _reference(ffmpeg, source)
    start = len(reference) - remaining
    stream, payload = _read_stream(_open_command(source, start, 44_100), codecs=frozenset({"mp3", "flac", codec}))
    assert (stream.codec, stream.total_frames) == (codec, remaining)
    decoded = _web_decode(tools, codec, payload, tmp_path)
    _assert_exact(decoded[stream.skip_frames:stream.skip_frames + stream.total_frames], reference[start:], suffix)


@pytest.mark.parametrize("suffix, codec", [("wv", "wavpack"), ("tta", "tta")])
def test_a_long_wavpack_or_tta_file_seeks_reading_only_near_the_target(tools, tmp_path, monkeypatch, suffix, codec):
    from music_app.services import playback_own_lossless

    ffmpeg, _node = tools
    source = tmp_path / f"long.{suffix}"
    _generate_noise(ffmpeg, source, 300, "-ac", "2", "-c:a", codec)
    reference = _reference(ffmpeg, source)
    start = int(len(reference) * 0.81)
    read_bytes = []
    real_read_block = playback_own_lossless._read_block

    def counted_read_block(source_file, offset, length):
        data = real_read_block(source_file, offset, length)
        read_bytes.append(len(data))
        return data

    monkeypatch.setattr(playback_own_lossless, "_read_block", counted_read_block)
    stream, payload = _read_stream(_open_command(source, start, 44_100), codecs=frozenset({"mp3", "flac", codec}))
    decoded = _web_decode(tools, codec, payload, tmp_path)
    _assert_exact(decoded[stream.skip_frames:stream.skip_frames + stream.total_frames], reference[start:], suffix)
    # Finding the start reads a few blocks of the file, never the file up to it.
    assert sum(read_bytes) <= 4 * 1024 * 1024 < source.stat().st_size * 0.81


# An ".iso.wv" rip: a disc image whose WavPack stream starts at byte 51200. FFmpeg reads it from that
# block (its subfile input), the client from its own bytes there; every path keeps every sample.
@pytest.mark.parametrize("codecs, codec", [({"mp3", "flac", "wavpack"}, "wavpack"), ({"mp3", "flac"}, "flac")])
@pytest.mark.parametrize("fraction", [0, 0.37])
def test_a_wavpack_stream_in_a_disc_image_plays_and_seeks_keeping_every_sample(tools, tmp_path, codecs, codec, fraction):
    from tests.py.lossless_formats_testing import wrap_in_iso_image

    ffmpeg, _node = tools
    stream_file = tmp_path / "stream.wv"
    _generate_noise(ffmpeg, stream_file, 6, "-ac", "2", "-c:a", "wavpack")
    source = wrap_in_iso_image(stream_file, tmp_path / "Concert.iso.wv")
    reference = _reference(ffmpeg, stream_file)
    start = int(len(reference) * fraction)
    stream, payload = _read_stream(_open_command(source, start, 44_100), codecs=frozenset(codecs))
    assert (stream.codec, stream.total_frames) == (codec, len(reference) - start)
    if codec == "flac":
        flac = tmp_path / "stream.flac"
        flac.write_bytes(payload)
        decoded = _reference(ffmpeg, flac)
    else:
        decoded = _web_decode(tools, codec, payload, tmp_path)
    _assert_exact(decoded[stream.skip_frames:stream.skip_frames + stream.total_frames], reference[start:], codec)


def test_a_wavpack_stream_in_a_disc_image_steps_down_to_mp3(tools, tmp_path):
    from tests.py.lossless_formats_testing import wrap_in_iso_image

    ffmpeg, _node = tools
    stream_file = tmp_path / "stream.wv"
    _generate_noise(ffmpeg, stream_file, 6, "-ac", "2", "-c:a", "wavpack")
    source = wrap_in_iso_image(stream_file, tmp_path / "Concert.iso.wv")
    stream, payload = _read_stream(
        _open_command(source, 1000, 44_100), quality="128", codecs=frozenset({"mp3", "flac", "wavpack"}))
    assert stream.codec == "mp3" and payload


def test_a_wavpack_or_tta_file_streams_flac_to_a_client_without_its_decoder(tools, tmp_path):
    ffmpeg, _node = tools
    for suffix in ("wv", "tta"):
        source = tmp_path / f"source.{suffix}"
        _generate_noise(ffmpeg, source, 6, "-ac", "2", *LOSSLESS_SOURCES[suffix])
        stream, _payload = _read_stream(_open_command(source, 1000, 44_100))
        assert stream.codec == "flac", suffix


@pytest.mark.parametrize("quality", ["320", "128"])
def test_a_wavpack_file_steps_down_to_mp3_when_the_client_decodes_wavpack(tools, tmp_path, quality):
    ffmpeg, _node = tools
    source = tmp_path / "source.wv"
    _generate_noise(ffmpeg, source, 6, "-ac", "2", "-c:a", "wavpack")
    stream, _payload = _read_stream(
        _open_command(source, 1000, 44_100), quality=quality, codecs=frozenset({"mp3", "flac", "wavpack"})
    )
    assert stream.codec == "mp3"


# FFmpeg's WMA decode from a later sample is a few thousand samples off its decode from the start,
# on the PCM path as well: WMA is held to the start here.
@pytest.mark.parametrize(
    "suffix, fraction", [*((suffix, fraction) for suffix in LOSSY_SOURCES for fraction in (0, 0.37)), ("wma", 0)]
)
def test_a_lossy_file_streams_flac_of_its_audio_when_the_client_lacks_its_decoder(
    tools, decode_with_client, tmp_path, suffix, fraction
):
    ffmpeg, _node = tools
    rate = _lossy_rate(suffix)
    source = tmp_path / f"source.{suffix}"
    encoding = ("-c:a", "wmav2", "-b:a", "192k") if suffix == "wma" else LOSSY_SOURCES[suffix]
    _generate_tones(ffmpeg, source, rate, *encoding)
    reference = _reference(ffmpeg, source)
    start = int(len(reference) * fraction)
    stream, payload = _read_stream(_open_command(source, start, rate))
    assert stream.codec == "flac", "FLAC of the decoded audio, never MP3"
    decoded = decode_with_client("flac", payload, tmp_path)
    kept = decoded[stream.skip_frames:stream.skip_frames + stream.total_frames]
    # A length read from the header may overshoot the decode by the encoder's priming; silence pads it.
    assert 0 <= len(kept) - (len(reference) - start) <= 2112
    _assert_exact(kept[:len(reference) - start], reference[start:], f"{suffix} at {start}")


@pytest.mark.parametrize("quality, codec", [("320", "aac"), ("192", "aac"), ("128", "mp3")])
def test_a_lossy_file_steps_down_to_mp3_only_below_its_own_bitrate(tools, tmp_path, quality, codec):
    ffmpeg, _node = tools
    source = tmp_path / "source.aac.m4a"
    _generate_tones(ffmpeg, source, 44_100, *LOSSY_SOURCES["aac.m4a"])
    stream, payload = _read_stream(
        _open_command(source, 0, 44_100), quality=quality, codecs=frozenset({"mp3", "flac", "aac"})
    )
    assert stream.codec == codec
    if codec == "mp3":
        assert _bytes_per_second(payload, stream.total_frames, 44_100) <= STEP_BITS_PER_SECOND[quality] / 8 * 1.05


@pytest.mark.parametrize("quality", ["192", "128"])
def test_an_mp3_steps_down_only_below_its_own_bitrate(tools, decode_with_client, tmp_path, quality):
    ffmpeg, _node = tools
    source = tmp_path / "source.mp3"
    _generate(ffmpeg, source, 44_100, *MP3_VARIANTS["cbr-320"][1])
    reference = _reference(ffmpeg, source)
    start = 44_101
    stream, payload = _read_stream(_open_command(source, start, 44_100), quality=quality)
    assert stream.codec == "mp3"
    assert stream.total_frames == len(reference) - start
    decoded = decode_with_client("mp3", payload, tmp_path)
    kept = decoded[stream.skip_frames:stream.skip_frames + stream.total_frames]
    assert len(kept) == len(reference) - start
    _assert_aligned(kept, reference[start:], f"mp3 at {quality}")
    assert _bytes_per_second(payload, stream.total_frames, 44_100) <= STEP_BITS_PER_SECOND[quality] / 8 * 1.05


@pytest.mark.parametrize("quality", ["original", "320", "192"])
def test_an_mp3_is_never_transcoded_up(tools, tmp_path, quality):
    ffmpeg, _node = tools
    source = tmp_path / "source.mp3"
    _generate(ffmpeg, source, 44_100, "-ac", "2", "-c:a", "libmp3lame", "-b:a", "128k")
    stream, payload = _read_stream(_open_command(source, 0, 44_100), quality=quality)
    assert stream.codec == "mp3"
    assert payload in source.read_bytes(), "its own bytes, untouched"


def test_a_whole_lossless_file_streams_as_flac_to_a_client_that_lists_no_codecs(tools, decode_with_client, tmp_path):
    # Owner decision (2026-12-08): raw audio is never sent; every client decodes FLAC.
    ffmpeg, _node = tools
    source = tmp_path / "source.wav"
    _generate(ffmpeg, source, 44_100, "-ac", "2", *LOSSLESS_SOURCES["wav"])
    reference = _reference(ffmpeg, source)
    stream, payload = _read_stream(_open_command(source, 0, 44_100), codecs=frozenset())
    assert stream.codec == "flac"
    _assert_exact(decode_with_client("flac", payload, tmp_path), reference, "wav for a client listing no codecs")


def test_a_file_whose_header_gives_no_length_streams_exactly_its_measured_length(tools, decode_with_client, tmp_path, monkeypatch):
    from music_app.services import playback_encoded

    ffmpeg, _node = tools
    source = tmp_path / "source.wv"
    _generate(ffmpeg, source, 44_100, "-ac", "2", *LOSSLESS_SOURCES["wv"])
    reference = _reference(ffmpeg, source)
    monkeypatch.setattr(playback_encoded, "read_native_audio", lambda _path, **_kwargs: ("wavpack", 44_100, None))
    stream, payload = _read_stream(_open_command(source, 0, 44_100))
    assert stream.codec == "flac"
    assert stream.total_frames == len(reference)
    _assert_exact(decode_with_client("flac", payload, tmp_path), reference, "measured length")


def test_flac_header_omits_cover_art_but_keeps_stream_details(tools, tmp_path):
    ffmpeg, _node = tools
    source = tmp_path / "source.flac"
    _generate(ffmpeg, source, 48_000, "-ac", "2", "-c:a", "flac")
    header, first_audio_byte, end_byte, sample_rate, total_samples = read_flac_layout(source)
    assert end_byte == source.stat().st_size
    assert sample_rate == 48_000
    assert total_samples == 288_000
    assert len(header) == 42
    assert source.read_bytes()[first_audio_byte:first_audio_byte + 2][0] == 0xFF


def test_repeated_id3_tags_do_not_hide_the_gapless_header(tools, decode_with_client, tmp_path):
    ffmpeg, _node = tools
    source = tmp_path / "plain.mp3"
    _generate(ffmpeg, source, 44_100, "-ac", "2", "-c:a", "libmp3lame", "-b:a", "192k")
    data = source.read_bytes()
    tag_bytes = 10 + sum(
        value << shift for value, shift in zip(data[6:10], (21, 14, 7, 0))
    )
    doubled = tmp_path / "doubled.mp3"
    doubled.write_bytes(data[:tag_bytes] + data)
    stream_map = read_mp3_stream_map(doubled)
    reference = _reference(ffmpeg, doubled)
    assert stream_map.first_sample == 1105
    window = stream_map.window(0)
    decoded = decode_with_client("mp3", doubled.read_bytes()[window.start_byte:window.end_byte], tmp_path)
    kept = decoded[window.skip_frames:window.skip_frames + window.total_frames]
    _assert_exact(kept, reference, "doubled ID3")


def test_files_a_map_cannot_describe_stay_on_server_decoding(tmp_path):
    damaged = tmp_path / "damaged.mp3"
    damaged.write_bytes(b"not an mpeg stream" * 1000)
    assert read_mp3_stream_map(damaged) is None


def _quiet_edge_frames(samples: array, *, from_end: bool) -> int:
    """Frames from one edge that stay below -40 dBFS: the worklet's and engine's padding threshold."""
    ordered = reversed(samples) if from_end else iter(samples)
    count = 0
    for sample in ordered:
        if abs(sample) >= 0.01:
            break
        count += 1
    return count


def test_untagged_album_halves_decode_with_bounded_padding_at_their_join(
    tools, decode_with_client, tmp_path
):
    """A continuous source split into two MP3s without gapless metadata, as Karfagen's *Omni* is."""
    ffmpeg, _node = tools
    source = tmp_path / "continuous.f32"
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", NOISE.format(rate=48_000),
         "-ac", "2", "-f", "f32le", str(source)],
        check=True,
    )
    halves = []
    for name, window in (("outgoing", ("-t", "3")), ("incoming", ("-ss", "3"))):
        path = tmp_path / f"{name}.mp3"
        subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-f", "f32le", "-ar", "48000", "-ac", "2",
             "-i", str(source), *window, "-c:a", "libmp3lame", "-b:a", "320k",
             "-write_xing", "0", "-id3v2_version", "0", str(path)],
            check=True,
        )
        stream_map = read_mp3_stream_map(path)
        assert stream_map is not None
        assert (stream_map.first_sample, stream_map.end_sample) == (0, len(stream_map.frame_offsets) * 1152), (
            "without metadata the server keeps every decoded frame"
        )
        window_bytes = stream_map.window(0)
        decoded = decode_with_client("mp3", path.read_bytes()[window_bytes.start_byte:window_bytes.end_byte], tmp_path)
        halves.append(decoded[window_bytes.skip_frames:window_bytes.skip_frames + window_bytes.total_frames])
    outgoing, incoming = halves
    max_edge_frames = round(48_000 * 0.064)
    leading = _quiet_edge_frames(incoming, from_end=False)
    trailing = _quiet_edge_frames(outgoing, from_end=True)
    assert 0 < leading <= max_edge_frames, "the decoder emits a bounded quiet prefix the join must not play"
    assert trailing <= max_edge_frames
    content = incoming[leading:leading + 480]
    assert max(abs(sample) for sample in content) > 0.05, "real content follows the padding at once"


# Owner decision (2026-12-09): the playing song changes step mid-song. The web client plays the old
# step's stream up to a splice frame and the new step's stream, opened at that frame, from it. Each
# stream's own priming (the LAME encoder delay, Opus pre-skip, AAC priming) is cut by `skip_frames`,
# so the joined audio keeps every sample on its frame with no crossfade: these cases prove that the
# join is as close to the source as each step is anywhere else.
SPLICE_SOURCES = {
    "flac": (44_100, None, ("-ac", "2", "-c:a", "flac")),
    "opus": (48_000, "opus", ("-ac", "2", "-c:a", "libopus", "-b:a", "192k")),
    "aac.m4a": (44_100, "aac", ("-ac", "2", "-c:a", "aac", "-b:a", "256k")),
}
SPLICE_STEPS = [
    ("flac", "original", "320"),
    ("flac", "320", "128"),
    ("flac", "128", "320"),
    ("flac", "320", "original"),
    ("opus", "original", "128"),
    ("opus", "128", "original"),
    ("aac.m4a", "original", "128"),
    ("aac.m4a", "128", "original"),
]
# Off any codec frame or block boundary.
SPLICE_SECONDS = 2.3
# An MP3 encoder's first few milliseconds miss the source by up to about -60 dBFS, at every start and
# seek alike; below this a join needs no crossfade.
SPLICE_START_ERROR = 1e-3


def _stream_audio(tools, source: Path, rate: int, codecs: frozenset[str], quality: str, start: int, work: Path):
    stream, payload = _read_stream(_open_command(source, start, rate), quality=quality, codecs=codecs)
    decoded = _web_decode(tools, stream.codec, payload, work)
    return stream.codec, decoded[stream.skip_frames:stream.skip_frames + stream.total_frames]


def _rms_error(samples: array, reference: array, start: int, length: int) -> float:
    span = range(start, start + length)
    return (sum((samples[index] - reference[index]) ** 2 for index in span) / length) ** 0.5


@pytest.mark.parametrize("suffix, before, after", SPLICE_STEPS)
def test_a_step_switch_joins_the_two_streams_on_the_exact_splice_sample(tools, tmp_path, suffix, before, after):
    ffmpeg, _node = tools
    rate, own_codec, encoding = SPLICE_SOURCES[suffix]
    source = tmp_path / f"source.{suffix}"
    _generate_tones(ffmpeg, source, rate, *encoding)
    reference = _reference(ffmpeg, source)
    codecs = frozenset({"mp3", "flac", *((own_codec,) if own_codec else ())})
    splice = int(rate * SPLICE_SECONDS) + 37
    first_codec, first = _stream_audio(tools, source, rate, codecs, before, 0, tmp_path)
    second_codec, second = _stream_audio(tools, source, rate, codecs, after, splice, tmp_path)
    assert (first_codec == "mp3") == (before != "original") and (second_codec == "mp3") == (after != "original")
    joined = first[:splice] + second
    label = f"{suffix} {before}->{after}"
    # As every transcode of an AAC file: a header's length may overshoot by its priming, padded silent.
    overshoot = 2_112 if suffix == "aac.m4a" and second_codec == "mp3" else 0
    assert 0 <= len(joined) - len(reference) <= overshoot, f"{label}: eaten or extra samples"
    # Each side of the join is on its source sample: lag 0 matches the source best.
    for side, start in (("before", splice - 1_024), ("after", splice)):
        span = range(start, start + 1_024)
        energy = sum(reference[index] ** 2 for index in span)
        lags = {lag: sum(joined[index] * reference[index + lag] for index in span) / energy for lag in range(-3, 4)}
        assert max(lags, key=lags.get) == 0 and lags[0] > 0.9, f"{label} {side} the splice: {lags}"
    # The join is no further from the source than either step is a second away from it: no click.
    near = _rms_error(joined, reference, splice - 256, 512)
    away = max(
        _rms_error(joined, reference, splice - rate, 512),
        _rms_error(joined, reference, splice + rate, 512),
    )
    assert near <= max(away * 1.5, SPLICE_START_ERROR), f"{label}: the join is off by {near}, elsewhere {away}"


# An MP3 encoder starts cold: its first milliseconds miss the source by far more than the rest of its
# stream (FFmpeg 9.0.2's LAME by more than SPLICE_START_ERROR). A step opened mid-song is encoded from
# a little earlier and the client skips that pre-roll with the encoder delay, so from its first kept
# sample it is as close to the source as a second later, as the join of a step switch needs.
@pytest.mark.parametrize("suffix, quality", [("flac", "320"), ("flac", "128"), ("opus", "320"), ("aac.m4a", "320")])
def test_an_mp3_step_opened_mid_song_is_as_close_to_the_source_from_its_first_kept_sample(
    tools, tmp_path, suffix, quality
):
    ffmpeg, _node = tools
    rate, _own_codec, encoding = SPLICE_SOURCES[suffix]
    source = tmp_path / f"source.{suffix}"
    _generate_tones(ffmpeg, source, rate, *encoding)
    start = int(rate * SPLICE_SECONDS) + 37
    reference = _reference(ffmpeg, source)[start:]
    codec, audio = _stream_audio(tools, source, rate, frozenset({"mp3", "flac"}), quality, start, tmp_path)
    assert codec == "mp3"
    first = _rms_error(audio, reference, 0, 256)
    later = _rms_error(audio, reference, rate, 256)
    assert first <= later * 1.5, f"{suffix} at {quality} opened at {start}: first samples off by {first}, a second later {later}"
