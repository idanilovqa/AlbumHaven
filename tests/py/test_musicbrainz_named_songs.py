"""A loose song without an artist or a title tag, found by the names of its file and its folder."""
from __future__ import annotations

import re

import pytest

from music_app.services.musicbrainz_loose_tracks import match_loose_track, tag_changes
from music_app.services.musicbrainz_named_songs import named_by_its_file

TIDE, NORD, LAMP = (f"{number}{number}{number}{number}{number}{number}{number}{number}-1111-4111-8111-111111111111"
                    for number in (3, 4, 5))


def _song(title, artist="Copper Tide", mbid=TIDE, seconds=200, album="Salt Roads"):
    return {"title": title, "artist_mbids": [mbid], "artist_names": [artist], "length": seconds * 1000,
            "releases": [{"title": album, "status": "Official", "release_group": {
                "id": f"group {album}", "title": album, "type": "Album", "secondary_types": []}}]}


def _words(text):
    return re.findall(r"\w+", str(text).casefold())


class _MusicBrainz:
    """Finds what MusicBrainz's index does: a phrase, any of the words, or a length."""

    def __init__(self, *songs, artists=(), classification=None):
        self.songs, self.artists, self.asked, self.classification = songs, artists, [], classification

    def search_recordings(self, title, mbids, *, limit=25, credit_name=None, any_words=False, seconds=None, **_other):
        self.asked.append(("song", title))
        if self.classification:
            return {"classification": self.classification, "recordings": []}
        phrase = " ".join(_words(title))
        found = [song for song in self.songs
                 if (any_words or phrase in " ".join(_words(song["title"])))
                 and (not mbids or song["artist_mbids"][0] in mbids)
                 and (not credit_name or " ".join(_words(credit_name)) in " ".join(_words(song["artist_names"][0])))
                 and (not seconds or abs(song["length"] / 1000 - seconds) <= 3)]
        return {"classification": "complete" if found else "not_found", "recordings": found[:limit],
                **({"truncated": True} if len(found) > limit else {})}

    def search_artists(self, name, **_how):
        self.asked.append(("artist", name))
        return {"classification": "complete", "candidates": list(self.artists)}

    def lookup_release_group(self, _group):
        return {"classification": "complete", "release_group": {}}


def _artist(name, mbid, *aliases):
    return {"mbid": mbid, "canonical_name": name, "aliases": [{"name": alias} for alias in aliases]}


def _track(path, **tags):
    name = path.rpartition("/")[2]
    return named_by_its_file({"title": name.rpartition(".")[0], "artist": "", "album": "", "year": "",
                              "duration_seconds": 200, "file_name": name, "private_path": f"/music/{path}",
                              "root_path": "/music", **tags})


def _found(path, *songs, artists=(), **tags):
    """The state and the tags proposed for the one file at ``path``."""
    track = _track(path, **tags)
    _classification, decision = match_loose_track(track, _MusicBrainz(*songs, artists=artists))
    return decision["state"], {change["field"]: change["proposed_value"] for change in tag_changes(track, decision)}


@pytest.mark.parametrize("name", [
    "Copper Tide - Harbour Glass", "05. Copper Tide - Harbour Glass", "Harbour Glass - Copper Tide",
    "Harbour Glass.Copper Tide.1998", "Copper Tide.Harbour Glass", "Copper Tide - Salt Roads - Harbour Glass",
    "Copper Tide - Harbour Glass (cover of Slow Lantern)", "Copper Tide - Harbour Glass (OST Winter Pier)"])
def test_every_way_a_name_is_written_finds_its_song(name):
    assert _found(f"Mixed/{name}.mp3", _song("Harbour Glass")) == (
        "certain", {"title": "Harbour Glass", "artist": "Copper Tide", "album": "Salt Roads"})


def test_a_version_in_brackets_is_part_of_the_title():
    assert _found("Mixed/Copper Tide - Harbour Glass (Live).mp3", _song("Harbour Glass"))[0] == "none"


@pytest.mark.parametrize("seconds", [0, 260])
def test_no_length_or_another_one_is_no_match(seconds):
    assert _found("Mixed/Copper Tide - Harbour Glass.mp3", _song("Harbour Glass"), duration_seconds=seconds)[0] == "none"


@pytest.mark.parametrize(("name", "artist", "title"), [
    ("Coper Tide - Harbour Glass", _artist("Copper Tide", TIDE), "Harbour Glass"),
    ("Copper Tide - Harbuor Glass", _artist("Copper Tide", TIDE), "Harbour Glass"),
    ("Severny Veter - Harbour Glass", _artist("Северный Ветер", TIDE, "Severny Veter"), "Harbour Glass"),
    ("Severnyj Veter - Harbour Glass", _artist("Северный Ветер", TIDE), "Harbour Glass")])
def test_a_name_spelled_otherwise_waits_for_a_person(name, artist, title):
    state, changes = _found(f"Mixed/{name}.mp3", _song(title, artist["canonical_name"]), artists=[artist])
    assert (state, changes["artist"], changes["title"]) == ("review", artist["canonical_name"], title)


def test_an_artist_of_another_name_is_not_taken():
    assert _found("Mixed/Copper Tide - Harbour Glass.mp3", _song("Harbour Glass", "Slow Lantern", LAMP),
                  artists=[_artist("Slow Lantern", LAMP)])[0] == "none"


