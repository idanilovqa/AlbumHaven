"""An album the title searches on Discogs miss: read by its headings or without its karaoke copies, found among a
master's editions, by a song's title or in the artist's discography. What makes a release certain stays the same."""
from __future__ import annotations

from music_app.services.discogs_album_search import MAX_EDITIONS, MAX_FURTHER_REQUESTS, without_karaoke
from music_app.services.discogs_metadata import DiscogsMetadataClient
from music_app.services.musicbrainz_album_discogs_lookup import lookup_album, musicbrainz_lacks_edition

SONGS = [("Copper Tide", 201), ("Willow Stair", 188), ("North Lantern Road", 254), ("Slow Ember", 305), ("Glass Orchard", 262)]


def _clock(seconds):
    return f"{seconds // 60}:{seconds % 60:02d}" if seconds else ""


def _release(title, songs, *, credit="Fen Arbour", master=None, year=2001):
    """``songs``: (title, seconds), or a heading's name alone."""
    tracklist, number = [], 0
    for song in songs:
        number += isinstance(song, tuple)
        tracklist.append({"position": str(number), "type_": "track", "title": song[0], "duration": _clock(song[1])}
                         if isinstance(song, tuple) else {"position": "", "type_": "heading", "title": song})
    return {"title": title, "year": year, "master_id": master, "identifiers": [], "artists": [{"id": 9, "name": credit}],
            "tracklist": tracklist}


def _discogs(releases, *, by_title=(), by_song=None, by_text=(), versions=None, discography=(), artists=("Fen Arbour",)):
    calls = []

    def hits(ids):
        return {"results": [{"id": number, "title": f"Someone - {releases[number]['title']}"} for number in ids]}

    def get_json(path, params):
        calls.append((path, dict(params)))
        if path == "/database/search":
            if params["type"] == "artist":
                return {"results": [{"id": 90 + number, "title": name} for number, name in enumerate(artists)]}
            if params.get("track"):
                return hits((by_song or {}).get(params["track"], ()))
            return hits(by_text if params.get("q") else by_title)
        if path.endswith("/versions"):
            return {"versions": [{"id": number, "format": form, "released": year}
                                 for number, form, year in (versions or {}).get(int(path.split("/")[2]), ())]}
        if path.startswith("/artists/"):
            return {"releases": list(discography), "pagination": {"pages": 1}}
        return releases[int(path.rsplit("/", 1)[1])]

    client = DiscogsMetadataClient(get_json)
    client.calls = calls
    return client


