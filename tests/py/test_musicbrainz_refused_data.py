"""What the MusicBrainz worker does with a decision the database refuses (musicbrainz_refused_data): one record and
nothing more where nothing is refused, else only what is refused is left out and named by its rule."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from psycopg import OperationalError
from psycopg.errors import (
    CardinalityViolation, CheckViolation, InsufficientPrivilege, NumericValueOutOfRange, ProgramLimitExceeded,
    RaiseException, UndefinedColumn, UniqueViolation,
)

from music_app.services.musicbrainz_loose_tracks import LooseTrackProcessor
from music_app.services.musicbrainz_refused_data import record_what_is_accepted, refusal_text
from music_app.services.musicbrainz_untagged_folders import UntaggedFolderProcessor
from tests.py.test_musicbrainz_loose_tracks import _Client, _Jobs, _recording, _stored_track

NOW = datetime(2026, 12, 29, tzinfo=timezone.utc)


class Refused(CheckViolation):
    """As PostgreSQL's: its message quotes the row, its diagnostics name the rule."""

    diag = SimpleNamespace(constraint_name="made_up_check", column_name=None, table_name="made_up")


class Repository:
    """Takes any outcomes but those ``refuses`` says True to."""

    def __init__(self, refuses=lambda _outcomes: False):
        self.refuses, self.records, self.trials = refuses, [], 0

    def record(self, *, outcomes, **_job):
        if self.refuses(outcomes):
            raise Refused("Failing row contains (Harbour Glass)")
        self.records.append(outcomes)

    def refusal(self, *, outcomes, **_job):
        self.trials += 1
        return Refused("Failing row contains (Harbour Glass)") if self.refuses(outcomes) else None


def _outcomes(*album_ids):
    return [{"artist_mbid": "artist", "albums": [
        {"local_album_id": album_id, "state": "release", "release_mbid": f"release-{album_id}",
         "release_group_mbid": "group"} for album_id in album_ids],
        "releases": {f"release-{album_id}": {"release_group_id": "group"} for album_id in album_ids},
        "release_groups": {"group": {}},
        "bonus_joins": [{"bonus_album_id": 2, "main_album_id": 3}, {"bonus_album_id": 4, "main_album_id": 5}]}]


def _named(outcomes):
    return {album["local_album_id"] for outcome in outcomes for album in outcome["albums"]
            if album["state"] == "release"}


def _record(repository, outcomes, holding=()):
    return record_what_is_accepted(repository, job_id=1, worker_id="w", outcomes=outcomes, holding_release=holding,
                                   observed_at=NOW)


def test_outcomes_the_database_takes_are_one_record_and_no_trial():
    repository, outcomes = Repository(), _outcomes(1, 2, 3)
    assert _record(repository, outcomes) is None
    assert repository.records == [outcomes] and repository.records[0] is outcomes and repository.trials == 0


def test_only_the_refused_albums_are_left_out_and_each_is_named_by_its_rule(caplog):
    repository = Repository(lambda outcomes: bool(_named(outcomes) & {3, 7}))
    text = _record(repository, _outcomes(*range(1, 41)), holding=[7])

    assert text == "album 3: Refused: made_up_check; album 7: Refused: made_up_check"
    (stored,) = repository.records
    assert _named(stored) == set(range(1, 41)) - {3, 7}
    assert "release-3" not in stored[0]["releases"] and "group" in stored[0]["release_groups"]
    assert stored[0]["bonus_joins"] == [{"bonus_album_id": 4, "main_album_id": 5}], "a join with an album left out"
    # One without a release reads as not looked up to the end; one holding a release keeps it. Neither is asked at once.
    assert stored[1] == {"kept": {7: "asked_first"}, "albums": [
        {"local_album_id": 3, "state": "unresolved", "diagnostic": "budget_exhausted", "signals": ["asked_first"]}]}
    assert repository.trials <= 23, "found by halves"
    assert text in caplog.text and "Harbour Glass" not in caplog.text


