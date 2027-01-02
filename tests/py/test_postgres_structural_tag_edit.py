from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse
from uuid import uuid4

import pytest

from music_app.services.ordered_cover_references import OrderedCoverSelectionConflict
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - skipped without the runtime driver.
    psycopg = None
    dict_row = None


_ISOLATED_RUNTIME_DATABASE_URL = os.environ.get(
    "ALBUM_HAVEN_SCAN_PERFORMANCE_DATABASE_URL",
    "",
).strip()
_ISOLATED_SETUP_DATABASE_URL = os.environ.get(
    "ALBUM_HAVEN_SCAN_PERFORMANCE_SETUP_DATABASE_URL", ""
).strip()


class FakeCursor:
    def __init__(self, rows=None):
        self._rows = list(rows or [])
        self.rowcount = len(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class StructuralTagEditConnection:
    def __init__(self, result_row, *, commit_error: Exception | None = None):
        self.result_row = dict(result_row)
        self.commit_error = commit_error
        self.executed: list[tuple[str, object]] = []
        self.commit_calls = 0
        self.commit_executed_counts: list[int] = []
        self.exit_exc_type = None
        self.exit_executed_count = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.exit_exc_type = exc_type
        self.exit_executed_count = len(self.executed)
        return False

    def transaction(self):
        # The relation publication's savepoint: nothing to roll back in the fake.
        return contextlib.nullcontext()

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        normalized_sql = _normalized_sql(sql)
        if "as ready" in normalized_sql and "gallery_membership_headers" in normalized_sql:
            return FakeCursor([{"ready": True}])
        if "bootstrap_context_ready" in normalized_sql:
            return FakeCursor([{"bootstrap_context_ready": 1}])
        if "as blocked_by_ordered_selection" in normalized_sql:
            return FakeCursor([{"blocked_by_ordered_selection": False}])
        if "with selected_files as" in normalized_sql:
            return FakeCursor(getattr(self, "file_entries", []))
        if "source_album_track_file_count" in normalized_sql:
            return FakeCursor([self.result_row])
        return FakeCursor()

    def commit(self):
        self.commit_calls += 1
        self.commit_executed_counts.append(len(self.executed))
        if self.commit_error is not None:
            raise self.commit_error


def _normalized_sql(sql: str) -> str:
    return " ".join(sql.casefold().split())


def _entries(album: str = "New Album"):
    paths = [
        "C:/Music/Artist/Old Album/01 First.flac",
        "C:/Music/Artist/Old Album/02 Second.flac",
    ]
    previous = {
        paths[0]: {
            "path": paths[0],
            "mtime": 1720000000.0,
            "size": 1024,
            "album": "Old Album",
            "album_artist": "Artist",
            "artist": "Artist",
            "title": "First",
            "track_number": "1",
            "disc_number": "1",
            "duration_seconds": 180,
            "cover_path": "C:/Music/Artist/Old Album/cover.jpg",
            "cover_revision": "cover-sha-1",
            "play_count": 17,
            "custom_metadata": {"owner_note": "keep me"},
        },
        paths[1]: {
            "path": paths[1],
            "mtime": 1720000001.0,
            "size": 2048,
            "album": "Old Album",
            "album_artist": "Artist",
            "artist": "Artist",
            "title": "Second",
            "track_number": "2",
            "disc_number": "1",
            "duration_seconds": 181,
            "cover_path": "C:/Music/Artist/Old Album/cover.jpg",
            "cover_revision": "cover-sha-1",
            "play_count": 23,
            "custom_metadata": {"owner_note": "also keep me"},
        },
    }
    updated = {
        path: {**entry, "album": album}
        for path, entry in previous.items()
    }
    return paths, previous, updated


def _year_entries(year: int = 2014):
    paths, previous, _updated = _entries(album="Old Album")
    for entry in previous.values():
        entry["year"] = 2004
        entry["release_date"] = "2004-07-16"
    updated = {
        path: {**entry, "year": year, "release_date": str(year)}
        for path, entry in previous.items()
    }
    return paths, previous, updated


def _successful_result(path_count: int = 2):
    return {
        "input_path_count": path_count,
        "resolved_path_count": path_count,
        "source_album_count": 1,
        "source_album_track_file_count": path_count,
        "destination_conflict_count": 0,
        "destination_album_count": 1,
        "album_rows_updated": 1,
        "track_rows_updated": path_count,
        "track_file_rows_updated": path_count,
        "inventory_mutation_revision": 8,
        "destination_album_id": 41,
    }


def _adapter(monkeypatch, connection):
    from music_app.services import scan_cache_persistence

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    return scan_cache_persistence.PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://structural-tag-edit-test"},
        connect=lambda _url: connection,
    )


def _persist_album_rename(
    adapter,
    previous,
    updated,
    *,
    commit_guard=None,
    before_commit=None,
):
    return adapter.persist_structural_tag_edit(
        changed_paths=set(updated),
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
        commit_guard=commit_guard,
        before_commit=before_commit,
    )


def _persist_track_numbers(adapter, previous, updated):
    return adapter.persist_structural_tag_edit(
        changed_paths=set(updated),
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"track_number"},
    )


def _assert_album_restore_updates_existing_track_identity_in_place(connection):
    executed_sql = [_normalized_sql(sql) for sql, _params in connection.executed]
    assert not any("insert into library.local_tracks" in sql for sql in executed_sql)
    assert not any("insert into library.local_track_files" in sql for sql in executed_sql)

    identity_updates = [
        sql
        for sql in executed_sql
        if "update library.local_tracks" in sql
        and "update library.local_track_files" in sql
        and "destination_album as materialized" in sql
    ]
    assert len(identity_updates) == 1
    restore_sql = identity_updates[0]
    selected_track_files_sql = restore_sql.split(
        "selected_track_files as materialized (", 1
    )[1].split("),", 1)[0]
    assert "library.local_tracks.id as track_id" in selected_track_files_sql
    assert "library.local_track_files.id as track_file_id" in selected_track_files_sql
    assert "library.local_track_files.private_path" in selected_track_files_sql
    assert "scan_cache_stale is false" in selected_track_files_sql

    updated_tracks_sql = restore_sql.split("updated_tracks as (", 1)[1].split(
        "updated_track_files as (", 1
    )[0]
    assert "set album_id =" in updated_tracks_sql
    assert "library.local_tracks.id = selected_track_files.track_id" in updated_tracks_sql
    assert "track_key" not in updated_tracks_sql
    assert "selected_track_files.file_entry -> 'album'" in updated_tracks_sql
    assert "|| selected_track_files.file_entry" not in updated_tracks_sql

    updated_track_files_sql = restore_sql.split(
        "updated_track_files as (", 1
    )[1].split("updated_library as (", 1)[0]
    assert (
        "library.local_track_files.id = selected_track_files.track_file_id"
        in updated_track_files_sql
    )


def test_postgres_album_rename_is_targeted_and_never_round_trips_a_snapshot(monkeypatch):
    paths, previous, updated = _entries()
    unrelated_path = "C:/Music/Other/Untouched/01 Untouched.flac"
    connection = StructuralTagEditConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)
    monkeypatch.setattr(
        adapter,
        "load_snapshot",
        lambda *_args, **_kwargs: pytest.fail("targeted tag edit loaded the full snapshot"),
    )
    monkeypatch.setattr(
        adapter,
        "save_snapshot",
        lambda *_args, **_kwargs: pytest.fail("targeted tag edit saved the full snapshot"),
    )

    result = _persist_album_rename(adapter, previous, updated)

    assert result == {
        "album_rows_updated": 1,
        "inserted_destination_album": False,
        "track_rows_updated": 2,
        "track_file_rows_updated": 2,
        "inventory_mutation_revision": 8,
        "destination_album_id": 41,
        "destination_album_key": "artist::new album",
        "destination_artist_name": "Artist",
        "cover_inherited_from_structural_edit": False,
    }
    mutation_calls = [
        (sql, params)
        for sql, params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    ]
    assert len(mutation_calls) == 1
    mutation_sql, mutation_params = mutation_calls[0]
    normalized_sql = _normalized_sql(mutation_sql)
    assert "unnest(%(changed_paths)s::text[])" in normalized_sql
    assert "library.local_track_files.private_path" in normalized_sql
    assert "update library.local_tracks" in normalized_sql
    assert "update library.local_track_files" in normalized_sql
    assert "update library.libraries" in normalized_sql
    assert "inventory_mutation_revision" in normalized_sql
    assert mutation_params["changed_paths"] == sorted(paths)
    assert unrelated_path not in repr(mutation_params)
    assert all(
        "insert into library.local_tracks" not in _normalized_sql(sql)
        and "insert into library.local_track_files" not in _normalized_sql(sql)
        for sql, _params in connection.executed
    )


@pytest.mark.parametrize("selected_count", [1, 2], ids=["partial-split", "whole-album"])
def test_identity_edit_with_publication_never_round_trips_global_relations(
    monkeypatch, selected_count,
):
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import scoped_relation_projection as scoped

    paths, previous, _updated = _entries()
    selected = set(paths[:selected_count])
    updated = {
        path: {**previous[path], "album": "New Album", "artist": "New Artist",
               "album_artist": "New Artist"}
        for path in selected
    }
    result_row = {
        **_successful_result(path_count=selected_count),
        "source_album_track_file_count": 2,
        "source_album_id": 17,
    }
    class Connection(StructuralTagEditConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            if sql == scoped._CONTEXT:
                return FakeCursor([{
                    "library_id": 1, "relations_last_built": 10.0,
                    "inventory_mutation_revision": 8,
                    "normalized_builder_version": relations.RELATION_PROJECTION_BUILDER_VERSION,
                    "normalized_source_fingerprint": "a" * 64,
                    "normalized_publication_xid": "7",
                    "metadata": {"builder_version": relations.RELATION_PROJECTION_BUILDER_VERSION,
                                 "source_fingerprint": "a" * 64, "built_from_fingerprint": "a" * 64},
                }])
            if "from library.local_relation_compatibility_state" in sql:
                return FakeCursor([{
                    "legacy_semantics": scoped.LEGACY_ALIAS_POLICY,
                    "current_semantics": scoped.CURRENT_ALIAS_POLICY,
                    "source_fingerprint": "a" * 64,
                    "publication_xid": "7", "relations_last_built": 10.0,
                }])
            if sql.startswith("select * from library.local_relation_dirty_albums"):
                return FakeCursor([{"album_id": 41, "album_keys": ["new artist::new album"],
                                    "first_gallery_generation": 1}])
            if sql.startswith("select id,album_key from library.local_albums"):
                return FakeCursor([{"id": 41, "album_key": "new artist::new album"}])
            if sql == scoped_source_sql:
                assert params == {"album_ids": [17, 41]}
                return FakeCursor([{"album_id": 41, "owner_artist_name": "New Artist",
                                    "album_artist": "New Artist", "member_artist_name": "New Artist"}])
            return cursor

    connection = Connection(result_row)
    adapter = _adapter(monkeypatch, connection)

    def unexpected_global_work(*_args, **_kwargs):
        pytest.fail("one-album tag edit must not load or publish global relations")

    monkeypatch.setattr(persistence, "_load_scan_snapshot_sql", unexpected_global_work)
    monkeypatch.setattr(persistence, "_save_scan_snapshot_sql", unexpected_global_work)
    monkeypatch.setattr(persistence, "load_relation_source_rows_sql", unexpected_global_work)
    monkeypatch.setattr(persistence, "replace_artist_family_projection_in_transaction", unexpected_global_work)
    monkeypatch.setattr(persistence, "replace_artist_search_projection_in_transaction", unexpected_global_work)
    # The scoped publication runs this text through load_scoped_relation_source_rows; the full loader is forbidden.
    scoped_source_sql = relations._relation_source_rows_sql(scoped=True)
    monkeypatch.setattr(relations, "load_relation_source_rows_sql", unexpected_global_work)

    result = adapter.persist_structural_tag_edit(
        changed_paths=selected,
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album", "artist", "album_artist"},
        rebuild_relation_projection=True,
    )

    assert result["destination_artist_name"] == "New Artist"
    assert result["destination_album_key"] == "new artist::new album"
    assert result["track_file_rows_updated"] == selected_count
    assert result["cover_inherited_from_structural_edit"] is (selected_count == 1)
    assert connection.exit_exc_type is None


def test_postgres_track_number_edit_updates_only_selected_inventory_rows(monkeypatch):
    paths, previous, _updated = _entries(album="Old Album")
    updated = {
        path: {**entry, "track_number": str(index + 14)}
        for index, (path, entry) in enumerate(previous.items())
    }
    connection = StructuralTagEditConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)
    monkeypatch.setattr(
        adapter,
        "load_snapshot",
        lambda *_args, **_kwargs: pytest.fail("targeted tag edit loaded the full snapshot"),
    )
    monkeypatch.setattr(
        adapter,
        "save_snapshot",
        lambda *_args, **_kwargs: pytest.fail("targeted tag edit saved the full snapshot"),
    )

    result = _persist_track_numbers(adapter, previous, updated)

    assert result["track_rows_updated"] == 2
    assert result["track_file_rows_updated"] == 2
    mutation_sql, mutation_params = next(
        (sql, params)
        for sql, params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    normalized_sql = _normalized_sql(mutation_sql)
    assert "unnest(%(changed_paths)s::text[])" in normalized_sql
    assert "update library.local_tracks" in normalized_sql
    assert "track_number =" in normalized_sql
    assert "update library.local_track_files" in normalized_sql
    assert "inventory_mutation_revision" in normalized_sql
    assert "insert into library.local_tracks" not in normalized_sql
    assert "insert into library.local_track_files" not in normalized_sql
    assert mutation_params["changed_paths"] == sorted(paths)
    assert [row["file_entry"]["track_number"] for row in mutation_params["input_rows"]] == [
        "14",
        "15",
    ]

    validation_connection = StructuralTagEditConnection(_successful_result())
    validation_adapter = _adapter(monkeypatch, validation_connection)
    validation_adapter.validate_structural_tag_edit(
        changed_paths=set(updated),
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"track_number"},
    )


@pytest.mark.parametrize(
    ("result_overrides", "expected_error"),
    [
        (
            {"source_album_count": 2},
            "one source album",
        ),
        (
            {"resolved_path_count": 1},
            "resolve every changed path",
        ),
    ],
)
def test_postgres_album_rename_rejects_partial_mixed_or_unresolved_scope(
    monkeypatch,
    result_overrides,
    expected_error,
):
    _paths, previous, updated = _entries()
    result_row = _successful_result()
    result_row.update(result_overrides)
    connection = StructuralTagEditConnection(result_row)
    adapter = _adapter(monkeypatch, connection)

    with pytest.raises(RuntimeError, match=expected_error):
        _persist_album_rename(adapter, previous, updated)

    assert connection.exit_exc_type is RuntimeError
    assert connection.commit_calls == 0


def test_postgres_album_split_inserts_covered_destination_and_moves_only_selected_path(
    monkeypatch,
):
    paths, previous, updated = _entries()
    selected_path = paths[0]
    result_row = _successful_result(path_count=1)
    result_row["source_album_track_file_count"] = 2
    connection = StructuralTagEditConnection(result_row)
    adapter = _adapter(monkeypatch, connection)

    result = adapter.persist_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
    )

    assert result["album_rows_updated"] == 1
    assert result["track_rows_updated"] == 1
    assert result["track_file_rows_updated"] == 1
    mutation_sql, mutation_params = next(
        (sql, params)
        for sql, params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    normalized_sql = _normalized_sql(mutation_sql)
    inserted_destination = normalized_sql.split(
        "inserted_destination_album as (", 1
    )[1].split("destination_album as materialized", 1)[0]
    assert "insert into library.local_albums" in normalized_sql
    assert "validated_source_album.cover_path" in normalized_sql
    assert "validated_source_album.metadata" in normalized_sql
    assert "else validated_source_album.release_year" in inserted_destination
    assert "insert into library.local_album_featured_artists" in normalized_sql
    assert "selection_scope.input_path_count <" in normalized_sql
    assert "update library.local_tracks" in normalized_sql
    assert mutation_params["changed_paths"] == [selected_path]

    validation_connection = StructuralTagEditConnection(result_row)
    validation_adapter = _adapter(monkeypatch, validation_connection)
    validation_adapter.validate_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
    )


def test_album_edit_restores_display_date_when_watcher_precreates_destination():
    from music_app.services import scan_cache_persistence

    normalized_sql = _normalized_sql(
        scan_cache_persistence._persist_structural_album_tag_edit_sql()
    )

    assert "normalized_existing_destination_album as" in normalized_sql
    assert "not %(updates_release_year)s::boolean" in normalized_sql
    assert "has_display_year_override" in normalized_sql
    assert "#>> '{scan_cache,file_entry,year}'" in normalized_sql
    destination_sql = normalized_sql.split("normalized_existing_destination_album as (", 1)[1].split(
        "updated_album_ratings as (", 1
    )[0]
    assert (
        "when not %(updates_release_year)s::boolean "
        "and validated_source_album.has_display_year_override "
        "and nullif(btrim(library.local_albums.metadata ->> 'release_date'), '') is null "
        "then validated_source_album.release_year else library.local_albums.release_year"
    ) in destination_sql
    assert (
        "jsonb_set( coalesce(library.local_albums.metadata, '{}'::jsonb), "
        "'{release_date}', to_jsonb(coalesce( "
        "nullif(btrim(library.local_albums.metadata ->> 'release_date'), ''), "
        "nullif(btrim(validated_source_album.metadata ->> 'release_date'), ''), "
        "validated_source_album.release_year::text )), true )"
    ) in destination_sql
    assert "marked_partial_source_album as" in normalized_sql
    assert "from normalized_existing_destination_album" in normalized_sql


def test_postgres_album_rename_keeps_non_album_exception_track_detached(
    monkeypatch,
):
    paths, previous, updated = _entries(album="Problematic Files Rename Probe")
    selected_path = paths[0]
    previous[selected_path]["exception_type"] = "Non-album rarity"
    updated[selected_path]["exception_type"] = "Non-album rarity"
    result_row = _successful_result(path_count=1)
    result_row["source_album_track_file_count"] = 2
    connection = StructuralTagEditConnection(result_row)
    adapter = _adapter(monkeypatch, connection)

    result = adapter.persist_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
    )

    assert result["album_rows_updated"] == 0
    assert result["track_rows_updated"] == 1
    assert result["track_file_rows_updated"] == 1
    mutation_params = next(
        params
        for sql, params in connection.executed
        if isinstance(params, dict) and "input_rows" in params
    )
    assert "destination_album_title" not in mutation_params
    assert (
        mutation_params["input_rows"][0]["file_entry"]["album"]
        == "Problematic Files Rename Probe"
    )


def test_postgres_blank_album_edit_keeps_strongly_inferred_track_attached(monkeypatch):
    paths, previous, updated = _entries(album="")
    selected_path = paths[0]
    third_path = "C:/Music/Artist/Old Album/03 Third.flac"
    previous[third_path] = {
        **previous[paths[1]],
        "path": third_path,
        "title": "Third",
        "track_number": "3",
    }
    updated[paths[1]] = dict(previous[paths[1]])
    updated[third_path] = dict(previous[third_path])
    connection = StructuralTagEditConnection(_successful_result(path_count=1))
    connection.result_row["source_album_track_file_count"] = 3
    connection.file_entries = [{"private_path": path, "file_entry": entry}
                               for path, entry in previous.items()]
    adapter = _adapter(monkeypatch, connection)

    result = adapter.persist_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
    )

    mutation_sql, mutation_params = next(
        (sql, params)
        for sql, params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    normalized_sql = _normalized_sql(mutation_sql)
    assert mutation_params["retain_album_membership"] is True
    assert mutation_params["input_rows"][0]["file_entry"]["album"] == ""
    assert "case when %(retain_album_membership)s::boolean then selected_track_files.source_album_id else null end" in normalized_sql
    assert result["retained_album_membership"] is True


def test_postgres_blank_album_selected_track_files_exclude_stale_scan_cache_rows(
    monkeypatch,
):
    paths, previous, updated = _entries(album="")
    selected_path = paths[0]
    connection = StructuralTagEditConnection(_successful_result(path_count=1))
    adapter = _adapter(monkeypatch, connection)

    adapter.persist_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
    )

    mutation_sql = next(
        _normalized_sql(sql)
        for sql, _params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    selected_track_files_sql = mutation_sql.split(
        "selected_track_files as materialized (", 1
    )[1].split("), selection_scope as materialized", 1)[0]
    assert (
        "from library.local_track_files files "
        "where files.private_path = input_rows.private_path and files.scan_cache_stale is false"
        in selected_track_files_sql
    )


def test_postgres_blank_album_validation_selected_track_files_exclude_stale_scan_cache_rows(
    monkeypatch,
):
    paths, previous, updated = _entries(album="")
    selected_path = paths[0]
    connection = StructuralTagEditConnection(_successful_result(path_count=1))
    adapter = _adapter(monkeypatch, connection)

    adapter.validate_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
    )

    validation_sql = next(
        _normalized_sql(sql)
        for sql, _params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    selected_track_files_sql = validation_sql.split(
        "selected_track_files as materialized (", 1
    )[1].split("), selection_scope as materialized", 1)[0]
    assert (
        "join library.local_track_files "
        "on library.local_track_files.private_path = input_track_paths.private_path "
        "and library.local_track_files.scan_cache_stale is false"
        in selected_track_files_sql
    )


def test_the_validation_returns_the_destination_album_it_worked_out(monkeypatch):
    from music_app.services import scan_cache_persistence

    connection = StructuralTagEditConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)
    paths, previous, updated = _entries()
    edit = dict(changed_paths=set(paths), previous_file_entries=previous, updated_file_entries=updated)

    album = scan_cache_persistence._structural_destination_album_projection(
        adapter._build_albums, updated, frozenset({"album"}))
    assert adapter.validate_structural_tag_edit(**edit, changed_field_names={"album"}) == [(album.key, album.name)]
    # A save that moves no track to another album works none out.
    assert adapter.validate_structural_tag_edit(**edit, changed_field_names={"genre"}) is None


def test_postgres_blank_album_edit_accepts_an_already_detached_non_album_track(
    monkeypatch,
):
    paths, previous, updated = _entries(album="")
    selected_path = paths[0]
    previous = {selected_path: previous[selected_path]}
    updated = {selected_path: updated[selected_path]}
    result_row = _successful_result(path_count=1)
    result_row.update(
        source_album_count=0,
        source_album_track_file_count=0,
        destination_album_count=0,
        album_rows_updated=0,
        destination_album_id=0,
    )
    connection = StructuralTagEditConnection(result_row)
    adapter = _adapter(monkeypatch, connection)

    adapter.validate_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
    )
    result = adapter.persist_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
    )

    blank_album_sql = [
        _normalized_sql(sql)
        for sql, _params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    ]
    assert all(
        "where library.local_tracks.album_id is not null" not in sql
        for sql in blank_album_sql
    )
    assert result["track_rows_updated"] == 1
    assert result["track_file_rows_updated"] == 1
    assert result["retained_album_membership"] is False


def test_postgres_album_restore_accepts_an_already_detached_blank_album_track(
    monkeypatch,
):
    paths, restored, blank = _entries(album="")
    selected_path = paths[0]
    previous = {selected_path: blank[selected_path]}
    updated = {selected_path: restored[selected_path]}
    result_row = _successful_result(path_count=1)
    result_row.update(source_album_count=0, source_album_track_file_count=0)
    connection = StructuralTagEditConnection(result_row)
    adapter = _adapter(monkeypatch, connection)

    adapter.validate_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
    )
    result = adapter.persist_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
    )

    assert result["track_rows_updated"] == 1
    assert result["track_file_rows_updated"] == 1
    assert result["destination_album_id"] == 41
    executed_sql = [_normalized_sql(sql) for sql, _params in connection.executed]
    assert any("insert into library.local_albums" in sql for sql in executed_sql)
    _assert_album_restore_updates_existing_track_identity_in_place(connection)


class KeptLooseConnection(StructuralTagEditConnection):
    """One edited file on no album, with the album the app wrote into it (``kept_loose_album``)."""

    kept, stored_album = "Salt Roads", ""
    ordered_albums = []

    def execute(self, sql, params=None):
        if "with edited_files as" in _normalized_sql(sql):
            self.executed.append((sql, params))
            return FakeCursor([{"private_path": path, "track_id": 7, "album_id": None, "track_metadata": {},
                                "album_key": None, "album_owner": None, "kept_loose_album": self.kept}
                               for path in params[0][:1]])
        if "as resolved_entries" in _normalized_sql(sql):
            stored = {"album": self.stored_album, "kept_loose_album": self.kept}
            return FakeCursor([{
                "blocked_by_ordered_selection": False, "ordered_albums": self.ordered_albums,
                "resolved_entries": [{"private_path": path, "album_id": None, "previous_entry": stored}
                                     for path in params["changed_paths"]]}])
        return super().execute(sql, params)


