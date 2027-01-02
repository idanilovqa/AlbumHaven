"""The writer's file-by-file conversion of an album's rare lossless files: real files converted by ffmpeg, the
database and the library's file changes stood in for (as the split's tests do)."""
from __future__ import annotations

from pathlib import Path

import pytest

from music_app.services.musicbrainz_file_conversion_steps import CONVERT_ACTION, file_tags
from tests.py.lossless_formats_testing import write_tagged_track
from tests.py.test_musicbrainz_one_file import _Changes, _Database, _messages, _pcm, _split_steps

SONGS = (("01 - Low Water", 440), ("02 - Slack", 660))


@pytest.fixture
def rare_album(tmp_path):
    for number, (name, pitch) in enumerate(SONGS, start=1):
        write_tagged_track(tmp_path / f"{name}.wv", seconds=2, frequency=pitch, tags={
            "title": name[5:], "artist": "Fixture Breakwater", "album": "Tide Tables", "track": str(number),
            "year": "2004", "genre": "Ambient"})
    return tmp_path


def _conversion(folder: Path, made="flac", files=None, **plan):
    names = files or [f"{name}.wv" for name, _pitch in SONGS]
    return {"library_id": 4, "album_key": "tide", "album_id": 9, "format": made, **plan,
            "files": [{"track_id": 70 + index, "path": str(folder / name), "duration_seconds": 2.0}
                      for index, name in enumerate(names, start=1)]}


def _converting(folder: Path, changes=None):
    database, removed = _Database(), []
    steps = _split_steps(database, removed) if changes is None else None
    if steps is None:
        from tests.py.test_musicbrainz_one_file import _OldFiles, _steps

        steps = _steps(database, file_changes=changes, old_files=_OldFiles(removed))[0]
    steps._root_of = lambda _path: ("root-1", str(folder))
    return steps, database, removed


def test_each_rare_file_becomes_a_flac_of_its_every_sample_with_its_own_tags_and_only_then_its_original_goes(rare_album):
    from mutagen.flac import FLAC

    from music_app.services.playback_own_lossless import ffmpeg_input

    samples = {name: _pcm(ffmpeg_input(rare_album / f"{name}.wv"), "s16le") for name, _pitch in SONGS}
    events = []
    steps, database, removed = _converting(rare_album, _Changes(events))
    assert steps.convert_files(_conversion(rare_album)) is None

    assert sorted(path.name for path in rare_album.iterdir()) == [
        "01 - Low Water.flac", "01 - Low Water.wv", "02 - Slack.flac", "02 - Slack.wv"], "the originals stay for the bin"
    for number, (name, _pitch) in enumerate(SONGS, start=1):
        audio = FLAC(rare_album / f"{name}.flac")
        assert _pcm(str(rare_album / f"{name}.flac"), "s16le") == samples[name], "no sample lost or added"
        assert (audio["title"], audio["artist"], audio["album"]) == ([name[5:]], ["Fixture Breakwater"], ["Tide Tables"])
        assert (audio["tracknumber"], audio["date"], audio["genre"]) == ([str(number)], ["2004"], ["Ambient"])
    # One step a file, each done, each naming the conversion for its Log History lines.
    assert [step["state"] for step in database.steps.values()] == ["done", "done"]
    assert {move["action"] for step in database.steps.values() for move in step["moves"]} == {CONVERT_ACTION}
    assert [Path(handed["file"]["source"]).name for handed in removed] == ["01 - Low Water.wv", "02 - Slack.wv"]
    # Each new path is handed off to its own track before its file exists, and every file is converted before any is
    # published.
    kinds = [event[0] for event in events]
    assert kinds[:2] == ["hand_off", "hand_off"] and kinds.index("apply") > kinds.index("prove")
    assert [event[3] for event in events if event[0] == "hand_off"] == [
        [(71, "01 - Low Water.flac", 0.0, "01 - Low Water.wv", False)],
        [(72, "02 - Slack.flac", 0.0, "02 - Slack.wv", False)]]
    assert [(event[2], event[3]) for event in events if event[0] == "apply"] == [
        (["01 - Low Water.flac"], CONVERT_ACTION), (["02 - Slack.flac"], CONVERT_ACTION)]


def test_the_librarys_mp3_choice_makes_mp3_files(rare_album):
    from mutagen import File as MutagenFile

    steps, _database, removed = _converting(rare_album)
    assert steps.convert_files(_conversion(rare_album, made="mp3")) is None
    assert sorted(path.name for path in rare_album.iterdir()) == [
        "01 - Low Water.mp3", "01 - Low Water.wv", "02 - Slack.mp3", "02 - Slack.wv"]
    audio = MutagenFile(rare_album / "02 - Slack.mp3", easy=True)
    assert (audio["title"], audio["tracknumber"], audio["album"]) == (["Slack"], ["2"], ["Tide Tables"])
    assert abs(audio.info.length - 2.0) <= 0.2 and len(removed) == 2


def test_only_the_rare_files_of_a_mixed_album_are_converted(rare_album):
    (rare_album / "03 - Spring Tide.flac").write_bytes(b"kept as it is")
    steps, database, removed = _converting(rare_album)
    plan = _conversion(rare_album, files=["01 - Low Water.wv", "02 - Slack.wv", "03 - Spring Tide.flac"])
    assert steps.convert_files(plan) is None
    assert (rare_album / "03 - Spring Tide.flac").read_bytes() == b"kept as it is"
    assert len(database.steps) == 2 and len(removed) == 2