def _album(songs=SONGS, *, title="Harbour", year=2001, **more):
    return {"id": 900001, "title": title, "year": year, "local_name": "Fen Arbour", "canonical_name": None,
            "reason": "musicbrainz_unresolved", "mb_state": "unresolved", "tracks": [
                {"id": 900100 + number, "title": name, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
                for number, (name, seconds) in enumerate(songs, 1)], **more}


def _found(album, discogs):
    result = lookup_album(album, discogs=discogs)
    return result["album"]["discogs_release_id"] if result["classification"] == "found" else result["classification"]


# Headings --------------------------------------------------------------------------------------------

HEADED = ["The Tide Suite", ("Copper", 300), ("Willow", 340), ("Ember", 262), "The Stair Suite", ("North", 411), ("Glass", 190)]


def test_two_files_that_are_a_releases_two_headings_are_that_release():
    album = _album([("The Tide Suite", 905), ("The Stair Suite", 602)])
    found = lookup_album(album, discogs=_discogs({700: _release("Harbour", HEADED)}, by_title=[700]))["album"]
    assert found["discogs_release_id"] == 700 and len(found["tracks"]) == 5, "the release is kept whole"
    assert [(entry["local_track_id"], entry["release_position"], entry["joined"], entry["length_delta_s"], entry["position"])
            for entry in found["track_pairing"]] == [(900101, 1, "split", 3.0, "1"), (900102, 4, "split", 1.0, "4")]


def test_headings_need_every_length_and_a_sum_that_fits():
    album = _album([("The Tide Suite", 905), ("The Stair Suite", 602)])
    untimed = [song if isinstance(song, str) else (song[0], 0 if song[0] == "Glass" else song[1]) for song in HEADED]
    assert _found(album, _discogs({700: _release("Harbour", untimed)}, by_title=[700])) == "not_found"
    longer = _album([("The Tide Suite", 960), ("The Stair Suite", 602)])
    assert _found(longer, _discogs({700: _release("Harbour", HEADED)}, by_title=[700])) == "not_found"


# Karaoke copies --------------------------------------------------------------------------------------

def test_karaoke_copies_of_the_albums_own_songs_are_not_counted():
    songs = [*SONGS[:2], ("Copper Tide (Instrumental)", 201), ("Willow Stair -Karaoke-", 188)]
    discogs = _discogs({700: _release("Harbour", [(name, 0) for name, _seconds in SONGS[:2]])}, by_title=[700])
    assert _found(_album(songs), discogs) == 700
    assert _found(_album(SONGS[:4]), discogs) == "not_found", "other songs count"


def test_an_instrumental_of_no_other_song_stays():
    album = _album([("Copper Tide", 201), ("Moth and Lamp (Instrumental)", 90)])
    assert without_karaoke(album) is album
    assert len(without_karaoke(_album([*SONGS, ("Slow Ember (karaoke version)", 305)]))["tracks"]) == len(SONGS)


# Editions --------------------------------------------------------------------------------------------

def test_the_edition_with_the_files_tracks_is_found_among_the_masters():
    bonus = [*SONGS, ("Harbour (live)", 333)]
    releases = {700: _release("Harbour", SONGS, master=50), 701: _release("Harbour", bonus[:-1] + [("Extra", 90)], master=50),
                702: _release("Harbour", bonus, master=50, year=2023)}
    discogs = _discogs(releases, by_title=[700], versions={50: [
        (700, "CD, Album", "2001"), (703, "DVD-Video", "2001"), (701, "CD", "2001"), (702, "2xCD, Ltd", "2023")]})
    assert _found(_album(bonus), discogs) == 702
    assert "/releases/703" not in [path for path, _params in discogs.calls], "a video is no edition of the album"


def test_the_edition_whose_lengths_agree_is_taken_over_one_of_the_same_songs():
    other = [(name, seconds + 12) for name, seconds in SONGS]
    releases = {700: _release("Harbour", other, master=50), 701: _release("Harbour", SONGS, master=50)}
    versions = {50: [(700, "CD", "2001"), (701, "CD", "2005")]}
    assert _found(_album(), _discogs(releases, by_title=[700], versions=versions)) == 701
    # None agrees better: the release found stays.
    releases[701] = _release("Harbour", [(name, seconds + 20) for name, seconds in SONGS], master=50)
    assert _found(_album(), _discogs(releases, by_title=[700], versions=versions)) == 700


def test_editions_are_read_within_a_bound():
    releases = {number: _release("Harbour", SONGS[:3], master=50) for number in range(700, 760)}
    discogs = _discogs(releases, by_title=[700], versions={50: [(number, "CD", "2001") for number in releases]})
    assert _found(_album(), discogs) == "not_found"
    read = [path for path, _params in discogs.calls if path.startswith("/releases/")]
    assert len(set(read)) == MAX_EDITIONS and len(discogs.calls) <= 13 + MAX_FURTHER_REQUESTS


# A song's title --------------------------------------------------------------------------------------

def test_a_misspelt_album_is_found_by_the_artist_and_a_songs_title():
    discogs = _discogs({700: _release("Harbor Lights Revisited", SONGS)}, by_song={"North Lantern Road": [700]}, artists=())
    assert _found(_album(title="Hrbr"), discogs) == 700
    asked = [params for path, params in discogs.calls if params.get("track")]
    assert asked[0]["artist"] == "Fen Arbour" and asked[0]["track"] == "North Lantern Road"


def test_a_release_titled_otherwise_needs_the_artist_every_song_and_every_length():
    for release in (_release("Other", [(name, seconds + 12 * (-1) ** seconds) for name, seconds in SONGS]), _release("Other", SONGS, credit="Ada North"),
                    _release("Other", [*SONGS[:3], ("Moth", 90), ("Lamp", 91)]),
                    _release("Other", SONGS[:4]), _release("Other", [(name, 0) for name, _s in SONGS])):
        assert _found(_album(), _discogs({700: release}, by_song={"North Lantern Road": [700]}, artists=())) == "not_found"


# The discography -------------------------------------------------------------------------------------

def _item(number, title, year, *, main=None):
    return {"id": number, "type": "master" if main else "release", "title": title, "year": year, "role": "Main",
            **({"main_release": main} if main else {})}


def test_an_album_titled_in_another_language_is_found_in_the_artists_discography():
    releases = {700: _release("Songs of the Far Shore", SONGS), 701: _release("Older", SONGS[:2]), 702: _release("Newer", SONGS[:2])}
    discogs = _discogs(releases, discography=[_item(701, "Older", 1980), _item(702, "Newer", 2002), _item(700, "Songs of the Far Shore", 2001)])
    assert _found(_album(title="Дальний берег"), discogs) == 700
    assert "/releases/701" not in [path for path, _params in discogs.calls], "years away"


def test_a_discographys_master_of_the_same_songs_at_other_lengths_leads_to_its_other_editions():
    releases = {700: _release("Far Shore", [(name, seconds - 9) for name, seconds in SONGS], master=50), 701: _release("Far Shore", SONGS, master=50)}
    discogs = _discogs(releases, discography=[_item(50, "Far Shore", 2001, main=700)],
                       versions={50: [(700, "CD", "2001"), (701, "File, FLAC", "2001")]})
    assert _found(_album(title="Дальний берег"), discogs) == 701


def test_an_artists_discography_is_asked_once_for_all_its_albums():
    discogs, artists = _discogs({}, discography=[]), {}
    for number in range(3):
        assert lookup_album(_album(title=f"Harbour {number}"), discogs=discogs, artists=artists)["classification"] == "not_found"
    assert sum(path.startswith("/artists/") for path, _params in discogs.calls) == 1


# An artist nobody knows ------------------------------------------------------------------------------

def test_an_unfound_artists_album_is_searched_as_free_text_and_kept_without_lengths_under_its_own_artist():
    untimed = _release("Harbour", [(name, 0) for name, _seconds in SONGS])
    album = _album(reason="no_artist_found")
    result = lookup_album(album, discogs=_discogs({700: untimed}, by_text=[700]))
    assert result["album"]["discogs_release_id"] == 700
    assert not {"durations", "lengths_proven"} & set(result["album"]["signals"]), "a link, not proven by lengths"
    stranger = {**untimed, "artists": [{"id": 9, "name": "Ada North"}]}
    assert _found(album, _discogs({700: stranger}, by_text=[700])) == "not_found"
    assert not any(path.startswith("/artists/") for path, _params in _discogs({700: stranger}).calls)


def test_a_match_asked_about_only_for_its_uncertainty_lacks_no_edition():
    asked = {"mb_state": "release", "reason": "musicbrainz_tracks_missing"}
    assert musicbrainz_lacks_edition({**asked, "tracks_over_or_missing": False}, {"discogs_release_id": 1}) is None
    assert musicbrainz_lacks_edition({**asked, "tracks_over_or_missing": True}, {"discogs_release_id": 1}) == "discogs_edition"