@pytest.mark.parametrize("before, after, changed, label", [
    ("", "Salt Roads", {"album", "title"}, "Loose track with its album filled in"),
    ("Salt Roads", "Salt Roads", {"title", "artist", "year"}, "Loose track with its album filled in"),
    ("Salt Roads", "", {"album"}, "Missing album"),
])
@pytest.mark.parametrize("state_knows", [True, False])
def test_postgres_a_loose_track_whose_album_the_app_filled_is_saved_on_no_album(
        monkeypatch, before, after, changed, label, state_knows):
    """The stored entry decides, whether or not the loaded state already holds ``kept_loose_album``."""
    paths, entries, _updated = _entries()
    path = paths[0]
    known = {"kept_loose_album": "Salt Roads"} if state_knows else {}
    previous = {path: {**entries[path], "album": before, **known}}
    updated = {path: {**previous[path], "album": after, "title": "Harbour Glass",
                      **({"artist": "Copper Tide", "year": 2001} if "artist" in changed else {})}}
    connection = KeptLooseConnection(_successful_result(path_count=1))
    adapter = _adapter(monkeypatch, connection)

    edit = {"changed_paths": {path}, "previous_file_entries": previous, "updated_file_entries": updated,
            "changed_field_names": changed}
    adapter.validate_structural_tag_edit(**edit)
    result = adapter.persist_structural_tag_edit(**edit)

    assert result["track_rows_updated"] == 1 and not result.get("destination_album_id")
    assert not any("insert into library.local_albums" in _normalized_sql(sql) for sql, _params in connection.executed)
    (rows,) = [params["input_rows"] for _sql, params in connection.executed
               if isinstance(params, dict) and "input_rows" in params]
    assert rows[0]["file_entry"]["local_album_membership_problem"] == label


def test_postgres_filling_a_loose_tracks_album_is_not_joining_an_album_of_that_name_with_ordered_covers(monkeypatch):
    paths, entries, _updated = _entries()
    path = paths[0]
    previous = {path: {**entries[path], "album": ""}}
    connection = KeptLooseConnection(_successful_result(path_count=1))
    connection.ordered_albums = [{"id": 41, "title": "Salt Roads", "edition": None}]
    edit = {"changed_paths": {path}, "previous_file_entries": previous, "changed_field_names": {"album"},
            "updated_file_entries": {path: {**previous[path], "album": "Salt Roads"}}}

    _adapter(monkeypatch, connection).validate_structural_tag_edit(**edit)


@pytest.mark.parametrize("changed", [{"artist": "Copper Tide"}, {"year": 2001}, {"album": ""}])
@pytest.mark.parametrize("held", [False, True])
def test_postgres_a_track_without_an_album_is_refused_only_beside_files_of_an_album_with_ordered_covers(
        monkeypatch, changed, held):
    """An album elsewhere never receives the track, so its ordered covers are no reason to refuse the edit."""
    paths, entries, _updated = _entries()
    path, beside = paths

    class Connection(KeptLooseConnection):
        kept, stored_album = "", "Salt Roads" if "album" in changed else ""
        ordered_albums = [{"id": 41, "title": "Paper Lanterns", "edition": None}]
        file_entries = [{"private_path": at, "file_entry": {**entries[at], "path": at}} for at in paths]

        def execute(self, sql, params=None):
            if "as holds_files_beside" in _normalized_sql(sql):
                self.executed.append((sql, params))
                assert params == {"beside": [beside], "album_ids": [41]}
                return FakeCursor([{"holds_files_beside": held}])
            return super().execute(sql, params)

    previous = {path: {**entries[path], "album": Connection.stored_album, "exception_type": ""}}
    connection = Connection(_successful_result(path_count=1))
    edit = {"changed_paths": {path}, "previous_file_entries": previous, "changed_field_names": set(changed),
            "updated_file_entries": {path: {**previous[path], **changed}}, "allow_targeted_identity": False}
    adapter = _adapter(monkeypatch, connection)
    if held:
        with pytest.raises(OrderedCoverSelectionConflict):
            adapter.validate_structural_tag_edit(**edit)
    else:
        adapter.validate_structural_tag_edit(**edit)
    assert any("as holds_files_beside" in _normalized_sql(sql) for sql, _params in connection.executed)


def test_postgres_a_person_giving_a_filled_loose_track_another_album_puts_it_there(monkeypatch):
    paths, entries, _updated = _entries()
    path = paths[0]
    previous = {path: {**entries[path], "album": "Salt Roads"}}
    connection = KeptLooseConnection(_successful_result(path_count=1))
    adapter = _adapter(monkeypatch, connection)

    edit = {"changed_paths": {path}, "previous_file_entries": previous, "changed_field_names": {"album"},
            "updated_file_entries": {path: {**previous[path], "album": "My Harbour Songs"}}}
    adapter.validate_structural_tag_edit(**edit)
    assert adapter.persist_structural_tag_edit(**edit)["destination_album_id"] == 41


def test_postgres_exception_track_album_rename_keeps_inventory_membership_detached(
    monkeypatch,
):
    paths, restored, previous = _entries(album="Problematic Files Rename Probe")
    selected_path = paths[0]
    previous = {selected_path: previous[selected_path]}
    previous[selected_path]["exception_type"] = "Non-album rarity"
    restored = {selected_path: {**restored[selected_path], "album": "Recovered Album"}}
    result_row = _successful_result(path_count=1)
    connection = StructuralTagEditConnection(result_row)
    adapter = _adapter(monkeypatch, connection)

    adapter.validate_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=restored,
        changed_field_names={"album"},
    )
    result = adapter.persist_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=restored,
        changed_field_names={"album"},
    )

    assert result["album_rows_updated"] == 0
    assert result["track_rows_updated"] == 1
    assert result["track_file_rows_updated"] == 1
    executed_sql = [_normalized_sql(sql) for sql, _params in connection.executed]
    assert not any("insert into library.local_albums" in sql for sql in executed_sql)
    assert any(
        isinstance(params, dict)
        and "input_rows" in params
        and "destination_album_key" not in params
        for _sql, params in connection.executed
    )


@pytest.mark.parametrize("changed_fields", [{"exception_type"}, {"exception_type", "album"}])
def test_postgres_exception_clear_restores_detached_track_to_its_nonempty_album(
    monkeypatch, changed_fields,
):
    paths, restored, previous = _entries(album="Two Track Rarity Fixture")
    selected_path = paths[0]
    previous = {selected_path: previous[selected_path]}
    previous[selected_path]["exception_type"] = "Non-album rarity"
    restored = {selected_path: {**restored[selected_path], "exception_type": ""}}
    result_row = _successful_result(path_count=1)
    result_row.update(source_album_count=0, source_album_track_file_count=0)
    connection = StructuralTagEditConnection(result_row)
    adapter = _adapter(monkeypatch, connection)

    adapter.validate_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=restored,
        changed_field_names=changed_fields,
    )
    result = adapter.persist_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=restored,
        changed_field_names=changed_fields,
    )

    assert result["track_rows_updated"] == 1
    assert result["track_file_rows_updated"] == 1
    assert result["destination_album_id"] == 41
    executed_sql = [_normalized_sql(sql) for sql, _params in connection.executed]
    assert any("insert into library.local_albums" in sql for sql in executed_sql)
    _assert_album_restore_updates_existing_track_identity_in_place(connection)


def test_postgres_album_restore_accepts_mixed_inferred_and_detached_blank_tracks(
    monkeypatch,
):
    paths, restored, blank = _entries(album="")
    third_path = "C:/Music/Artist/Old Album/03 Third.flac"
    restored[third_path] = {
        **restored[paths[1]],
        "path": third_path,
        "title": "Third",
        "track_number": "3",
    }
    blank[third_path] = {**restored[third_path], "album": ""}
    for path in paths:
        blank[path]["album_id"] = 41
    blank[third_path]["album_id"] = None
    for index, path in enumerate(blank, start=1):
        durable_track_key = f"durable-restore-track-{index}"
        assert durable_track_key != path
        blank[path]["track_key"] = durable_track_key
        restored[path]["track_key"] = durable_track_key
    result_row = _successful_result(path_count=3)
    result_row.update(source_album_count=1, source_album_track_file_count=2)
    connection = StructuralTagEditConnection(result_row)
    adapter = _adapter(monkeypatch, connection)

    adapter.validate_structural_tag_edit(
        changed_paths=set(blank),
        previous_file_entries=blank,
        updated_file_entries=restored,
        changed_field_names={"album"},
    )
    result = adapter.persist_structural_tag_edit(
        changed_paths=set(blank),
        previous_file_entries=blank,
        updated_file_entries=restored,
        changed_field_names={"album"},
    )

    assert result["track_rows_updated"] == 3
    assert result["track_file_rows_updated"] == 3
    assert result["destination_album_id"] == 41
    _assert_album_restore_updates_existing_track_identity_in_place(connection)


def test_postgres_album_restore_preserves_attached_blank_track_identity(monkeypatch):
    paths, previous, updated = _entries(album="Old Album")
    selected_path = paths[0]
    previous[selected_path]["album"] = ""
    previous[selected_path]["album_id"] = 41
    durable_track_key = "durable-attached-track-key"
    assert durable_track_key != selected_path
    previous[selected_path]["track_key"] = durable_track_key
    updated[selected_path]["track_key"] = durable_track_key
    connection = StructuralTagEditConnection(_successful_result(path_count=1))
    adapter = _adapter(monkeypatch, connection)

    result = adapter.persist_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
    )

    assert result["track_rows_updated"] == 1
    assert result["track_file_rows_updated"] == 1
    assert result["retained_album_membership"] is False
    executed_sql = [_normalized_sql(sql) for sql, _params in connection.executed]
    assert any("insert into library.local_albums" in sql for sql in executed_sql)
    _assert_album_restore_updates_existing_track_identity_in_place(connection)


def _publish_full_relation_baseline(connection, config):
    """Commit the fixture rows, then publish them whole as start-up does before
    serving (``initialize_scoped_relation_projection``, the explicit full publication)."""
    from music_app.services.scoped_relation_projection import initialize_scoped_relation_projection

    connection.commit()
    initialize_scoped_relation_projection(config)


class _CommitSuppressingConnection:
    def __init__(self, connection):
        self._connection = connection

    def __enter__(self):
        self._connection.execute('savepoint structural_edit_contract')
        return self

    def __exit__(self, _exc_type, _exc, _traceback):
        if _exc_type is not None:
            self._connection.execute('rollback to savepoint structural_edit_contract')
        self._connection.execute('release savepoint structural_edit_contract')
        return False

    def execute(self, sql, params=None, **options):
        return self._connection.cursor(row_factory=dict_row).execute(sql, params, **options)

    def transaction(self):
        # A nested transaction is a savepoint: it never commits the wrapped connection.
        return self._connection.transaction()

    def pipeline(self):
        return self._connection.pipeline()

    def commit(self):
        raise AssertionError("The live restore contract must suppress adapter commits.")


def _isolated_runtime_database_url_or_skip() -> str:
    if psycopg is None or not _ISOLATED_RUNTIME_DATABASE_URL:
        pytest.skip(
            "ALBUM_HAVEN_SCAN_PERFORMANCE_DATABASE_URL is required for the live restore contract."
        )
    parsed = urlparse(_ISOLATED_RUNTIME_DATABASE_URL)
    database_name = Path(parsed.path or "").name.casefold()
    username = (parsed.username or "").casefold()
    legacy_identity = database_name == "album_haven_scan_e2e" and username == "album_haven_app"
    suffix = database_name.removeprefix("album_haven_ci_") if database_name.startswith("album_haven_ci_") else ""
    ci_identity = bool(suffix) and username == f"album_haven_app_{suffix}"
    if not legacy_identity and not ci_identity:
        pytest.fail("Live restore contract requires a matching isolated scan or strict CI database/runtime role.")
    return _ISOLATED_RUNTIME_DATABASE_URL


def _live_restore_rows(connection, *, track_ids, track_file_ids):
    tracks = connection.execute(
        """
        select id, track_key, album_id, metadata
        from library.local_tracks
        where id = any(%s)
        order by id
        """,
        (list(track_ids),),
    ).fetchall()
    track_files = connection.execute(
        """
        select id, track_id, private_path, metadata
        from library.local_track_files
        where id = any(%s)
        order by id
        """,
        (list(track_file_ids),),
    ).fetchall()
    return tracks, track_files


@pytest.mark.parametrize("changed_field", ["album", "year"])
def test_structural_single_artist_subset_projects_owner_without_rewriting_credits(changed_field):
    from copy import deepcopy
    from music_app.services.library import build_albums_from_file_cache
    from music_app.services.scan_cache_persistence import _structural_destination_album_projection

    entry = {
        "path": "C:/Music/Mixed/01.flac", "album": "Selected Release",
        "album_artist": "Various Artists", "artist": "Solo Voice",
        "title": "Clean Signal (feat. Featured Voice)", "year": 2030,
        "track_number": "1", "disc_number": "1",
    }
    entries = {entry["path"]: entry}
    original = deepcopy(entries)
    projection = _structural_destination_album_projection(
        build_albums_from_file_cache, entries, frozenset({changed_field}), set(),
    )
    assert projection.album_artist == "Solo Voice"
    assert projection.artists == ["Solo Voice"]
    assert entries == original
    assert projection.tracks[0].artist == "Solo Voice"
    assert projection.tracks[0].title == "Clean Signal (feat. Featured Voice)"


@pytest.mark.parametrize("artist", ["Unknown Artist", "Various Artists", "First Artist / Second Artist"])
def test_structural_subset_does_not_invent_owner_from_unknown_or_composite_credit(artist):
    from music_app.services.library import build_albums_from_file_cache
    from music_app.services.scan_cache_persistence import _structural_destination_album_projection

    entry = {
        "path": "C:/Music/Mixed/01.flac", "album": "Selected Release",
        "album_artist": "Various Artists", "artist": artist, "title": "Track",
    }
    projection = _structural_destination_album_projection(
        build_albums_from_file_cache, {entry["path"]: entry}, frozenset({"album"}), set(),
    )
    assert projection.album_artist == "Various Artists"


def test_artist_only_projection_keeps_existing_album_owner():
    from music_app.services.library import build_albums_from_file_cache
    from music_app.services.scan_cache_persistence import (
        _structural_destination_album_projection,
    )

    owner = "Control Signal Lead"
    partner = "Control Signal Partner"
    artists = [
        f"{owner} / {partner}",
        f"{owner}, {partner}",
        "Independent Credit Voice",
    ]
    entries = {
        f"C:/Music/Control Lead Solo/{index:02d}.mp3": {
            "path": f"C:/Music/Control Lead Solo/{index:02d}.mp3",
            "album": "Control Lead Solo",
            "album_artist": owner,
            "artist": artist,
            "title": f"Track {index}",
            "track_number": str(index),
            "disc_number": "1",
            "year": 2026,
        }
        for index, artist in enumerate(artists, start=1)
    }

    projection = _structural_destination_album_projection(
        build_albums_from_file_cache,
        entries,
        frozenset({"artist"}),
        set(),
    )

    assert projection.album_artist == owner
    assert projection.key == "control signal lead::control lead solo"


@pytest.mark.parametrize("selected_count", [1, 9])
def test_live_postgres_structural_recovery_subset_already_in_destination_is_idempotent(
    monkeypatch, selected_count,
):
    database_url = _isolated_runtime_database_url_or_skip()
    if not _ISOLATED_SETUP_DATABASE_URL:
        pytest.skip("Isolated setup is required for the recovery identity contract.")
    isolatedPostgres.prepare_isolated_database(_ISOLATED_SETUP_DATABASE_URL, database_url)
    from music_app.services.scan_cache_persistence import (
        PostgresScanCacheAdapter,
        _structural_destination_album_projection,
    )
    from music_app.services import gallery_projection_postgres

    monkeypatch.setattr(
        gallery_projection_postgres,
        "_schedule_gallery_projection_refresh",
        lambda *_args, **_kwargs: None,
    )

    token = uuid4().hex
    artist = f"Recovery Artist {token}"
    title = f"Recovery Album {token}"
    previous = {
        f"C:/__structural_recovery__/{token}/{index}.flac": {
            "path": f"C:/__structural_recovery__/{token}/{index}.flac",
            "album": title,
            "album_artist": artist,
            "artist": artist,
            "title": f"Track {index}",
            "track_number": str(index),
            "disc_number": "1",
            "year": 2026,
            "release_date": "2026",
            "mtime": 1000.0,
            "size": 2000,
        }
        for index in range(1, 11)
    }
    updated = {
        path: {**entry, "mtime": 2000.0, "size": 2100}
        for path, entry in list(previous.items())[:selected_count]
    }
    connection = psycopg.connect(database_url)
    try:
        adapter = PostgresScanCacheAdapter(
            {"ALBUM_HAVEN_APP_DATABASE_URL": database_url},
            connect=lambda _url: _CommitSuppressingConnection(connection),
        )
        projection = _structural_destination_album_projection(
            adapter._build_albums, updated, frozenset({"album"}), set(),
        )
        library_id = connection.execute(
            """select libraries.id from app.bootstrap_owners owners
               join library.libraries libraries on libraries.owner_account_id=owners.account_id
               where owners.owner_key='local-bootstrap-owner'
                 and libraries.name='Local Library' and libraries.library_kind='local'"""
        ).fetchone()[0]
        artist_id = connection.execute(
            """insert into library.local_artists(library_id,artist_key,name,metadata)
               values(%s,%s,%s,'{}'::jsonb) returning id""",
            (library_id, artist.casefold(), artist),
        ).fetchone()[0]
        album_id = connection.execute(
            """insert into library.local_albums
               (library_id,artist_id,album_key,title,release_year,metadata)
               values(%s,%s,%s,%s,2026,%s::jsonb) returning id""",
            (library_id, artist_id, projection.key, title,
             json.dumps({"album_artist": artist, "release_date": "2026"})),
        ).fetchone()[0]
        track_ids, file_ids = [], []
        for index, (path, entry) in enumerate(previous.items(), start=1):
            track_id = connection.execute(
                """insert into library.local_tracks
                   (library_id,album_id,artist_id,track_key,title,track_number,metadata)
                   values(%s,%s,%s,%s,%s,%s,%s::jsonb) returning id""",
                (library_id, album_id, artist_id, f"recovery-{token}-{index}",
                 entry["title"], index, json.dumps({"album": title, "preserved": token})),
            ).fetchone()[0]
            file_id = connection.execute(
                """insert into library.local_track_files(track_id,private_path,metadata)
                   values(%s,%s,jsonb_build_object('scan_cache',jsonb_build_object(
                     'source','scan_cache','stale',false,'file_entry',%s::jsonb)))
                   returning id""",
                (track_id, path, json.dumps(entry)),
            ).fetchone()[0]
            track_ids.append(track_id)
            file_ids.append(file_id)
        before_tracks, before_files = _live_restore_rows(
            connection, track_ids=track_ids, track_file_ids=file_ids,
        )

        # Recovery can resolve the original physical tags after a failed edit.
        # Replaying that intent must not split a subset back into its own album.
        for _attempt in range(2):
            result = adapter.persist_structural_tag_edit(
                changed_paths=set(updated),
                previous_file_entries=previous,
                updated_file_entries=updated,
                changed_field_names={"album"},
                commit_guard=lambda _commit: None,
            )
            assert result["destination_album_id"] == album_id
            assert result["track_rows_updated"] == selected_count
            assert result["track_file_rows_updated"] == selected_count
            assert connection.execute(
                """select id, album_key from library.local_albums
                   where library_id=%s and artist_id=%s order by id""",
                (library_id, artist_id),
            ).fetchall() == [(album_id, projection.key)]
            after_tracks, after_files = _live_restore_rows(
                connection, track_ids=track_ids, track_file_ids=file_ids,
            )
            assert after_tracks == before_tracks
            assert [row[:3] for row in after_files] == [row[:3] for row in before_files]
            for before, after in zip(before_files, after_files, strict=True):
                path = after[2]
                assert after[3]["scan_cache"]["file_entry"] == updated.get(path, previous[path])
                if path not in updated:
                    assert after == before
            assert connection.execute(
                "select id from library.local_tracks where album_id=%s order by id",
                (album_id,),
            ).fetchall() == [(track_id,) for track_id in track_ids]
    finally:
        connection.rollback()
        connection.close()


def test_live_postgres_explicit_separate_release_consolidates_same_year_identity(monkeypatch):
    database_url = _isolated_runtime_database_url_or_skip()
    if not _ISOLATED_SETUP_DATABASE_URL:
        pytest.skip("Isolated setup is required for the live identity contract.")
    from music_app.services import gallery_projection_postgres as gallery

    # The committed edit queues a background gallery refresh. Run here, it
    # would share this test's one uncommitted connection from another thread.
    scheduled_refreshes = []
    monkeypatch.setattr(
        gallery,
        "_schedule_gallery_projection_refresh",
        lambda config, **_options: scheduled_refreshes.append(config),
    )
    isolatedPostgres.prepare_isolated_database(_ISOLATED_SETUP_DATABASE_URL, database_url)
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    token = uuid4().hex
    artist = f"Merge Artist {token}"
    title = f"Merge Release {token}"
    base_key = f"{artist.lower()}::{title.lower()}"
    connection = psycopg.connect(database_url)
    try:
        library_id = connection.execute(
            """select libraries.id from app.bootstrap_owners owners
               join library.libraries libraries on libraries.owner_account_id=owners.account_id
               where owners.owner_key='local-bootstrap-owner'
                 and libraries.name='Local Library' and libraries.library_kind='local'"""
        ).fetchone()[0]
        artist_id = connection.execute(
            """insert into library.local_artists(library_id,artist_key,name,metadata)
               values(%s,%s,%s,'{}'::jsonb) returning id""",
            (library_id, artist.lower(), artist),
        ).fetchone()[0]
        connection.execute(
            "insert into library.separate_releases(library_id,release_key) values(%s,%s)",
            (library_id, base_key),
        )
        album_ids = []
        for key, year, edition in (
            (base_key, 1988, ""),
            (f"{base_key}::year::1988", 1988, ""),
            (f"{base_key}::year::1999", 1999, ""),
            (f"{base_key}::deluxe::year::1988", 1988, "Deluxe"),
            (f"{base_key} merge candidate", 1988, ""),
        ):
            album_ids.append(connection.execute(
                """insert into library.local_albums
                   (library_id,artist_id,album_key,title,release_year,metadata)
                   values(%s,%s,%s,%s,%s,%s::jsonb) returning id""",
                (library_id, artist_id, key, title + (" merge candidate" if key.endswith(" merge candidate") else ""), year,
                 json.dumps({"album_artist": artist, "edition": edition})),
            ).fetchone()[0])
        original_track_ids = []
        previous = {}
        for index in range(18):
            album_id = album_ids[0 if index < 13 else 4 if index < 16 else index - 14]
            original_track_ids.append(connection.execute(
                """insert into library.local_tracks
                   (library_id,album_id,artist_id,track_key,title,metadata)
                   values(%s,%s,%s,%s,%s,'{}'::jsonb) returning id""",
                (library_id, album_id, artist_id, f"merge-{token}-{index}", f"Track {index}"),
            ).fetchone()[0])
            if 13 <= index < 16:
                path = f"C:/__codex_identity__/{token}/{index}.mp3"
                entry = {"path": path, "album_artist": artist, "artist": artist,
                         "album": title + " merge candidate", "year": 1988,
                         "title": f"Track {index}", "track_number": str(index + 1),
                         "disc_number": "1", "mtime": 1.0, "size": 100}
                previous[path] = entry
                connection.execute(
                    """insert into library.local_track_files(track_id,private_path,metadata)
                       values(%s,%s,jsonb_build_object('scan_cache',
                         jsonb_build_object('source','scan_cache','stale',false,'file_entry',%s::jsonb)))""",
                    (original_track_ids[-1], path, json.dumps(entry)),
                )

        adapter = PostgresScanCacheAdapter(
            {"ALBUM_HAVEN_APP_DATABASE_URL": database_url},
            connect=lambda _url: _CommitSuppressingConnection(connection),
        )
        adapter.persist_structural_tag_edit(
            changed_paths=set(previous), previous_file_entries=previous,
            updated_file_entries={path: {**entry, "album": title, "mtime": 2.0} for path, entry in previous.items()},
            changed_field_names={"album"}, commit_guard=lambda _commit: None,
        )
        assert scheduled_refreshes == [adapter._config]
        rows = connection.execute(
            """select albums.release_year, coalesce(albums.metadata->>'edition',''), count(tracks.id)
               from library.local_albums albums
               left join library.local_tracks tracks on tracks.album_id=albums.id
               where albums.library_id=%s and albums.artist_id=%s and albums.title=%s
               group by albums.id order by albums.release_year, coalesce(albums.metadata->>'edition','')""",
            (library_id, artist_id, title),
        ).fetchall()
        assert rows == [(1988, "", 16), (1988, "Deluxe", 1), (1999, "", 1)]
        assert connection.execute(
            "select id from library.local_tracks where id=any(%s) order by id",
            (original_track_ids,),
        ).fetchall() == [(track_id,) for track_id in original_track_ids]
        assert connection.execute(
            "select release_key from library.separate_releases where library_id=%s and release_key=%s",
            (library_id, base_key),
        ).fetchone() == (base_key,)
    finally:
        connection.rollback()
        connection.close()
        isolatedPostgres.reset_application_tables(_ISOLATED_SETUP_DATABASE_URL)


