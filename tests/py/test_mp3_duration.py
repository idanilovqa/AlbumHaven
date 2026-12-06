"""LIB-010: the stored length of an MP3 is its real full length; a truncated file is marked incomplete.

Owner decisions (2026-12-05): option A refined as A2 (trust an agreeing header with no read; sample a
header-less file and walk it only when its frames change bitrate), and "full length if full length of data
signal is present, otherwise - expected full length with a PF label": a file shorter than its header says
keeps the header's full length and is marked audio_incomplete with its decoded length.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from mutagen.id3 import ID3, TALB, TIT2, TLEN

from music_app.services.metadata import read_tags
from music_app.services.mp3_duration import verified_mp3_seconds

SAMPLES_PER_FRAME = 1152
RATE = 44_100
# MPEG-1 Layer III, 44.1 kHz, joint stereo, no padding: 128 kbps frames are 417 bytes, 320 kbps 1044.
FRAME_128 = bytes.fromhex("fffb9044") + bytes(417 - 4)
FRAME_320 = bytes.fromhex("fffbe044") + bytes(1044 - 4)


def _xing_frame(frames: int, audio_bytes: int) -> bytes:
    frame = bytearray(FRAME_128)
    frame[36:40] = b"Xing"
    frame[40:44] = (3).to_bytes(4, "big")  # frames and bytes fields present
    frame[44:48] = frames.to_bytes(4, "big")
    frame[48:52] = audio_bytes.to_bytes(4, "big")
    return bytes(frame)


def _write(path: Path, audio: bytes, *, tlen_ms: int | None = None) -> Path:
    path.write_bytes(audio)
    tags = ID3()
    tags.add(TALB(encoding=3, text=["LIB-010 Album"]))
    tags.add(TIT2(encoding=3, text=["LIB-010 Song"]))
    if tlen_ms is not None:
        tags.add(TLEN(encoding=3, text=[str(tlen_ms)]))
    tags.save(path)
    return path


def _seconds(frames: int) -> float:
    return frames * SAMPLES_PER_FRAME / RATE


def test_a_header_that_agrees_with_the_file_is_trusted_without_a_walk(tmp_path):
    audio = FRAME_128 * 400
    path = _write(tmp_path / "agrees.mp3", _xing_frame(400, len(audio) + 417) + audio)
    with path.open("rb") as handle:
        assert verified_mp3_seconds(handle) is None
    assert read_tags(path)["duration_seconds"] == int(_seconds(400))


def test_a_truncated_file_keeps_its_expected_full_length_and_is_marked_incomplete(tmp_path):
    full = FRAME_128 * 800
    path = _write(tmp_path / "truncated.mp3", _xing_frame(800, len(full) + 417) + full[: len(full) // 2])
    with path.open("rb") as handle:
        assert verified_mp3_seconds(handle) == pytest.approx(_seconds(400), abs=0.05)  # the audio present
    tags = read_tags(path)
    assert tags["duration_seconds"] == int(_seconds(800))  # the expected full length
    assert tags["audio_incomplete"] is True
    assert tags["decoded_duration_seconds"] == int(_seconds(400))


def test_a_vbr_file_without_a_header_is_walked_to_its_real_length(tmp_path):
    # The first frame's 320 kbps would make a bitrate estimate far too short.
    audio = FRAME_320 + (FRAME_128 * 3 + FRAME_320) * 200
    path = _write(tmp_path / "vbr-no-header.mp3", audio)
    with path.open("rb") as handle:
        assert verified_mp3_seconds(handle) == pytest.approx(_seconds(801), abs=0.05)
    assert read_tags(path)["duration_seconds"] == int(_seconds(801))


def test_a_wrong_length_tag_never_changes_the_stored_length(tmp_path):
    audio = FRAME_128 * 400
    path = _write(tmp_path / "tlen.mp3", _xing_frame(400, len(audio) + 417) + audio, tlen_ms=205_000)
    assert read_tags(path)["duration_seconds"] == int(_seconds(400))


def test_trailing_tags_are_not_counted_as_audio(tmp_path):
    audio = FRAME_128 * 300
    path = _write(tmp_path / "id3v1.mp3", audio)
    with path.open("ab") as handle:
        handle.write(b"TAG" + bytes(125))
    with path.open("rb") as handle:
        assert verified_mp3_seconds(handle) == pytest.approx(_seconds(300), abs=0.05)


def _info_frame(frames: int, audio_bytes: int) -> bytes:
    frame = bytearray(_xing_frame(frames, audio_bytes))
    frame[36:40] = b"Info"  # the LAME CBR header: mutagen reads its bitrate mode, so no walk is needed
    return bytes(frame)


def test_a_file_whose_header_agrees_is_never_walked(tmp_path, monkeypatch):
    import music_app.services.mp3_duration as mp3_duration

    audio = FRAME_128 * 400
    path = _write(tmp_path / "info.mp3", _info_frame(400, len(audio) + 417) + audio)
    monkeypatch.setattr(mp3_duration, "verified_mp3_seconds", lambda _handle: pytest.fail("a trusted header was walked"))
    assert read_tags(path)["duration_seconds"] == int(_seconds(400))


def test_a_truncated_file_with_an_info_header_is_walked_and_marked_incomplete(tmp_path):
    full = FRAME_128 * 800
    path = _write(tmp_path / "info-truncated.mp3", _info_frame(800, len(full) + 417) + full[: len(full) // 2])
    tags = read_tags(path)
    assert (tags["duration_seconds"], tags["audio_incomplete"], tags["decoded_duration_seconds"]) == (
        int(_seconds(800)), True, int(_seconds(400)))


def test_a_complete_file_is_never_marked_incomplete(tmp_path):
    audio = FRAME_128 * 400
    for name, data in [("agrees.mp3", _info_frame(400, len(audio) + 417) + audio), ("cbr.mp3", audio),
                       ("vbr.mp3", FRAME_320 + (FRAME_128 * 3 + FRAME_320) * 100)]:
        tags = read_tags(_write(tmp_path / name, data))
        assert "audio_incomplete" not in tags and "decoded_duration_seconds" not in tags


class _CountingSource:
    """A read-only file view that counts the bytes read through it."""

    def __init__(self, path: Path):
        self._handle = path.open("rb")
        self.bytes_read = 0

    def read(self, size: int = -1) -> bytes:
        data = self._handle.read(size)
        self.bytes_read += len(data)
        return data

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._handle.seek(offset, whence)

    def close(self) -> None:
        self._handle.close()


def _a2_decision(path: Path, monkeypatch) -> tuple[float | None, int, list[int]]:
    """real_mp3_length on the file (its stored length or None), the bytes read deciding and the walks made."""
    from mutagen.mp3 import MP3

    import music_app.services.mp3_duration as mp3_duration

    walks: list[int] = []
    real_walk = mp3_duration.verified_mp3_seconds
    monkeypatch.setattr(mp3_duration, "verified_mp3_seconds", lambda handle: walks.append(1) or real_walk(handle))
    info = MP3(path).info
    source = _CountingSource(path)
    try:
        with path.open("rb") as handle:
            result, incomplete, _decoded = mp3_duration.real_mp3_length(info, source, handle)
            assert incomplete is False
    finally:
        source.close()
    return result, source.bytes_read, walks


@pytest.mark.parametrize("truncated", [False, True], ids=["whole", "truncated mid-frame"])
def test_a2_a_cbr_file_without_a_header_keeps_its_size_based_length_reading_only_the_sample_windows(tmp_path, monkeypatch, truncated):
    audio = FRAME_128 * 4000
    if truncated:
        audio = audio[: len(audio) // 2 + 100]
    path = _write(tmp_path / "cbr-no-header.mp3", audio)
    result, bytes_read, walks = _a2_decision(path, monkeypatch)
    assert result is None and walks == []
    # One frame to look for a header, then eight 4 KB windows: nothing near the whole file.
    assert bytes_read <= 1441 + 8 * 4096
    frames = 2000 if truncated else 4000
    with path.open("rb") as handle:
        assert verified_mp3_seconds(handle) == pytest.approx(_seconds(frames), abs=0.05)  # the decode
    assert read_tags(path)["duration_seconds"] == int(_seconds(frames))


def test_a2_a_vbr_file_without_a_header_is_still_walked(tmp_path, monkeypatch):
    audio = FRAME_320 + (FRAME_128 * 3 + FRAME_320) * 1000
    path = _write(tmp_path / "vbr-no-header.mp3", audio)
    result, _bytes_read, walks = _a2_decision(path, monkeypatch)
    assert walks == [1]
    assert result == pytest.approx(_seconds(4001), abs=0.05)
    assert read_tags(path)["duration_seconds"] == int(_seconds(4001))


def test_a2_known_limit_a_vbr_file_whose_every_sample_window_shares_one_bitrate_keeps_the_estimate(tmp_path, monkeypatch):
    """A header-less VBR file whose one higher-bitrate stretch falls between all eight windows.

    The sample cannot tell it from CBR, so mutagen's size-based estimate stays: 106.2 s for 104.5 s of audio
    here (the 50 frames of 320 kbps are counted as 128 kbps time). Eight windows instead of three make this
    need every window to land on one bitrate; LAME and most encoders write a Xing header for VBR, which is
    checked exactly.
    """
    from mutagen.mp3 import MP3

    import music_app.services.mp3_duration as mp3_duration

    audio = FRAME_128 * 2100 + FRAME_320 * 50 + FRAME_128 * 1850
    path = _write(tmp_path / "vbr-between-windows.mp3", audio)
    info = MP3(path).info
    burst_start = info.frame_offset + 2100 * 417
    burst_end = burst_start + 50 * 1044
    windows = [(start, start + 4096) for start in mp3_duration.sample_positions(info.frame_offset, path.stat().st_size)]
    assert all(end <= burst_start or start >= burst_end for start, end in windows), "the stretch lies between windows"
    result, _bytes_read, walks = _a2_decision(path, monkeypatch)
    assert result is None and walks == []
    with path.open("rb") as handle:
        decoded = verified_mp3_seconds(handle)
    assert decoded == pytest.approx(_seconds(4000), abs=0.05)
    assert info.length == pytest.approx(106.2, abs=0.1)
    assert decoded == pytest.approx(104.5, abs=0.1)
    assert read_tags(path)["duration_seconds"] == int(info.length)
