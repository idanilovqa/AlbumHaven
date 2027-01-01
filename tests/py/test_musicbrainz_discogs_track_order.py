"""Track order on Discogs: an album whose files follow no MusicBrainz edition's order is compared
with its Discogs master's versions, by the same pairing and order rules. A version in the
files' order is recorded as the order source; the MusicBrainz release stays the album's."""
from __future__ import annotations

from music_app.services.discogs_metadata import DiscogsMetadataClient
from music_app.services.musicbrainz_album_discogs_lookup import MAX_ORDER_VERSIONS, lookup_album

TRACKS = [("Opening", 200), ("Middle", 250), ("Closing", 300), ("Encore", 180), ("Reprise", 150)]
LOCAL_ORDER = [0, 2, 1, 3]


def _album(*, order_differs=True, order=LOCAL_ORDER):
    return {"id": 7, "title": "Kingdom", "year": 2010, "signature": "s", "local_name": "LSC",
            "canonical_name": "Long Signal Collective", "order_differs": order_differs,
            "tracks": [{"title": TRACKS[index][0], "duration_seconds": TRACKS[index][1], "disc_number": 1,
                        "track_number": number} for number, index in enumerate(order, start=1)]}


def _release(order, master=501):
    return {"title": "Kingdom", "year": 2010, "master_id": master, "identifiers": [],
            "tracklist": [{"position": str(number), "type_": "track", "title": TRACKS[index][0],
                           "duration": f"{TRACKS[index][1] // 60}:{TRACKS[index][1] % 60:02d}"}
                          for number, index in enumerate(order, start=1)]}


def _discogs(versions, *, found_order=range(4), fail_on=None):
    """The search finds release 600 (``found_order``); master 501 lists ``versions`` (id: order)."""
    calls = []

    def get_json(path, params):
        calls.append(path)
        if path == fail_on:
            return None
        if path == "/database/search":
            return {"results": [{"id": 600, "title": "Band - Kingdom"}]}
        if path == "/masters/501/versions":
            return {"versions": [{"id": version, "title": "Kingdom", "format": "CD, Album"}
                                 for version in versions], "pagination": {"pages": 1}}
        release = int(path.rsplit("/", 1)[1])
        return _release(found_order if release == 600 else versions[release])

    client = DiscogsMetadataClient(get_json)
    client.calls = calls
    return client


def test_master_versions_lists_each_version_with_its_format():
    found = _discogs({701: range(4)}).master_versions(501)
    assert found == {"classification": "complete", "versions": [{"id": 701, "format": "CD, Album"}],
                     "total": 1}


def test_a_master_version_in_the_files_order_is_recorded_as_the_order_source():
    discogs = _discogs({701: range(4), 702: LOCAL_ORDER})
    result = lookup_album(_album(), discogs=discogs)
    assert (result["classification"], result["album"]["discogs_release_id"], result["album"]["order_release_id"]) == (
        "found", 600, 702)


def test_the_found_release_itself_in_the_files_order_needs_no_versions():
    discogs = _discogs({}, found_order=LOCAL_ORDER)
    assert lookup_album(_album(), discogs=discogs)["album"]["order_release_id"] == 600
    assert "/masters/501/versions" not in discogs.calls


def test_no_version_in_the_files_order_records_none_and_keeps_the_release():
    result = lookup_album(_album(), discogs=_discogs({701: range(4), 702: [3, 2, 1, 0]}))
    assert (result["album"]["discogs_release_id"], result["album"]["order_release_id"]) == (600, None)


def test_extra_local_tracks_after_a_version_in_order_still_follow_it():
    album = _album()
    album["tracks"].append({"title": "Hidden Bonus", "duration_seconds": 61, "disc_number": 1, "track_number": 5})
    discogs = _discogs({702: LOCAL_ORDER})
    assert lookup_album(album, discogs=discogs)["album"]["order_release_id"] == 702


def test_a_version_with_a_track_no_file_holds_is_no_order_source():
    discogs = _discogs({702: [0, 2, 1, 4, 3]})
    assert lookup_album(_album(), discogs=discogs)["album"]["order_release_id"] is None


def test_versions_are_read_within_a_bound():
    versions = {700 + number: [3, 2, 1, 0] for number in range(1, 20)}
    discogs = _discogs(versions)
    lookup_album(_album(), discogs=discogs)
    assert sum(path.startswith("/releases/7") for path in discogs.calls) == MAX_ORDER_VERSIONS


def test_an_album_that_is_the_found_release_track_for_track_never_reads_versions():
    discogs = _discogs({702: LOCAL_ORDER}, found_order=LOCAL_ORDER)
    result = lookup_album(_album(order_differs=False), discogs=discogs)
    assert "/masters/501/versions" not in discogs.calls and "order_release_id" not in result["album"]


def test_an_outage_while_reading_versions_never_reads_as_no_order():
    result = lookup_album(_album(), discogs=_discogs({702: LOCAL_ORDER}, fail_on="/masters/501/versions"))
    assert result["classification"] == "provider_unavailable"
