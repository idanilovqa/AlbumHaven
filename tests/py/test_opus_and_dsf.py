"""Opus (.opus) and DSD Stream File (.dsf) albums enter the library like Monkey's Audio.

Opus keeps Vorbis comments in its Ogg stream; a file is made here with FFmpeg's libopus (the test skips
without FFmpeg). FFmpeg writes no DSF, so each DSF here is a synthetic header with a run of DSD silence,
tagged in the ID3v2 chunk DSF ends with: no private media. Playback is FFmpeg's decode of either, streamed
as its own Opus or as FLAC (test_playback_encoded_selection).
"""

from __future__ import annotations

import base64
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from config import Config
from music_app.services import metadata

_DSD64 = 2_822_400
_DSF_BLOCK = 4096
_RELEASE_SECONDS = 3_600
_TAGS = {"artist": "Saltwind", "albumartist": "Saltwind", "album": "Amberline", "title": "First Tone",
         "tracknumber": "1/4", "date": "2019", "genre": "Ambient"}
_PICTURE = b"\xff\xd8\xff\xe0synthetic-front-cover"


def _dsf_audio(seconds: int) -> bytes:
    """A DSF file's DSD, fmt and data chunks: `seconds` of stereo DSD64 silence, no metadata chunk.

    A long file's data chunk only names its size; its bytes are one block per channel, which is all mutagen
    and the scan read (the length is the fmt chunk's sample count over its rate)."""
    samples = _DSD64 * seconds
    data = b"\x69" * (_DSF_BLOCK * 2)
    fmt = struct.pack("<4sQIIIIIIQII", b"fmt ", 52, 1, 0, 2, 2, _DSD64, 1, samples, _DSF_BLOCK, 0)
    body = fmt + struct.pack("<4sQ", b"data", 12 + len(data)) + data
    return struct.pack("<4sQQQ", b"DSD ", 28, 28 + len(body), 0) + body


def _dsf(folder: Path, *, seconds: int = 3, name: str = "01 - Tone.dsf", cover: bool = False) -> Path:
    from mutagen.dsf import DSF
    from mutagen.id3 import APIC, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TRCK

    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(_dsf_audio(seconds))
    audio = DSF(path)
    audio.add_tags()
    for frame in (TPE1(text=_TAGS["artist"]), TPE2(text=_TAGS["albumartist"]), TALB(text=_TAGS["album"]),
                  TIT2(text=_TAGS["title"]), TRCK(text=_TAGS["tracknumber"]), TDRC(text=_TAGS["date"]),
                  TCON(text=_TAGS["genre"])):
        audio.tags.add(frame)
    if cover:
        audio.tags.add(APIC(mime="image/jpeg", type=3, desc="front", data=_PICTURE))
    audio.save()
    return path


@pytest.fixture(scope="module")
def opus_template(tmp_path_factory) -> Path:
    from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable

    executable = resolve_ffmpeg_executable()
    if not executable:
        pytest.skip("FFmpeg is needed to encode an Opus file")
    path = tmp_path_factory.mktemp("opus") / "template.opus"
    completed = subprocess.run(
        [executable, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:a", "libopus",
         "-b:a", "24k", str(path)], capture_output=True, timeout=60)
    if completed.returncode or not path.is_file():
        pytest.skip("this FFmpeg has no libopus encoder")
    return path


def _opus(template: Path, folder: Path, *, name: str = "01 - Tone.opus", cover: bool = False) -> Path:
    from mutagen.flac import Picture
    from mutagen.oggopus import OggOpus

    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    shutil.copyfile(template, path)
    audio = OggOpus(path)
    for key, value in _TAGS.items():
        audio[key] = value
    if cover:
        picture = Picture()
        picture.type, picture.mime, picture.data = 3, "image/jpeg", _PICTURE
        audio["metadata_block_picture"] = base64.b64encode(picture.write()).decode("ascii")
    audio.save()
    return path


@pytest.fixture(params=[".opus", ".dsf"])
def make_track(request):
    """`make_track(folder, name=..., cover=...)`: a tagged track of the parametrized format; its ``suffix``
    names the format."""
    if request.param == ".dsf":
        def make(folder, *, name="01 - Tone.dsf", cover=False):
            return _dsf(folder, name=name, cover=cover)
    else:
        template = request.getfixturevalue("opus_template")

        def make(folder, *, name="01 - Tone.opus", cover=False):
            return _opus(template, folder, name=name, cover=cover)
    make.suffix = request.param
    return make


