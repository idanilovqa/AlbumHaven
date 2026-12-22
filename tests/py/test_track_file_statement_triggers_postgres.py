from __future__ import annotations

import os
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from tests.e2e.support import isolatedPostgres

# 0321 (FTC-GALLERY-SOURCES-004): the four local_track_files UPDATE triggers run once per statement. Their marks
# must be exactly the per-row triggers' marks (0086, 0108, 0116, 0295) for the same updates.

PER_ROW_TRIGGERS = """
drop trigger local_files_relation_dirty_update on library.local_track_files;
drop trigger local_files_relation_dirty on library.local_track_files;
create trigger local_files_relation_dirty after insert or update or delete on library.local_track_files
  for each row execute function library.capture_relation_album_changes();
drop trigger gallery_source_update on library.local_track_files;
create trigger gallery_source_update after update on library.local_track_files
  referencing old table as gallery_old_rows new table as gallery_new_rows
  for each statement execute function library.invalidate_gallery_projection_statement();
drop trigger local_track_files_sync_text_corrections_update on library.local_track_files;
drop trigger local_track_files_sync_text_corrections on library.local_track_files;
create trigger local_track_files_sync_text_corrections after insert or update of metadata on library.local_track_files
  for each row execute function library.sync_local_track_file_text_corrections();
drop trigger local_track_files_loose_track_updated on library.local_track_files;
create trigger local_track_files_loose_track_updated after update on library.local_track_files
  for each row execute function library.capture_loose_track_file_changes();
"""

MARKS = {
    "relation": """select library_id, album_id, array(select unnest(album_keys) order by 1) as keys,
        first_inventory_revision, first_gallery_generation
        from library.local_relation_dirty_albums where library_id=%(library_id)s order by 2""",
    "problematic": """select album_id from library.problematic_index_dirty_albums
        where library_id=%(library_id)s order by 1""",
    "loose": "select track_id from library.non_album_track_marks where library_id=%(library_id)s order by 1",
    "gallery": "select generation from library.gallery_projection_state where library_id=%(library_id)s",
    "corrections": """select corrections.track_file_id, corrections.text_corrections
        from library.local_track_file_text_corrections corrections
        join library.local_track_files files on files.id=corrections.track_file_id
        where files.private_path like %(prefix)s order by 1""",
}


@pytest.fixture
def track_file_library():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    token = "statement-marks-" + uuid4().hex
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("""select libraries.id from app.bootstrap_owners owners
            join library.libraries libraries on libraries.owner_account_id=owners.account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'""").fetchone()["id"]
        root_id = connection.execute("""insert into library.library_roots
            (library_id,root_path,root_kind,is_active) values(%s,%s,'main_library',true) returning id""",
            (library_id, "/" + token)).fetchone()["id"]
        artist_id = connection.execute("""insert into library.local_artists (library_id,artist_key,name)
            values(%s,%s,%s) returning id""", (library_id, token, token)).fetchone()["id"]
        for album_index in range(4):
            album_id = connection.execute("""insert into library.local_albums
                (library_id,artist_id,album_key,title,metadata) values(%s,%s,%s,%s,'{}') returning id""",
                (library_id, artist_id, f"{token}::{album_index}", f"Album {album_index}")).fetchone()["id"]
            for track_index in range(3):
                track_id = connection.execute("""insert into library.local_tracks
                    (library_id,album_id,artist_id,track_key,title,metadata) values(%s,%s,%s,%s,'Track',%s)
                    returning id""", (library_id, album_id, artist_id, f"{token}::{album_index}::{track_index}",
                                      Jsonb({"album": f"Album {album_index}"}))).fetchone()["id"]
                connection.execute("""insert into library.local_track_files
                    (track_id,library_root_id,private_path,metadata) values(%s,%s,%s,%s)""",
                    (track_id, root_id, f"/{token}/{album_index}/{track_index}.flac", Jsonb({"scan_cache": {
                        "stale": False, "file_entry": {"album": f"Album {album_index}", "title": "Track"}}})))
        # A file with no album: the journal's album zero.
        loose_track = connection.execute("""insert into library.local_tracks
            (library_id,artist_id,track_key,title) values(%s,%s,%s,'Loose') returning id""",
            (library_id, artist_id, f"{token}::loose")).fetchone()["id"]
        connection.execute("""insert into library.local_track_files (track_id,library_root_id,private_path,metadata)
            values(%s,%s,%s,%s)""", (loose_track, root_id, f"/{token}/loose.flac",
                                     Jsonb({"scan_cache": {"stale": False, "file_entry": {"title": "Loose"}}})))
        connection.execute("delete from library.local_relation_dirty_albums where library_id=%s", (library_id,))
        connection.execute("delete from library.problematic_index_dirty_albums where library_id=%s", (library_id,))
        connection.execute("delete from library.non_album_track_marks where library_id=%s", (library_id,))
    try:
        yield setup_url, {"library_id": library_id, "prefix": f"/{token}/%"}
    finally:
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("""delete from library.local_track_files where private_path like %s""", (f"/{token}/%",))
            connection.execute("delete from library.local_tracks where track_key like %s", (f"{token}::%",))
            connection.execute("delete from library.local_albums where album_key like %s", (f"{token}::%",))
            connection.execute("delete from library.local_artists where artist_key=%s", (token,))
            connection.execute("delete from library.library_roots where id=%s", (root_id,))


def _marks_after_updates(setup_url, params, *, per_row):
    connection = isolatedPostgres._connect(setup_url)
    try:
        with connection.transaction(force_rollback=True):
            if per_row:
                connection.execute(PER_ROW_TRIGGERS)
            # A removed root's files marked missing (one statement), corrections written and cleared, a title edit.
            connection.execute("""update library.local_track_files
                set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true') where private_path like %(prefix)s
                  and private_path not like '%%/3/%%'""", params)
            connection.execute("""update library.local_track_files
                set metadata = jsonb_set(metadata, '{scan_cache,file_entry,text_corrections}', '{"title": "Track"}')
                where private_path like %(prefix)s and private_path like '%%/0.flac'""", params)
            connection.execute("""update library.local_track_files
                set metadata = metadata #- '{scan_cache,file_entry,text_corrections}'
                where private_path like %(prefix)s and private_path like '%%/1/0.flac'""", params)
            connection.execute("""update library.local_track_files
                set metadata = jsonb_set(metadata, '{scan_cache,file_entry,album}', '""')
                where private_path like %(prefix)s and private_path like '%%/3/%%'""", params)
            # An update that changes nothing marks nothing.
            connection.execute("""update library.local_track_files set metadata = metadata
                where private_path like %(prefix)s""", params)
            return {name: [dict(row) for row in connection.execute(sql, params).fetchall()]
                    for name, sql in MARKS.items()}
    finally:
        connection.close()


def test_statement_triggers_write_the_per_row_marks(track_file_library):
    setup_url, params = track_file_library

    statement_marks = _marks_after_updates(setup_url, params, per_row=False)
    per_row_marks = _marks_after_updates(setup_url, params, per_row=True)

    assert statement_marks == per_row_marks
    # Every album the removal touched is journaled once, album zero for the file with no album included.
    assert len(statement_marks["relation"]) == 5
    assert {row["album_id"] for row in statement_marks["relation"]} >= {0}
    assert len(statement_marks["corrections"]) == 3
    assert statement_marks["loose"]  # the emptied album tag made album 3's tracks loose
