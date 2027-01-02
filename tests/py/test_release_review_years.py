"""The reviews of an older year: what may be asked for, how far it has come, and the job that reads on."""
from datetime import date
from types import SimpleNamespace

import pytest

from music_app.services import release_review_years as years
from music_app.services.release_review_archives import ARCHIVES

TODAY = date(2027, 1, 1)


class _Catalog:
    def __init__(self, asked=(), states=None):
        self.asked, self.states = list(asked), states or {}

    def ask_review_year(self, year, account_id): self.asked.append((year, account_id))
    def review_years_asked(self, account_id=None):
        return sorted({year for year, who in self.asked if account_id in (None, who)}, reverse=True)
    def archive_states(self): return self.states


@pytest.mark.parametrize(("year", "allowed"), [(2020, True), (2000, True), (1999, False), (2025, False), (2027, False)])
def test_only_a_year_before_the_ones_already_read_can_be_asked_for(year, allowed):
    assert years.year_can_be_asked(year, TODAY) is allowed


def test_the_sites_are_read_back_to_the_oldest_year_anyone_asked_for():
    assert years.oldest_day_asked(_Catalog()) == date(2025, 1, 1)
    assert years.oldest_day_asked(_Catalog([(2022, 1), (2019, 2)])) == date(2019, 1, 1)


def test_a_member_sees_only_their_own_years_with_how_far_each_has_come():
    read = {name: {"oldest": date(2021, 12, 30)} for name in ARCHIVES}
    catalog = _Catalog([(2022, 1), (2020, 1), (2018, 2)], read)
    assert years.years_of(catalog, 1) == {"first": 2000, "complete_from": 2022, "years": [
        {"year": 2022, "sites": len(ARCHIVES), "sites_read": len(ARCHIVES), "ready": True},
        {"year": 2020, "sites": len(ARCHIVES), "sites_read": 0, "ready": False},
    ]}
    assert years.years_of(catalog, 3) == {"first": 2000, "complete_from": 2022, "years": []}
    # Nothing read yet, or a site that has no older page: the years already shown stay, the oldest is the first.
    assert years.years_of(_Catalog(), 1)["complete_from"] == 2025
    ended = {name: {"last_page_reached": True} for name in ARCHIVES}
    assert years.years_of(_Catalog(states=ended), 1)["complete_from"] == 2000


def test_asking_queues_the_read_once_and_not_at_all_for_a_year_already_read(monkeypatch):
    queued = []
    monkeypatch.setattr("music_app.worker.enqueue", lambda _config, kind, **options: queued.append((kind, options)))
    catalog = _Catalog(states={name: {"oldest": date(2021, 12, 30)} for name in ARCHIVES})
    assert years.ask_for_year({}, catalog, 2022, 7)["ready"] is True and queued == []
    assert years.ask_for_year({}, catalog, 2020, 7)["ready"] is False
    assert queued == [(years.REVIEW_YEARS_JOB_KIND, {"dedupe_key": "years", "delay_seconds": 0.0})]
    assert catalog.asked == [(2022, 7), (2020, 7)]


def test_the_job_reads_a_batch_and_queues_the_next_until_the_year_is_read(monkeypatch):
    queued, reads = [], []
    catalog = _Catalog([(2020, 1)])

    def read_archives(_catalog, _fetch, _today, *, oldest, **_rest):
        reads.append(oldest)
        if len(reads) == 2:
            catalog.states = {name: {"last_page_reached": True} for name in ARCHIVES}

    monkeypatch.setattr(years, "read_archives", read_archives)
    monkeypatch.setattr("music_app.services.release_catalog.PostgresReleaseCatalog", lambda *_a, **_k: catalog)
    monkeypatch.setattr("music_app.services.release_refresh._job_connection", lambda _config: None)
    monkeypatch.setattr("music_app.worker.enqueue", lambda _config, kind, **options: queued.append((kind, options)))
    context = SimpleNamespace(config={}, checkpoint=lambda: None, progress=lambda **_: None)
    years.run_review_years_job(context)
    assert reads == [date(2020, 1, 1)] and [options["dedupe_key"] for _kind, options in queued] == ["years"]
    years.run_review_years_job(context)
    assert len(reads) == 2 and len(queued) == 1


def test_the_job_reads_nothing_when_no_year_is_asked_for(monkeypatch):
    monkeypatch.setattr(years, "read_archives", lambda *_a, **_k: pytest.fail("nothing was asked for"))
    monkeypatch.setattr("music_app.services.release_catalog.PostgresReleaseCatalog", lambda *_a, **_k: _Catalog())
    monkeypatch.setattr("music_app.services.release_refresh._job_connection", lambda _config: None)
    years.run_review_years_job(SimpleNamespace(config={}, checkpoint=lambda: None, progress=lambda **_: None))
