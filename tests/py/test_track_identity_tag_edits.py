"""The recording, work and credit tags through Edit Tags, on generated files only (Delivery 5)."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from music_app.services import edit_workflows
from music_app.services.metadata import (
    FILE_ONLY_TAG_FIELDS,
    FILE_ONLY_TAG_SUFFIXES,
    apply_text_repairs_to_file,
    read_editable_tag_values,
)

VALUES = {"musicbrainz_recording_id": "0000000c-0000-4000-8000-000000000001",
          "musicbrainz_work_id": "0000000d-0000-4000-8000-000000000001",
          "composer": "Ada North", "lyricist": "Ben South"}
CODECS = {"mp3": "libmp3lame", "flac": "flac", "m4a": "aac", "ogg": "libvorbis", "opus": "libopus", "wv": "wavpack"}


def generated(path: Path) -> Path:
    imageio_ffmpeg = pytest.importorskip("imageio_ffmpeg")
    done = subprocess.run(
        [shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=0.2:sample_rate=48000",
         "-codec:a", CODECS[path.suffix[1:]], str(path)],
        capture_output=True, text=True, check=False, creationflags=0x08000000 if os.name == "nt" else 0)
    assert done.returncode == 0, done.stderr
    return path


@pytest.mark.parametrize("suffix", sorted(CODECS))
def test_the_tags_are_written_read_back_and_removed(tmp_path, suffix):
    path = generated(tmp_path / f"song.{suffix}")
    fields = set(FILE_ONLY_TAG_FIELDS)
    before = read_editable_tag_values(path, fields)
    assert not any(before.values())

    apply_text_repairs_to_file(path, {"title": "Glass Harbour", **VALUES})
    assert read_editable_tag_values(path, {"title", *fields}) == {"title": "Glass Harbour", **VALUES}

    apply_text_repairs_to_file(path, dict.fromkeys(fields, ""))
    assert not any(read_editable_tag_values(path, fields).values())
    assert read_editable_tag_values(path, {"title"}) == {"title": "Glass Harbour"}


def test_only_the_formats_written_and_read_back_here_are_proposed_these_tags():
    assert FILE_ONLY_TAG_SUFFIXES == {f".{suffix}" for suffix in CODECS}


def test_a_write_records_each_of_these_tags_for_its_undo():
    from music_app.services.musicbrainz_history_undo import read_fields

    held = {"/fixture/a/01.flac": dict.fromkeys(VALUES, "before")}
    assert read_fields({"/fixture/a/01.flac": VALUES}, read=lambda _path, fields: dict.fromkeys(fields, "before")) == held


def test_the_ids_are_where_taggers_look_for_them(tmp_path):
    from mutagen.flac import FLAC
    from mutagen.id3 import ID3
    from mutagen.mp4 import MP4

    for suffix in ("mp3", "flac", "m4a"):
        apply_text_repairs_to_file(generated(tmp_path / f"song.{suffix}"), VALUES)
    recording, work = VALUES["musicbrainz_recording_id"], VALUES["musicbrainz_work_id"]
    tags = ID3(tmp_path / "song.mp3")
    assert tags["UFID:http://musicbrainz.org"].data.decode() == recording
    assert tags["TXXX:MusicBrainz Work Id"].text == [work]
    assert (tags["TCOM"].text, tags["TEXT"].text) == (["Ada North"], ["Ben South"])
    flac = FLAC(tmp_path / "song.flac")
    assert (flac["musicbrainz_trackid"], flac["musicbrainz_workid"]) == ([recording], [work])
    mp4 = MP4(tmp_path / "song.m4a").tags
    assert bytes(mp4["----:com.apple.iTunes:MusicBrainz Track Id"][0]).decode() == recording
    assert bytes(mp4["----:com.apple.iTunes:MusicBrainz Work Id"][0]).decode() == work
    assert mp4["\xa9wrt"] == ["Ada North"]


def test_a_save_learns_the_old_value_of_a_tag_only_the_file_holds(tmp_path):
    path = generated(tmp_path / "song.flac")
    apply_text_repairs_to_file(path, {"composer": "First Writer"})
    cache = {str(path): {"path": str(path), "title": "Glass Harbour"}}

    held = edit_workflows._with_file_only_values(cache, {str(path): {"composer": "Ada North"}})
    assert held[str(path)]["composer"] == "First Writer"
    assert "composer" not in cache[str(path)]


def test_an_ordinary_save_reads_no_file_and_an_unknown_path_is_never_opened(monkeypatch):
    monkeypatch.setattr(edit_workflows, "read_editable_tag_values", lambda *_args: pytest.fail("read a file"))
    cache = {"a.flac": {"title": "Glass Harbour"}}
    assert edit_workflows._with_file_only_values(cache, {"a.flac": {"title": "New"}}) is cache
    assert edit_workflows._with_file_only_values(cache, {"b.flac": {"composer": "New"}}) is cache


def test_a_failed_save_puts_back_the_composer_the_file_already_had(tmp_path):
    first, second = generated(tmp_path / "1.flac"), generated(tmp_path / "2.flac")
    for path in (first, second):
        apply_text_repairs_to_file(path, {"album": "Harbour", "composer": "First Writer"})
    cache = {str(path): {"path": str(path), "album": "Harbour", "album_artist": "Amberline"} for path in (first, second)}

    def write(raw_path, repairs):
        apply_text_repairs_to_file(Path(raw_path), repairs)
        # The second file's write does not verify, so it is put back.
        unverified = raw_path == str(second) and repairs.get("composer") == "Ada North"
        return raw_path, True, [*repairs, *(["title"] if unverified else [])]

    answer = edit_workflows.handle_edit_tags_request(
        album={"name": "Harbour", "album_artist": "Amberline", "tracks": [{"path": path} for path in cache]},
        updates={path: {"composer": "Ada North"} for path in cache}, requested_track_paths=set(cache),
        config={"MUSIC_DIR": tmp_path}, logger=logging.getLogger(__name__),
        get_state=lambda: {"file_cache": cache, "separate_release_keys": set()},
        create_save_task=lambda _kind: "must-not-create", queue_finalize_save_task=lambda **_values: None,
        apply_repairs_worker=write, update_cache_entry_after_repairs=lambda path, entry, repairs: {**entry, **repairs},
        build_affected_album_dicts=lambda *_args, **_values: [], load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or ""), append_log_history=lambda *_args, **_values: None,
        log_app_event=lambda *_args, **_values: None, structural_edit_fields={"album"}, edit_write_workers=1,
        save_track_exception_override=lambda *_args: "")

    assert [item["path"] for item in answer["changed_files"]] == [str(first)]
    assert [read_editable_tag_values(path, {"composer"})["composer"] for path in (first, second)] == [
        "Ada North", "First Writer"]
