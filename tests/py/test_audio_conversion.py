"""Converting an approved album's audio (music_app/services/audio_conversion.py) on samples made in the test: tones
encoded by FFmpeg, a DSD64 stream modulated here, a CD image written by lossless_formats_testing. Nothing is
downloaded and no owner media is read."""
from __future__ import annotations

import hashlib
import math
import os
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services import audio_conversion
from music_app.services.audio_conversion import (
    DAMAGED_AUDIO, DSD_TOO_FAST, FLAC, FLOAT_AUDIO, MP3, NOT_ENOUGH_SPACE, SOURCE_CHANGED, UNCOVERED_AUDIO,
    ConversionPlan, ConversionRefused, Part, SourceFile, convert_album, temp_path)
from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable
from music_app.services.one_file_levels_postgres import file_identity
from tests.py.lossless_formats_testing import ImageTrack, wrap_in_iso_image, write_cd_image, write_dsd_wavpack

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
    _f, decoded = _tone(_pcm(source, "s32le", "-af", "aresample=176400"), 176400)
    assert abs(20 * math.log10(rms / decoded)) < 0.1


def _bundled_ffmpeg() -> str | None:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


@pytest.mark.skipif(not _bundled_ffmpeg(), reason="the bundled FFmpeg (imageio-ffmpeg) is not installed")
def test_dsd_becomes_flac_with_the_bundled_ffmpeg_which_has_no_soxr(tmp_path):
    # The app's own FFmpeg is an "essentials" build: the soxr resampler is not in it.
    source = _dsf(tmp_path / "Saltwind.dsf", seconds=0.4, frequency=1000, amplitude=0.5)

    result = convert_album(_plan(tmp_path, [source], [(0, 0, 15), (0, 15, None)], cover=None),
                           ffmpeg_executable=_bundled_ffmpeg())

    assert result.ok, result.reason
    frequency, _rms = _tone(_pcm(result.parts[1].temp_path, "s32le"), 176400)
    assert abs(frequency - 1000) < 15


def test_a_refused_run_logs_ffmpegs_own_line_without_the_files_path(tmp_path, monkeypatch, caplog):
    source = _encode(tmp_path / "Saltwind.wv", seconds=1)
    real_output = audio_conversion._output
    monkeypatch.setattr(audio_conversion, "_output", lambda plan, audio: (
        lambda found: (found[0], found[1], ["aresample=44100:resampler=nonexistent"], found[3]))(
            real_output(plan, audio)))

    with caplog.at_level("WARNING", logger=audio_conversion.__name__):
        result = convert_album(_plan(tmp_path, [source], [(0, 0, None)]), ffmpeg_executable=FFMPEG)

    assert result.code == "not_read"
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "resampl" in logged.lower()
    assert str(tmp_path) not in logged and "Saltwind" not in logged


def test_floating_point_audio_is_refused_with_a_readable_reason_and_nothing_is_written(tmp_path):
    source = _encode(tmp_path / "Saltwind.wav", seconds=1, sample_format="flt", codec="pcm_f32le")

    result = convert_album(_plan(tmp_path, [source], [(0, 0, None)]), ffmpeg_executable=FFMPEG)

    assert (result.ok, result.code, result.reason, result.parts) == (False, "float_audio", FLOAT_AUDIO, ())
    _assert_nothing_written(tmp_path)


def test_an_existing_final_path_a_changed_source_or_too_little_space_refuses_before_anything_is_written(tmp_path):
    source = _encode(tmp_path / "Saltwind.wv", seconds=1)
    plan = _plan(tmp_path, [source], [(0, 0, 30), (0, 30, None)])

    plan.parts[1].final_path.write_bytes(b"someone else's")
    taken = convert_album(plan, ffmpeg_executable=FFMPEG)
    assert not taken.ok and plan.parts[1].final_path.name in taken.reason
    plan.parts[1].final_path.unlink()

    full = convert_album(plan, ffmpeg_executable=FFMPEG, disk_usage=lambda _folder: SimpleNamespace(free=1 << 20))
    assert (full.ok, full.code, full.reason) == (False, "not_enough_space", NOT_ENOUGH_SPACE)

    source.write_bytes(source.read_bytes() + b"\0")
    changed = convert_album(plan, ffmpeg_executable=FFMPEG)
    # A stable code beside the sentence: the Edits Queue clears the approval on exactly this case.
    assert (changed.ok, changed.code, changed.reason) == (
        False, "source_changed", "Saltwind.wv changed after it was approved, so nothing was written. Approve it again.")
    assert SOURCE_CHANGED == "source_changed"
    _assert_nothing_written(tmp_path)


