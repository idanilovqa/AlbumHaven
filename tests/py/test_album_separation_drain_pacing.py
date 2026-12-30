"""The album separation pass rests between its batches (album_separation_drain.drain), without a database: work and
rest are measured on a clock of the test's own."""
from __future__ import annotations

from contextlib import nullcontext

import pytest

from music_app.services import album_separation_drain as separation
from music_app.services import foreground_requests


def test_the_pass_rests_as_long_as_each_batch_worked_and_one_second_at_most(monkeypatch):
    clock, events = [0.0], []
    batches = iter([(0.2, 300), (3.0, 100), (0.05, 7), (0.01, None)])

    def batch(_connection, _config, *, limit, announce_in):
        seconds, albums = next(batches)
        clock[0] += seconds
        return None if albums is None else {"albums": albums, "changed": 0, "waiting": 0, "remaining": 0}

    def rest(seconds):
        events.append(round(seconds, 3))
        clock[0] += seconds

    monkeypatch.setattr(separation, "drain_batch", batch)
    monkeypatch.setattr(separation, "wake_for_switched_off_sources", lambda *_arguments: None)
    monkeypatch.setattr(separation.time, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(separation.time, "sleep", rest)
    # Requests in flight come first; their time is no work of the pass.
    monkeypatch.setattr(foreground_requests, "step_aside", lambda: events.append("aside") or rest(5.0) and None)

    totals = separation.drain({}, connect=lambda _url: nullcontext(object()))

    assert totals == {"albums": 407, "changed": 0, "batches": 3}
    assert events == ["aside", 5.0, 0.2, "aside", 5.0, 1.0, "aside", 5.0, 0.05]


@pytest.mark.parametrize("changed", [0, 2])
def test_changed_albums_are_compared_and_their_relations_drained_once_at_the_end(monkeypatch, changed):
    from music_app.services import gallery_projection_postgres, musicbrainz_corrections_postgres

    batches = iter([{"albums": 3, "changed": changed, "waiting": 0, "remaining": 3},
                    {"albums": 3, "changed": 0, "waiting": 0, "remaining": 0}, None])
    started, drained = [], []
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain",
                        lambda config, **_options: drained.append(config["ALBUM_HAVEN_APP_DATABASE_URL"]))
    monkeypatch.setattr(separation, "wake_for_switched_off_sources", lambda *_arguments: None)
    monkeypatch.setattr(separation, "drain_batch", lambda *_arguments, **_options: next(batches))
    monkeypatch.setattr(musicbrainz_corrections_postgres, "request_correction_refresh",
                        lambda config: started.append(config["ALBUM_HAVEN_APP_DATABASE_URL"]))
    separation.drain({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://library"}, connect=lambda _url: nullcontext(object()))
    assert started == drained == (["postgresql://library"] if changed else [])
