"""An album folder holding its songs and their instrumental versions (matcher 12).

The folder's regular songs are numbered 1-8 and the "(Instrumental)" files 1-7, sharing places. MusicBrainz
lists the album and its instrumental release as two groups. The regular release is the album's: its songs pair
with the plain files and the instrumental files stay as extra material. An alternate-version release (its title,
or every one of its tracks, naming another version: instrumental, remix, live, acoustic) never settles an album
whose own title names no such version while a regular release is still to be compared, and never outranks one
that fits. Hand-built groups; nothing calls MusicBrainz.
"""
from __future__ import annotations

from music_app.services.musicbrainz_enrichment import _fetch_tracks
from music_app.services.musicbrainz_evidence import (album_level, album_signals, alternate_version,
                                                     ranked_title_matches, title_keys)
from music_app.services.musicbrainz_leftovers import album_leftovers
from music_app.services.musicbrainz_track_order import pair_tracks

REGULAR_GROUP = "7c1e0a2b-3d4f-4a5b-9c6d-000000000001"
INSTRUMENTAL_GROUP = "7c1e0a2b-3d4f-4a5b-9c6d-000000000002"
REGULAR = "7c1e0a2b-3d4f-4a5b-9c6d-0000000000a1"
INSTRUMENTAL = "7c1e0a2b-3d4f-4a5b-9c6d-0000000000b1"
SONGS = ["Muster Point", "Ashen Shore", "Starfield", "Coldlock", "The Drift Engine", "Anabasis",
         "Landfall", "Wayfarer"]
SECONDS = [100, 386, 451, 386, 473, 499, 357, 368]


