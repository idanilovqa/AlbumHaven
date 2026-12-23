"""Converting an approved album's audio (music_app/services/audio_conversion.py) on samples made in the test: tones
encoded by FFmpeg, a DSD64 stream modulated here, a CD image written by lossless_formats_testing. Nothing is
downloaded and no owner media is read."""
from __future__ import annotations

import hashlib
import math
import struct
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services import audio_conversion
from music_app.services.audio_conversion import (
    FLAC, FLOAT_AUDIO, MP3, NOT_ENOUGH_SPACE, SOURCE_CHANGED, ConversionPlan, Part, SourceFile, convert_album,
    temp_path)
from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable
from music_app.services.one_file_levels_postgres import file_identity
from tests.py.lossless_formats_testing import ImageTrack, wrap_in_iso_image, write_cd_image

FFMPEG = resolve_ffmpeg_executable()
pytestmark = pytest.mark.skipif(not FFMPEG, reason="the conversion tests need ffmpeg")


def _png() -> bytes:
    """A valid 1x1 PNG, made here."""
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\x10\x80\x40")) + chunk(b"IEND", b""))


COVER = _png()


def _encode(path: Path, *, seconds: float, rate: int = 44100, sample_format: str = "s16p", bits: int | None = None,
            codec: str = "wavpack", tones=(330, 440, 262)) -> Path:
    """Songs of ``seconds`` each, one tone per song, back to back in one file."""
    parts = "".join(f"sine=frequency={tone}:duration={seconds}:sample_rate={rate}[t{n}];"
                    for n, tone in enumerate(tones))
    graph = parts + "".join(f"[t{n}]" for n in range(len(tones))) + f"concat=n={len(tones)}:v=0:a=1,volume=0.5[a]"
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-filter_complex", graph, "-map", "[a]",
                    "-ac", "2", "-sample_fmt", sample_format, *(["-bits_per_raw_sample", str(bits)] if bits else []),
                    "-c:a", codec, str(path)], check=True, capture_output=True, timeout=120)
    return path


def _plan(tmp_path: Path, sources: list[Path], parts: list[tuple[int, int, int | None]], target: str = FLAC,
          *, cover: bytes | None = COVER) -> ConversionPlan:
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    return ConversionPlan(
        step_id="step7", target=target, cover=cover,
        sources=[SourceFile(path, file_identity(path)) for path in sources],
        parts=[Part(index, start, end, out / f"{number:02d} - Kale Ensemble Song {number}.{target}",
                    {"title": f"Song {number}", "artist": "Kale Ensemble", "album": "Saltwind",
                     "tracknumber": str(number), "MUSICBRAINZ_ALBUMID": "00000000-0000-4000-8000-000000000007"})
               for number, (index, start, end) in enumerate(parts, start=1)])


def _pcm(path: Path, raw: str = "s16le", *extra: str) -> bytes:
    from music_app.services.playback_own_lossless import ffmpeg_input_arguments

    return subprocess.run([FFMPEG, "-hide_banner", "-v", "error", *ffmpeg_input_arguments(path), *extra, "-f", raw,
                           "-"], check=True, capture_output=True, timeout=120).stdout


def _tags(path: Path):
    from mutagen import File

    return File(path)


def _assert_nothing_written(tmp_path: Path) -> None:
    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == []


