"""Every column that names a song by its path, or a row by its song, is either carried by a move or explained here.

A new table that stores something of the user's under a song's path is left behind when the song moves unless
moved_track_files.SONG_PATH_COLUMNS holds it. This test reads the migrated database, so such a table fails it.
"""
import re

from music_app.services.moved_track_files import SONG_PATH_COLUMNS, USER_ROWS_BY_TRACK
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
    "library.ignored_repair_intents.repair_keys": "applied before a song's rows move",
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
    # MusicBrainz and the app's own file steps.
    "library.local_album_musicbrainz_move_targets.parent_path": "proposed again for the new folder",
    "library.musicbrainz_tag_write_fields.path": "one write's record, found again by the song",
    "library.track_file_handoffs.*": "one step's hand-over", "library.replaced_files.*": "the log of replaced files",
    "library.musicbrainz_written_cue_sheets.*": "the sheets the app wrote, by their own paths",
    "library.musicbrainz_cue_sheet_writes.*": "one write's record",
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


# Rows that go with a song's record or its file's, and are not the user's.
NOT_THE_USERS = {
    "library.local_track_files": "the record", "library.cue_track_segments": "read from the sheet",
    "library.local_track_waveform_peaks": "derived", "library.local_track_file_text_corrections": "derived from tags",
    "library.prevented_file_aliases": "found again", "library.local_track_decoded_lengths": "derived",
    "library.local_track_latin_titles": "derived", "library.local_track_file_levels": "derived",
    "library.local_track_file_moves": "the log of moves", "library.track_file_handoffs": "one step's hand-over",
    "library.track_sounds": "derived", "library.sound_lookups": "asked again",
    "library.local_track_musicbrainz_matches": "asked again; an answer to its corrections counts as the user's",
    "library.local_album_musicbrainz_correction_rows": "proposed again; the answers hang on the album",
    "library.local_album_musicbrainz_move_targets": "proposed again",
    "library.musicbrainz_write_tries": "a work list", "ops.metadata_enrichment_jobs": "a work list",
    "library.local_album_song_returns": "a link the save wrote: it stays on the record that moves, which keeps its id",
}


def test_live_every_table_naming_a_songs_record_counts_as_the_users_data_or_is_explained(
    watcher_repair_inventory,  # noqa: F811
):
    """An empty record gives way and is removed with the rows that hang on it, so none of them may be the user's."""
    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        tables = {row["name"] for row in connection.execute(
            """select distinct referrer.relnamespace::regnamespace || '.' || referrer.relname as name
               from pg_constraint keys join pg_class referrer on referrer.oid = keys.conrelid
               where keys.contype = 'f' and keys.confrelid
                 in ('library.local_tracks'::regclass, 'library.local_track_files'::regclass)""").fetchall()}
    counted = {*SONG_PATH_COLUMNS, *USER_ROWS_BY_TRACK, "library.local_track_file_text_correction_writes"}
    assert sorted(tables - counted - NOT_THE_USERS.keys()) == [], (
        "These tables name a song's record. If the user's data is in one, add it to USER_ROWS_BY_TRACK; if not, say "
        "why in NOT_THE_USERS.")
    assert sorted(USER_ROWS_BY_TRACK.keys() - tables) == []
