"""The artist of a song that lacks only that tag, before any look-up: the one most songs beside it name, where a folder
around the album names it too. A wrong or misspelt tag beside it changes nothing; a compilation gives no artist."""
from __future__ import annotations

import pytest

from music_app.services import album_local_membership as membership
from music_app.services.album_local_membership import folder_album_identities
from music_app.services.untagged_folder_albums import BY_NAMES, in_its_folders_album, with_folder_albums
from tests.py.test_missing_artist_folder_album import _published, _song, _untagged

ALBUM = r"D:\Music\OST\Orrin Vale\2004 - Harbour Lights"


class OneRoot:
    """A library with one root folder and no stored match of a folder."""

    def execute(self, sql, *_args):
        self.rows = [{"root_path": "D:/Music"}] if "library_roots where" in sql else []
        return self

    def fetchall(self):
        return self.rows


def _beside(folder, names, *, disc=1, lacking=(9,), **facts):
    """Songs 1, 2, ... of ``folder`` by the artists ``names``, and those numbered ``lacking`` without one."""
    return dict([*(_song(folder, disc, number, artist=name, **facts) for number, name in enumerate(names, start=1)),
                 *(_untagged(folder, disc, number, **facts) for number in lacking)])


def _artists(entries):
    """The artists given to the songs without one."""
    return {found["album_artist"] for found in folder_album_identities(entries.values()).values()}


@pytest.mark.parametrize("beside", [
    ["Orrin Vale"] * 7 + ["harbour"],  # a wrong tag
    ["Orrin Vale"] * 6 + ["Orrin Val"] * 2,  # a letter missing
    ["Orrin Vale"] * 3 + ["orrin vale"] * 2 + ["harbour"],
])
def test_the_artist_most_songs_name_and_a_folder_names_too_is_the_songs_own(beside):
    assert _artists(_beside(ALBUM, beside)) == {"Orrin Vale"}


def test_the_songs_show_it_and_keep_the_tags_they_have():
    first, second = rf"{ALBUM}\CD1_320", rf"{ALBUM}\CD2_160"
    entries = {**_beside(first, ["Orrin Vale"] * 3 + ["harbour"], lacking=(5, 6)),
               **_beside(second, ["Orrin Vale"] * 3 + ["Orrin Val"], disc=2, lacking=(7,))}
    lacking = {path for path, entry in entries.items() if entry["artist"] == "Unknown Artist"}

    stored = with_folder_albums(OneRoot(), entries)

    assert {path for path, entry in stored.items() if entry.get(BY_NAMES)} == lacking and len(lacking) == 3
    for path in lacking:
        assert stored[path]["artist"] == stored[path]["album_artist"] == "Unknown Artist", "the tag as read stays"
        shown = in_its_folders_album(stored[path])
        assert (shown["artist"], shown["album_artist"], shown["artists"], shown["album"]) == (
            "Orrin Vale", "Orrin Vale", ["Orrin Vale"], "Harbour Lights")
    assert with_folder_albums(OneRoot(), stored) == stored, "a second scan changes nothing"
    keys, _albums, _featured, tracks, _files, _names = _published(stored)
    assert {keys[path] for path in lacking} == {"orrin vale::harbour lights"}
    assert {row["artist_key"] for row in tracks if row["track_key"] in lacking} == {"orrin vale"}


def test_a_song_tagged_since_and_songs_no_longer_agreeing_lose_it():
    stored = with_folder_albums(OneRoot(), _beside(ALBUM, ["Orrin Vale"] * 4, lacking=(8, 9)))
    held = sorted(path for path, entry in stored.items() if entry.get(BY_NAMES))
    assert len(held) == 2
    changed = {**stored, held[0]: {**stored[held[0]], "artist": "Mira Stone", "album_artist": "Mira Stone"}}
    again = with_folder_albums(OneRoot(), changed, stored=stored)
    assert BY_NAMES not in again[held[0]] and again[held[1]][BY_NAMES] == stored[held[1]][BY_NAMES]
    others = {path: {**entry, "artist": f"Singer {place}", "album_artist": f"Singer {place}"}
              if path not in held else entry for place, (path, entry) in enumerate(stored.items())}
    assert not any(entry.get(BY_NAMES) for entry in with_folder_albums(OneRoot(), others, stored=stored).values())


