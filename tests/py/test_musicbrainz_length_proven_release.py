"""A release proven by its lengths where the track titles differ (matcher rule).

Matching the album's title and every length is a regular tag correction: when the album title
agrees under the artist, the release has the same track count and every length agrees in place,
that release is decided and marked ``lengths_proven``; the differing titles pair in place, so they
become ordinary title corrections. Guards: three tracks or more, every length known on both sides
and within 3 s, and no other release of the group fitting the lengths with other titles.
Hand-built groups; nothing calls MusicBrainz.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_correction_kinds import classify, is_proposable
from music_app.services.musicbrainz_release_identity import certainty_marker, resolve_album_releases
from tests.py.musicbrainz_test_mirror import OK

ARTIST = "5d1f0c3a-7b2e-4c11-9a40-00000000a001"
GROUP = "5d1f0c3a-7b2e-4c11-9a40-00000000b001"
RELEASE = "5d1f0c3a-7b2e-4c11-9a40-00000000c001"
OTHER = "5d1f0c3a-7b2e-4c11-9a40-00000000c002"
# Other names entirely: "Part One" would be "Lantern Vale, Part 1" by its number (matcher 12).
REMOTE_TITLES = ["North Gate", "Ash Field", "Copper Hill", "Dune Light", "Glass Bay", "Ivy Court", "Moss Bank", "Salt Pier"]
LOCAL_TITLES = [f"Lantern Vale, Part {number}" for number in range(1, 9)]
SECONDS = [301, 254, 412, 198, 367, 280, 333, 449]


def _resolve(local_titles=LOCAL_TITLES, local_seconds=SECONDS, releases=None, album_title="Lantern Vale", year=2004):
    """Resolve the 2004 album "Lantern Vale" (tagged ``album_title``) against one release group whose releases are
    ``releases``: (id, track titles, lengths in seconds or None)."""
    releases = releases or [(RELEASE, REMOTE_TITLES, SECONDS)]
    by_id = {release_id: (titles, seconds) for release_id, titles, seconds in releases}
    credit = [{"name": "Lantern Vale", "joinphrase": "", "artist": {"id": ARTIST, "name": "Lantern Vale"}}]

    def tracks(release_id):
        titles, seconds = by_id[release_id]
        return [{"position": number, "title": title, "length": length * 1000 if length else None}
                for number, (title, length) in enumerate(zip(titles, seconds), start=1)]

    def release(release_id):
        return {"id": release_id, "title": "Lantern Vale", "date": "2004", "status": "Official",
                "release-group": {"id": GROUP}, "artist-credit": credit,
                "media": [{"position": 1, "format": "CD", "track-count": len(tracks(release_id)),
                           "tracks": tracks(release_id)}]}

    def get_json(url, _agent, **_kwargs):
        parsed, query = urlparse(url), parse_qs(urlparse(url).query)
        if parsed.path.endswith("/release-group") and "artist" in query:
            return {"release-group-count": 1, "release-groups": [
                {"id": GROUP, "title": "Lantern Vale", "first-release-date": "2004", "primary-type": "Album"}]}, OK
        if parsed.path.endswith("/release") and "artist" in query:
            return {"release-count": 0, "releases": []}, OK
        if parsed.path.endswith("/release") and "release-group" in query:
            return {"release-count": len(releases), "releases": [release(release_id) for release_id, *_ in releases]}, OK
        if "/release-group/" in parsed.path:
            return {"id": GROUP, "title": "Lantern Vale", "primary-type": "Album", "secondary-types": [],
                    "first-release-date": "2004"}, OK
        if "/release/" in parsed.path and "query" not in query:
            return release(parsed.path.rsplit("/", 1)[-1]), OK
        if parsed.path.endswith("/release/") or parsed.path.endswith("/recording/"):
            return {"count": 0, "releases": [], "recordings": []}, OK
        if parsed.path.endswith("/release-group/"):
            return {"release-groups": []}, OK
        raise AssertionError(f"unexpected request {url}")

    album = {"id": 41, "title": album_title, "year": year,
             "tracks": [{"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
                        for number, (title, seconds) in enumerate(zip(local_titles, local_seconds), start=1)]}
    outcome = resolve_album_releases({"artist_mbid": ARTIST, "canonical_name": "Lantern Vale",
                                      "local_name": "Lantern Vale", "albums": [album]},
                                     client=MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2",
                                                              user_agent="Test", get_json=get_json))
    [decided] = outcome["albums"]
    return decided


def test_every_length_in_place_decides_the_release_and_pairs_the_differing_titles_in_place():
    decided = _resolve()
    assert (decided["state"], decided["release_mbid"]) == ("release", RELEASE)
    assert "lengths_proven" in decided["signals"]
    assert certainty_marker(decided["state"], decided["signals"]) == ("cautious", ["lengths_proven"])
    # Each file pairs with the release track at its own place: the titles become title corrections.
    pairing = decided["edition"]["track_pairing"]
    assert [(item["track_number"], item["release_position"]) for item in pairing] == [(n, n) for n in range(1, 9)]
    assert all(classify("title", local, remote) == "track_title" and is_proposable("title", local, remote)
               for local, remote in zip(LOCAL_TITLES, REMOTE_TITLES))


def test_fewer_than_three_tracks_stay_at_the_release_group():
    decided = _resolve(LOCAL_TITLES[:2], SECONDS[:2], [(RELEASE, REMOTE_TITLES[:2], SECONDS[:2])])
    assert decided["state"] != "release"


def test_a_length_past_three_seconds_or_unknown_stays_at_the_release_group():
    off = [*SECONDS[:3], SECONDS[3] + 4, *SECONDS[4:]]
    assert _resolve(local_seconds=off)["state"] != "release"
    unknown = [*SECONDS[:5], None, *SECONDS[6:]]
    assert _resolve(releases=[(RELEASE, REMOTE_TITLES, unknown)])["state"] != "release"


def test_another_release_fitting_the_lengths_with_other_titles_leaves_the_group_undecided():
    other_titles = ["Harbor Light", "Cold Water", "Ember Road", "Quiet Field", "Salt Wind", "Iron Bell", "Glass River",
                    "Far Meadow"]
    decided = _resolve(releases=[(RELEASE, REMOTE_TITLES, SECONDS), (OTHER, other_titles, SECONDS)])
    assert (decided["state"], decided["release_mbid"]) == ("release_group", None)
    # Another edition of the same tracklist is no rival.
    decided = _resolve(releases=[(RELEASE, REMOTE_TITLES, SECONDS), (OTHER, REMOTE_TITLES, SECONDS)])
    assert decided["state"] == "release" and "lengths_proven" in decided["signals"]


LONG_TITLES = [*REMOTE_TITLES, "Tin Roof", "Vale End", "Weir Song", "Yew Lane"]
LONG_LOCAL = [f"Lantern Vale, Part {number}" for number in range(1, 13)]
LONG_SECONDS = [*SECONDS, 143, 521, 96, 604]


def _long(*changes, **album):
    """Twelve tracks under other titles, each ``(place, seconds)`` of ``changes`` that much longer."""
    seconds = list(LONG_SECONDS)
    for place, more in changes:
        seconds[place] += more
    return _resolve(LONG_LOCAL, seconds, [(RELEASE, LONG_TITLES, LONG_SECONDS)], **album)


def test_eight_lengths_in_place_and_most_of_the_album_prove_the_release_beside_a_few_seconds_off():
    decided = _long((0, 11), (7, 5))
    assert (decided["state"], decided["release_mbid"]) == ("release", RELEASE)
    assert certainty_marker(decided["state"], decided["signals"]) == ("cautious", ["lengths_proven"])
    assert [(item["track_number"], item["release_position"]) for item in decided["edition"]["track_pairing"]] \
        == [(n, n) for n in range(1, 13)]
    assert _long((0, 5), (4, 5), (7, 5))["state"] != "release", "three of twelve off prove nothing"
    assert _long((0, 16))["state"] != "release", "nor does one far off"


def test_lengths_in_place_prove_the_release_under_an_album_title_spelled_nearly_the_same():
    assert _resolve(album_title="Lantern Vail")["release_mbid"] == RELEASE, "the year agrees too"
    assert _resolve(album_title="Lantern Vail", year=1990)["state"] != "release"
    assert _long(album_title="Lantern Vail", year=1990)["release_mbid"] == RELEASE, "from ten tracks without it"
    assert _long(album_title="Lantern Vale and Other Rivers", year=1990)["state"] != "release", "a longer title is no spelling"


def test_files_all_named_like_the_album_pair_with_the_tracks_their_lengths_prove():
    decided = _resolve(["Lantern Vale"] * 8)
    assert (decided["state"], decided["release_mbid"]) == ("release", RELEASE)
    assert [(item["track_number"], item["release_position"]) for item in decided["edition"]["track_pairing"]] \
        == [(n, n) for n in range(1, 9)]
