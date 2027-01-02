"""The check for an ordered cover selection before a loose song's edit reads the albums that hold one, not the library
(migration 0959, real Postgres)."""
from __future__ import annotations

import pytest

from music_app.services.scan_cache_persistence import (
    OrderedCoverSelectionConflict,
    assert_ordered_cover_edit_updates_allowed,
)
from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_always_save_postgres import (  # noqa: F401 (live fixtures)
    STATISTICS_PARAMETERS,
    _rows,
    _seed_albums,
    _set_statistics,
    library,
    no_autovacuum,
)
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

SIZE_GROWTH_ROWS = 25
# A connection makes five plans of its own for a prepared statement before it may keep one, and prepares it after five
# uses: the last of these runs on whichever plan stays.
RUNS = 14
_ALBUM_ROWS = """select coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as n
    from pg_stat_xact_user_tables where relid = 'library.local_albums'::regclass"""


def _album_rows_per_run(connection, updates):
    """The album rows each of RUNS checks reads, on one connection."""
    read = []
    for _run in range(RUNS):
        before = connection.execute(_ALBUM_ROWS).fetchone()["n"]
        assert_ordered_cover_edit_updates_allowed(connection, updates)
        read.append(connection.execute(_ALBUM_ROWS).fetchone()["n"] - before)
    return read


def _select_covers(fixture, *titles):
    changed = _rows(fixture, """update library.local_albums
        set metadata = metadata || jsonb_build_object('selected_covers', '[]'::jsonb, 'selected_covers_revision', 1)
        where title = any(%s) returning id""", (list(titles),))
    assert len(changed) == len(titles)


@STATISTICS_PARAMETERS
def test_live_the_cover_check_reads_the_same_at_three_library_sizes(no_autovacuum, library, analysed, capsys):
    """1, 2,001 and 6,001 albums, two of them with selected covers from 2,001 on: one connection that is there from the
    start and keeps its plan, and a new one at each size."""
    updates = {library.tracks[0]["path"]: {"artist": "Wick Guest"}}
    if not analysed:
        _set_statistics(library, analysed=False)
    kept, fresh = [], []
    with isolatedPostgres._connect(library.setup_url) as staying:
        for size, tag in ((0, "none"), (2000, "bulk"), (4000, "more")):
            if size:
                _seed_albums(library, size, tag=tag, analyse=analysed)
            if tag == "bulk":
                _select_covers(library, "bulk album 1", "bulk album 2")
                if analysed:
                    _set_statistics(library, analysed=True)
            with staying.transaction():
                kept.append(max(_album_rows_per_run(staying, updates)))
            staying.commit()
            with isolatedPostgres._connect(library.setup_url) as connection:
                fresh.append(max(_album_rows_per_run(connection, updates)))
    with capsys.disabled():
        print(f"\nCC analysed={analysed} album rows at 1, 2,001 and 6,001 albums: kept {kept}, new {fresh}")
    for read in (kept, fresh):
        assert max(read) - read[0] <= SIZE_GROWTH_ROWS, f"The check's rows read grew with the library: {read}."


@pytest.mark.parametrize("indexed", [True, False], ids=["indexed", "unindexed"])
def test_live_the_cover_check_refuses_the_same_edits_with_and_without_its_index(library, indexed):
    """A song may not leave an album with selected covers, nor join one; every other edit passes. A blank album name
        joins only the album of the files beside it, which has none here."""
    path = library.tracks[0]["path"]
    _seed_albums(library, 300, analyse=False)
    _select_covers(library, "bulk album 1", "bulk album 2")
    if not indexed:
        _rows(library, "drop index library.local_albums_ordered_covers_idx")
    try:
        def refused(updates):
            with isolatedPostgres._connect(library.setup_url) as connection:
                try:
                    assert_ordered_cover_edit_updates_allowed(connection, updates)
                except OrderedCoverSelectionConflict:
                    return True
            return False

        [inside] = _rows(library, """select files.private_path from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id
            join library.local_albums albums on albums.id = tracks.album_id where albums.title = 'bulk album 2'""")
        assert [refused(updates) for updates in (
            {path: {"album": "bulk album 1"}}, {inside["private_path"]: {"album": ""}},
            {inside["private_path"]: {"artist": "Wick Guest"}},
            {path: {"album": ""}}, {path: {"album": "bulk album 3"}}, {path: {"artist": "Wick Guest"}},
            {inside["private_path"]: {"title": "Another Title"}},
        )] == [True, True, True, False, False, False, False]
    finally:
        if not indexed:
            _rows(library, """create index local_albums_ordered_covers_idx on library.local_albums (library_id)
                where coalesce((jsonb_typeof(metadata) = 'object' and metadata ? 'selected_covers'), false)""")
