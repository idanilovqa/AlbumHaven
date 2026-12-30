"""An album a matcher job's requests did not reach is asked by the artist's next job, not only by the sweep."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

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
        "classification": "complete", "albums": [
            {"local_album_id": 4, "state": "unresolved", "diagnostic": "no_title_match"},
            {"local_album_id": 5, "state": "unresolved", "diagnostic": diagnostic}]})
    repository = _Repository()
    processor = matcher.MusicBrainzAlbumReleaseProcessor(repository=repository, client=None, now=lambda: NOW)
    monkeypatch.setattr(processor, "_size_new_series", lambda _observed_at: None)

    assert processor.process_next(worker_id="worker")["state"] == "succeeded"

    assert repository.finished == ["succeeded"] and matcher.ASK_WAITING_AGAIN_IN.total_seconds() >= 60
    assert repository.enqueued == ([{"reason": "album_release_continues", "local_artist_id": 11,
                                     "observed_at": NOW + matcher.ASK_WAITING_AGAIN_IN}] if queued else [])


class _Library(_Repository):
    """One artist's albums with their stored decisions; each queued continuation is run as the next job."""

    def __init__(self, stored, *, reason="artist_identity_changed"):
        super().__init__()
        self.stored, self.reason, self.asked = dict(stored), reason, []

    def claim_due_job(self, **_options):
        return {**super().claim_due_job(), "reason": self.reason}

    def load_context(self, **_options):
        def state(result):
            if not result:
                return None
            if result["diagnostic"] != "budget_exhausted":
                return "decided"
            return "asked_first" if "asked_first" in result["signals"] else "waiting"

        return [{"local_name": "Fixture Harbour", "artist_mbid": "mbid", "albums": [
            {"id": key, "title": f"Album {key}", "stored_state": state(result)} for key, result in self.stored.items()]}]

    def record(self, *, outcomes, **_options):
        self.stored.update({result["local_album_id"]: result for outcome in outcomes for result in outcome["albums"]})


def _run(monkeypatch, library, *, cost, requests, most_jobs=12):
    """Runs jobs until none is queued; ``requests`` is what one job may ask, ``cost`` what each album takes."""
    def resolve(context, client):
        left, results = requests, []
        library.asked.append([album["id"] for album in context["albums"]])
        for album in context["albums"]:
            reached, left = cost[album["id"]] <= left, max(0, left - cost[album["id"]])
            results.append({"local_album_id": album["id"], "state": "unresolved", "signals": [],
                            "diagnostic": "no_title_match" if reached else "budget_exhausted"})
        return {"classification": "complete", "albums": results}

    monkeypatch.setattr(matcher, "resolve_album_releases", resolve)
    processor = matcher.MusicBrainzAlbumReleaseProcessor(repository=library, client=None, now=lambda: NOW)
    monkeypatch.setattr(processor, "_size_new_series", lambda _observed_at: None)
    for job in range(1, most_jobs + 1):
        library.enqueued = []
        processor.process_next(worker_id="worker")
        if not library.enqueued:
            return job
        library.reason = library.enqueued[0]["reason"]
    raise AssertionError(f"still queued after {most_jobs} jobs")


def test_each_next_job_asks_the_albums_the_one_before_did_not_reach(monkeypatch):
    library = _Library(dict.fromkeys(range(1, 7)))
    jobs = _run(monkeypatch, library, cost=dict.fromkeys(range(1, 7), 2), requests=4)
    assert jobs == 3
    assert [asked[:2] for asked in library.asked] == [[1, 2], [3, 4], [5, 6]]
    assert {result["diagnostic"] for result in library.stored.values()} == {"no_title_match"}, \
        "an album decided before keeps its decision where a later job does not reach it"


@pytest.mark.parametrize("greedy", [1, 2, 4])
def test_an_album_that_takes_more_than_a_job_is_asked_first_once_and_then_queues_no_further_job(monkeypatch, greedy):
    library = _Library(dict.fromkeys(range(1, 5)))
    cost = {**dict.fromkeys(range(1, 5), 2), greedy: 99}

    assert _run(monkeypatch, library, cost=cost, requests=10) <= 3

    assert {key for key, result in library.stored.items() if result["diagnostic"] == "budget_exhausted"} == {greedy}
    assert library.stored[greedy]["signals"] == ["asked_first"]
    # The usual re-check asks it again, once.
    library.reason = "album_release_sweep"
    assert _run(monkeypatch, library, cost=cost, requests=10) <= 2
    assert library.stored[greedy]["signals"] == ["asked_first"]


def test_jobs_that_finish_no_album_end_after_a_few_however_many_albums_the_artist_has(monkeypatch):
    library = _Library(dict.fromkeys(range(1, 60)))
    assert _run(monkeypatch, library, cost=dict.fromkeys(range(1, 60), 5), requests=4) == 4
    assert {tuple(result["signals"]) for result in library.stored.values()} == {("asked_first",)}


