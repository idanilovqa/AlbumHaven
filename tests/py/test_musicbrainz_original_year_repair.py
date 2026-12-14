"""The one-time original-year repair runs batch by batch, stops for good once completed, and
queues the decisions the matcher would now make differently."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from music_app.services.musicbrainz_original_year_repair import OriginalYearRepair
from music_app.services.musicbrainz_release_identity_postgres import _decided_differently_now

NOW = datetime(2026, 12, 13, tzinfo=timezone.utc)


class Repository:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), 0

    def repair_original_years(self, *, limit, observed_at):
        self.calls += 1
        return self.answers.pop(0)


def test_the_repair_step_runs_until_completed_then_never_reads_again():
    repository = Repository([{"checked": 500, "total": 700, "repaired": 3, "completed": False},
                             {"checked": 700, "total": 700, "repaired": 4, "completed": True}])
    step = OriginalYearRepair(repository, now=lambda: NOW)

    results = [step.process_next(worker_id="w") for _ in range(4)]

    assert [result["processed"] for result in results] == [True, True, False, False]
    assert results[1]["original_year_repair"]["completed"] is True
    assert repository.calls == 2


def test_an_already_completed_repair_is_read_once_per_process():
    repository = Repository([None])
    step = OriginalYearRepair(repository, now=lambda: NOW)

    assert [step.process_next(worker_id="w")["processed"] for _ in range(3)] == [False, False, False]
    assert repository.calls == 1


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
