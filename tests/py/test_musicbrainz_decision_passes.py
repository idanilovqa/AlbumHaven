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

    def backfill_genre_missing_flags(self, *, limit, observed_at):
        self.calls.append("genre_missing")
        return self.genre_missing.pop(0) if getattr(self, "genre_missing", None) else None

    def due_group_originals(self, *, limit):
        return []


def test_the_repair_step_runs_until_completed_then_never_reads_again():
    repository = Repository([{"checked": 500, "total": 700, "repaired": 3, "completed": False},
                             {"checked": 700, "total": 700, "repaired": 4, "completed": True}])
    step = OneTimeDecisionPasses(repository, now=lambda: NOW)

    results = [step.process_next(worker_id="w") for _ in range(4)]

    assert [result["processed"] for result in results] == [True, True, False, False]
    assert results[1]["original_year_repair"]["completed"] is True
    assert repository.calls == ["years", "years", "track_order", "genre_missing"], "then each completed pass is read once"


def test_an_already_completed_repair_is_read_once_per_process():
    repository = Repository([None])
    step = OneTimeDecisionPasses(repository, now=lambda: NOW)

    assert [step.process_next(worker_id="w")["processed"] for _ in range(3)] == [False, False, False]
    assert repository.calls == ["years", "track_order", "genre_missing"]


def test_two_lanes_at_the_same_pass_take_away_that_one_only():
    """The second lane begins the year repair while the first is still at it, and both are told that it is complete."""
    class Meeting(Repository):
        meets = True

        def repair_original_years(self, *, limit, observed_at):
            if self.meets:
                self.meets = False
                step.process_next(worker_id="second")
            return super().repair_original_years(limit=limit, observed_at=observed_at)

    done = {"checked": 7, "total": 7, "repaired": 0, "completed": True}
    repository = Meeting([done, done], [{"checked": 7, "total": 7, "proposed": 1, "completed": True}])
    step = OneTimeDecisionPasses(repository, now=lambda: NOW)

    results = [step.process_next(worker_id="first") for _ in range(2)]

    assert "track_order_backfill" in results[1], "the next pass still runs"
    assert repository.calls == ["years", "years", "track_order"]

    # Every pass complete already: the second lane empties the list while the first is at its first pass.
    repository = Meeting([None, None])
    step = OneTimeDecisionPasses(repository, now=lambda: NOW)
    assert step.process_next(worker_id="first")["processed"] is False


def test_the_track_order_backfill_runs_after_the_year_repair_until_completed():
    repository = Repository([None], [{"checked": 500, "total": 600, "proposed": 2, "completed": False},
                                     {"checked": 600, "total": 600, "proposed": 3, "completed": True}])
    step = OneTimeDecisionPasses(repository, now=lambda: NOW)

    results = [step.process_next(worker_id="w") for _ in range(4)]

    assert [result["processed"] for result in results] == [True, True, False, False]
    assert results[0]["track_order_backfill"] == {"checked": 500, "total": 600, "proposed": 2, "completed": False}
    assert repository.calls == ["years", "track_order", "track_order", "genre_missing"]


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
    monkeypatch.setattr(passes, "read_due_editions", lambda repository, client: None)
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
    monkeypatch.setattr(passes, "read_due_editions", lambda repository, client: None)
    step = OneTimeDecisionPasses(Repository([None]), now=lambda: NOW, client=object())

    results = [step.process_next(worker_id="w") for _ in range(4)]

    assert [result["processed"] for result in results] == [True, True, True, False]
    assert order == ["editions", ("tags", 20), ("tags", 20)], "never both at once; one lookup per group, 20 a pass"
    assert results[2]["release_group_tags_backfill"] == {"checked": 25, "total": 25, "completed": True}


def test_waiting_editions_are_read_after_the_one_time_passes_as_they_come_and_only_with_a_client(monkeypatch):
    from music_app.services import musicbrainz_decision_passes as passes

    order, reads = [], [{"groups": 20, "left": 3}, None, {"groups": 1, "left": 0}]
    for name in ("editions", "tags"):
        monkeypatch.setattr(passes, f"backfill_release_group_{name}",
                            lambda repository, client, *, observed_at, limit, name=name: order.append(name))
    monkeypatch.setattr(passes, "read_due_editions", lambda repository, client: order.append("read") or reads.pop(0))
    step = OneTimeDecisionPasses(Repository([None]), now=lambda: NOW, client=object())

    results = [step.process_next(worker_id="w") for _ in range(3)]

    assert [result["processed"] for result in results] == [True, False, True]
    assert order == ["editions", "tags", "read", "read", "read"]
    assert results[0]["edition_placement"] == {"groups": 20, "left": 3}
    assert OneTimeDecisionPasses(Repository([None]), now=lambda: NOW).process_next(worker_id="w") == {
        "processed": False}, "without a client nothing is read"


