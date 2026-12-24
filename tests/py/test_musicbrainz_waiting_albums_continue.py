"""An album a matcher job's requests did not reach is asked by the artist's next job, not only by the sweep."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from music_app.services import musicbrainz_release_identity as matcher

NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)


class _Repository:
    def __init__(self):
        self.enqueued, self.finished = [], []

    def claim_due_job(self, **_options):
        return {"id": 3, "local_artist_id": 11, "target_kind": "artist", "attempt_count": 0}

    def load_context(self, **_options):
        return [{"local_name": "Fixture Harbour", "artist_mbid": "mbid", "albums": []}]

    def enqueue(self, **options):
        self.enqueued.append(options)
        return 1

    def finish(self, **options):
        self.finished.append(options["state"])

    def __getattr__(self, _name):
        return lambda *_args, **_options: None


@pytest.mark.parametrize("diagnostic, queued", (("budget_exhausted", True), ("no_title_match", False)))
def test_a_job_that_leaves_an_album_waiting_queues_its_artist_again_after_a_rest(monkeypatch, diagnostic, queued):
    monkeypatch.setattr(matcher, "resolve_album_releases", lambda _context, client: {
        "classification": "complete", "albums": [{"local_album_id": 5, "state": "unresolved", "diagnostic": diagnostic}]})
    repository = _Repository()
    processor = matcher.MusicBrainzAlbumReleaseProcessor(repository=repository, client=None, now=lambda: NOW)
    monkeypatch.setattr(processor, "_size_new_series", lambda _observed_at: None)

    assert processor.process_next(worker_id="worker")["state"] == "succeeded"

    assert repository.finished == ["succeeded"] and matcher.ASK_WAITING_AGAIN_IN.total_seconds() >= 60
    assert repository.enqueued == ([{"reason": "album_release_continues", "local_artist_id": 11,
                                     "observed_at": NOW + matcher.ASK_WAITING_AGAIN_IN}] if queued else [])
