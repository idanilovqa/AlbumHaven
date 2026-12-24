"""Discogs album lookups run alongside MusicBrainz work: one lane takes them first whenever their queue has
entries, a lone lane takes them in turn, and no other lane asks Discogs while MusicBrainz work is queued."""
from __future__ import annotations

from music_app.services.discogs_metadata import DiscogsMetadataClient
from music_app.services.musicbrainz_album_discogs_lookup import lookup_album
from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain, lane_ids


class _Queue:
    """A processor whose queue holds ``jobs`` entries."""

    def __init__(self, name, jobs, calls):
        self.name, self.jobs, self.calls, self.queued = name, jobs, calls, []

    def process_next(self, *, worker_id, **_options):
        if not self.jobs:
            return {"processed": False, "state": "idle"}
        self.jobs -= 1
        self.calls.append((worker_id, self.name))
        return {"processed": True, "state": "succeeded", "found": 1, "local_artist_id": 11}

    def queue_artist(self, local_artist_id):
        self.queued.append(("artist", local_artist_id))

    def queue_discogs_found(self, local_artist_id):
        self.queued.append(("discogs_found", local_artist_id))

    def match_from_album_credits(self, **_options):
        return False


def _chain(*, albums=0, lookups=0, lanes=2):
    calls = []
    discogs_lane, *_others = lane_ids("w", lanes)
    steps = {name: _Queue(name, jobs, calls) for name, jobs in
             (("artists", 0), ("albums", albums), ("album_discogs", lookups), ("identity", 0))}
    chain = MusicBrainzEnrichmentChain(steps["artists"], steps["albums"], album_discogs_processor=steps["album_discogs"],
                                       discogs_identity_processor=steps["identity"], discogs_lane=discogs_lane,
                                       lone_lane=lanes == 1)
    return chain, calls, steps


def test_the_lanes_of_a_worker_are_named_in_one_place():
    assert lane_ids("w", 1) == ["w"]
    assert lane_ids("w", 3) == ["w-lane0", "w-lane1", "w-lane2"]


def test_the_discogs_lane_takes_a_lookup_while_musicbrainz_album_jobs_are_still_queued():
    chain, calls, steps = _chain(albums=5, lookups=2)
    result = chain.process_next(worker_id="w-lane0")
    assert calls == [("w-lane0", "album_discogs")] and result["processed"]
    assert steps["albums"].jobs == 5
    # What a found release starts is unchanged: the artist's albums are compared again, and its identity is asked.
    assert steps["albums"].queued == [("discogs_found", 11)] and steps["identity"].queued == [("artist", 11)]


def test_no_other_lane_asks_discogs_while_musicbrainz_work_is_queued():
    chain, calls, steps = _chain(albums=3, lookups=4)
    for _step in range(3):
        chain.process_next(worker_id="w-lane1")
    assert calls == [("w-lane1", "albums")] * 3 and steps["album_discogs"].jobs == 4
    # Idle, it helps with the lookups as before.
    chain.process_next(worker_id="w-lane1")
    assert calls[-1] == ("w-lane1", "album_discogs")


def test_the_discogs_lane_does_musicbrainz_work_while_no_lookup_is_queued():
    chain, calls, _steps = _chain(albums=2, lookups=0)
    chain.process_next(worker_id="w-lane0")
    assert calls == [("w-lane0", "albums")]


def test_a_lone_lane_takes_one_lookup_after_each_musicbrainz_step():
    chain, calls, _steps = _chain(albums=3, lookups=2, lanes=1)
    for _step in range(5):
        chain.process_next(worker_id="w")
    assert [name for _worker, name in calls] == ["album_discogs", "albums", "album_discogs", "albums", "albums"]


def test_a_lone_lane_with_no_musicbrainz_work_keeps_taking_lookups():
    chain, calls, _steps = _chain(lookups=3, lanes=1)
    for _step in range(3):
        chain.process_next(worker_id="w")
    assert [name for _worker, name in calls] == ["album_discogs"] * 3


def _title_searches_by_artist(local_name, canonical_name):
    searched = []

    def get_json(path, params):
        if path == "/database/search" and params.get("artist") and params.get("release_title"):
            searched.append(params["artist"])
        return {"results": []}

    album = {"id": 7, "title": "Kingdom", "year": 2010, "signature": "s", "local_name": local_name,
             "canonical_name": canonical_name,
             "tracks": [{"title": "Opening", "duration_seconds": 200, "disc_number": 1, "track_number": 1}]}
    assert lookup_album(album, discogs=DiscogsMetadataClient(get_json))["classification"] == "not_found"
    return searched


def test_a_second_spelling_that_differs_only_in_spacing_or_character_width_is_not_searched_again():
    assert _title_searches_by_artist("Long  Signal Collective", "long signal collective") == ["Long  Signal Collective"]
    assert _title_searches_by_artist("ＬＳＣ", "LSC") == ["ＬＳＣ"]


def test_a_second_spelling_that_differs_in_letters_accents_or_punctuation_is_still_searched():
    assert _title_searches_by_artist("LSC", "Long Signal Collective") == ["LSC", "Long Signal Collective"]
    assert _title_searches_by_artist("Bjork", "Björk") == ["Bjork", "Björk"]
    assert _title_searches_by_artist("L.S.C.", "LSC") == ["L.S.C.", "LSC"]
