"""LIB-010: the stored length of an MP3 is its real audio length, not a wrong header's.

Owner decision (2026-12-05, option A): read the header and the file size; walk every frame only when the
header's byte count disagrees with the real audio bytes or when there is no VBR header.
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


def test_a_truncated_file_whose_header_claims_the_full_length_shows_its_real_length(tmp_path):
    full = FRAME_128 * 800
    path = _write(tmp_path / "truncated.mp3", _xing_frame(800, len(full) + 417) + full[: len(full) // 2])
    with path.open("rb") as handle:
        assert verified_mp3_seconds(handle) == pytest.approx(_seconds(400), abs=0.05)
    assert read_tags(path)["duration_seconds"] == int(_seconds(400))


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


def test_a_truncated_file_with_an_info_header_is_walked(tmp_path):
    full = FRAME_128 * 800
    path = _write(tmp_path / "info-truncated.mp3", _info_frame(800, len(full) + 417) + full[: len(full) // 2])
    assert read_tags(path)["duration_seconds"] == int(_seconds(400))
