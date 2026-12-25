"""The one-time passes over stored decisions (the original-year repair, the track-order
backfill, the release-group editions and then tags passes) run batch by batch, each stopping for good once completed; the year repair queues the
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


def test_the_release_group_editions_pass_runs_after_the_track_order_backfill_and_only_with_a_client(monkeypatch):
    from music_app.services import musicbrainz_decision_passes as passes

    runs = [{"checked": 20, "total": 30, "requeued": 1, "completed": False},
            {"checked": 30, "total": 30, "requeued": 2, "completed": True}]
    seen = []
    monkeypatch.setattr(passes, "backfill_release_group_editions",
                        lambda repository, client, *, observed_at, limit: seen.append(limit) or runs.pop(0))
    monkeypatch.setattr(passes, "backfill_release_group_tags", lambda repository, client, *, observed_at, limit: None)
    monkeypatch.setattr(passes, "backfill_edition_placement", lambda repository, client, *, observed_at, limit: None)
    step = OneTimeDecisionPasses(Repository([None]), now=lambda: NOW, client=object())

    results = [step.process_next(worker_id="w") for _ in range(3)]

    assert [result["processed"] for result in results] == [True, True, False]
    assert results[1]["release_group_editions_backfill"]["requeued"] == 2
    assert seen == [20, 20], "one MusicBrainz request per group, 20 groups a pass"
    assert OneTimeDecisionPasses(Repository([None]), now=lambda: NOW).process_next(worker_id="w") == {
        "processed": False}, "without a client the pass never runs"


def test_the_release_group_tags_pass_runs_after_the_editions_pass_and_only_with_a_client(monkeypatch):
    from music_app.services import musicbrainz_decision_passes as passes

    order = []
    editions = [{"checked": 30, "total": 30, "requeued": 0, "completed": True}]
    tags = [{"checked": 20, "total": 25, "completed": False}, {"checked": 25, "total": 25, "completed": True}]
    monkeypatch.setattr(passes, "backfill_release_group_editions",
                        lambda repository, client, *, observed_at, limit: order.append("editions") or editions.pop(0))
    monkeypatch.setattr(passes, "backfill_release_group_tags",
                        lambda repository, client, *, observed_at, limit: order.append(("tags", limit)) or tags.pop(0))
    monkeypatch.setattr(passes, "backfill_edition_placement", lambda repository, client, *, observed_at, limit: None)
    step = OneTimeDecisionPasses(Repository([None]), now=lambda: NOW, client=object())

    results = [step.process_next(worker_id="w") for _ in range(4)]

    assert [result["processed"] for result in results] == [True, True, True, False]
    assert order == ["editions", ("tags", 20), ("tags", 20)], "never both at once; one lookup per group, 20 a pass"
    assert results[2]["release_group_tags_backfill"] == {"checked": 25, "total": 25, "completed": True}


def test_the_edition_placement_pass_runs_last_and_only_with_a_client(monkeypatch):
    from music_app.services import musicbrainz_decision_passes as passes

    order = []
    placed = [{"checked": 20, "total": 25, "completed": False}, {"checked": 25, "total": 25, "completed": True}]
    for name in ("editions", "tags"):
        monkeypatch.setattr(passes, f"backfill_release_group_{name}",
                            lambda repository, client, *, observed_at, limit, name=name: order.append(name))
    monkeypatch.setattr(passes, "backfill_edition_placement",
                        lambda repository, client, *, observed_at, limit: order.append(limit) or placed.pop(0))
    step = OneTimeDecisionPasses(Repository([None]), now=lambda: NOW, client=object())

    results = [step.process_next(worker_id="w") for _ in range(3)]

    assert [result["processed"] for result in results] == [True, True, False]
    assert order == ["editions", "tags", 20, 20], "at most one MusicBrainz request per group, 20 groups a pass"
    assert results[1]["edition_placement_backfill"] == {"checked": 25, "total": 25, "completed": True}
    assert OneTimeDecisionPasses(Repository([None]), now=lambda: NOW).process_next(worker_id="w") == {
        "processed": False}, "without a client the pass never runs"
