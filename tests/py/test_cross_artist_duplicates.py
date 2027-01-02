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


# Owner (2026-12-07): albums of related album artists (a band and its side project, a band and a member's solo
# name, as the Gallery's Artist Family links them) are copies under the same strict track-list match. Only a
# stored family link relates two artists; their names never do.
def _side_project(**changes):
    return _album("Music/Шевчук и Ко/Прекрасная Любовь", "Шевчук и Ко", "Шевчук и Ко", **changes)


def _band(**changes):
    return _album("Music/ДДТ/Прекрасная Любовь", "ДДТ", "ДДТ", **changes)


RELATED = frozenset({frozenset({"ддт", "шевчук и ко"})})


def _related_duplicates(*albums, related=RELATED):
    contexts = _link_duplicate_album_sources(list(albums), defer_source_payloads=True, related_artists=related)
    return [bool(context["has_duplicate_files"]) for context in contexts]


def test_related_album_artists_with_matching_track_lists_are_copies():
    retitled = [*TITLES]
    retitled[3] = "Живой"
    assert _related_duplicates(_band(), _side_project(titles=retitled)) == [True, True]
    assert _related_duplicates(_side_project(), _band()) == [True, True]


def test_album_artists_without_a_family_link_stay_apart():
    assert _related_duplicates(_band(), _side_project(), related=frozenset()) == [False, False]
    assert _duplicates(_band(), _side_project()) == [False, False]


def test_a_link_to_a_third_artist_relates_neither():
    assert _related_duplicates(
        _band(), _side_project(), related=frozenset({frozenset({"ддт", "другой"})}),
    ) == [False, False]


@pytest.mark.parametrize("changes", [
    pytest.param({"lengths": [*LENGTHS[:-1], LENGTHS[-1] + 3]}, id="a length beyond the copy tolerance"),
    pytest.param({"titles": TITLES[:-1], "lengths": LENGTHS[:-1]}, id="one track fewer"),
    pytest.param({"titles": ["Другая", "Иная", *TITLES[2:]]}, id="two titles of fifteen differ"),
    pytest.param({"disc": 2}, id="another disc"),
    pytest.param({"edition": "Deluxe"}, id="another edition"),
    pytest.param({"year": 2008}, id="another year"),
])
def test_linked_album_artists_with_different_track_lists_stay_apart(changes):
    assert _related_duplicates(_band(), _side_project(**changes)) == [False, False]


@pytest.mark.parametrize("statement", ["candidates", "index scope"])
def test_related_albums_are_found_by_family_link_lookups(statement):
    """Family links by artist id (both directions, both stores the Gallery reads), then that artist's albums by
    artist id, then the folded title and year: each step a keyed lookup, so the work follows the requested
    albums' family, never the library."""
    from music_app.services import problematic_index
    from music_app.services.artist_family_links import family_related_artist_ids_sql
    from music_app.services.library_browse_postgres import _duplicate_candidate_album_ids_for_keys_sql

    links = " ".join(family_related_artist_ids_sql("requested.artist_id").split())
    for table in ("library.local_artist_family_links_current", "library.local_artist_family_links"):
        assert f"from {table} links where links.artist_id = requested.artist_id" in links
        assert f"from {table} links where links.related_artist_id = requested.artist_id" in links
    assert "source_family" not in links, "the links guessed from folders are gone (0624): nothing to leave out"
    sql = " ".join((_duplicate_candidate_album_ids_for_keys_sql() if statement == "candidates"
                    else problematic_index._SCOPE_SQL).split())
    assert links in sql
    assert ("where albums.artist_id = related.artist_id and albums.library_id = requested.library_id "
            "and library.duplicate_identity_text(albums.title) = library.duplicate_identity_text(requested.title)"
            ) in sql


def test_the_artist_family_relates_only_linked_album_artists_present():
    from music_app.services.artist_family_links import AlbumArtistFamily

    family = AlbumArtistFamily(album_artists={1: 10, 2: 20, 3: 30}, related={10: frozenset({20}), 20: frozenset({10})})
    assert family.related_identity_pairs({1: {"ддт"}, 2: {"шевчук и ко"}, 3: {"другой"}}) == RELATED
    assert family.related_identity_pairs({1: {"ддт"}, 3: {"другой"}}) == frozenset()


