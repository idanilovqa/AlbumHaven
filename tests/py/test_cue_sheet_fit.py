"""A CUE sheet whose FILE line names no file plays the folder's one audio file only when it can be that file's sheet."""
from __future__ import annotations

import wave

import pytest

from music_app.services.library_indexing import discover_cue_sources
from music_app.services.metadata import cue_album_tags, external_sheet_playing

FOLDER, IMAGE = "Fen Arbour - Glass Weir", "Fen Arbour - Glass Weir.wav"


def _sheet(line="Another Rip.wav", artist="Moth Parade", album="Reach Low", second="00:03:00"):
    return (f'PERFORMER "{artist}"\nTITLE "{album}"\nFILE "{line}" WAVE\n'
            '  TRACK 01 AUDIO\n    TITLE "First"\n    INDEX 01 00:00:00\n'
            f'  TRACK 02 AUDIO\n    TITLE "Second"\n    INDEX 01 {second}\n')


def _place(tmp_path, sheet, *, folder=FOLDER, image=IMAGE, tags=None, seconds=6, monkeypatch=None):
    """An audio file of ``seconds`` with the sheet beside it; ``tags`` stand for its own tags."""
    from music_app.services import metadata

    home = tmp_path / folder
    home.mkdir(parents=True)
    audio = home / image
    with wave.open(str(audio), "wb") as out:
        out.setnchannels(1), out.setsampwidth(1), out.setframerate(8000)
        out.writeframes(b"\x80" * 8000 * seconds)
    if tags is not None:
        read = metadata.read_tags
        monkeypatch.setattr(metadata, "read_tags", lambda path: {**read(path), **tags})
    (home / "rip.cue").write_text(sheet, encoding="utf-8")
    return audio


def _bound(tmp_path, audio):
    """Whether the sheet plays the audio; every reader of "this sheet belongs to this file" must agree."""
    [candidate] = discover_cue_sources(tmp_path, [audio.parent / "rip.cue"], supported_extensions={".wav"})
    playing = external_sheet_playing(audio) is not None
    assert (candidate.media_paths == (audio.resolve(),)) is playing
    assert not cue_album_tags(audio) or playing
    assert playing or candidate.program.problems == ("CUE FILE reference is missing.",)
    return playing


def test_a_sheet_of_another_album_that_names_one_missing_file_is_not_this_files(tmp_path):
    assert not _bound(tmp_path, _place(tmp_path, _sheet()))


def test_a_sheet_whose_last_song_starts_after_the_file_ends_is_not_this_files(tmp_path):
    audio = _place(tmp_path, _sheet(artist="Fen Arbour", album="Glass Weir", second="00:09:00"))
    assert not _bound(tmp_path, audio)


@pytest.mark.parametrize("names", [
    {"artist": "Fen Arbour", "album": "Glass Weir"},
    {"artist": "Fen Arbour", "album": "Another Title"},
    {"artist": "Someone Else", "album": "Glass Weir (Remastered)"},
    {"artist": "FEN ARBOR", "album": "Glas Wier"},
    {"line": "Fen.Arbour-Glass.Weir.by.uploader.wav"},
    {"line": "Glass Weir.wav"},
    {"artist": "", "album": ""},
    {"artist": "Various Artists", "album": "CD 1"},
    {"artist": "Болотный Причал", "album": "Стекло"},
])
def test_a_sheet_that_names_this_album_or_nothing_that_can_be_compared_plays_the_file(tmp_path, names):
    assert _bound(tmp_path, _place(tmp_path, _sheet(**names)))


@pytest.mark.parametrize("folder", ["CD1", "Fen Arbour/Glass Weir/CD1"])
def test_a_file_in_a_folder_and_under_a_name_that_say_nothing_is_not_enough_to_turn_a_sheet_away(tmp_path, folder):
    names = {} if folder == "CD1" else {"artist": "Fen Arbour", "album": "Other Title"}
    assert _bound(tmp_path / "Music", _place(tmp_path / "Music", _sheet(**names), folder=folder, image="CDImage.wav"))


@pytest.mark.parametrize(("tags", "bound"), [
    ({"album": ["Reach Low"], "artist": ["Moth Parade"]}, True), ({"album": ["Glass Weir"], "artist": ["Fen Arbour"]}, False)])
def test_the_files_own_tags_decide_when_its_folder_says_nothing(tmp_path, monkeypatch, tags, bound):
    audio = _place(tmp_path / "Music", _sheet(), folder="CD1", image="CDImage.wav", tags=tags, monkeypatch=monkeypatch)
    assert _bound(tmp_path / "Music", audio) is bound


def test_the_cue_sheet_in_a_files_own_tags_plays_it_whatever_it_names(tmp_path):
    audio = _place(tmp_path, _sheet())
    (audio.parent / "rip.cue").unlink()
    [candidate] = discover_cue_sources(tmp_path, [audio], supported_extensions={".wav"},
                                       metadata_by_path={str(audio): {"embedded_cue": _sheet(), "duration_seconds": 6}})
    assert candidate.media_paths == (audio.resolve(),) and not candidate.program.problems
