"""G8: an album MusicBrainz has no complete release for is found on Discogs by its title, then its title and
artist, and picked by track count and lengths when its track titles disagree (a translated or misspelled
tracklist). Whether MusicBrainz lacks the edition Discogs or the files hold is kept as a fact of the lookup."""
from __future__ import annotations

from music_app.services.discogs_metadata import DiscogsMetadataClient
from music_app.services.musicbrainz_album_discogs_lookup import lookup_album, musicbrainz_lacks_edition

# Album 409414 (invented names): Discogs lists the songs under other titles (translated), at the files' lengths.
LOCAL = [("Ironvale", 301), ("Steel Gate", 254), ("Hollow Pines", 412), ("Murmel", 198), ("Vanishing Lines", 366)]
REMOTE = [("Eisental", 302), ("Das Stahltor", 253), ("Leere Kiefern", 413), ("Flüstern", 199),
          ("Verschwindende Linien", 365)]


def _album(*, tracks=LOCAL, mb_state="unresolved", reason="musicbrainz_unresolved", **extra):
    return {"id": 409414, "title": "Hedgehog", "year": 2001, "signature": "s", "local_name": "Rhys Calloway",
            "canonical_name": None, "reason": reason, "mb_state": mb_state,
            "tracks": [{"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
                       for number, (title, seconds) in enumerate(tracks, start=1)], **extra}


def _discogs(releases, *, by_title=None, by_artist=None, credit="Rhys Calloway"):
    """``releases``: id -> (title, tracks). A title search lists ``by_title``, title + artist ``by_artist`` (ids;
    every release by default)."""
    calls = []

    def get_json(path, params):
        calls.append((path, dict(params)))
        if path == "/database/search":
            listed = (by_artist if params.get("artist") else by_title) if params.get("release_title") else ()
            listed = list(releases) if listed is None else listed
            return {"results": [{"id": release_id, "title": f"Someone - {releases[release_id][0]}"}
                                for release_id in listed]}
        title, tracks = releases[int(path.rsplit("/", 1)[1])]
        return {"title": title, "year": 2001, "master_id": None, "identifiers": [],
                "artists": [{"id": 9, "name": credit}],
                "tracklist": [{"position": str(number), "type_": "track", "title": name,
                               "duration": f"{seconds // 60}:{seconds % 60:02d}"}
                              for number, (name, seconds) in enumerate(tracks, start=1)]}

    client = DiscogsMetadataClient(get_json)
    client.calls = calls
    return client


def test_409414_a_release_of_the_same_title_count_and_lengths_is_found_though_its_titles_differ():
    discogs = _discogs({700: ("Hedgehog", REMOTE)})
    found = lookup_album(_album(), discogs=discogs)
    assert found["classification"] == "found"
    assert found["album"]["discogs_release_id"] == 700
    assert {"track_count", "durations"} <= set(found["album"]["signals"])
    assert found["album"]["match_quality"] == "order_exact"


def test_a_title_searchs_release_comes_before_an_artist_and_title_searchs_and_costs_no_request():
    near = [(title, seconds + 2) for title, seconds in REMOTE]
    discogs = _discogs({707: ("Hedgehog", REMOTE), 708: ("Hedgehog", near)}, by_title=[708], by_artist=[707])
    assert lookup_album(_album(), discogs=discogs)["album"]["discogs_release_id"] == 708
    # The fielded searches, the free-text one and the releases they fetched: nothing more.
    assert len(discogs.calls) == 5


def test_the_release_whose_count_and_lengths_agree_is_picked_over_an_earlier_hit():
    longer = REMOTE + [("Bonus", 200)]
    near = [(title, seconds + 2) for title, seconds in REMOTE]
    discogs = _discogs({701: ("Hedgehog", longer), 709: ("Hedgehog", near), 702: ("Hedgehog", REMOTE)},
                       by_title=[], by_artist=[701, 709])
    assert lookup_album(_album(), discogs=discogs)["album"]["discogs_release_id"] == 709
    discogs = _discogs({701: ("Hedgehog", longer), 702: ("Hedgehog", REMOTE)})
    assert lookup_album(_album(), discogs=discogs)["album"]["discogs_release_id"] == 702


def test_a_release_whose_lengths_disagree_or_whose_title_differs_is_not_found():
    shifted = [(title, seconds + 40) for title, seconds in REMOTE]
    assert lookup_album(_album(), discogs=_discogs({703: ("Hedgehog", shifted)}))["classification"] == "not_found"
    other = _discogs({704: ("Steel Gate Live", REMOTE)})
    assert lookup_album(_album(), discogs=other)["classification"] == "not_found"
    # No request of its own: the fielded searches fetched the hit, once each.
    assert len([path for path, _params in other.calls if path.startswith("/releases/")]) == 2


def test_a_title_searchs_release_credited_to_another_artist_never_counts_by_its_lengths():
    discogs = _discogs({710: ("Hedgehog", REMOTE)}, by_artist=[], credit="Mara Dune")
    assert lookup_album(_album(), discogs=discogs)["classification"] == "not_found"


def test_lengths_alone_never_match_an_album_of_two_tracks_or_lengths_unknown():
    two = LOCAL[:2]
    assert lookup_album(_album(tracks=two), discogs=_discogs({705: ("Hedgehog", REMOTE[:2])}))[
        "classification"] == "not_found"
    unknown = [(title, 0) for title, _seconds in LOCAL]
    assert lookup_album(_album(tracks=unknown), discogs=_discogs({706: ("Hedgehog", REMOTE)}))[
        "classification"] == "not_found"


def test_musicbrainz_lacks_the_edition_discogs_or_the_files_hold():
    found = {"discogs_release_id": 700}
    # 2052, 5282: MusicBrainz has the album, no edition of these tracks; Discogs has one.
    assert musicbrainz_lacks_edition(_album(mb_state="release_group"), found) == "discogs_edition"
    assert musicbrainz_lacks_edition(_album(mb_state="unresolved"), found) == "discogs_edition"
    # A release missing some of the files' tracks, and Discogs has them all.
    assert musicbrainz_lacks_edition(_album(mb_state="release", reason="musicbrainz_tracks_missing"),
                                     found) == "discogs_edition"
    # Discogs has none: the files alone hold the edition of an album MusicBrainz knows.
    assert musicbrainz_lacks_edition(_album(mb_state="release_group"), None) == "files_edition"
    # A release MusicBrainz has whole, cross-checked on Discogs, or an album MusicBrainz knows nothing of.
    assert musicbrainz_lacks_edition(_album(mb_state="release", reason="credit_disagrees"), found) is None
    assert musicbrainz_lacks_edition(_album(mb_state="unresolved"), None) is None


# An artist neither MusicBrainz nor Discogs found (405674, 2641): the album alone is searched, strictly.
UNFOUND = {"reason": "no_artist_found", "mb_state": "unresolved", "local_name": "Anders Vale & Skog"}


def test_405674_an_unfound_artists_album_is_searched_by_its_title_then_title_and_local_name_then_free_text():
    discogs = _discogs({711: ("Hedgehog", LOCAL)}, by_title=[], by_artist=[], credit="Anders Wale")
    assert lookup_album(_album(**UNFOUND), discogs=discogs)["classification"] == "not_found"
    searches = [(params.get("release_title"), params.get("artist"), params.get("q"))
                for path, params in discogs.calls if path == "/database/search"]
    assert searches[:3] == [("Hedgehog", None, None), ("Hedgehog", "Anders Vale & Skog", None),
                            (None, None, "Anders Vale & Skog Hedgehog")]
    # Then its songs, by the local name; Discogs has no such artist to list the releases of.
    assert all(search == (None, "Anders Vale & Skog", None) for search in searches[3:]) and len(searches) <= 5


def test_an_unfound_artists_album_takes_a_release_its_titles_count_and_lengths_agree_with_under_any_credit():
    # Discogs spells the artist otherwise: the tracks alone decide.
    discogs = _discogs({712: ("Hedgehog", LOCAL)}, by_artist=[], credit="Anders Wale")
    found = lookup_album(_album(**UNFOUND), discogs=discogs)
    assert found["classification"] == "found" and found["album"]["discogs_release_id"] == 712
    assert {"track_list", "track_count", "durations"} <= set(found["album"]["signals"])


def test_an_unfound_artists_album_never_takes_a_release_by_lengths_or_titles_alone():
    shifted = [(title, seconds + 40) for title, seconds in LOCAL]
    for tracks in (REMOTE, shifted):
        discogs = _discogs({713: ("Hedgehog", tracks)}, credit="Anders Wale")
        assert lookup_album(_album(**UNFOUND), discogs=discogs)["classification"] == "not_found"


def test_an_instrumental_release_is_not_found_for_the_songs_nor_the_songs_for_it():
    instrumental = [(f"{title} (Instrumental)", seconds) for title, seconds in LOCAL]
    for local, remote in ((LOCAL, instrumental), (instrumental, LOCAL)):
        found = lookup_album(_album(tracks=local), discogs=_discogs({711: ("Hedgehog", remote)}))
        assert found["classification"] == "not_found", (local, remote)
    found = lookup_album(_album(tracks=instrumental), discogs=_discogs({711: ("Hedgehog", instrumental)}))
    assert found["classification"] == "found"
