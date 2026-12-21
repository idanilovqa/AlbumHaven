"""Monkey's Audio (.ape) files enter the library, tagged with APEv2 like WavPack and TTA.

FFmpeg decodes APE but has no APE encoder, so no file here holds audio. Each is a synthetic Monkey's
Audio header (format 3.99, what mutagen reads a length from) followed by an APEv2 tag: no private
media. Playback needs no file of its own: an APE file streams as FLAC of its audio
(test_playback_encoded_selection).
"""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from config import Config
from music_app.services import metadata

_SAMPLE_RATE = 44_100
# Format 3.99's frame: 73728 * 4 blocks (one block is one sample of every channel).
_BLOCKS_PER_FRAME = 73_728 * 4
_RELEASE_SECONDS = 3_600


def _ape_header(seconds: int) -> bytes:
    """A 76-byte Monkey's Audio 3.99 descriptor and header for `seconds` of 16-bit stereo at 44.1 kHz."""
    blocks = seconds * _SAMPLE_RATE
    total_frames, final_frame_blocks = -(-blocks // _BLOCKS_PER_FRAME), blocks % _BLOCKS_PER_FRAME or _BLOCKS_PER_FRAME
    head = bytearray(76)
    head[0:4] = b"MAC "
    head[4:6] = struct.pack("<H", 3990)
    head[56:76] = struct.pack("<IIIHHI", _BLOCKS_PER_FRAME, final_frame_blocks, total_frames, 16, 2, _SAMPLE_RATE)
    return bytes(head) + bytes(4096)


def _track(folder: Path, *, seconds: int = 3, name: str = "01 - Tone.ape") -> Path:
    from mutagen.apev2 import APEv2

    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(_ape_header(seconds))
    tags = APEv2()
    # FFmpeg's spellings, as the WavPack and TTA tests are tagged.
    for key, value in {"Artist": "Lossless Artist", "album_artist": "Lossless Artist", "Album": "Lossless Album",
                       "Title": "First Tone", "Track": "1/4", "Year": "2019", "Genre": "Ambient"}.items():
        tags[key] = value
    tags.save(path)
    return path


def test_the_library_indexes_monkeys_audio_files():
    assert ".ape" in Config.SUPPORTED_EXTENSIONS


def test_the_folder_counts_count_monkeys_audio_files_as_audio(tmp_path):
    from music_app.services.folder_file_counts import audio_extensions, read_folder

    for number in range(1, 4):
        _track(tmp_path, name=f"0{number} - Tone.ape")
    (tmp_path / "cover.jpg").write_bytes(b"jpeg")

    audio, other, _subfolders = read_folder(tmp_path, audio_extensions({"SUPPORTED_EXTENSIONS": Config.SUPPORTED_EXTENSIONS}))

    assert (audio, other) == (3, 1)


def test_a_monkeys_audio_track_reads_its_tags_length_and_audio_properties(tmp_path):
    path = _track(tmp_path)

    entry = metadata.read_metadata_for_file(path)

    assert {key: entry[key] for key in ("album", "album_artist", "artist", "title", "track_number", "total_tracks",
                                        "year", "genre", "duration_seconds", "codec", "sample_rate", "bit_depth")} == {
        "album": "Lossless Album", "album_artist": "Lossless Artist", "artist": "Lossless Artist",
        "title": "First Tone", "track_number": 1, "total_tracks": 4, "year": 2019, "genre": "Ambient",
        "duration_seconds": 3, "codec": "APE", "sample_rate": 44100, "bit_depth": 16,
    }
    # Mutagen reads no bitrate for APE; the file's average is its size over its length.
    assert entry["bitrate"] == round(path.stat().st_size * 8 / 3)


def test_a_whole_release_in_one_monkeys_audio_file_gets_its_length_for_the_split_suggestion(tmp_path):
    # "Album in one file: split suggested" compares the one file's length with the release's.
    entry = metadata.read_metadata_for_file(_track(tmp_path, seconds=_RELEASE_SECONDS, name="Whole Release.ape"))

    assert entry["duration_seconds"] == _RELEASE_SECONDS


_EDITS = {
    "artist": "Edited Artist",
    "album_artist": "Edited Album Artist",
    "album": "Edited Album",
    "title": "Edited Track",
    "genre": "Progressive Folk",
    "year": "2026",
    "track_number": "7",
    "disc_number": "2",
    "total_discs": "3",
    "edition": "Anniversary Edition",
    "album_rating": "8",
    "disc_subtitle": "The Second Disc",
}


def test_edit_tags_writes_a_monkeys_audio_files_own_apev2_tags_and_reads_them_back(tmp_path):
    from mutagen.apev2 import APEv2

    path = _track(tmp_path)
    header = path.read_bytes()[:76]

    changed, changed_fields = metadata.apply_text_repairs_to_file(path, _EDITS)

    assert changed is True
    assert set(changed_fields) == set(_EDITS)
    parsed = metadata.read_metadata_for_file(path)
    assert {
        "artist": parsed["artist"], "album_artist": parsed["album_artist"], "album": parsed["album"],
        "title": parsed["title"], "genre": parsed["genre"], "year": str(parsed["year"]),
        "track_number": str(parsed["track_number"]), "disc_number": str(parsed["disc_number"]),
        "total_discs": str(parsed["total_discs"]), "edition": parsed["edition"],
        "album_rating": str(parsed["album_rating"]), "disc_subtitle": parsed["disc_subtitle"],
    } == _EDITS
    assert metadata.read_editable_tag_values(path, set(_EDITS)) == _EDITS
    # The standard APEv2 item names, and no stale FFmpeg spelling left to win a later read.
    tags = APEv2(path)
    assert (str(tags["Album Artist"]), str(tags["Year"]), str(tags["Track"]), str(tags["Disc"])) == (
        "Edited Album Artist", "2026", "7", "2/3")
    assert "album_artist" not in {key.casefold() for key in tags.keys()} - {"album artist"}
    # The file keeps its own header in front: no ID3 tag is written before it.
    assert path.read_bytes()[:76] == header
    assert metadata.read_metadata_for_file(path)["duration_seconds"] == 3


def test_the_non_album_exception_tag_is_written_into_a_monkeys_audio_files_apev2_tag(tmp_path):
    path = _track(tmp_path)

    assert metadata.apply_text_repairs_to_file(path, {"exception_type": "Interview"}) == (True, ["exception_type"])
    assert metadata.read_metadata_for_file(path)["exception_type"] == "Interview"
    assert path.read_bytes()[:4] == b"MAC "


def test_the_front_cover_embedded_in_a_monkeys_audio_apev2_tag_is_found(tmp_path):
    from mutagen.apev2 import APEv2, APEValue, BINARY

    from music_app.services.covers import embedded_front_cover_bytes

    path = _track(tmp_path)
    picture = b"\xff\xd8\xff\xe0synthetic-front-cover"
    tags = APEv2(path)
    tags["Cover Art (Front)"] = APEValue(b"front.jpg\x00" + picture, BINARY)
    tags.save(path)

    assert embedded_front_cover_bytes(tmp_path) == picture


def test_monkeys_audio_track_paths_leave_responses_as_references():
    from music_app.services import cover_reference_boundary as boundary

    assert boundary.carries_track_paths('{"path": "C:/Music/Artist/Album/01 - Tone.ape"}')
    assert boundary._track_path_in("C:/Music/Artist/Album/01 - Tone.ape") == ("", "C:/Music/Artist/Album/01 - Tone.ape", "")


@pytest.mark.parametrize("name", ["01 - Tone.APE", "01 - Tone.ape"])
def test_a_monkeys_audio_file_is_an_audio_file_whatever_its_extensions_case(tmp_path, name):
    from music_app.services.folder_file_counts import audio_extensions, read_folder

    _track(tmp_path, name=name)

    assert read_folder(tmp_path, audio_extensions({"SUPPORTED_EXTENSIONS": Config.SUPPORTED_EXTENSIONS}))[0] == 1