def _folder():
    """Regular songs 1-8 and instrumentals of songs 2-8 numbered 1-7, in title order at each place as a scan lists
    them: the instrumental first at some places, the song at others. One instrumental's title is misspelt."""
    regular = [{"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
               for number, (title, seconds) in enumerate(zip(SONGS, SECONDS), start=1)]
    instrumental = [{"title": f"{title.replace('Coldlock', 'Coldlok')} (Instrumental)", "duration_seconds": seconds + 1,
                     "disc_number": 1,
                     "track_number": number}
                    for number, (title, seconds) in enumerate(zip(SONGS[1:], SECONDS[1:]), start=1)]
    tracks = sorted(regular + instrumental, key=lambda track: (track["track_number"], track["title"]))
    return {"title": "Wayfarer", "year": 2016, "tracks": tracks}


def _remote(instrumental=False):
    songs = zip(SONGS[1:], SECONDS[1:]) if instrumental else zip(SONGS, SECONDS)
    return [{"position": number, "title": f"{title} (instrumental)" if instrumental else title,
             "length": (seconds + (1 if instrumental else 0)) * 1000}
            for number, (title, seconds) in enumerate(songs, start=1)]


class _Groups:
    remaining = 100

    def __init__(self):
        self.asked = []

    def call(self, method, group_id, **kwargs):
        self.asked.append((method, group_id))
        release, tracks = {REGULAR_GROUP: (REGULAR, _remote()),
                           INSTRUMENTAL_GROUP: (INSTRUMENTAL, _remote(instrumental=True))}[group_id]
        if method == "release_group_editions":
            return {"classification": "complete", "releases": [{"id": release, "media": [
                {"position": 1, "format": "CD", "tracks": tracks}]}]}
        assert method == "release_group_tracks", method
        if kwargs.get("exclude"):
            return {"classification": "not_found", "tracks": []}
        return {"classification": "complete", "release_id": release, "other_releases": False,
                "tracks": [{"title": track["title"], "length": track["length"]} for track in tracks]}


def _evidence(first, second):
    groups = {REGULAR_GROUP: "Wayfarer", INSTRUMENTAL_GROUP: "Wayfarer (instrumental)"}
    return {"title": "exact", "group": {"id": first, "title": groups[first], "first_release_date": "2016"},
            "remote": {"first_release_date": "2016"}, "signals": set(), "level": album_level("exact", set()),
            "release_id": None, "disc": None,
            "alternatives": [({"id": second, "title": groups[second], "first_release_date": "2016"}, "exact")]}


def test_the_regular_release_pairs_the_plain_files_and_the_instrumentals_are_extra_material():
    signals = album_signals(_folder(), {"first_release_date": "2016", "tracks": _remote()})
    assert {"superset", "track_list", "bonus_extras"} <= signals


def test_the_regular_group_decides_when_it_comes_first():
    evidence = _evidence(REGULAR_GROUP, INSTRUMENTAL_GROUP)
    assert _fetch_tracks(evidence, _folder(), _Groups()) is True
    assert (evidence["group"]["id"], evidence["release_id"]) == (REGULAR_GROUP, REGULAR)


def test_an_instrumental_group_first_in_line_gives_way_to_the_regular_release():
    evidence = _evidence(INSTRUMENTAL_GROUP, REGULAR_GROUP)
    assert _fetch_tracks(evidence, _folder(), _Groups()) is True
    assert (evidence["group"]["id"], evidence["release_id"]) == (REGULAR_GROUP, REGULAR)
    assert "bonus_extras" in evidence["signals"]


def test_an_alternate_version_release_still_decides_when_no_regular_release_fits():
    folder = {**_folder(), "tracks": [track for track in _folder()["tracks"] if "Instrumental" in track["title"]]}
    evidence = _evidence(INSTRUMENTAL_GROUP, REGULAR_GROUP)
    assert _fetch_tracks(evidence, folder, _Groups()) is True
    assert (evidence["group"]["id"], evidence["release_id"]) == (INSTRUMENTAL_GROUP, INSTRUMENTAL)


def test_a_version_named_by_the_title_or_by_every_track_unless_the_album_names_it_too():
    assert alternate_version("Wayfarer (instrumental)", [], "Wayfarer")
    assert alternate_version("Wayfarer", [track["title"] for track in _remote(instrumental=True)], "Wayfarer")
    assert alternate_version("Wayfarer [Live in Harbour City]", [], "Wayfarer")
    assert not alternate_version("Wayfarer (instrumental)", [], "Wayfarer (Instrumentals)")
    assert not alternate_version("Wayfarer (instrumental)", [], "Wayfarer Instrumentals")
    assert not alternate_version("Wayfarer (instrumental)", [], "Wayfarer",
                                 local_titles=["Starfield (Instrumental)", "Coldlock (Instrumental)"])
    assert not alternate_version("Wayfarer (Deluxe Edition)", [], "Wayfarer")
    assert not alternate_version("Wayfarer (Remastered)", [], "Wayfarer")
    assert not alternate_version("Wayfarer", [track["title"] for track in _remote()], "Wayfarer")


def test_among_equally_titled_groups_the_regular_one_comes_first():
    groups = [({"id": INSTRUMENTAL_GROUP, "title": "Wayfarer (instrumental)"}, title_keys("Wayfarer (instrumental)")),
              ({"id": REGULAR_GROUP, "title": "Wayfarer (Deluxe)"}, title_keys("Wayfarer (Deluxe)"))]
    assert [group["id"] for group, _agreement in ranked_title_matches("Wayfarer", groups)][0] == REGULAR_GROUP


def test_the_regular_songs_pair_with_the_release_and_the_instrumentals_are_left_for_their_own_release():
    folder = _folder()["tracks"]
    paired = pair_tracks(folder, {"media": [{"position": 1, "format": "CD", "tracks": _remote()}]})
    assert paired["quality"] != "ambiguous"
    assert sorted(folder[index]["title"] for index in paired["unpaired"]) == sorted(
        track["title"] for track in folder if "Instrumental" in track["title"])


class _Recordings:
    """MusicBrainz titles an instrumental recording without its version ("Starfield"); only the release's track
    says "Starfield (instrumental)". A phrase search finds no misspelt title."""

    def __init__(self):
        self.searched = []

    def call(self, method, *args, **kwargs):
        if method == "search_recordings":
            title = args[0]
            self.searched.append(title)
            if "(" in title or title not in SONGS:
                return {"classification": "not_found", "recordings": []}
            index = SONGS.index(title)
            on = [REGULAR] + ([INSTRUMENTAL] if index else [])
            return {"classification": "complete", "recordings": [
                {"id": f"7c1e0a2b-3d4f-4a5b-9c6d-1000000000{index:02d}", "title": title, "release_mbids": on}]}
        assert method == "lookup_release_tracklist", method
        return {"classification": "complete", "release": {
            "id": INSTRUMENTAL, "release_group_id": INSTRUMENTAL_GROUP, "title": "Wayfarer (instrumental)",
            "media": [{"position": 1, "format": "CD", "tracks": _remote(instrumental=True)}]}}


def test_the_instrumentals_are_found_as_their_own_release_under_their_bare_titles():
    album = {**_folder(), "tracks": [{**track, "id": number, "folder": "Wayfarer"}
                                     for number, track in enumerate(_folder()["tracks"], start=1)]}
    release = {"id": REGULAR, "release_group_id": REGULAR_GROUP,
               "media": [{"position": 1, "format": "CD", "tracks": _remote()}]}
    mirror = _Recordings()
    [found] = album_leftovers(album, release, ["7c1e0a2b-3d4f-4a5b-9c6d-2000000000a1"], mirror)
    assert (found["outcome"], found["release_mbid"], len(found["track_ids"])) == ("own_release", INSTRUMENTAL, 7)
    assert "Starfield" in mirror.searched

