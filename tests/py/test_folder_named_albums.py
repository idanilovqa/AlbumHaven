"""The album a folder of untagged songs is by its folders' and files' names. Every name here is invented."""
from __future__ import annotations

import pytest

from music_app.services.album_local_membership import missing_album_identity_tags
from music_app.services.folder_named_albums import folder_named_songs
from music_app.services.untagged_folder_albums import in_its_folders_album, with_folder_albums

SONGS = ("Copper Tide", "Lantern Street", "Salt and Timber", "Northern Ferry")
NUMBERED = tuple(f"{place:02d} - {title}.flac" for place, title in enumerate(SONGS, start=1))
NO_TAGS = {"artist": "Unknown Artist", "album_artist": "Unknown Artist", "album": ""}
ROOT = "/library"


def _entry(path, *, seconds=200, **tags):
    name = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return {"path": f"{ROOT}/{path}", "title": name, "track_number": None, "disc_number": None, "year": None,
            "duration_seconds": seconds, **NO_TAGS, **tags}


def _named(folder, names=NUMBERED, **tags):
    return folder_named_songs(folder, [_entry(f"{folder}/{name}", **tags) for name in names])


@pytest.mark.parametrize("folder, names, album, artist, year", [
    ("New/Amberline - Harbour", NUMBERED, "Harbour", "Amberline", None),
    ("Amberline - Harbour (1998)", NUMBERED, "Harbour", "Amberline", 1998),
    ("Rock/Amberline - 1998 - Harbour", NUMBERED, "Harbour", "Amberline", 1998),
    ("New/1998 - Amberline - Harbour", NUMBERED, "Harbour", "Amberline", 1998),
    ("Amberline/1998 - Harbour", NUMBERED, "Harbour", "Amberline", 1998),
    ("Amberline/Harbour", [f"Amberline - {name}" for name in NUMBERED], "Harbour", "Amberline", None),
    ("New/VA - Harbour Lights", [f"Singer {n} - Song {n}.mp3" for n in range(4)], "Harbour Lights", "Various Artists",
     None),
    ("Ferry Tales/2004 - Second Crossing", [f"1{n:02d}-Singer {n} - Song {n}.mp3" for n in range(1, 5)],
     "Second Crossing", "Various Artists", 2004),
])
def test_a_folder_that_names_an_artist_and_an_album_is_that_album(folder, names, album, artist, year):
    songs = _named(folder, names)
    assert len(songs) == len(names)
    assert {(song["album"], song["album_artist"], song.get("year")) for song in songs.values()} == {
        (album, artist, year)}


@pytest.mark.parametrize("folder, names", [
    ("New/Harbour", NUMBERED),  # An album alone.
    ("Amberline", NUMBERED),  # An artist or a genre alone.
    ("Amberline/Harbour", NUMBERED),  # A parent the file names do not confirm: as often a genre.
    ("Amberline/Live", NUMBERED),
    ("Ada North/Quiet Cycle/01-First Opera/CD 1", NUMBERED),  # A numbered work: neither artist nor album.
    ("01 - First Opera", NUMBERED),
    ("New/Unknown Artist - Harbour", NUMBERED),
    ("New/Amberline - Unknown Album", NUMBERED),
    ("Phone/REC001", ("AUD-2003.mp3", "AUD-2004.mp3")),
    ("Amberline - Harbour", ("Copper Tide.mp3",)),  # A single song.
])
def test_a_folder_in_doubt_stays_loose_tracks(folder, names):
    assert _named(folder, names) == {}


def test_a_lone_file_is_an_album_only_when_it_is_as_long_as_one():
    (song,) = _named("New/Amberline - Harbour (1998)", ("Amberline - Harbour.flac",), seconds=48 * 60).values()
    assert (song["album"], song["album_artist"]) == ("Harbour", "Amberline")
    assert not _named("New/Amberline - Harbour (1998)", ("Amberline - Harbour.flac",), seconds=19 * 60)


def test_the_songs_take_titles_numbers_and_discs_from_their_files_where_no_tag_says_them():
    songs = list(_named("Amberline - Harbour").values())
    assert [(song["title"], song["track_number"], song["artist"]) for song in songs] == [
        (title, place, "Amberline") for place, title in enumerate(SONGS, start=1)]

    (tagged, *_rest) = _named("Amberline - Harbour", title="Own Title", track_number=9).values()
    assert not {"title", "track_number"} & set(tagged), "a tag of the song's own is never replaced"

    discs = _named("Amberline - Harbour", [f"CD{disc}/{name}" for disc in (1, 2) for name in NUMBERED])
    assert [song["disc_number"] for song in discs.values()] == [1] * 4 + [2] * 4
    together = _named("Amberline - Harbour", [f"{disc}0{n}-{title}.mp3" for disc in (1, 2)
                                              for n, title in enumerate(SONGS, start=1)])
    assert [(song["disc_number"], song["track_number"], song["title"]) for song in together.values()] == [
        (disc, place, title) for disc in (1, 2) for place, title in enumerate(SONGS, start=1)]


