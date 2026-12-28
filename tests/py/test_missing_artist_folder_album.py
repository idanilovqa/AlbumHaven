"""Songs without an artist tag that lie among the songs of exactly one album are that album's: the same folder, the same
album tag and numbers it lacks. Their missing artist stays missing. Anything less certain leaves them as they are."""
from __future__ import annotations

import pytest

from music_app.services import album_local_membership as membership
from music_app.services.album_local_membership import folder_album_identities
from music_app.services.library import build_albums_from_file_cache
from music_app.services.scan_cache_persistence import (
    _file_cache_with_inferred_blank_album_memberships, _inventory_rows_from_albums)

FOLDER = r"C:\Music\Harbour Lights Soundtrack"
ALBUM = "orrin vale::harbour lights"


def _song(folder, disc, number, *, artist="Orrin Vale", album="Harbour Lights", **facts):
    path = rf"{folder}\{number:02d} - Song {disc}-{number}{facts.pop('copy', '')}.mp3"
    return path, {"path": path, "album": album, "artist": artist, "artists": [artist], "album_artist": artist,
                  "title": f"Song {disc}-{number}", "track_number": number, "disc_number": disc, "year": 2004,
                  "mtime": 1.0, "size": 1, "duration_seconds": 100 * disc + number, "library_root_id": "main", **facts}


def _untagged(folder, disc, number, **facts):
    return _song(folder, disc, number, artist="Unknown Artist", **facts)


def _published(entries):
    """(album key by path, album rows, featured rows, track rows, file rows) of a scan's save of the entries."""
    cache = dict(entries)
    before = {path: dict(entry) for path, entry in cache.items()}
    albums = build_albums_from_file_cache(_file_cache_with_inferred_blank_album_memberships(cache), set())
    artists, album_rows, featured, tracks, files = _inventory_rows_from_albums(cache, albums)
    assert cache == before, "the tags as read are kept"
    return {row["track_key"]: row["album_key"] for row in tracks}, album_rows, featured, tracks, files, artists


def _entry(files, path):
    metadata = next(row["metadata"] for row in files if row["private_path"] == path)
    return getattr(metadata, "obj", metadata)["scan_cache"]["file_entry"]


def _two_discs():
    """Sixteen songs on two discs with an artist and the six numbers they lack without one."""
    first, second = FOLDER + r"\CD1_320", FOLDER + r"\CD2_160"
    lacking = {(1, 4), (1, 5), (1, 6), (1, 8), (1, 9), (2, 2)}
    return [(_untagged if (disc, number) in lacking else _song)(folder, disc, number)
            for disc, folder in ((1, first), (2, second)) for number in range(1, 12)]


def test_songs_without_an_artist_among_one_album_s_songs_are_that_album_s():
    keys, album_rows, featured, tracks, files, _artists = _published(_two_discs())

    assert set(keys.values()) == {ALBUM} and len(keys) == 22
    [album] = album_rows
    metadata = getattr(album["metadata"], "obj", album["metadata"])
    assert album["artist_key"] == "orrin vale" and metadata["album_artist"] == "Orrin Vale"
    assert metadata["is_compilation"] is False and metadata["featured_artists"] == []
    assert {row["artist_key"] for row in featured} == {"orrin vale"}, "the album is not listed under Unknown Artist"

    path = _two_discs()[3][0]
    entry = _entry(files, path)
    assert entry["artist"] == entry["album_artist"] == "Unknown Artist", "no artist is invented in the tags read"
    assert not entry.get("local_album_membership_problem"), "it is no loose track"
    [track] = [row for row in tracks if row["track_key"] == path]
    assert track["artist_key"] == "unknown artist", "the matched release proposes the artist"


@pytest.mark.parametrize("year", [None, 1998])
def test_their_own_year_tag_neither_splits_the_album_nor_changes_its_year(year):
    songs = [_song(FOLDER, 1, number) for number in (1, 2, 4)]
    lone = _untagged(FOLDER, 1, 3, year=year)
    keys, album_rows, _featured, _tracks, files, _artists = _published([lone, *songs])
    assert set(keys.values()) == {ALBUM} and [row["release_year"] for row in album_rows] == [2004]
    assert _entry(files, lone[0])["year"] == year


