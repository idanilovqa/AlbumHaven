"""A folder of songs without artist and album tags, matched as one release from file names, lengths and folder names.

The client is the app's own over an in-memory MusicBrainz, so its queries and answers are read as they are in use.
"""
from __future__ import annotations

import re
import urllib.parse

import pytest

from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_untagged_folders import folder_album, match_box, match_folder
from tests.py.musicbrainz_test_mirror import OK

HARBOUR = ("Copper Tide", "Lantern Street", "Salt and Timber", "Northern Ferry", "Glass Orchard")


def _mbid(number):
    return f"{number:08d}-1111-4111-8111-111111111111"


def _credit(name):
    return [{"name": name, "artist": {"id": _mbid(900 + sum(map(ord, name)) % 90), "name": name, "sort-name": name}}]


class MusicBrainz:
    """Releases by their title, their songs or their id, each ``add``ed with its discs of (title, seconds)."""

    def __init__(self):
        self.releases, self.asked = {}, []

    def add(self, title, artist, *discs, number=None):
        number = number or len(self.releases) + 1
        media = [{"position": position, "format": "CD", "track-count": len(songs), "tracks": [
            {"id": _mbid(number * 1000 + position * 100 + place), "position": place, "number": str(place),
             "title": song, "length": seconds and seconds * 1000, "recording": {
                 "id": _mbid(number * 2000 + position * 100 + place), "title": song,
                 "length": seconds and seconds * 1000},
             "artist-credit": _credit(artist)} for place, (song, seconds) in enumerate(songs, start=1)]}
            for position, songs in enumerate(discs, start=1)]
        self.releases[_mbid(number)] = {
            "id": _mbid(number), "title": title, "status": "Official", "date": "2026",
            "track-count": sum(map(len, discs)), "artist-credit": _credit(artist), "media": media, "release-group": {
                "id": _mbid(number + 500), "title": title, "primary-type": "Album", "first-release-date": "2026"}}
        return _mbid(number)

    def client(self):
        return MusicBrainzClient(base_url="http://mirror.test/ws/2", user_agent="Test", get_json=self._answer)

    def _answer(self, url, _agent, **_options):
        self.asked.append(url)
        parts = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parts.query).get("query", [""])[0]
        entity, _slash, key = parts.path.removeprefix("/ws/2/").partition("/")
        if entity == "release" and key in self.releases:
            return self.releases[key], OK
        if entity == "release-group" and key:
            return next((release["release-group"] for release in self.releases.values()
                         if release["release-group"]["id"] == key), {}), OK
        if entity == "artist" and key:
            return next({**credit["artist"], "aliases": []} for release in self.releases.values()
                        for credit in release["artist-credit"] if credit["artist"]["id"] == key), OK
        if entity == "release" and query:
            words = set(re.findall(r"\w+", query.casefold()))
            return {"releases": [release for release in self.releases.values()
                                 if set(re.findall(r"\w+", release["title"].casefold())) <= words]}, OK
        if entity == "recording" and query:
            asked = re.search(r'recording:"([^"]+)"', query)
            return {"recordings": [{"id": _mbid(1), "title": asked.group(1), "releases": [
                release for release in self.releases.values()
                if any(track["title"] == asked.group(1) for medium in release["media"] for track in medium["tracks"])]}]
                    } if asked else {}, OK
        return {"releases": [], "release-groups": [], "artists": [], "recordings": []}, OK


def _songs(titles, seconds=200):
    return [(title, seconds + 7 * place) for place, title in enumerate(titles)]


def _folder(path, *names, seconds=200, number=1, **tags):
    return {"id": number, "path": path, "songs": [
        {"track_file_id": number * 100 + place, "name": name, "title": name.rsplit("/", 1)[-1].rsplit(".", 1)[0],
         "duration_seconds": seconds + 7 * place, **tags} for place, name in enumerate(names)]}


def _harbour(path="New/Amberline - Harbour (2026)", **options):
    return _folder(path, *(f"{place:02d} - {title}.flac" for place, title in enumerate(HARBOUR, start=1)), **options)


@pytest.fixture()
def musicbrainz():
    found = MusicBrainz()
    found.add("Harbour", "Amberline", _songs(HARBOUR))
    return found