def test_a_new_name_already_taken_stops_the_conversion_before_any_file_is_touched(rare_album):
    (rare_album / "02 - Slack.flac").write_bytes(b"another file")
    events = []
    steps, database, removed = _converting(rare_album, _Changes(events))
    reason = steps.convert_files(_conversion(rare_album))
    assert reason == "02 - Slack.flac already exists, so the files were not converted."
    assert sorted(path.name for path in rare_album.iterdir()) == ["01 - Low Water.wv", "02 - Slack.flac", "02 - Slack.wv"]
    assert (rare_album / "02 - Slack.flac").read_bytes() == b"another file"
    # A refusal is a failed step with its reason, for the row; nothing was handed off.
    assert [(step["state"], step["reason"]) for step in database.steps.values()] == [("failed", reason)]
    assert events == [] and removed == []


def test_one_file_that_cannot_be_converted_leaves_the_whole_album_as_it_was(rare_album):
    (rare_album / "02 - Slack.wv").write_bytes(b"not audio at all")
    events = []
    steps, database, removed = _converting(rare_album, _Changes(events))
    reason = steps.convert_files(_conversion(rare_album))
    assert reason and removed == []
    # The first file's new file is gone again, both originals stay, and each step is failed with its paths released.
    assert sorted(path.name for path in rare_album.iterdir()) == ["01 - Low Water.wv", "02 - Slack.wv"]
    assert [(step["state"], step["reason"]) for step in database.steps.values()] == [("failed", reason)] * 2
    assert [event[0] for event in events] == ["hand_off", "hand_off", "release_step", "release_step"]


def test_without_ffmpeg_or_outside_a_library_folder_nothing_is_converted(rare_album):
    from tests.py.test_musicbrainz_one_file import _OldFiles, _steps

    database = _Database()
    steps = _steps(database, ffmpeg=lambda: None)[0]
    steps._root_of = lambda _path: ("root-1", str(rare_album))
    assert steps.convert_files(_conversion(rare_album)) == "The files were not converted: ffmpeg is not available."
    outside, _database, _removed = _converting(rare_album)
    outside._root_of = lambda _path: None
    assert outside.convert_files(_conversion(rare_album)) == \
        "01 - Low Water.wv is not in a library folder, so the files were not converted."
    assert outside.convert_files(_conversion(rare_album, files=["03.flac"])) == "This album has no file to convert."
    assert sorted(path.name for path in rare_album.iterdir()) == ["01 - Low Water.wv", "02 - Slack.wv"]


def test_while_a_song_plays_from_its_original_its_new_file_waits_and_the_original_stays(rare_album):
    events = []
    steps, database, removed = _converting(rare_album, _Changes(events, playing=True))
    assert steps.convert_files(_conversion(rare_album)) is None
    # Both new files are written; no original is taken out, and the steps stay open for the writer's next pass.
    assert sorted(path.name for path in rare_album.iterdir()) == [
        "01 - Low Water.flac", "01 - Low Water.wv", "02 - Slack.flac", "02 - Slack.wv"]
    assert removed == [] and [step["state"] for step in database.steps.values()] == ["planned", "planned"]


def test_a_whole_file_keeps_every_text_tag_under_the_names_its_new_file_takes(rare_album):
    tags = file_tags(str(rare_album / "01 - Low Water.wv"))
    assert (tags["title"], tags["artist"], tags["album"]) == (["Low Water"], ["Fixture Breakwater"], ["Tide Tables"])
    # The APEv2 names of a song's own tags go under the names a FLAC or an MP3 holds.
    assert (tags["tracknumber"], tags["date"], tags["genre"]) == (["1"], ["2004"], ["Ambient"])
    assert not {"track", "year", "encoder", "cuesheet"} & set(tags)


def test_a_conversions_own_lines_never_call_it_a_split():
    from music_app.services.musicbrainz_one_file_steps import _action, _noun

    converted, split = {"action": CONVERT_ACTION}, {}
    assert (_action(converted), _noun(converted)) == ("Convert", "conversion")
    assert (_action(split), _noun(split)) == ("Split", "split")


def test_a_published_conversion_whose_new_file_went_missing_keeps_its_original_and_says_so(rare_album):
    steps, database, removed = _converting(rare_album, _Changes([], playing=True))
    assert steps.convert_files(_conversion(rare_album)) is None
    (rare_album / "01 - Low Water.flac").unlink()
    database.waiting, database.published = False, True
    step = {"id": 1, "library_id": 4, "album_key": "tide", "kind": "split", "moves": database.steps[1]["moves"]}
    assert steps.recover(step) is None
    # The original holds the only whole copy: it stays, the step ends, and its line names the conversion.
    assert (rare_album / "01 - Low Water.wv").exists() and [stored["state"] for stored in removed] == ["kept"]
    assert database.steps[1]["state"] == "done"
    assert _messages(database) == [
        "01 - Low Water.wv was kept in its folder: 01 - Low Water.flac of its conversion is missing."]
