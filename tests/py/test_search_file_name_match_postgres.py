"""A search's file-name match at the owner's library size (owner, 2026-12-09: "Neal Morse" took 3 s).

The UTF-8 hex prefilter over the whole path matched every file under a matching folder, through hex trigrams that
almost every path shares, so each search read posting lists as long as the library. A query with trigrams of its
own is matched through the file-name indexes and reads only the files whose names match."""
from __future__ import annotations

import json

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip
from tests.py.test_search_alias_maps_postgres import _nodes, _rows_read

# The owner's library: about 163k files; 612 under the Neal Morse folders, 166 of them named for him.
# The artist the seed names its folders for, and the search for him; other tests of this library search the same.
NAMED_ARTIST = "Neal Morse"
_LIBRARY_FILES = 163_000
_FOLDER_FILES = 612
_NAMED_FILES = 166


def _cte(plan: dict, name: str) -> dict:
    node = plan.get("Plan", plan)
    if node.get("Subplan Name") == f"CTE {name}":
        return node
    for child in node.get("Plans") or ():
        found = _cte(child, name)
        if found:
            return found
    return {}


def _seed(connection) -> None:
    library_id = connection.execute(
        "select id from library.libraries where name = 'Local Library' and library_kind = 'local'"
    ).fetchone()["id"]
    artist_ids = [
        connection.execute(
            """insert into library.local_artists (library_id, artist_key, name, sort_name)
               values (%s, %s, %s, %s) returning id""",
            (library_id, name.lower(), name, name),
        ).fetchone()["id"]
        for name in (NAMED_ARTIST, "Calibration Artist")
    ]
    # Each inserted track and file fires row triggers that journal it for projections this search never reads, most
    # of this test's time. Both tables have AFTER triggers only, so their rows are the same without them.
    for table in ("local_tracks", "local_track_files"):
        connection.execute(f"alter table library.{table} disable trigger user")
    # Fifteen tracks an album, as on the owner's library (163k files, 14,782 albums).
    connection.execute(
        """insert into library.local_albums (library_id, artist_id, album_key, title)
           select %(library_id)s, case when album <= %(folder)s / 15 then %(neal)s else %(other)s end,
                  format('calibration-album-%%s', album), format('Album %%s', album)
           from generate_series(0, %(files)s / 15) as album""",
        {"library_id": library_id, "folder": _FOLDER_FILES, "neal": artist_ids[0], "other": artist_ids[1],
         "files": _LIBRARY_FILES},
    )
    connection.execute(
        """insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, track_number)
           select %(library_id)s, albums.id, albums.artist_id,
                  format('calibration-track-%%s', n), format('Song %%s', n), n %% 15 + 1
           from generate_series(1, %(files)s) as n
           join library.local_albums as albums
             on albums.library_id = %(library_id)s and albums.album_key = format('calibration-album-%%s', n / 15)""",
        {"library_id": library_id, "files": _LIBRARY_FILES},
    )
    # Every file of the Neal Morse folders has his name in its path; only some have it in their own name.
    connection.execute(
        r"""insert into library.local_track_files (track_id, private_path)
            select tracks.id,
                   case
                     when n <= %(named)s then format('C:\Music\Neal Morse\Album %%s\%%s Neal Morse - Song %%s.flac', n / 15, n %% 15 + 1, n)
                     when n <= %(folder)s then format('C:\Music\Neal Morse\Album %%s\%%s Song %%s.flac', n / 15, n %% 15 + 1, n)
                     else format('C:\Music\Calibration Artist %%s\Album %%s\%%s Song %%s.flac', n / 150, n / 15, n %% 15 + 1, n)
                   end
            from library.local_tracks as tracks
            cross join lateral (select substring(tracks.track_key from '[0-9]+$')::int as n) as numbered
            where tracks.library_id = %(library_id)s and tracks.track_key like 'calibration-track-%%'""",
        {"library_id": library_id, "named": _NAMED_FILES, "folder": _FOLDER_FILES},
    )
    for table in ("local_tracks", "local_track_files"):
        connection.execute(f"alter table library.{table} enable trigger user")
    connection.execute("analyze library.local_albums")
    connection.execute("analyze library.local_tracks")
    connection.execute("analyze library.local_track_files")


def test_live_a_file_name_match_reads_only_matching_names_at_library_scale(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    from music_app.services import library_browse_postgres as browse

    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    try:
        with isolatedPostgres._connect(setup_url) as connection:
            _seed(connection)

        repository = browse.PostgresLibraryBrowseRepository(
            {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}, connect=isolatedPostgres._connect,
        )
        executed = []

        class Recording:
            def __init__(self, connection):
                self._connection = connection

            def execute(self, sql, params=None):
                executed.append((sql, params))
                return self._connection.execute(sql, params)

            def __getattr__(self, name):
                return getattr(self._connection, name)

        with isolatedPostgres._connect(runtime_url) as connection:
            rows = repository._load_search_rows(
                NAMED_ARTIST.lower(), browse._root_sidebar_view_state({}), connection=Recording(connection),
            )
            assert len(executed) == 1, "a search reads its rows in one statement"
            sql, params = executed[0]
            plan = connection.execute("explain (analyze, buffers, format json) " + sql, params).fetchone()["QUERY PLAN"][0]

        assert rows is not None
        file_name_matches = _cte(plan, "file_name_matches")
        assert file_name_matches, json.dumps(plan)[:2000]
        assert file_name_matches["Actual Loops"] == 1, "the search did not run its file-name match"
        assert file_name_matches["Actual Rows"] == _NAMED_FILES
        rows_read = _rows_read(file_name_matches, "local_track_files")
        print(f"file-name match: {file_name_matches['Actual Rows']} rows, {rows_read} rows read")
        # Not the 612 files of the matching folders, and not growing with the library's 163k files.
        assert rows_read <= _NAMED_FILES + 64, f"{rows_read} rows read:\n" + "\n".join(map(str, _nodes(file_name_matches)))
    finally:
        isolatedPostgres.reset_application_tables(setup_url)