def _answer(musicbrainz, folder):
    classification, decision = match_folder(folder, musicbrainz.client())
    assert classification == "complete"
    return decision


def test_a_folder_holding_a_whole_release_is_certainly_it(musicbrainz):
    decision = _answer(musicbrainz, _harbour())
    assert (decision["state"], decision["reason"]) == ("certain", "whole_release")
    assert (decision["album"], decision["album_artist"]) == ("Harbour", "Amberline")
    assert [(song["track_file_id"], song["disc"], song["number"], song["title"], song["artist"])
            for song in decision["songs"]] == [
        (100 + place, 1, place + 1, title, "Amberline") for place, title in enumerate(HARBOUR)]


def test_a_folder_whose_name_says_nothing_is_found_by_its_songs(musicbrainz):
    assert _answer(musicbrainz, _harbour("New/Untitled folder"))["state"] == "certain"


def test_a_song_without_a_title_tag_takes_the_releases_title_and_keeps_its_names_version_words(musicbrainz):
    folder = _harbour()
    folder["songs"][1]["name"] = "02 - Lantern Stret.flac"
    folder["songs"][2].update(title="Salt and Timbre", name="03 - Salt and Timber.flac")
    folder["songs"][3]["name"] = "04 - Northern Ferry - Low Tide.flac"
    for song in (folder["songs"][1], folder["songs"][3]):
        song["title"] = song["name"].removesuffix(".flac")
    songs = _answer(musicbrainz, folder)["songs"]
    assert [(song["title"], song["untitled"]) for song in songs[:4]] == [
        ("Copper Tide", True), ("Lantern Street", True), ("Salt and Timber", False),
        ("Northern Ferry - Low Tide", True)]


def test_disc_folders_are_the_discs_of_one_release():
    musicbrainz = MusicBrainz()
    musicbrainz.add("Quiet Opera", "Ada North", _songs(HARBOUR[:3]), _songs(HARBOUR[3:], 300))
    folder = _folder("Works/Quiet Opera", *(f"CD1/{n:02d} {title}.flac" for n, title in enumerate(HARBOUR[:3], 1)))
    second = _folder("", *(f"CD2/{n:02d} {title}.flac" for n, title in enumerate(HARBOUR[3:], 1)),
                     seconds=300, number=2)
    folder["songs"] += second["songs"]
    decision = _answer(musicbrainz, folder)
    assert decision["state"] == "certain"
    assert [(song["disc"], song["number"]) for song in decision["songs"]] == [(1, 1), (1, 2), (1, 3), (2, 1), (2, 2)]


def test_the_work_and_disc_every_name_repeats_are_no_part_of_the_titles():
    album = folder_album(_folder("Box/03", "01 - Quiet Opera - Disk 1 - Prelude.flac",
                                 "02 - Quiet Opera - Disk 2 - Act One - Aria.flac"))
    assert [(track["disc_number"], track["track_number"], track["title"]) for track in album["tracks"]] == [
        (1, 1, "Prelude"), (2, 2, "Act One - Aria")]
    assert "Quiet Opera" in album["names"]


@pytest.mark.parametrize("change, reason", [
    ("few", "few_songs"), ("extra", "song_without_place"), ("missing", "songs_missing"),
    ("length", "lengths_unknown"), ("artist", "artist_differs")])
def test_a_release_short_of_certain_waits_for_approval(musicbrainz, change, reason):
    folder = _harbour("New/Amberline - Harbour" if change != "artist" else "New/Someone Else - Harbour")
    if change == "few":
        musicbrainz = MusicBrainz()
        musicbrainz.add("Harbour", "Amberline", _songs(HARBOUR[:3]))
        folder["songs"] = folder["songs"][:3]
    elif change == "extra":
        folder["songs"] += _folder("", "06 - Private Rehearsal Talk.flac", seconds=611, number=3)["songs"]
    elif change == "missing":
        folder["songs"] = folder["songs"][:-1]
    elif change == "length":
        folder["songs"][2]["duration_seconds"] = 0
    decision = _answer(musicbrainz, folder)
    assert (decision["state"], decision["reason"], decision["album"]) == ("review", reason, "Harbour")