def test_parts_that_do_not_match_the_source_are_all_removed(tmp_path, monkeypatch):
    source = _encode(tmp_path / "Saltwind.wv", seconds=1)
    real = audio_conversion._digest

    calls = []

    def wrong(command, bits, digest):
        calls.append(command)
        # The source's checksum is the first: it is fed something else than its audio.
        return real(command, bits, hashlib.sha256() if len(calls) == 1 else digest)

    monkeypatch.setattr(audio_conversion, "_digest", wrong)
    result = convert_album(_plan(tmp_path, [source], [(0, 0, 30), (0, 30, None)]), ffmpeg_executable=FFMPEG)

    assert (result.ok, result.reason) == (False, audio_conversion.NOT_PROVEN)
    _assert_nothing_written(tmp_path)


def test_a_parts_temporary_name_is_its_steps_and_its_place_next_to_the_final_path(tmp_path):
    final = tmp_path / "01 - Song.flac"
    assert temp_path("step9", 3, final) == tmp_path / ".album-haven-convert-step9-3.flac"


def test_audio_before_the_first_part_or_after_the_last_is_refused_never_left_out_silently(tmp_path):
    source = _encode(tmp_path / "Saltwind.wv", seconds=1)

    # Audio before track 1's INDEX 01 that no part holds, and a last part ending before the file does.
    late_start = convert_album(_plan(tmp_path, [source], [(0, 15, 75), (0, 75, None)]), ffmpeg_executable=FFMPEG)
    early_end = convert_album(_plan(tmp_path, [source], [(0, 0, 75), (0, 75, 150)]), ffmpeg_executable=FFMPEG)

    assert (late_start.ok, late_start.reason) == (False, UNCOVERED_AUDIO)
    assert (early_end.ok, early_end.reason) == (False, UNCOVERED_AUDIO)
    _assert_nothing_written(tmp_path)