def test_a_file_name_with_other_words_before_the_title_keeps_them():
    titles = [song["title"] for song in _named("Amberline - Harbour", (
        "01 - Overture - Slow.flac", "02 - Suite - Fast.flac", "03 - Finale - Loud.flac")).values()]
    assert titles == ["Overture - Slow", "Suite - Fast", "Finale - Loud"]


class _Library:
    """The two reads of with_folder_albums, counted: the roots, and the matched folders (none here)."""

    def __init__(self):
        self.asked = []

    def execute(self, sql, _params=None):
        self.asked.append(sql)
        self.rows = [{"root_path": ROOT}] if "library_roots" in sql and "unnest" not in sql else []
        return self

    def fetchall(self):
        return self.rows


def _with_albums(*entries, stored=None):
    return with_folder_albums(_Library(), {entry["path"]: entry for entry in entries}, stored=stored)


def _shown(entries):
    return [in_its_folders_album(entry).get("album") for entry in entries.values()]


def test_an_untagged_song_is_grouped_by_its_folders_names_and_its_tags_stay_as_they_were_read():
    entries = _with_albums(*(_entry(f"Amberline - Harbour/{name}") for name in NUMBERED))
    assert _shown(entries) == ["Harbour"] * 4
    for entry in entries.values():
        assert (entry["album"], entry["artist"]) == ("", "Unknown Artist")
        assert missing_album_identity_tags(entry) is None


def test_untagged_songs_take_the_names_only_where_they_are_most_of_the_folder():
    tags = {"artist": "Slow Lantern", "album_artist": "Slow Lantern", "album": "Evening Post"}

    def folder(tagged, **options):
        return _with_albums(*(_entry(f"Amberline - Harbour/{name}", **(tags if place < tagged else {}))
                              for place, name in enumerate(NUMBERED)), **options)

    assert _shown(folder(1)) == ["Evening Post"] + ["Harbour"] * 3
    assert _shown(folder(2)) == ["Evening Post"] * 2 + [""] * 2
    named = folder(0)
    assert _shown(folder(3, stored=named)) == ["Evening Post"] * 3 + ["Harbour"], \
        "an album by its names stays one when its songs get tags one after another"


def test_a_file_without_a_length_takes_no_names():
    entries = _with_albums(*(_entry(f"Amberline - Harbour/{name}", seconds=200 if place else 0)
                             for place, name in enumerate(NUMBERED)))
    assert _shown(entries) == [""] + ["Harbour"] * 3


@pytest.mark.parametrize("artist, album", [
    ("Artista desconocido", "Álbum desconocido (12/03/2009 10:15:22)"), ("Artiste inconnu", "Album inconnu")])
def test_placeholder_tags_of_other_languages_count_as_missing_ones(artist, album):
    placeholders = {"artist": artist, "album_artist": artist, "album": album}
    entries = _with_albums(*(_entry(f"Amberline - Harbour (1998)/{name}", **placeholders) for name in NUMBERED))
    assert _shown(entries) == ["Harbour"] * 4
    (loose,) = _with_albums(_entry("New/Songs/01.mp3", **placeholders)).values()
    assert missing_album_identity_tags(loose) == "Missing artist and album"


def test_an_artists_album_with_a_placeholder_like_title_keeps_it():
    entry = _entry("Amberline - Harbour/01.flac", artist="Amberline", album_artist="Amberline", album="Untitled")
    assert missing_album_identity_tags(entry) is None and _shown(_with_albums(entry)) == ["Untitled"]


def test_tagged_songs_ask_nothing():
    library = _Library()
    tags = {"artist": "Amberline", "album_artist": "Amberline", "album": "Harbour"}
    entries = {entry["path"]: entry for entry in (_entry(f"Amberline - Harbour/{name}", **tags) for name in NUMBERED)}
    assert with_folder_albums(library, entries) is entries and not library.asked