@pytest.mark.parametrize("existing_destination", [False, True])
@pytest.mark.parametrize("changed_field", ["album", "year"])
@pytest.mark.parametrize("selected_has_guest", [False, True])
def test_live_postgres_structural_split_persists_projected_owner_without_rewriting_credits(
    monkeypatch, existing_destination, changed_field, selected_has_guest,
):
    database_url = _isolated_runtime_database_url_or_skip()
    if not _ISOLATED_SETUP_DATABASE_URL:
        pytest.skip("Isolated setup is required for the structural owner contract.")
    isolatedPostgres.prepare_isolated_database(_ISOLATED_SETUP_DATABASE_URL, database_url)
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.services.album_identity_lineage_postgres import AlbumIdentityLineageRepository
    from music_app.services import gallery_projection_postgres
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services.scan_cache_persistence import (
        PostgresScanCacheAdapter,
        _structural_destination_album_projection,
    )

    monkeypatch.setattr(
        gallery_projection_postgres,
        "_schedule_gallery_projection_refresh",
        lambda *_args, **_kwargs: None,
    )

    token = uuid4().hex
    solo = f"Solo Voice {token}"
    unrelated_artist = f"Unrelated Artist {token}"
    source_title = f"Mixed Credits {token}"
    source_cover = f"C:/__structural_owner__/{token}/source.jpg"
    destination_cover = f"C:/__structural_owner__/{token}/destination.jpg"
    _, entries, _ = _entries()
    previous = {}
    for index, entry in enumerate(entries.values()):
        path = f"C:/__structural_owner__/{token}/{index + 1}.flac"
        previous[path] = {
            **entry, "path": path, "album": source_title,
            "album_artist": "Various Artists", "artist": solo if index == 0 else f"Other Voice {token}",
            "title": "Clean Signal (feat. Featured Voice)" if index == 0 else "Other Signal",
            "year": 2026, "release_date": "2026", "cover_path": source_cover,
            "cover_revision": "source-cover", "cover_selection_origin": "user",
            "cover_selection_provenance": "explicit",
        }
    selected_path = next(iter(previous))
    updated_path = f"C:/__structural_owner__/{token}/renamed/1.flac"
    if selected_has_guest:
        previous[selected_path]["album_artist"] = solo
        previous[selected_path]["artist"] = f"{solo} feat. Featured Voice"
    updated = {
        selected_path: {
            **previous[selected_path],
            "path": updated_path,
            **({"album": f"Split Credits {token}"} if changed_field == "album"
               else {"year": 2030, "release_date": "2030"}),
        },
    }
    connection = psycopg.connect(database_url)
    try:
        proxy = _CommitSuppressingConnection(connection)
        config = {"ALBUM_HAVEN_APP_DATABASE_URL": database_url}
        adapter = PostgresScanCacheAdapter(config, connect=lambda _url: proxy)
        projection = _structural_destination_album_projection(
            adapter._build_albums, updated, frozenset({changed_field}), set(),
        )
        assert projection.album_artist == solo
        library_id = connection.execute(
            """select libraries.id from app.bootstrap_owners owners
               join library.libraries libraries on libraries.owner_account_id=owners.account_id
               where owners.owner_key='local-bootstrap-owner'
                 and libraries.name='Local Library' and libraries.library_kind='local'"""
        ).fetchone()[0]
        root_id = connection.execute(
            """insert into library.library_roots
               (library_id,root_path,root_kind,is_active,metadata)
               values(%s,%s,'main_library',true,%s::jsonb) returning id""",
            (library_id, f"C:/__structural_owner__/{token}",
             json.dumps({"root_id": f"structural-owner-{token}"})),
        ).fetchone()[0]
        source_artist = connection.execute(
            """insert into library.local_artists(library_id,artist_key,name,metadata)
               values(%s,%s,%s,'{}'::jsonb) returning id""",
            (library_id, f"mixed-owner-{token}", "Various Artists"),
        ).fetchone()[0]
        source_metadata = {
            "album_artist": "Various Artists", "artists": ["Various Artists"],
            "is_compilation": True, "owner_note": token, "release_date": "2026",
            "cover_revision": "source-cover", "cover_selection_origin": "user",
            "cover_selection_provenance": "explicit",
        }
        source_id = connection.execute(
            """insert into library.local_albums
               (library_id,artist_id,album_key,title,release_year,cover_path,metadata)
               values(%s,%s,%s,%s,2026,%s,%s::jsonb) returning id""",
            (library_id, source_artist, f"mixed-source-{token}", source_title,
             source_cover, json.dumps(source_metadata)),
        ).fetchone()[0]
        source_credits = {("Various Artists", "owner"),
                          (solo, "featured_track_artist"),
                          (f"Other Voice {token}", "featured_member")}
        if selected_has_guest:
            source_credits.add(("Featured Voice", "featured_track_artist"))
        for name, kind in source_credits:
            artist_id = source_artist if name == "Various Artists" else connection.execute(
                """insert into library.local_artists(library_id,artist_key,name,metadata)
                   values(%s,%s,%s,'{}'::jsonb)
                   on conflict(library_id,artist_key) do update set name=excluded.name returning id""",
                (library_id, name.casefold(), name),
            ).fetchone()[0]
            connection.execute(
                """insert into library.local_album_featured_artists
                   (library_id,album_id,artist_id,featured_kind,metadata)
                   values(%s,%s,%s,%s,'{"source":"runtime_scan_cache"}'::jsonb)""",
                (library_id, source_id, artist_id, kind),
            )
        existing_id = None
        if existing_destination:
            destination_artist = connection.execute(
                """insert into library.local_artists(library_id,artist_key,name,metadata)
                   values(%s,%s,%s,'{}'::jsonb)
                   on conflict(library_id,artist_key) do update set name=excluded.name returning id""",
                (library_id, solo.casefold(), solo),
            ).fetchone()[0]
            existing_id = connection.execute(
                """insert into library.local_albums
                   (library_id,artist_id,album_key,title,release_year,cover_path,metadata)
                   values(%s,%s,%s,%s,%s,%s,%s::jsonb) returning id""",
                (library_id, destination_artist, projection.key, projection.name, projection.year,
                 destination_cover, json.dumps({"album_artist": solo, "artists": [solo],
                     "owner_note": "destination", "cover_revision": "destination-cover",
                     "cover_selection_origin": "user", "cover_selection_provenance": "explicit"})),
            ).fetchone()[0]
            connection.execute(
                """insert into library.local_album_featured_artists
                   (library_id,album_id,artist_id,featured_kind,metadata)
                   values(%s,%s,%s,'owner','{"source":"runtime_scan_cache"}'::jsonb)""",
                (library_id, existing_id, destination_artist),
            )
        track_ids = []
        for index, (path, entry) in enumerate(previous.items()):
            track_id = connection.execute(
                """insert into library.local_tracks
                   (library_id,album_id,artist_id,track_key,title,track_number,metadata)
                   values(%s,%s,%s,%s,%s,%s,%s::jsonb) returning id""",
                (library_id, source_id, source_artist, f"split-track-{token}-{index}",
                 entry["title"], index + 1, json.dumps({"artist": entry["artist"], "album": source_title})),
            ).fetchone()[0]
            track_ids.append(track_id)
            connection.execute(
                """insert into library.local_track_files(track_id,library_root_id,private_path,metadata)
                   values(%s,%s,%s,jsonb_build_object('scan_cache',jsonb_build_object(
                     'source','scan_cache','stale',false,'file_entry',%s::jsonb)))""",
                (track_id, root_id, path, json.dumps(entry)),
            )
        unrelated_artist_id = connection.execute(
            """insert into library.local_artists(library_id,artist_key,name,metadata)
               values(%s,%s,%s,'{}'::jsonb) returning id""",
            (library_id, unrelated_artist.casefold(), unrelated_artist),
        ).fetchone()[0]
        unrelated_key = f"{unrelated_artist.casefold()}::unrelated album"
        unrelated_album_id = connection.execute(
            """insert into library.local_albums
               (library_id,artist_id,album_key,title,release_year,metadata)
               values(%s,%s,%s,'Unrelated Album',2026,%s::jsonb) returning id""",
            (library_id, unrelated_artist_id, unrelated_key,
             json.dumps({"album_artist": unrelated_artist})),
        ).fetchone()[0]
        connection.execute(
            """insert into library.local_album_featured_artists
               (library_id,album_id,artist_id,featured_kind,metadata)
               values(%s,%s,%s,'owner','{"source":"runtime_scan_cache"}'::jsonb)""",
            (library_id, unrelated_album_id, unrelated_artist_id),
        )
        unrelated_track_id = connection.execute(
            """insert into library.local_tracks
               (library_id,album_id,artist_id,track_key,title,track_number,metadata)
               values(%s,%s,%s,%s,'Untouched Track',1,%s::jsonb) returning id""",
            (library_id, unrelated_album_id, unrelated_artist_id, f"unrelated-{token}",
             json.dumps({"artist": unrelated_artist, "album": "Unrelated Album"})),
        ).fetchone()[0]
        unrelated_entry = {
            **next(iter(previous.values())),
            "path": f"C:/__structural_owner__/{token}/unrelated/01.flac",
            "album": "Unrelated Album", "artist": unrelated_artist,
            "album_artist": unrelated_artist, "title": "Untouched Track",
        }
        connection.execute(
            """insert into library.local_track_files(track_id,library_root_id,private_path,metadata)
               values(%s,%s,%s,jsonb_build_object('scan_cache',jsonb_build_object(
                 'source','scan_cache','stale',false,'file_entry',%s::jsonb)))""",
            (unrelated_track_id, root_id, unrelated_entry["path"], json.dumps(unrelated_entry)),
        )
        _publish_full_relation_baseline(connection, config)
        gallery_projection_postgres.initialize_gallery_membership(config)

        def unrelated_projection_rows():
            return {
                "facts": connection.execute(
                    "select to_jsonb(fact) from library.local_relation_album_facts fact where album_id=%s",
                    (unrelated_album_id,),
                ).fetchall(),
                "relations": connection.execute(
                    """select to_jsonb(entry) from library.local_relation_projection_entries entry
                       where library_id=%s and artist_names @> %s::text[] order by section,entry_key""",
                    (library_id, [unrelated_artist]),
                ).fetchall(),
                "search": connection.execute(
                    """select to_jsonb(entry) from library.local_artist_search_projection entry
                       where library_id=%s and normalized_artist_key=%s""",
                    (library_id, unrelated_artist.casefold()),
                ).fetchall(),
                "gallery": connection.execute(
                    """select to_jsonb(entry) from library.gallery_membership_entries entry
                       where library_id=%s and payload ->> 'artist_name'=%s order by scope_key,album_key""",
                    (library_id, unrelated_artist),
                ).fetchall(),
                "gallery_artist": connection.execute(
                    """select to_jsonb(artist) from library.gallery_membership_artists artist
                       where library_id=%s and artist_name=%s order by scope_key""",
                    (library_id, unrelated_artist),
                ).fetchall(),
            }

        unrelated_before = unrelated_projection_rows()
        assert all(unrelated_before.values()), "The control must exist in every normal projection."

        def unexpected_global_work(*_args, **_kwargs):
            pytest.fail("one-album mutation must not rebuild or round-trip full-library projections")

        for name in (
            "_load_scan_snapshot_sql", "_save_scan_snapshot_sql", "load_relation_source_rows_sql",
            "replace_artist_family_projection_in_transaction",
            "replace_artist_search_projection_in_transaction",
        ):
            monkeypatch.setattr(persistence, name, unexpected_global_work)
        result = adapter.persist_structural_tag_edit(
            changed_paths={selected_path}, previous_file_entries=previous,
            updated_file_entries=updated, changed_field_names={changed_field},
            rebuild_relation_projection=True,
            commit_guard=lambda _commit: None,
        )
        assert unrelated_projection_rows() == unrelated_before
        selected_private_path = connection.execute(
            "select private_path from library.local_track_files where track_id = %s",
            (track_ids[0],),
        ).fetchone()[0]
        assert selected_private_path == updated_path

        destination = connection.execute(
            """select albums.id,artists.name,albums.metadata,albums.release_year
               from library.local_albums albums
               join library.local_artists artists on artists.id=albums.artist_id
               where albums.id=%s""", (result["destination_album_id"],),
        ).fetchone()
        assert destination[1] == solo
        assert destination[2]["album_artist"] == solo
        assert destination[3] == (2030 if changed_field == "year" else 2026)
        if existing_destination:
            assert destination[0] == existing_id
            assert destination[2]["owner_note"] == "destination"
        else:
            assert destination[2]["owner_note"] == token
        source_after = connection.execute(
            "select artist_id,metadata,release_year from library.local_albums where id=%s", (source_id,),
        ).fetchone()
        assert source_after == (source_artist, source_metadata, 2026)
        credits_sql = """select artists.name,credits.featured_kind
                         from library.local_album_featured_artists credits
                         join library.local_artists artists on artists.id=credits.artist_id
                         where credits.album_id=%s"""
        assert set(connection.execute(credits_sql, (source_id,)).fetchall()) == source_credits
        if not existing_destination:
            expected_credits = {(solo, "owner")}
            if selected_has_guest:
                expected_credits.add(("Featured Voice", "featured_track_artist"))
            assert set(connection.execute(credits_sql, (destination[0],)).fetchall()) == expected_credits
            assert destination[2]["featured_artists"] == (["Featured Voice"] if selected_has_guest else [])
        persisted = connection.execute(
            """select private_path,metadata #> '{scan_cache,file_entry}'
               from library.local_track_files where track_id=any(%s)""", (track_ids,),
        ).fetchall()
        for path, entry in persisted:
            expected = updated[selected_path] if path == updated_path else previous[path]
            for field in ("artist", "album_artist", "title", "album", "year", "release_date"):
                assert entry[field] == expected[field]
        repository = PostgresLibraryBrowseRepository(config, connect=lambda _url: proxy)
        details = repository.build_album_detail_payload(projection.key)
        assert details["track_rows"][0]["secondary_artist"] == "feat. Featured Voice"
        assert connection.execute(
            "select album_id from library.local_tracks where id=%s", (track_ids[1],),
        ).fetchone()[0] == source_id
        assert connection.execute(
            "select cover_path from library.local_albums where id=%s", (source_id,),
        ).fetchone()[0] == source_cover
        assert connection.execute(
            """select cover_path,metadata ->> 'cover_selection_origin',
                      metadata ->> 'cover_selection_provenance'
               from library.local_albums where id=%s""",
            (destination[0],),
        ).fetchone() == (
            destination_cover if existing_destination else source_cover, "user", "explicit",
        )
        visible_keys = {
            row[0] for row in connection.execute(
                """select distinct album_key from library.gallery_membership_entries
                   where library_id=%s and album_key=any(%s)""",
                (library_id, [f"mixed-source-{token}", projection.key]),
            ).fetchall()
        }
        assert visible_keys == {f"mixed-source-{token}", projection.key}
        lineage = AlbumIdentityLineageRepository(config, connect=lambda _url: proxy)
        resolved = lineage.resolve(
            album_id=source_id, album_key=f"mixed-source-{token}",
            track_paths={updated_path},
        )
        assert resolved["status"] == "resolved"
        assert resolved["album"]["album_id"] == destination[0]
    finally:
        connection.rollback()
        connection.close()
        isolatedPostgres.reset_application_tables(_ISOLATED_SETUP_DATABASE_URL)


@pytest.mark.parametrize("canonical_holds_track", [True, False], ids=["with-track", "empty"])
def test_live_postgres_partial_album_move_cover_sync_uses_reconciled_owner(canonical_holds_track):
    """The save names the album its merge kept, with that album's cover: the older album of the same identity when
    it holds a track, else the album the save wrote (an album with no track holds no identity)."""
    database_url = _isolated_runtime_database_url_or_skip()
    if not _ISOLATED_SETUP_DATABASE_URL:
        pytest.skip("Isolated setup required for cover reconciliation contract.")
    isolatedPostgres.prepare_isolated_database(
        _ISOLATED_SETUP_DATABASE_URL,
        database_url,
    )
    from music_app.services.scan_cache_persistence import (
        PostgresScanCacheAdapter,
        _structural_destination_album_projection,
    )

    token = uuid4().hex
    artist = f"Cover Reconciliation Artist {token}"
    source_title = f"Source Album {token}"
    destination_title = f"Canonical Album {token}"
    paths = [
        f"C:/__cover_reconciliation__/{token}/01 Selected.flac",
        f"C:/__cover_reconciliation__/{token}/02 Remaining.flac",
    ]
    source_cover_path = f"C:/__cover_reconciliation__/{token}/source.jpg"
    canonical_cover_path = f"C:/__cover_reconciliation__/{token}/canonical.jpg"
    previous = {
        path: {
            "path": path,
            "album": source_title,
            "album_artist": artist,
            "artist": artist,
            "title": f"Track {index}",
            "track_number": str(index),
            "disc_number": "1",
            "year": 2026,
            "release_date": "2026",
            "mtime": 1000.0 + index,
            "size": 2000 + index,
            "cover_path": source_cover_path,
            "cover_revision": "source-revision",
            "cover_selection_origin": "automatic",
            "cover_selection_provenance": "provider",
        }
        for index, path in enumerate(paths, start=1)
    }
    selected_path = paths[0]
    updated = {
        selected_path: {
            **previous[selected_path],
            "album": destination_title,
        }
    }

    connection = psycopg.connect(database_url)
    try:
        proxy = _CommitSuppressingConnection(connection)
        adapter = PostgresScanCacheAdapter(
            {"ALBUM_HAVEN_APP_DATABASE_URL": database_url},
            connect=lambda _url: proxy,
        )
        separate_release_key = f"{artist.casefold()}::{destination_title.casefold()}"
        destination_projection = _structural_destination_album_projection(
            adapter._build_albums,
            updated,
            frozenset({"album"}),
            {separate_release_key},
        )
        edited_destination_key = destination_projection.key
        canonical_album_key = (
            separate_release_key
            if edited_destination_key != separate_release_key
            else f"{separate_release_key}::year::2026"
        )
        library_id = connection.execute(
            """select libraries.id
               from app.bootstrap_owners owners
               join library.libraries libraries
                 on libraries.owner_account_id = owners.account_id
              where owners.owner_key = 'local-bootstrap-owner'
                and libraries.name = 'Local Library'
                and libraries.library_kind = 'local'"""
        ).fetchone()[0]
        library_root_id = connection.execute(
            """insert into library.library_roots
                       (library_id, root_path, root_kind, is_active, metadata)
                values (%s, %s, 'main_library', true, %s::jsonb)
                returning id""",
            (
                library_id,
                f"C:/__cover_reconciliation__/{token}",
                json.dumps({"root_id": f"cover-reconciliation-{token}"}),
            ),
        ).fetchone()[0]
        artist_id = connection.execute(
            """insert into library.local_artists
                       (library_id, artist_key, name, metadata)
                values (%s, %s, %s, '{}'::jsonb)
                returning id""",
            (library_id, artist.casefold(), artist),
        ).fetchone()[0]
        connection.execute(
            """insert into library.separate_releases (library_id, release_key)
                values (%s, %s)""",
            (library_id, separate_release_key),
        )
        source_album_id = connection.execute(
            """insert into library.local_albums
                       (library_id, artist_id, album_key, title, release_year,
                        cover_path, metadata)
                values (%s, %s, %s, %s, 2026, %s, %s::jsonb)
                returning id""",
            (
                library_id,
                artist_id,
                f"source-{token}",
                source_title,
                source_cover_path,
                json.dumps(
                    {
                        "album_artist": artist,
                        "release_date": "2026",
                        "cover_revision": "source-revision",
                        "cover_selection_origin": "automatic",
                        "cover_selection_provenance": "provider",
                    }
                ),
            ),
        ).fetchone()[0]
        canonical_album_id = connection.execute(
            """insert into library.local_albums
                       (library_id, artist_id, album_key, title, release_year,
                        cover_path, metadata)
                values (%s, %s, %s, %s, 2026, %s, %s::jsonb)
                returning id""",
            (
                library_id,
                artist_id,
                canonical_album_key,
                destination_title,
                canonical_cover_path,
                json.dumps(
                    {
                        "album_artist": artist,
                        "release_date": "2026",
                        "cover_revision": "canonical-revision",
                        "cover_selection_origin": "user",
                        "cover_selection_provenance": "explicit",
                    }
                ),
            ),
        ).fetchone()[0]
        edited_destination_id = connection.execute(
            """insert into library.local_albums
                       (library_id, artist_id, album_key, title, release_year,
                        cover_path, metadata)
                values (%s, %s, %s, %s, 2026, %s, %s::jsonb)
                returning id""",
            (
                library_id,
                artist_id,
                edited_destination_key,
                destination_title,
                source_cover_path,
                json.dumps(
                    {
                        "album_artist": artist,
                        "release_date": "2026",
                        "cover_revision": "source-revision",
                        "cover_selection_origin": "automatic",
                        "cover_selection_provenance": "provider",
                    }
                ),
            ),
        ).fetchone()[0]
        for index, (path, entry) in enumerate(previous.items(), start=1):
            track_id = connection.execute(
                """insert into library.local_tracks
                           (library_id, album_id, artist_id, track_key, title,
                            track_number, metadata)
                    values (%s, %s, %s, %s, %s, %s, %s::jsonb)
                    returning id""",
                (
                    library_id,
                    source_album_id,
                    artist_id,
                    f"cover-reconciliation-{token}-{index}",
                    entry["title"],
                    index,
                    json.dumps({"album": source_title, "artist": artist}),
                ),
            ).fetchone()[0]
            connection.execute(
                """insert into library.local_track_files
                           (track_id, library_root_id, private_path, metadata)
                    values (%s, %s, %s, jsonb_build_object(
                        'scan_cache', jsonb_build_object(
                            'source', 'scan_cache',
                            'stale', false,
                            'file_entry', %s::jsonb
                        )
                    ))""",
                (track_id, library_root_id, path, json.dumps(entry)),
            )

        if canonical_holds_track:
            canonical_path = f"C:/__cover_reconciliation__/{token}/03 Canonical.flac"
            canonical_track_id = connection.execute(
                """insert into library.local_tracks
                           (library_id, album_id, artist_id, track_key, title, track_number, metadata)
                    values (%s, %s, %s, %s, 'Track 3', 3, %s::jsonb)
                    returning id""",
                (library_id, canonical_album_id, artist_id, f"cover-reconciliation-{token}-3",
                 json.dumps({"album": destination_title, "artist": artist})),
            ).fetchone()[0]
            connection.execute(
                """insert into library.local_track_files (track_id, library_root_id, private_path, metadata)
                    values (%s, %s, %s, jsonb_build_object('scan_cache', jsonb_build_object(
                        'source', 'scan_cache', 'stale', false, 'file_entry', %s::jsonb)))""",
                (canonical_track_id, library_root_id, canonical_path, json.dumps({
                    **previous[selected_path], "path": canonical_path, "album": destination_title,
                    "title": "Track 3", "track_number": "3", "cover_path": canonical_cover_path,
                    "cover_revision": "canonical-revision", "cover_selection_origin": "user",
                    "cover_selection_provenance": "explicit",
                })),
            )
        kept_album_id, *kept_cover = (
            (canonical_album_id, canonical_cover_path, "canonical-revision", "user", "explicit")
            if canonical_holds_track
            else (edited_destination_id, source_cover_path, "source-revision", "automatic", "provider")
        )
        result = adapter.persist_structural_tag_edit(
            changed_paths={selected_path},
            previous_file_entries=previous,
            updated_file_entries=updated,
            changed_field_names={"album"},
        )

        # The save wrote the edited destination; the merge then keeps one album of that identity.
        assert edited_destination_id != canonical_album_id
        assert result["destination_album_id"] == kept_album_id
        owner_id, owner_cover_path, owner_origin, owner_provenance, file_entry = (
            connection.execute(
                """select tracks.album_id,
                          albums.cover_path,
                          albums.metadata ->> 'cover_selection_origin',
                          albums.metadata ->> 'cover_selection_provenance',
                          files.metadata #> '{scan_cache,file_entry}'
                 from library.local_track_files files
                 join library.local_tracks tracks on tracks.id = files.track_id
                 join library.local_albums albums on albums.id = tracks.album_id
                where files.private_path = %s""",
                (selected_path,),
            ).fetchone()
        )
        assert owner_id == kept_album_id
        assert [owner_cover_path, owner_origin, owner_provenance] == [kept_cover[0], *kept_cover[2:]]
        assert [file_entry[field] for field in (
            "cover_path", "cover_revision", "cover_selection_origin", "cover_selection_provenance",
        )] == kept_cover
    finally:
        connection.rollback()
        connection.close()


