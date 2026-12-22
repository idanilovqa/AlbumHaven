"""Rule O: an album decided as one disc of a multi-disc release takes the standalone release of
that disc's album when MusicBrainz has one that fits, with that release's own credit. The disc
decision stays only when no standalone release fits."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_release_identity import resolve_album_releases
from tests.py.musicbrainz_test_mirror import OK

ARTIST = "0383dadf-2a4e-4d10-a46a-e9e041da8eb3"
PROJECT = "1383dadf-2a4e-4d10-a46a-e9e041da8eb3"
DOUBLE_GROUP = "2383dadf-2a4e-4d10-a46a-e9e041da8eb3"
DOUBLE = "3383dadf-2a4e-4d10-a46a-e9e041da8eb3"
PART_GROUP = "4383dadf-2a4e-4d10-a46a-e9e041da8eb3"
PART = "5383dadf-2a4e-4d10-a46a-e9e041da8eb3"
FIRST = [("Sky Path", 200), ("Open Air", 230), ("High Wire", 260)]
SECOND = [("Dark Room", 210), ("Low Hum", 240), ("Night Shift", 270), ("Ending", 300)]


def _credit(*mbids):
    names = {ARTIST: "Vela", PROJECT: "Vela Project"}
    return [{"name": names[mbid], "joinphrase": " & " if index < len(mbids) - 1 else "",
             "artist": {"id": mbid, "name": names[mbid]}} for index, mbid in enumerate(mbids)]


def _medium(position, title, tracks):
    return {"position": position, "title": title, "track-count": len(tracks), "format": "CD",
            "tracks": [{"position": number, "title": name, "length": seconds * 1000}
                       for number, (name, seconds) in enumerate(tracks, start=1)]}


def _client(*, part_tracks=SECOND, included=True, searchable=False, calls=None, part_title="Vela Project: Dark Rooms"):
    calls = [] if calls is None else calls

    def get_json(url, _agent, **_kwargs):
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        calls.append(parsed.path + "?" + parsed.query)
        inc = (query.get("inc") or [""])[0]
        if parsed.path.endswith("/release-group") and "artist" in query:
            return {"release-group-count": 1, "release-groups": [
                {"id": DOUBLE_GROUP, "title": "Twin Rooms", "first-release-date": "2014"}]}, OK
        if parsed.path.endswith("/release") and "artist" in query:
            return {"release-count": 1, "releases": [{
                "id": DOUBLE, "title": "Twin Rooms", "date": "2014", "release-group": {"id": DOUBLE_GROUP},
                "media": [_medium(1, "Sky Path", FIRST), _medium(2, "Dark Rooms", SECOND)]}]}, OK
        if parsed.path.endswith("/release/") and "query" in query:
            found = searchable and "Dark Rooms" in query["query"][0]
            return {"releases": [{"id": PART, "title": part_title, "date": "2015",
                                  "track-count": len(part_tracks),
                                  "release-group": {"id": PART_GROUP, "title": part_title},
                                  "artist-credit": _credit(PROJECT)}] if found else []}, OK
        if parsed.path.endswith("/recording") or parsed.path.endswith("/recording/"):
            return {"recordings": []}, OK
        if parsed.path.endswith(f"/release-group/{DOUBLE_GROUP}"):
            relations = [{"type": "included in", "direction": "backward", "target-type": "release_group",
                          "release_group": {"id": PART_GROUP, "title": part_title}}]
            return {"id": DOUBLE_GROUP, "title": "Twin Rooms", "primary-type": "Album", "first-release-date": "2014",
                    "artist-credit": _credit(ARTIST, PROJECT),
                    "relations": relations if included and "release-group-rels" in inc else []}, OK
        if parsed.path.endswith(f"/release-group/{PART_GROUP}"):
            return {"id": PART_GROUP, "title": part_title, "primary-type": "Album",
                    "first-release-date": "2015", "relations": []}, OK
        if parsed.path.endswith("/release") and "release-group" in query:
            group = query["release-group"][0]
            if group == PART_GROUP:
                return {"releases": [{"id": PART, "date": "2015", "status": "Official",
                                      "media": [_medium(1, None, part_tracks)]}]}, OK
            return {"releases": [{"id": DOUBLE, "date": "2014", "status": "Official",
                                  "media": [_medium(1, "Sky Path", FIRST), _medium(2, "Dark Rooms", SECOND)]}]}, OK
        if parsed.path.endswith(f"/release/{PART}"):
            return {"id": PART, "title": part_title, "date": "2015",
                    "release-group": {"id": PART_GROUP}, "artist-credit": _credit(PROJECT),
                    "media": [{**_medium(1, None, part_tracks), "tracks": [
                        {**track, "artist-credit": _credit(PROJECT)}
                        for track in _medium(1, None, part_tracks)["tracks"]]}]}, OK
        if parsed.path.endswith(f"/release/{DOUBLE}"):
            return {"id": DOUBLE, "title": "Twin Rooms", "date": "2014", "release-group": {"id": DOUBLE_GROUP},
                    "artist-credit": _credit(ARTIST, PROJECT),
                    "media": [_medium(1, "Sky Path", FIRST), _medium(2, "Dark Rooms", SECOND)]}, OK
        if parsed.path.endswith("/release-group/"):
            return {"release-groups": []}, OK
        raise AssertionError(f"unexpected request {url}")

    client = MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)
    client.calls = calls
    return client


def _album():
    return {"id": 1, "title": "Dark Rooms", "year": 2014,
            "tracks": [{"title": name, "duration_seconds": seconds, "disc_number": 1, "track_number": number,
                        "artist": "Vela"} for number, (name, seconds) in enumerate(SECOND, start=1)]}


def _resolve(client):
    outcome = resolve_album_releases({"artist_mbid": ARTIST, "canonical_name": "Vela", "local_name": "Vela",
                                      "albums": [_album()]}, client=client)
    [album] = outcome["albums"]
    return album, outcome


def test_a_disc_whose_album_is_included_in_the_double_as_its_own_release_takes_that_release():
    album, outcome = _resolve(_client())
    assert (album["state"], album["release_group_mbid"], album["release_mbid"], album["disc_position"]) == (
        "release", PART_GROUP, PART, None)
    # That release's own credit is the album's credit, which differs from the local artist.
    assert [part["artist_mbid"] for part in outcome["releases"][PART]["artist_credit"]] == [PROJECT]
    assert "artist_differs" in album["signals"]


def test_a_standalone_release_found_by_the_discs_title_and_tracks_takes_the_album_too():
    album, _outcome = _resolve(_client(included=False, searchable=True))
    assert (album["release_group_mbid"], album["release_mbid"], album["disc_position"]) == (PART_GROUP, PART, None)


def test_a_standalone_release_with_other_tracks_leaves_the_disc_decision():
    other = [("Dark Room", 210), ("Else", 90), ("Other", 400), ("Ending", 300)]
    album, _outcome = _resolve(_client(part_tracks=other))
    assert (album["state"], album["release_group_mbid"], album["release_mbid"], album["disc_position"]) == (
        "release", DOUBLE_GROUP, DOUBLE, 2)


def test_without_any_standalone_release_the_disc_decision_stays():
    album, _outcome = _resolve(_client(included=False))
    assert (album["release_group_mbid"], album["release_mbid"], album["disc_position"]) == (DOUBLE_GROUP, DOUBLE, 2)


def test_a_standalone_release_fitting_only_by_its_lengths_leaves_a_disc_fitting_by_titles_and_lengths():
    """A disc of a reissue that lists the album's songs under their own titles at their own lengths
    fits better than the original release of the same title whose titles are translated: lengths
    alone never take an album from a disc that agrees on both."""
    translated = [(f"Mörkt rum {number}", seconds) for number, (_name, seconds) in enumerate(SECOND, start=1)]
    album, _outcome = _resolve(_client(part_tracks=translated, part_title="Dark Rooms"))
    assert (album["state"], album["release_group_mbid"], album["release_mbid"], album["disc_position"]) == (
        "release", DOUBLE_GROUP, DOUBLE, 2)