def test_what_a_user_sets_is_no_longer_the_names():
    from music_app.services.untagged_folder_albums import BY_NAMES, held_after_edit

    (entry,) = list(_with_albums(*(_entry(f"Amberline - Harbour/{name}") for name in NUMBERED)).values())[:1]
    retitled = {**entry, "title": "Copper Tide (rough mix)"}
    held = held_after_edit(BY_NAMES, entry[BY_NAMES], entry, retitled)
    assert in_its_folders_album({**retitled, BY_NAMES: held})["title"] == "Copper Tide (rough mix)"
    assert held["album"] == "Harbour"

    other_artist = {**entry, "artist": "Slow Lantern", "album_artist": "Slow Lantern"}
    held = held_after_edit(BY_NAMES, entry[BY_NAMES], entry, other_artist)
    shown = in_its_folders_album({**other_artist, BY_NAMES: held})
    assert (shown["album"], shown["album_artist"], shown["artist"]) == ("Harbour", "Slow Lantern", "Slow Lantern")
    assert missing_album_identity_tags({**other_artist, BY_NAMES: held}) is None

    assert held_after_edit(BY_NAMES, entry[BY_NAMES], entry, {**other_artist, "album": "Evening Post"}) is None


def test_an_artist_tag_alone_makes_no_album_of_a_folder_that_was_none():
    entries = _with_albums(*(_entry(f"Amberline - Harbour/{name}", artist="Amberline", album_artist="Amberline")
                             for name in NUMBERED))
    assert {missing_album_identity_tags(entry) for entry in entries.values()} == {"Missing album"}


def test_what_a_scan_of_a_tagged_library_costs(record_property):
    """One look at each song's tags and no query, whatever the library's size; the time is recorded, not judged."""
    from time import perf_counter

    def library(albums):
        return {entry["path"]: entry for entry in (
            _entry(f"Artist {number // 10} - Album {number}/{name}", artist=f"Artist {number // 10}",
                   album_artist=f"Artist {number // 10}", album=f"Album {number}")
            for number in range(albums) for name in NUMBERED)}

    for albums in (250, 16500):
        entries, database = library(albums), _Library()
        started = perf_counter()
        assert with_folder_albums(database, entries) is entries
        record_property(f"scan_{len(entries)}_tagged_songs_ms", round((perf_counter() - started) * 1000))
        assert not database.asked

    entries = library(16500) | {entry["path"]: entry for number in range(100) for entry in (
        _entry(f"Untagged {number} - Harbour/{name}") for name in NUMBERED)}
    database, started = _Library(), perf_counter()
    named = with_folder_albums(database, entries)
    record_property("scan_66000_tagged_400_untagged_songs_ms", round((perf_counter() - started) * 1000))
    assert _shown(named).count("Harbour") == 400
    assert len(database.asked) == 1, "the library roots, once; no folder is asked for one by one"


def _signals(songs, seconds, titles, lengths):
    from music_app.services.musicbrainz_evidence import album_level, album_signals

    local = {"title": "Harbour", "year": None, "tracks": [{**song, "duration_seconds": seconds} for song in songs]}
    signals = album_signals(local, {"tracks": [{"title": title, "length": length} for title, length in zip(
        titles, lengths)]})
    return signals, album_level("exact", signals)


def test_an_album_of_placeholder_tags_is_its_release_also_in_another_order_and_without_lengths():
    from music_app.services.musicbrainz_release_identity import certainty_marker

    titles = [f"{colour} {place}" for colour in ("Amber", "Copper", "Silver", "Scarlet")
              for place in ("Anchor", "Beacon", "Cove", "Drift", "Eddy", "Foam")]
    songs = _named("New/Amberline - Harbour (1998)", [
        f"{number:02d} - {title}.mp3" for number, title in enumerate(titles, start=1)],
        title="Pista 5", artist="Intérprete desconocido", album_artist="Intérprete desconocido",
        album="Álbum desconocido (3/15/2008 9:40:44 AM)")
    signals, level = _signals(songs.values(), 200, titles[7:] + titles[:7], [None] * len(titles))
    assert {"track_list", "track_count", "lengths_unknown"} <= signals and "durations" not in signals
    assert level == "strong" and certainty_marker("release", signals) == (None, None), "every title, and their count"
    _others, level = _signals(songs.values(), 200, [f"Other {n}" for n in range(24)], [None] * 24)
    assert level != "strong"


def test_one_long_file_named_by_its_folder_is_the_release_of_that_length_and_no_other():
    songs = _named("New/Amberline - Harbour (1998)", ("Amberline - Harbour.flac",), seconds=48 * 60)
    fitting, off = (_signals(songs.values(), 48 * 60, SONGS, [minutes * 60_000] * 4)[0] for minutes in (12, 13))
    assert "whole_release_in_one_file" in fitting
    assert "whole_release_in_one_file" not in off
