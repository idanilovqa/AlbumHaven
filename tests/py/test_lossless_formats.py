"""WavPack (.wv) and TTA (.tta) files enter the library (owner decision 2026-12-11, "add, yes").

Every file is a synthetic tone FFmpeg makes here and tags with APEv2, as the owner's test album was tagged.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from config import Config
from music_app.services import metadata
from tests.py.lossless_formats_testing import decodes_cleanly, write_lossless_album, write_tagged_track

SUFFIXES = (".wv", ".tta")
CODEC_LABELS = {".wv": "WavPack", ".tta": "TTA"}


def _track(tmp_path: Path, suffix: str, *, seconds: int = 3) -> Path:
    return write_tagged_track(tmp_path / f"01 - Tone{suffix}", seconds=seconds, tags={
        "artist": "Lossless Artist", "album_artist": "Lossless Artist", "album": "Lossless Album",
        "title": "First Tone", "track": "1/4", "date": "2019", "genre": "Ambient",
    })


def test_the_library_indexes_wavpack_and_tta_files():
    assert {".wv", ".tta"} <= Config.SUPPORTED_EXTENSIONS


def test_the_folder_counts_count_wavpack_and_tta_files_as_audio(tmp_path):
    from music_app.services.folder_file_counts import audio_extensions, read_folder

    write_lossless_album(tmp_path, artist="Counted", album="Counted Album", year=2020, seconds=1)
    (tmp_path / "cover.jpg").write_bytes(b"jpeg")

    audio, other, _subfolders = read_folder(tmp_path, audio_extensions({"SUPPORTED_EXTENSIONS": Config.SUPPORTED_EXTENSIONS}))

    assert (audio, other) == (4, 1)


@pytest.mark.parametrize("suffix", SUFFIXES)
def test_a_wavpack_or_tta_track_reads_its_tags_length_and_audio_properties(tmp_path, suffix):
    entry = metadata.read_metadata_for_file(_track(tmp_path, suffix))

    assert {key: entry[key] for key in ("album", "album_artist", "artist", "title", "track_number", "total_tracks",
                                        "year", "genre", "duration_seconds", "codec", "sample_rate")} == {
        "album": "Lossless Album", "album_artist": "Lossless Artist", "artist": "Lossless Artist",
        "title": "First Tone", "track_number": 1, "total_tracks": 4, "year": 2019, "genre": "Ambient",
        "duration_seconds": 3, "codec": CODEC_LABELS[suffix], "sample_rate": 44100,
    }
    # Neither reader gives a bitrate; the file's average is its size over its length.
    path = tmp_path / f"01 - Tone{suffix}"
    assert entry["bitrate"] == round(path.stat().st_size * 8 / 3)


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


@pytest.mark.parametrize("suffix", SUFFIXES)
def test_edit_tags_writes_a_wavpack_or_tta_files_own_apev2_tags_and_reads_them_back(tmp_path, suffix):
    from mutagen.apev2 import APEv2

    path = _track(tmp_path, suffix)
    audio_bytes_before = path.stat().st_size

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
    assert "date" not in {key.casefold() for key in tags.keys()}
    # The file keeps its own format and audio: no ID3 tag is added in front of it, and it decodes whole.
    assert path.read_bytes()[:4] == {".wv": b"wvpk", ".tta": b"TTA1"}[suffix]
    assert abs(decodes_cleanly(path) - 3) < 0.05
    assert path.stat().st_size - audio_bytes_before < 4096

    blanks = {"album": "", "genre": "", "edition": "", "album_rating": ""}
    changed, changed_fields = metadata.apply_text_repairs_to_file(path, blanks)
    assert changed is True and set(changed_fields) == set(blanks)
    parsed = metadata.read_metadata_for_file(path)
    assert (parsed["album"], parsed["genre"], parsed["edition"], parsed["album_rating"]) == ("", None, None, None)


@pytest.mark.parametrize("suffix", SUFFIXES)
def test_the_non_album_exception_tag_is_written_into_a_wavpack_or_tta_files_apev2_tag(tmp_path, suffix):
    path = _track(tmp_path, suffix)

    changed, changed_fields = metadata.apply_text_repairs_to_file(path, {"exception_type": "Interview"})

    assert (changed, changed_fields) == (True, ["exception_type"])
    assert metadata.read_metadata_for_file(path)["exception_type"] == "Interview"
    assert path.read_bytes()[:4] == {".wv": b"wvpk", ".tta": b"TTA1"}[suffix]
    assert metadata.apply_text_repairs_to_file(path, {"exception_type": ""}) == (True, ["exception_type"])
    assert metadata.read_metadata_for_file(path)["exception_type"] is None


@pytest.mark.parametrize("suffix", SUFFIXES)
def test_the_front_cover_embedded_in_a_wavpack_or_tta_apev2_tag_is_found(tmp_path, suffix):
    from mutagen.apev2 import APEv2, APEValue, BINARY

    from music_app.services.covers import embedded_front_cover_bytes

    path = _track(tmp_path, suffix)
    picture = b"\xff\xd8\xff\xe0synthetic-front-cover"
    tags = APEv2(path)
    tags["Cover Art (Front)"] = APEValue(b"front.jpg\x00" + picture, BINARY)
    tags.save(path)

    assert embedded_front_cover_bytes(tmp_path) == picture


@pytest.mark.parametrize("suffix", SUFFIXES)
def test_wavpack_and_tta_track_paths_leave_responses_as_references(suffix):
    from music_app.services import cover_reference_boundary as boundary

    payload = '{"path": "C:/Music/Artist/Album/01 - Tone%s"}' % suffix
    assert boundary.carries_track_paths(payload)
    assert boundary._track_path_in("C:/Music/Artist/Album/01 - Tone" + suffix) == (
        "", "C:/Music/Artist/Album/01 - Tone" + suffix, "")
