"""The one-time passes over stored decisions (the original-year repair, then the track-order
backfill) run batch by batch, each stopping for good once completed; the year repair queues the
decisions the matcher would now make differently."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from music_app.services.musicbrainz_decision_passes import OneTimeDecisionPasses
from music_app.services.musicbrainz_release_identity_postgres import _decided_differently_now

NOW = datetime(2026, 12, 13, tzinfo=timezone.utc)


class Repository:
    def __init__(self, answers, backfill=(None,)):
        self.answers, self.backfill, self.calls = list(answers), list(backfill), []

    def repair_original_years(self, *, limit, observed_at):
        self.calls.append("years")
        return self.answers.pop(0)

    def backfill_track_order_proposals(self, *, limit, observed_at):
        self.calls.append("track_order")
        return self.backfill.pop(0)


def test_the_repair_step_runs_until_completed_then_never_reads_again():
    repository = Repository([{"checked": 500, "total": 700, "repaired": 3, "completed": False},
                             {"checked": 700, "total": 700, "repaired": 4, "completed": True}])
    step = OneTimeDecisionPasses(repository, now=lambda: NOW)

    results = [step.process_next(worker_id="w") for _ in range(4)]

    assert [result["processed"] for result in results] == [True, True, False, False]
    assert results[1]["original_year_repair"]["completed"] is True
    assert repository.calls == ["years", "years", "track_order"], "then the completed backfill is read once"


def test_an_already_completed_repair_is_read_once_per_process():
    repository = Repository([None])
    step = OneTimeDecisionPasses(repository, now=lambda: NOW)

    assert [step.process_next(worker_id="w")["processed"] for _ in range(3)] == [False, False, False]
    assert repository.calls == ["years", "track_order"]


def test_the_track_order_backfill_runs_after_the_year_repair_until_completed():
    repository = Repository([None], [{"checked": 500, "total": 600, "proposed": 2, "completed": False},
                                     {"checked": 600, "total": 600, "proposed": 3, "completed": True}])
    step = OneTimeDecisionPasses(repository, now=lambda: NOW)

    results = [step.process_next(worker_id="w") for _ in range(4)]

    assert [result["processed"] for result in results] == [True, True, False, False]
    assert results[0]["track_order_backfill"] == {"checked": 500, "total": 600, "proposed": 2, "completed": False}
    assert repository.calls == ["years", "track_order", "track_order"]


def _row(**changes):
    return {"state": "release", "album_title": "Вомр", "track_titles": ["Song"], "disc_position": None,
            "signals": ["track_list"], "release_status": "Official", "release_title": "Вомр",
            "release_media": [{"tracks": [{"title": "Песня"}]}], **changes}


@pytest.mark.parametrize("changes, expected", [
    ({}, False),
    ({"release_status": "Pseudo-Release"}, True),
    ({"release_title": "Vomr", "release_media": [{"tracks": [{"title": "Pesnya"}]}]}, True),
    ({"album_title": "Vomr", "release_title": "Vomr", "release_media": []}, False),
    ({"album_title": "Vomr", "disc_position": 2, "signals": ["track_count"]}, True),
    ({"album_title": "Vomr", "disc_position": 2, "signals": ["durations"]}, False),
    ({"state": "release_group", "album_title": "Vomr", "disc_position": 2, "signals": ["track_count"]}, True),
    ({"state": "release_group", "release_status": "Pseudo-Release"}, False),
    ({"state": "release_group", "album_title": "Vomr", "mixed_discs": True}, True),
], ids=["original script", "pseudo-release", "latin release", "latin album", "disc by count",
        "disc by durations", "group disc by count", "group only", "untagged beside a tagged disc"])
def test_which_stored_decisions_the_matcher_now_decides_differently(changes, expected):
    assert _decided_differently_now(_row(**changes)) is expected
