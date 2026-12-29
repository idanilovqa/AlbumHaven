"""A tag save that fails as a whole gives its written files back the tags they held, not the library's reading of them.

The library's entry is no copy of the file: a title can come from the file's name, an album artist from the artist,
"3/12" is kept as 3, only the first of two genres is kept, and another program may have changed the file since.
Real files and the real reader and writer: a stand-in that keeps one text per field cannot show the difference."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from mutagen import MutagenError
from mutagen.easyid3 import EasyID3
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3
from mutagen.mp4 import MP4, MP4Cover
from PIL import Image

from music_app.routes import api_wave_a_asgi_routes
from music_app.services import (
    cache, edit_state, edit_workflows, held_tags, library_roots, metadata, opened_tags, scan_cache_persistence,
    tag_edit_recovery,
)
from music_app.services.media_write_reservations import MediaFileChanged
from music_app.services.tag_edit_intents_postgres import _validate_changes
from tests.py.lossless_formats_testing import decodes_cleanly, write_tagged_track


def _mp3(path, tags):
    path.write_bytes((b"\xff\xfb\x90\x64" + bytes(413)) * 40)
    written = EasyID3()
    for name, values in tags.items():
        written[name] = values
    written.save(path)
    return path


def _held(path):
    tags = EasyID3(path)
    return {name: list(tags[name]) for name in tags.keys()}


def _failed_save(tmp_path, entry, first, repairs, *, meanwhile=lambda: None, verified_media_write=None):
    """The first file is written, the second cannot be, so the save puts the first one back."""
    second = _mp3(tmp_path / "other.mp3", {"title": ["Other"]})

    def write(raw_path, wanted):
        if raw_path == str(second):
            meanwhile()
            raise RuntimeError("second write failed")
        changed, fields = metadata.apply_text_repairs_to_file(first, wanted)
        writes.append(dict(wanted))
        return raw_path, changed, fields

    writes = []
    jobs = [(str(first), entry, repairs), (str(second), {"path": str(second), "title": "Other"}, repairs)]
    _changed, _skipped, failure = edit_workflows._run_edit_jobs(
        album={"name": "Album", "album_artist": "Artist", "tracks": [{"path": str(first)}, {"path": str(second)}]},
        repair_jobs=jobs,
        config={},
        logger=SimpleNamespace(**dict.fromkeys(("info", "warning", "error", "exception"), lambda *_a, **_k: None)),
        apply_repairs_worker=write,
        update_cache_entry_after_repairs=lambda *_args: {},
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        updated_file_cache={},
        action_name="Edit tags",
        failure_prefix="Failed to edit tags for",
        edit_write_workers=1,
        held_tags=edit_workflows.read_held_tags(jobs, 1),
        verified_media_write=verified_media_write,
    )
    assert writes and writes[0] == repairs, "the first file was written before the save failed"
    return failure


_FULL = {
    "title": ["Song"], "artist": ["Artist"], "albumartist": ["Artist"], "album": ["Album"], "genre": ["Rock"],
    "tracknumber": ["3"], "date": ["2001"],
}


@pytest.mark.parametrize(
    ("differs", "repairs"),
    [
        pytest.param({}, {"title": "New"}, id="a plain title"),
        pytest.param({"title": None}, {"title": "New"}, id="no title, shown by the file name"),
        pytest.param({"albumartist": None}, {"album_artist": "New"}, id="no album artist, shown by the artist"),
        pytest.param({"tracknumber": ["3/12"]}, {"track_number": "4"}, id="a track number with its total"),
        pytest.param({"discnumber": ["1/2"]}, {"disc_number": "2"}, id="a disc number with its total"),
        pytest.param({"genre": ["Rock", "Jazz"]}, {"genre": "New"}, id="two genres"),
        pytest.param({"artist": ["One", "Two"]}, {"artist": "New"}, id="two artists"),
        pytest.param({"date": ["2001-02-03"]}, {"year": "2010"}, id="a full date"),
    ],
)
def test_a_failed_save_puts_back_the_tags_the_file_held(tmp_path, differs, repairs):
    tags = {name: values for name, values in {**_FULL, **differs}.items() if values}
    first = _mp3(tmp_path / "03 Name of the file.mp3", tags)
    before = _held(first)

    failure = _failed_save(tmp_path, metadata._read_metadata_for_file(first), first, repairs)

    assert failure["edit_outcome"] == "failed_rolled_back"
    assert _held(first) == before


def test_a_failed_save_puts_back_a_title_another_program_wrote_after_the_library_read_the_file(tmp_path):
    first = _mp3(tmp_path / "03 Name of the file.mp3", _FULL)
    entry = metadata._read_metadata_for_file(first)
    _mp3(first, {**_FULL, "title": ["Written by another program"]})
    before = _held(first)

    _failed_save(tmp_path, entry, first, {"title": "New"})

    assert _held(first) == before


def test_a_tag_another_program_changed_after_the_save_wrote_it_stays(tmp_path):
    first = _mp3(tmp_path / "01.mp3", _FULL)

    def retag():
        tags = EasyID3(first)
        tags["title"] = ["Corrected elsewhere"]
        tags.save()

    _failed_save(
        tmp_path, metadata._read_metadata_for_file(first), first, {"title": "New", "genre": "Jazz"}, meanwhile=retag)

    assert _held(first) == {**_FULL, "title": ["Corrected elsewhere"]}


def test_another_song_that_took_the_files_place_gets_no_tag_of_the_failed_save(tmp_path):
    first = _mp3(tmp_path / "01.mp3", _FULL)
    exchanged = []

    def exchange():
        _mp3(first, {"title": ["New"], "artist": ["Somebody else"]})
        exchanged.append(True)

    class Checked:
        def __init__(self, _path):
            pass

        def __enter__(self):
            if exchanged:
                raise MediaFileChanged("another file has taken its place")

        def __exit__(self, *_error):
            return False

    failure = _failed_save(
        tmp_path, metadata._read_metadata_for_file(first), first, {"title": "New"},
        meanwhile=exchange, verified_media_write=Checked)

    assert _held(first) == {"title": ["New"], "artist": ["Somebody else"]}
    assert failure["edit_outcome"] == "recovery_pending"


def test_a_year_the_file_keeps_in_another_form_is_put_back(tmp_path):
    """ID3 stores the year 200 as "0200": the save's own value, not another program's."""
    first = _mp3(tmp_path / "01.mp3", _FULL)
    held = edit_workflows.read_held_tags([(str(first), {}, {"year": "200"})], 1)[str(first)]
    with pytest.raises(metadata.TagVerificationError):
        metadata.apply_text_repairs_to_file(first, {"year": "200"})

    held_tags.put_back_held_tags(first, held)

    assert _held(first) == _FULL


def test_the_record_leaves_out_what_the_database_cannot_hold():
    assert held_tags.recorded_tags(held_tags.HeldTags({"title": ["a\x00b"]}, {})) is None
    assert held_tags.recorded_tags(held_tags.HeldTags({"title": ["\ud800"]}, {})) is None
    assert held_tags.recorded_tags(held_tags.HeldTags({"title": []}, {})) == {"title": []}


def _recover(monkeypatch, tmp_path, changes, entries):
    """The start-up recovery with real files; the database and the library folders are stand-ins."""
    persisted, failed = [], []
    monkeypatch.setattr(library_roots, "iter_library_root_paths", lambda _config: [tmp_path])
    monkeypatch.setattr(library_roots, "resolve_media_path_within_roots", lambda path, _roots, **_options: Path(path))
    monkeypatch.setattr(scan_cache_persistence, "select_scan_cache_adapter", lambda _config: SimpleNamespace(
        load_file_entries=lambda paths: {path: entries[path] for path in paths}))
    monkeypatch.setattr(
        cache, "persist_structural_tag_edit_for_config", lambda _config, **options: persisted.append(options))
    summary = tag_edit_recovery._reconcile_claimed_tag_edit_intent(
        SimpleNamespace(config={}, logger=SimpleNamespace(
            info=lambda *_args: None, error=lambda *_args, **_options: failed.append(_args))),
        SimpleNamespace(mark_recovery_failed=lambda *_args, **_options: None),
        {"id": "edit", "status": "prepared", "changes": changes},
    )
    assert not failed
    return summary, persisted


@pytest.mark.parametrize("recorded", [True, False], ids=["with the files' tags", "an older record"])
def test_a_start_after_a_stop_between_two_files_puts_back_the_tags_the_first_file_held(
    monkeypatch, tmp_path, recorded,
):
    """The stop came after the first file's write; that file had two album names."""
    first = _mp3(tmp_path / "01.mp3", {**_FULL, "album": ["Album", "Second name"]})
    second = _mp3(tmp_path / "02.mp3", _FULL)
    before = _held(first), _held(second)
    paths = [str(first), str(second)]
    entries = {path: metadata._read_metadata_for_file(Path(path)) for path in paths}
    repairs = {"album": "New"}
    held = edit_workflows.read_held_tags([(path, entries[path], repairs) for path in paths], 1)
    changes = _validate_changes([
        {
            "path": path, "old_values": {"album": "Album"}, "requested_values": repairs,
            **({"held_tags": held_tags.recorded_tags(held[path])} if recorded else {}),
        }
        for path in paths
    ])
    metadata.apply_text_repairs_to_file(first, repairs)

    summary, persisted = _recover(monkeypatch, tmp_path, changes, entries)

    assert summary["rolled_back"] == 1 and len(persisted) == 1
    # An older record holds only the library's reading and is recovered as it always was.
    assert (_held(first), _held(second)) == (before if recorded else ({**before[0], "album": ["Album"]}, before[1]))