def test_names_that_name_nothing_never_make_a_certain_match(musicbrainz):
    folder = _folder("New/Amberline - Harbour", *(f"Track {place:02d}.flac" for place in range(1, 6)))
    assert _answer(musicbrainz, folder)["state"] != "certain"


def test_a_folder_of_unrelated_songs_or_a_single_song_matches_nothing(musicbrainz):
    unrelated = _folder("New/Harbour", *(f"{place} Private Tape {word}.flac" for place, word in enumerate(
        ("Oak", "Elm", "Ash", "Fir"), start=1)), seconds=71)
    assert _answer(musicbrainz, unrelated)["state"] == "none"
    single = _harbour()
    single["songs"] = single["songs"][:1]
    musicbrainz.asked.clear()
    assert _answer(musicbrainz, single)["reason"] == "one_song"
    assert not musicbrainz.asked, "one song alone is asked about as a loose track"


def test_an_unanswering_musicbrainz_decides_nothing(musicbrainz):
    client = MusicBrainzClient(base_url="http://mirror.test/ws/2", user_agent="Test",
                               get_json=lambda *_args, **_options: (None, {"classification": "rate_limited"}))
    classification, decision = match_folder(_harbour(), client)
    assert classification != "complete" and decision["state"] == "none"


def _works(musicbrainz_songs):
    return [_folder(f"New/Collected Works/{place} {name}",
                    *(f"{n:02d} - {title}.flac" for n, title in enumerate(songs, 1)), number=place)
            for place, (name, songs) in enumerate(musicbrainz_songs, start=1)]


def test_folders_beside_each_other_that_are_one_box_are_each_its_discs():
    works = [("Quiet Opera", ("Prelude in Grey", "Ferry Chorus")), ("Winter Opera", ("Snow Aria", "Lamp Finale"))]
    musicbrainz = MusicBrainz()
    musicbrainz.add("Collected Works", "Ada North", *(_songs(songs) for _name, songs in works))
    classification, found = match_box(_works(works), "New/Collected Works", musicbrainz.client())
    assert classification == "complete"
    assert {number: [(song["track_file_id"], song["disc"], song["number"]) for song in decision["songs"]]
            for number, decision in found.items()} == {1: [(100, 1, 1), (101, 1, 2)], 2: [(200, 2, 1), (201, 2, 2)]}
    assert {(decision["state"], decision["album"]) for decision in found.values()} == {("certain", "Collected Works")}


def test_a_box_with_a_work_missing_is_none():
    works = [("Quiet Opera", ("Prelude in Grey", "Ferry Chorus")), ("Winter Opera", ("Snow Aria", "Lamp Finale"))]
    musicbrainz = MusicBrainz()
    musicbrainz.add("Collected Works", "Ada North", *(_songs(songs) for _name, songs in works),
                    _songs(("Missing Overture", "Missing Finale")))
    assert match_box(_works(works), "New/Collected Works", musicbrainz.client()) == ("complete", {})


def test_every_folder_name_above_a_work_is_asked_with_as_its_album_or_artist():
    musicbrainz = MusicBrainz()
    musicbrainz.add("Quiet Opera", "Ada North", _songs(HARBOUR))
    folder = _harbour("Ada North/Stage Works/01-Quiet Opera")
    decision = _answer(musicbrainz, folder)
    assert (decision["state"], decision["album"], decision["album_artist"]) == ("certain", "Quiet Opera", "Ada North")

    # File names that say nothing leave the folders alone to find it: by its lengths it only waits for approval.
    nameless = _folder("Ada North/Stage Works/01-Quiet Opera", *(f"Track {place:02d}.flac" for place in range(1, 6)))
    decision = _answer(musicbrainz, nameless)
    assert decision["state"] != "certain"
    asked = " ".join(urllib.parse.unquote_plus(url) for url in musicbrainz.asked)
    assert "Quiet Opera" in asked and "Stage Works" in asked and "Ada North" in asked


def test_a_folder_is_asked_about_with_few_names_however_deep_it_is():
    from music_app.services.musicbrainz_untagged_folders import _readings

    album = folder_album(_harbour("Shelf/Ada North/Stage Works/Early Years/02 - Quiet Opera"))
    readings = _readings(album)
    assert ("Quiet Opera", "Stage Works") in readings and len(readings) <= 6