def test_an_album_of_sixty_songs_with_long_tags_is_converted_and_keeps_every_value_of_a_tag(tmp_path):
    # Sixty songs, each with a long comment: far past Windows' 32,767-character command line if they rode on it.
    # Sixty songs of a fifth of a second each: what costs is a run per song, not the audio's length.
    source = _encode(tmp_path / "Saltwind.wv", seconds=1.2, tones=(220, 330, 440, 550, 660, 770, 880, 990, 1100, 1210))
    lyrics = "Fen Ash sings of salt and wind. " * 40
    plan = _plan(tmp_path, [source], [(0, 15 * n, 15 * (n + 1) if n < 59 else None) for n in range(60)], cover=None)
    plan = ConversionPlan(plan.step_id, plan.target, plan.sources, [
        Part(part.source_index, part.start_frame, part.end_frame, part.final_path,
             {**part.tags, "comment": lyrics, "artist": ["Mara Dune", "Fen Ash"]}) for part in plan.parts])

    result = convert_album(plan, ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    assert len(result.parts) == 60
    assert b"".join(_pcm(part.temp_path) for part in result.parts) == _pcm(source)
    tags = _tags(result.parts[59].temp_path)
    assert tags["artist"] == ["Mara Dune", "Fen Ash"], "two artists stay two values"
    assert tags["comment"] == [lyrics] and tags["title"] == ["Song 60"]


def test_mp3_parts_keep_every_value_of_a_tag(tmp_path):
    source = _encode(tmp_path / "Saltwind.wv", seconds=1, tones=(330,))
    plan = _plan(tmp_path, [source], [(0, 0, None)], MP3)
    plan = ConversionPlan(plan.step_id, plan.target, plan.sources, [
        Part(0, 0, None, plan.parts[0].final_path, {**plan.parts[0].tags, "artist": ["Mara Dune", "Fen Ash"]})],
        plan.cover)

    result = convert_album(plan, ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    tags = _tags(result.parts[0].temp_path)
    assert tags["TPE1"].text == ["Mara Dune", "Fen Ash"]
    assert tags["TXXX:MusicBrainz Album Id"].text == ["00000000-0000-4000-8000-000000000007"]


def test_parts_beyond_one_command_lines_length_are_written_in_several_runs_and_still_proven(tmp_path, monkeypatch):
    source = _encode(tmp_path / "Saltwind.wv", seconds=1)
    runs = []
    real = audio_conversion._run
    monkeypatch.setattr(audio_conversion, "_COMMAND_LIMIT", 1500)
    monkeypatch.setattr(audio_conversion, "_run", lambda command: (runs.append(len(" ".join(command))), real(command)))

    result = convert_album(_plan(tmp_path, [source], [(0, 15 * n, 15 * (n + 1) if n < 11 else None)
                                                      for n in range(12)]), ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    assert len(runs) > 1 and max(runs) <= 1500
    assert b"".join(_pcm(part.temp_path) for part in result.parts) == _pcm(source)


def _run_bounded(target, seconds: float):
    done = threading.Thread(target=target, daemon=True)
    done.start()
    done.join(seconds)
    return not done.is_alive()


def test_ffmpegs_error_messages_never_stall_its_audio_and_a_run_has_a_time_limit(monkeypatch):
    # Half a megabyte of messages before any audio: a pipe read only after the audio fills and both sides wait.
    noisy = [sys.executable, "-c", "import sys; sys.stderr.write('e' * 500000); sys.stderr.flush();"
                                   " sys.stdout.buffer.write(bytes(8))"]
    outcome = []

    def stream():
        try:
            audio_conversion._stream(noisy, lambda _chunk: None)
        except ConversionRefused as refusal:
            outcome.append(str(refusal))

    assert _run_bounded(stream, 30), "the messages are drained beside the audio"
    assert outcome == [audio_conversion.NOT_PROVEN], "and they still refuse"

    monkeypatch.setattr(audio_conversion, "_TIMEOUT_SECONDS", 1)
    hung = [sys.executable, "-c", "import time; time.sleep(60)"]
    started = time.monotonic()
    with pytest.raises(ConversionRefused):
        audio_conversion._stream(hung, lambda _chunk: None)
    assert time.monotonic() - started < 15, "the whole run has a time limit"


def test_a_damaged_source_refuses_even_when_ffmpeg_ends_well(tmp_path):
    source = _encode(tmp_path / "Saltwind.wv", seconds=1)
    damaged = bytearray(source.read_bytes())
    for at in range(len(damaged) // 3, len(damaged) // 3 + 4000):
        damaged[at] ^= 0x5A
    source.write_bytes(bytes(damaged))

    result = convert_album(_plan(tmp_path, [source], [(0, 0, 75), (0, 75, 150), (0, 150, None)], MP3),
                           ffmpeg_executable=FFMPEG)

    assert (result.ok, result.code, result.reason) == (False, "damaged_audio", DAMAGED_AUDIO)
    _assert_nothing_written(tmp_path)


def test_free_space_is_added_up_per_drive_not_per_folder(tmp_path):
    source = _encode(tmp_path / "Saltwind.wv", seconds=2, tones=(330,))
    plan = _plan(tmp_path, [source], [(0, 0, 75), (0, 75, None)])
    (tmp_path / "Disc 2").mkdir()
    plan = ConversionPlan(plan.step_id, plan.target, plan.sources, [
        plan.parts[0], Part(0, 75, None, tmp_path / "Disc 2" / "02 - Song 2.flac", plan.parts[1].tags)], plan.cover)
    # Room for one disc's one-second part with its margin, not for both: each folder alone would pass.
    one_part = 44100 * 2 * 2 + len(COVER) * 2 + audio_conversion._SPACE_MARGIN_BYTES

    result = convert_album(plan, ffmpeg_executable=FFMPEG, disk_usage=lambda _folder: SimpleNamespace(free=one_part))

    assert (result.ok, result.reason) == (False, NOT_ENOUGH_SPACE)
    _assert_nothing_written(tmp_path)


def test_the_parts_are_on_disk_before_the_call_reports_success(tmp_path, monkeypatch):
    source = _encode(tmp_path / "Saltwind.wv", seconds=1)
    flushed = []
    real = os.fsync
    monkeypatch.setattr(audio_conversion.os, "fsync", lambda fd: (flushed.append(os.fstat(fd).st_ino), real(fd)))

    result = convert_album(_plan(tmp_path, [source], [(0, 0, 30), (0, 30, None)]), ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    assert {part.temp_path.stat().st_ino for part in result.parts} <= set(flushed)


def test_every_ffmpeg_run_is_below_normal_priority(tmp_path, monkeypatch):
    source = _encode(tmp_path / "Saltwind.wv", seconds=1)
    started = []
    real = subprocess.Popen

    def recorded(command, *args, **kwargs):
        started.append((command, kwargs.get("creationflags", 0)))
        return real(command, *args, **kwargs)

    monkeypatch.setattr(audio_conversion.subprocess, "Popen", recorded)
    result = convert_album(_plan(tmp_path, [source], [(0, 0, 30), (0, 30, None)]), ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    assert started
    if os.name == "nt":
        assert all(flags & subprocess.BELOW_NORMAL_PRIORITY_CLASS for _command, flags in started)
    else:
        assert all(command[:3] == ["nice", "-n", "10"] for command, _flags in started)


def test_dsd256_is_refused_for_flac_with_a_readable_reason(tmp_path):
    # A hundredth of a second is DSD256 all the same: the refusal is decided by its rate.
    source = _dsf(tmp_path / "Saltwind.dsf", seconds=0.01, frequency=1000, amplitude=0.5, rate=11_289_600)

    result = convert_album(_plan(tmp_path, [source], [(0, 0, None)], cover=None), ffmpeg_executable=FFMPEG)

    assert (result.ok, result.reason) == (False, DSD_TOO_FAST)
    _assert_nothing_written(tmp_path)


@pytest.mark.parametrize(("target", "rate", "bits"), [(FLAC, 176400, 24), (MP3, 44100, None)])
def test_a_dsd_wavpack_disc_image_is_converted_as_dsd_not_refused_as_floating_point(tmp_path, target, rate, bits):
    # FFmpeg decodes DSD in WavPack under the codec "wavpack", as floating-point PCM: it is DSD all the same.
    image = wrap_in_iso_image(write_dsd_wavpack(tmp_path / "stream.wv", seconds=2), tmp_path / "Saltwind.iso.wv")

    result = convert_album(_plan(tmp_path, [image], [(0, 0, 75), (0, 75, None)], target, cover=None),
                           ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    assert [(part.sample_rate, part.bit_depth) for part in result.parts] == [(rate, bits)] * 2
    assert all(abs(part.duration_ms - 1000) <= 26 for part in result.parts)


# The tags the Edits Queue's split step passes for each song.
FULL_TAGS = {
    "title": "Song 1", "artist": ["Mara Dune", "Fen Ash"], "album": "Saltwind", "albumartist": "Kale Ensemble",
    "tracknumber": "1", "tracktotal": "12", "discnumber": "1/2", "date": "2024-03-01", "originaldate": "1998",
    "genre": "Folk", "comment": "Recorded at Hollow Pines.", "lyrics": "Salt and wind\nover Steel Gate",
    "musicbrainz_albumid": "00000000-0000-4000-8000-000000000007",
    "musicbrainz_releasegroupid": "00000000-0000-4000-8000-000000000008",
    "musicbrainz_trackid": "00000000-0000-4000-8000-000000000009",
    "musicbrainz_releasetrackid": "00000000-0000-4000-8000-00000000000a",
    "musicbrainz_artistid": ["00000000-0000-4000-8000-00000000000b", "00000000-0000-4000-8000-00000000000c"],
    "musicbrainz_albumartistid": "00000000-0000-4000-8000-00000000000d",
    # The original's album-wide tags the split step carries over, a custom one among them.
    "organization": "Amberline Records", "catalognumber": "AMB-007", "barcode": "0123456789012",
    "composer": ["Rhys Calloway", "Mara Dune"], "copyright": "Amberline Records", "albumartistsort": "Kale Ensemble",
    "compilation": "1", "media": "CD", "discogs_release_id": "4242",
}


def _one_song(tmp_path: Path, target: str, tags) -> ConversionPlan:
    source = _encode(tmp_path / "Saltwind.wv", seconds=0.2, tones=(330,))
    plan = _plan(tmp_path, [source], [(0, 0, None)], target, cover=None)
    return ConversionPlan(plan.step_id, target, plan.sources, [Part(0, 0, None, plan.parts[0].final_path, tags)])


def test_mp3_parts_keep_the_full_set_of_tags_the_split_step_passes(tmp_path):
    result = convert_album(_one_song(tmp_path, MP3, FULL_TAGS), ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    tags = _tags(result.parts[0].temp_path).tags
    assert tags["TPE1"].text == ["Mara Dune", "Fen Ash"] and tags["TIT2"].text == ["Song 1"]
    assert (tags["TRCK"].text, tags["TPOS"].text) == (["1/12"], ["1/2"]), "the totals ride with their numbers"
    assert (str(tags["TDRC"].text[0]), str(tags["TDOR"].text[0])) == ("2024-03-01", "1998")
    assert [frame.text for frame in tags.getall("COMM")] == [["Recorded at Hollow Pines."]]
    assert [frame.text for frame in tags.getall("USLT")] == ["Salt and wind\nover Steel Gate"]
    assert tags["TXXX:MusicBrainz Album Id"].text == ["00000000-0000-4000-8000-000000000007"]
    assert tags["TXXX:MusicBrainz Artist Id"].text == ["00000000-0000-4000-8000-00000000000b",
                                                       "00000000-0000-4000-8000-00000000000c"]
    assert tags["UFID:http://musicbrainz.org"].data == b"00000000-0000-4000-8000-000000000009"
    assert (tags["TPUB"].text, tags["TCOM"].text, tags["TMED"].text) == (
        ["Amberline Records"], ["Rhys Calloway", "Mara Dune"], ["CD"])
    assert tags["TXXX:discogs_release_id"].text == ["4242"], "a custom tag keeps its own name"
    from mutagen.easyid3 import EasyID3
    assert "comment" not in EasyID3.Get and "lyrics" not in EasyID3.Get, "the app's own EasyID3 keys are unchanged"


def test_flac_parts_keep_the_full_set_of_tags_the_split_step_passes(tmp_path):
    result = convert_album(_one_song(tmp_path, FLAC, FULL_TAGS), ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    tags = _tags(result.parts[0].temp_path)
    for name, value in FULL_TAGS.items():
        assert tags[name] == ([value] if isinstance(value, str) else value), name


def test_a_tag_a_part_cannot_keep_refuses_with_its_code(tmp_path):
    # A track's total has nowhere to go in ID3 without its number.
    result = convert_album(_one_song(tmp_path, MP3, {"title": "Song 1", "tracktotal": "12"}), ffmpeg_executable=FFMPEG)

    assert (result.ok, result.code) == (False, "tags_not_kept")
    _assert_nothing_written(tmp_path)


def test_the_tag_writer_and_flush_are_shared_with_the_split_steps_mp3_cut(tmp_path):
    from mutagen.id3 import APIC, ID3

    part = _encode(tmp_path / "cut.mp3", seconds=0.2, codec="libmp3lame", sample_format="s16p", tones=(330,))
    # The cut copies the original's frames, its cover among them: the writer leaves them alone.
    copied = ID3()
    copied.add(APIC(encoding=3, mime="image/png", type=3, desc="", data=COVER))
    copied.save(part)

    audio_conversion.write_tags(part, {"artist": ["Mara Dune", "Fen Ash"], "comment": "Recorded at Hollow Pines."})
    audio_conversion.flush(part)

    tags = _tags(part).tags
    assert tags["TPE1"].text == ["Mara Dune", "Fen Ash"]
    assert [frame.data for frame in tags.getall("APIC")] == [COVER]
    with pytest.raises(ConversionRefused) as refused:
        audio_conversion.write_tags(part, {"tracktotal": "12"})
    assert refused.value.code == "tags_not_kept", "a total without its number"


@pytest.mark.parametrize("target", [MP3, FLAC])
def test_a_custom_tag_is_kept_under_its_own_name_with_every_value(tmp_path, target):
    tags = {"title": "Song 1", "discogs_release_id": "4242", "occasion": ["Calm", "Bright"]}

    result = convert_album(_one_song(tmp_path, target, tags), ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    kept = _tags(result.parts[0].temp_path)
    if target == MP3:
        assert (kept.tags["TXXX:discogs_release_id"].text, kept.tags["TXXX:occasion"].text) == (
            ["4242"], ["Calm", "Bright"])
    else:
        assert (kept["discogs_release_id"], kept["occasion"]) == (["4242"], ["Calm", "Bright"])


def test_a_flac_tag_name_vorbis_cannot_hold_is_kept_under_the_nearest_name_it_can(tmp_path):
    # A Vorbis comment's name is ASCII from space to "}" without "=": "=" and "~" become "_", accents fall away.
    tags = {"title": "Song 1", "catalog=no": "AMB-007", "release~date": "1998", "café": "Saltwind"}

    result = convert_album(_one_song(tmp_path, FLAC, tags), ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    kept = _tags(result.parts[0].temp_path)
    assert (kept["catalog_no"], kept["release_date"], kept["cafe"]) == (["AMB-007"], ["1998"], ["Saltwind"])


def test_a_flac_tag_name_in_another_script_keeps_one_mark_per_letter_and_names_that_meet_keep_every_value(tmp_path):
    # Only combining marks fall away: each other letter Vorbis cannot hold stays a "_", so no name ends up empty.
    tags = {"title": "Song 1", "Лейбл": "Amberline", "レーベル": "Saltwind", "a=b": "first", "a_b": "second",
            "Жанр": ["Folk"], "Цвет": ["Amber"]}

    result = convert_album(_one_song(tmp_path, FLAC, tags), ffmpeg_executable=FFMPEG)

    assert result.ok, result.reason
    kept = _tags(result.parts[0].temp_path)
    assert kept["_____"] == ["Amberline"] and kept["____"] == ["Saltwind", "Folk", "Amber"]
    assert kept["a_b"] == ["first", "second"], "two names that meet keep both values"