def test_live_postgres_blank_album_restore_preserves_mixed_track_identity_and_atomicity(monkeypatch):
    # This test owns an uncommitted outer fixture transaction; no background
    # worker may reuse its borrowed connection after the assertion scope exits.
    monkeypatch.setattr("music_app.services.gallery_projection_postgres._schedule_gallery_projection_refresh",
                        lambda *_args, **_kwargs: None)
    database_url = _isolated_runtime_database_url_or_skip()
    if not _ISOLATED_SETUP_DATABASE_URL:
        pytest.skip("ALBUM_HAVEN_SCAN_PERFORMANCE_SETUP_DATABASE_URL is required for isolated setup.")
    isolatedPostgres.prepare_isolated_database(_ISOLATED_SETUP_DATABASE_URL, database_url)
    token = uuid4().hex
    artist_name = f"Codex Restore Artist {token}"
    destination_album = f"Codex Restore Album {token}"
    paths = [
        f"C:/__codex_restore__/{token}/01 Attached.flac",
        f"C:/__codex_restore__/{token}/02 Detached.flac",
    ]
    track_keys = [
        f"codex-restore-attached-{token}",
        f"codex-restore-detached-{token}",
    ]
    previous = {
        path: {
            "path": path,
            "mtime": 1000.0 + index,
            "size": 2000 + index,
            "album": "",
            "album_artist": artist_name,
            "artist": artist_name,
            "title": title,
            "track_number": str(index),
            "disc_number": "1",
            "duration_seconds": 180 + index,
            "track_key": track_keys[index - 1],
        }
        for index, (path, title) in enumerate(
            zip(paths, ("Attached", "Detached"), strict=True),
            start=1,
        )
    }
    updated = {
        path: {
            **entry,
            "album": destination_album,
            "mtime": float(entry["mtime"]) + 100.0,
            "size": int(entry["size"]) + 100,
        }
        for path, entry in previous.items()
    }

    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    connection = psycopg.connect(database_url)
    try:
        library_row = connection.execute(
            """
            select library.libraries.id,
                   coalesce(
                     nullif(
                       library.libraries.metadata ->> 'inventory_mutation_revision',
                       ''
                     )::bigint,
                     0
                   )
            from app.bootstrap_owners
            join library.libraries
              on library.libraries.owner_account_id = app.bootstrap_owners.account_id
             and library.libraries.name = 'Local Library'
             and library.libraries.library_kind = 'local'
            where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
            limit 1
            """
        ).fetchone()
        assert library_row is not None
        library_id, initial_revision = library_row
        artist_id = connection.execute(
            """
            insert into library.local_artists (library_id, artist_key, name, metadata)
            values (%s, %s, %s, '{}'::jsonb)
            returning id
            """,
            (library_id, f"codex-restore-artist-{token}", artist_name),
        ).fetchone()[0]
        source_album_id = connection.execute(
            """
            insert into library.local_albums (
              library_id, artist_id, album_key, title, metadata
            )
            values (%s, %s, %s, %s, '{}'::jsonb)
            returning id
            """,
            (
                library_id,
                artist_id,
                f"codex-restore-source-{token}",
                f"Codex Blank Source {token}",
            ),
        ).fetchone()[0]

        track_ids = []
        track_file_ids = []
        for index, path in enumerate(paths):
            track_id = connection.execute(
                """
                insert into library.local_tracks (
                  library_id, album_id, artist_id, track_key, title, track_number, metadata
                )
                values (%s, %s, %s, %s, %s, %s, %s::jsonb)
                returning id
                """,
                (
                    library_id,
                    source_album_id if index == 0 else None,
                    artist_id,
                    track_keys[index],
                    previous[path]["title"],
                    index + 1,
                    json.dumps({"album": "", "preserved": token}),
                ),
            ).fetchone()[0]
            track_file_id = connection.execute(
                """
                insert into library.local_track_files (
                  track_id, private_path, metadata
                )
                values (
                  %s,
                  %s,
                  jsonb_build_object(
                    'scan_cache',
                    jsonb_build_object(
                      'source', 'scan_cache',
                      'stale', false,
                      'file_entry', %s::jsonb
                    )
                  )
                )
                returning id
                """,
                (track_id, path, json.dumps(previous[path])),
            ).fetchone()[0]
            track_ids.append(track_id)
            track_file_ids.append(track_file_id)

        proxy = _CommitSuppressingConnection(connection)
        adapter = PostgresScanCacheAdapter(
            {"ALBUM_HAVEN_APP_DATABASE_URL": database_url},
            connect=lambda _url: proxy,
        )
        result = adapter.persist_structural_tag_edit(
            changed_paths=set(paths),
            previous_file_entries=previous,
            updated_file_entries=updated,
            changed_field_names={"album"},
            commit_guard=lambda _commit: None,
        )
        destination_album_id = int(result["destination_album_id"])
        assert destination_album_id > 0
        assert result["track_rows_updated"] == 2
        assert result["track_file_rows_updated"] == 2

        tracks, track_files = _live_restore_rows(
            connection,
            track_ids=track_ids,
            track_file_ids=track_file_ids,
        )
        assert [row[0] for row in tracks] == sorted(track_ids)
        assert {row[1] for row in tracks} == set(track_keys)
        assert {row[2] for row in tracks} == {destination_album_id}
        assert all(row[3].get("album") == destination_album for row in tracks)
        assert all("mtime" not in row[3] and "size" not in row[3] for row in tracks)
        assert [row[0] for row in track_files] == sorted(track_file_ids)
        assert {row[1] for row in track_files} == set(track_ids)
        assert {row[2] for row in track_files} == set(paths)
        for row in track_files:
            file_entry = row[3]["scan_cache"]["file_entry"]
            expected = updated[row[2]]
            assert file_entry["album"] == destination_album
            assert float(file_entry["mtime"]) == expected["mtime"]
            assert int(file_entry["size"]) == expected["size"]
        assert connection.execute(
            """
            select count(*)
            from library.local_tracks
            where library_id = %s
              and (track_key = any(%s) or id = any(%s))
            """,
            (library_id, track_keys, track_ids),
        ).fetchone()[0] == 2
        successful_revision = connection.execute(
            """
            select coalesce(
              nullif(metadata ->> 'inventory_mutation_revision', '')::bigint,
              0
            )
            from library.libraries
            where id = %s
            """,
            (library_id,),
        ).fetchone()[0]
        # Attached and detached inputs use two scoped mutation groups in one transaction.
        assert successful_revision == initial_revision + 2
        assert result["inventory_mutation_revision"] == successful_revision

        rows_before_failure = _live_restore_rows(
            connection,
            track_ids=track_ids,
            track_file_ids=track_file_ids,
        )
        missing_path = f"C:/__codex_restore__/{token}/03 Missing.flac"
        missing_previous = {
            **previous,
            missing_path: {
                **previous[paths[1]],
                "path": missing_path,
                "title": "Missing",
                "track_key": f"codex-restore-missing-{token}",
            },
        }
        missing_updated = {
            **updated,
            missing_path: {
                **missing_previous[missing_path],
                "album": destination_album,
                "mtime": 1200.0,
                "size": 2300,
            },
        }
        with pytest.raises(RuntimeError, match="complete album inventory"):
            adapter.persist_structural_tag_edit(
                changed_paths=set(missing_updated),
                previous_file_entries=missing_previous,
                updated_file_entries=missing_updated,
                changed_field_names={"album"},
                commit_guard=lambda _commit: None,
            )
        assert _live_restore_rows(
            connection,
            track_ids=track_ids,
            track_file_ids=track_file_ids,
        ) == rows_before_failure
        assert connection.execute(
            """
            select coalesce(
              nullif(metadata ->> 'inventory_mutation_revision', '')::bigint,
              0
            )
            from library.libraries
            where id = %s
            """,
            (library_id,),
        ).fetchone()[0] == successful_revision
    finally:
        connection.rollback()
        connection.close()
        isolatedPostgres.reset_application_tables(_ISOLATED_SETUP_DATABASE_URL)


def test_postgres_album_split_reuses_legacy_key_with_same_release_identity(
    monkeypatch,
):
    paths, previous, updated = _year_entries(year=2000)
    selected_path = paths[0]
    result_row = _successful_result(path_count=1)
    result_row["source_album_track_file_count"] = 2
    connection = StructuralTagEditConnection(result_row)
    adapter = _adapter(monkeypatch, connection)

    adapter.persist_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"year"},
    )

    mutation_sql, mutation_params = next(
        (sql, params)
        for sql, params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    normalized_sql = _normalized_sql(mutation_sql)
    # The same-release match is a keyed lookup by the source's artist (locked_album_ids), then locked by id.
    locked_album_scope = normalized_sql.split(
        "locked_album_ids as materialized (", 1
    )[1].split("existing_destination_album as materialized", 1)[0]
    copied_ratings = normalized_sql.split(
        "copied_album_ratings as (", 1
    )[1].split("copied_featured_artists as (", 1)[0]

    assert mutation_params["destination_album_key"].endswith("::year::2000")
    assert mutation_params["destination_release_year"] == 2000
    assert mutation_params["destination_edition"] == ""
    assert mutation_params["updates_release_year"] is True
    # The saved artist owns the destination, so the same-release lookup is keyed by it, not the source's.
    assert "keyed.artist_id = destination_artist.id" in locked_album_scope
    assert "source_album_identity.artist_id" not in locked_album_scope
    assert (
        "keyed.release_year is not distinct from "
        "case when %(updates_release_year)s::boolean "
        "then %(destination_release_year)s "
        "else source_album_identity.release_year end"
    ) in locked_album_scope
    assert "keyed.metadata ->> 'edition'" in locked_album_scope
    assert "join library.local_albums on library.local_albums.id = locked_album_ids.id" in locked_album_scope
    assert "destination_album.album_key" in copied_ratings


def test_postgres_year_split_uses_year_identity_and_persists_only_selected_file_year(
    monkeypatch,
):
    paths, previous, updated = _year_entries()
    selected_path = paths[0]
    result_row = _successful_result(path_count=1)
    result_row["source_album_track_file_count"] = 2
    connection = StructuralTagEditConnection(result_row)
    adapter = _adapter(monkeypatch, connection)

    result = adapter.persist_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"year"},
    )

    assert result["album_rows_updated"] == 1
    mutation_sql, mutation_params = next(
        (sql, params)
        for sql, params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    normalized_sql = _normalized_sql(mutation_sql)
    assert mutation_params["destination_album_key"].endswith("::year::2014")
    assert mutation_params["destination_album_title"] == "Old Album"
    assert mutation_params["destination_release_year"] == 2014
    assert mutation_params["destination_release_date"] == "2014"
    assert mutation_params["updates_release_year"] is True
    assert mutation_params["input_rows"] == [
        {
            "private_path": selected_path,
            "track_artist_key": "artist",
            "track_artist_name": "Artist",
            "file_entry": {"release_date": "2014", "year": 2014},
        }
    ]
    inserted_destination = normalized_sql.split(
        "inserted_destination_album as (", 1
    )[1].split("destination_album as materialized", 1)[0]
    renamed_source = normalized_sql.split(
        "renamed_source_album as (", 1
    )[1].split("inserted_destination_album as (", 1)[0]
    assert "%(destination_release_year)s" in inserted_destination
    assert "%(destination_release_date)s" in inserted_destination
    assert "then %(destination_release_year)s" in renamed_source
    assert "%(destination_release_date)s" in renamed_source
    assert (
        "(select input_path_count from selection_scope) = "
        "( select count(*) from source_album_track_files"
    ) in renamed_source


def test_postgres_year_split_prevalidation_uses_year_destination_identity(
    monkeypatch,
):
    paths, previous, updated = _year_entries()
    selected_path = paths[0]
    result_row = _successful_result(path_count=1)
    result_row["source_album_track_file_count"] = 2
    connection = StructuralTagEditConnection(result_row)
    adapter = _adapter(monkeypatch, connection)

    adapter.validate_structural_tag_edit(
        changed_paths={selected_path},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"year"},
    )

    _validation_sql, validation_params = next(
        (sql, params)
        for sql, params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    assert validation_params["destination_album_key"].endswith("::year::2014")


@pytest.mark.parametrize("source_still_holds_tracks", [False, True])
def test_structural_edit_reports_the_source_album_it_emptied_as_retired(monkeypatch, source_still_holds_tracks):
    # EDIT-TAGS-REMIX-01: an album joined into another is gone from the library; the save names it so open
    # pages drop its card instead of keeping it beside the album it joined.
    _paths, previous, updated = _entries()

    class EmptiedSourceConnection(StructuralTagEditConnection):
        def execute(self, sql, params=None):
            if "from unnest(%(album_ids)s::bigint[]) as candidate(album_id)" in _normalized_sql(sql):
                self.executed.append((sql, params))
                # The same read keeps where the songs came from, for an album that still holds songs.
                assert params == {"album_ids": [17], "origin_album_ids": [17, 17],
                                  "origin_new_album_ids": [41, 41], "origin_paths": [
                                      "C:/Music/Artist/Old Album/01 First.flac",
                                      "C:/Music/Artist/Old Album/02 Second.flac"]}
                return FakeCursor([] if source_still_holds_tracks else [{"album_id": 17}])
            return super().execute(sql, params)

    connection = EmptiedSourceConnection({
        **_successful_result(),
        "source_album_id": 17,
        "source_album_key": "artist::old album::year::2005",
    })

    result = _persist_album_rename(_adapter(monkeypatch, connection), previous, updated,
                                   commit_guard=lambda commit: commit())

    assert result["source_album_key"] == "artist::old album::year::2005"
    if source_still_holds_tracks:
        assert "retired_album_keys" not in result
    else:
        assert result["retired_album_keys"] == ["artist::old album::year::2005"]
    retired_check = next(index for index, (sql, _params) in enumerate(connection.executed)
                         if "as candidate(album_id)" in _normalized_sql(sql))
    assert retired_check < connection.commit_executed_counts[0], "judged inside the save's transaction"


class _SeparateReleaseConnection(StructuralTagEditConnection):
    """A library where the edited album's release family is marked separate."""

    def execute(self, sql, params=None):
        normalized_sql = _normalized_sql(sql)
        if "select library.separate_releases.release_key" in normalized_sql:
            self.executed.append((sql, params))
            return FakeCursor([{"release_key": "artist::old album"}])
        return super().execute(sql, params)


def test_postgres_separate_release_whole_album_year_edit_joins_the_album_of_that_year(monkeypatch):
    # EDIT-TAGS-REMIX-01: a separate release's whole album edited back to a year another album of the
    # same release already holds kept its own row (key "…::year::2005", year 2000), so the Gallery showed
    # several same-named cards of one year. The save joins the album of that year, as an album edit does,
    # and the cover guard reads the same destination.
    _paths, previous, updated = _year_entries(year=2000)
    connection = _SeparateReleaseConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)

    adapter.persist_structural_tag_edit(
        changed_paths=set(updated), previous_file_entries=previous,
        updated_file_entries=updated, changed_field_names={"year"},
    )

    mutation_sql, mutation_params = next(
        (sql, params) for sql, params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    assert mutation_params["destination_is_explicit_separate"] is True
    existing_destination = _normalized_sql(mutation_sql).split(
        "existing_destination_album as materialized (", 1
    )[1].split("validated_source_album as materialized", 1)[0]
    assert "destination_is_explicit_separate" not in existing_destination
    assert "%(destination_album_key)s" in existing_destination
    assert "then %(destination_release_year)s" in existing_destination
    guard_sql = next(
        sql for sql, _params in connection.executed
        if "as blocked_by_ordered_selection" in _normalized_sql(sql)
    )
    guard_destinations = _normalized_sql(guard_sql).split(
        "destination_albums as materialized (", 1
    )[1].split("locked_albums as materialized", 1)[0]
    assert "destination_is_explicit_separate" not in guard_destinations
    # The release's marker came from a year edit's split, not from the owner: the save may join.
    assert mutation_params["destination_is_owner_separate"] is False


class _OwnerSeparateReleaseConnection(StructuralTagEditConnection):
    """A library where the owner chose to keep the edited album's release separate."""

    def execute(self, sql, params=None):
        if "select library.separate_releases.release_key" in _normalized_sql(sql):
            self.executed.append((sql, params))
            return FakeCursor([{"release_key": "artist::old album", "source": "runtime_rule_state_adapter"}])
        return super().execute(sql, params)


def test_postgres_owner_separate_release_whole_album_year_edit_keeps_its_own_album(monkeypatch):
    # Main's owner-explicit separate-release memberships: a whole album's year edit in a release the owner
    # keeps separate joins no album, in the writer, its merge and the cover guard alike.
    _paths, previous, updated = _year_entries(year=2000)
    connection = _OwnerSeparateReleaseConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)

    adapter.persist_structural_tag_edit(
        changed_paths=set(updated), previous_file_entries=previous,
        updated_file_entries=updated, changed_field_names={"year"},
    )

    mutation_sql, mutation_params = next(
        (sql, params) for sql, params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    assert mutation_params["destination_is_owner_separate"] is True
    existing_destination = _normalized_sql(mutation_sql).split(
        "existing_destination_album as materialized (", 1
    )[1].split("validated_source_album as materialized", 1)[0]
    assert "and not ( %(destination_is_owner_separate)s::boolean" in existing_destination
    guard_sql, guard_params = next(
        (sql, params) for sql, params in connection.executed
        if "as blocked_by_ordered_selection" in _normalized_sql(sql)
    )
    assert guard_params["destination_is_owner_separate"] is True
    assert "not (%(destination_is_owner_separate)s::boolean" in _normalized_sql(guard_sql)


def test_live_postgres_separate_release_year_round_trip_keeps_one_album_per_year(monkeypatch):
    # EDIT-TAGS-REMIX-01, as saved on the owner's library: a separate release whose year-2000 album
    # has the bare key; part of it went to 2005 and is edited back to 2000 whole.
    database_url = _isolated_runtime_database_url_or_skip()
    if not _ISOLATED_SETUP_DATABASE_URL:
        pytest.skip("Isolated setup is required for the live identity contract.")
    from music_app.services import gallery_projection_postgres as gallery

    monkeypatch.setattr(gallery, "_schedule_gallery_projection_refresh", lambda config, **_options: None)
    isolatedPostgres.prepare_isolated_database(_ISOLATED_SETUP_DATABASE_URL, database_url)
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    token = uuid4().hex
    artist = f"Round Trip Artist {token}"
    title = f"Round Trip Release {token}"
    base_key = f"{artist.lower()}::{title.lower()}"
    connection = psycopg.connect(database_url)
    try:
        library_id = connection.execute(
            """select libraries.id from app.bootstrap_owners owners
               join library.libraries libraries on libraries.owner_account_id=owners.account_id
               where owners.owner_key='local-bootstrap-owner'
                 and libraries.name='Local Library' and libraries.library_kind='local'"""
        ).fetchone()[0]
        artist_id = connection.execute(
            """insert into library.local_artists(library_id,artist_key,name,metadata)
               values(%s,%s,%s,'{}'::jsonb) returning id""",
            (library_id, artist.lower(), artist),
        ).fetchone()[0]
        connection.execute(
            "insert into library.separate_releases(library_id,release_key) values(%s,%s)",
            (library_id, base_key),
        )
        album_ids = [
            connection.execute(
                """insert into library.local_albums
                   (library_id,artist_id,album_key,title,release_year,metadata)
                   values(%s,%s,%s,%s,%s,%s::jsonb) returning id""",
                (library_id, artist_id, key, title, year, json.dumps({"album_artist": artist})),
            ).fetchone()[0]
            for key, year in ((base_key, 2000), (f"{base_key}::year::2005", 2005))
        ]
        previous = {}
        track_ids = []
        for index in range(5):
            in_2005 = index >= 3
            track_ids.append(connection.execute(
                """insert into library.local_tracks
                   (library_id,album_id,artist_id,track_key,title,metadata)
                   values(%s,%s,%s,%s,%s,'{}'::jsonb) returning id""",
                (library_id, album_ids[1 if in_2005 else 0], artist_id,
                 f"round-trip-{token}-{index}", f"Track {index}"),
            ).fetchone()[0])
            path = f"C:/__codex_identity__/{token}/{index}.mp3"
            entry = {"path": path, "album_artist": artist, "artist": artist, "album": title,
                     "year": 2005 if in_2005 else 2000, "title": f"Track {index}",
                     "track_number": str(index + 1), "disc_number": "1", "mtime": 1.0, "size": 100}
            connection.execute(
                """insert into library.local_track_files(track_id,private_path,metadata)
                   values(%s,%s,jsonb_build_object('scan_cache',
                     jsonb_build_object('source','scan_cache','stale',false,'file_entry',%s::jsonb)))""",
                (track_ids[-1], path, json.dumps(entry)),
            )
            if in_2005:
                previous[path] = entry

        adapter = PostgresScanCacheAdapter(
            {"ALBUM_HAVEN_APP_DATABASE_URL": database_url},
            connect=lambda _url: _CommitSuppressingConnection(connection),
        )
        adapter.persist_structural_tag_edit(
            changed_paths=set(previous), previous_file_entries=previous,
            updated_file_entries={path: {**entry, "year": 2000, "mtime": 2.0} for path, entry in previous.items()},
            changed_field_names={"year"}, commit_guard=lambda _commit: None,
        )
        rows = connection.execute(
            """select albums.id, albums.release_year, count(tracks.id)
               from library.local_albums albums
               join library.local_tracks tracks on tracks.album_id=albums.id
               where albums.library_id=%s and albums.title=%s
               group by albums.id order by albums.id""",
            (library_id, title),
        ).fetchall()
        assert rows == [(album_ids[0], 2000, 5)]
        assert connection.execute(
            "select id from library.local_tracks where id=any(%s) order by id", (track_ids,),
        ).fetchall() == [(track_id,) for track_id in track_ids]
    finally:
        connection.rollback()
        connection.close()
        isolatedPostgres.reset_application_tables(_ISOLATED_SETUP_DATABASE_URL)


@pytest.mark.parametrize("holds_tracks", [False, True], ids=["empty", "with-tracks"])
def test_live_postgres_watcher_follows_a_year_key_only_to_an_album_that_holds_one(holds_tracks):
    # A watcher batch that builds a bare key follows the year-qualified key a scan created, so the album keeps
    # its row. An empty year row kept only for a cover task holds no album: following it would move the
    # bare-key album's tracks into it and change their album's id (owner, 2026-12-09).
    database_url = _isolated_runtime_database_url_or_skip()
    if not _ISOLATED_SETUP_DATABASE_URL:
        pytest.skip("Isolated setup is required for the live identity contract.")
    isolatedPostgres.prepare_isolated_database(_ISOLATED_SETUP_DATABASE_URL, database_url)
    from music_app.services.scan_cache_persistence import _follow_existing_year_split_album_keys

    token = uuid4().hex
    artist = f"Year Key Artist {token}"
    title = f"Year Key Album {token}"
    base_key = f"{artist.lower()}::{title.lower()}"
    connection = psycopg.connect(database_url)
    try:
        library_id = connection.execute(
            """select libraries.id from app.bootstrap_owners owners
               join library.libraries libraries on libraries.owner_account_id=owners.account_id
               where owners.owner_key='local-bootstrap-owner'
                 and libraries.name='Local Library' and libraries.library_kind='local'"""
        ).fetchone()[0]
        artist_id = connection.execute(
            """insert into library.local_artists(library_id,artist_key,name,metadata)
               values(%s,%s,%s,'{}'::jsonb) returning id""",
            (library_id, artist.lower(), artist),
        ).fetchone()[0]
        year_album_id = connection.execute(
            """insert into library.local_albums(library_id,artist_id,album_key,title,release_year,metadata)
               values(%s,%s,%s,%s,2000,%s::jsonb) returning id""",
            (library_id, artist_id, f"{base_key}::year::2000", title, json.dumps({"album_artist": artist})),
        ).fetchone()[0]
        if holds_tracks:
            connection.execute(
                """insert into library.local_tracks(library_id,album_id,artist_id,track_key,title,metadata)
                   values(%s,%s,%s,%s,'Track','{}'::jsonb)""",
                (library_id, year_album_id, artist_id, f"year-key-{token}"),
            )
        album_rows = [{"album_key": base_key, "release_year": 2000}]
        track_rows = [{"album_key": base_key}]

        _follow_existing_year_split_album_keys(
            connection.cursor(row_factory=dict_row),
            album_rows=album_rows, featured_artist_rows=[], track_rows=track_rows,
        )

        expected = f"{base_key}::year::2000" if holds_tracks else base_key
        assert [album_rows[0]["album_key"], track_rows[0]["album_key"]] == [expected, expected]
    finally:
        connection.rollback()
        connection.close()
        isolatedPostgres.reset_application_tables(_ISOLATED_SETUP_DATABASE_URL)


def test_live_postgres_tracks_moved_out_and_back_keep_the_album_id(monkeypatch):
    # Owner (2026-12-09, ДДТ "Ремиксы" on Sandbox1): the album id flipped on every save. Its separate
    # release keeps an older, track-less row under the bare release key, and the save's merge made that
    # empty row the album: two tracks went to another album and came back, and the nine that never
    # changed moved to a new id. A row without tracks or a user decision holds no album's identity.
    database_url = _isolated_runtime_database_url_or_skip()
    if not _ISOLATED_SETUP_DATABASE_URL:
        pytest.skip("Isolated setup is required for the live identity contract.")
    from music_app.services import gallery_projection_postgres as gallery

    monkeypatch.setattr(gallery, "_schedule_gallery_projection_refresh", lambda config, **_options: None)
    isolatedPostgres.prepare_isolated_database(_ISOLATED_SETUP_DATABASE_URL, database_url)
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    token = uuid4().hex
    artist = f"Remix Artist {token}"
    title, other_title = f"Remixes {token}", f"Remixes2 {token}"
    base_key = f"{artist.lower()}::{title.lower()}"
    connection = psycopg.connect(database_url)
    try:
        library_id = connection.execute(
            """select libraries.id from app.bootstrap_owners owners
               join library.libraries libraries on libraries.owner_account_id=owners.account_id
               where owners.owner_key='local-bootstrap-owner'
                 and libraries.name='Local Library' and libraries.library_kind='local'"""
        ).fetchone()[0]
        artist_id = connection.execute(
            """insert into library.local_artists(library_id,artist_key,name,metadata)
               values(%s,%s,%s,'{}'::jsonb) returning id""",
            (library_id, artist.lower(), artist),
        ).fetchone()[0]
        connection.execute(
            """insert into library.separate_releases(library_id,release_key,metadata)
               values(%s,%s,'{"source": "runtime_scan_cache"}'::jsonb)""",
            (library_id, base_key),
        )
        empty_id, album_id = (
            connection.execute(
                """insert into library.local_albums
                   (library_id,artist_id,album_key,title,release_year,metadata)
                   values(%s,%s,%s,%s,2000,%s::jsonb) returning id""",
                (library_id, artist_id, key, title, json.dumps({"album_artist": artist})),
            ).fetchone()[0]
            for key in (base_key, f"{base_key}::year::2000")
        )
        entries = {}
        track_ids = []
        for index in range(5):
            track_ids.append(connection.execute(
                """insert into library.local_tracks
                   (library_id,album_id,artist_id,track_key,title,metadata)
                   values(%s,%s,%s,%s,%s,'{}'::jsonb) returning id""",
                (library_id, album_id, artist_id, f"remix-{token}-{index}", f"Track {index}"),
            ).fetchone()[0])
            path = f"C:/__codex_identity__/{token}/{index}.mp3"
            entries[path] = {"path": path, "album_artist": artist, "artist": artist, "album": title,
                             "year": 2000, "title": f"Track {index}", "track_number": str(index + 1),
                             "disc_number": "1", "mtime": 1.0, "size": 100}
            connection.execute(
                """insert into library.local_track_files(track_id,private_path,metadata)
                   values(%s,%s,jsonb_build_object('scan_cache',
                     jsonb_build_object('source','scan_cache','stale',false,'file_entry',%s::jsonb)))""",
                (track_ids[-1], path, json.dumps(entries[path])),
            )

        adapter = PostgresScanCacheAdapter(
            {"ALBUM_HAVEN_APP_DATABASE_URL": database_url},
            connect=lambda _url: _CommitSuppressingConnection(connection),
        )
        moved = sorted(entries)[3:]

        def save(album, year):
            previous = {path: entries[path] for path in moved}
            updated = {path: {**entry, "album": album, "year": year, "mtime": entry["mtime"] + 1}
                       for path, entry in previous.items()}
            result = adapter.persist_structural_tag_edit(
                changed_paths=set(moved), previous_file_entries=previous, updated_file_entries=updated,
                changed_field_names={"album", "year"}, commit_guard=lambda _commit: None,
            )
            entries.update(updated)
            return result

        def albums_with_tracks():
            return connection.execute(
                """select albums.id, albums.album_key, count(tracks.id)
                   from library.local_albums albums
                   join library.local_tracks tracks on tracks.album_id=albums.id
                   where tracks.id=any(%s) group by albums.id order by albums.id""",
                (track_ids,),
            ).fetchall()

        save(other_title, 2005)
        assert albums_with_tracks()[0] == (album_id, f"{base_key}::year::2000", 3)
        result = save(title, 2000)
        assert albums_with_tracks() == [(album_id, f"{base_key}::year::2000", 5)]
        assert result["destination_album_id"] == album_id
        # The empty row held no user decision: it merged into the album, as any same-identity album does.
        assert connection.execute(
            "select id from library.local_albums where id=%s", (empty_id,),
        ).fetchone() is None
    finally:
        connection.rollback()
        connection.close()
        isolatedPostgres.reset_application_tables(_ISOLATED_SETUP_DATABASE_URL)


# Owner (2026-12-05): "It is not only year. Any tags result in identical entry should join album with those values."
_IDENTITY_EDITS = {
    "title": {"album": "Dest Album"},
    "artist": {"album_artist": "Other Artist", "artist": "Other Artist"},
    "edition": {"edition": "Deluxe"},
    "combined": {"album": "Dest Album", "album_artist": "Other Artist", "artist": "Other Artist",
                 "edition": "Deluxe", "year": 2014},
}


@pytest.mark.parametrize("selected_count", [2, 1], ids=["whole", "partial"])
@pytest.mark.parametrize("edit", sorted(_IDENTITY_EDITS))
def test_identity_edit_joins_the_album_that_holds_the_saved_identity(monkeypatch, edit, selected_count):
    # The destination is the album owned by the saved artist with the saved title, year and edition, whichever
    # of them changed: keyed by the source's artist, an artist edit renamed in place beside that album. The
    # merge after the save folds a separate release's same-year albums too, for any edited field.
    from music_app.services import scan_cache_persistence

    paths, previous, _updated = _year_entries(year=2004)
    changes = _IDENTITY_EDITS[edit]
    selected = paths[:selected_count]
    updated = {path: {**previous[path], **changes} for path in selected}
    connection = StructuralTagEditConnection({
        **_successful_result(selected_count), "source_album_track_file_count": 2,
    })
    adapter = _adapter(monkeypatch, connection)

    adapter.persist_structural_tag_edit(
        changed_paths=set(selected), previous_file_entries={path: previous[path] for path in selected},
        updated_file_entries=updated, changed_field_names=set(changes),
    )

    mutation_sql, mutation_params = next(
        (_normalized_sql(sql), params) for sql, params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    assert mutation_params["destination_artist_key"] == scan_cache_persistence._key(
        changes.get("album_artist", "Artist"))
    assert mutation_params["destination_album_title"] == changes.get("album", "Old Album")
    assert mutation_params["destination_edition"] == changes.get("edition", "")
    destination_artist = mutation_sql.split("destination_artist as materialized (", 1)[1].split(
        "locked_album_ids as materialized", 1)[0]
    assert "artist.artist_key = %(destination_artist_key)s" in destination_artist
    existing_destination = mutation_sql.split("existing_destination_album as materialized (", 1)[1].split(
        "validated_source_album as materialized", 1)[0]
    assert "locked_album_scope.artist_id = (select id from destination_artist)" in existing_destination
    assert "select artist_id from source_album_identity" not in existing_destination
    candidates, candidate_params = next(
        (_normalized_sql(sql), params) for sql, params in connection.executed
        if "semantic_album_candidates as materialized" in _normalized_sql(sql)
    )
    # The merge selects the albums holding the identity of the album the save wrote.
    assert candidate_params == {"target_album_ids": [41]}
    assert "any(%(target_album_ids)s::bigint[])" in candidates
    # The save's merge folds a separate release's same-year albums unless the owner chose to keep it separate.
    assert "and ( not exists (" in candidates
    assert "metadata ->> 'source', '') not in ('', 'runtime_scan_cache')" in candidates


def test_identity_edit_reports_the_albums_its_merge_retired_and_follows_the_kept_album(monkeypatch):
    # The album the save wrote (41) holds an older album's identity (12): the merge keeps 12 and deletes 41.
    # The save names 12 as its destination, and 41 and the emptied source as retired cards.
    paths, previous, _updated = _entries()
    updated = {path: {**entry, "album_artist": "Other Artist", "artist": "Other Artist"}
               for path, entry in previous.items()}

    class MergingConnection(StructuralTagEditConnection):
        def execute(self, sql, params=None):
            normalized_sql = _normalized_sql(sql)
            if "semantic_album_candidates as materialized" in normalized_sql:
                self.executed.append((sql, params))
                return FakeCursor([{
                    "redundant_album_id": 41, "redundant_album_key": "other artist::old album::year::2005",
                    "canonical_album_id": 12, "canonical_album_key": "other artist::old album", "library_id": 7,
                }])
            if "as candidate(album_id)" in normalized_sql:
                self.executed.append((sql, params))
                assert params == {"album_ids": [17, 41], "origin_album_ids": [17, 17],
                                  "origin_new_album_ids": [12, 12], "origin_paths": [
                                      "C:/Music/Artist/Old Album/01 First.flac",
                                      "C:/Music/Artist/Old Album/02 Second.flac"]}
                return FakeCursor([{"album_id": 17}, {"album_id": 41}])
            return super().execute(sql, params)

    connection = MergingConnection({
        **_successful_result(), "source_album_id": 17, "source_album_key": "artist::old album",
    })

    result = _adapter(monkeypatch, connection).persist_structural_tag_edit(
        changed_paths=set(paths), previous_file_entries=previous, updated_file_entries=updated,
        changed_field_names={"album_artist", "artist"}, commit_guard=lambda commit: commit(),
    )

    assert result["destination_album_id"] == 12
    assert result["destination_album_key"] == "other artist::old album"
    assert result["retired_album_keys"] == ["artist::old album", "other artist::old album::year::2005"]


_LIVE_IDENTITY_SOURCES = {
    # edit: (source artist, source title, source year, source edition, the edit)
    "title": ("owner", "Source {token}", 2000, "", {"album": "Dest {token}"}),
    "artist": ("other", "Dest {token}", 2000, "", {"album_artist": "{owner}", "artist": "{owner}"}),
    "edition": ("owner", "Dest {token}", 2000, "Live", {"edition": ""}),
    "combined": ("other", "Source {token}", 1999, "Live",
                 {"album": "Dest {token}", "album_artist": "{owner}", "artist": "{owner}", "year": 2000,
                  "edition": ""}),
}


@pytest.mark.parametrize("selected_count", [2, 1], ids=["whole", "partial"])
@pytest.mark.parametrize("edit", sorted(_LIVE_IDENTITY_SOURCES))
def test_live_postgres_identity_edit_joins_the_album_that_holds_the_saved_identity(
    monkeypatch, edit, selected_count,
):
    # The owner's library: a separate release whose year-2000 album has the bare key, so no edit's
    # destination key ("...::year::2000") names it. Any edit that saves its artist, title, year and edition
    # joins it: one album holds them, and the albums the save emptied are reported as retired.
    database_url = _isolated_runtime_database_url_or_skip()
    if not _ISOLATED_SETUP_DATABASE_URL:
        pytest.skip("Isolated setup is required for the live identity contract.")
    from music_app.services import gallery_projection_postgres as gallery

    monkeypatch.setattr(gallery, "_schedule_gallery_projection_refresh", lambda config, **_options: None)
    isolatedPostgres.prepare_isolated_database(_ISOLATED_SETUP_DATABASE_URL, database_url)
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    token = uuid4().hex
    names = {"owner": f"Identity Owner {token}", "other": f"Identity Other {token}"}
    title = f"Dest {token}"
    base_key = f"{names['owner'].lower()}::{title.lower()}"
    source_artist, source_title, source_year, source_edition, changes = _LIVE_IDENTITY_SOURCES[edit]
    source_title = source_title.format(token=token)
    changes = {field: value.format(token=token, owner=names["owner"]) if isinstance(value, str) else value
               for field, value in changes.items()}
    connection = psycopg.connect(database_url)
    try:
        library_id = connection.execute(
            """select libraries.id from app.bootstrap_owners owners
               join library.libraries libraries on libraries.owner_account_id=owners.account_id
               where owners.owner_key='local-bootstrap-owner'
                 and libraries.name='Local Library' and libraries.library_kind='local'"""
        ).fetchone()[0]
        artist_ids = {
            role: connection.execute(
                """insert into library.local_artists(library_id,artist_key,name,metadata)
                   values(%s,%s,%s,'{}'::jsonb) returning id""",
                (library_id, name.lower(), name),
            ).fetchone()[0]
            for role, name in names.items()
        }
        connection.execute(
            "insert into library.separate_releases(library_id,release_key) values(%s,%s)",
            (library_id, base_key),
        )
        source_key = f"{names[source_artist].lower()}::{source_title.lower()}::{source_edition.lower()}"
        album_ids = [
            connection.execute(
                """insert into library.local_albums
                   (library_id,artist_id,album_key,title,release_year,metadata)
                   values(%s,%s,%s,%s,%s,%s::jsonb) returning id""",
                (library_id, artist_ids[role], key, album_title, year,
                 json.dumps({"album_artist": names[role], "edition": edition})),
            ).fetchone()[0]
            for role, key, album_title, year, edition in (
                ("owner", base_key, title, 2000, ""),
                (source_artist, source_key, source_title, source_year, source_edition),
            )
        ]
        previous = {}
        track_ids = []
        for index in range(5):
            in_source = index >= 3
            role = source_artist if in_source else "owner"
            track_ids.append(connection.execute(
                """insert into library.local_tracks
                   (library_id,album_id,artist_id,track_key,title,metadata)
                   values(%s,%s,%s,%s,%s,'{}'::jsonb) returning id""",
                (library_id, album_ids[1 if in_source else 0], artist_ids[role],
                 f"identity-{token}-{index}", f"Track {index}"),
            ).fetchone()[0])
            path = f"C:/__codex_identity__/{token}/{index}.mp3"
            entry = {"path": path, "album_artist": names[role], "artist": names[role],
                     "album": source_title if in_source else title,
                     "year": source_year if in_source else 2000,
                     "edition": source_edition if in_source else "", "title": f"Track {index}",
                     "track_number": str(index + 1), "disc_number": "1", "mtime": 1.0, "size": 100}
            connection.execute(
                """insert into library.local_track_files(track_id,private_path,metadata)
                   values(%s,%s,jsonb_build_object('scan_cache',
                     jsonb_build_object('source','scan_cache','stale',false,'file_entry',%s::jsonb)))""",
                (track_ids[-1], path, json.dumps(entry)),
            )
            if in_source and len(previous) < selected_count:
                previous[path] = entry

        adapter = PostgresScanCacheAdapter(
            {"ALBUM_HAVEN_APP_DATABASE_URL": database_url},
            connect=lambda _url: _CommitSuppressingConnection(connection),
        )
        result = adapter.persist_structural_tag_edit(
            changed_paths=set(previous), previous_file_entries=previous,
            updated_file_entries={path: {**entry, **changes, "mtime": 2.0} for path, entry in previous.items()},
            changed_field_names=set(changes), commit_guard=lambda _commit: None,
        )

        rows = connection.execute(
            """select albums.id, count(tracks.id)
               from library.local_albums albums
               join library.local_tracks tracks on tracks.album_id=albums.id
               where albums.library_id=%s and albums.id in (
                 select id from library.local_albums
                 where library_id=%s and artist_id=any(%s)
               )
               group by albums.id order by albums.id""",
            (library_id, library_id, list(artist_ids.values())),
        ).fetchall()
        whole = selected_count == 2
        assert rows == [(album_ids[0], 3 + selected_count)] + ([] if whole else [(album_ids[1], 1)])
        assert result["destination_album_id"] == album_ids[0]
        assert result.get("retired_album_keys") == ([source_key] if whole else None)
        assert connection.execute(
            "select id from library.local_tracks where id=any(%s) order by id", (track_ids,),
        ).fetchall() == [(track_id,) for track_id in track_ids]
    finally:
        connection.rollback()
        connection.close()
        isolatedPostgres.reset_application_tables(_ISOLATED_SETUP_DATABASE_URL)


@pytest.mark.parametrize(
    "changed_field_names",
    [
        {"album", "year"},
        {"edition"},
    ],
)
def test_postgres_targeted_structural_edit_accepts_edition_and_combined_year(
    monkeypatch,
    changed_field_names,
):
    _paths, previous, updated = _year_entries()
    connection = StructuralTagEditConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)

    result = adapter.persist_structural_tag_edit(
        changed_paths=set(updated), previous_file_entries=previous,
        updated_file_entries=updated, changed_field_names=changed_field_names,
    )
    assert result["album_rows_updated"] == 1
    assert result["track_file_rows_updated"] == len(updated)


@pytest.mark.parametrize("fields", [
    {"edition"}, {"album_type"}, {"album", "year"},
    {"album", "title", "disc_number"}, {"artist", "edition", "album_rating"},
])
def test_supported_media_field_combinations_select_targeted_finalizer(monkeypatch, fields):
    from music_app.routes import api_wave_a_asgi_routes as routes
    monkeypatch.setattr(routes, "_is_selected_postgres_library_browse_request", lambda _: True)
    assert routes._is_selected_postgres_targeted_structural_edit_request(object(), {
        "updates": {"selected.flac": {field: "new value" for field in fields}},
    })


def test_an_album_rating_alone_is_no_media_write(monkeypatch):
    """Ratings live in the app: a save of the rating alone writes no file, so it takes no media-write path."""
    from music_app.routes import api_wave_a_asgi_routes as routes
    monkeypatch.setattr(routes, "_is_selected_postgres_library_browse_request", lambda _: True)
    payload = {"updates": {"selected.flac": {"album_rating": "8"}}}

    assert not routes._is_selected_postgres_targeted_structural_edit_request(object(), payload)
    assert not routes._has_edit_tags_media_write_fields(payload)


def test_tag_edit_prevalidation_never_waits_for_publishes_or_prepares_an_unready_baseline(monkeypatch):
    """Owner (2026-11-22): any edit is saved despite background indexing. With the baseline not ready,
    prevalidation validates the edit and nothing else: no refusal, inline publication, full preparation,
    scheduled replay or wait (rows B1, R2). Replaces the gate that refused or published first."""
    from music_app.services import gallery_projection_postgres, scan_cache_persistence, scoped_relation_projection

    connection = StructuralTagEditConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)
    library_wide = []
    monkeypatch.setattr(scoped_relation_projection, "tag_edit_baseline_ready", lambda *a, **k: False)
    monkeypatch.setattr(scoped_relation_projection, "ensure_pending_relation_projection_ready",
                        lambda *a, **k: library_wide.append("inline publication"))
    monkeypatch.setattr(gallery_projection_postgres, "ensure_gallery_projection_ready",
                        lambda *a, **k: library_wide.append("full gallery preparation"))
    monkeypatch.setattr(gallery_projection_postgres, "_schedule_gallery_projection_refresh",
                        lambda *a, **k: library_wide.append("scheduled replay"))
    monkeypatch.setattr(scan_cache_persistence, "sleep", lambda _seconds: library_wide.append("wait"),
                        raising=False)
    paths, previous, updated = _entries()

    adapter.validate_structural_tag_edit(changed_paths=set(paths), previous_file_entries=previous,
        updated_file_entries=updated, changed_field_names={"album"})

    assert library_wide == []
    assert connection.executed, "The edit itself was not validated."