class _RecordingConnection:
    """Answers the duplicate source-row read with ``rows`` and the family read with no links, counting reads."""

    def __init__(self, rows):
        self.rows, self.statements = rows, []

    def execute(self, sql, params=None):
        self.statements.append(sql)
        rows = [] if "local_artist_family_links" in sql else self.rows

        class Cursor:
            def fetchall(self):
                return list(rows)
        return Cursor()


def _source_rows(albums):
    rows = []
    for album_id in range(1, albums + 1):
        for number in range(1, 3):
            path = f"/music/Artist {album_id}/Album/{number:02d}.flac"
            rows.append({
                "album_id": album_id, "album_key": f"artist-{album_id}::album", "track_key": f"{album_id}-{number}",
                "file_private_path": path, "duration_seconds": 200 + number, "file_entry_is_object": True,
                "file_entry": {"path": path, "album": "Album", "album_artist": f"Artist {album_id}",
                               "artist": f"Artist {album_id}", "title": f"Song {number}", "year": 2007,
                               "track_number": number, "disc_number": 1},
            })
    return rows


@pytest.mark.parametrize("albums", [2, 200])
def test_a_duplicate_computation_reads_the_family_once_whatever_its_size(albums):
    """One keyed family read per computation (none when the caller, a whole-library pass, already loaded it),
    at any candidate count."""
    from music_app.services.artist_family_links import AlbumArtistFamily
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository.__new__(PostgresLibraryBrowseRepository)
    connection = _RecordingConnection(_source_rows(albums))
    keys = [f"artist-{album_id}::album" for album_id in range(1, albums + 1)]
    repository.compute_duplicate_results_for_album_keys(connection, keys, candidate_album_ids=list(range(1, albums + 1)))
    assert sum("local_artist_family_links" in sql for sql in connection.statements) == 1
    assert len(connection.statements) == 2

    connection = _RecordingConnection(_source_rows(albums))
    repository.compute_duplicate_results_for_album_keys(
        connection, keys, candidate_album_ids=list(range(1, albums + 1)),
        artist_family=AlbumArtistFamily(album_artists={}, related={}),
    )
    assert not any("local_artist_family_links" in sql for sql in connection.statements)


@pytest.mark.parametrize("albums", [2, 200])
def test_no_family_read_when_no_two_albums_share_a_title_under_different_artists(albums):
    """A family link joins only same-title albums of different album artists: without such a pair the
    computation reads no links (the maintenance batch's statement budget)."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository.__new__(PostgresLibraryBrowseRepository)
    rows = _source_rows(albums)
    for row in rows:
        row["file_entry"]["album"] = f"Album {row['album_id']}"
    connection = _RecordingConnection(rows)
    keys = [f"artist-{album_id}::album" for album_id in range(1, albums + 1)]
    repository.compute_duplicate_results_for_album_keys(connection, keys, candidate_album_ids=list(range(1, albums + 1)))
    assert not any("local_artist_family_links" in sql for sql in connection.statements)
    assert len(connection.statements) == 1


@pytest.mark.parametrize("albums", [3, 1201])
def test_the_whole_library_fill_reads_the_family_links_once_per_pass(monkeypatch, albums):
    """The fill (scripts/prepare_duplicate_results.py) reads the library's family links once and maps albums to
    artists from its own album read; every batch reuses both."""
    from contextlib import nullcontext
    from music_app.services import problematic_index

    statements, families = [], []

    class Connection:
        def execute(self, sql, params=None):
            statements.append(sql)
            rows = ([{"id": album_id, "album_key": f"key-{album_id}", "artist_id": album_id % 7 + 1}
                     for album_id in range(1, albums + 1)] if "from library.local_albums" in sql
                    else [{"artist_id": 1, "related_artist_id": 2}] if "local_artist_family_links" in sql else [])

            class Cursor:
                def fetchall(self):
                    return rows
            return Cursor()

        def transaction(self):
            return nullcontext()

        def commit(self):
            pass

        def cursor(self):
            return type("Cursor", (), {"executemany": lambda *_args: None})()

    def rows(_repository, _connection, _library_id, batch, family):
        families.append(family)
        return []

    monkeypatch.setattr(problematic_index, "_duplicate_result_rows", rows)
    problematic_index._backfill_duplicate_results(object(), Connection(), 1)
    assert sum("local_artist_family_links" in sql for sql in statements) == 1
    assert len(families) == -(-albums // problematic_index.BACKFILL_BATCH)
    assert all(family is families[0] for family in families)
    assert families[0].related == {1: frozenset({2}), 2: frozenset({1})}
    assert families[0].album_artists[1] == 2
