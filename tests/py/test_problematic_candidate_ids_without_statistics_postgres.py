"""The Problematic Files index backfill's first read on a freshly written library, before any statistics.

The backfill asks for every album the complete list evaluates, once, over the whole library. A first import or a
deploy runs it before autovacuum has analyzed the new rows. Its plan then rests on default estimates, so its shape
must make the work grow with the library whatever the planner believes: counted here as the rows every plan node
produced over all its loops (EXPLAIN ANALYZE), at two sizes, with statistics proven absent.
"""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_ignored_repair_intents_bounded_postgres import _entry
from tests.py.unanalyzed_plans import assert_linear, measured_read, statistics_rows, unanalyzed_library  # noqa: F401

_SIZES = (400, 1600)


def _library(music_dir, units):
    """``units`` groups of ten files: a third albums, a third the same albums again in another folder (duplicates),
    a third loose files without an artist (a membership problem each)."""
    entries = []
    for unit in range(units // 3):
        for number in range(1, 11):
            for folder in (f"Other {unit:05d}/Album {unit:05d}", f"Copies/Other {unit:05d}/Album {unit:05d}"):
                album = _entry(music_dir, f"{folder}/{number:02d}.flac", f"Album {unit:05d}", number=number,
                               year=2000 + unit % 20, write=False)
                album.update(artist=f"Other {unit:05d}", album_artist=f"Other {unit:05d}")
                entries.append(album)
            loose = _entry(music_dir, f"Strays {unit:05d}/{number:02d}.flac", "Repair Album", number=number,
                           write=False)
            loose.update(artist="", album_artist="")
            entries.append(loose)
    return {entry["path"]: entry for entry in entries}


def _seed(seed, units):
    def labelled(connection):
        # Every loose file carries its membership problem, as a scan's rejected paths do.
        connection.execute("""
            update library.local_track_files
            set metadata = jsonb_set(metadata, '{scan_cache,file_entry,local_album_membership_problem}',
                                     '"Missing artist"')
            where private_path like '%Strays %'
        """)

    seed(lambda music_dir: _library(music_dir, units), labelled)


def _candidate_read(runtime_url):
    from music_app.services.library_browse_postgres import _problematic_files_sql
    from music_app.services.utils import MOJIBAKE_CANDIDATE_PATTERN, MOJIBAKE_ENCODING_CANDIDATE_CHARS

    sql = _problematic_files_sql(candidate_summary=True, candidate_ids_only=True, path_columns=True)
    params = {"mojibake_candidate_pattern": MOJIBAKE_CANDIDATE_PATTERN,
              "encoding_candidate_chars": MOJIBAKE_ENCODING_CANDIDATE_CHARS}
    # The backfill's own session settings (problematic_index._backfill).
    return measured_read(runtime_url, sql, params, ("set work_mem = '16MB'", "set jit = off"))


def _shape(runtime_url):
    with isolatedPostgres._connect(runtime_url) as connection:
        return connection.execute("""
            select count(*) filter (where nullif(metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '')
                                    is not null) as membership_problems,
                   count(*) as files
            from library.local_track_files where scan_cache_stale is false
        """).fetchone()


def test_live_backfill_candidate_read_grows_with_the_library_without_statistics(unanalyzed_library):
    seed, setup_url, runtime_url = unanalyzed_library
    measured = {}
    for units in _SIZES:
        _seed(seed, units)
        assert statistics_rows(setup_url) == 0, "the seeded tables must have no planner statistics"
        shape = _shape(runtime_url)
        # Both join kinds would show: many membership problems, and every album twice.
        assert shape["membership_problems"] >= shape["files"] // 4, shape
        measured[units], ids = _candidate_read(runtime_url)
        assert statistics_rows(setup_url) == 0, "nothing analyzed the tables while the plan ran"
        assert ids, "the library has problems to list"

    assert_linear(measured)


def _album_ids_by_unit(setup_url, units):
    """The album ids of each seeded unit's two directories, read by path."""
    with isolatedPostgres._connect(setup_url) as connection:
        return {unit: {row["album_id"] for row in connection.execute("""
            select distinct tracks.album_id
            from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id
            where replace(files.private_path, chr(92), '/') like %s and files.scan_cache_stale is false
        """, (f"%/Other {unit:05d}/Album {unit:05d}/%",)).fetchall()} for unit in units}


_REFERENCE_DUPLICATES = """
    select distinct candidate.album_id
    from active_problem_rows candidate
    join (
      select file_year, file_album_identity
      from (select distinct file_year, file_album_identity, source_directory
            from active_problem_rows where file_album_identity is not null) identity_directories
      group by file_year, file_album_identity
      having count(*) > 1
    ) identity_candidates
      on identity_candidates.file_year = candidate.file_year
     and identity_candidates.file_album_identity = candidate.file_album_identity
    union
    select candidate.album_id
    from active_problem_rows candidate
    where current_setting('server_version_num')::integer < 180000
      and candidate.file_year in (select file_year from active_problem_rows
                                  where octet_length(file_album) <> length(file_album))
"""


def test_live_duplicate_candidates_are_the_albums_that_share_an_identity_across_directories(unanalyzed_library):
    """The window passes name exactly the albums the join of rows to their grouped identities named: an identity
    in two directories, a missing year or album, one directory holding an album twice, loose files, and (before
    PostgreSQL 18) a year with a non-ASCII album title."""
    from music_app.services.library_browse_postgres import _problematic_files_sql
    from music_app.services.utils import MOJIBAKE_CANDIDATE_PATTERN, MOJIBAKE_ENCODING_CANDIDATE_CHARS

    seed, setup_url, runtime_url = unanalyzed_library
    _seed(seed, 30)
    with isolatedPostgres._connect(setup_url) as connection:
        # Shapes the seed lacks, written where the generated columns read them (the stored scan entry): no year,
        # no album, a non-ASCII title.
        connection.execute("""
            update library.local_track_files set metadata = metadata #- '{scan_cache,file_entry,year}'
            where replace(private_path, chr(92), '/') like '%/Album 00001/%'
               or replace(private_path, chr(92), '/') like '%/Copies/Other 00002/%'
        """)
        connection.execute("update library.local_track_files set metadata = metadata #- '{scan_cache,file_entry,album}'"
                           " where replace(private_path, chr(92), '/') like '%/Other 00003/Album 00003/%'")
        connection.execute("update library.local_track_files set metadata = jsonb_set(metadata,"
                           " '{scan_cache,file_entry,album}', '\"Альбом 4\"')"
                           " where replace(private_path, chr(92), '/') like '%/Copies/Other 00004/%'")
        connection.commit()
        shapes = connection.execute("""
            select
              count(*) filter (where scan_file_year is null) as no_year,
              count(*) filter (where scan_file_album is null) as no_album,
              count(*) filter (where octet_length(scan_file_album) <> length(scan_file_album)) as non_ascii,
              (select count(*) from (
                 select 1 from library.local_track_files where scan_cache_stale is false
                 group by scan_file_year, scan_file_album_identity, scan_source_directory having count(*) > 1
               ) twice) as album_twice_in_a_directory,
              current_setting('server_version_num')::integer as server_version
            from library.local_track_files where scan_cache_stale is false
        """).fetchone()
    # Every shape the comparison is about is really in the library.
    assert shapes["no_year"] >= 20 and shapes["no_album"] >= 10 and shapes["non_ascii"] >= 10, shapes
    assert shapes["album_twice_in_a_directory"] >= 10, shapes
    sql = _problematic_files_sql(candidate_summary=True, candidate_ids_only=True, path_columns=True)
    ctes = sql[:sql.rindex("select candidate_album_ids.album_id")]
    params = {"mojibake_candidate_pattern": MOJIBAKE_CANDIDATE_PATTERN,
              "encoding_candidate_chars": MOJIBAKE_ENCODING_CANDIDATE_CHARS}
    with isolatedPostgres._connect(runtime_url) as connection:
        current = {row["album_id"] for row in connection.execute(
            ctes + "select album_id from duplicate_album_ids", params).fetchall()}
        reference = {row["album_id"] for row in connection.execute(
            ctes + "select album_id from (" + _REFERENCE_DUPLICATES + ") reference", params).fetchall()}

    assert current == reference
    # seed(30) is units 0-9, each album in two directories. Unit 1 has no year in either, unit 2 none in its copy
    # (one directory left), unit 3 no album in either: none is a candidate. Unit 4's copy is a different album
    # name ('Альбом 4'), so it is one only through the pre-18 superset of its year.
    by_unit = _album_ids_by_unit(setup_url, range(10))
    assert all(by_unit.values()), by_unit
    candidate_units = [0, 5, 6, 7, 8, 9] + ([4] if shapes["server_version"] < 180000 else [])
    assert current - {None} == set().union(*(by_unit[unit] for unit in candidate_units)), by_unit
    if shapes["server_version"] < 180000:
        with isolatedPostgres._connect(runtime_url) as connection:
            superset = connection.execute(ctes + """
                select count(*) as n from active_problem_rows candidate
                where candidate.file_year in (select file_year from active_problem_rows
                                              where octet_length(file_album) <> length(file_album))
            """, params).fetchone()["n"]
        assert superset > 0, "the pre-18 superset names the non-ASCII title's year"