@pytest.mark.parametrize("edits", [
    {"edition": "Deluxe"}, {"album": "New Release", "year": 2030},
    {"album_type": "EP"}, {"album_rating": 4},
    {"album": "Renamed", "title": "New Track", "disc_number": "2"},
])
def test_live_postgres_extended_tag_fields_persist_bounded_inventory(edits, selected_count=2):
    database_url = _isolated_runtime_database_url_or_skip()
    if not _ISOLATED_SETUP_DATABASE_URL:
        pytest.skip("Isolated setup is required for extended Edit Tags fields.")
    isolatedPostgres.prepare_isolated_database(_ISOLATED_SETUP_DATABASE_URL, database_url)
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    token = uuid4().hex
    artist = f"Extended Artist {token}"
    title = f"Original Release {token}"
    path = f"C:/__extended_tags__/{token}/track.flac"
    entry = {"path": path, "artist": artist, "album_artist": artist, "album": title,
             "year": 2001, "title": "Original Track", "track_number": "1",
             "disc_number": "1", "mtime": 1.0, "size": 100, "album_type": "ALBUM"}
    connection = psycopg.connect(database_url)
    try:
        library_id = connection.execute("""select libraries.id from library.libraries libraries
            join app.bootstrap_owners owners on owners.account_id=libraries.owner_account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'""").fetchone()[0]
        artist_id = connection.execute("""insert into library.local_artists(library_id,artist_key,name)
            values(%s,%s,%s) returning id""", (library_id, artist.lower(), artist)).fetchone()[0]
        root_id = connection.execute("""insert into library.library_roots(library_id,root_path,root_kind,is_active)
            values(%s,%s,'main',true) returning id""",
            (library_id, f"C:/__extended_tags__/{token}")).fetchone()[0]
        album_id = connection.execute("""insert into library.local_albums
            (library_id,artist_id,album_key,title,release_year,metadata)
            values(%s,%s,%s,%s,2001,%s::jsonb) returning id""",
            (library_id, artist_id, f"{artist.lower()}::{title.lower()}", title,
             json.dumps({"album_artist": artist, "edition": "", "owner_note": token}))).fetchone()[0]
        track_id = connection.execute("""insert into library.local_tracks
            (library_id,album_id,artist_id,track_key,title,track_number,disc_number)
            values(%s,%s,%s,%s,'Original Track',1,1) returning id""",
            (library_id, album_id, artist_id, token)).fetchone()[0]
        connection.execute("""insert into library.local_track_files(track_id,private_path,library_root_id,metadata)
            values(%s,%s,%s,jsonb_build_object('scan_cache',jsonb_build_object(
              'source','runtime_scan_cache','stale',false,'file_entry',%s::jsonb)))""",
            (track_id, path, root_id, json.dumps(entry)))
        sibling_path = path.replace("track.flac", "sibling.flac")
        sibling_entry = {**entry, "path": sibling_path, "title": "Sibling Track", "track_number": "2"}
        sibling_id = connection.execute("""insert into library.local_tracks
            (library_id,album_id,artist_id,track_key,title,track_number,disc_number)
            values(%s,%s,%s,%s,'Sibling Track',2,1) returning id""",
            (library_id, album_id, artist_id, token + "-sibling")).fetchone()[0]
        connection.execute("""insert into library.local_track_files(track_id,private_path,library_root_id,metadata)
            values(%s,%s,%s,jsonb_build_object('scan_cache',jsonb_build_object(
              'source','runtime_scan_cache','stale',false,'file_entry',%s::jsonb)))""",
            (sibling_id, sibling_path, root_id, json.dumps(sibling_entry)))
        adapter = PostgresScanCacheAdapter({"ALBUM_HAVEN_APP_DATABASE_URL": database_url},
            connect=lambda _url: _CommitSuppressingConnection(connection))
        previous = {path: entry, sibling_path: sibling_entry}
        selected = {path} if selected_count == 1 else set(previous)
        updated = {key: {**previous[key], **edits} for key in selected}
        adapter.persist_structural_tag_edit(changed_paths=selected, previous_file_entries=previous,
            updated_file_entries=updated, changed_field_names=set(edits), commit_guard=lambda _commit: None)
        row = connection.execute("""select tracks.id, tracks.title, tracks.disc_number,
            albums.title, albums.release_year, albums.metadata,
            files.metadata #> '{scan_cache,file_entry}'
            from library.local_tracks tracks join library.local_albums albums on albums.id=tracks.album_id
            join library.local_track_files files on files.track_id=tracks.id where tracks.id=%s""",
            (track_id,)).fetchone()
        assert row[0] == track_id
        assert row[1] == edits.get("title", "Original Track")
        assert row[2] == int(edits.get("disc_number", 1))
        assert row[3] == edits.get("album", title)
        assert row[4] == edits.get("year", 2001)
        assert row[5]["owner_note"] == token
        if "edition" in edits:
            assert row[5]["edition"] == "Deluxe"
        if "album_type" in edits:
            # The existing album builder retains the first tagged type. The
            # unselected sibling sorts first; editing one track must not edit it.
            assert row[5]["release_type"] == ("EP" if selected_count == 2 else "ALBUM")
        if "album_rating" in edits:
            assert row[5]["tag_album_rating"] == 4
        assert all(row[6][field] == value for field, value in edits.items())
        if selected_count == 1:
            sibling = connection.execute("""select tracks.album_id,tracks.title,
                files.metadata #> '{scan_cache,file_entry}' from library.local_tracks tracks
                join library.local_track_files files on files.track_id=tracks.id where tracks.id=%s""",
                (sibling_id,)).fetchone()
            assert sibling[:2] == (album_id, "Sibling Track")
            expected_sibling = dict(sibling_entry)
            assert sibling[2] == expected_sibling
    finally:
        connection.rollback()
        connection.close()


@pytest.mark.parametrize("edits", [
    {"edition": "Deluxe"}, {"album": "New Release", "year": 2030},
    {"album_type": "EP"}, {"album_rating": 4},
    {"album": "Renamed", "title": "New Track", "disc_number": "2"},
])
def test_live_postgres_extended_tag_fields_preserve_unselected_sibling(edits):
    test_live_postgres_extended_tag_fields_persist_bounded_inventory(edits, selected_count=1)