def test_an_only_album_that_takes_more_than_a_job_queues_none_and_a_copy_is_no_turn(monkeypatch):
    # An album without a local artist has a job of its own: the sweep asked it again every quarter of an hour.
    from music_app.services.musicbrainz_waiting_albums import settle_waiting

    waiting = {"local_album_id": 7, "state": "unresolved", "diagnostic": "budget_exhausted", "signals": []}
    copy = {"local_album_id": 8, "state": "unresolved", "diagnostic": "duplicate", "signals": []}
    outcome = {"albums": [copy, waiting]}
    assert settle_waiting({"albums": [{"id": 8}, {"id": 7}]}, outcome, continues=False) is False
    assert outcome["albums"] == [copy, {**waiting, "signals": ["asked_first"]}]


def test_an_album_the_user_unlinked_stores_no_turn_and_queues_no_job_after_the_next(monkeypatch):
    library = _Library(dict.fromkeys(range(1, 4)))
    record = library.record

    def without_unlinked(**options):
        record(**options)
        library.stored[2] = None

    library.record = without_unlinked
    assert _run(monkeypatch, library, cost={1: 2, 2: 99, 3: 2}, requests=4) <= 3
    assert library.stored[3]["diagnostic"] == "no_title_match"


def _held(*states, diagnostic="no_title_match", state="unresolved", unfinished=True, continues=False,
          holding="stored_release"):
    """The outcome for albums 1, 2, .. that hold a match, their next decision ``unfinished``."""
    from music_app.services.musicbrainz_waiting_albums import settle_waiting

    context = {"albums": [{"id": key, "stored_state": stored, holding: True} for key, stored in enumerate(states, 1)]}
    outcome = {"albums": [{"local_album_id": key, "state": state, "diagnostic": diagnostic, "signals": [],
                           **({"unfinished": True} if unfinished else {})} for key in range(1, len(states) + 1)]}
    queued = settle_waiting(context, outcome, continues=continues)
    return queued, outcome["kept"], [album["local_album_id"] for album in outcome["albums"]]


@pytest.mark.parametrize("result", [{"diagnostic": "budget_exhausted", "unfinished": False}, {"diagnostic": "no_title_match"},
                                    {"diagnostic": None, "state": "release_group"}, {"diagnostic": None, "state": "release"}])
def test_a_request_left_out_never_replaces_the_release_an_album_holds(result):
    # The first had its turn; the next job asks the second first.
    assert _held(None, None, **result) == (True, {1: "asked_first", 2: "asked_again"}, [])
    # That job, and the one after it, where the same requests are left out again.
    assert _held("waiting", "asked_first", continues=True, **result) == (False, {1: "asked_first", 2: "asked_first"}, [])
    # Decided by the job before: nothing changes, not even its mark.
    assert _held("waiting", "decided", continues=True, **result) == (False, {1: "asked_first"}, [])


@pytest.mark.parametrize("result", [{"diagnostic": "budget_exhausted", "unfinished": False}, {"diagnostic": "no_title_match"}])
def test_a_request_left_out_never_takes_the_release_group_an_album_holds(result):
    result["holding"] = "stored_group"
    assert _held(None, None, **result) == (True, {1: "asked_first", 2: "asked_again"}, [])
    assert _held("waiting", "asked_first", continues=True, **result) == (False, {1: "asked_first", 2: "asked_first"}, [])
    assert _held("waiting", "decided", continues=True, **result) == (False, {1: "asked_first"}, [])


@pytest.mark.parametrize("result", [{"state": "release", "diagnostic": None}, {"state": "release_group", "diagnostic": None},
                                    {"unfinished": False}])
def test_what_is_found_or_answered_whole_replaces_a_release_group(result):
    assert _held(None, holding="stored_group", **result) == (False, {}, [1])


def test_a_decision_every_request_was_asked_for_replaces_the_release():
    assert _held(None, unfinished=False) == (False, {}, [1])


def test_an_album_without_a_release_is_decided_on_what_was_asked():
    from music_app.services.musicbrainz_waiting_albums import settle_waiting

    outcome = {"albums": [{"local_album_id": 1, "state": "release", "diagnostic": None, "signals": ["durations"],
                           "unfinished": True}]}
    assert settle_waiting({"albums": [{"id": 1}]}, outcome, continues=False) is False
    assert outcome == {"kept": {}, "albums": [{"local_album_id": 1, "state": "release", "diagnostic": None,
                                               "signals": ["durations"]}]}


def test_the_first_sweep_after_a_start_leaves_out_the_weekly_look_ups(monkeypatch):
    repository = _Repository()
    monkeypatch.setattr(repository, "claim_due_job", lambda **_options: None, raising=False)
    monkeypatch.setattr(repository, "enqueue", lambda **options: repository.enqueued.append(options) or 0)
    clock = {"now": NOW}
    processor = matcher.MusicBrainzAlbumReleaseProcessor(repository=repository, client=None, now=lambda: clock["now"])
    for name in ("_retry_discogs_sections", "_store_transliteration"):
        monkeypatch.setattr(processor, name, lambda _observed_at: {"processed": True})

    for minutes in (0, 1, 15, 30):
        clock["now"] = NOW + timedelta(minutes=minutes)
        processor.process_next(worker_id="worker")

    assert [options["weekly"] for options in repository.enqueued] == [False, True, True]