@pytest.mark.parametrize("change", [
    "another album artist beside them", "another edition beside them", "another year beside them", "another album tag", "another folder",
    "a number that is taken", "a number two of them share", "no number", "no other song"])
def test_songs_without_an_artist_stay_as_they_are_when_anything_is_unclear(change):
    folder = FOLDER
    songs = [_song(folder, 1, number) for number in (1, 2, 4)]
    lone = _untagged(folder, 1, 3)
    if change == "another album artist beside them":
        songs.append(_song(folder, 1, 5, artist="Mira Stone"))
    elif change == "another edition beside them":
        songs.append(_song(folder, 1, 5, edition="Live"))
    elif change == "another year beside them":
        songs.append(_song(folder, 1, 5, year=2011))
    elif change == "another album tag":
        lone = _untagged(folder, 1, 3, album="Harbour Nights")
    elif change == "another folder":
        lone = _untagged(r"C:\Music\Elsewhere", 1, 3)
    elif change == "a number that is taken":
        lone = _untagged(folder, 1, 2, copy=" (copy)")
    elif change == "a number two of them share":
        songs.append(_untagged(folder, 1, 3, copy=" (copy)"))
    elif change == "no number":
        lone = _untagged(folder, 1, 3, track_number=None)
    elif change == "no other song":
        songs = []

    keys, _albums, _featured, _tracks, files, _artists = _published([*songs, lone])

    assert keys[lone[0]] != ALBUM
    assert _entry(files, lone[0])["local_album_membership_problem"] == "Missing artist"


def test_a_song_with_a_track_artist_or_without_an_album_tag_is_not_this_rule_s():
    songs = [_song(FOLDER, 1, number) for number in (1, 2, 4)]
    guest = _song(FOLDER, 1, 3, artist="Mira Stone", album_artist="Orrin Vale")
    unnamed = _song(FOLDER, 1, 5, artist="Mira Stone", album_artist="Unknown Artist")
    assert folder_album_identities([entry for _path, entry in [*songs, guest, unnamed]]) == {}
    no_album = _untagged(r"C:\Music\Mixed", 1, 3, album="")
    others = [_song(r"C:\Music\Mixed", 1, number) for number in (1, 2, 4)]
    _keys, _albums, _featured, _tracks, files, _artists = _published([*others, no_album])
    assert _entry(files, no_album[0])["local_album_membership_problem"] == "Missing artist and album"


def test_a_folder_without_such_songs_is_read_once_and_changes_nothing():
    entries = dict(_song(FOLDER, 1, number) for number in range(1, 10))
    assert _file_cache_with_inferred_blank_album_memberships(entries) is entries


def test_only_the_folders_that_hold_such_a_song_are_looked_at(monkeypatch):
    """Whether 200 or 20,000 other albums stand beside it, the same files have their tags compared."""
    looked = []
    missing = membership.missing_album_identity_tags
    monkeypatch.setattr(membership, "missing_album_identity_tags", lambda entry: looked.append(entry) or missing(entry))
    counts = []
    for albums in (200, 20_000):
        entries = dict([*_two_discs(), *(_song(rf"C:\Music\Album {number}", 1, 1) for number in range(albums))])
        looked.clear()
        assert len(folder_album_identities(entries.values())) == 6
        counts.append(len(looked))
    assert counts == [6 + 22, 6 + 22]


def test_a_flat_folder_of_thousands_costs_a_fixed_number_of_looks_per_file(monkeypatch):
    """Songs with and without an artist in one folder are never compared pair by pair."""
    looked = []
    text = membership._text
    monkeypatch.setattr(membership, "_text", lambda value: looked.append(value) or text(value))
    per_file = []
    for count in (200, 4_000):
        entries = dict((_untagged if number % 2 else _song)(FOLDER, 1, number) for number in range(1, count + 1))
        looked.clear()
        assert len(folder_album_identities(entries.values())) == count // 2
        per_file.append(len(looked) / count)
    assert per_file[1] <= per_file[0] <= 12
