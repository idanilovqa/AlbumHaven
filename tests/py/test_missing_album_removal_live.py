"""Real-Postgres proof: a folder deleted outside the app becomes "Files missing", and "Remove from library"
then leaves nothing of the album behind."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

import pytest
from psycopg import sql

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401
    _finish_live_reconciliation,
    watcher_repair_inventory,
)

_RELEASE_GROUP = "3c1f0a52-0000-4000-8000-0000000004a1"
_RELEASE = "3c1f0a52-0000-4000-8000-0000000004a2"


def _album(fixture, folder, title):
    entries = []
    for number in (1, 2):
        entry = fixture.entry(f"Owner/{folder}/0{number}.flac", album=title)
        entry.update(track_number=number, title=f"{title} Song {number}")
        entries.append(entry)
    return entries


def _album_row(fixture, title):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute(
            "select id, album_key, library_id from library.local_albums where title = %s", (title,),
        ).fetchone()


def _file_states(fixture, album_id):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return sorted(
            (row["stale"], row["reason"]) for row in connection.execute("""
                select files.scan_cache_stale as stale, files.metadata #>> '{scan_cache,missing_reason}' as reason
                from library.local_tracks tracks join library.local_track_files files on files.track_id = tracks.id
                where tracks.album_id = %s""", (album_id,)).fetchall()
        )


def _record_musicbrainz_state(fixture, album):
    """An exact release decision, an unlink and a suggestion, as the matcher and the user leave them."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)
                              values (%s, 'Signal Fires', now()) on conflict do nothing""", (_RELEASE_GROUP,))
        connection.execute("""insert into integration.musicbrainz_releases (mbid, title, refreshed_at)
                              values (%s, 'Signal Fires', now()) on conflict do nothing""", (_RELEASE,))
        params = {"library_id": album["library_id"], "album_key": album["album_key"],
                  "group": _RELEASE_GROUP, "release": _RELEASE}
        connection.execute("""insert into library.local_album_musicbrainz_releases
                              (library_id, album_key, state, release_group_mbid, release_mbid, matcher_version, observed_at)
                              values (%(library_id)s, %(album_key)s, 'release', %(group)s, %(release)s, 1, now())""", params)
        connection.execute("""insert into library.local_album_release_unlinks (library_id, album_key, unlinked_at)
                              values (%(library_id)s, %(album_key)s, now())""", params)
        connection.execute("""insert into library.local_album_release_suggestions
                              (library_id, album_key, release_group_mbid, release_mbid, observed_at)
                              values (%(library_id)s, %(album_key)s, %(group)s, %(release)s, now())""", params)


def _rows_naming(fixture, album):
    """Every row in the app's schemas whose album_key names the album or whose album_id is its id."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        columns = connection.execute("""
            select table_schema, table_name, column_name from information_schema.columns
            where table_schema in ('library', 'app', 'ops', 'integration')
              and ((column_name = 'album_key' and data_type = 'text')
                   or (column_name = 'album_id' and data_type = 'bigint'))
              and (table_schema, table_name) in (
                select table_schema, table_name from information_schema.tables where table_type = 'BASE TABLE')
            order by 1, 2, 3""").fetchall()
        found = {}
        for column in columns:
            value = album["album_key"] if column["column_name"] == "album_key" else album["id"]
            count = connection.execute(
                sql.SQL("select count(*) as n from {}.{} where {} = %s").format(
                    sql.Identifier(column["table_schema"]), sql.Identifier(column["table_name"]),
                    sql.Identifier(column["column_name"])),
                (value,),
            ).fetchone()["n"]
            if count:
                found[f"{column['table_schema']}.{column['table_name']}.{column['column_name']}"] = count
        return found


def _problematic_item(fixture, album_id):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        row = connection.execute(
            "select item ->> 'inventory_status' as status from library.problematic_index_items where album_id = %s",
            (album_id,),
        ).fetchone()
    return row and row["status"]


def _run_background_passes(config):
    """The passes that evaluate the albums marked by the removal: Problematic Files, the Series tree, the
    MusicBrainz data corrections and the album lineups."""
    from music_app.services import problematic_index, series_tree_projection
    from music_app.services.album_lineup_postgres import AlbumMemberPresence
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    problematic_index._maintain(PostgresLibraryBrowseRepository(dict(config)))
    series_tree_projection.maintain(config)
    MusicBrainzCorrectionsPostgresRepository(config, connect=isolatedPostgres._connect).refresh()
    lineups = AlbumMemberPresence(config, connect=isolatedPostgres._connect)
    for _step in range(20):
        if not lineups.process_next(worker_id="lane")["processed"]:
            break


def _watcher_deletes_folder(fixture, folder, _kept):
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={}, deleted_subtrees=(str(folder),),
    )


def _folder_check_finds_folder_gone(fixture, _folder, _kept):
    """A lost or wrapped change journal: the background folder check walks the root, then its stored folders."""
    from music_app.services.library_folder_check import LibraryFolderCheck
    from music_app.services.library_folder_check_postgres import LibraryFolderCheckRepository

    def reconcile(root_id, *, paths, deleted_paths, deleted_subtrees):
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id=root_id, active_file_entries={}, deleted_paths=tuple(map(str, deleted_paths)),
            deleted_subtrees=tuple(map(str, deleted_subtrees)),
        )

    check = LibraryFolderCheck(
        repository=LibraryFolderCheckRepository(fixture.config, connect=isolatedPostgres._connect),
        roots_provider=lambda: fixture.roots, reconcile=reconcile, supported_extensions={".flac"},
        progress={}, logger=logging.getLogger(__name__),
    )
    assert check.request(frozenset({"repair-main"}))
    for _batch in range(50):
        if not check.run_batch():
            break


def _full_scan(fixture, _folder, kept):
    fixture.seed(*kept)


def _forget_scan_source(fixture, album):
    """A file row written before the scan cache recorded its source (as rows imported long ago were)."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""
            update library.local_track_files files set metadata = files.metadata #- '{scan_cache,source}'
            from library.local_tracks tracks where tracks.id = files.track_id and tracks.album_id = %s""",
            (album["id"],))


def test_live_keep_takes_a_missing_album_off_the_list_until_its_files_change(watcher_repair_inventory):
    from music_app.services.missing_album_removal_postgres import PostgresMissingAlbumRemovalService

    fixture = watcher_repair_inventory
    deleted, kept = _album(fixture, "Signal Fires", "Signal Fires"), _album(fixture, "Harbour Lights", "Harbour Lights")
    fixture.seed(*deleted, *kept)
    album = _album_row(fixture, "Signal Fires")
    folder = Path(deleted[0]["path"]).parent
    backup = folder.with_name("backup-signal-fires")
    shutil.copytree(folder, backup)

    def settled():
        _finish_live_reconciliation(fixture.config)
        _run_background_passes(fixture.config)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            row = connection.execute("select item -> 'problem_reasons' as reasons from library.problematic_index_items"
                                     " where album_id = %s", (album["id"],)).fetchone()
        return row and row["reasons"]

    def lose_files():
        shutil.rmtree(folder)
        _full_scan(fixture, folder, kept)

    def reason(value):
        """The reason a scan finds for the missing files; the row's change marks the album for the index."""
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute("""update library.local_track_files files
                set metadata = jsonb_set(files.metadata, '{scan_cache,missing_reason}', to_jsonb(%s::text))
                from library.local_tracks tracks where tracks.id = files.track_id and tracks.album_id = %s""",
                (value, album["id"]))

    lose_files()
    # What MusicBrainz said of the album before its files went.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""insert into library.musicbrainz_contribution_flags
            (library_id, target_kind, album_key, source, reason)
            values (%(library_id)s, 'album', %(album_key)s, 'automatic', 'missing_from_musicbrainz')""", dict(album))
    assert settled() == ["Files missing"], "no MusicBrainz tag beside it"
    reason("unreachable")
    assert settled() is None, "a drive that cannot be reached says nothing about its files"
    reason("deleted")
    assert settled() == ["Files missing"]

    PostgresMissingAlbumRemovalService(fixture.config).keep_missing(album["album_key"])
    assert settled() is None, "a kept album is not listed, by no tag at all"
    assert _album_row(fixture, "Signal Fires") is not None, "and it stays in the library"
    _full_scan(fixture, folder, kept)
    assert settled() is None, "a scan that finds nothing new leaves it kept"

    reason("unreachable")
    assert settled() is None
    reason("deleted")
    assert settled() is None, "the drive is back and the files are missing as they were"

    # The files came back and went again: a new loss, which the earlier Keep did not answer.
    shutil.copytree(backup, folder)
    _full_scan(fixture, folder, [*deleted, *kept])
    assert _file_states(fixture, album["id"]) == [(False, None), (False, None)]
    lose_files()
    assert settled() == ["Files missing"]


@pytest.mark.parametrize("detect, legacy_row", [
    (_full_scan, False), (_watcher_deletes_folder, False), (_folder_check_finds_folder_gone, False),
    (_full_scan, True), (_watcher_deletes_folder, True), (_folder_check_finds_folder_gone, True),
], ids=["full-scan", "watcher", "folder-check", "full-scan-old-row", "watcher-old-row", "folder-check-old-row"])
def test_live_deleted_folder_becomes_album_not_found_and_remove_leaves_nothing(
        watcher_repair_inventory, detect, legacy_row):
    from music_app.services.missing_album_removal_postgres import PostgresMissingAlbumRemovalService

    fixture = watcher_repair_inventory
    deleted = _album(fixture, "Signal Fires", "Signal Fires")
    kept = _album(fixture, "Harbour Lights", "Harbour Lights")
    fixture.seed(*deleted, *kept)
    album = _album_row(fixture, "Signal Fires")
    _record_musicbrainz_state(fixture, album)
    if legacy_row:
        _forget_scan_source(fixture, album)

    folder = Path(deleted[0]["path"]).parent
    shutil.rmtree(folder)  # deleted outside the app
    detect(fixture, folder, kept)

    assert _file_states(fixture, album["id"]) == [(True, "deleted"), (True, "deleted")], "Files missing"
    _finish_live_reconciliation(fixture.config)
    _run_background_passes(fixture.config)
    assert _problematic_item(fixture, album["id"]) == "missing", "Problematic Files lists it as Files missing"

    result = PostgresMissingAlbumRemovalService(
        fixture.config, root_health_check=lambda _root_id: True,
    ).confirm_removal(album["album_key"])
    _finish_live_reconciliation(fixture.config)
    _run_background_passes(fixture.config)

    assert result["removed_album_key"] == album["album_key"]
    # The gallery's membership log records the removal itself (by generation, pruned by its drain); nothing else
    # may name the album: no inventory, MusicBrainz decision or suggestion, Problematic Files, Series tree or
    # correction row, and no pending mark.
    assert _rows_naming(fixture, album) == {"library.gallery_membership_change_log.album_id": 1}
    assert _album_row(fixture, "Harbour Lights") is not None