def test_forty_albums_past_the_searches_a_job_makes_are_all_asked_within_two_hours(monkeypatch):
    # An album past the few a job searches by their songs was called missing without ever being asked.
    from music_app.services.musicbrainz_enrichment import _Mirror

    class Client:
        get_json = None

        def search_recording_releases(self, title):
            del title
            return {"classification": "complete", "releases": []}

    def resolve(context, client):
        albums = [{**album, "tracks": [{"title": f"{song} Harbour Song {album['id']}", "duration_seconds": 100}
                                       for song in ("Amber", "Cedar")]} for album in context["albums"]]
        results = [matcher._unresolved(album, "no_title_match") for album in albums]
        matcher._sample_unresolved(albums, results, {}, _Mirror(Client(), 440), credited=lambda _release: True)
        library.asked.append([result["local_album_id"] for result in results
                              if result["diagnostic"] == "no_title_match"])
        return {"classification": "complete", "albums": results}

    library = _Library(dict.fromkeys(range(1, 41)))
    monkeypatch.setattr(matcher, "resolve_album_releases", resolve)
    processor = matcher.MusicBrainzAlbumReleaseProcessor(repository=library, client=None, now=lambda: NOW)
    monkeypatch.setattr(processor, "_size_new_series", lambda _observed_at: None)
    jobs = 0
    while jobs == 0 or library.enqueued:
        library.reason = library.enqueued[0]["reason"] if library.enqueued else library.reason
        library.enqueued = []
        processor.process_next(worker_id="worker")
        jobs += 1
        assert jobs <= 14
        waiting = {key for key, result in library.stored.items() if result["diagnostic"] == "budget_exhausted"}
        assert waiting == set(range(1 + matcher._MAX_SAMPLED_ALBUMS * jobs, 41)), \
            "an album not asked yet is waiting, never missing from MusicBrainz"

    assert {album for asked in library.asked for album in asked} == set(range(1, 41))
    assert jobs == 14 and (jobs - 1) * matcher.ASK_WAITING_AGAIN_IN <= timedelta(hours=2)


def test_an_artist_whose_albums_take_more_than_a_job_ends_also_where_discogs_answers_start_it_again(monkeypatch):
    # Each job's end has Discogs asked about the albums no next job asks (``_DUE_ALBUMS``); what it finds has the
    # artist's albums compared again (0446). An album is answered once, so the artist's jobs end.
    library, jobs, answered = _Library(dict.fromkeys(range(1, 121)), reason="album_release_sweep"), 0, set()
    while True:
        jobs += _run(monkeypatch, library, cost=dict.fromkeys(library.stored, 50), requests=40)
        due = [key for key, result in library.stored.items() if key not in answered and (
            result["diagnostic"] != "budget_exhausted" or "asked_first" in result["signals"])][:20]
        if not due:
            break
        answered.update(due)
        library.reason = "discogs_release_found"

    assert answered == set(library.stored) and jobs <= 40


def test_seven_albums_musicbrainz_has_no_release_of_are_called_unknown_a_few_a_job(monkeypatch):
    # The whole resolver against an index that answers every search with nothing.
    class Empty:
        def __getattr__(self, _name):
            return lambda *_args, **_options: {"classification": "complete", "releases": [], "release_groups": [],
                                               "artists": [], "recordings": [], "relations": []}

    class Library(_Library):
        def load_context(self, **options):
            [context] = super().load_context(**options)
            return [{**context, "artist_mbid": "00000000-0000-4000-8000-0000000000e1", "albums": [
                {**album, "title": f"Harbour Contract {album['id']}", "year": 2001, "tracks": [
                    {"title": f"Harbour Contract {album['id']} Track {number}", "disc_number": 1, "track_number": number,
                     "duration_seconds": 180 + number} for number in range(1, 5)]} for album in context["albums"]]}]

    library = Library(dict.fromkeys(range(1, 8)))
    processor = matcher.MusicBrainzAlbumReleaseProcessor(repository=library, client=Empty(), now=lambda: NOW)
    monkeypatch.setattr(processor, "_size_new_series", lambda _observed_at: None)
    unknown = []
    while not unknown or library.enqueued:
        library.reason = library.enqueued[0]["reason"] if library.enqueued else library.reason
        library.enqueued = []
        assert processor.process_next(worker_id="worker")["state"] == "succeeded"
        unknown.append(sorted(key for key, result in library.stored.items()
                              if result and result["diagnostic"] == "no_title_match"))
        assert len(unknown) <= 3

    assert unknown == [[1, 2, 3], [1, 2, 3, 4, 5, 6], [1, 2, 3, 4, 5, 6, 7]]
