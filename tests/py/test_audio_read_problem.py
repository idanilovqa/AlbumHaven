"""A file no audio can be read from is recorded with its cause; one that could not be reached is not."""

import io

import pytest

from music_app.services import metadata
from music_app.services.cache import deserialize_file_entry, serialize_file_entry
from music_app.services.library_audio_formats import LIBRARY_AUDIO_EXTENSIONS

FRAMES = (b"\xff\xfb\x90\x00" + bytes(413)) * 200  # silent MPEG-1 Layer III, 128 kbit/s, 44.1 kHz
# A CD image is described by its .mds file and has its own problem field.
READ_AS_AUDIO = [extension for extension in LIBRARY_AUDIO_EXTENSIONS if extension != ".mdf"]


def _write(tmp_path, name, content):
    path = tmp_path / name
    path.write_bytes(content)
    return path


@pytest.mark.parametrize("extension", READ_AS_AUDIO)
@pytest.mark.parametrize("content", [bytes(200_000), b"ab"], ids=["zeros", "cut short"])
def test_a_file_without_audio_records_why(tmp_path, extension, content):
    entry = metadata.read_metadata_for_file(_write(tmp_path, f"song{extension}", content))
    assert entry["duration_seconds"] is None
    assert entry["audio_read_problem"]["cause"] and entry["audio_read_problem"]["tags_read"] is False


def test_zeros_before_the_audio_are_damage(tmp_path):
    entry = metadata.read_metadata_for_file(_write(tmp_path, "song.mp3", bytes(2_000_000) + FRAMES))
    assert entry["audio_read_problem"] == {"cause": "HeaderNotFoundError", "tags_read": False}


@pytest.mark.parametrize("name,content", [
    ("whole.mp3", FRAMES), ("cut.mp3", FRAMES[:20_000]), ("empty.mp3", b""), ("empty.flac", b""), ("image.mdf", bytes(4096)),
], ids=["whole", "cut short", "empty mp3", "empty flac", "disc image"])
def test_a_readable_empty_or_image_file_is_not_damaged(tmp_path, name, content):
    assert metadata.read_metadata_for_file(_write(tmp_path, name, content))["audio_read_problem"] is None


def test_a_file_with_under_a_second_of_sound_is_damaged_though_its_tags_can_be_read(tmp_path):
    path = _write(tmp_path, "short.mp3", FRAMES[:5_000])
    entry = metadata.read_metadata_for_file(path)
    assert entry["duration_seconds"] == 0
    assert entry["audio_read_problem"] == {"cause": "UnderOneSecond", "tags_read": True}
    assert metadata.audio_read_problem_of(path) == entry["audio_read_problem"]


def test_a_readable_ape_tag_beside_unreadable_audio_is_noted(tmp_path):
    item = (5).to_bytes(4, "little") + bytes(4) + b"Album\0Album"
    footer = b"APETAGEX" + (2000).to_bytes(4, "little") + (len(item) + 32).to_bytes(4, "little") \
        + (1).to_bytes(4, "little") + bytes(12)
    entry = metadata.read_metadata_for_file(_write(tmp_path, "song.mp3", bytes(50_000) + item + footer))
    assert entry["album"] == "Album" and entry["audio_read_problem"]["tags_read"] is True


class _LostDrive(io.BytesIO):
    """An open file whose drive goes away after its first ``reads`` reads."""

    def __init__(self, file, reads):
        super().__init__(file.read())
        self.name = file.name
        self.fileno = file.fileno
        self.left = reads

    def read(self, *args):
        self.left -= 1
        if self.left < 0:
            raise OSError(6, "The device is not ready")
        return super().read(*args)


@pytest.mark.parametrize("reads", [0, 1, 2, 3, 1_000_000])
def test_a_drive_lost_during_the_read_is_not_damage(tmp_path, monkeypatch, reads):
    path = _write(tmp_path, "song.mp3", bytes(200_000))
    with path.open("rb") as file:
        monkeypatch.setattr("builtins.open", lambda *_args, **_kwargs: _LostDrive(file, reads))
        judged = metadata._READ_PROBLEM in metadata.read_tags(path)
    assert judged is (reads == 1_000_000), "the same file is damaged only when its drive stayed"


def test_a_file_that_cannot_be_reached_is_not_damage(tmp_path):
    path = tmp_path / "gone.mp3"
    assert metadata.read_tags(path) == {}
    with pytest.raises(OSError):
        metadata.audio_read_problem_of(path)


@pytest.mark.parametrize("moment", ["during the read", "right after it"])
def test_a_file_still_being_written_is_not_judged(tmp_path, monkeypatch, moment):
    path = _write(tmp_path, "copying.mp3", bytes(5_000))

    def grow():
        with path.open("ab") as writer:
            writer.write(bytes(5_000))

    if moment == "during the read":
        read = metadata.MutagenFile
        monkeypatch.setattr(metadata, "MutagenFile", lambda source: (grow(), read(source))[1])
        monkeypatch.setattr(metadata.time, "sleep", lambda _seconds: None)
    else:
        monkeypatch.setattr(metadata.time, "sleep", lambda _seconds: grow())
    assert metadata.read_metadata_for_file(path)["audio_read_problem"] is None
    path.write_bytes(bytes(5_000))
    assert metadata.audio_read_problem_of(path) is None, "nor by the one-time pass"
    monkeypatch.undo()
    assert metadata.audio_read_problem_of(path)["cause"] == "HeaderNotFoundError", "judged once it is whole"
    assert metadata.read_metadata_for_file(path)["audio_read_problem"]["cause"] == "HeaderNotFoundError"


def test_a_tag_that_cannot_be_read_says_nothing_about_the_audio(tmp_path, monkeypatch):
    from mutagen.id3 import ID3UnsupportedVersionError

    def refuse(_source):
        raise ID3UnsupportedVersionError("ID3v2.9 not supported")

    monkeypatch.setattr(metadata, "MutagenFile", refuse)
    assert metadata._READ_PROBLEM not in metadata.read_tags(_write(tmp_path, "song.mp3", FRAMES))


def test_the_record_is_stored_and_cleared_with_the_entry(tmp_path):
    path = _write(tmp_path, "song.mp3", bytes(5_000))
    damaged = serialize_file_entry(metadata.read_metadata_for_file(path))
    assert deserialize_file_entry(damaged)["audio_read_problem"] == damaged["audio_read_problem"] != None  # noqa: E711
    path.write_bytes(FRAMES)
    repaired = serialize_file_entry(metadata.read_metadata_for_file(path))
    assert repaired["audio_read_problem"] is None, "kept, so that a merge into the stored entry clears it"