@pytest.mark.parametrize("edits", [
    {"artist": "Edited Loose Artist"}, {"album_artist": "Edited Album Artist"},
    {"year": 2030}, {"edition": "Loose Edition"}, {"title": "Edited Loose Track"},
    {"exception_type": "non-album rarity", "title": "Edited Exception Track", "artist": "Edited Exception Artist"},
])
def test_live_postgres_detached_tag_edit_preserves_blank_album_and_ready_gallery(edits):
    database_url = _isolated_runtime_database_url_or_skip()
    if not _ISOLATED_SETUP_DATABASE_URL:
        pytest.skip("Isolated setup is required for detached Edit Tags.")
    isolatedPostgres.prepare_isolated_database(_ISOLATED_SETUP_DATABASE_URL, database_url)
    from music_app.services import scan_cache_persistence as persistence, gallery_projection_postgres as gallery
    token = uuid4().hex
    path = f"C:/__detached_tags__/{token}/track.flac"
    original_artist = f"Loose Artist {token}"
    entry = {"path": path, "artist": original_artist, "album_artist": original_artist,
             "album": "", "title": "Loose Track", "year": 2001, "track_number": "1",
             "disc_number": "1", "mtime": 1.0, "size": 100}
    connection = psycopg.connect(database_url)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": database_url}
    try:
        library_id = connection.execute("select id from library.libraries where name='Local Library' and library_kind='local'").fetchone()[0]
        artist_id = connection.execute("""insert into library.local_artists(library_id,artist_key,name)
            values(%s,%s,%s) returning id""", (library_id, original_artist.lower(), original_artist)).fetchone()[0]
        root_id = connection.execute("""insert into library.library_roots(library_id,root_path,root_kind,is_active)
            values(%s,%s,'main',true) returning id""", (library_id, f"C:/__detached_tags__/{token}")).fetchone()[0]
        track_id = connection.execute("""insert into library.local_tracks
            (library_id,album_id,artist_id,track_key,title,track_number,disc_number)
            values(%s,null,%s,%s,'Loose Track',1,1) returning id""", (library_id, artist_id, token)).fetchone()[0]
        connection.execute("""insert into library.local_track_files(track_id,private_path,library_root_id,metadata)
            values(%s,%s,%s,jsonb_build_object('scan_cache',jsonb_build_object(
              'source','runtime_scan_cache','stale',false,'file_entry',%s::jsonb)))""",
            (track_id, path, root_id, json.dumps(entry)))
        proxy = _CommitSuppressingConnection(connection)
        _publish_full_relation_baseline(connection, config)
        gallery.initialize_gallery_membership(config)
        before = connection.execute("select scope_key,revision,album_count,occurrence_count from library.gallery_membership_headers order by scope_key").fetchall()
        adapter = persistence.PostgresScanCacheAdapter(config, connect=lambda _url: proxy)
        updated = {path: {**entry, **edits}}
        adapter.validate_structural_tag_edit(changed_paths={path}, previous_file_entries={path: entry},
            updated_file_entries=updated, changed_field_names=set(edits))
        adapter.persist_structural_tag_edit(changed_paths={path}, previous_file_entries={path: entry},
            updated_file_entries=updated, changed_field_names=set(edits), rebuild_relation_projection=True,
            commit_guard=lambda _commit: None)
        row = connection.execute("""select tracks.album_id, artists.name, tracks.title,
            files.metadata #> '{scan_cache,file_entry}' from library.local_tracks tracks
            join library.local_artists artists on artists.id=tracks.artist_id
            join library.local_track_files files on files.track_id=tracks.id where tracks.id=%s""", (track_id,)).fetchone()
        assert row[0] is None
        assert row[1] == edits.get("artist", original_artist)
        assert row[2] == edits.get("title", "Loose Track")
        assert row[3]["album"] == ""
        assert all(row[3][field] == value for field, value in edits.items())
        assert connection.execute("select count(*) from library.local_albums").fetchone()[0] == 0
        assert connection.execute("select scope_key,revision,album_count,occurrence_count from library.gallery_membership_headers order by scope_key").fetchall() == before
        assert connection.execute("""select bool_and(header.source_generation=state.generation)
            from library.gallery_membership_headers header join library.gallery_projection_state state using(library_id)""").fetchone()[0]
        assert connection.execute("select count(*) from library.local_relation_dirty_albums").fetchone()[0] == 0
    finally:
        connection.rollback()
        connection.close()
        isolatedPostgres.reset_application_tables(_ISOLATED_SETUP_DATABASE_URL)


def test_postgres_album_rename_preserves_row_identity_cover_and_unrelated_metadata(monkeypatch):
    _paths, previous, updated = _entries()
    connection = StructuralTagEditConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)

    _persist_album_rename(adapter, previous, updated)

    mutation_sql = next(
        sql
        for sql, _params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    normalized_sql = _normalized_sql(mutation_sql)
    assert "set album_id =" in normalized_sql
    assert "set album_key =" in normalized_sql
    assert "where library.local_tracks.id =" in normalized_sql
    assert "where library.local_track_files.id =" in normalized_sql
    assert "coalesce(library.local_track_files.metadata" in normalized_sql
    assert "#> '{scan_cache,file_entry}'" in normalized_sql
    assert "cover_path" in normalized_sql
    destination_album_update = normalized_sql.split(
        "renamed_source_album as (", 1
    )[1].split("inserted_destination_album as (", 1)[0]
    assert "cover_path" not in destination_album_update
    assert "cover_revision" not in destination_album_update
    assert "metadata = case" in destination_album_update
    assert "else library.local_albums.metadata end" in destination_album_update
    assert "'{release_date}'" in destination_album_update
    assert "not exists" in normalized_sql
    assert "delete from library.local_tracks" not in normalized_sql
    assert "delete from library.local_track_files" not in normalized_sql
    assert (
        "and (select input_path_count from selection_scope) = "
        "( select count(*) from source_album_track_files )"
        in destination_album_update
    )


def test_postgres_album_only_rename_never_overwrites_current_album_metadata(
    monkeypatch,
):
    _paths, previous, updated = _entries()
    for entry in previous.values():
        entry.update(
            {
                "album_artist": "Prepared Artist",
                "artists": ["Prepared Artist"],
                "edition": "Prepared Edition",
                "root_provenance": {"root": "prepared"},
            }
        )
    for path, entry in previous.items():
        updated[path] = {**entry, "album": "New Album"}
    connection = StructuralTagEditConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)

    _persist_album_rename(adapter, previous, updated)

    mutation_sql, mutation_params = next(
        (sql, params)
        for sql, params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    normalized_sql = _normalized_sql(mutation_sql)
    destination_album_update = normalized_sql.split(
        "renamed_source_album as (", 1
    )[1].split("inserted_destination_album as (", 1)[0]

    assert "artist_id = (select id from inserted_destination_artist)" in (
        destination_album_update
    )
    assert "album_key = case" in destination_album_update
    assert (
        "when %(destination_is_explicit_separate)s::boolean"
        in destination_album_update
    )
    assert "else %(destination_album_key)s" in destination_album_update
    assert "title = %(destination_album_title)s" in destination_album_update
    assert "last_seen_at = now()" in destination_album_update
    assert mutation_params["updates_release_year"] is False
    assert mutation_params["destination_is_explicit_separate"] is False
    assert "else library.local_albums.release_year" in destination_album_update
    assert "cover_path =" not in destination_album_update
    assert "metadata = case" in destination_album_update
    assert "else library.local_albums.metadata end" in destination_album_update
    assert "'{release_date}'" in destination_album_update
    assert "%(destination_album_metadata)s" not in destination_album_update
    assert "destination_album_metadata" not in mutation_params


def test_postgres_partial_album_move_publishes_only_destination_cover_authority(
    monkeypatch,
):
    paths, previous, updated = _entries()
    result_row = _successful_result(path_count=1)
    result_row.update(
        {
            "source_album_track_file_count": 2,
            "source_album_id": 17,
            "source_album_key": "artist::old album",
        }
    )
    connection = StructuralTagEditConnection(result_row)
    adapter = _adapter(monkeypatch, connection)

    adapter.persist_structural_tag_edit(
        changed_paths={paths[0]},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
    )

    cover_publications = [
        (sql, params)
        for sql, params in connection.executed
        if "from repaired_files album" in _normalized_sql(sql)
    ]
    assert len(cover_publications) == 1
    publication_sql, publication_params = cover_publications[0]
    normalized_publication_sql = _normalized_sql(publication_sql)
    assert publication_params == {
        "active_paths": [paths[0]],
        "cover_inherited_from_structural_edit": True,
    }
    assert "from repaired_albums album join library.local_tracks tracks on tracks.album_id = album.id" in (
        normalized_publication_sql
    )
    assert "'cover_path', album.cover_path" in normalized_publication_sql
    assert "'cover_selection_origin', album.metadata -> 'cover_selection_origin'" in (
        normalized_publication_sql
    )
    assert "'cover_inherited_from_structural_edit'" in normalized_publication_sql
    assert "'cover_selection_provenance', album.metadata -> 'cover_selection_provenance'" in (
        normalized_publication_sql
    )


def test_postgres_partial_album_move_cover_sync_follows_post_reconciliation_owner(
    monkeypatch,
):
    paths, previous, updated = _entries()
    result_row = _successful_result(path_count=1)
    result_row.update(source_album_track_file_count=2, source_album_id=17)
    connection = StructuralTagEditConnection(result_row)
    adapter = _adapter(monkeypatch, connection)

    adapter.persist_structural_tag_edit(
        changed_paths={paths[0]},
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
    )

    publication_sql, publication_params = next(
        (sql, params)
        for sql, params in connection.executed
        if "from repaired_files album" in _normalized_sql(sql)
    )
    normalized_publication_sql = _normalized_sql(publication_sql)
    assert publication_params == {
        "active_paths": [paths[0]],
        "cover_inherited_from_structural_edit": True,
    }
    assert "selected_files.private_path = any(array(select unnest(%(active_paths)s::text[])))" in normalized_publication_sql
    # Only the files the save moves are written; the album's untouched files keep their folder cache.
    assert "and files.private_path = any(array(select unnest(%(active_paths)s::text[])))" in normalized_publication_sql
    # The moved files' album is read after reconciliation, from their own tracks: no album ids are passed in.
    assert "album.id in ( select selected_tracks.album_id" in normalized_publication_sql
    assert "unnest(%(album_ids)s::bigint[])" not in normalized_publication_sql


def test_postgres_album_rename_payload_excludes_cover_state_owned_by_current_rows(
    monkeypatch,
):
    _paths, previous, updated = _entries()
    authoritative_cover_fields = {
        "cover_path",
        "cover_revision",
        "local_cover_width",
        "local_cover_height",
        "remote_cover_url",
        "remote_cover_thumbnail_url",
        "remote_cover_source",
        "remote_cover_source_label",
        "remote_cover_album_url",
        "remote_cover_width",
        "remote_cover_height",
    }
    for entry in previous.values():
        entry["mtime"] = 1.0
        entry["size"] = 100
    for entry in updated.values():
        entry["mtime"] = 2.0
        entry["size"] = 200
        entry["cover_path"] = "C:/Music/Artist/Old Album/stale-prepared-cover.jpg"
        entry["cover_revision"] = "stale-prepared-cover"
        entry["local_cover_width"] = 1200
        entry["local_cover_height"] = 1200
        entry["remote_cover_url"] = "https://stale.example/cover.jpg"
        entry["remote_cover_thumbnail_url"] = "https://stale.example/thumb.jpg"
        entry["remote_cover_source"] = "stale-provider"
        entry["remote_cover_source_label"] = "Stale Provider"
        entry["remote_cover_album_url"] = "https://stale.example/album"
        entry["remote_cover_width"] = 600
        entry["remote_cover_height"] = 600
    connection = StructuralTagEditConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)

    _persist_album_rename(adapter, previous, updated)

    _sql, mutation_params = next(
        (sql, params)
        for sql, params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    input_file_entries = [
        row["file_entry"]
        for row in mutation_params["input_rows"]
    ]
    assert all(
        authoritative_cover_fields.isdisjoint(file_entry)
        for file_entry in input_file_entries
    )
    assert all(file_entry["mtime"] == 2.0 for file_entry in input_file_entries)
    assert all(file_entry["size"] == 200 for file_entry in input_file_entries)
    assert "destination_album_metadata" not in mutation_params


def test_postgres_album_rename_merges_full_source_into_existing_destination(monkeypatch):
    _paths, previous, updated = _entries()
    connection = StructuralTagEditConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)

    result = _persist_album_rename(adapter, previous, updated)

    assert result["track_file_rows_updated"] == 2
    mutation_sql = next(
        sql
        for sql, _params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    normalized_sql = _normalized_sql(mutation_sql)

    assert "destination_conflict as materialized" not in normalized_sql
    assert "existing_destination_album as materialized" in normalized_sql
    assert "copied_album_ratings as (" in normalized_sql
    assert "on conflict (account_id, library_id, album_key) do nothing" in normalized_sql
    assert "copied_featured_artists as (" in normalized_sql
    assert "cross join destination_album" in normalized_sql
    assert "updated_album_mbid_assertions as (" in normalized_sql
    assert "vacated_source_album as materialized (" in normalized_sql
    assert "select count(*) from updated_tracks" in normalized_sql
    assert "select count(*) from updated_track_files" in normalized_sql
    assert (
        "or (select input_path_count from selection_scope) < "
        "( select count(*) from source_album_track_files )" in normalized_sql
    )


def test_semantic_album_reconciliation_moves_dependents_and_deletes_redundant_rows():
    from music_app.services.scan_cache_persistence import (
        _reconcile_semantic_local_albums_sql,
    )

    normalized_sql = _normalized_sql(
        " ".join(_reconcile_semantic_local_albums_sql())
    )

    assert "semantic_album_candidates as materialized" in normalized_sql
    assert "first_value(library.local_albums.id) over canonical_order" in normalized_sql
    # An unscoped run keeps the oldest album; only a save's run prefers one holding tracks or a decision.
    assert "order by library.local_albums.id )" in normalized_sql
    assert "holds_identity" not in normalized_sql
    assert "canonical_album_id" in normalized_sql
    assert "redundant_album_id" in normalized_sql
    assert "update library.local_tracks" in normalized_sql
    assert "set album_id = semantic_album_candidates.canonical_album_id" in normalized_sql
    assert "insert into library.local_album_featured_artists" in normalized_sql
    assert "on conflict (library_id, album_id, artist_id, featured_kind)" in normalized_sql
    assert "update library.local_mbid_assertions" in normalized_sql
    assert "set album_id = semantic_album_candidates.canonical_album_id" in normalized_sql
    assert "insert into app.album_ratings" in normalized_sql
    assert "semantic_album_candidates.canonical_album_key" in normalized_sql
    assert "on conflict (account_id, library_id, album_key)" in normalized_sql
    assert "update library.local_albums" in normalized_sql
    assert "cover_path" in normalized_sql
    assert "metadata" in normalized_sql
    assert "delete from library.local_albums" in normalized_sql
    assert "library.local_albums.id = semantic_album_candidates.redundant_album_id" in normalized_sql


def test_semantic_album_reconciliation_identity_preserves_release_distinctions():
    from music_app.services.scan_cache_persistence import (
        _reconcile_semantic_local_albums_sql,
    )

    normalized_sql = _normalized_sql(
        " ".join(_reconcile_semantic_local_albums_sql())
    )

    assert "library.local_albums.library_id" in normalized_sql
    assert "library.local_albums.artist_id" in normalized_sql
    assert "lower(btrim(library.local_albums.title))" in normalized_sql
    assert "library.local_albums.release_year" in normalized_sql
    assert "library.local_albums.metadata ->> 'edition'" in normalized_sql
    assert "library.separate_releases" in normalized_sql
    assert "library.separate_releases.release_key" in normalized_sql
    assert "not exists" in normalized_sql
    assert "with bootstrap_context as materialized" in normalized_sql
    assert "app.bootstrap_owners.owner_key = 'local-bootstrap-owner'" in normalized_sql
    assert "join bootstrap_context" in normalized_sql
    assert "library.local_albums.artist_id is not null" in normalized_sql


def test_semantic_album_reconciliation_preserves_one_best_evidence_bundle():
    from music_app.services.scan_cache_persistence import (
        _reconcile_semantic_local_albums_sql,
    )

    normalized_sql = _normalized_sql(
        " ".join(_reconcile_semantic_local_albums_sql())
    )

    ranking_fragments = [
        "(library.local_albums.mbid is not null) desc",
        "library.local_albums.mbid_assertion_state <> 'unreviewed' ) desc",
        "library.local_albums.evidence_confidence desc nulls last",
        (
            "semantic_album_members.album_id = "
            "semantic_album_members.canonical_album_id ) desc"
        ),
        "(library.local_albums.evidence_source is not null) desc",
        "semantic_album_members.album_id",
    ]
    ranking_positions = []
    search_from = normalized_sql.index(ranking_fragments[0])
    for fragment in ranking_fragments:
        position = normalized_sql.index(fragment, search_from)
        ranking_positions.append(position)
        search_from = position + len(fragment)
    assert ranking_positions == sorted(ranking_positions)
    assert (
        "join library.local_albums as best_evidence_album "
        "on best_evidence_album.id = "
        "merged_album_projection.best_evidence_album_id"
    ) in normalized_sql
    for evidence_field in (
        "mbid",
        "mbid_assertion_state",
        "evidence_source",
        "evidence_confidence",
        "mbid_assertion_migration_run_id",
        "mbid_assertion_scan_run_ref",
    ):
        assert (
            f"{evidence_field} = best_evidence_album.{evidence_field}"
            in normalized_sql
        )


def test_semantic_album_reconciliation_prefers_meaningful_metadata_per_key():
    from music_app.services.scan_cache_persistence import (
        _reconcile_semantic_local_albums_sql,
    )

    normalized_sql = _normalized_sql(
        " ".join(_reconcile_semantic_local_albums_sql())
    )

    meaningful_value_fragments = [
        "metadata_entry.value = 'null'::jsonb then false",
        "jsonb_typeof(metadata_entry.value) = 'string'",
        "nullif( btrim(metadata_entry.value #>> '{}'), '' ) is not null",
        "jsonb_typeof(metadata_entry.value) = 'array'",
        "metadata_entry.value <> '[]'::jsonb",
        "jsonb_typeof(metadata_entry.value) = 'object'",
        "metadata_entry.value <> '{}'::jsonb",
    ]
    assert all(fragment in normalized_sql for fragment in meaningful_value_fragments)
    assert (
        "( metadata_candidates.album_id = "
        "metadata_candidates.canonical_album_id and "
        "metadata_value_is_meaningful ) desc"
    ) in normalized_sql
    assert "metadata_value_is_meaningful desc" in normalized_sql


def test_semantic_album_reconciliation_rekeys_version_and_cover_dependencies():
    from music_app.services.scan_cache_persistence import (
        _reconcile_semantic_local_albums_sql,
    )

    normalized_sql = _normalized_sql(
        " ".join(_reconcile_semantic_local_albums_sql())
    )

    assert "insert into library.ignored_versions" in normalized_sql
    assert "on conflict (library_id, version_key) do update" in normalized_sql
    assert "delete from library.ignored_versions" in normalized_sql
    assert (
        "library.ignored_versions.version_key = "
        "semantic_album_candidates.redundant_album_key"
    ) in normalized_sql
    assert "insert into library.manual_versions" in normalized_sql
    assert "child_candidate.canonical_album_key" in normalized_sql
    assert "parent_candidate.canonical_album_key" in normalized_sql
    assert "where mapped_version.child_key <> mapped_version.parent_key" in normalized_sql
    assert "on conflict (library_id, child_key) do update" in normalized_sql
    assert "delete from library.manual_versions" in normalized_sql
    assert (
        "library.manual_versions.child_key = "
        "semantic_album_candidates.redundant_album_key"
    ) in normalized_sql
    assert (
        "library.manual_versions.parent_key = "
        "semantic_album_candidates.redundant_album_key"
    ) in normalized_sql
    assert "update ops.cover_lookup_tasks" in normalized_sql
    assert "set album_key = semantic_album_candidates.canonical_album_key" in normalized_sql
    cover_task_sql = normalized_sql.split(
        "update ops.cover_lookup_tasks", 1
    )[1].split("update library.local_tracks", 1)[0]
    assert "semantic_album_candidates.canonical_album_id" in cover_task_sql
    assert "{source_payload,album_payload}" in cover_task_sql


def test_semantic_album_key_adoption_rebinds_lookup_payload_identity():
    from music_app.services.scan_cache_persistence import (
        _semantic_local_album_key_adoption_sql,
    )

    normalized_sql = _normalized_sql(
        " ".join(_semantic_local_album_key_adoption_sql())
    )
    cover_task_sql = normalized_sql.split(
        "update ops.cover_lookup_tasks", 1
    )[1].split("with updated_album_ratings", 1)[0]

    assert "adoptions.album_id" in cover_task_sql
    assert "adoptions.canonical_album_key" in cover_task_sql
    assert "{source_payload,album_payload}" in cover_task_sql


def test_semantic_album_saves_issue_no_ddl():
    import re

    from music_app.services.scan_cache_persistence import (
        _reconcile_semantic_local_albums_sql,
        _semantic_local_album_key_adoption_sql,
    )

    for statements in (
        _semantic_local_album_key_adoption_sql(),
        _reconcile_semantic_local_albums_sql(),
        _reconcile_semantic_local_albums_sql(target_album_ids=(41,)),
    ):
        for statement in statements:
            assert not re.search(r"\b(create|drop|alter|truncate)\b|pg_temp", _normalized_sql(statement))


def test_semantic_album_reconciliation_merges_the_selected_candidates_as_parameters():
    from music_app.services import scan_cache_persistence

    candidate = {
        "redundant_album_id": 52,
        "canonical_album_id": 41,
        "library_id": 7,
        "redundant_album_key": "redundant-key",
        "canonical_album_key": "canonical-key",
    }

    class Result:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

    def run(candidates):
        executed: list[tuple[str, object]] = []

        class Connection:
            def execute(self, sql, params=None):
                executed.append((sql, params))
                if "as blocked_by_ordered_selection" in sql:
                    # The redundant album owns no ordered cover selection, so the merge may delete it.
                    return Result([{"blocked_by_ordered_selection": False}])
                return Result(candidates if "semantic_album_candidates as materialized" in sql else [])

        scan_cache_persistence._execute_semantic_local_album_reconciliation(
            Connection(), target_album_ids=(41,),
        )
        return executed

    # No duplicate identity (every ordinary save): the lock and the candidate select, nothing else.
    assert [params for _sql, params in run([])] == [None, {"target_album_ids": [41]}]
    executed = run([candidate])
    merge_parameters = [params for _sql, params in executed[2:]]
    assert len(executed) == len(scan_cache_persistence._reconcile_semantic_local_albums_sql())
    assert merge_parameters == [
        {f"{column}s": [value] for column, value in candidate.items()}
    ] * len(merge_parameters)


def test_structural_album_identity_rebind_preserves_lookup_task_state():
    from music_app.services.scan_cache_persistence import (
        _rebind_cover_lookup_tasks_after_structural_edit_sql,
    )

    normalized_sql = _normalized_sql(
        _rebind_cover_lookup_tasks_after_structural_edit_sql()
    )

    assert "update ops.cover_lookup_tasks as tasks" in normalized_sql
    assert "set album_key = %(destination_album_key)s" in normalized_sql
    assert "{source_payload,album_payload}" in normalized_sql
    assert "%(source_album_id)s::text" in normalized_sql
    assert "%(source_album_key)s" in normalized_sql
    assert "tasks.album_key = %(source_album_key)s" in normalized_sql
    assert "%(destination_album_id)s::bigint" in normalized_sql
    assert "jsonb_strip_nulls" not in normalized_sql
    assert "requested_at" not in normalized_sql
    assert "completed_at" not in normalized_sql


def test_semantic_album_reconciliation_serializes_bootstrap_library_before_candidates(
    monkeypatch,
):
    import inspect

    from music_app.services import scan_cache_persistence

    statements = scan_cache_persistence._reconcile_semantic_local_albums_sql()
    assert isinstance(statements, tuple)
    assert statements
    lock_sql = _normalized_sql(statements[0])
    assert "pg_advisory_xact_lock" in lock_sql
    assert "bootstrap_context.library_id" in lock_sql
    assert "app.bootstrap_owners.owner_key = 'local-bootstrap-owner'" in lock_sql
    candidate_index = next(
        index
        for index, statement in enumerate(statements)
        if "semantic_album_candidates as materialized" in _normalized_sql(statement)
    )
    assert candidate_index > 0

    executed: list[str] = []
    forwarded_options = []
    monkeypatch.setattr(
        scan_cache_persistence,
        "_reconcile_semantic_local_albums_sql",
        lambda *, target_album_ids=None: (
            forwarded_options.append(target_album_ids)
            or ("select 'lock'", "select 'reconcile'")
        ),
    )
    scan_cache_persistence._execute_semantic_local_album_reconciliation(
        type(
            "RecordingConnection",
            (),
            {"execute": lambda _self, sql: executed.append(sql)},
        )()
    )
    assert executed == ["select 'lock'", "select 'reconcile'"]
    assert forwarded_options == [None]
    executor_source = inspect.getsource(
        scan_cache_persistence._execute_semantic_local_album_reconciliation
    )
    assert "isinstance" not in executor_source
    # The unscoped run takes the statements as returned, in order (an empty candidate set stops there).
    assert "else _reconcile_semantic_local_albums_sql()" in executor_source
    assert "for statement in statements:" in executor_source


def test_semantic_album_reconciliation_can_scope_candidates_to_target_identity():
    from music_app.services.scan_cache_persistence import (
        _reconcile_semantic_local_albums_sql,
    )

    normalized_sql = _normalized_sql(
        " ".join(
            _reconcile_semantic_local_albums_sql(
                target_album_ids=(41,),
            )
        )
    )

    assert "semantic_album_target_identities as materialized" in normalized_sql
    assert "library.local_albums.id = any(%(target_album_ids)s::bigint[])" in normalized_sql
    # Plain equality lets the artist index bound the candidates (rows read never grow with the library).
    assert "and target_identity.artist_id = library.local_albums.artist_id" in normalized_sql
    assert (
        "target_identity.normalized_title = "
        "lower(btrim(library.local_albums.title))"
    ) in normalized_sql
    assert (
        "target_identity.release_year is not distinct from "
        "library.local_albums.release_year"
    ) in normalized_sql
    assert (
        "target_identity.normalized_edition = "
        "lower( btrim( coalesce( "
        "library.local_albums.metadata ->> 'edition', '' ) ) )"
    ) in normalized_sql


def test_structural_album_tag_save_runs_reconciliation_before_transaction_exit(monkeypatch):
    from music_app.services import scan_cache_persistence

    _paths, previous, updated = _entries()
    connection = StructuralTagEditConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)
    reconciliation_calls: list[tuple[int, ...] | None] = []
    reconciliation_sql = (
        "select 'semantic-album-reconciliation-start'",
        "select 'semantic-album-reconciliation-finish'",
    )

    def fake_reconciliation_sql(*, target_album_ids=None):
        reconciliation_calls.append(target_album_ids)
        return reconciliation_sql

    monkeypatch.setattr(
        scan_cache_persistence,
        "_reconcile_semantic_local_albums_sql",
        fake_reconciliation_sql,
    )

    result = _persist_album_rename(adapter, previous, updated)

    executed_sql = [_normalized_sql(sql) for sql, _params in connection.executed]
    mutation_index = next(
        index
        for index, sql in enumerate(executed_sql)
        if "source_album_track_file_count" in sql
    )
    reconciliation_indexes = [
        executed_sql.index(_normalized_sql(statement))
        for statement in reconciliation_sql
    ]
    assert mutation_index < reconciliation_indexes[0]
    assert reconciliation_indexes == sorted(reconciliation_indexes)
    assert reconciliation_calls == [(41,)]
    assert result["destination_album_id"] == 41
    assert connection.commit_calls == 0
    assert connection.exit_exc_type is None
    assert connection.exit_executed_count is not None
    assert reconciliation_indexes[-1] < connection.exit_executed_count


