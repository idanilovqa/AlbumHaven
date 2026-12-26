"""A per-album Discogs lookup that the fielded search misses tries a free-text search, and verifies every
candidate as before: nothing is accepted on the search hit alone."""
from __future__ import annotations

from music_app.services.discogs_metadata import DiscogsMetadataClient
from music_app.services.musicbrainz_album_discogs_lookup import lookup_album
from music_app.services.musicbrainz_discogs_fallback import discogs_search_title, search_certain_release

TRACKS = [("Lantern Gate", 240), ("Copper Tide", 300), ("Night Ferry", 280)]
LOCAL = "Doctor Morrow`s Twilight Voyage"


def _album(title=LOCAL, tracks=TRACKS):
    return {"id": 9, "title": title, "year": 2012, "local_name": "Harbour Lights",
            "tracks": [{"title": t, "duration_seconds": s, "disc_number": 1, "track_number": n}
                       for n, (t, s) in enumerate(tracks, start=1)]}


def _discogs(results, releases):
    calls = []

    def get_json(path, params):
        calls.append((path, dict(params)))
        if path == "/database/search":
            return {"results": results if params.get("q") else []}
        title, tracks = releases[int(path.rsplit("/", 1)[1])]
        return {"title": title, "year": 2012, "master_id": 1, "identifiers": [],
                "tracklist": [{"position": str(n), "type_": "track", "title": t, "duration": f"{s // 60}:{s % 60:02d}"}
                              for n, (t, s) in enumerate(tracks, start=1)]}

    client = DiscogsMetadataClient(get_json)
    client.calls = calls
    return client


def test_the_search_title_drops_brackets_and_disc_markers_and_straightens_quotes():
    assert discogs_search_title("Doctor Morrow`s Twilight Voyage (Remastered) [Deluxe] CD2") == \
        "Doctor Morrow's Twilight Voyage"
    assert discogs_search_title("Saint Elmo’s Lights — Live!") == "Saint Elmo's Lights — Live!"
    assert discogs_search_title("Saint Elmo’s Lights — Live!", free_text=True) == "Saint Elmo's Lights Live"


def test_a_release_the_fielded_search_misses_is_found_by_free_text_and_verified_by_its_tracklist():
    discogs = _discogs([{"id": 800, "title": "Mirror Coast - Paper Moons"},
                        {"id": 801, "title": "Harbour Lights - Dr. Morrow's Twilight Voyage"}],
                       {800: ("Paper Moons", [("Other", 100)]), 801: ("Dr. Morrow's Twilight Voyage", TRACKS)})
    found = lookup_album(_album(), discogs=discogs)
    assert found["classification"] == "found" and found["album"]["discogs_release_id"] == 801
    searches = [params for path, params in discogs.calls if path == "/database/search"]
    assert searches[0]["release_title"] == "Doctor Morrow's Twilight Voyage" and searches[0]["artist"] == "Harbour Lights"
    assert searches[-1] == {"type": "release", "q": "Harbour Lights Doctor Morrow's Twilight Voyage", "per_page": 25}
    # Only candidates whose titles agree are fetched: the other album is never looked up.
    assert [path for path, _ in discogs.calls if path.startswith("/releases/")] == ["/releases/801"]


def test_saint_and_and_abbreviated_on_discogs_still_agree():
    tracks = TRACKS
    discogs = _discogs([{"id": 802, "title": "Harbour Lights - St. Elmo And Friends"}],
                       {802: ("St. Elmo And Friends", tracks)})
    found = lookup_album(_album("Saint Elmo & Friends"), discogs=discogs)
    assert found["classification"] == "found"


def test_a_free_text_hit_with_another_tracklist_is_never_accepted():
    discogs = _discogs([{"id": 803, "title": "Harbour Lights - Doctor Morrow's Twilight Voyage"}],
                       {803: ("Doctor Morrow's Twilight Voyage", [("Alpha", 91), ("Beta", 92)])})
    assert lookup_album(_album(), discogs=discogs)["classification"] == "not_found"
    # Without free_text, the fielded search alone is asked.
    assert search_certain_release(_album(), artist_name="Harbour Lights", barcode=None,
                                  discogs=_discogs([], {}))["classification"] == "not_found"


def test_a_release_found_by_free_text_is_the_same_answer_the_fielded_search_gives_so_it_takes_the_corrections_path():
    # The lookup stores the answer by its shape alone (record), and Edits Queue compares every found lookup
    # (discogs_release_id_sql): free text gives that very shape.
    release = {804: ("Doctor Morrow's Twilight Voyage", TRACKS)}
    by_free_text = lookup_album(_album(), discogs=_discogs(
        [{"id": 804, "title": "Harbour Lights - Doctor Morrow's Twilight Voyage"}], release))
    fielded = _discogs([], release)
    fielded_search = fielded.search_releases
    fielded.search_releases = lambda **kwargs: {"classification": "complete", "releases": [
        {"id": 804, "title": "Doctor Morrow's Twilight Voyage", "year": None}]} if kwargs.get("artist") else fielded_search(**kwargs)
    by_fields = lookup_album(_album(), discogs=fielded)
    assert (by_free_text["search_step"], by_fields["search_step"]) == ("free_text", "first_name")
    assert by_free_text["album"] == by_fields["album"]
    assert by_free_text["album"]["track_pairing"] and by_free_text["album"]["match_quality"] == "order_exact"