def test_a_start_knows_a_file_without_the_edited_tag_as_unchanged(monkeypatch, tmp_path):
    """The library shows the artist where the file has no album artist; that is no change by another program."""
    tags = {name: values for name, values in _FULL.items() if name != "albumartist"}
    first, second = _mp3(tmp_path / "01.mp3", tags), _mp3(tmp_path / "02.mp3", tags)
    paths = [str(first), str(second)]
    entries = {path: metadata._read_metadata_for_file(Path(path)) for path in paths}
    repairs = {"album_artist": "New"}
    held = edit_workflows.read_held_tags([(path, entries[path], repairs) for path in paths], 1)
    changes = _validate_changes([
        {"path": path, "old_values": {"album_artist": "Artist"}, "requested_values": repairs,
         "held_tags": held_tags.recorded_tags(held[path])}
        for path in paths
    ])
    metadata.apply_text_repairs_to_file(first, repairs)

    summary, _persisted = _recover(monkeypatch, tmp_path, changes, entries)

    assert summary["rolled_back"] == 1
    assert _held(first) == _held(second) == tags


def test_the_files_are_read_while_the_saves_database_checks_run(monkeypatch, tmp_path):
    path = _mp3(tmp_path / "01.mp3", _FULL)
    opened = Event()
    open_file = metadata.MutagenFile
    monkeypatch.setattr(metadata, "MutagenFile", lambda *args, **options: opened.set() or open_file(*args, **options))

    # The checks end only once the file is being read; read after them, it never would be.
    held = edit_workflows.read_held_tags(
        [(str(path), {}, {"title": "New"})], 1, lambda: pytest.fail("not read") if not opened.wait(30) else None)

    assert held[str(path)] == held_tags.HeldTags({"title": _FULL["title"]}, {"title": "New"})


