"""The one-time original-year repair runs batch by batch and stops for good once completed."""
from __future__ import annotations

from datetime import datetime, timezone

from music_app.services.musicbrainz_original_year_repair import OriginalYearRepair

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
