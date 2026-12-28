"""The clocks inside one tag save change neither the file it writes nor an error it raises (metadata.py `save`)."""
import builtins

import pytest
from mutagen import File as MutagenFile

from music_app.services import metadata
from music_app.services.edit_tag_timings import collect_persistence_stages
from tests.e2e.support import tagLibraryOpenClock

_MP3 = (bytes.fromhex("fffb9000") + bytes(413)) * 40
_STREAM_INFO = bytes.fromhex("1000100000000000000a0ac442f000000100") + bytes(16)
_FLAC = b"fLaC" + bytes.fromhex("80000022") + _STREAM_INFO + bytes.fromhex("fff8c918") + bytes(range(256)) * 8
_REPAIRS = {"title": "Example title", "artist": "Example artist", "album": "Example album " * 40}


@pytest.fixture(params=[("track.mp3", _MP3), ("track.flac", _FLAC)], ids=["mp3", "flac"])
def track(request, tmp_path):
    name, content = request.param
    path = tmp_path / name
    path.write_bytes(content)
    return path


@pytest.fixture(params=[False, True], ids=["app", "app-on-ci"])
def on_ci(request, monkeypatch):
    if request.param:
        import mutagen._util

        monkeypatch.setattr(mutagen._util, "open", builtins.open, raising=False)  # put back after the test
        tagLibraryOpenClock.time_the_tag_library_opening_files()
    return request.param


def _saved_by_the_library_alone(path):
    copy = path.with_name(f"alone-{path.name}")
    copy.write_bytes(path.read_bytes())
    audio = MutagenFile(copy, easy=True)
    if audio.tags is None:
        audio.add_tags()
    for field, value in _REPAIRS.items():
        audio[field] = [value.strip()]
    audio.save()
    return copy.read_bytes()


def _file_openings(monkeypatch):
    modes, real = [], builtins.open

    def noting(file, mode="r", *args, **kwargs):
        if "track" in str(file):
            modes.append(mode)
        return real(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", noting)
    return modes


def test_the_written_file_is_byte_for_byte_what_the_tag_library_writes_alone(track, on_ci, monkeypatch):
    before, expected = track.read_bytes(), _saved_by_the_library_alone(track)
    modes = _file_openings(monkeypatch)

    assert metadata.apply_text_repairs_to_file(track, _REPAIRS)[0] is True

    assert track.read_bytes() == expected != before
    assert modes == ["rb", "rb+", "rb"], "read, written once, read back"


def test_a_save_names_its_parts_beside_their_sum(track, on_ci):
    with collect_persistence_stages() as stages:
        metadata.apply_text_repairs_to_file(track, _REPAIRS)

    parts = {name for name in stages if name.startswith("save.")}
    assert parts == {"save.flag", "save.library"} | ({"save.library.open"} if on_ci else set())
    assert stages["save"] >= stages["save.flag"] + stages["save.library"]
    assert stages["save.library"] >= stages.get("save.library.open", 0.0)
    assert not any(str(track) in name or track.name in name for name in stages)


def _refuse_the_flag(monkeypatch):
    def refuse(_path):
        raise PermissionError(13, "flag refused")

    monkeypatch.setattr(metadata, "clear_read_only_flag", refuse)


def _refuse_the_opening(monkeypatch):
    real = builtins.open

    def refuse(file, mode="r", *args, **kwargs):
        if mode == "rb+":
            raise PermissionError(13, "opening refused")
        return real(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", refuse)


def _refuse_the_writing(monkeypatch):
    real = builtins.open

    class Refusing:
        def __init__(self, file):
            self._file = file

        def __getattr__(self, name):
            return getattr(self._file, name)

        def __enter__(self):
            return self

        def __exit__(self, *_error):
            self._file.close()

        def write(self, data):
            if data:  # the library first asks with nothing whether the file can be written
                raise OSError(28, "writing refused")
            return 0

    monkeypatch.setattr(builtins, "open", lambda file, mode="r", *args, **kwargs: (
        Refusing(real(file, mode, *args, **kwargs)) if mode == "rb+" else real(file, mode, *args, **kwargs)))


@pytest.mark.parametrize(("refuse", "words"), [
    (_refuse_the_flag, "flag refused"), (_refuse_the_opening, "opening refused"), (_refuse_the_writing, "writing refused"),
])
def test_an_error_in_each_part_comes_out_of_the_save_as_before(track, on_ci, monkeypatch, refuse, words):
    refuse(monkeypatch)

    with pytest.raises(RuntimeError) as raised:
        metadata.apply_text_repairs_to_file(track, _REPAIRS)

    assert str(raised.value).startswith(f"Could not save tags for {track}: ") and words in str(raised.value)
    cause = raised.value.__cause__
    assert (cause.tag_write_step, cause.file_unchanged) == ("save", True)