@pytest.mark.parametrize("folder, beside", [
    ("D:/Music/OST/Harbour Lights", ["Orrin Vale"] * 7 + ["Mira Stone"]),  # no folder names the artist
    (ALBUM, ["Orrin Vale"] * 2 + ["Mira Stone", "Ben South", "Ada North"]),  # a compilation in the artist's folder
    (ALBUM, ["Orrin Vale", "Mira Stone"]),  # no majority
    ("D:/Music/Rock/Harbour Lights", ["Rock"] * 5 + ["Mira Stone"]),  # a genre
    ("D:/Orrin Vale's/Harbour Lights", ["Orrin Vale"] * 5 + ["Mira Stone"]),
    ("D:/Music/Mira Stone/Harbour Lights", ["Orrin Vale"] * 5 + ["Mira Stone"]),  # the folder names the other one
    ("D:/Music/Harbour Lights", ["Harbour Lights"] * 5 + ["Mira Stone"]),  # the album's name, not its artist's
])
def test_one_sign_alone_gives_no_artist(folder, beside):
    entries = _beside(folder, beside)
    assert _artists(entries) == set()
    assert not any(entry.get(BY_NAMES) for entry in with_folder_albums(OneRoot(), entries).values())


def test_one_name_spelled_two_ways_is_one_artist_without_a_folder_that_names_it():
    assert _artists(_beside("D:/Music/OST/Harbour Lights", ["Orrin Vale"] * 6 + ["Orrin Val"])) == {"Orrin Vale"}
    assert _artists(_beside("D:/Music/OST/Harbour Lights", ["Orrin Vale", "Orrin Val"])) == set(), "which is right?"
    assert _artists(_beside(ALBUM, ["Orrin Vale", "Orrin Val"])) == {"Orrin Vale"}, "the folder tells"
    assert _artists(_beside("D:/Music/Kite/Lights", ["Kite", "Bite"])) == set(), "short names are not misspelt ones"


def test_a_folder_named_artist_and_album_names_the_artist():
    assert _artists(_beside("D:/Music/New/Orrin Vale - 2004 - Harbour Lights",
                            ["Orrin Vale"] * 4 + ["harbour"])) == {"Orrin Vale"}


def test_what_another_artist_s_songs_say_of_year_and_edition_does_not_count():
    entries = _beside(ALBUM, ["Orrin Vale"] * 4)
    path, wrong = _song(ALBUM, 1, 5, artist="harbour", year=1999, edition="Live")
    [found] = folder_album_identities([*entries.values(), wrong]).values()
    assert (found["album_artist"], found["year"]) == ("Orrin Vale", 2004)
    _path, taken = _song(ALBUM, 1, 9, artist="harbour", copy=" (copy)")
    assert not folder_album_identities([*entries.values(), taken]), "its number is another song's"


def test_the_scan_looks_at_no_song_more_than_before(monkeypatch):
    looked = []
    missing = membership.identity_tags_missing
    monkeypatch.setattr(membership, "identity_tags_missing", lambda entry: looked.append(1) or missing(entry))
    others = dict(_song(f"D:/Music/Artist {number}/Album", 1, 1) for number in range(5_000))
    assert with_folder_albums(OneRoot(), others) is others
    assert len(looked) == len(others), "one look at each file"
    looked.clear()
    with_folder_albums(OneRoot(), {**others, **_beside(ALBUM, ["Orrin Vale"] * 7 + ["harbour"])})
    assert len(looked) <= len(others) + 40, "and only at the songs beside one without an artist again"


def test_many_artists_in_one_flat_folder_are_compared_once_each(monkeypatch):
    compared = []
    close = membership._one_spelling
    monkeypatch.setattr(membership, "_one_spelling", lambda *names: compared.append(names) or close(*names))
    for count in (200, 4_000):
        compared.clear()
        _artists(_beside(ALBUM, [f"Singer {number}" for number in range(count)], lacking=(count + 1,)))
        assert len(compared) <= count


@pytest.mark.parametrize("artist", ["Artista desconocido", "Неизвестный исполнитель", "[Unknown Artist]", " unknown  artist "])
def test_a_placeholder_in_any_language_is_no_artist(artist):
    entries = dict([*(_song(ALBUM, 1, number, artist="Orrin Vale") for number in range(1, 4)),
                    _song(ALBUM, 1, 4, artist=artist)])
    assert membership.identity_tags_missing(entries[list(entries)[-1]]) == (True, False)
    assert _artists(entries) == {"Orrin Vale"}


@pytest.mark.parametrize(("album", "missing"), [
    ("Álbum desconocido", True), ("Unknown Album (3/15/2008 9:40:44 AM)", True), ("", True), (None, True),
    ("Untitled", False), ("Unknown", False), ("Unknown Harbours", False)])
def test_a_placeholder_album_beside_an_artist(album, missing):
    assert membership.identity_tags_missing({"artist": "Orrin Vale", "album_artist": "Orrin Vale", "album": album}) == (
        False, missing)
    assert membership.identity_tags_missing({"artist": None, "album_artist": None, "album": "Untitled"}) == (True, True)