@pytest.mark.parametrize("emptied", [False, True])
def test_a_save_runs_the_retirement_only_for_an_album_it_emptied(monkeypatch, emptied):
    # A move that leaves songs behind pays no statement for retiring the album they stay on; the read that names the
    # emptied albums for open pages decides it, so an emptied album still goes in the same save.
    _paths, previous, updated = _entries()

    class Connection(StructuralTagEditConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            return FakeCursor([{"album_id": 40}]) if emptied and "candidate(album_id)" in sql else cursor

    connection = Connection({**_successful_result(), "source_album_id": 40, "source_album_key": "artist::old album",
                             "source_album_track_file_count": 2 if emptied else 9})
    result = _persist_album_rename(_adapter(monkeypatch, connection), previous, updated)

    statements = [_normalized_sql(sql) for sql, _params in connection.executed]
    assert any("as move(album_id" in sql for sql in statements) is emptied
    assert sum("candidate(album_id)" in sql for sql in statements) == 1
    assert result.get("retired_album_keys") == (["artist::old album"] if emptied else None)


def test_postgres_album_rename_prevalidation_allows_existing_destination(monkeypatch):
    _paths, previous, updated = _entries()
    connection = StructuralTagEditConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)

    adapter.validate_structural_tag_edit(
        changed_paths=set(updated),
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album"},
    )

    validation_sql = next(
        sql
        for sql, _params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    normalized_sql = _normalized_sql(validation_sql)
    assert "destination_conflict as materialized" not in normalized_sql
    assert "0 as destination_conflict_count" in normalized_sql


def test_postgres_album_rename_returns_only_after_commit_and_propagates_commit_failure(monkeypatch):
    _paths, previous, updated = _entries()
    successful_connection = StructuralTagEditConnection(_successful_result())
    successful_adapter = _adapter(monkeypatch, successful_connection)
    events: list[str] = []

    result = _persist_album_rename(
        successful_adapter,
        previous,
        updated,
        commit_guard=lambda commit: (events.append("before_commit"), commit(), events.append("after_commit")),
    )

    assert result["track_file_rows_updated"] == 2
    assert events == ["before_commit", "after_commit"]
    assert successful_connection.commit_calls == 1

    failed_connection = StructuralTagEditConnection(
        _successful_result(),
        commit_error=RuntimeError("structural tag edit commit failed"),
    )
    failed_adapter = _adapter(monkeypatch, failed_connection)
    with pytest.raises(RuntimeError, match="commit failed"):
        _persist_album_rename(
            failed_adapter,
            previous,
            updated,
            commit_guard=lambda commit: commit(),
        )

    assert failed_connection.commit_calls == 1
    assert failed_connection.exit_exc_type is RuntimeError


def test_structural_album_edit_schedules_gallery_refresh_after_domain_transaction_exit(
    monkeypatch,
):
    from music_app.services import gallery_projection_postgres as gallery

    _paths, previous, updated = _entries()
    events = []

    class RecordingConnection(StructuralTagEditConnection):
        def __exit__(self, exc_type, exc, traceback):
            events.append("transaction_exit")
            return super().__exit__(exc_type, exc, traceback)

    connection = RecordingConnection({
        **_successful_result(),
        "source_album_id": 17,
    })
    adapter = _adapter(monkeypatch, connection)
    scheduled = []
    monkeypatch.setattr(
        gallery,
        "patch_gallery_projections_after_structural_edit",
        lambda *_args, **_kwargs: pytest.fail(
            "structural edit republished gallery snapshots in the foreground"
        ),
        raising=False,
    )

    def schedule_refresh(config, **kwargs):
        events.append("gallery_refresh_scheduled")
        scheduled.append((config, kwargs))

    monkeypatch.setattr(
        gallery,
        "_schedule_gallery_projection_refresh",
        schedule_refresh,
    )

    result = _persist_album_rename(adapter, previous, updated)

    assert events == ["transaction_exit", "gallery_refresh_scheduled"]
    assert result["source_album_id"] == 17
    assert result["destination_album_id"] == 41
    assert scheduled == [(
        adapter._config,
        {
            "connect": adapter._connect,
            "incremental_membership": True,
        },
    )]
    persistence_sql = next(
        sql for sql, _params in connection.executed
        if "source_album_track_file_count" in _normalized_sql(sql)
    )
    assert "(select id from validated_source_album) as source_album_id" in _normalized_sql(
        persistence_sql
    )


def test_structural_album_edit_preserves_commit_after_gallery_refresh_schedule_failure(
    monkeypatch,
):
    from music_app.services import gallery_projection_postgres as gallery

    _paths, previous, updated = _entries()
    connection = StructuralTagEditConnection({
        **_successful_result(),
        "source_album_id": 17,
    })
    adapter = _adapter(monkeypatch, connection)
    monkeypatch.setattr(
        gallery,
        "patch_gallery_projections_after_structural_edit",
        lambda *_args, **_kwargs: pytest.fail(
            "structural edit republished gallery snapshots in the foreground"
        ),
        raising=False,
    )

    def fail_schedule(*_args, **_kwargs):
        raise RuntimeError("projection refresh scheduling failed")

    monkeypatch.setattr(
        gallery,
        "_schedule_gallery_projection_refresh",
        fail_schedule,
    )

    result = _persist_album_rename(adapter, previous, updated)

    assert result["destination_album_id"] == 41


def test_structural_tag_edit_runs_intent_completion_on_domain_transaction_before_commit(monkeypatch):
    _paths, previous, updated = _entries()
    connection = StructuralTagEditConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)
    events: list[object] = []

    result = _persist_album_rename(
        adapter,
        previous,
        updated,
        before_commit=lambda received_connection: events.append(
            ("intent-completed", received_connection)
        ),
        commit_guard=lambda commit: (
            events.append("before-commit"),
            commit(),
            events.append("after-commit"),
        ),
    )

    assert result["track_file_rows_updated"] == 2
    assert events == [
        ("intent-completed", connection),
        "before-commit",
        "after-commit",
    ]
    assert connection.commit_calls == 1


def test_selected_postgres_album_rename_does_not_use_legacy_snapshot_finalizer(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes

    targeted_finalizer = object()
    monkeypatch.setattr(routes, "_is_selected_postgres_library_browse_request", lambda _request: True)
    monkeypatch.setattr(routes, "_has_edit_tags_media_write_fields", lambda _payload: True)
    monkeypatch.setattr(
        routes,
        "_asgi_selected_postgres_structural_tag_edit_queue_finalize_save_task_builder",
        lambda _request: targeted_finalizer,
        raising=False,
    )
    monkeypatch.setattr(
        routes,
        "_asgi_selected_postgres_media_write_queue_finalize_save_task_builder",
        lambda _request: pytest.fail("album rename selected the legacy snapshot finalizer"),
    )

    selected = routes._edit_tags_queue_finalize_save_task_builder(
        object(),
        {
            "updates": {
                "C:/Music/Artist/Old Album/01 First.flac": {"album": "New Album"},
                "C:/Music/Artist/Old Album/02 Second.flac": {"album": "New Album"},
            }
        },
    )

    assert selected is targeted_finalizer


def test_selected_postgres_artist_rename_uses_targeted_structural_finalizer(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes

    targeted_finalizer = object()
    monkeypatch.setattr(routes, "_is_selected_postgres_library_browse_request", lambda _request: True)
    monkeypatch.setattr(routes, "_has_edit_tags_media_write_fields", lambda _payload: True)
    monkeypatch.setattr(
        routes,
        "_asgi_selected_postgres_structural_tag_edit_queue_finalize_save_task_builder",
        lambda _request: targeted_finalizer,
        raising=False,
    )
    monkeypatch.setattr(
        routes,
        "_asgi_selected_postgres_media_write_queue_finalize_save_task_builder",
        lambda _request: pytest.fail("artist rename selected legacy snapshot finalizer"),
    )

    selected = routes._edit_tags_queue_finalize_save_task_builder(
        object(),
        {
            "updates": {
                "C:/Music/Ovderhead/Telepathic Minds/01 First.flac": {
                    "artist": "Overhead",
                    "album_artist": "Overhead",
                },
                "C:/Music/Ovderhead/Telepathic Minds/02 Second.flac": {
                    "artist": "Overhead",
                    "album_artist": "Overhead",
                },
            }
        },
    )

    assert selected is targeted_finalizer


@pytest.mark.parametrize(
    "changed_fields",
    [
        {"album", "artist"},
        {"album", "album_artist"},
        {"album", "artist", "album_artist"},
    ],
)
def test_selected_postgres_combined_identity_edit_uses_targeted_structural_finalizer(
    monkeypatch,
    changed_fields,
):
    from music_app.routes import api_wave_a_asgi_routes as routes

    targeted_finalizer = object()
    monkeypatch.setattr(routes, "_is_selected_postgres_library_browse_request", lambda _request: True)
    monkeypatch.setattr(
        routes,
        "_asgi_selected_postgres_structural_tag_edit_queue_finalize_save_task_builder",
        lambda _request: targeted_finalizer,
    )
    monkeypatch.setattr(
        routes,
        "_asgi_selected_postgres_media_write_queue_finalize_save_task_builder",
        lambda _request: pytest.fail("combined identity edit selected legacy snapshot finalizer"),
    )

    selected = routes._edit_tags_queue_finalize_save_task_builder(
        object(),
        {
            "updates": {
                "C:/Music/Ovderhead/Old Album/01 First.flac": {
                    field: {
                        "album": "New Album",
                        "artist": "Overhead",
                        "album_artist": "Overhead",
                    }[field]
                    for field in changed_fields
                }
            }
        },
    )

    assert selected is targeted_finalizer


def test_postgres_combined_album_artist_identity_edit_is_targeted(monkeypatch):
    from music_app.services import scan_cache_persistence as persistence

    published = []
    monkeypatch.setattr(
        persistence, "_patch_structural_relation_projection",
        lambda connection, **kwargs: published.append((connection, kwargs)) or {},
    )
    paths, previous, _updated = _entries("Old Album")
    updated = {
        path: {
            **previous[path],
            "album": "New Album",
            "artist": "Overhead",
            "album_artist": "Overhead",
        }
        for path in paths
    }
    connection = StructuralTagEditConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)

    result = adapter.persist_structural_tag_edit(
        changed_paths=set(paths),
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"album", "artist", "album_artist"},
        rebuild_relation_projection=True,
    )

    assert result["destination_album_key"]
    assert result["destination_artist_name"] == "Overhead"
    assert len(published) == 1
    assert published[0][0] is connection
    assert published[0][1]["updated_entries"] == updated


@pytest.mark.parametrize(
    ("selected_count", "expected_source_album_vacated"),
    [(2, True), (1, False)],
)
def test_postgres_artist_rename_reports_complete_source_transfer(
    monkeypatch,
    selected_count,
    expected_source_album_vacated,
):
    from music_app.services import scan_cache_persistence

    paths, previous, _updated = _entries("Telepathic Minds")
    changed_paths = set(paths[:selected_count])
    updated = {
        path: {
            **previous[path],
            "artist": "Overhead",
            "album_artist": "Overhead",
        }
        for path in changed_paths
    }
    result_row = {
        **_successful_result(path_count=selected_count),
        "source_album_track_file_count": 2,
    }
    connection = StructuralTagEditConnection(result_row)
    adapter = _adapter(monkeypatch, connection)
    source_transfer_flags: list[bool] = []
    monkeypatch.setattr(
        scan_cache_persistence,
        "_patch_structural_relation_projection",
        lambda _connection, *, source_album_vacated, **_kwargs: (
            source_transfer_flags.append(source_album_vacated)
            or {"projection_mode": "targeted"}
        ),
    )

    result = adapter.persist_structural_tag_edit(
        changed_paths=changed_paths,
        previous_file_entries=previous,
        updated_file_entries=updated,
        changed_field_names={"artist", "album_artist"},
        rebuild_relation_projection=True,
    )

    assert source_transfer_flags == [expected_source_album_vacated]
    assert result["destination_album_key"]
    assert result["destination_artist_name"] == "Overhead"


