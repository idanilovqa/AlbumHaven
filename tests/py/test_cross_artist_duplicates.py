"""Owner (2026-12-06): one release copied under two album artists is a duplicate when one album's album artist
is the other's track artist and the track lists match ("ДДТ • Прекрасная Любовь", every track by Юрий Шевчук,
and "Юрий Шевчук • Прекрасная любовь", the same 15 tracks with one retitled). Unrelated artists, different
track lists, discs or editions stay apart, as every other duplicate rule keeps them."""
from __future__ import annotations

from pathlib import PurePath

import pytest

from music_app.models.library import Album, Track
from music_app.services.library import _link_duplicate_album_sources

TITLES = [f"Песня {number}" for number in range(1, 16)]
LENGTHS = [200 + number * 7 for number in range(1, 16)]


def _album(folder, album_artist, track_artist, title="Прекрасная Любовь", *, year=2007, titles=TITLES,
           lengths=LENGTHS, disc=1, edition=None):
    tracks = [
        Track(path=f"{folder}/{number:02d}.flac", title=track_title, album=title, album_artist=album_artist,
              artist=track_artist, year=year, track_number=number, disc_number=disc, duration_seconds=length,
              edition=edition)
        for number, (track_title, length) in enumerate(zip(titles, lengths), start=1)
    ]
    return Album(key=folder, name=title, album_artist=album_artist, tracks=tracks)


def _duplicates(*albums):
    contexts = _link_duplicate_album_sources(list(albums), defer_source_payloads=True)
    return [bool(context["has_duplicate_files"]) for context in contexts]


def _shevchuk(**changes):
    return _album("Music/Юрий Шевчук/Прекрасная любовь", "Юрий Шевчук", "Юрий Шевчук",
                  title="Прекрасная любовь", **changes)


def _ddt(**changes):
    return _album("Music/ДДТ/Прекрасная Любовь", "ДДТ", "Юрий Шевчук", **changes)


def test_the_owner_example_is_one_album_copied_twice():
    retitled = [*TITLES]
    retitled[10] = "Живой"
    ddt, shevchuk = _ddt(), _shevchuk(titles=retitled)

    assert _duplicates(ddt, shevchuk) == [True, True]
    contexts = _link_duplicate_album_sources([ddt, shevchuk], defer_source_payloads=True)
    folders = {PurePath(source["folder_path"]).parts[-2] for source in contexts[0]["materialize_sources"]()}
    assert folders == {"ДДТ", "Юрий Шевчук"}


def test_the_track_artist_side_finds_the_copy_whichever_album_comes_first():
    assert _duplicates(_shevchuk(), _ddt()) == [True, True]


def test_unrelated_album_artists_of_one_title_stay_apart():
    other = _album("Music/Другой/Прекрасная Любовь", "Другой", "Другой")
    assert _duplicates(_shevchuk(), other) == [False, False]


@pytest.mark.parametrize("changes", [
    pytest.param({"lengths": [*LENGTHS[:-1], LENGTHS[-1] + 3]}, id="a length beyond the copy tolerance"),
    pytest.param({"titles": TITLES[:-1], "lengths": LENGTHS[:-1]}, id="one track fewer"),
    pytest.param({"titles": ["Другая", "Иная", *TITLES[2:]]}, id="two titles of fifteen differ"),
    pytest.param({"disc": 2}, id="another disc"),
    pytest.param({"edition": "Deluxe"}, id="another edition"),
    pytest.param({"year": 2008}, id="another year"),
])
def test_a_different_release_under_the_track_artist_stays_apart(changes):
    assert _duplicates(_ddt(), _shevchuk(**changes)) == [False, False]


def test_a_length_within_the_copy_tolerance_is_still_a_copy():
    assert _duplicates(_ddt(), _shevchuk(lengths=[*LENGTHS[:-1], LENGTHS[-1] + 2])) == [True, True]


def test_same_artist_copies_keep_their_rule():
    first = _album("Music/ДДТ/Прекрасная Любовь", "ДДТ", "ДДТ")
    second = _album("Hoard/ДДТ/Прекрасная Любовь", "ДДТ", "ДДТ", titles=["Другая", *TITLES[1:]])
    assert _duplicates(first, second) == [True, True]


@pytest.mark.parametrize("statement", ["candidates", "index scope"])
def test_cross_artist_copies_are_found_by_keyed_lookups_in_both_directions(statement):
    """The keyed duplicate read and the Problematic Files scope find a cross-artist copy from either album by
    index lookups (0093 by album artist, 0355 by track artist), never by reading the library."""
    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import _duplicate_candidate_album_ids_for_keys_sql

    sql = " ".join((_duplicate_candidate_album_ids_for_keys_sql() if statement == "candidates"
                    else problematic_index._SCOPE_SQL).split())
    by_album_artist = ("library.duplicate_identity_text(files.scan_file_album_artist) = {}.track_artist_identity "
                       "and library.duplicate_identity_text(files.scan_file_album) = {}.album_identity "
                       "and library.duplicate_identity_year(files.scan_file_year) = {}.album_year")
    by_track_artist = ("library.duplicate_identity_text(files.scan_file_artist) = {}.album_artist_identity "
                       "and library.duplicate_identity_text(files.scan_file_album) = {}.album_identity "
                       "and library.duplicate_identity_year(files.scan_file_year) = {}.album_year")
    alias = "requested" if statement == "candidates" else "own"
    assert by_album_artist.format(alias, alias, alias) in sql
    assert by_track_artist.format(alias, alias, alias) in sql
    # Both lookups keep the indexes' partial predicate, so the planner can use them.
    lookups = sql[sql.index(by_album_artist.format(alias, alias, alias)):]
    assert lookups.count("files.scan_cache_stale is false and files.scan_file_entry_is_object is true") >= 2