def test_a_save_the_database_refuses_opens_no_further_file_and_leaves_none_open(monkeypatch, tmp_path):
    paths = [str(_mp3(tmp_path / f"{number}.mp3", _FULL)) for number in range(1, 5)]
    begun, refused, read = Event(), Event(), []

    def read_file_tags(path, _repairs, _opened):
        read.append(path)
        begun.set()
        assert refused.wait(30)
        read.append("closed")

    def refuse():
        assert begun.wait(30)
        raise RuntimeError("refused")

    class Pool(edit_workflows.ThreadPoolExecutor):
        def shutdown(self, wait=True, *, cancel_futures=False):
            if cancel_futures:
                super().shutdown(wait=False, cancel_futures=True)
                refused.set()  # the file being read may end only now
            super().shutdown(wait=wait)

    monkeypatch.setattr(edit_workflows, "read_file_tags", read_file_tags)
    monkeypatch.setattr(edit_workflows, "ThreadPoolExecutor", Pool)

    with pytest.raises(RuntimeError, match="refused"):
        edit_workflows.read_held_tags([(path, {}, {"title": "New"}) for path in paths], 1, refuse)

    assert read == [paths[0], "closed"]


def test_a_file_that_cannot_be_read_is_known_after_the_checks_and_hides_none_of_their_errors(tmp_path):
    path = str(tmp_path / "missing.mp3")
    jobs, checked = [(path, {}, {"title": "New"})], []

    held = edit_workflows.read_held_tags(jobs, 1, lambda: checked.append(True))

    assert checked == [True]
    assert edit_workflows._is_missing_file(held[path]), "the write reports it, as without checks"
    assert type(held[path]) is type(edit_workflows.read_held_tags(jobs, 1)[path])

    def refuse():
        raise ValueError("the checks' own error")

    with pytest.raises(ValueError, match="the checks' own error"):
        edit_workflows.read_held_tags(jobs, 1, refuse)