def test_a_one_file_album_becomes_flac_parts_that_join_into_the_source_sample_for_sample(tmp_path):
    source = _encode(tmp_path / "Saltwind.wv", seconds=4)
    before = source.read_bytes()

    result = convert_album(_plan(tmp_path, [source], [(0, 0, 300), (0, 300, 600), (0, 600, None)]),
                           ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    assert [(part.format, part.sample_rate, part.bit_depth) for part in result.parts] == [(FLAC, 44100, 16)] * 3
    assert [part.duration_ms for part in result.parts] == [4000, 4000, 4000]
    assert [(part.source_index, part.start_frame, part.end_frame) for part in result.parts] == [
        (0, 0, 300), (0, 300, 600), (0, 600, None)]
    # Under their temporary names, never renamed; the original as it was.
    assert [part.temp_path.name for part in result.parts] == [f".album-haven-convert-step7-{n}.flac" for n in (1, 2, 3)]
    assert not any(part.final_path.exists() for part in result.parts)
    assert source.read_bytes() == before
    assert b"".join(_pcm(part.temp_path) for part in result.parts) == _pcm(source)
    for part in result.parts:
        assert part.identity == file_identity(part.temp_path) and part.size_bytes == part.temp_path.stat().st_size
        tags = _tags(part.temp_path)
        assert tags["title"] == [f"Song {part.temp_path.name[-6]}"] and tags["musicbrainz_albumid"]
        assert [picture.data for picture in tags.pictures] == [COVER], "the cover on every part"
    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == [part.temp_path.name for part in result.parts]


def test_flac_keeps_a_24_bit_96_khz_sources_rate_and_depth(tmp_path):
    source = _encode(tmp_path / "Saltwind.wv", seconds=1, rate=96000, sample_format="s32p", bits=24)

    result = convert_album(_plan(tmp_path, [source], [(0, 0, 75), (0, 75, None)]), ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    assert [(part.sample_rate, part.bit_depth) for part in result.parts] == [(96000, 24), (96000, 24)]
    assert _tags(result.parts[0].temp_path).info.bits_per_sample == 24
    assert b"".join(_pcm(part.temp_path, "s32le") for part in result.parts) == _pcm(source, "s32le")


def test_flac_keeps_32_bit_integer_audio_at_32_bits(tmp_path):
    source = _encode(tmp_path / "Saltwind.wv", seconds=1, sample_format="s32p", tones=(330,))

    result = convert_album(_plan(tmp_path, [source], [(0, 0, None)]), ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    assert (result.parts[0].bit_depth, _tags(result.parts[0].temp_path).info.bits_per_sample) == (32, 32)
    assert _pcm(result.parts[0].temp_path, "s32le") == _pcm(source, "s32le")


def test_a_disc_image_holding_wavpack_and_a_cd_image_are_converted_from_their_audio(tmp_path):
    image = wrap_in_iso_image(_encode(tmp_path / "stream.wv", seconds=2), tmp_path / "Saltwind.iso.wv")
    cd = write_cd_image(tmp_path / "cd", "Hollow Pines", [ImageTrack(150), ImageTrack(150)])

    from_image = convert_album(_plan(tmp_path, [image], [(0, 0, 150), (0, 150, None)]), ffmpeg_executable=FFMPEG)
    assert from_image.ok, from_image.reason
    assert b"".join(_pcm(part.temp_path) for part in from_image.parts) == _pcm(image)
    for part in from_image.parts:
        part.temp_path.unlink()

    from_cd = convert_album(_plan(tmp_path, [cd], [(0, 0, 150), (0, 150, None)]), ffmpeg_executable=FFMPEG)
    assert from_cd.ok, from_cd.reason
    assert [part.duration_ms for part in from_cd.parts] == [2000, 2000]
    assert b"".join(_pcm(part.temp_path) for part in from_cd.parts) == _pcm(cd)


def test_an_album_in_separate_files_becomes_one_part_per_file(tmp_path):
    sources = [_encode(tmp_path / f"0{n} Song.tta", seconds=1, codec="tta", sample_format="s16", tones=(220 * n,)) for n in (1, 2)]

    result = convert_album(_plan(tmp_path, sources, [(0, 0, None), (1, 0, None)]), ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    assert [part.source_index for part in result.parts] == [0, 1]
    assert [_pcm(part.temp_path) for part in result.parts] == [_pcm(source) for source in sources]


def test_mp3_parts_are_320_kbps_and_each_as_long_as_its_segment(tmp_path):
    source = _encode(tmp_path / "Saltwind.wv", seconds=4)

    result = convert_album(_plan(tmp_path, [source], [(0, 0, 300), (0, 300, 600), (0, 600, None)], MP3),
                           ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    assert [(part.format, part.sample_rate, part.bit_depth) for part in result.parts] == [(MP3, 44100, None)] * 3
    for part in result.parts:
        tags = _tags(part.temp_path)
        # Decoded through its Xing/LAME header: its own segment, within one MP3 frame (26 ms).
        assert tags.info.bitrate == 320000 and abs(part.duration_ms - 4000) <= 26
        assert tags.tags.version[:2] == (2, 4) and tags["TIT2"].text[0].startswith("Song ")
        assert [frame.data for frame in tags.tags.getall("APIC")] == [COVER]


def _dsf(path: Path, *, seconds: float, frequency: float, amplitude: float, rate: int = 2_822_400) -> Path:
    """A stereo DSD stream of a tone, modulated here by a second-order sigma-delta loop: a DSF file, LSB first."""
    count = round(seconds * rate)
    count -= count % 8
    bits, first, second = bytearray(count // 8), 0.0, 0.0
    step = 2 * math.pi * frequency / rate
    for index in range(count):
        first += amplitude * math.sin(step * index) - (1.0 if second >= 0 else -1.0)
        second += first - (1.0 if second >= 0 else -1.0)
        if second >= 0:
            bits[index >> 3] |= 1 << (index & 7)
    block = 4096
    channel = bytes(bits) + b"\x69" * (-len(bits) % block)
    data = b"".join(channel[at:at + block] * 2 for at in range(0, len(channel), block))
    fmt = struct.pack("<4sQIIIIIIQII", b"fmt ", 52, 1, 0, 2, 2, rate, 1, count, block, 0)
    body = fmt + struct.pack("<4sQ", b"data", 12 + len(data)) + data
    path.write_bytes(struct.pack("<4sQQQ", b"DSD ", 28, 28 + len(body), 0) + body)
    return path


def _tone(pcm: bytes, rate: int) -> tuple[float, float]:
    """The strongest frequency (zero crossings) and RMS of a 32-bit stereo PCM's left channel, full scale 1."""
    samples = struct.unpack(f"<{len(pcm) // 4}i", pcm)[0::2]
    samples = samples[len(samples) // 10:-len(samples) // 10]
    crossings = sum(1 for left, right in zip(samples, samples[1:]) if left < 0 <= right)
    rms = math.sqrt(sum((value / 2**31) ** 2 for value in samples) / len(samples))
    return crossings * rate / len(samples), rms


def test_dsd64_becomes_24_bit_176_4_khz_flac_at_its_own_pitch_and_level(tmp_path):
    source = _dsf(tmp_path / "Saltwind.dsf", seconds=0.4, frequency=1000, amplitude=0.5)

    result = convert_album(_plan(tmp_path, [source], [(0, 0, 15), (0, 15, None)], cover=None),
                           ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    assert [(part.sample_rate, part.bit_depth) for part in result.parts] == [(176400, 24), (176400, 24)]
    assert _tags(result.parts[0].temp_path).info.sample_rate == 176400
    frequency, rms = _tone(_pcm(result.parts[1].temp_path, "s32le"), 176400)
    assert abs(frequency - 1000) < 15
    # No volume change: FFmpeg's own DSD decode, resampled to half its rate, keeps the tone's level.
    _f, decoded = _tone(_pcm(source, "s32le", "-af", "aresample=176400:resampler=soxr"), 176400)
    assert abs(20 * math.log10(rms / decoded)) < 0.1


def test_floating_point_audio_is_refused_with_a_readable_reason_and_nothing_is_written(tmp_path):
    source = _encode(tmp_path / "Saltwind.wav", seconds=1, sample_format="flt", codec="pcm_f32le")

    result = convert_album(_plan(tmp_path, [source], [(0, 0, None)]), ffmpeg_executable=FFMPEG)

    assert (result.ok, result.reason, result.parts) == (False, FLOAT_AUDIO, ())
    _assert_nothing_written(tmp_path)


def test_an_existing_final_path_a_changed_source_or_too_little_space_refuses_before_anything_is_written(tmp_path):
    source = _encode(tmp_path / "Saltwind.wv", seconds=1)
    plan = _plan(tmp_path, [source], [(0, 0, 30), (0, 30, None)])

    plan.parts[1].final_path.write_bytes(b"someone else's")
    taken = convert_album(plan, ffmpeg_executable=FFMPEG)
    assert not taken.ok and plan.parts[1].final_path.name in taken.reason
    plan.parts[1].final_path.unlink()

    full = convert_album(plan, ffmpeg_executable=FFMPEG, disk_usage=lambda _folder: SimpleNamespace(free=1 << 20))
    assert (full.ok, full.reason) == (False, NOT_ENOUGH_SPACE)

    source.write_bytes(source.read_bytes() + b"\0")
    changed = convert_album(plan, ffmpeg_executable=FFMPEG)
    assert (changed.ok, changed.reason) == (False, SOURCE_CHANGED)
    _assert_nothing_written(tmp_path)


def test_parts_that_do_not_match_the_source_are_all_removed(tmp_path, monkeypatch):
    source = _encode(tmp_path / "Saltwind.wv", seconds=1)
    real = audio_conversion._digest

    def wrong(command, bits, into=None):
        digest = real(command, bits, into)
        return hashlib.sha256(b"not the source") if into is None else digest

    monkeypatch.setattr(audio_conversion, "_digest", wrong)
    result = convert_album(_plan(tmp_path, [source], [(0, 0, 30), (0, 30, None)]), ffmpeg_executable=FFMPEG)

    assert (result.ok, result.reason) == (False, audio_conversion.NOT_PROVEN)
    _assert_nothing_written(tmp_path)


def test_a_parts_temporary_name_is_its_steps_and_its_place_next_to_the_final_path(tmp_path):
    final = tmp_path / "01 - Song.flac"
    assert temp_path("step9", 3, final) == tmp_path / ".album-haven-convert-step9-3.flac"