def test_selected_postgres_year_only_edit_uses_targeted_structural_finalizer(
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as routes

    targeted_finalizer = object()
    monkeypatch.setattr(
        routes,
        "_is_selected_postgres_library_browse_request",
        lambda _request: True,
    )
    monkeypatch.setattr(
        routes,
        "_has_edit_tags_media_write_fields",
        lambda _payload: True,
    )
    monkeypatch.setattr(
        routes,
        "_asgi_selected_postgres_structural_tag_edit_queue_finalize_save_task_builder",
        lambda _request: targeted_finalizer,
    )
    monkeypatch.setattr(
        routes,
        "_asgi_selected_postgres_media_write_queue_finalize_save_task_builder",
        lambda _request: pytest.fail("year-only edit selected the snapshot finalizer"),
    )

    selected = routes._edit_tags_queue_finalize_save_task_builder(
        object(),
        {
            "updates": {
                "C:/Music/Artist/Old Album/01 First.flac": {"year": "2014"},
            }
        },
    )

    assert selected is targeted_finalizer


def test_selected_postgres_track_number_edit_uses_targeted_inventory_finalizer(
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as routes

    targeted_finalizer = object()
    monkeypatch.setattr(
        routes,
        "_is_selected_postgres_library_browse_request",
        lambda _request: True,
    )
    monkeypatch.setattr(
        routes,
        "_has_edit_tags_media_write_fields",
        lambda _payload: True,
    )
    monkeypatch.setattr(
        routes,
        "_asgi_selected_postgres_structural_tag_edit_queue_finalize_save_task_builder",
        lambda _request: targeted_finalizer,
    )
    monkeypatch.setattr(
        routes,
        "_asgi_selected_postgres_media_write_queue_finalize_save_task_builder",
        lambda _request: pytest.fail("track-number edit selected the snapshot finalizer"),
    )

    selected = routes._edit_tags_queue_finalize_save_task_builder(
        object(),
        {
            "updates": {
                "C:/Music/Artist/Album/14 Fourteenth.flac": {"track_number": "14"},
                "C:/Music/Artist/Album/15 Fifteenth.flac": {"track_number": "15"},
            }
        },
    )

    assert selected is targeted_finalizer


def test_selected_postgres_mixed_structural_edit_uses_targeted_finalizer(
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as routes

    snapshot_finalizer = object()
    monkeypatch.setattr(
        routes,
        "_is_selected_postgres_library_browse_request",
        lambda _request: True,
    )
    monkeypatch.setattr(
        routes,
        "_has_edit_tags_media_write_fields",
        lambda _payload: True,
    )
    monkeypatch.setattr(
        routes,
        "_asgi_selected_postgres_structural_tag_edit_queue_finalize_save_task_builder",
        lambda _request: snapshot_finalizer,
    )
    monkeypatch.setattr(
        routes,
        "_asgi_selected_postgres_media_write_queue_finalize_save_task_builder",
        lambda _request: pytest.fail("mixed edit selected full snapshot finalizer"),
    )

    selected = routes._edit_tags_queue_finalize_save_task_builder(
        object(),
        {
            "updates": {
                "C:/Music/Artist/Old Album/01 First.flac": {
                    "album": "New Album",
                    "year": "2014",
                },
            }
        },
    )

    assert selected is snapshot_finalizer


def test_selected_postgres_structural_finalizer_uses_authoritative_album_finder(monkeypatch):
    from types import SimpleNamespace
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services.log_history import HistoryScope

    request = SimpleNamespace(state=SimpleNamespace(
        history_scope=HistoryScope(account_id=7, library_id=9, origin_kind="request"),
    ))
    authoritative_finder = object()
    captured: dict[str, object] = {}

    monkeypatch.setattr(
        routes,
        "_postgres_album_finder_for_track_paths",
        lambda received_request: (
            authoritative_finder
            if received_request is request
            else pytest.fail("structural finalizer used the wrong request")
        ),
    )
    monkeypatch.setattr(
        routes,
        "queue_finalize_structural_tag_edit_save_task",
        lambda **kwargs: captured.update(kwargs),
    )

    queue_finalize = routes._asgi_selected_postgres_structural_tag_edit_queue_finalize_save_task_builder(
        request
    )
    queue_finalize(config={})

    assert captured["find_albums_by_track_paths"] is authoritative_finder


def test_full_snapshot_prepared_before_targeted_rename_is_rejected_by_inventory_revision(monkeypatch):
    from music_app.services import scan_cache_persistence

    class RevisionConnection(StructuralTagEditConnection):
        def execute(self, sql, params=None):
            normalized_sql = _normalized_sql(sql)
            if "inventory_mutation_revision" in normalized_sql and "select" in normalized_sql:
                self.executed.append((sql, params))
                return FakeCursor([{"inventory_mutation_revision": 1}])
            return super().execute(sql, params)

    connection = RevisionConnection(_successful_result())
    adapter = _adapter(monkeypatch, connection)
    received_separate_release_keys: list[set[str] | None] = []
    monkeypatch.setattr(
        adapter,
        "_build_albums",
        lambda _cache, selected: received_separate_release_keys.append(selected) or [],
    )
    monkeypatch.setattr(
        scan_cache_persistence,
        "_inventory_rows_from_albums",
        lambda _cache, _albums: ([], [], [], [], []),
    )

    with pytest.raises(
        scan_cache_persistence.ScanCachePublicationSuperseded,
        match="inventory.*changed|structural.*edit",
    ):
        adapter.save_snapshot(
            {},
            "root-identity",
            1.0,
            expected_inventory_mutation_revision=0,
            separate_release_keys={"artist::album"},
        )

    assert received_separate_release_keys == [{"artist::album"}]
    assert all(
        "insert into library.local_albums" not in _normalized_sql(sql)
        and "insert into library.local_tracks" not in _normalized_sql(sql)
        and "insert into library.local_track_files" not in _normalized_sql(sql)
        for sql, _params in connection.executed
    )


def test_live_postgres_tag_save_skips_a_file_that_moved_to_another_album():
    """Details loaded before a move still list the moved file; a save from them skips that
    file (real inventory, grouped as the gallery groups it), and it saves from the album
    that now holds it."""
    database_url = _isolated_runtime_database_url_or_skip()
    if not _ISOLATED_SETUP_DATABASE_URL:
        pytest.skip("Isolated setup is required for the tag-save membership contract.")
    isolatedPostgres.prepare_isolated_database(_ISOLATED_SETUP_DATABASE_URL, database_url)
    from music_app.routes.api_wave_a_asgi_routes import _edit_tags_files_outside_album
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    token = uuid4().hex
    artist = f"Membership Artist {token}"
    root = f"C:/__tag_save_membership__/{token}"
    layout = {"Source": [f"{root}/Source/01 - Stays.mp3", f"{root}/Source/02 - Moved.mp3"],
              "Source 2": []}
    moved_path = layout["Source"][1]
    with psycopg.connect(database_url) as connection:
        library_id = connection.execute(
            """select libraries.id from app.bootstrap_owners owners
               join library.libraries libraries on libraries.owner_account_id=owners.account_id
               where owners.owner_key='local-bootstrap-owner'
                 and libraries.name='Local Library' and libraries.library_kind='local'"""
        ).fetchone()[0]
        artist_id = connection.execute(
            """insert into library.local_artists(library_id,artist_key,name,metadata)
               values(%s,%s,%s,'{}'::jsonb) returning id""",
            (library_id, artist.casefold(), artist),
        ).fetchone()[0]
        album_ids = {}
        for title in layout:
            album_ids[title] = connection.execute(
                """insert into library.local_albums
                   (library_id,artist_id,album_key,title,release_year,metadata)
                   values(%s,%s,%s,%s,2026,%s::jsonb) returning id""",
                (library_id, artist_id, f"{artist.casefold()}::{title.casefold()}", title,
                 json.dumps({"album_artist": artist})),
            ).fetchone()[0]
        for index, path in enumerate(layout["Source"], start=1):
            # The second file has moved: its track now belongs to "Source 2".
            title = "Source 2" if path == moved_path else "Source"
            entry = {"path": path, "album": title, "album_artist": artist, "artist": artist,
                     "title": f"Track {index}", "track_number": str(index), "disc_number": "1",
                     "year": 2026}
            track_id = connection.execute(
                """insert into library.local_tracks
                   (library_id,album_id,artist_id,track_key,title,track_number,metadata)
                   values(%s,%s,%s,%s,%s,%s,%s::jsonb) returning id""",
                (library_id, album_ids[title], artist_id, f"membership-{token}-{index}",
                 entry["title"], index, json.dumps({"album": title})),
            ).fetchone()[0]
            connection.execute(
                """insert into library.local_track_files(track_id,private_path,metadata)
                   values(%s,%s,jsonb_build_object('scan_cache',jsonb_build_object(
                     'source','scan_cache','stale',false,'file_entry',%s::jsonb)))""",
                (track_id, path, json.dumps(entry)),
            )
        connection.commit()

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": database_url}
    current = PostgresLibraryBrowseRepository(config).build_album_payloads_by_track_paths(
        set(layout["Source"]))
    source = next(album for album in current if album.get("album_id") == album_ids["Source"])
    destination = next(album for album in current if album.get("album_id") == album_ids["Source 2"])
    assert {track["path"] for track in source["tracks"]} == {layout["Source"][0]}

    repository = PostgresLibraryBrowseRepository(config)

    def outside(album, edited):
        current = repository.build_album_payloads_by_track_paths(
            set(edited) | {track["path"] for track in album["tracks"]})
        return _edit_tags_files_outside_album(album, set(edited), current)

    # The stale album still lists the moved file: that file is skipped, the other is not.
    stale = {**source, "tracks": [{"path": path} for path in layout["Source"]]}
    assert outside(stale, layout["Source"]) == [moved_path]
    assert outside(stale, [moved_path]) == [moved_path]
    assert outside(stale, [layout["Source"][0]]) == []
    # From the album that holds it now, the moved file saves.
    assert outside(destination, [moved_path]) == []



def _relation_journal(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        album_ids = [row["album_id"] for row in connection.execute(
            "select album_id from library.local_relation_dirty_albums order by album_id").fetchall()]
        status = connection.execute("""select metadata #>> '{scan_cache,relation_projection,status}' as status
            from library.libraries where name='Local Library' and library_kind='local'""").fetchone()["status"]
    return album_ids, status


def _album_titles_by_track(fixture, entries):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        rows = connection.execute("""select files.private_path, albums.title
            from library.local_track_files files join library.local_tracks tracks on tracks.id=files.track_id
            left join library.local_albums albums on albums.id=tracks.album_id
            where files.private_path=any(%s::text[])""", (sorted(entries),)).fetchall()
    return {row["private_path"]: row["title"] for row in rows}


def _save_album_edit(fixture, entries, paths, album):
    _save_tag_edit(fixture, entries, paths, album=album)


def _save_tag_edit(fixture, entries, paths, **values):
    """One Edit Tags save of these fields, persisted as the route does (no inline relation publication)."""
    previous = {path: dict(entries[path]) for path in paths}
    updated = {path: {**entries[path], **values} for path in paths}
    fixture.adapter.validate_structural_tag_edit(changed_paths=set(paths), previous_file_entries=previous,
        updated_file_entries=updated, changed_field_names=set(values))
    fixture.adapter.persist_structural_tag_edit(changed_paths=set(paths), previous_file_entries=previous,
        updated_file_entries=updated, changed_field_names=set(values))
    entries.update(updated)


def _assert_save_left_only_album_journal(fixture, step):
    album_ids, status = _relation_journal(fixture)
    assert status == "ready", f"{step}: the save marked the relation index {status!r} without publishing it"
    assert album_ids and all(album_id > 0 for album_id in album_ids), (
        f"{step}: the save journaled a library-wide change {album_ids}; later saves would be refused")


def _refresh_after_save(fixture, step):
    from music_app.services.scoped_relation_projection import ensure_pending_relation_projection_ready
    assert ensure_pending_relation_projection_ready(fixture.config).get("initialized")
    assert _relation_journal(fixture) == ([], "ready"), f"{step}: the background refresh left pending work"


def _seed_split_merge_album(fixture, monkeypatch):
    from music_app.services import gallery_projection_postgres
    scheduled = []
    # The background refresh each save schedules runs explicitly, so every step is observable.
    monkeypatch.setattr(gallery_projection_postgres, "_schedule_gallery_projection_refresh",
                        lambda *args, **kwargs: scheduled.append(kwargs))
    entries = {}
    for number, title in enumerate(("Храм", "Российское танго", "В последнюю осень", "Революция"), start=1):
        entry = fixture.entry(f"ДДТ/2001 - Ремиксы/{number:02d}. {title}.flac", artist="ДДТ", album="Ремиксы")
        entry.update(album_artist="ДДТ", title=title, track_number=number)
        entries[entry["path"]] = entry
    other = fixture.entry("ДДТ/1999 - Другой/01. Другой.flac", artist="ДДТ", album="Другой")
    other["album_artist"] = "ДДТ"
    fixture.seed(*entries.values(), other)
    assert _relation_journal(fixture) == ([], "ready")
    return entries, {other["path"]: other}, scheduled


def test_live_postgres_split_merge_split_never_strands_the_relation_index(watcher_repair_inventory, monkeypatch):
    fixture = watcher_repair_inventory
    entries, other, scheduled = _seed_split_merge_album(fixture, monkeypatch)
    first_half, second_half = sorted(entries)[:2], sorted(entries)[2:]

    _save_album_edit(fixture, entries, second_half, "Ремиксы2")
    _assert_save_left_only_album_journal(fixture, "split")
    # Another album saved before the background refresh runs is not refused.
    _save_album_edit(fixture, other, list(other), "Другой2")
    _assert_save_left_only_album_journal(fixture, "unrelated save before refresh")
    _refresh_after_save(fixture, "split")
    assert set(_album_titles_by_track(fixture, entries).items()) == {
        *((path, "Ремиксы") for path in first_half), *((path, "Ремиксы2") for path in second_half)}

    _save_album_edit(fixture, entries, second_half, "Ремиксы")
    _assert_save_left_only_album_journal(fixture, "merge back")
    _refresh_after_save(fixture, "merge back")
    assert set(_album_titles_by_track(fixture, entries).values()) == {"Ремиксы"}

    _save_album_edit(fixture, entries, second_half, "Ремиксы2")
    _assert_save_left_only_album_journal(fixture, "split again")

    # Merge both halves at once, before any background refresh ran: the save
    # publishes the split's journal itself instead of refusing. Selecting both
    # halves saves two source albums in one transaction.
    _save_album_edit(fixture, entries, sorted(entries), "Ремиксы")
    _assert_save_left_only_album_journal(fixture, "merge both halves")
    _refresh_after_save(fixture, "merge both halves")
    assert set(_album_titles_by_track(fixture, entries).values()) == {"Ремиксы"}
    assert scheduled, "Each structural save must still schedule its background refresh."


def _album_credits(fixture, entries):
    """Each album holding these tracks: its credited artists and kinds, its featured names, and
    every artist the gallery membership lists for it."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        albums = connection.execute("""select distinct albums.id, albums.album_key, albums.metadata
            from library.local_track_files files join library.local_tracks tracks on tracks.id=files.track_id
            join library.local_albums albums on albums.id=tracks.album_id
            where files.private_path=any(%s::text[])""", (sorted(entries),)).fetchall()
        result = {}
        for album in albums:
            credits = connection.execute("""select artists.name, credits.featured_kind
                from library.local_album_featured_artists credits
                join library.local_artists artists on artists.id=credits.artist_id
                where credits.album_id=%s""", (album["id"],)).fetchall()
            members = connection.execute("""select distinct artist_display from library.gallery_membership_entries
                where album_key=%s""", (album["album_key"],)).fetchall()
            result[album["album_key"]] = {
                "credits": {(row["name"], row["featured_kind"]) for row in credits},
                "featured_artists": album["metadata"].get("featured_artists"),
                "gallery_artists": {row["artist_display"] for row in members},
            }
    return result


def test_live_postgres_album_artist_split_and_restore_credit_only_each_albums_own_artists(
    watcher_repair_inventory, monkeypatch,
):
    """Owner report (2026-11-24): giving some of an album's tracks a new Album Artist and then the
    old one back left the new artist credited as an owner of the old album, so the artist tree kept
    the new artist with an empty gallery; the split also credited the old artist as an owner of the
    new album, which showed it in the old artist's gallery twice."""
    from music_app.services import gallery_projection_postgres

    monkeypatch.setattr(gallery_projection_postgres, "_schedule_gallery_projection_refresh", lambda *a, **k: None)
    fixture = watcher_repair_inventory
    entries = {}
    for number, title in enumerate(("Grey Shore", "North Gate", "Glass Field", "Last Signal"), start=1):
        entry = fixture.entry(f"Fen Hollow/1999 - Grey Shore/{number:02d}. {title}.flac", artist="Fen Hollow",
                              album="Grey Shore")
        entry.update(album_artist="Fen Hollow", title=title, track_number=number)
        entries[entry["path"]] = entry
    fixture.seed(*entries.values())
    moved = sorted(entries)[1:3]

    _save_tag_edit(fixture, entries, moved, album_artist="Fen Hollow2")
    _refresh_after_save(fixture, "split")
    assert _album_credits(fixture, entries) == {
        "fen hollow::grey shore": {
            "credits": {("Fen Hollow", "owner")}, "featured_artists": [], "gallery_artists": {"Fen Hollow"},
        },
        "fen hollow2::grey shore": {
            "credits": {("Fen Hollow2", "owner"), ("Fen Hollow", "featured_track_artist")},
            "featured_artists": ["Fen Hollow"],
            "gallery_artists": {"Fen Hollow2", "Fen Hollow"},
        },
    }

    _save_tag_edit(fixture, entries, moved, album_artist="Fen Hollow")
    _refresh_after_save(fixture, "restore")
    assert _album_credits(fixture, entries) == {
        "fen hollow::grey shore": {
            "credits": {("Fen Hollow", "owner")}, "featured_artists": [], "gallery_artists": {"Fen Hollow"},
        },
    }


def _card_adapter(fixture):
    from music_app.services.cover_lookup_tasks_postgres import CoverLookupTasksPostgresAdapter

    return CoverLookupTasksPostgresAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": fixture.runtime_url}, connect=isolatedPostgres._connect)


def _drawer(adapter):
    page = adapter.load_notification_summary_page(limit=50, cursor=None, active_only=False)
    return [item["id"] for item in page["items"]], page["counts"]["total_count"]


def _seed_card(fixture, task_key, paths, name):
    """A finished Cover Look Up card of the album that holds ``paths``; returns that album's row."""
    from psycopg.types.json import Jsonb

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        album = connection.execute("""select distinct albums.id, albums.album_key, albums.library_id
            from library.local_track_files files join library.local_tracks tracks on tracks.id=files.track_id
            join library.local_albums albums on albums.id=tracks.album_id
            where files.private_path=any(%s::text[])""", (paths,)).fetchone()
        metadata = {"source_family": "runtime_cover_lookup_notifications_adapter", "track_paths": paths,
                    "notification_order_at": "2026-01-01T00:00:00Z",
                    "source_payload": {"track_paths": paths, "album_payload": {
                        "id": album["id"], "key": album["album_key"], "name": name, "track_paths": paths}}}
        connection.execute("""insert into ops.cover_lookup_tasks (library_id,task_key,status,album_key,metadata)
            values(%s,%s,'completed',%s,%s)""", (album["library_id"], task_key, album["album_key"], Jsonb(metadata)))
        connection.commit()
    return album


def _card(fixture, task_key):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute(
            "select album_key, metadata from ops.cover_lookup_tasks where task_key=%s", (task_key,)).fetchone()


def _album_ids_of(fixture, paths):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return [row["album_id"] for row in connection.execute(
            """select distinct tracks.album_id from library.local_track_files files
               join library.local_tracks tracks on tracks.id=files.track_id
               where files.private_path=any(%s::text[])""", (paths,)).fetchall()]


def test_live_postgres_a_split_half_card_goes_to_the_album_when_its_songs_are_renamed_back(
        watcher_repair_inventory, monkeypatch):
    """Songs split off to a new name and renamed back went home: the half ends, and a card searched on it follows
    its songs onto the album with every one of the album's tracks, shown and counted in the drawer, so that
    splitting the album again opens the split chooser instead of one half's lookup."""
    fixture = watcher_repair_inventory
    entries, _other, _scheduled = _seed_split_merge_album(fixture, monkeypatch)
    second_half = sorted(entries)[2:]
    _save_album_edit(fixture, entries, second_half, "Ремиксы2")
    _refresh_after_save(fixture, "split")
    _seed_card(fixture, "half-card", second_half, "Ремиксы2")
    adapter = _card_adapter(fixture)

    _save_album_edit(fixture, entries, second_half, "Ремиксы")
    _refresh_after_save(fixture, "merge back")

    merged_id = _album_ids_of(fixture, sorted(entries))
    card = _card(fixture, "half-card")["metadata"]
    assert len(merged_id) == 1
    assert card["source_payload"]["album_payload"]["id"] == merged_id[0]
    assert card["source_payload"]["album_payload"]["name"] == "Ремиксы"
    assert sorted(card["track_paths"]) == sorted(entries)
    assert sorted(card["source_payload"]["track_paths"]) == sorted(entries)
    assert sorted(card["source_payload"]["album_payload"]["track_paths"]) == sorted(entries)
    assert card["source_payload"]["album_payload"]["track_count"] == len(entries)
    assert _drawer(adapter) == (["half-card"], 1) and adapter.load_notification("half-card")


def test_live_postgres_a_card_waits_with_its_album_while_its_songs_are_on_another_and_shows_again_on_their_return(
        watcher_repair_inventory, monkeypatch):
    """A card searched on an album stays with it when its songs are renamed onto another album that never held
    them: the album's row is kept, empty, and the card with it. While the row holds no songs the drawer neither
    lists nor counts the card, and the album that took the songs gets none of it; when the songs are renamed
    back the card is there again, as it was."""
    fixture = watcher_repair_inventory
    _entries, other, _scheduled = _seed_split_merge_album(fixture, monkeypatch)
    own = _seed_card(fixture, "own-card", list(other), "Другой")
    adapter = _card_adapter(fixture)
    assert _drawer(adapter) == (["own-card"], 1) and adapter.load_notification("own-card")
    saved = _card(fixture, "own-card")

    _save_album_edit(fixture, other, list(other), "Ремиксы")
    _refresh_after_save(fixture, "join")

    assert _album_ids_of(fixture, list(other)) != [own["id"]]
    assert _card(fixture, "own-card") == saved, "the card moved onto the album its songs joined"
    assert _drawer(adapter) == ([], 0), "a card of an album that holds no songs is listed or counted"
    assert adapter.load_notification("own-card") is None, "the card can still be opened by its id"

    _save_album_edit(fixture, other, list(other), "Другой")
    _refresh_after_save(fixture, "back")

    assert _album_ids_of(fixture, list(other)) == [own["id"]], "the songs did not return to their own album"
    assert _card(fixture, "own-card") == saved
    assert _drawer(adapter) == (["own-card"], 1), "the card is not shown again with its songs back"
    assert adapter.load_notification("own-card"), "the card cannot be opened with its songs back"


def test_live_postgres_stale_structural_mark_recovers_on_next_refresh(watcher_repair_inventory, monkeypatch):
    fixture = watcher_repair_inventory
    entries, _other, _scheduled = _seed_split_merge_album(fixture, monkeypatch)
    # What older builds left behind: a structural save marked the index stale with
    # no album rows journaled, so the library trigger journaled 0 and -1.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""update library.libraries set metadata=jsonb_set(metadata,'{scan_cache,relation_projection}',
            (metadata #> '{scan_cache,relation_projection}') || '{"status":"stale","rebuild_reason":"structural_tag_edit"}'::jsonb)
            where name='Local Library' and library_kind='local'""")
    assert _relation_journal(fixture) == ([-1, 0], "stale")

    _refresh_after_save(fixture, "recovery")
    _save_album_edit(fixture, entries, sorted(entries)[2:], "Ремиксы2")
    _assert_save_left_only_album_journal(fixture, "save after recovery")
    _refresh_after_save(fixture, "save after recovery")


def test_live_postgres_failed_refresh_retries_without_blocking_other_saves(watcher_repair_inventory, monkeypatch):
    from music_app.services import scoped_relation_projection
    fixture = watcher_repair_inventory
    entries, other, _scheduled = _seed_split_merge_album(fixture, monkeypatch)
    _save_album_edit(fixture, entries, sorted(entries)[2:], "Ремиксы2")
    finish = scoped_relation_projection._finish_publication
    failures = []

    def fail_once(*args, **kwargs):
        if not failures:
            failures.append(True)
            raise RuntimeError("simulated publication failure")
        return finish(*args, **kwargs)

    monkeypatch.setattr(scoped_relation_projection, "_finish_publication", fail_once)
    with pytest.raises(RuntimeError, match="simulated publication failure"):
        scoped_relation_projection.ensure_pending_relation_projection_ready(fixture.config)
    _assert_save_left_only_album_journal(fixture, "failed refresh")
    _save_album_edit(fixture, other, list(other), "Другой2")
    _assert_save_left_only_album_journal(fixture, "save after failed refresh")
    _refresh_after_save(fixture, "retried refresh")


def test_live_postgres_stale_gallery_baseline_never_refuses_a_save(watcher_repair_inventory, monkeypatch):
    """Hosted runs (11-18): after a restored database, membership stayed at an older generation,
    every pending publication failed and the first save was refused with a 500."""
    fixture = watcher_repair_inventory
    entries, _other, _scheduled = _seed_split_merge_album(fixture, monkeypatch)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            "update library.gallery_membership_headers set source_generation = source_generation - 1")

    _save_album_edit(fixture, entries, sorted(entries)[2:], "Ремиксы2")
    _assert_save_left_only_album_journal(fixture, "save on a stale gallery baseline")
    _refresh_after_save(fixture, "save on a stale gallery baseline")
    # Headers behind what the change log covers catch up in the background (#240, owner 12-04: never a
    # whole-scope snapshot in the drain); the drain's owner starts it after its commit, as here.
    from music_app.services import gallery_membership_catch_up
    from music_app.services.gallery_projection_postgres import start_queued_gallery_catch_up

    start_queued_gallery_catch_up(fixture.config, connect=isolatedPostgres._connect)
    gallery_membership_catch_up.wait_for_background_work()
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("""select bool_and(header.source_generation = state.generation) as current
            from library.gallery_membership_headers header
            join library.gallery_projection_state state using (library_id)""").fetchone()["current"]


def _gallery_publication_state(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        occurrences = connection.execute("""select scope_key, revision, count(*) as rows, max(staged_at) as staged_at
            from library.gallery_projection_occurrences group by scope_key, revision order by 1, 2""").fetchall()
        memberships = connection.execute("""select scope_key, album_key from library.gallery_membership_entries
            order by 1, 2""").fetchall()
    return occurrences, {(row["scope_key"], row["album_key"]) for row in memberships}


def test_live_postgres_album_saves_patch_membership_without_rewriting_the_library_copy(
        watcher_repair_inventory, monkeypatch):
    """A save costs its albums: the legacy ordinal copy of every gallery scope stays untouched."""
    fixture = watcher_repair_inventory
    entries, _other, _scheduled = _seed_split_merge_album(fixture, monkeypatch)
    occurrences_before, memberships_before = _gallery_publication_state(fixture)
    assert occurrences_before, "The fixture's full gallery seed must publish the legacy copy once."

    _save_album_edit(fixture, entries, sorted(entries)[2:], "Ремиксы2")
    _refresh_after_save(fixture, "split")
    occurrences_after, memberships_after = _gallery_publication_state(fixture)

    assert occurrences_after == occurrences_before
    split_keys = {album_key for _scope, album_key in memberships_after - memberships_before}
    assert split_keys and all("ремиксы2" in key for key in split_keys), (
        "The scoped membership patch must still publish the new album to every scope.")

    _save_album_edit(fixture, entries, sorted(entries)[2:], "Ремиксы")
    _refresh_after_save(fixture, "merge back")
    assert _gallery_publication_state(fixture) == (occurrences_before, memberships_before)


def test_live_postgres_journaled_album_merges_keys_and_keeps_its_first_revision(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    entry = fixture.entry("Journal/2001 - Album/01. Track.flac", artist="Journal", album="Album")
    fixture.seed(entry)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        album = connection.execute("""select albums.id, albums.library_id, albums.album_key
            from library.local_albums albums where albums.title='Album'""").fetchone()
        connection.execute("select library.mark_relation_album_dirty(%s,%s,'old-key')",
                           (album["library_id"], album["id"]))
        first = connection.execute("""select first_inventory_revision, first_gallery_generation
            from library.local_relation_dirty_albums where album_id=%s""", (album["id"],)).fetchone()
        connection.execute("""update library.libraries set metadata=jsonb_set(metadata,
            '{inventory_mutation_revision}', to_jsonb(coalesce((metadata->>'inventory_mutation_revision')::bigint,0)+5))
            where id=%s""", (album["library_id"],))
        connection.execute("select library.mark_relation_album_dirty(%s,%s,'older-key')",
                           (album["library_id"], album["id"]))
        journaled = connection.execute("""select album_keys, first_inventory_revision, first_gallery_generation
            from library.local_relation_dirty_albums where album_id=%s""", (album["id"],)).fetchone()
        connection.rollback()

    assert sorted(journaled["album_keys"]) == sorted({"old-key", "older-key", album["album_key"]})
    assert journaled["first_inventory_revision"] == first["first_inventory_revision"]
    assert journaled["first_gallery_generation"] == first["first_gallery_generation"]



def test_live_watcher_membership_context_uses_indexes_and_keeps_every_physical_sibling(
        watcher_repair_inventory, monkeypatch):
    """A watcher batch reads its albums' context by index, never the whole library."""
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services.album_local_membership import physical_album_root_sql

    fixture = watcher_repair_inventory
    disc_one = fixture.entry("Owner/Context Album/CD 1/01. One.flac", album="Context Album")
    disc_two = fixture.entry("Owner/Context Album/CD 2/01. Two.flac", album="Retagged Elsewhere")
    same_identity = fixture.entry("Owner/Loose Folder/03. Three.flac", album="Context Album")
    unrelated = fixture.entry("Owner/Unrelated Album/01. Other.flac", album="Unrelated Album")
    fixture.seed(disc_one, disc_two, same_identity, unrelated)

    captured = []
    restore = persistence._restore_structurally_inherited_covers

    def capture(file_cache, membership_context):
        captured.append(set(membership_context))
        return restore(file_cache, membership_context)

    monkeypatch.setattr(persistence, "_restore_structurally_inherited_covers", capture)
    # A progressive scan batch can hold one disc folder only.
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id=fixture.roots[0]["id"], active_file_entries={disc_one["path"]: dict(disc_one, title="One edited")},
    )
    assert captured and {disc_one["path"], disc_two["path"], same_identity["path"]} <= captured[0]
    assert unrelated["path"] not in captured[0]

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("set local enable_seqscan = off")
        plan = "\n".join(row["QUERY PLAN"] for row in connection.execute(
            "explain select id from library.local_track_files candidate where candidate.scan_cache_stale is false and "
            f"{physical_album_root_sql('candidate.private_path')} = any(%s::text[])", (["x"],)).fetchall())
    assert "local_track_files_active_physical_album_root_idx" in plan


def test_live_restored_track_keeps_its_album_folder_cover_across_the_next_folder_pass(
        watcher_repair_inventory, monkeypatch):
    """FTC-TAGS-009: after a moved track comes back, the next watcher or scan pass of the folder keeps the cover.

    The folder still holds a split-off album, so a fresh read sees two albums in one folder and drops the
    inferred folder cover; only the split-off track carries the inheritance mark. Owner (2026-11-17): the
    cover belongs to the folder, so every album in it keeps the cover (it is a folder default, not a user choice).
    """
    from types import SimpleNamespace

    from music_app.services import gallery_projection_postgres
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    fixture = watcher_repair_inventory
    # Each save's background refresh runs explicitly, as in the split/merge cases above.
    monkeypatch.setattr(gallery_projection_postgres, "_schedule_gallery_projection_refresh", lambda *a, **k: None)
    folder = Path(fixture.roots[0]["path"]) / "Owner" / "Split Album"
    folder.mkdir(parents=True, exist_ok=True)
    cover = folder / "cover.jpg"
    cover.write_bytes(b"folder cover")
    entries = {}
    for number in (1, 2, 3):
        entry = fixture.entry(f"Owner/Split Album/{number:02d}.flac", album="Split Album")
        entry.update(track_number=number, cover_path=str(cover), cover_selection_origin="automatic")
        entries[entry["path"]] = entry
    fixture.seed(*entries.values())
    first, second, _third = sorted(entries)

    _save_album_edit(fixture, entries, [first], "Split Album 2")
    _refresh_after_save(fixture, "first move")
    _save_album_edit(fixture, entries, [second], "Split Album 3")
    _refresh_after_save(fixture, "second move")
    _save_album_edit(fixture, entries, [first], "Split Album")
    _refresh_after_save(fixture, "restore")

    def album_covers():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            rows = connection.execute("""select albums.title, albums.cover_path
                from library.local_albums albums where albums.title like 'Split Album%%'
                  and exists (select 1 from library.local_tracks tracks join library.local_track_files files
                    on files.track_id=tracks.id and files.scan_cache_stale is false where tracks.album_id=albums.id)
                order by albums.title""").fetchall()
        return {row["title"]: row["cover_path"] for row in rows}

    assert album_covers() == {"Split Album": str(cover), "Split Album 3": str(cover)}

    # The folder pass a watcher event or scan runs next: a fresh read of every file in the folder.
    fixture.config["IMAGE_EXTENSIONS"] = {".jpg"}
    reread = {path: {key: value for key, value in entry.items()
                     if not key.startswith("cover_")} for path, entry in entries.items()}
    TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: dict(reread[str(path)]), wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(root_id="repair-main", paths=tuple(Path(path) for path in sorted(entries)),
                                deleted_paths=(), deleted_subtrees=(), moves=()))

    assert album_covers() == {"Split Album": str(cover), "Split Album 3": str(cover)}


def test_live_postgres_a_save_of_two_albums_carries_each_card_onto_the_merged_album(watcher_repair_inventory, monkeypatch):
    """PR #159 review M1: a save split into several groups (two source albums, one per group) rebinds each
    whole source album's Cover Look Up card, as a one-group save does, with the destination's final tracks."""
    from psycopg.types.json import Jsonb

    fixture = watcher_repair_inventory
    entries, other, _scheduled = _seed_split_merge_album(fixture, monkeypatch)
    everything = {**entries, **other}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for task_key, paths in (("first-card", sorted(entries)), ("second-card", sorted(other))):
            album = connection.execute("""select distinct albums.id, albums.album_key, albums.library_id, albums.title
                from library.local_track_files files join library.local_tracks tracks on tracks.id=files.track_id
                join library.local_albums albums on albums.id=tracks.album_id
                where files.private_path=any(%s::text[])""", (paths,)).fetchone()
            metadata = {"source_family": "runtime_cover_lookup_notifications_adapter", "track_paths": paths,
                        "notification_order_at": "2026-01-01T00:00:00Z",
                        "source_payload": {"track_paths": paths, "album_payload": {
                            "id": album["id"], "key": album["album_key"], "name": album["title"],
                            "track_paths": paths}}}
            connection.execute("""insert into ops.cover_lookup_tasks (library_id,task_key,status,album_key,metadata)
                values(%s,%s,'completed',%s,%s)""", (album["library_id"], task_key, album["album_key"], Jsonb(metadata)))
        connection.commit()

    _save_album_edit(fixture, everything, sorted(everything), "Сборник")
    _refresh_after_save(fixture, "merge two albums")

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        merged = connection.execute("""select distinct tracks.album_id from library.local_track_files files
            join library.local_tracks tracks on tracks.id=files.track_id where files.private_path=any(%s::text[])""",
            (sorted(everything),)).fetchall()
        cards = {row["task_key"]: row for row in connection.execute(
            "select task_key, album_key, metadata from ops.cover_lookup_tasks where task_key in ('first-card','second-card')")}
        merged_key = connection.execute("select album_key from library.local_albums where id=%s",
                                        (merged[0]["album_id"],)).fetchone()["album_key"]
    assert len(merged) == 1
    for task_key, card in cards.items():
        payload = card["metadata"]["source_payload"]["album_payload"]
        assert card["album_key"] == merged_key, task_key
        assert payload["id"] == merged[0]["album_id"], task_key
        assert payload["name"] == "Сборник", task_key
        assert sorted(card["metadata"]["track_paths"]) == sorted(everything), task_key
        assert payload["track_count"] == len(everything), task_key