def test_the_beginning_of_a_title_with_its_lyrics_is_the_title():
    lyrics = "Harbour Glass, the boats come in and nobody is waiting for them now"
    state, changes = _found(f"Mixed/Copper Tide - {lyrics}.mp3", _song("Harbour Glass"), _song("Harbour"),
                            _song("Boats come in"), artists=[_artist("Copper Tide", TIDE)])
    assert (state, changes["title"]) == ("review", "Harbour Glass")


def test_a_name_without_an_artist_waits_and_only_where_one_song_has_that_length():
    one, same = _song("Harbour Glass"), _song("Harbour Glass", "Slow Lantern", LAMP)
    longer = _song("Harbour Glass", "Slow Lantern", LAMP, seconds=260)
    assert _found("Mixed/07 Harbour Glass.mp3", one, longer) == (
        "review", {"title": "Harbour Glass", "artist": "Copper Tide", "album": "Salt Roads"})
    assert _found("Mixed/07 Harbour Glass.mp3", one, same)[0] == "none"
    many = [_song("Harbour Glass", "Copper Tide", TIDE)] * 101
    assert _found("Mixed/07 Harbour Glass.mp3", *many)[0] == "none", "not all of them were read"


@pytest.mark.parametrize("folder", ["Copper Tide/1998 - Salt Roads", "Copper Tide - Salt Roads"])
def test_an_artist_only_its_folder_names_waits_and_the_folders_album_is_taken(folder):
    other = {**_song("Harbour Glass"), "releases": [*_song("Harbour Glass", album="Best Of Tides")["releases"],
                                                    *_song("Harbour Glass")["releases"]]}
    assert _found(f"{folder}/07 Harbour Glass.mp3", other, _song("Harbour Glass", "Slow Lantern", LAMP)) == (
        "review", {"title": "Harbour Glass", "artist": "Copper Tide", "album": "Salt Roads"})


def test_a_tagged_artist_gets_the_title_its_file_name_gives():
    assert _found("Mixed/07 - Harbour Glass.mp3", _song("Harbour Glass"), artist="Copper Tide", artist_mbid=TIDE,
                  artist_name="Copper Tide") == ("certain", {"title": "Harbour Glass", "album": "Salt Roads"})


def test_a_song_with_both_tags_or_a_title_tag_of_another_song_is_not_read_by_its_name():
    assert _track("Mixed/Copper Tide - Harbour Glass.mp3", artist="Copper Tide", title="Low Water")["readings"] == []
    assert _track("Mixed/Copper Tide - Harbour Glass.mp3", title="Low Water")["readings"] == []


def test_songs_of_two_artists_that_fit_two_readings_change_nothing():
    songs = [_song("Harbour Glass", seconds=206), _song("Copper Tide", "Harbour Glass", LAMP, seconds=206)]
    assert _found("Mixed/Copper Tide - Harbour Glass.mp3", *songs)[0] == "none"


def test_one_file_asks_a_bounded_number_of_times():
    client = _MusicBrainz(artists=[_artist("Copper Tide", TIDE)])
    track = _track("Mixed/Copper Tide - Salt (note) - Roads - Harbour (note) - Glass (note) - Pier.mp3")
    assert match_loose_track(track, client)[1]["state"] == "none"
    assert len(track["readings"]) <= 6 and len(client.asked) <= 18


def test_an_unanswered_look_up_is_no_answer():
    classification, decision = match_loose_track(
        _track("Mixed/Copper Tide - Harbour Glass.mp3"), _MusicBrainz(classification="rate_limited"))
    assert (classification, decision["state"]) == ("rate_limited", "none")


def test_the_queries_ask_for_any_word_misspelt_and_for_a_length():
    from urllib.parse import parse_qs, urlsplit

    from music_app.services.musicbrainz_client import MusicBrainzClient

    client, asked = MusicBrainzClient.__new__(MusicBrainzClient), []
    client.base_url, client.user_agent = "http://mirror.test/ws/2", "test"
    client.search_page_size, client.max_search_pages, client.max_candidates = 25, 1, 25

    def get_json(url, _agent):
        asked.append(parse_qs(urlsplit(url).query)["query"][0])
        return {"count": 7, "recordings": [{"title": "Harbour Glass"}], "artists": []}, {}

    client.get_json = get_json
    client.search_recordings("Harbour Glass", [TIDE], any_words=True)
    assert client.search_recordings("Harbour Glass", [], seconds=200)["truncated"]
    client.search_artists("Copper AND Tide", fuzzy=True)
    assert asked == [f"recording:(harbour~ OR glass~) AND (arid:{TIDE})",
                     'recording:"Harbour Glass" AND dur:[197000 TO 203000]', "(copper~ OR and OR tide~)"]


@pytest.mark.parametrize("name, asked", [
    ("In a Glass Boat", "(in OR a OR glass~ OR boat~)"),
    ("Low Sun", "(low OR sun)"),
    ("Main Love That Song Harbour Orchestra", "(main OR love OR that OR song OR harbour~ OR orchestra~)"),
])
def test_a_search_for_any_word_stays_one_musicbrainz_answers(name, asked):
    """Every misspelling of a word is a term of the search, and it refuses one with too many: a short word stands for
    thousands, and so do many words together. Such a song would be asked about again and again without an answer."""
    from music_app.services.musicbrainz_client import _any_words

    assert _any_words(name) == asked