def test_a_refusal_no_album_explains_leaves_out_all_of_them():
    repository = Repository(lambda outcomes: any(outcome.get("release_groups") for outcome in outcomes)
                            and len(_named(outcomes)) != 1)
    assert _record(repository, _outcomes(1, 2)) == "album 1: Refused: made_up_check; album 2: Refused: made_up_check"
    (stored,) = repository.records
    assert _named(stored) == set() and [album["local_album_id"] for album in stored[0]["albums"]] == [1, 2]


def test_a_refusal_that_is_gone_at_the_second_attempt_leaves_out_nothing(caplog):
    caplog.set_level(logging.INFO)
    answers = iter([True])
    repository = Repository(lambda _outcomes: next(answers, False))
    assert _record(repository, _outcomes(1, 2)) is None
    assert _named(repository.records[0]) == {1, 2} and "second attempt" in caplog.text


@pytest.mark.parametrize("error", [CardinalityViolation, NumericValueOutOfRange, ProgramLimitExceeded, RaiseException,
                                   UniqueViolation])
def test_every_error_about_the_data_leaves_out_its_album_only(error):
    class Taking(Repository):
        def record(self, *, outcomes, **_job):
            if 2 in _named(outcomes):
                raise error("the values")
            super().record(outcomes=outcomes)

        def refusal(self, *, outcomes, **_job):
            return error("the values") if 2 in _named(outcomes) else None

    repository = Taking()
    assert _record(repository, _outcomes(1, 2, 3)) == f"album 2: {error.__name__}"
    assert _named(repository.records[0]) == {1, 3}


@pytest.mark.parametrize("error", [OperationalError, InsufficientPrivilege, UndefinedColumn])
def test_a_lost_connection_and_what_every_job_would_meet_are_no_refusal(error):
    def fails(**_options):
        raise error("gone")

    with pytest.raises(error):
        _record(SimpleNamespace(record=fails), _outcomes(1))


def test_a_refusal_is_told_without_its_message():
    assert refusal_text(CheckViolation("Failing row contains (Harbour Glass)")) == "CheckViolation"


def _lane_jobs(jobs, error):
    def store(*_args, **_options):
        raise error

    def finish(**finished):
        jobs.finished.append((finished["state"], finished["classification"], finished.get("safe_error")))

    jobs.store, jobs.finish = store, finish
    return jobs


def _song(error):
    jobs = _lane_jobs(_Jobs(_stored_track()), error)
    return jobs, LooseTrackProcessor(jobs=jobs, now=lambda: NOW, client=_Client(
        search_recordings={"classification": "complete", "recordings": [_recording()]}))


def _folder(error):
    jobs = _lane_jobs(_Jobs({"id": 5, "songs": [{"id": 1}], "named": False, "compared": False, "others": True}), error)
    jobs.claim_due_job = lambda **_claim: {"id": 7, "untagged_folder_id": 5, "attempt_count": 1}
    jobs.load = lambda _folder_id: jobs.track
    return jobs, UntaggedFolderProcessor(jobs=jobs, now=lambda: NOW, client=None)


@pytest.mark.parametrize("lane", [_song, _folder])
def test_a_refused_song_or_folder_ends_its_own_job_and_not_the_pass(lane, caplog):
    jobs, processor = lane(Refused("Failing row contains (Harbour Glass)"))
    assert processor.process_next(worker_id="w") == {"processed": True, "state": "exhausted",
                                                     "classification": "data_refused"}
    assert jobs.finished == [("exhausted", "data_refused", "Refused: made_up_check")] and jobs.steps[-1] == "asked"
    assert "Refused: made_up_check" in caplog.text and "Harbour Glass" not in caplog.text


@pytest.mark.parametrize("lane", [_song, _folder])
def test_a_lost_connection_still_ends_the_pass_of_songs_and_folders(lane):
    jobs, processor = lane(OperationalError("gone"))
    with pytest.raises(OperationalError):
        processor.process_next(worker_id="w")
    assert jobs.finished == []