def test_a_repair_the_database_refused_gives_the_file_its_own_tags_back(monkeypatch, tmp_path):
    first = _mp3(tmp_path / "01.mp3", {**_FULL, "artist": ["One", "Two"]})
    path, before, captured = str(first), _held(first), {}
    monkeypatch.setattr(
        api_wave_a_asgi_routes, "_selected_postgres_media_write_queue_finalize_save_task",
        lambda **kwargs: captured.update(kwargs))
    held = edit_workflows.read_held_tags([(path, {}, {"artist": "New"})], 1)
    metadata.apply_text_repairs_to_file(first, {"artist": "New"})

    api_wave_a_asgi_routes._asgi_selected_postgres_media_write_queue_finalize_save_task_builder(
        SimpleNamespace(state=SimpleNamespace(history_scope=None)))(config={}, held_tags=held)
    captured["compensate_save_task"](
        changed_paths={path}, previous_file_entries={path: {"artist": "One & Two"}},
        updated_file_entries={path: {"artist": "New"}}, changed_field_names={"artist"})

    assert _held(first) == before


def _saved(jobs, workers=4, meanwhile=lambda: None):
    held = edit_workflows.read_held_tags(jobs, workers)
    meanwhile()
    for path, entry, repairs in jobs:
        assert edit_workflows._write_media_tags(
            edit_state.apply_repairs_worker, None, path, entry, repairs, held[path], opened=held.opened,
        )[1]
    return held


def _opens(monkeypatch):
    opened, open_file = [], metadata.MutagenFile

    def counted(source, *args, **kwargs):
        opened.append(str(getattr(source, "name", source)))  # a path, or a file without its pictures
        return open_file(source, *args, **kwargs)

    monkeypatch.setattr(metadata, "MutagenFile", counted)
    return opened


def test_a_save_opens_each_file_no_more_often_than_before(monkeypatch, tmp_path):
    """What the file held is read from the open the write needs anyway; the second open reads the write back."""
    songs = [str(_mp3(tmp_path / f"{index:02}.mp3", _FULL)) for index in range(1, 7)]
    opened = _opens(monkeypatch)

    held = _saved([(song, {"path": song}, {"title": "New", "genre": "Jazz"}) for song in songs])

    assert sorted(opened) == sorted(songs * 2)
    assert all(values.tags == {"genre": ["Rock"], "title": ["Song"]} for values in held.values())
    assert all(_held(Path(song)) == {**_FULL, "title": ["New"], "genre": ["Jazz"]} for song in songs)


def _png():
    picture = BytesIO()
    Image.frombytes("RGB", (64, 64), bytes(range(256)) * 48).save(picture, "PNG", compress_level=0)
    return picture.getvalue()


_PICTURE = _png()  # a real one: FFmpeg looks at it when it opens the song


def _add_picture(path):
    if path.suffix == ".flac":
        audio, picture = FLAC(path), Picture()
        picture.data, picture.mime, picture.type = _PICTURE, "image/png", 3
        audio.add_picture(picture)
    else:
        audio = MP4(path)
        audio["covr"] = [MP4Cover(_PICTURE, MP4Cover.FORMAT_PNG)]
    audio.save()


def _picture(path):
    return FLAC(path).pictures[0].data if path.suffix == ".flac" else bytes(MP4(path)["covr"][0])


@pytest.mark.parametrize("suffix", [".flac", ".m4a", ".ogg", ".wv", ".tta"])
@pytest.mark.parametrize("title", ["New", "New" * 9000], ids=["fits", "moves the audio"])
def test_every_kind_of_song_is_written_whole_from_its_opened_tags(monkeypatch, tmp_path, suffix, title):
    path = write_tagged_track(tmp_path / f"01{suffix}", seconds=1, encoder={".flac": "flac"}.get(suffix), tags={
        "title": "Song", "artist": "Artist", "album": "Album"})
    with_picture = suffix in (".flac", ".m4a")
    if with_picture:
        _add_picture(path)
    opened = _opens(monkeypatch)

    held = _saved([(str(path), {"path": str(path)}, {"title": title})])

    assert opened == [str(path)] * 2 and held[str(path)].tags == {"title": ["Song"]}
    audio = metadata.open_tag_file(path, easy=True)
    assert {name: audio.get(name) for name in ("title", "artist", "album")} == {
        "title": [title], "artist": ["Artist"], "album": ["Album"]}
    assert not with_picture or _picture(path) == _PICTURE
    assert decodes_cleanly(path) == pytest.approx(1, abs=0.1)