def test_the_originals_of_albums_listed_in_several_editions_are_read_after_the_waiting_editions(monkeypatch):
    from music_app.services import musicbrainz_decision_passes as passes

    order, reads = [], [{"groups": 20}, None]
    for name in ("editions", "tags"):
        monkeypatch.setattr(passes, f"backfill_release_group_{name}",
                            lambda repository, client, *, observed_at, limit: None)
    monkeypatch.setattr(passes, "read_due_editions", lambda repository, client: order.append("editions"))
    monkeypatch.setattr(passes, "read_due_originals", lambda repository, client, *, observed_at:
                        order.append("originals") or reads.pop(0))
    step = OneTimeDecisionPasses(Repository([None]), now=lambda: NOW, client=object())

    results = [step.process_next(worker_id="w") for _ in range(2)]

    assert results == [{"processed": True, "state": "succeeded", "group_originals": {"groups": 20}},
                       {"processed": False}]
    assert order == ["editions", "originals"] * 2
    assert OneTimeDecisionPasses(Repository([None]), now=lambda: NOW).process_next(worker_id="w") == {
        "processed": False}, "without a client nothing is read"


def test_the_genre_missing_pass_runs_after_the_tags_pass_until_completed_and_needs_no_client():
    repository = Repository([None])
    repository.genre_missing = [{"checked": 500, "total": 700, "completed": False},
                                {"checked": 700, "total": 700, "completed": True}]
    step = OneTimeDecisionPasses(repository, now=lambda: NOW)

    results = [step.process_next(worker_id="w") for _ in range(3)]

    assert [result["processed"] for result in results] == [True, True, False]
    assert results[1]["genre_missing_backfill"] == {"checked": 700, "total": 700, "completed": True}
    assert repository.calls == ["years", "track_order", "genre_missing", "genre_missing"], "once completed, never again"


def test_the_release_group_refresh_never_runs_at_start_up_then_once_a_minute_at_most_and_only_with_a_client(monkeypatch):
    from datetime import timedelta

    from music_app.services import musicbrainz_decision_passes as passes

    for name in ("backfill_release_group_editions", "backfill_release_group_tags"):
        monkeypatch.setattr(passes, name, lambda repository, client, *, observed_at, limit: None)
    monkeypatch.setattr(passes, "read_due_editions", lambda repository, client: None)
    ran, clock = [], [NOW]
    monkeypatch.setattr(passes, "refresh_release_groups", lambda repository, client, *, observed_at:
                        ran.append(observed_at) or {"checked": 20, "stored": 18})
    step = OneTimeDecisionPasses(Repository([None]), now=lambda: clock[0], client=object())

    def after(**passed):
        clock[0] = NOW + timedelta(**passed)
        return step.process_next(worker_id="w")

    assert after() == {"processed": False} and after(minutes=9, seconds=59) == {"processed": False}
    assert after(minutes=10)["release_group_refresh"] == {"checked": 20, "stored": 18}
    assert after(minutes=10, seconds=59) == {"processed": False}, "the other idle steps get their turn"
    assert after(minutes=11)["processed"] is True
    assert len(ran) == 2
    alone = OneTimeDecisionPasses(Repository([None]), now=lambda: clock[0])
    alone.process_next(worker_id="w")
    clock[0] = NOW + timedelta(days=1)
    assert alone.process_next(worker_id="w") == {"processed": False} and len(ran) == 2, "never without a client"


class _Groups:
    def __init__(self, *rows):
        self.rows, self.limits, self.stored = [{"mbid": mbid, "decided": decided} for mbid, decided in rows], [], []

    def stale_release_groups(self, *, limit, now):
        self.limits.append(limit)
        return self.rows[:limit]

    def store_refreshed_groups(self, *, groups, asked, observed_at):
        self.stored.append(([group["id"] for group in groups], asked))


class _Lookups:
    def __init__(self, **answers):
        self.answers, self.calls = answers, []

    def lookup_release_group(self, mbid):
        self.calls.append(mbid)
        answer = self.answers.get(mbid, "complete")
        return {"classification": answer, **({"release_group": {"id": "merged-into"}} if answer == "complete" else {})}


@pytest.mark.parametrize("stale", [30, 50_000])
def test_a_refresh_asks_for_one_small_batch_however_many_groups_wait(stale):
    from music_app.services.musicbrainz_release_identity import refresh_release_groups

    repository, client = _Groups(*((f"group-{index}", True) for index in range(stale))), _Lookups()

    assert refresh_release_groups(repository, client, observed_at=NOW) == {"checked": 20, "stored": 20}
    assert (len(client.calls), repository.limits, len(repository.stored)) == (20, [20], 1)


def test_a_refresh_skips_groups_no_album_uses_passes_gone_ones_and_stops_at_an_unanswered_one():
    from music_app.services.musicbrainz_release_identity import refresh_release_groups

    repository = _Groups(("used", True), ("unused", False), ("gone", True), ("down", True), ("later", True))
    client = _Lookups(gone="not_found", down="rate_limited")

    assert refresh_release_groups(repository, client, observed_at=NOW) == {"checked": 3, "stored": 1}
    assert client.calls == ["used", "gone", "down"], "a group no album uses is never asked for"
    assert repository.stored == [(["used"], ["used", "unused", "gone"])], "stored under the id the album holds"

    waiting = _Groups(("down", True))
    assert refresh_release_groups(waiting, client, observed_at=NOW) is None and waiting.stored == []
