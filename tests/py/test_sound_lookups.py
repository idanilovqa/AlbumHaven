"""The look-up lane's steps with its store, its FFmpeg and AcoustID faked: what is asked, how often, and what is kept."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

from music_app.services import sound_lookups
from music_app.services.sound_lookups import SoundLookupProcessor, build_sound_lookup_worker

NOW = datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc)
GROUP = {"id": "group-album", "title": "Harbour Glass", "type": "Album", "secondary_types": []}


def _named(title="Lantern Tide", group=GROUP):
    return {"classification": "complete", "recordings": [
        {"id": title, "score": 0.9, "title": title, "length": 200_000, "artist_mbids": ["a"], "artist_names": ["Mirefold"],
         "release_groups": [group]}]}


class _Lane:
    """One look-up and the lane over it."""

    def __init__(self, tmp_path, songs=1, *, album=True, **found):
        self.now, self.answers, self.asked, self.made, self.told, self.again, self.dropped = NOW, [], [], [], [], [], 0
        self.lookup = {"id": 1, "library_id": 1, "track_id": None if album else 1, "album_key": "a" if album else None,
                       "created_at": NOW, "result": "waiting", "release_group_mbid": None}
        self.songs = []
        for number in range(1, songs + 1):
            path = tmp_path / f"{number}.flac"
            path.write_bytes(b"sound")
            self.songs.append({
                "track_id": number, "title": f"Song {number}", "seconds": 200, "path": str(path), "root_path": str(tmp_path),
                "start_seconds": 0, "in_image": False, "file_size_bytes": None, "modified_at_ns": None, "asked_start": None,
                "asked_seconds": None, "fingerprint": None, "answer": None, "recordings": None, "asked_at": None})
        self.found = {"title": "Unnamed", "release_group_mbid": None, "discogs_waits": False, "compared_title": "Track 01",
                      "compared_artist": "", "compared_album": "", "compared_year": "", **found}
        self.due, self.read = True, 0
        self.approved, self.saves, self.held, self.outcome = None, [], [], "saved"
        self.compared = self.given_up = 0
        self.processor = SoundLookupProcessor(store=self, client=_Client(self), ffmpeg_executable="ffmpeg", asks_discogs=True,
                                              save_release=self._save, compare=self._compare, make=self._make, now=lambda: self.now)

    def step(self):
        return self.processor.process_next(worker_id="sound-test").get("classification")

    # The store.
    def claim(self, **_):
        return dict(self.lookup) if self.due else None

    def claim_approved(self, **_):
        return self.approved

    def hold(self, _lookup, until):
        self.held.append(until - self.now)

    def give_up(self, _lookup):
        self.given_up += 1

    def _save(self, **named):
        self.saves.append(named)
        return self.outcome

    def _compare(self):
        self.compared += 1

    def find_due(self, **_):
        return self.read

    def load(self, _lookup):
        return self.found and {**self.found, "songs": [dict(song) for song in self.songs]}

    def store_sound(self, _lookup, song, file, *, fingerprint, answer, recordings, now):
        self.songs[song["track_id"] - 1].update(
            file, asked_start=song["start_seconds"], asked_seconds=song["seconds"], fingerprint=fingerprint,
            answer=answer, recordings=recordings, asked_at=now)

    def again_at(self, _lookup, due_at):
        self.again.append(due_at - self.now)

    def finish(self, _lookup, found, *, due_at, now, track=None, changes=()):
        self.lookup.update(result=found["result"], release_group_mbid=found.get("release_group_mbid"))
        self.told.append((found["result"], due_at - now, [change["field"] for change in changes]))

    def drop(self, _lookup):
        self.dropped += 1

    # FFmpeg and AcoustID.
    def _make(self, path, *, ffmpeg_executable, start_seconds, length_seconds):
        self.made.append((path.name, start_seconds, length_seconds))
        return "AQAAprint"

    def lookup_answer(self, fingerprint, seconds):
        self.asked.append((fingerprint, seconds))
        return self.answers.pop(0)


# The processor calls ``client.lookup``; the lane's own look-up row has that name as data.
class _Client:
    def __init__(self, lane):
        self.lookup = lane.lookup_answer


def test_a_loose_song_is_asked_once_and_its_tags_wait_for_approval(tmp_path):
    lane = _Lane(tmp_path, album=False)
    lane.answers = [_named()]
    assert lane.step() == "suggested"
    assert lane.asked == [("AQAAprint", 200.0)] and lane.made == [("1.flac", 0.0, None)]
    assert lane.told == [("suggested", timedelta(days=30), ["title", "album", "artist"])]


def test_an_album_stops_at_the_song_that_settles_it_and_asks_the_rest_a_day_later(tmp_path):
    lane = _Lane(tmp_path, 4)
    lane.answers = [_named(f"Song {number}") for number in range(1, 5)]
    assert [lane.step(), lane.step()] == ["asking", "suggested"]
    assert len(lane.asked) == 2 and lane.told[-1][:2] == ("suggested", timedelta(days=1))
    lane.now += timedelta(days=1)
    assert [lane.step(), lane.step()] == ["suggested", "suggested"]
    assert [due for _result, due, _changes in lane.told[1:]] == [timedelta(0), timedelta(days=30)]
    lane.step()
    assert len(lane.asked) == len(lane.made) == 4  # Every song once.


def test_an_answer_is_asked_again_after_thirty_days_with_the_same_fingerprint_and_made_anew_for_a_changed_file(tmp_path):
    lane = _Lane(tmp_path, album=False)
    lane.answers = [_named()] * 3
    lane.step()
    lane.now += timedelta(days=29)
    lane.step()
    assert len(lane.asked) == 1
    lane.now += timedelta(days=2)
    lane.step()
    assert (len(lane.asked), len(lane.made)) == (2, 1)
    lane.now += timedelta(hours=2)
    os.utime(lane.songs[0]["path"], (1, 1))
    lane.step()
    assert (len(lane.asked), len(lane.made)) == (3, 2)


def test_a_song_of_a_cue_sheet_is_read_at_its_own_place(tmp_path):
    lane = _Lane(tmp_path, album=False)
    lane.songs[0].update(start_seconds=3600.04, in_image=True)
    lane.answers = [_named()]
    lane.step()
    assert lane.made == [("1.flac", 3600.04, 200.0)]


def test_a_refusal_for_too_many_requests_stops_the_lane_until_it_is_over_and_keeps_the_fingerprint(tmp_path):
    lane = _Lane(tmp_path, album=False)
    lane.answers = [{"classification": "rate_limited", "recordings": [], "cooldown_seconds": 120}, _named()]
    assert lane.step() == "later" and lane.again == [timedelta(seconds=120)]
    lane.now += timedelta(seconds=119)
    assert lane.step() is None and len(lane.asked) == 1
    lane.now += timedelta(seconds=1)
    assert lane.step() == "suggested"
    assert (len(lane.asked), len(lane.made)) == (2, 1)


def test_a_refused_key_ends_the_look_ups_and_is_said_once_without_it(tmp_path, caplog):
    lane = _Lane(tmp_path, album=False)
    lane.answers = [{"classification": "key_refused", "recordings": []}]
    lane.step()
    lane.now += timedelta(days=1)
    assert lane.step() is None and len(lane.asked) == 1
    assert [record.getMessage() for record in caplog.records] == [
        "AcoustID refused a key: nothing is looked up by sound."]


def test_a_file_that_is_gone_or_holds_no_sound_is_not_asked_about(tmp_path, monkeypatch):
    lane = _Lane(tmp_path, album=False)
    os.remove(lane.songs[0]["path"])
    assert lane.step() == "not_found" and lane.songs[0]["answer"] == "not_readable"
    away = _Lane(tmp_path, album=False)
    os.remove(away.songs[0]["path"])
    monkeypatch.setattr(sound_lookups, "_readable", lambda _root: False)  # Its drive is away.
    assert away.step() == "later" and away.songs[0]["answer"] is None
    assert lane.asked == away.asked == []


def test_a_look_up_no_longer_open_is_dropped_and_an_album_waits_for_discogs(tmp_path):
    closed = _Lane(tmp_path)
    closed.found = None
    assert closed.step() == "not_open" and closed.dropped == 1
    waits = _Lane(tmp_path, discogs_waits=True)
    assert waits.step() == "discogs_waits" and waits.again == [timedelta(days=1)]
    waits.now += timedelta(days=7)
    waits.answers = [_named()]
    waits.step()
    assert len(waits.asked) == 1 and closed.asked == []


@pytest.mark.parametrize("outcome, dropped, given_up, held, told", [
    ("saved", 1, 0, [], []), ("not_open", 0, 1, [], []), ("later", 0, 0, [timedelta(minutes=5)], []),
    ("withdrawn", 0, 0, [timedelta(0)], []), ("refused", 0, 0, [], [("not_found", timedelta(days=30), [])])])
def test_an_approved_release_is_saved_before_anything_is_asked(tmp_path, outcome, dropped, given_up, held, told):
    lane = _Lane(tmp_path)
    lane.outcome = outcome
    lane.approved = {**lane.lookup, "release_group_mbid": "group-album", "decided_by_account_id": 7}
    assert lane.step() == f"release_{outcome}"
    assert lane.saves == [{"library_id": 1, "album_key": "a", "actor_account_id": 7, "release_group_mbid": "group-album", "now": NOW}]
    assert (lane.dropped, lane.given_up, lane.held, lane.told, lane.asked) == (dropped, given_up, held, told, [])
    assert lane.compared == (outcome in ("saved", "refused", "not_open"))  # Its row leaves the Edits Queue.


def test_an_albums_suggestion_is_compared_when_it_comes_and_when_it_goes_not_while_it_stays(tmp_path):
    lane = _Lane(tmp_path, 4)
    lane.answers = [_named(f"Song {number}") for number in range(1, 5)]
    steps = [(lane.step(), lane.compared) for _ in range(4)]
    assert steps == [("asking", 0), ("suggested", 1), ("suggested", 1), ("suggested", 1)]
    lane.found = None
    assert (lane.step(), lane.compared) == ("not_open", 2)


def test_an_album_without_a_suggestion_and_a_loose_song_ask_for_no_comparison(tmp_path):
    unknown = _Lane(tmp_path)
    unknown.answers = [{"classification": "complete", "recordings": []}]
    song = _Lane(tmp_path, album=False)
    song.answers = [_named()]
    assert (unknown.step(), unknown.compared, song.step(), song.compared) == ("not_found", 0, "suggested", 0)


def test_the_lane_asks_for_the_background_comparison_of_its_own_database(monkeypatch):
    from music_app.services import library_browse_postgres

    asked = []
    monkeypatch.setattr(library_browse_postgres, "schedule_musicbrainz_correction_refresh", asked.append)
    build_sound_lookup_worker(config={"ALBUM_HAVEN_APP_DATABASE_URL": "made-up"})._processor._compare()
    assert asked == ["made-up"]


def test_after_a_month_an_album_is_told_by_this_rounds_answers_alone(tmp_path):
    lane = _Lane(tmp_path, 2)
    lane.answers = [_named("Song 1"), _named("Song 2")]
    assert [lane.step(), lane.step()] == ["asking", "suggested"]
    lane.now += timedelta(days=31)
    lane.answers = [{"classification": "complete", "recordings": []}] * 2
    assert [lane.step(), lane.step()] == ["asking", "not_found"]


def test_with_nothing_due_the_matches_are_read_on(tmp_path):
    lane = _Lane(tmp_path)
    lane.due, lane.read = False, 200
    assert lane.processor.process_next(worker_id="w")["processed"] is True
    lane.read = 0
    assert lane.processor.process_next(worker_id="w")["processed"] is False


@pytest.mark.parametrize("missing", ["ACOUSTID_APP_KEY", "ACOUSTID_USER_KEY"])
def test_without_both_keys_nothing_is_looked_up_and_nothing_is_said(missing, caplog):
    worker = build_sound_lookup_worker(config={
        "ACOUSTID_APP_KEY": "made-up", "ACOUSTID_USER_KEY": "made-up", missing: " "})
    assert worker._processor._client is None and caplog.records == []


def test_a_lane_that_looks_nothing_up_still_saves_what_was_approved(tmp_path):
    lane = _Lane(tmp_path)
    lane.processor._client = None
    assert lane.step() is None and lane.asked == []
    lane.approved = {**lane.lookup, "release_group_mbid": "group-album", "decided_by_account_id": 7}
    assert lane.step() == "release_saved"


def test_a_computer_without_a_fingerprint_program_is_said_once_without_a_path(monkeypatch, caplog):
    from music_app.services import ffmpeg_runtime, sound_fingerprint

    monkeypatch.setattr(ffmpeg_runtime, "resolve_ffmpeg_executable", lambda: "C:/somewhere/ffmpeg.exe")
    monkeypatch.setattr(sound_fingerprint, "carried_fpcalc", lambda: None)
    caplog.set_level("INFO")
    worker = build_sound_lookup_worker(config={"ACOUSTID_APP_KEY": "made-up", "ACOUSTID_USER_KEY": "made-up"})
    assert worker._processor._client is None
    assert [record.getMessage() for record in caplog.records] == [
        "Songs are not looked up by sound: this computer has no FFmpeg, or no fingerprint program is carried for it."]
