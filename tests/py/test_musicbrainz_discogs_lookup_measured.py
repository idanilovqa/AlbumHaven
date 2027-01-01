"""Each Discogs album lookup says which step of the search found its release and how many requests it sent."""
from __future__ import annotations

from datetime import datetime, timezone

from music_app.services.discogs_metadata import DiscogsMetadataClient
from music_app.services.musicbrainz_album_discogs_lookup import AlbumDiscogsLookupProcessor, lookup_album

NOW = datetime(2026, 11, 22, 8, 0, tzinfo=timezone.utc)
SONGS = [("Opening", 200), ("Middle", 250), ("Closing", 300)]


def _album(local_name="LSC", canonical_name="Long Signal Collective"):
    return {"id": 7, "title": "Kingdom", "year": 2010, "signature": "s", "reason": "no_title_match",
            "local_name": local_name, "canonical_name": canonical_name,
            "tracks": [{"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
                       for number, (title, seconds) in enumerate(SONGS, start=1)]}


def _discogs(*, found_for=None):
    """Discogs lists the release for a title search by the artist ``found_for`` only (None: for none)."""
    calls = []

    def get_json(path, params):
        calls.append(path)
        if path == "/database/search":
            listed = found_for is not None and params.get("artist") == found_for and params.get("release_title")
            return {"results": [{"id": 600, "title": "Band - Kingdom"}] if listed else []}
        return {"title": "Kingdom", "year": 2010, "identifiers": [],
                "tracklist": [{"position": str(number), "type_": "track", "title": title,
                               "duration": f"{seconds // 60}:{seconds % 60:02d}"}
                              for number, (title, seconds) in enumerate(SONGS, start=1)]}

    client = DiscogsMetadataClient(get_json)
    client.calls = calls
    return client


def test_a_release_the_first_name_finds_costs_two_requests():
    result = lookup_album(_album(), discogs=_discogs(found_for="LSC"))
    assert (result["classification"], result["search_step"], result["request_count"]) == ("found", "first_name", 2)


def test_a_release_only_the_second_spelling_finds_names_that_step_and_counts_the_first_search_too():
    discogs = _discogs(found_for="Long Signal Collective")
    result = lookup_album(_album(), discogs=discogs)
    assert (result["search_step"], result["request_count"]) == ("second_name", 3)
    assert result["request_count"] == len(discogs.calls)


def test_an_album_no_step_finds_has_no_step_and_every_request_counted():
    discogs = _discogs()
    result = lookup_album(_album(), discogs=discogs)
    assert result["classification"] == "not_found" and result["search_step"] is None
    assert result["request_count"] == len(discogs.calls) > 0


def test_the_processor_records_each_albums_step_and_requests():
    recorded = []

    class Repository:
        def claim_due_job(self, **_options):
            return {"id": 3, "local_artist_id": 11, "attempt_count": 1}

        def load_albums(self, **_options):
            return [_album()]

        def record(self, **options):
            recorded.append((options["search_step"], options["request_count"]))

        def finish(self, **_options):
            pass

    AlbumDiscogsLookupProcessor(repository=Repository(), discogs=_discogs(found_for="LSC"),
                                now=lambda: NOW).process_next(worker_id="w")
    assert recorded == [("first_name", 2)]