@pytest.mark.parametrize("suffix", [".opus", ".dsf"])
def test_the_library_indexes_opus_and_dsf_files(suffix):
    assert suffix in Config.SUPPORTED_EXTENSIONS


def test_the_folder_counts_count_opus_and_dsf_files_as_audio(tmp_path, make_track):
    from music_app.services.folder_file_counts import audio_extensions, read_folder

    # Any case of the extension is audio.
    for name in ("01 - Tone", "02 - Tone", "03 - Tone"):
        make_track(tmp_path, name=name + (make_track.suffix.upper() if name.startswith("01") else make_track.suffix))
    (tmp_path / "cover.jpg").write_bytes(b"jpeg")

    audio, other, _subfolders = read_folder(tmp_path, audio_extensions({"SUPPORTED_EXTENSIONS": Config.SUPPORTED_EXTENSIONS}))

    assert (audio, other) == (3, 1)


def test_an_opus_track_reads_its_vorbis_comments_length_and_average_bitrate(tmp_path, opus_template):
    path = _opus(opus_template, tmp_path)

    entry = metadata.read_metadata_for_file(path)

    assert {key: entry[key] for key in ("album", "album_artist", "artist", "title", "track_number", "total_tracks",
                                        "year", "genre", "duration_seconds", "codec")} == {
        "album": "Amberline", "album_artist": "Saltwind", "artist": "Saltwind", "title": "First Tone",
        "track_number": 1, "total_tracks": 4, "year": 2019, "genre": "Ambient", "duration_seconds": 3,
        "codec": "Opus",
    }
    # Mutagen reads no bitrate for Opus; the file's average is its size over its length.
    assert entry["bitrate"] == round(path.stat().st_size * 8 / 3)


def test_a_dsf_track_reads_its_id3_tags_length_and_dsd_properties(tmp_path):
    entry = metadata.read_metadata_for_file(_dsf(tmp_path))

    assert {key: entry[key] for key in ("album", "album_artist", "artist", "title", "track_number", "total_tracks",
                                        "year", "genre", "duration_seconds", "codec", "sample_rate", "bit_depth",
                                        "bitrate")} == {
        "album": "Amberline", "album_artist": "Saltwind", "artist": "Saltwind", "title": "First Tone",
        "track_number": 1, "total_tracks": 4, "year": 2019, "genre": "Ambient", "duration_seconds": 3,
        "codec": "DSD", "sample_rate": _DSD64, "bit_depth": 1, "bitrate": _DSD64 * 2,
    }


def test_a_whole_release_in_one_dsf_file_gets_its_length_for_the_split_suggestion(tmp_path):
    # "Album in one file: split suggested" compares the one file's length with the release's.
    entry = metadata.read_metadata_for_file(_dsf(tmp_path, seconds=_RELEASE_SECONDS, name="Whole Release.dsf"))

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


def test_edit_tags_writes_an_opus_or_dsf_files_tags_and_reads_them_back(tmp_path, make_track):
    path = make_track(tmp_path)
    head = path.read_bytes()[:4]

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
    assert path.read_bytes()[:4] == head
    assert metadata.read_metadata_for_file(path)["duration_seconds"] == 3


def test_the_non_album_exception_tag_is_written_into_an_opus_or_dsf_file(tmp_path, make_track):
    path = make_track(tmp_path)

    assert metadata.apply_text_repairs_to_file(path, {"exception_type": "Interview"}) == (True, ["exception_type"])
    assert metadata.read_metadata_for_file(path)["exception_type"] == "Interview"


def test_the_front_cover_embedded_in_an_opus_or_dsf_file_is_found(tmp_path, make_track):
    from music_app.services.covers import embedded_front_cover_bytes

    make_track(tmp_path, cover=True)

    assert embedded_front_cover_bytes(tmp_path) == _PICTURE


@pytest.mark.parametrize("name", ["01 - Tone.opus", "01 - Tone.dsf"])
def test_opus_and_dsf_track_paths_leave_responses_as_references(name):
    from music_app.services import cover_reference_boundary as boundary

    path = f"C:/Music/Artist/Album/{name}"
    assert boundary.carries_track_paths(f'{{"path": "{path}"}}')
    assert boundary._track_path_in(path) == ("", path, "")
