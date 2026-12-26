"""A matched band's album that MusicBrainz lacks, asked on Discogs: not found means
found in neither, and an album still waiting for a lookup doesn't count."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from music_app.services.discogs_album_search import MAX_FURTHER_REQUESTS
from music_app.services.discogs_metadata import DiscogsMetadataClient
from music_app.services.musicbrainz_album_discogs_lookup import (
    MAX_ALBUMS_PER_JOB,
    AlbumDiscogsLookupProcessor,
)

NOW = datetime(2026, 11, 22, 8, 0, tzinfo=timezone.utc)
TRACKS = [("Opening", 200), ("Middle", 250), ("Closing", 300)]


def _album(album_id=7, *, local_name="LSC", canonical_name="Long Signal Collective"):
    return {"id": album_id, "title": "Kingdom", "year": 2010, "signature": f"signature-{album_id}",
            "local_name": local_name, "canonical_name": canonical_name,
            "tracks": [{"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
                       for number, (title, seconds) in enumerate(TRACKS, start=1)]}


def _discogs(*, known_artist=None, tracks=TRACKS, hits=1, fail_after=None):
    calls = []

    def get_json(path, params):
        calls.append((path, dict(params)))
        if fail_after is not None and len(calls) > fail_after:
            return None
        if path == "/database/search":
            found = known_artist in (None, params.get("artist"))
            return {"results": [{"id": 600 + number, "title": "Band - Kingdom"} for number in range(hits)]
                    if found else []}
        return {"title": "Kingdom", "year": 2010, "master_id": 501, "identifiers": [],
                "tracklist": [{"position": str(number), "type_": "track", "title": title,
                               "duration": f"{seconds // 60}:{seconds % 60:02d}"}
                              for number, (title, seconds) in enumerate(tracks, start=1)]}

    client = DiscogsMetadataClient(get_json)
    client.calls = calls
    return client


class _Repository:
    def __init__(self, albums, *, attempts=1, has_job=True):
        self.albums, self.attempts, self.has_job = list(albums), attempts, has_job
        self.recorded, self.finished, self.enqueued = [], [], []

    def claim_due_job(self, **_options):
        return {"id": 3, "local_artist_id": 11, "attempt_count": self.attempts} if self.has_job else {}

    def load_albums(self, *, limit, **_options):
        self.limit = limit
        return self.albums[:limit]

    def record(self, *, album, found, **_options):
        self.recorded.append((album["id"], album["signature"], found and found["discogs_release_id"]))

    def finish(self, **options):
        self.finished.append(options)

    def enqueue(self, **options):
        self.enqueued.append(options)
        return 1

    def outdated_targets(self, *, after, limit):
        return [], None

    def unplaced_editions(self, *, limit):
        return {"matches": [], "masters": {}}


def _run(repository, discogs):
    return AlbumDiscogsLookupProcessor(
        repository=repository, discogs=discogs, now=lambda: NOW,
    ).process_next(worker_id="worker")


def test_an_album_discogs_certainly_has_is_stored_as_found():
    repository = _Repository([_album()])
    assert _run(repository, _discogs())["state"] == "succeeded"
    assert repository.recorded == [(7, "signature-7", 600)]


def test_an_album_discogs_lacks_is_stored_as_not_found():
    repository = _Repository([_album()])
    assert _run(repository, _discogs(hits=0))["state"] == "succeeded"
    assert repository.recorded == [(7, "signature-7", None)]


def test_the_same_title_with_other_tracks_on_discogs_is_not_that_album():
    repository = _Repository([_album()])
    _run(repository, _discogs(tracks=[("Alpha", 91), ("Beta", 92)]))
    assert repository.recorded == [(7, "signature-7", None)]


def test_the_musicbrainz_name_is_tried_before_saying_not_found():
    repository = _Repository([_album()])
    discogs = _discogs(known_artist="Long Signal Collective")
    _run(repository, discogs)
    assert repository.recorded == [(7, "signature-7", 600)]
    searched = [params["artist"] for path, params in discogs.calls if path == "/database/search"]
    assert searched == ["LSC", "Long Signal Collective"]


def test_one_name_is_never_searched_twice():
    discogs = _discogs(hits=0)
    _run(_Repository([_album(local_name="Vela", canonical_name="vela")]), discogs)
    # One artist search, then the title alone, then one free-text search.
    assert [(params.get("artist"), params.get("q")) for _path, params in discogs.calls if not params.get("track")] == [
        ("Vela", None), (None, None), (None, "Vela Kingdom"), (None, "Vela")]
    # The last of those is the artist's own search; each song is searched once.
    songs = [params["track"] for _path, params in discogs.calls if params.get("track")]
    assert len(songs) == len(set(songs)) == 2


def test_the_title_searches_of_one_album_cost_at_most_thirteen_requests():
    # Two names and the title alone: a search and two releases each; then one free-text search and three releases.
    discogs = _discogs(hits=5, tracks=[("Alpha", 91)])
    _run(_Repository([_album()]), discogs)
    further = next(number for number, (path, params) in enumerate(discogs.calls)
                   if path.startswith("/masters/") or params.get("track") or params.get("type") == "artist")
    assert further == 13
    # The further searches have a bound of their own, and read no release twice.
    assert len(discogs.calls) <= 13 + MAX_FURTHER_REQUESTS
    read = [path for path, _params in discogs.calls[further:] if path.startswith("/releases/")]
    assert len(read) == len(set(read))


@pytest.mark.parametrize("fail_after", [0, 1])
def test_an_outage_never_reads_as_not_found(fail_after):
    repository = _Repository([_album()])
    assert _run(repository, _discogs(fail_after=fail_after))["state"] == "retry_wait"
    assert repository.recorded == []
    assert repository.finished[0]["retry_at"] > NOW


def test_an_idle_worker_queues_the_answers_of_an_earlier_search_a_few_at_a_time_and_once():
    pages = {(0, ""): ([{"local_artist_id": 11}, {"local_album_id": 900001}], (3, "key-2")), (3, "key-2"): ([], None)}
    asked = []

    class Repository(_Repository):
        def outdated_targets(self, *, after, limit):
            asked.append((after, limit))
            return pages[after]

    repository = Repository([], has_job=False)
    processor = AlbumDiscogsLookupProcessor(repository=repository, discogs=_discogs(), now=lambda: NOW)
    for _step in range(4):
        assert processor.process_next(worker_id="worker")["state"] == "idle"
    assert asked == [((0, ""), 20), ((3, "key-2"), 20)]
    assert repository.enqueued == [{"local_artist_id": 11, "reason": "earlier_search", "observed_at": NOW},
                                   {"local_album_id": 900001, "reason": "earlier_search", "observed_at": NOW}]


def test_answers_before_an_outage_are_kept():
    repository = _Repository([_album(1), _album(2)])
    _run(repository, _discogs(fail_after=2))
    assert repository.recorded == [(1, "signature-1", 600)]
    assert repository.enqueued == []


def test_retries_end():
    repository = _Repository([_album()], attempts=6)
    assert _run(repository, _discogs(fail_after=0))["state"] == "exhausted"
    assert repository.finished[0]["retry_at"] is None


@pytest.mark.parametrize("waiting", [12, 500])
def test_a_job_asks_about_a_bounded_number_of_albums(waiting):
    repository = _Repository([_album(number) for number in range(1, waiting + 1)])
    discogs = _discogs(hits=0)
    _run(repository, discogs)
    asked = min(waiting, MAX_ALBUMS_PER_JOB)
    assert repository.limit == MAX_ALBUMS_PER_JOB
    assert len(repository.recorded) == asked
    # Three fielded searches, one free-text search and two songs each; the artist's two names once for the job.
    assert len(discogs.calls) == 6 * asked + 2
    # A full job queues its artist again; a short one is done.
    assert len(repository.enqueued) == (1 if waiting >= MAX_ALBUMS_PER_JOB else 0)


def test_without_a_queued_job_nothing_is_asked_and_nothing_is_swept():
    repository, discogs = _Repository([_album()], has_job=False), _discogs()
    assert _run(repository, discogs) == {"processed": False, "state": "idle"}
    assert discogs.calls == [] and repository.enqueued == []


def test_a_found_release_carries_its_artist_credits():
    from music_app.services.musicbrainz_album_discogs_lookup import lookup_album

    discogs = _discogs()
    real_get = discogs._get_json

    def with_credits(path, params):
        payload = real_get(path, params)
        if payload and path.startswith("/releases/"):
            payload["artists"] = [{"id": 42, "name": "Long Signal Collective (2)", "anv": "", "join": ""}]
        return payload

    discogs._get_json = with_credits
    found = lookup_album(_album(), discogs=discogs)
    assert found["classification"] == "found"
    assert found["album"]["artists"] == [{"id": 42, "name": "Long Signal Collective", "anv": None, "join": ""}]



def test_the_chain_asks_discogs_only_after_musicbrainz_is_idle_and_queues_an_artist_once_its_albums_are_decided():
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain

    calls, queued = [], []

    class Step:
        def __init__(self, name, processed, state="succeeded"):
            self.name, self.processed, self.state = name, processed, state

        def process_next(self, *, worker_id, **_options):
            calls.append(self.name)
            return {"processed": self.processed, "state": self.state, "local_artist_id": 11}

    class Albums(Step):
        def queue_artist(self, local_artist_id):
            raise AssertionError("no artist match changed")

    class Artists(Step):
        def match_from_album_credits(self, **_options):
            return False

    class Lookups(Step):
        def queue_artist(self, local_artist_id):
            queued.append(local_artist_id)

    lookups = Lookups("album_discogs", True)
    idle = MusicBrainzEnrichmentChain(Artists("artists", False), Albums("albums", False), Step("fallback", False),
                                      album_discogs_processor=lookups, series_processor=Step("series", True))
    idle.process_next(worker_id="w")
    assert calls == ["artists", "albums", "fallback", "album_discogs"]
    calls.clear()
    busy = MusicBrainzEnrichmentChain(Artists("artists", False), Albums("albums", True), Step("fallback", False),
                                      album_discogs_processor=lookups)
    busy.process_next(worker_id="w")
    assert calls == ["artists", "albums"] and queued == [11]


def test_a_queued_artist_is_asked_with_the_current_time():
    repository = _Repository([])
    AlbumDiscogsLookupProcessor(repository=repository, discogs=_discogs(), now=lambda: NOW).queue_artist(11)
    assert repository.enqueued == [{"local_artist_id": 11, "reason": "album_releases_decided", "observed_at": NOW}]


def test_an_album_without_an_artist_is_asked_once_its_own_album_job_is_decided():
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain

    queued = []

    class Albums:
        def process_next(self, **_options):
            return {"processed": True, "state": "succeeded", "local_artist_id": None, "local_album_id": 31}

    class Lookups:
        def queue_artist(self, local_artist_id):
            raise AssertionError("an album job names no artist")

        def queue_album(self, local_album_id):
            queued.append(local_album_id)

    class Artists:
        def process_next(self, **_options):
            return {"processed": False}

    MusicBrainzEnrichmentChain(Artists(), Albums(), None, album_discogs_processor=Lookups()).process_next(
        worker_id="w")
    assert queued == [31]


def test_a_queued_album_is_asked_with_the_current_time():
    repository = _Repository([])
    AlbumDiscogsLookupProcessor(repository=repository, discogs=_discogs(), now=lambda: NOW).queue_album(31)
    assert repository.enqueued == [{"local_album_id": 31, "reason": "album_releases_decided", "observed_at": NOW}]


def _credited_elsewhere(credit_name):
    """Discogs knows the release only under its own credit: an artist search finds nothing, a
    search by the title alone finds it, with the local title as its bracketed second title."""
    calls = []

    def get_json(path, params):
        calls.append((path, dict(params)))
        if path == "/database/search":
            return {"results": [] if params.get("artist") else [{"id": 700, "title": "Тихий Свет"}]}
        return {"title": "Тихий Свет (Quiet Light)", "year": 2010, "identifiers": [],
                "artists": [{"id": 9, "name": credit_name, "join": ""}],
                "tracklist": [{"position": str(number), "type_": "track", "title": title,
                               "duration": f"{seconds // 60}:{seconds % 60:02d}"}
                              for number, (title, seconds) in enumerate(TRACKS, start=1)]}

    client = DiscogsMetadataClient(get_json)
    client.calls = calls
    return client


def test_a_release_found_by_its_title_counts_when_its_credit_names_a_participant_in_any_script():
    from music_app.services.musicbrainz_album_discogs_lookup import lookup_album

    album = {**_album(local_name="Ilya Orinov & Solar Lantern", canonical_name=None), "title": "Quiet Light"}
    found = lookup_album(album, discogs=_credited_elsewhere("Илья Оринов"))
    assert found["classification"] == "found" and found["album"]["discogs_release_id"] == 700


def test_a_release_found_by_its_title_alone_never_counts_for_an_unrelated_credit():
    from music_app.services.musicbrainz_album_discogs_lookup import lookup_album

    album = {**_album(local_name="Ilya Orinov & Solar Lantern", canonical_name=None), "title": "Quiet Light"}
    assert lookup_album(album, discogs=_credited_elsewhere("Пётр Ветров"))["classification"] == "not_found"



def test_an_artist_the_discogs_fallback_answered_has_its_albums_asked_and_an_outage_none():
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain

    queued = []

    class Idle:
        def process_next(self, **_options):
            return {"processed": False}

        def queue_discogs_found(self, local_artist_id):
            pass

    class Fallback:
        def __init__(self, classification):
            self.classification = classification

        def process_next(self, **_options):
            return {"processed": True, "state": "succeeded", "local_artist_id": 12,
                    "classification": self.classification}

    class Lookups(Idle):
        def queue_artist(self, local_artist_id):
            queued.append(local_artist_id)

    # Found or not (G8: an album Discogs has is the album's source, whoever Discogs credits); a retry, none.
    for classification in ("found", "not_found", "retry_wait"):
        MusicBrainzEnrichmentChain(Idle(), Idle(), Fallback(classification),
                                   album_discogs_processor=Lookups()).process_next(worker_id="w")
    assert queued == [12, 12]
