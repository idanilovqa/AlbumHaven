"""The Latin readings of titles are stored between jobs too, not only once no job is waiting."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone

from music_app.services import musicbrainz_enrichment_worker as worker_module
from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain

NOW = datetime(2026, 7, 1, tzinfo=timezone.utc)
IDLE = {"processed": False, "state": "idle"}
DONE = {"processed": True, "state": "succeeded"}


class Step:
    def __init__(self, calls, name, result):
        self.calls, self.name, self.result = calls, name, result

    def process_next(self, *, worker_id, min_priority=None):
        self.calls.append(self.name)
        return self.result


def _chain(calls, store, *, clock=lambda: NOW, artists=DONE):
    return MusicBrainzEnrichmentChain(Step(calls, "artist", artists), Step(calls, "album", IDLE), now=clock,
                                      store_latin_readings=store)


def test_a_waiting_queue_never_holds_the_readings_back():
    calls = []
    chain = _chain(calls, lambda: calls.append("readings"))
    assert chain.process_next(worker_id="w") == DONE
    assert calls == ["artist", "readings"], "after the job, which waits for nothing"


def test_the_jobs_of_one_minute_store_readings_once():
    calls, times = [], [NOW]
    chain = _chain(calls, lambda: calls.append("readings"), clock=lambda: times[0])
    for second in range(0, 121):
        times[0] = NOW + timedelta(seconds=second)
        chain.process_next(worker_id=f"w-lane{second % 4}")
    assert calls.count("artist") == 121 and calls.count("readings") == 3


def test_a_lane_never_waits_for_the_readings_another_stores():
    calls, storing, release = [], threading.Event(), threading.Event()
    times = [NOW]

    def store():
        calls.append("readings")
        storing.set()
        assert release.wait(10)

    chain = _chain(calls, store, clock=lambda: times[0])
    first = threading.Thread(target=chain.process_next, kwargs={"worker_id": "a"})
    first.start()
    try:
        assert storing.wait(10)
        times[0] = NOW + timedelta(minutes=5)  # The first ones take longer than the interval.
        assert chain.process_next(worker_id="b") == DONE
        assert calls.count("readings") == 1
    finally:
        release.set()
        first.join(10)


def test_an_idle_queue_leaves_the_readings_to_its_own_step():
    calls = []
    _chain(calls, lambda: calls.append("readings"), artists=IDLE).process_next(worker_id="w")
    assert calls == ["artist", "album"]


def test_failed_readings_keep_the_finished_job_and_name_no_title(caplog):
    def store():
        raise RuntimeError("a private title")

    with caplog.at_level(logging.WARNING):
        assert _chain([], store).process_next(worker_id="w") == DONE
    assert "RuntimeError" in caplog.text and "a private title" not in caplog.text


def test_the_applications_worker_stores_them(monkeypatch):
    stored = []
    monkeypatch.setattr(worker_module.MusicBrainzReleaseIdentityPostgresRepository, "refresh_latin_titles",
                        lambda _self: stored.append(True))
    for step, method, result in (("MusicBrainzLookupQueuePostgresRepository", "advance", None),
                                 ("MusicBrainzAlbumReleaseProcessor", "process_next", IDLE),
                                 ("ArtistFamilyLinks", "process_next", IDLE),
                                 ("AlbumMemberPresence", "process_next", IDLE),
                                 ("MusicBrainzContributionsPostgresRepository", "fill_next", None),
                                 ("MusicBrainzContributionsPostgresRepository", "take_due_lookups",
                                  {"discogs_releases": (), "series": (), "artists": ()}),
                                 ("MusicBrainzArtistEnrichmentProcessor", "process_next", DONE)):
        monkeypatch.setattr(getattr(worker_module, step), method, lambda _self, answer=result, **_kwargs: answer)
    for build in ("_loose_tracks_processor", "_untagged_folders_processor"):
        monkeypatch.setattr(worker_module, build, lambda *_args: None)
    monkeypatch.setattr(worker_module, "track_identity_enabled", lambda _config: False)
    worker = worker_module.build_musicbrainz_enrichment_worker(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused.invalid/none"})
    assert worker._processor.process_next(worker_id="w") == DONE
    assert stored == [True]