@pytest.mark.parametrize("suffix", [".mp3", ".flac"])
def test_reading_a_write_back_loads_no_picture_and_still_finds_a_wrong_value(monkeypatch, tmp_path, suffix):
    path = tmp_path / f"01{suffix}"
    if suffix == ".mp3":
        _mp3(path, _FULL)
        tags = ID3(path)
        tags.add(APIC(encoding=3, mime="image/png", type=3, desc="", data=_PICTURE))
        tags.save(path)
    else:
        write_tagged_track(path, seconds=1, encoder="flac", tags={"title": "Song"})
        _add_picture(path)
    read, open_file = [], metadata.MutagenFile

    def noted(source, *args, **kwargs):
        audio = open_file(source, *args, **kwargs)
        read.append(_PICTURE[:64] in source.read(-1) if hasattr(source, "read") and not source.seek(0) else True)
        return audio

    monkeypatch.setattr(metadata, "MutagenFile", noted)
    metadata.apply_text_repairs_to_file(path, {"title": "New"})
    assert read == [True, False], "the write needs the picture, the check of its text does not"

    monkeypatch.setattr(metadata, "open_written_tags", lambda *_args: {"title": ["Other"]})
    with pytest.raises(metadata.TagVerificationError):
        metadata.apply_text_repairs_to_file(path, {"title": "Newer"})


@pytest.mark.parametrize("misreading", ["fails", "no tags", "other values"])
def test_a_good_write_that_only_the_reading_without_pictures_misreads_is_no_failed_save(
        monkeypatch, tmp_path, misreading):
    path = _mp3(tmp_path / "01.mp3", _FULL)
    open_file = metadata.MutagenFile
    misread = []

    def misreads_the_view(source, *args, **kwargs):
        if not hasattr(source, "read"):
            return open_file(source, *args, **kwargs)
        misread.append(source)
        if misreading == "fails":
            raise MutagenError("not a file with tags")
        return None if misreading == "no tags" else {"title": ["Other"]}

    monkeypatch.setattr(metadata, "MutagenFile", misreads_the_view)

    assert metadata.apply_text_repairs_to_file(path, {"title": "New"}) == (True, ["title"])
    held_tags.put_back_held_tags(path, held_tags.HeldTags({"title": ["Song"]}, {"title": "New"}))
    assert len(misread) == 2 and _held(path) == _FULL


def test_opened_tags_past_the_memory_limit_are_opened_again_by_the_write(monkeypatch, tmp_path):
    songs = [str(_mp3(tmp_path / f"{index:02}.mp3", _FULL)) for index in range(1, 4)]
    monkeypatch.setattr(opened_tags, "_KEPT_BYTES", 2 * EasyID3(songs[0]).size)
    opened = _opens(monkeypatch)

    _saved([(song, {"path": song}, {"title": "New"}) for song in songs], workers=1)

    assert sorted(opened) == sorted([*songs * 2, songs[2]])
    assert all(_held(Path(song))["title"] == ["New"] for song in songs)


def test_a_tag_another_program_writes_between_the_read_and_the_write_stays(tmp_path):
    """The write starts from the file as it is then, not from the tags opened before."""
    path = _mp3(tmp_path / "01.mp3", _FULL)

    def another_program():
        tags = EasyID3(path)
        tags["genre"] = ["Folk"]
        tags.save(path)

    _saved([(str(path), {"path": str(path)}, {"title": "New"})], meanwhile=another_program)

    assert _held(path) == {**_FULL, "title": ["New"], "genre": ["Folk"]}


def test_a_second_try_after_a_refused_save_writes_the_values(monkeypatch, tmp_path):
    """The first try has already put its values into the opened tags; the second starts from the file."""
    path = str(_mp3(tmp_path / "01.mp3", _FULL))
    refusals = [PermissionError(13, "Permission denied", path)]

    def refuse_once(_path):
        if refusals:
            raise refusals.pop()

    monkeypatch.setattr(metadata, "clear_read_only_flag", refuse_once)
    monkeypatch.setattr(edit_workflows, "windows_open_error", lambda _path, writing: 32)
    monkeypatch.setattr(edit_workflows, "_RESTORE_RETRY_SECONDS", 0.01)

    _saved([(path, {"path": path}, {"title": "New"})])

    assert not refusals and _held(Path(path))["title"] == ["New"]
