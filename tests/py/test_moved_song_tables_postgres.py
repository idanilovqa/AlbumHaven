"""Every column that names a song by its path, or a row by its song, is either carried by a move or explained here.

A new table that stores something of the user's under a song's path is left behind when the song moves unless
moved_track_files.SONG_PATH_COLUMNS holds it. This test reads the migrated database, so such a table fails it.
"""
import re

from music_app.services.moved_track_files import SONG_PATH_COLUMNS
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

_NAMES_A_PATH = re.compile(r"path|track_key|target_key|repair_key|track_ref|source_identity")

# Not carried, and why.
EXPLAINED = {
    # The song's own records: the move itself changes them.
    "library.local_tracks.track_key": "the record", "library.local_track_files.private_path": "the record",
    "library.local_track_files.relative_path": "the publication writes it",
    "library.local_track_files.scan_path_key_present": "derived from the row",
    "library.local_track_file_moves.*": "the log of moves",
    # Pictures: the user's choice moves with its folder; the rest is found again in the folder.
    "library.local_albums.cover_path": "moved with the choice", "library.ordered_cover_sources.*": "kept by a trigger",
    "library.ordered_cover_source_waits.*": "kept by a trigger", "library.local_cover_provenance.path": "found again",
    "library.local_album_additional_artworks.cover_path": "found again", "library.cover_references.*": "one per path",
    "library.local_cover_inventories.*": "found again", "library.local_cover_inventory_contexts.*": "found again",
    "library.local_cover_signature_backfill.*": "a cursor", "library.cover_file_save_claims.*": "one save's claim",
    "ops.cover_lookup_tasks.selected_cover_private_path": "one search's result",
    # References and derived rows are made again for the new path.
    "library.track_references.*": "one opaque name per path", "library.mp3_stream_maps.*": "derived from the file",
    "library.prevented_file_aliases.*": "found again", "library.problematic_dirty_cue_sources.*": "a work list",
    # CUE songs are found by what the sheet says, not by a path.
    "library.cue_media_sources.*": "read again with the sheet", "library.cue_programs.*": "read again with the sheet",
    # Folders and roots, not songs.
    "library.library_roots.root_path": "a root", "library.library_root_overlaps.*": "roots",
    "library.library_root_provenance.source_path": "a root",
    # The app's own files, and where the user's recording is kept.
    "app.saved_loops.loop_private_path": "the loop's own file", "app.generated_preview_inventory.*": "the app's own files",
    "app.generated_preview_relocation_items.*": "the app's own files",
    "ops.migration_runs.report_path": "a report", "ops.migration_source_summaries.source_path": "a report",
}


def test_live_every_column_naming_a_songs_path_moves_with_the_song_or_is_explained(watcher_repair_inventory):  # noqa: F811
    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        columns = {(f"{row['table_schema']}.{row['table_name']}", row["column_name"]) for row in connection.execute(
            """select c.table_schema, c.table_name, c.column_name from information_schema.columns c
               join information_schema.tables t using (table_schema, table_name)
               where c.table_schema in ('app', 'integration', 'library', 'ops') and t.table_type = 'BASE TABLE'""",
        ).fetchall()}
    carried = set(SONG_PATH_COLUMNS.items())
    assert carried <= columns
    unexplained = sorted(
        f"{table}.{column}" for table, column in columns - carried
        if _NAMES_A_PATH.search(column) and f"{table}.{column}" not in EXPLAINED and f"{table}.*" not in EXPLAINED
    )
    assert unexplained == [], (
        "These columns name a path. If the user's data hangs on it, add the column to SONG_PATH_COLUMNS and its "
        "statement to _CARRY_SQL; if not, say why in EXPLAINED.")
