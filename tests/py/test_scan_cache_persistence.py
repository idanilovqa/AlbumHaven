from __future__ import annotations

import contextlib
import json
from pathlib import Path
import re
import threading
from types import SimpleNamespace

import pytest
from music_app.services.emptied_album_choices import KINDS
from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION
from tests.py.fake_server_cursor import NamedCursors


@pytest.fixture(autouse=True)
def _library_without_ordered_cover_selections(monkeypatch):
    """This module's fake connections hold no album with an ordered cover selection, so the scan's
    ordered-membership guard has nothing to verify; test_ordered_cover_scan_preservation.py owns it."""
    from music_app.services import scan_cache_persistence

    monkeypatch.setattr(
        scan_cache_persistence, "_assert_ordered_cover_album_membership_preserved", lambda *_args, **_kwargs: None,
    )


class FakeCursor:
    def __init__(self, rows=None):
        self._rows = list(rows or [])
        self.rowcount = len(self._rows)

    def fetchall(self):
        return list(self._rows)

    def fetchmany(self, size):
        taken, self._rows = self._rows[:size], self._rows[size:]
        return taken

    def fetchone(self):
        return self._rows[0] if self._rows else None


def test_cover_selection_batch_read_is_scoped_and_one_query(monkeypatch):
    from contextlib import nullcontext
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    calls = []
    def execute(sql, params):
        calls.append((sql, params))
        return FakeCursor([{"album_id": 12, "cover_path": "parent/selected.jpg", "cover_selection_origin": "user"}])
    adapter = PostgresScanCacheAdapter({})
    monkeypatch.setattr(adapter, "_connect_to_database", lambda: nullcontext(SimpleNamespace(execute=execute)))
    assert adapter.load_cover_selections({12, 99}) == {12: {"selected_cover_path": "parent/selected.jpg", "cover_selection_origin": "user"}}
    assert len(calls) == 1
    sql, params = calls[0]
    assert params["album_ids"] == [12, 99]
    for scope in ("owner.account_id = lib.owner_account_id", "owner.owner_key = 'local-bootstrap-owner'", "lib.library_kind = 'local'", "root.library_id = album.library_id", "root.is_active is true", "track.library_id = album.library_id", "file.scan_cache_stale is false"):
        assert scope in sql
    assert adapter.load_cover_selections(set()) == {}
    assert len(calls) == 1


def test_explicit_cover_provenance_is_written_only_by_selection_and_preserved_by_upgrade():
    from music_app.services.scan_cache_persistence import _persist_local_cover_selection_sql

    explicit = _persist_local_cover_selection_sql(include_origin=True, include_explicit_selection=True)
    assert "'cover_selection_provenance', 'explicit'" in explicit
    upgrade = _persist_local_cover_selection_sql(include_origin=True)
    assert "'cover_selection_provenance', 'explicit'" not in upgrade
    assert "coalesce(library.local_albums.metadata, '{}'::jsonb)" in upgrade
    cleared = _persist_local_cover_selection_sql(include_clear_selection=True)
    assert "'cover_selection_provenance'" in cleared
    assert "'cover_selection_repair_previous'" in cleared


def test_automatic_write_stamp_is_set_only_by_the_file_writer_and_removed_by_every_other_selection():
    from music_app.services.scan_cache_persistence import _persist_local_cover_selection_sql

    stamped = _persist_local_cover_selection_sql(include_origin=True, include_automatic_write=True)
    assert "'cover_automatic_write', jsonb_build_object(" in stamped
    assert "'album_id', library.local_albums.id" in stamped
    for options in ({}, {"include_origin": True}, {"include_linked_remote": True}, {"include_clear_selection": True}):
        sql = _persist_local_cover_selection_sql(**options)
        assert "'cover_automatic_write', jsonb_build_object(" not in sql, options
        album_update = sql.split("updated_albums as", 1)[1].split("updated_track_files as", 1)[0]
        assert "'cover_automatic_write'" in album_update, f"{options} keeps an earlier write's stamp"


@pytest.mark.parametrize("updates_release_year", [False, True])
def test_a_split_album_never_inherits_the_automatic_write_stamp(updates_release_year):
    from music_app.services.scan_cache_persistence import _persist_structural_album_tag_edit_sql

    sql = _persist_structural_album_tag_edit_sql(updates_release_year=updates_release_year)
    inserted = sql.split("inserted_destination_album as (", 1)[1].split("destination_album as materialized", 1)[0]
    assert "- 'cover_automatic_write'" in inserted


def test_a_semantic_album_merge_never_copies_the_automatic_write_stamp():
    from music_app.services.scan_cache_persistence import _reconcile_semantic_local_albums_sql

    sql = " ".join(_reconcile_semantic_local_albums_sql())
    candidates = sql.split("metadata_candidates as (", 1)[1].split("metadata_values as (", 1)[0]
    assert "metadata_entry.key <> 'cover_automatic_write'" in candidates


def test_the_automatic_write_lookup_reads_no_track_paths():
    from music_app.services.user_cover_choice import _AUTOMATIC_WRITES_SQL

    assert "array_agg" not in _AUTOMATIC_WRITES_SQL, "both callers discard them"
    assert "track_paths" not in _AUTOMATIC_WRITES_SQL


def test_load_separate_release_keys_accepts_dict_rows():
    from music_app.services.scan_cache_persistence import _load_separate_release_keys

    connection = SimpleNamespace(
        execute=lambda _sql: FakeCursor([
            {"release_key": " artist::album "},
            {"release_key": ""},
        ])
    )

    assert _load_separate_release_keys(connection) == {"artist::album"}


class FakeConnection(NamedCursors):
    def __init__(self, *, snapshot_rows=None, file_rows=None, bootstrap_ready=True, relation_ready=False):
        from music_app.services import relation_projection_postgres as relations
        from music_app.services import scoped_relation_projection as scoped

        self.executed = []
        self._snapshot_rows = list(snapshot_rows or [])
        self._file_rows = list(file_rows or [])
        self._bootstrap_ready = bootstrap_ready
        self.exit_exc_type = None
        self.commit_calls = 0
        self.pipeline_entries = 0
        self.pipeline_exits = 0
        self.pipeline_active = False
        self.pipeline_execute_counts = []
        self.execute_pipeline_states = []
        metadata = relations.build_ready_relation_projection_metadata(
            "a" * 64, reason="scan", duration_ms=1.0,
        )
        if self._snapshot_rows:
            stored_metadata = self._snapshot_rows[0].get("scan_cache", {}).get("relation_projection")
            if isinstance(stored_metadata, dict):
                metadata = dict(stored_metadata)
        self.relation_context = {
            "library_id": 1,
            "metadata": metadata,
            "relations_last_built": 10.0,
            "inventory_mutation_revision": 0,
            "normalized_builder_version": relations.RELATION_PROJECTION_BUILDER_VERSION if relation_ready else None,
            "normalized_source_fingerprint": metadata.get("source_fingerprint") if relation_ready else None,
            "normalized_publication_xid": "1" if relation_ready else None,
            "gallery_generation": 1,
            "gallery_owned": False,
        }
        self.compatibility_state = {
            "legacy_semantics": scoped.LEGACY_ALIAS_POLICY,
            "current_semantics": scoped.CURRENT_ALIAS_POLICY,
            "source_fingerprint": metadata.get("source_fingerprint"),
            "publication_xid": "1",
        } if relation_ready else {}
        self.gallery_headers = [{"source_generation": 1}]
        self.relation_dirty_rows = []
        from tests.py.test_relation_projection_postgres import _ProjectionDatabase

        snapshot = self._snapshot_rows[0].get("scan_cache", {}) if self._snapshot_rows else {}
        self.projection_database = _ProjectionDatabase(scan_cache=snapshot)
        self.projection_connection = self.projection_database.connect("unused-test-connection")

    def normalized_projection_state(self):
        context = self.relation_context
        metadata = context["metadata"]
        return {
            "normalized_relation_initialized": context["normalized_builder_version"] is not None,
            "normalized_relation_dirty": bool(self.relation_dirty_rows),
            "normalized_relation_ready": (
                context["normalized_builder_version"] is not None
                and not self.relation_dirty_rows
                and context["normalized_builder_version"] == metadata.get("builder_version")
                and context["normalized_source_fingerprint"] == metadata.get("source_fingerprint")
                and self.compatibility_state.get("source_fingerprint") == context["normalized_source_fingerprint"]
                and self.compatibility_state.get("publication_xid") == context["normalized_publication_xid"]
            ),
        }

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.exit_exc_type = exc_type
        return False

    def execute(self, sql, params=None):
        from music_app.services import relation_projection_postgres as relations
        from music_app.services import scoped_relation_projection as scoped

        self.executed.append((sql, params))
        self.execute_pipeline_states.append(self.pipeline_active)
        if self.pipeline_active:
            self.pipeline_execute_counts[-1] += 1
        if sql == scoped._CONTEXT:
            return FakeCursor([self.relation_context] if self._bootstrap_ready else [])
        if "as known_tracks" in sql:  # a library the planner knows: no save here is a bulk one
            return FakeCursor([{"known_tracks": 1_000_000.0, "allowed": True}])
        if "select context.normalized_builder_version=" in sql:
            context = self.relation_context
            metadata = context["metadata"]
            compatibility = self.compatibility_state
            ready = (
                self._bootstrap_ready
                and metadata.get("status") == "ready"
                and metadata.get("builder_version") == params["relation_version"]
                and context["normalized_builder_version"] == params["relation_version"]
                and context["normalized_source_fingerprint"] == metadata.get("source_fingerprint")
                and compatibility.get("source_fingerprint") == context["normalized_source_fingerprint"]
                and compatibility.get("publication_xid") == context["normalized_publication_xid"]
                and compatibility.get("legacy_semantics") == scoped.LEGACY_ALIAS_POLICY
                and compatibility.get("current_semantics") == scoped.CURRENT_ALIAS_POLICY
                and not self.relation_dirty_rows
                and bool(self.gallery_headers)
                and all(row["source_generation"] == context["gallery_generation"] for row in self.gallery_headers)
            )
            return FakeCursor([{"ready": ready}])
        if "from library.local_relation_compatibility_state" in sql:
            return FakeCursor([self.compatibility_state] if self.compatibility_state else [])
        normalized = _normalized_sql(sql)
        if normalized.startswith("select library.local_relation_compatibility_views(") or normalized.startswith("select metadata #> '{scan_cache,relation_views}' as views"):
            snapshot = self._snapshot_rows[0].get("scan_cache", {}) if self._snapshot_rows else {}
            return FakeCursor([{"views": snapshot.get("relation_views")}])
        if normalized.startswith("select md5(library.local_relation_compatibility_views("):
            snapshot = self._snapshot_rows[0].get("scan_cache", {}) if self._snapshot_rows else {}
            return FakeCursor([{"digest": repr(snapshot.get("relation_views"))}])
        if normalized.startswith("select generation, last_invalidation_xid="):
            return FakeCursor([{"generation": self.relation_context["gallery_generation"], "owned": True}])
        if normalized.startswith("select * from library.local_relation_dirty_albums"):
            return FakeCursor(self.relation_dirty_rows)
        if any(operation in normalized for operation in (
            "insert into library.local_tracks", "update library.local_tracks",
            "update library.local_track_files", "insert into library.local_track_files",
        )):
            self.relation_dirty_rows = [{
                "album_id": 0, "album_keys": [], "first_inventory_revision": 0,
                "first_gallery_generation": self.relation_context["gallery_generation"],
                "first_change_xid": "1",
            }]
        if (
            normalized.startswith("select to_regclass('library.gallery_projection_state')")
            or normalized.startswith("select id,album_key from library.local_albums")
            or normalized.startswith("delete from library.local_relation_")
            or normalized.startswith("insert into library.local_relation_")
            or (normalized.startswith("select ") and " from library.local_relation_" in normalized and "order by" in normalized)
        ):
            return self.projection_connection.execute(sql, params)
        if "bootstrap_context_ready" in sql:
            return FakeCursor([{"bootstrap_context_ready": 1}] if self._bootstrap_ready else [])
        if "watch_health_load" in sql:
            return FakeCursor([{"library_watch_health": {}}])
        if "metadata -> 'scan_cache'" in sql:
            return FakeCursor(self._snapshot_rows)
        if "owner_artist_id" in sql and "track_file_id" in sql:
            return FakeCursor(self.projection_database.source_rows)
        if sql == relations._load_relation_projection_sql():
            snapshot = self._snapshot_rows[0].get("scan_cache", {}) if self._snapshot_rows else {}
            return FakeCursor([{
                **snapshot,
                "artist_search_projection": self.projection_connection.search_projection,
                **self.normalized_projection_state(),
            }])
        if "publish_local_artist_search_projection_diff" in sql:
            rows = getattr(params["rows"], "obj", params["rows"])
            return FakeCursor([{"changed_row_count": len(rows)}])
        if "local_track_files.metadata #> '{scan_cache,file_entry}'" in sql:
            return FakeCursor(self._file_rows)
        return FakeCursor()

    def commit(self):
        self.commit_calls += 1

    def transaction(self):
        # The relation publication's savepoint: nothing to roll back in the fake.
        return contextlib.nullcontext()

    def pipeline(self):
        connection = self

        class FakePipeline:
            def __enter__(self):
                connection.pipeline_entries += 1
                connection.pipeline_active = True
                connection.pipeline_execute_counts.append(0)
                return self

            def __exit__(self, exc_type, exc, traceback):
                connection.pipeline_active = False
                connection.pipeline_exits += 1
                return False

        return FakePipeline()


def _normalized_sql(sql):
    return " ".join(sql.casefold().split())


def test_cue_track_rows_preserve_source_independent_identity_across_reorder():
    from music_app.services.cue_program import CueProgram, CueTrack
    from music_app.services.scan_cache_persistence import _cue_track_rows

    def program(tracks):
        return CueProgram(
            album_title="Album",
            performer="Artist",
            files=("image.flac",),
            tracks=tuple(tracks),
            revision_sha256="a" * 64,
            problems=(),
        )

    first = CueTrack(1, "AUDIO", "First", "Artist", "image.flac", (), start_frame=0, end_frame=75)
    second = CueTrack(2, "AUDIO", "Second", "Artist", "image.flac", (), start_frame=75, end_frame=225)

    original = _cue_track_rows(program((first, second)))
    reordered = _cue_track_rows(program((second, first)))

    assert {row["title"]: row["track_key"] for row in original} == {
        row["title"]: row["track_key"] for row in reordered
    }
    assert [row["program_ordinal"] for row in reordered] == [0, 1]


def test_a_folded_pregap_keeps_every_tracks_identity():
    """Track 1 starts at frame 0 once its short pregap plays as its start; its identity still measures from the
    sheet's INDEX 01, so its row (with its loops and history) and every later track's are the same rows."""
    from dataclasses import replace

    from music_app.services.cue_program import parse_cue_program, resolve_cue_timeline
    from music_app.services.scan_cache_persistence import _cue_track_rows

    sheet = ('TITLE "Album"\nPERFORMER "Artist"\nFILE image.flac WAVE\n  TRACK 01 AUDIO\n    TITLE "First"\n'
             '    INDEX 01 00:00:30\n  TRACK 02 AUDIO\n    TITLE "Second"\n    INDEX 01 01:00:00\n')
    folded = resolve_cue_timeline(parse_cue_program(sheet, source_name="album.cue"), media_frames={"image.flac": 9_000})
    first, second = folded.tracks
    assert first.start_frame == 0
    unfolded = replace(folded, tracks=(replace(first, start_frame=30), second))

    assert [row["track_key"] for row in _cue_track_rows(folded)] == [
        row["track_key"] for row in _cue_track_rows(unfolded)]
    assert [row["duration_frames"] for row in _cue_track_rows(folded)] == [4_500, 4_500]


def test_cue_track_rows_disambiguate_duplicate_evidence_and_reject_unresolved_tracks():
    from music_app.services.cue_program import CueProgram, CueTrack
    from music_app.services.scan_cache_persistence import _cue_track_rows

    duplicate = CueTrack(1, "AUDIO", "Same", "Artist", "image.flac", (), start_frame=0, end_frame=75)
    program = CueProgram("Album", "Artist", ("image.flac",), (duplicate, duplicate), "b" * 64, ())

    rows = _cue_track_rows(program)

    assert len({row["track_key"] for row in rows}) == 2
    unresolved = CueProgram(
        "Album", "Artist", ("image.flac",),
        (CueTrack(1, "AUDIO", "Same", "Artist", "image.flac", (), start_frame=0),),
        "c" * 64, (),
    )
    with pytest.raises(ValueError, match="resolved"):
        _cue_track_rows(unresolved)


def test_cue_track_rows_use_musicbrainz_identity_before_mutable_metadata():
    from music_app.services.cue_program import CueProgram, CueTrack
    from music_app.services.scan_cache_persistence import _cue_track_rows

    provenance = (("REM", "MUSICBRAINZ_TRACKID", "12345678-1234-1234-1234-123456789ABC"),)
    original = CueProgram("Old Album", "Old Artist", ("image.flac",), (
        CueTrack(1, "AUDIO", "Old Title", "Old Artist", "image.flac", (),
                 start_frame=0, end_frame=75, provenance=provenance),
    ), "a" * 64, ())
    corrected = CueProgram("New Album", "New Artist", ("renamed.flac",), (
        CueTrack(8, "AUDIO", "New Title", "New Artist", "renamed.flac", (),
                 start_frame=100, end_frame=175, provenance=provenance),
    ), "b" * 64, ())

    original_row = _cue_track_rows(original)[0]
    assert original_row["track_key"] == _cue_track_rows(corrected)[0]["track_key"]
    assert original_row["provenance"] == provenance


def test_persist_cue_program_revision_replaces_segments_in_one_commit(monkeypatch):
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services.cue_program import CueProgram, CueTrack
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    tracks = (
        CueTrack(1, "AUDIO", "First", "Artist", "image.flac", (), start_frame=0, end_frame=75),
        CueTrack(2, "AUDIO", "Second", "Artist", "image.flac", (), start_frame=75, end_frame=225),
    )
    program = CueProgram("Album", "Artist", ("image.flac",), tracks, "d" * 64, ())
    candidate = SimpleNamespace(
        source_kind="external",
        source_identity="Artist/Album/album.cue",
        source_bytes=b"cue bytes",
        revision_sha256=program.revision_sha256,
        media_paths=(Path("C:/Music/Artist/Album/image.flac"),),
        program=program,
    )
    track_rows = persistence._cue_track_rows(program)

    class CueConnection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            normalized = _normalized_sql(sql)
            if "cue_persistence_context" in normalized:
                return FakeCursor([{"library_id": 1, "library_root_id": 2, "album_id": 3, "artist_id": 4}])
            if "cue_existing_tracks" in normalized:
                return FakeCursor([{"id": 10, "track_key": track_rows[0]["track_key"]}])
            if "cue_performer_artist" in normalized:
                return FakeCursor([{"id": 44}])
            if "cue_previous_program" in normalized:
                return FakeCursor([{"id": 5, "revision_sha256": "c" * 64}])
            if "insert into library.cue_programs" in normalized:
                return FakeCursor([{"id": 6}])
            if "insert into library.cue_media_sources" in normalized:
                return FakeCursor([{"id": 20, "private_path": params["private_path"], "disc_number": 2}])
            if "insert into library.local_tracks" in normalized:
                return FakeCursor([{
                    "id": 10 if params["track_key"] == track_rows[0]["track_key"] else 11,
                    "track_key": params["track_key"],
                }])
            if "cue_retired_tracks" in normalized:
                return FakeCursor([{"track_id": 99}])
            return cursor

    monkeypatch.setattr(persistence, "Jsonb", None)
    connection = CueConnection()
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        connect=lambda _url: connection,
    )

    result = adapter.persist_cue_program_revision(root_id="main", candidate=candidate)

    assert result.preserved_track_ids == (10,)
    assert result.new_track_ids == (11,)
    assert result.retired_track_ids == (99,)
    assert result.active_revision_sha256 == "d" * 64
    assert connection.commit_calls == 1
    normalized_calls = [_normalized_sql(sql) for sql, _params in connection.executed]
    previous_program_sql = next(sql for sql in normalized_calls if "cue_previous_program" in sql)
    assert previous_program_sql.count("cardinality(%(track_keys)s::text[])") == 3
    # jsonb_build_object accepts any type, so Postgres cannot infer an uncast parameter there.
    track_insert = next(sql for sql in normalized_calls if "insert into library.local_tracks" in sql)
    assert "'cue_source_kind', %(source_kind)s::text" in track_insert
    # The CUE PERFORMER is the tracks' artist, not the image file's (untagged) artist.
    artist_upserts = [params for sql, params in connection.executed
                      if "insert into library.local_artists" in _normalized_sql(sql)]
    assert [params["name"] for params in artist_upserts] == ["Artist"]
    track_params = [params for sql, params in connection.executed
                    if "insert into library.local_tracks" in _normalized_sql(sql)]
    assert {params["artist_id"] for params in track_params} == {44}
    # Each track is on the disc of the image it plays, a stored one included.
    assert [params["disc_number"] for params in track_params] == [2, 2]
    assert "disc_number = excluded.disc_number" in track_insert
    segment_params = [params for sql, params in connection.executed
                      if "insert into library.cue_track_segments" in _normalized_sql(sql)]
    assert all(isinstance(json.loads(params["provenance"]), dict) for params in segment_params),         "cue_track_segments.provenance must be a JSON object (migration 0181)"
    segment_indexes = [index for index, sql in enumerate(normalized_calls) if "insert into library.cue_track_segments" in sql]
    deactivate_index = next(index for index, sql in enumerate(normalized_calls) if "cue_deactivate_program" in sql)
    activate_index = next(index for index, sql in enumerate(normalized_calls) if "cue_activate_program" in sql)
    assert len(segment_indexes) == 2
    assert max(segment_indexes) < deactivate_index < activate_index
    # A segment reference converts CUE frames (1/75 s) to the media's samples, so its source keeps the
    # sample rate the scan read from the indexed physical file; a pass that cannot read it keeps the last.
    media_insert = next(sql for sql in normalized_calls if "insert into library.cue_media_sources" in sql)
    assert "library_id, library_root_id, private_path, sample_rate, last_seen_at" in media_insert
    assert "metadata #>> '{scan_cache,file_entry,sample_rate}'" in media_insert
    assert "file.private_path = %(private_path)s" in media_insert
    assert "sample_rate = coalesce(excluded.sample_rate, library.cue_media_sources.sample_rate)" in media_insert


def test_persist_invalid_cue_revision_retains_previous_active_revision(monkeypatch):
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services.cue_program import CueProgram
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    program = CueProgram("Album", "Artist", (), (), "e" * 64, ("Malformed CUE.",))
    candidate = SimpleNamespace(
        source_kind="external", source_identity="album.cue", source_bytes=b"bad",
        revision_sha256=program.revision_sha256, media_paths=(), program=program,
    )

    class InvalidConnection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            normalized = _normalized_sql(sql)
            if "cue_persistence_context" in normalized:
                return FakeCursor([{"library_id": 1, "library_root_id": 2, "album_id": None, "artist_id": None}])
            if "cue_previous_program" in normalized:
                return FakeCursor([{"id": 5, "revision_sha256": "f" * 64}])
            if "insert into library.cue_programs" in normalized:
                return FakeCursor([{"id": 6}])
            return cursor

    monkeypatch.setattr(persistence, "Jsonb", None)
    connection = InvalidConnection()
    result = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        connect=lambda _url: connection,
    ).persist_cue_program_revision(root_id="main", candidate=candidate)

    assert result.active_revision_sha256 == "f" * 64
    assert result.preserved_track_ids == result.new_track_ids == result.retired_track_ids == ()
    assert connection.commit_calls == 1
    assert not any(
        "insert into library.cue_track_segments" in _normalized_sql(sql)
        for sql, _params in connection.executed
    )
    failure_update = next(
        params for sql, params in connection.executed
        if "cue_mark_source_failure" in _normalized_sql(sql)
    )
    assert failure_update == {
        "program_id": 5,
        "source_status": "invalid",
        "source_problems": '["Malformed CUE."]',
    }


def test_reconcile_cue_sources_marks_missing_source_offline(monkeypatch, tmp_path):
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    missing = tmp_path / "Artist" / "Album" / "album.cue"

    class OfflineConnection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            if "cue_mark_missing_sources" in _normalized_sql(sql):
                assert "starts_with(" in _normalized_sql(sql)
                # SQL E'\\' is one backslash; E'\' escapes its closing quote (a syntax error).
                assert r"E'\'" not in sql
                assert r"E'\\'" in sql
                assert params == {
                    "root_id": "main",
                    "missing_paths": [str(missing.resolve(strict=False))],
                }
            return cursor

    monkeypatch.setattr(persistence, "Jsonb", None)
    connection = OfflineConnection()
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        connect=lambda _url: connection,
    )

    assert adapter.reconcile_cue_sources(
        root_id="main", candidates=(), changed_paths=(str(missing),)
    ) == ()
    assert connection.commit_calls == 1
    assert any(
        "cue_mark_missing_sources" in _normalized_sql(sql)
        for sql, _params in connection.executed
    )


def _single_track_cue_candidate(name):
    from music_app.services.cue_program import CueProgram, CueTrack

    tracks = (CueTrack(1, "AUDIO", "First", "Artist", f"{name}.flac", (), start_frame=0, end_frame=75),)
    program = CueProgram(name, "Artist", (f"{name}.flac",), tracks, name[0] * 64, ())
    return SimpleNamespace(
        source_kind="external", source_identity=f"Artist/{name}/{name}.cue", source_bytes=b"cue",
        revision_sha256=program.revision_sha256, media_paths=(Path(f"C:/Music/Artist/{name}/{name}.flac"),),
        program=program,
    )


def test_one_cue_without_an_indexed_physical_source_never_fails_the_pass(monkeypatch, caplog):
    """Sandbox1 2026-12-07: "Valid CUE persistence requires an indexed physical source." failed a whole scan in
    finalizing. A CUE whose audio has no indexed album is stored with that problem and logged, and writes no
    track; the other CUEs persist (sandbox5 2026-12-09)."""
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    class PartlyIndexedConnection(FakeConnection):
        rollback_calls = 0

        def rollback(self):
            self.rollback_calls += 1

        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            normalized = _normalized_sql(sql)
            if "cue_persistence_context" in normalized:
                indexed = "bbbb" in str(params["media_paths"])
                return FakeCursor([{"library_id": 1, "library_root_id": 2,
                                    "album_id": 3 if indexed else None, "artist_id": 4 if indexed else None}])
            if "cue_previous_program" in normalized or "cue_existing_tracks" in normalized:
                return FakeCursor([])
            if "cue_performer_artist" in normalized:
                return FakeCursor([{"id": 44}])
            if "insert into library.cue_programs" in normalized:
                return FakeCursor([{"id": 6}])
            if "insert into library.cue_media_sources" in normalized:
                return FakeCursor([{"id": 20, "private_path": params["private_path"]}])
            if "insert into library.local_tracks" in normalized:
                return FakeCursor([{"id": 11, "track_key": params["track_key"]}])
            return cursor

    monkeypatch.setattr(persistence, "Jsonb", None)
    connection = PartlyIndexedConnection()
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        connect=lambda _url: connection,
    )

    with caplog.at_level("WARNING", logger=persistence.__name__):
        results = adapter.reconcile_cue_sources(
            root_id="main",
            candidates=(_single_track_cue_candidate("aaaa"), _single_track_cue_candidate("bbbb")),
        )

    assert [result.new_track_ids for result in results] == [(), (11,)]
    assert connection.rollback_calls == 0
    assert connection.commit_calls == 2
    stored = [params for sql, params in connection.executed
              if "insert into library.cue_programs" in _normalized_sql(sql)]
    assert [(params["source_identity"], params["is_valid"], json.loads(params["problems"])) for params in stored] == [
        ("Artist/aaaa/aaaa.cue", False, [persistence.CUE_AUDIO_WITHOUT_ALBUM]),
        ("Artist/bbbb/bbbb.cue", True, []),
    ]
    inserted_tracks = [params for sql, params in connection.executed
                       if "insert into library.local_tracks" in _normalized_sql(sql)]
    assert [params["album_id"] for params in inserted_tracks] == [3]
    assert "Artist/aaaa/aaaa.cue" in caplog.text


def test_one_cue_that_fails_validation_never_fails_the_pass(monkeypatch, caplog):
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services.cue_program import CueProgram, CueTrack
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    # An AUDIO track left without a resolved end (its image's duration unread) cannot be persisted.
    unresolved = CueProgram("Album", "Artist", ("image.flac",),
                            (CueTrack(1, "AUDIO", "First", "Artist", "image.flac", (), start_frame=0),), "c" * 64, ())
    candidate = SimpleNamespace(
        source_kind="external", source_identity="Artist/Album/album.cue", source_bytes=b"cue",
        revision_sha256=unresolved.revision_sha256, media_paths=(Path("C:/Music/Artist/Album/image.flac"),),
        program=unresolved,
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        connect=lambda _url: FakeConnection(),
    )

    with caplog.at_level("WARNING", logger=persistence.__name__):
        assert adapter.reconcile_cue_sources(root_id="main", candidates=(candidate,)) == ()
    assert "Artist/Album/album.cue" in caplog.text


def test_persist_cue_program_revision_rejects_mismatched_parsed_revision():
    from music_app.services.cue_program import CueProgram
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    candidate = SimpleNamespace(
        source_kind="external", source_identity="album.cue", source_bytes=b"source",
        revision_sha256="0" * 64, media_paths=(),
        program=CueProgram("Album", "Artist", (), (), "1" * 64, ("Malformed CUE.",)),
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        connect=lambda _url: pytest.fail("mismatched revision must fail before connecting"),
    )

    with pytest.raises(ValueError, match="parsed revision"):
        adapter.persist_cue_program_revision(root_id="main", candidate=candidate)


def test_structural_album_tag_edit_promotes_renamed_file_path_to_private_path():
    from music_app.services import scan_cache_persistence

    normalized_sql = _normalized_sql(
        scan_cache_persistence._persist_structural_album_tag_edit_sql()
    )
    updated_track_files_sql = normalized_sql.split(
        "updated_track_files as (", 1
    )[1].split("vacated_source_album as materialized (", 1)[0]

    assert (
        "private_path = coalesce( "
        "nullif(selected_track_files.file_entry ->> 'path', ''), "
        "library.local_track_files.private_path )"
        in updated_track_files_sql
    )


def test_missing_file_marking_preserves_nested_scan_cache_file_entry():
    from music_app.services import scan_cache_persistence

    normalized_sql = _normalized_sql(scan_cache_persistence._mark_missing_track_files_sql())

    assert "jsonb_set(" in normalized_sql
    assert "'{scan_cache}'" in normalized_sql
    assert "coalesce(library.local_track_files.metadata -> 'scan_cache', '{}'::jsonb)" in normalized_sql
    assert "jsonb_build_object(" in normalized_sql
    assert "'stale', true" in normalized_sql
    assert "'{scan_cache,stale_marked_at}'" in normalized_sql
    assert "'missing_reason', reasons.missing_reason" in normalized_sql
    assert "metadata || %(stale_metadata)s::jsonb" not in normalized_sql


def test_targeted_missing_candidates_select_only_the_reported_files():
    from music_app.services import scan_cache_persistence

    normalized_sql = _normalized_sql(scan_cache_persistence._targeted_missing_candidates_sql())

    assert (
        "coalesce( nullif(library.library_roots.metadata ->> 'root_id', ''), "
        "library.local_track_files.metadata ->> 'library_root_id' ) = %(root_id)s"
        in normalized_sql
    )
    assert "private_path = any(%(deleted_paths)s::text[])" in normalized_sql
    assert "unnest(%(folders)s::text[], %(lower_bounds)s::text[], %(upper_bounds)s::text[])" in normalized_sql
    assert "starts_with(" in normalized_sql
    assert "private_path <> all(%(active_paths)s::text[])" in normalized_sql
    assert " like " not in normalized_sql


@pytest.mark.parametrize("stored", ["C:/Music/Artist/Album/01.flac", "C:\\Music\\Artist\\Album\\CD2\\01.flac"])
@pytest.mark.parametrize("deleted", ["C:/Music/Artist/Album", "C:\\Music\\Artist\\Album\\"])
def test_a_deleted_folders_ranges_hold_its_files_in_either_separator_spelling(stored, deleted):
    """A deleted folder named in either spelling holds its files stored in either; a sibling whose name extends
    the folder's is outside the ranges."""
    from music_app.services import scan_cache_persistence

    ranges = scan_cache_persistence._folder_ranges([("main", deleted)])
    bounds = list(zip(ranges["lower_bounds"], ranges["upper_bounds"]))

    def held(path):
        return sum(lower <= path < upper for lower, upper in bounds)

    assert held(stored) == 1
    assert held(stored.replace("Album", "Album (Demos)")) == 0


def test_a_scan_of_a_root_written_with_mixed_separators_lists_its_files_with_the_platforms_own(tmp_path):
    """Why two ranges suffice: a root configured with mixed separators (C:/Music\\Hoard) still yields file
    paths spelled the platform's way only, because the scan stores `str(Path(entry.path))`; so no stored
    private_path mixes separators."""
    import os

    from music_app.services.library_indexing import _discover_music_files_with_stats

    track = tmp_path / "Music" / "Artist" / "Album" / "CD2" / "01.flac"
    track.parent.mkdir(parents=True)
    track.write_bytes(b"")
    root = tmp_path.as_posix() + os.sep + "Music"
    files, _folders, _bytes = _discover_music_files_with_stats(
        {}, roots=[Path(root)], supported_extensions={".flac"}, expected_scan_generation=None)

    [(path, _stat)] = files
    other = "/" if os.sep == "\\" else "\\"
    assert other not in str(path) and str(path) == str(track)


def test_full_scan_stale_sql_anti_joins_current_paths_instead_of_comparing_all():
    from music_app.services import scan_cache_persistence

    normalized_sql = _normalized_sql(scan_cache_persistence._scan_missing_candidates_sql())

    # `<> all(array)` compared every candidate file with every current path, and an OR beside the
    # NOT EXISTS keeps it a per-file subplan instead of a hashed anti-join (owner scan, 11-16).
    assert "<> all(" not in normalized_sql
    assert "or not exists" not in normalized_sql
    assert (
        "not exists ( select 1 from unnest(%(current_paths)s::text[]) as current_file(private_path) "
        "where current_file.private_path = library.local_track_files.private_path )"
    ) in normalized_sql


@pytest.mark.parametrize("preserve_existing_identity", [False, True])
def test_artist_upsert_skips_unchanged_artists(preserve_existing_identity):
    from music_app.services import scan_cache_persistence

    normalized_sql = _normalized_sql(scan_cache_persistence._upsert_local_artist_sql(
        preserve_existing_identity=preserve_existing_identity,
    ))

    if preserve_existing_identity:
        assert (
            "where ( library.local_artists.metadata) is distinct from "
            "( library.local_artists.metadata || excluded.metadata)"
        ) in normalized_sql
        assert "sort_name = excluded.sort_name" not in normalized_sql
    else:
        assert (
            "where (library.local_artists.name, library.local_artists.sort_name, library.local_artists.metadata) "
            "is distinct from (excluded.name, excluded.sort_name, library.local_artists.metadata || excluded.metadata)"
        ) in normalized_sql


@pytest.mark.parametrize("preserve_existing_identity", [False, True])
def test_artist_upsert_skips_unchanged_artists(preserve_existing_identity):
    from music_app.services import scan_cache_persistence

    normalized_sql = _normalized_sql(scan_cache_persistence._upsert_local_artist_sql(
        preserve_existing_identity=preserve_existing_identity,
    ))

    if preserve_existing_identity:
        assert (
            "where ( library.local_artists.metadata) is distinct from "
            "( library.local_artists.metadata || excluded.metadata)"
        ) in normalized_sql
        assert "sort_name = excluded.sort_name" not in normalized_sql
    else:
        assert (
            "where (library.local_artists.name, library.local_artists.sort_name, library.local_artists.metadata) "
            "is distinct from (excluded.name, excluded.sort_name, library.local_artists.metadata || excluded.metadata)"
        ) in normalized_sql


@pytest.mark.parametrize("preserve_existing_cover_authority", [True, False])
def test_album_upsert_skips_albums_whose_update_would_write_the_same_values(preserve_existing_cover_authority):
    from music_app.services import scan_cache_persistence

    normalized_sql = _normalized_sql(scan_cache_persistence._upsert_local_album_sql(
        preserve_existing_cover_authority=preserve_existing_cover_authority,
    ))
    written = re.search(
        r"release_year = (.*), cover_path = (.*), last_seen_at = now\(\), metadata = (.*) -- ", normalized_sql,
    )
    # The guard compares against exactly the values the update would write.
    assert normalized_sql.endswith(
        "where ( library.local_albums.artist_id, library.local_albums.title, library.local_albums.release_year, "
        "library.local_albums.cover_path, library.local_albums.metadata ) is distinct from ( "
        f"excluded.artist_id, excluded.title, {written[1]}, {written[2]}, {written[3]} );"
    )


def test_featured_artist_upsert_skips_unchanged_credits():
    from music_app.services import scan_cache_persistence

    normalized_sql = _normalized_sql(scan_cache_persistence._upsert_local_album_featured_artist_sql())

    assert (
        "where library.local_album_featured_artists.metadata is distinct from ( "
        "library.local_album_featured_artists.metadata || (excluded.metadata - 'source') )"
    ) in normalized_sql


@pytest.mark.parametrize("reported", [[0, 2], []])
def test_unchanged_row_prefilter_sends_every_row_it_cannot_prove_unchanged(reported):
    from music_app.services import scan_cache_persistence

    rows = [{"track_key": f"t{index}", "title": f"Track {index}"} for index in range(3)]
    executed = []

    class Connection:
        def execute(self, sql, params):
            executed.append([row["row_index"] for row in params["rows"].obj])
            return SimpleNamespace(fetchall=lambda: [{"row_index": index} for index in reported])

    unchanged = scan_cache_persistence._unchanged_row_fingerprints(
        Connection(), scan_cache_persistence._unchanged_local_track_file_rows_sql(), rows,
    )

    assert executed == [[0, 1, 2]]
    assert [row["track_key"] for row in rows if scan_cache_persistence._row_fingerprint(row) not in unchanged] == (
        ["t1"] if reported else ["t0", "t1", "t2"]
    )


def test_the_unchanged_file_row_prefilter_mirrors_its_upsert_guard():
    from music_app.services import scan_cache_persistence

    normalized_sql = _normalized_sql(scan_cache_persistence._unchanged_local_track_file_rows_sql())

    assert normalized_sql.startswith("with bootstrap_context as (")
    assert "is not distinct from" in normalized_sql
    assert "insert into" not in normalized_sql and "update " not in normalized_sql
    assert "root_resolution.resolution_status = 'resolved'" in normalized_sql
    assert "#- '{scan_cache,stale_marked_at}'" in normalized_sql


def test_a_full_scan_computes_no_unchanged_track_rows_it_never_reads():
    """PR #159 review M11: the track-row prefilter ran a query per full scan whose result nothing read."""
    from music_app.services import scan_cache_persistence

    source = Path(scan_cache_persistence.__file__).read_text(encoding="utf-8")
    assert "unchanged_track_rows" not in source
    assert not hasattr(scan_cache_persistence, "_unchanged_local_track_rows_sql")


def test_full_scan_stale_sql_reconciles_legacy_rows_without_a_source_marker():
    from music_app.services import scan_cache_persistence

    normalized_sql = _normalized_sql(scan_cache_persistence._scan_missing_candidates_sql())

    assert (
        "coalesce( nullif(btrim(library.local_track_files.metadata #>> "
        "'{scan_cache,source}'), ''), %(source)s ) = %(source)s"
    ) in normalized_sql


def test_featured_artist_sync_reconciles_only_current_and_legacy_generated_rows():
    from music_app.services import scan_cache_persistence

    for sql in (
        scan_cache_persistence._synchronize_local_album_featured_artists_sql(),
        scan_cache_persistence._synchronize_targeted_local_album_featured_artists_sql(),
    ):
        normalized_sql = _normalized_sql(sql)
        assert "metadata ->> 'source' = any(%(synchronized_sources)s::text[])" in normalized_sql
        assert "metadata ->> 'source' = %(source)s" not in normalized_sql
        assert ") not in (select album_id, artist_id, featured_kind from current_featured_rows)" in normalized_sql

    targeted_sql = _normalized_sql(
        scan_cache_persistence._synchronize_targeted_local_album_featured_artists_sql()
    )
    assert "unnest(%(affected_album_keys)s::text[])" in targeted_sql
    assert "album_id = affected_albums.album_id" in targeted_sql

    assert scan_cache_persistence._SYNCHRONIZED_FEATURED_ARTIST_SOURCES == [
        "runtime_scan_cache",
        "repair_featured_artist_backfill",
    ]


def test_targeted_inventory_mutation_uses_shared_lock_and_commits_one_revision(monkeypatch):
    from music_app.services import missing_album_auto_removal, scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    class TargetedConnection(FakeConnection):
        def __init__(self, *, existing_memberships=None):
            super().__init__(relation_ready=True)
            self.existing_memberships = existing_memberships

        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            normalized = _normalized_sql(sql)
            if sql == missing_album_auto_removal._UNTOUCHED_DELETED_SQL:
                return FakeCursor([])
            if "from library.separate_releases" in normalized:
                return FakeCursor([{"release_key": "artist::new album"}])
            if "as album_owner_key" in normalized and self.existing_memberships is not None:
                return FakeCursor(self.existing_memberships)
            if "as album_owner_key" in normalized:
                return FakeCursor([{
                    "private_path": active_path, "album_key": "artist::new album",
                    "album_owner_key": "artist", "album_title": "New Album", "album_artist": "Artist",
                    "file_entry": {"path": active_path, "mtime": 1.0, "size": 123,
                                   "album": "New Album", "album_artist": "Artist", "artist": "Artist",
                                   "title": "Track", "track_number": 1, "disc_number": 1},
                }])
            if sql == scan_cache_persistence._targeted_missing_candidates_sql():
                return FakeCursor([{"id": 1, "private_path": "deleted.flac", "root_id": "main", "root_path": ""}])
            if "as affected_album_key" in normalized:
                return FakeCursor([{"affected_album_key": "artist::old album"}])
            if "as inventory_mutation_revision" in normalized and "update library.libraries" in normalized:
                return FakeCursor([{"inventory_mutation_revision": 7}])
            return cursor

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    semantic_adoption_calls = []
    monkeypatch.setattr(
        scan_cache_persistence,
        "_execute_semantic_local_album_key_adoptions",
        lambda active_connection, album_rows, **_kwargs: semantic_adoption_calls.append(
            (active_connection, album_rows)
        ),
    )
    connection = TargetedConnection()
    observed_separate_release_keys = []

    def build_albums(file_cache, separate_release_keys):
        observed_separate_release_keys.append(set(separate_release_keys))
        return scan_cache_persistence.build_albums_from_file_cache(
            file_cache,
            separate_release_keys,
        )

    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        connect=lambda _url: connection,
        build_albums=build_albums,
    )
    active_path = "C:/Music/Artist/New Album/01.flac"

    result = adapter.persist_targeted_inventory_mutation(
        root_id="main",
        active_file_entries={
            active_path: {
                "path": active_path,
                "album": "New Album",
                "album_artist": "Artist",
                "artist": "Artist",
                "title": "Track",
                "track_number": 1,
                "disc_number": 1,
                "duration_seconds": 120,
                "mtime": 1.0,
                "size": 123,
                "library_root_id": "main",
                "library_root_category": "main-library",
            }
        },
        deleted_paths=("C:/Music/Artist/Old Album/01.flac",),
        deleted_subtrees=(),
        moves=(
            {
                "source_path": "C:/Music/Artist/Old Album/01.flac",
                "destination_path": active_path,
                "source_root_id": "main",
                "destination_root_id": "main",
            },
        ),
    )

    assert result == {
        "inventory_mutation_revision": 7,
        "affected_album_keys": ["artist::new album", "artist::old album"],
        "new_track_paths": [],
    }
    assert observed_separate_release_keys == [{"artist::new album"}, {"artist::new album"}]
    normalized_calls = [_normalized_sql(sql) for sql, _ in connection.executed]
    lock_index = next(i for i, sql in enumerate(normalized_calls) if "pg_advisory_xact_lock" in sql)
    upsert_index = next(i for i, sql in enumerate(normalized_calls) if "insert into library.local_track_files" in sql)
    stale_index = next(i for i, sql in enumerate(normalized_calls) if "private_path = any(%(deleted_paths)s::text[])" in sql)
    revision_index = next(
        i
        for i, sql in enumerate(normalized_calls)
        if "update library.libraries" in sql and "inventory_mutation_revision" in sql
    )
    assert lock_index < upsert_index < stale_index < revision_index
    assert connection.commit_calls == 1
    assert semantic_adoption_calls == [(connection, semantic_adoption_calls[0][1])]
    stale_params = next(
        params
        for sql, params in connection.executed
        if "private_path = any(%(deleted_paths)s::text[])" in _normalized_sql(sql)
    )
    assert stale_params["active_paths"] == [active_path]
    featured_sync_params = next(
        params
        for sql, params in connection.executed
        if "delete from library.local_album_featured_artists" in _normalized_sql(sql)
    )
    assert featured_sync_params["affected_album_keys"] == ["artist::new album"]
    assert featured_sync_params["synchronized_sources"] == [
        "runtime_scan_cache",
        "repair_featured_artist_backfill",
    ]
    assert connection.exit_exc_type is None

    unseen_connection = TargetedConnection(existing_memberships=[])
    unseen_adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        connect=lambda _url: unseen_connection,
        build_albums=build_albums,
    )
    unseen_result = unseen_adapter.persist_targeted_inventory_mutation(
        root_id="main",
        active_file_entries={
            active_path: {
                "path": active_path,
                "album": "New Album",
                "album_artist": "Artist",
                "artist": "Artist",
                "title": "Track",
                "track_number": 1,
                "disc_number": 1,
                "duration_seconds": 120,
                "mtime": 1.0,
                "size": 123,
                "library_root_id": "main",
                "library_root_category": "main-library",
            }
        },
    )
    assert unseen_result["new_track_paths"] == [active_path]

    moved_directory_result = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        connect=lambda _url: TargetedConnection(existing_memberships=[]),
        build_albums=build_albums,
    ).persist_targeted_inventory_mutation(
        root_id="main",
        active_file_entries={active_path: {
            "path": active_path,
            "album": "New Album",
            "album_artist": "Artist",
            "artist": "Artist",
            "title": "Track",
            "track_number": 1,
            "disc_number": 1,
            "duration_seconds": 120,
            "mtime": 1.0,
            "size": 123,
            "library_root_id": "main",
            "library_root_category": "main-library",
        }},
        moves=({
            "source_path": "C:/Music/Artist/Old Album",
            "destination_path": "C:/Music/Artist/New Album",
            "source_root_id": "main",
            "destination_root_id": "main",
            "is_directory": True,
        },),
    )
    assert moved_directory_result["new_track_paths"] == []


def test_one_file_reconciliation_never_rebuilds_full_library_relations(monkeypatch):
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import scoped_relation_projection as scoped

    monkeypatch.setattr(persistence, "Jsonb", None)
    path = "C:/Music/Artist/Album/01.flac"
    entry = {
        "path": path, "album": "Album", "album_artist": "Artist",
        "artist": "Artist", "title": "First", "track_number": 1,
        "disc_number": 1, "mtime": 1.0, "size": 123,
        "library_root_id": "main", "duration_seconds": 120,
    }

    class Connection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            if sql == scoped._CONTEXT:
                return FakeCursor([{
                    **self.relation_context,
                    "library_id": 1, "relations_last_built": 10.0,
                    "inventory_mutation_revision": 7,
                    "normalized_builder_version": relations.RELATION_PROJECTION_BUILDER_VERSION,
                    "metadata": {**self.relation_context["metadata"],
                                 "builder_version": relations.RELATION_PROJECTION_BUILDER_VERSION,
                                 "source_fingerprint": "a" * 64},
                }])
            if sql.startswith("select * from library.local_relation_dirty_albums"):
                return FakeCursor([{"album_id": 41, "album_keys": ["artist::album"],
                                    "first_gallery_generation": 1}])
            if sql.startswith("select id,album_key from library.local_albums"):
                return FakeCursor([{"id": 41, "album_key": "artist::album"}])
            if sql == scoped_source_sql:
                assert params == {"album_ids": [41]}
                return FakeCursor([{"album_id": 41, "owner_artist_name": "Artist",
                                    "album_artist": "Artist", "member_artist_name": "Artist"}])
            if "as inventory_mutation_revision" in _normalized_sql(sql):
                return FakeCursor([{"inventory_mutation_revision": 7}])
            return cursor

    def unexpected_global_work(*_args, **_kwargs):
        pytest.fail("one-file reconciliation must not rebuild full-library relations")

    monkeypatch.setattr(persistence, "load_relation_source_rows_sql", unexpected_global_work)
    monkeypatch.setattr(persistence, "replace_artist_family_projection_in_transaction", unexpected_global_work)
    monkeypatch.setattr(persistence, "replace_artist_search_projection_in_transaction", unexpected_global_work)
    # The scoped publication runs this text through load_scoped_relation_source_rows; the full loader is forbidden.
    scoped_source_sql = relations._relation_source_rows_sql(scoped=True)
    monkeypatch.setattr(relations, "load_relation_source_rows_sql", unexpected_global_work)
    connection = Connection(relation_ready=True)
    adapter = persistence.PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://targeted-reconciliation-test"},
        connect=lambda _url: connection,
    )

    result = adapter.persist_targeted_inventory_mutation(
        root_id="main", active_file_entries={path: entry},
    )

    assert result["inventory_mutation_revision"] == 7
    assert result["affected_album_keys"] == ["artist::album"]
    assert connection.commit_calls == 1
    assert connection.exit_exc_type is None


def test_deletion_only_targeted_mutation_does_not_prune_surviving_featured_artists(
    monkeypatch,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    class DeletionOnlyConnection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            normalized = _normalized_sql(sql)
            if sql == scan_cache_persistence._targeted_missing_candidates_sql():
                return FakeCursor([{"id": 1, "private_path": "deleted.flac", "root_id": "main", "root_path": ""}])
            if "as affected_album_key" in normalized:
                return FakeCursor([{"affected_album_key": "artist::surviving album"}])
            if "as inventory_mutation_revision" in normalized and "update library.libraries" in normalized:
                return FakeCursor([{"inventory_mutation_revision": 8}])
            return cursor

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = DeletionOnlyConnection(relation_ready=True)
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        connect=lambda _url: connection,
    )

    result = adapter.persist_targeted_inventory_mutation(
        root_id="main",
        active_file_entries={},
        deleted_paths=("C:/Music/Artist/Surviving Album/01.flac",),
    )

    assert result == {
        "inventory_mutation_revision": 8,
        "affected_album_keys": ["artist::surviving album"],
        "new_track_paths": [],
    }
    # Credits are republished only from an album's retained active members
    # (_publish_album_credits). This album has none left in the transaction's
    # view, so it keeps its historical credits: no featured-artist prune runs.
    assert not any(
        "delete from library.local_album_featured_artists" in _normalized_sql(sql)
        for sql, _params in connection.executed
    )


def test_noop_targeted_subtree_deletion_does_not_advance_inventory_revision(
    monkeypatch,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = FakeConnection()
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        connect=lambda _url: connection,
    )

    result = adapter.persist_targeted_inventory_mutation(
        root_id="main",
        active_file_entries={},
        deleted_subtrees=("C:/Music/Artist/Album/e2e-undersized.png",),
    )

    assert result == {
        "inventory_mutation_revision": 0,
        "affected_album_keys": [],
        "new_track_paths": [],
    }
    assert not any(
        "update library.libraries" in _normalized_sql(sql)
        and "inventory_mutation_revision" in _normalized_sql(sql)
        for sql, _params in connection.executed
    )


def test_targeted_inventory_revision_leaves_relation_status_to_its_publication():
    # The targeted transaction publishes relations before committing; marking
    # them stale made a loose-track-only change journal a full replay row.
    from music_app.services import scan_cache_persistence

    sql = scan_cache_persistence._increment_inventory_mutation_revision_sql()
    normalized = _normalized_sql(sql)

    assert "'inventory_mutation_revision'" in normalized
    assert "relation_projection,status" not in normalized
    assert "'stale'" not in normalized


def test_targeted_album_upsert_preserves_existing_user_cover_authority():
    from music_app.services import scan_cache_persistence

    sql = _normalized_sql(
        scan_cache_persistence._upsert_local_album_sql(
            preserve_existing_cover_authority=True
        )
    )

    assert "cover_selection_origin" in sql
    # The stored choice stays unless the incoming file proves to be its recorded bytes (KNOWN-STALE-COVER-PATH).
    assert "else library.local_albums.cover_path end" in sql
    assert "cover_revision" in sql


def test_targeted_surviving_entry_keeps_owned_folder_cover(tmp_path):
    from music_app.services import scan_cache_persistence

    track_path = tmp_path / "Artist" / "Album" / "01.flac"
    cover_path = track_path.parent / "cover.jpg"
    row = {
        "private_path": str(track_path),
        "file_entry": {"path": str(track_path), "cover_path": None},
        "cover_path": str(cover_path),
        "album_metadata": {
            "cover_revision": "folder-cover-revision",
            "cover_selection_origin": "automatic",
        },
    }

    entry = scan_cache_persistence._targeted_surviving_file_entry(row)

    assert entry["cover_path"] == str(cover_path)
    assert entry["cover_revision"] == "folder-cover-revision"
    assert entry["cover_selection_origin"] == "automatic"


def test_targeted_reconciliation_restores_structurally_inherited_cover(tmp_path):
    from music_app.services import scan_cache_persistence

    track_path = tmp_path / "Artist" / "Shared Folder" / "01.flac"
    cover_path = track_path.parent / "cover.jpg"
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"audio")
    cover_path.write_bytes(b"image")
    incoming = {
        str(track_path): {
            "path": str(track_path),
            "album": "Destination Album",
            "cover_path": None,
        }
    }
    persisted = {
        str(track_path): {
            "path": str(track_path),
            "album": "Source Album",
            "cover_path": str(cover_path),
            "cover_inherited_from_structural_edit": True,
        }
    }

    restored = scan_cache_persistence._restore_structurally_inherited_covers(
        incoming,
        persisted,
    )

    assert restored[str(track_path)]["album"] == "Destination Album"
    assert restored[str(track_path)]["cover_path"] == str(cover_path)
    assert (
        restored[str(track_path)]["cover_inherited_from_structural_edit"] is True
    )


def test_targeted_reconciliation_restores_the_split_folder_cover_on_the_album_left_behind(tmp_path):
    from music_app.services import scan_cache_persistence

    folder = tmp_path / "Artist" / "Shared Folder"
    folder.mkdir(parents=True)
    cover_path = folder / "cover.jpg"
    cover_path.write_bytes(b"image")
    left_behind, moved = folder / "03.flac", folder / "01.flac"
    incoming = {
        str(path): {"path": str(path), "album": album, "cover_path": None}
        for path, album in ((left_behind, "Source Album"), (moved, "Destination Album"))
    }
    persisted = {
        str(left_behind): {"path": str(left_behind), "album": "Source Album", "cover_path": str(cover_path)},
        str(moved): {
            "path": str(moved), "album": "Destination Album", "cover_path": str(cover_path),
            "cover_inherited_from_structural_edit": True,
        },
    }

    restored = scan_cache_persistence._restore_structurally_inherited_covers(incoming, persisted)

    assert restored[str(left_behind)]["cover_path"] == str(cover_path)
    assert "cover_inherited_from_structural_edit" not in restored[str(left_behind)]
    assert restored[str(moved)]["cover_inherited_from_structural_edit"] is True

    del persisted[str(moved)]["cover_inherited_from_structural_edit"]
    unsplit = scan_cache_persistence._restore_structurally_inherited_covers(incoming, persisted)

    assert all(entry["cover_path"] is None for entry in unsplit.values())


def test_targeted_surviving_entry_drops_removed_container_cover(tmp_path):
    from music_app.services import scan_cache_persistence

    track_path = tmp_path / "Artist" / "Retained Container" / "02.flac"
    removed_cover = tmp_path / "Artist" / "Removed Container" / "cover.jpg"
    row = {
        "private_path": str(track_path),
        "file_entry": {
            "path": str(track_path),
            "cover_path": str(removed_cover),
            "cover_revision": "persisted-removed-cover-revision",
        },
        "cover_path": str(removed_cover),
        "cover_selection_origin": "automatic",
        "album_metadata": {
            "cover_revision": "removed-cover-revision",
            "cover_selection_origin": "automatic",
        },
    }

    entry = scan_cache_persistence._targeted_surviving_file_entry(row)

    assert entry["cover_path"] is None
    assert entry["cover_revision"] is None
    assert entry["cover_selection_origin"] is None


def test_incremental_album_aggregate_keeps_the_guarded_inherited_cover_repair(monkeypatch):
    from music_app.services import scan_cache_persistence

    active_path = "C:/Music/Artist/New Album/01.flac"
    previous = {"cover_path": "C:/Music/Random songs/cover.png",
                "cover_selection_origin": "user", "cover_revision": "legacy-revision"}
    entry = {"path": active_path, "album": "New Album", "album_artist": "Artist",
             "artist": "Artist", "title": "Track", "mtime": 1.0, "size": 123,
             "track_number": 1, "disc_number": 1, "duration_seconds": 120,
             "library_root_id": "main", "cover_path": previous["cover_path"]}

    class RepairConnection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            normalized = _normalized_sql(sql)
            if "as album_owner_key" in normalized:
                return FakeCursor([{"private_path": active_path, "album_key": "artist::new album",
                    "album_owner_key": "artist", "album_title": "New Album", "album_artist": "Artist",
                    "file_entry": entry}])
            return cursor

    def rebuilt_albums(cache, separate_release_keys):
        albums = scan_cache_persistence.build_albums_from_file_cache(cache, separate_release_keys)
        for album in albums:
            album.cover_path = Path("C:/Music/Artist/New Album/cover.png")
            album.cover_selection_origin = "automatic"
            album.cover_selection_repair_previous = previous
        return albums

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = RepairConnection(relation_ready=True)
    adapter = scan_cache_persistence.PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        connect=lambda _url: connection, build_albums=rebuilt_albums,
    )
    adapter.persist_targeted_inventory_mutation(root_id="main", active_file_entries={active_path: entry})
    sql, params = next((sql, params) for sql, params in connection.executed
                      if "update library.local_albums as album" in _normalized_sql(sql))
    assert params["cover_metadata"]["cover_selection_repair_previous"] == previous
    assert params["cover_metadata"]["cover_selection_origin"] == "automatic"
    assert Path(params["cover_path"]) == Path("C:/Music/Artist/New Album/cover.png")
    assert "cover_selection_repair_previous,cover_revision" in sql
    assert "cover_selection_provenance" in sql


def test_targeted_album_rows_keep_the_existing_identity_for_unchanged_members():
    from music_app.services.scan_cache_persistence import (
        _remap_targeted_album_identity_rows,
    )

    path = "C:/Music/DDT/Studio Records/02.flac"
    album_rows = [{
        "artist_key": "yuri shevchuk / ddt",
        "album_key": "yuri shevchuk / ddt::studio records",
        "title": "Studio Records",
        "release_year": 1990,
    }]
    featured_rows = [{
        "album_key": "yuri shevchuk / ddt::studio records",
        "artist_key": "yuri shevchuk / ddt",
        "featured_kind": "owner",
    }]
    track_rows = [{
        "album_key": "yuri shevchuk / ddt::studio records",
        "track_key": path,
    }]

    _remap_targeted_album_identity_rows(
        album_rows=album_rows,
        featured_artist_rows=featured_rows,
        track_rows=track_rows,
        existing_memberships=[{
            "private_path": path,
            "album_key": "yuri shevchuk / ddt::studio records::canonical",
            "album_title": "Studio Records",
            "artist_key": "yuri shevchuk / ddt",
        }],
        separate_release_keys=set(),
    )

    assert album_rows[0] == {
        "artist_key": "yuri shevchuk / ddt",
        "album_key": "yuri shevchuk / ddt::studio records::canonical",
        "title": "Studio Records",
        "release_year": 1990,
    }
    assert featured_rows[0]["album_key"] == "yuri shevchuk / ddt::studio records::canonical"
    assert featured_rows[0]["artist_key"] == "yuri shevchuk / ddt"
    assert track_rows[0]["album_key"] == "yuri shevchuk / ddt::studio records::canonical"


@pytest.mark.parametrize(
    ("separate_release_keys", "expected_key"),
    [
        (set(), "owner::album"),
        ({"owner::album"}, "owner::album::year::2001"),
    ],
)
def test_targeted_album_rows_remap_automatic_year_identity_only_when_not_explicit(
    separate_release_keys,
    expected_key,
):
    from music_app.services.scan_cache_persistence import (
        _remap_targeted_album_identity_rows,
    )

    path = "C:/Music/Owner/Album/01.flac"
    year_key = "owner::album::year::2001"
    album_rows = [
        {
            "artist_key": "owner",
            "album_key": year_key,
            "title": "Album",
            "release_year": 2001,
        }
    ]
    featured_rows = [
        {"album_key": year_key, "artist_key": "owner", "featured_kind": "owner"}
    ]
    track_rows = [{"album_key": year_key, "track_key": path}]

    _remap_targeted_album_identity_rows(
        album_rows=album_rows,
        featured_artist_rows=featured_rows,
        track_rows=track_rows,
        existing_memberships=[
            {
                "private_path": path,
                "album_key": "owner::album",
                "album_title": "Album",
                "artist_key": "owner",
                "release_year": 2001,
            }
        ],
        separate_release_keys=separate_release_keys,
    )

    assert album_rows[0]["album_key"] == expected_key
    assert featured_rows[0]["album_key"] == expected_key
    assert track_rows[0]["album_key"] == expected_key


def test_targeted_album_rows_do_not_remap_a_changed_release_year_to_the_old_identity():
    from music_app.services.scan_cache_persistence import (
        _remap_targeted_album_identity_rows,
    )

    path = "C:/Music/Owner/Album/01.flac"
    generated_key = "owner::album::year::2001"
    album_rows = [{
        "artist_key": "owner",
        "album_key": generated_key,
        "title": "Album",
        "release_year": 2001,
    }]
    featured_rows = [{
        "album_key": generated_key,
        "artist_key": "owner",
        "featured_kind": "owner",
    }]
    track_rows = [{"album_key": generated_key, "track_key": path}]

    _remap_targeted_album_identity_rows(
        album_rows=album_rows,
        featured_artist_rows=featured_rows,
        track_rows=track_rows,
        existing_memberships=[{
            "private_path": path,
            "album_key": "owner::album",
            "album_title": "Album",
            "artist_key": "owner",
            "release_year": 2000,
        }],
        separate_release_keys=set(),
    )

    assert album_rows[0]["album_key"] == generated_key
    assert featured_rows[0]["album_key"] == generated_key
    assert track_rows[0]["album_key"] == generated_key


def test_targeted_album_rows_collapse_unseparated_automatic_year_members_to_complete_release():
    from music_app.services.scan_cache_persistence import (
        _remap_targeted_album_identity_rows,
    )

    keys = ["owner::album::year::2000", "owner::album::year::2003"]
    paths = ["C:/Music/Owner/Album/01.flac", "C:/Music/Owner/Album/02.flac"]
    album_rows = [
        {
            "artist_key": "owner",
            "album_key": key,
            "title": "Album",
            "release_year": year,
        }
        for key, year in zip(keys, (2000, 2003), strict=True)
    ]
    featured_rows = [
        {"album_key": key, "artist_key": "owner", "featured_kind": "owner"}
        for key in keys
    ]
    track_rows = [
        {"album_key": key, "track_key": path}
        for key, path in zip(keys, paths, strict=True)
    ]

    _remap_targeted_album_identity_rows(
        album_rows=album_rows,
        featured_artist_rows=featured_rows,
        track_rows=track_rows,
        existing_memberships=[
            {
                "private_path": path,
                "album_key": key,
                "album_title": "Album",
                "artist_key": "owner",
                "release_year": year,
            }
            for path, key, year in zip(
                paths, keys, (2000, 2003), strict=True
            )
        ],
        separate_release_keys=set(),
    )

    assert {row["album_key"] for row in album_rows} == {keys[0]}
    assert {row["release_year"] for row in album_rows} == {2000}
    assert {row["album_key"] for row in featured_rows} == {keys[0]}
    assert {row["album_key"] for row in track_rows} == {keys[0]}


def test_targeted_album_rows_keep_editions_in_separate_folders_as_separate_releases():
    """SMALL-11: Dragonland's 2002 «Holy War» and a 2014 reissue in a download folder
    were collapsed into the 2002 album, so Album Details showed CD 1 plus an unnumbered
    disc instead of two versions."""
    from music_app.services.scan_cache_persistence import (
        _remap_targeted_album_identity_rows,
    )

    keys = ["dragonland::holy war::year::2002", "dragonland::holy war::year::2014"]
    folders = ["N:/Music/Dragonland/2002 - Holy War", "C:/Downloads/Dragonland - Holy War (2014)"]
    album_rows = [
        {"artist_key": "dragonland", "album_key": key, "title": "Holy War", "release_year": year}
        for key, year in zip(keys, (2002, 2014), strict=True)
    ]
    featured_rows = [{"album_key": key, "artist_key": "dragonland", "featured_kind": "owner"} for key in keys]
    track_rows = [
        {"album_key": key, "track_key": f"{folder}/{number:02d}.flac"}
        for key, folder, count in zip(keys, folders, (13, 12), strict=True)
        for number in range(1, count + 1)
    ]
    # The bad collapse already put every file under the 2002 album.
    existing = [
        {"private_path": row["track_key"], "album_key": keys[0], "album_title": "Holy War",
         "artist_key": "dragonland", "release_year": 2002}
        for row in track_rows
    ]

    _remap_targeted_album_identity_rows(
        album_rows=album_rows,
        featured_artist_rows=featured_rows,
        track_rows=track_rows,
        existing_memberships=existing,
        separate_release_keys=set(),
    )

    assert {row["album_key"] for row in album_rows} == set(keys)
    assert {row["album_key"]: row["release_year"] for row in album_rows} == {keys[0]: 2002, keys[1]: 2014}
    assert sum(row["album_key"] == keys[1] for row in track_rows) == 12
    assert sum(row["album_key"] == keys[0] for row in track_rows) == 13


def test_targeted_album_rows_keep_intentional_year_retag_as_a_split():
    from music_app.services.scan_cache_persistence import (
        _remap_targeted_album_identity_rows,
    )

    keys = ["owner::album::year::2000", "owner::album::year::2003"]
    paths = ["C:/Music/Owner/Album/01.flac", "C:/Music/Owner/Album/02.flac"]
    album_rows = [
        {
            "artist_key": "owner",
            "album_key": key,
            "title": "Album",
            "release_year": year,
        }
        for key, year in zip(keys, (2000, 2003), strict=True)
    ]
    featured_rows = [
        {"album_key": key, "artist_key": "owner", "featured_kind": "owner"}
        for key in keys
    ]
    track_rows = [
        {"album_key": key, "track_key": path}
        for key, path in zip(keys, paths, strict=True)
    ]

    _remap_targeted_album_identity_rows(
        album_rows=album_rows,
        featured_artist_rows=featured_rows,
        track_rows=track_rows,
        existing_memberships=[
            {
                "private_path": paths[0],
                "album_key": keys[0],
                "album_title": "Album",
                "artist_key": "owner",
                "release_year": 2000,
            },
            {
                "private_path": paths[1],
                "album_key": keys[0],
                "album_title": "Album",
                "artist_key": "owner",
                "release_year": 2000,
            },
        ],
        separate_release_keys=set(),
        preferred_paths={paths[1]},
    )

    assert [row["album_key"] for row in album_rows] == keys
    assert [row["album_key"] for row in featured_rows] == keys
    assert [row["album_key"] for row in track_rows] == keys


def test_targeted_album_rows_prefer_one_full_date_for_automatic_year_group():
    from music_app.services.scan_cache_persistence import (
        _remap_targeted_album_identity_rows,
    )

    keys = ["owner::album::year::2000", "owner::album::year::2003"]
    paths = ["C:/Music/Owner/Album/01.flac", "C:/Music/Owner/Album/02.flac"]
    album_rows = [
        {
            "artist_key": "owner",
            "album_key": key,
            "title": "Album",
            "release_year": year,
            "metadata": {},
        }
        for key, year in zip(keys, (2000, 2003), strict=True)
    ]
    featured_rows = [
        {"album_key": key, "artist_key": "owner", "featured_kind": "owner"}
        for key in keys
    ]
    track_rows = [
        {"album_key": key, "track_key": path}
        for key, path in zip(keys, paths, strict=True)
    ]

    _remap_targeted_album_identity_rows(
        album_rows=album_rows,
        featured_artist_rows=featured_rows,
        track_rows=track_rows,
        existing_memberships=[
            {
                "private_path": paths[0],
                "album_key": keys[0],
                "album_title": "Album",
                "artist_key": "owner",
                "release_year": 2000,
            },
            {
                "private_path": paths[1],
                "album_key": keys[1],
                "album_title": "Album",
                "artist_key": "owner",
                "release_year": 2004,
                "release_date": "2004-07-16",
            },
        ],
        separate_release_keys=set(),
    )

    assert {row["album_key"] for row in album_rows} == {keys[1]}
    assert {row["release_year"] for row in album_rows} == {2004}
    assert {
        row["metadata"]["release_date"] for row in album_rows
    } == {"2004-07-16"}
    assert {row["album_key"] for row in featured_rows} == {keys[1]}
    assert {row["album_key"] for row in track_rows} == {keys[1]}


def test_targeted_album_rows_ignore_full_date_outside_rebuilt_group():
    from music_app.services.scan_cache_persistence import (
        _remap_targeted_album_identity_rows,
    )

    keys = ["owner::album::year::2000", "owner::album::year::2003"]
    paths = ["C:/Music/Owner/Album/01.flac", "C:/Music/Owner/Album/02.flac"]
    album_rows = [
        {
            "artist_key": "owner",
            "album_key": key,
            "title": "Album",
            "release_year": year,
            "metadata": {},
        }
        for key, year in zip(keys, (2000, 2003), strict=True)
    ]
    featured_rows = [
        {"album_key": key, "artist_key": "owner", "featured_kind": "owner"}
        for key in keys
    ]
    track_rows = [
        {"album_key": key, "track_key": path}
        for key, path in zip(keys, paths, strict=True)
    ]
    existing_memberships = [
        {
            "private_path": path,
            "album_key": key,
            "album_title": "Album",
            "artist_key": "owner",
            "release_year": year,
        }
        for path, key, year in zip(paths, keys, (2000, 2003), strict=True)
    ]
    existing_memberships.append(
        {
            "private_path": "C:/Music/Owner/Archive/01.flac",
            "album_key": "owner::album::year::1990",
            "album_title": "Album",
            "artist_key": "owner",
            "release_year": 1990,
            "release_date": "1990-01-01",
        }
    )

    _remap_targeted_album_identity_rows(
        album_rows=album_rows,
        featured_artist_rows=featured_rows,
        track_rows=track_rows,
        existing_memberships=existing_memberships,
        separate_release_keys=set(),
    )

    assert {row["album_key"] for row in album_rows} == {keys[0]}
    assert {row["release_year"] for row in album_rows} == {2000}
    assert {row["album_key"] for row in featured_rows} == {keys[0]}
    assert {row["album_key"] for row in track_rows} == {keys[0]}


def test_targeted_album_rows_fail_closed_for_conflicting_full_dates():
    from music_app.services.scan_cache_persistence import (
        _remap_targeted_album_identity_rows,
    )

    keys = ["owner::album::year::2000", "owner::album::year::2003"]
    paths = ["C:/Music/Owner/Album/01.flac", "C:/Music/Owner/Album/02.flac"]
    album_rows = [
        {
            "artist_key": "owner",
            "album_key": key,
            "title": "Album",
            "release_year": year,
            "metadata": {},
        }
        for key, year in zip(keys, (2000, 2003), strict=True)
    ]
    featured_rows = [
        {"album_key": key, "artist_key": "owner", "featured_kind": "owner"}
        for key in keys
    ]
    track_rows = [
        {"album_key": key, "track_key": path}
        for key, path in zip(keys, paths, strict=True)
    ]

    _remap_targeted_album_identity_rows(
        album_rows=album_rows,
        featured_artist_rows=featured_rows,
        track_rows=track_rows,
        existing_memberships=[
            {
                "private_path": path,
                "album_key": key,
                "album_title": "Album",
                "artist_key": "owner",
                "release_year": year,
                "release_date": release_date,
            }
            for path, key, year, release_date in zip(
                paths,
                keys,
                (2000, 2003),
                ("2000-01-01", "2003-01-01"),
                strict=True,
            )
        ],
        separate_release_keys=set(),
    )

    assert [row["album_key"] for row in album_rows] == keys
    assert [row["album_key"] for row in featured_rows] == keys
    assert [row["album_key"] for row in track_rows] == keys


def test_targeted_album_rows_preserve_existing_full_release_date_authority():
    from music_app.services.scan_cache_persistence import (
        _remap_targeted_album_identity_rows,
    )

    path = "C:/Music/Owner/Album/01.flac"
    generated_key = "owner::album::year::2003"
    existing_key = "owner::album::year::2001"
    album_rows = [{
        "artist_key": "owner",
        "album_key": generated_key,
        "title": "Album",
        "release_year": 2003,
        "metadata": {},
    }]
    featured_rows = [{
        "album_key": generated_key,
        "artist_key": "owner",
        "featured_kind": "owner",
    }]
    track_rows = [{"album_key": generated_key, "track_key": path}]

    _remap_targeted_album_identity_rows(
        album_rows=album_rows,
        featured_artist_rows=featured_rows,
        track_rows=track_rows,
        existing_memberships=[{
            "private_path": path,
            "album_key": existing_key,
            "album_title": "Album",
            "artist_key": "owner",
            "release_year": 2004,
            "release_date": "2004-07-16",
        }],
        separate_release_keys=set(),
    )

    assert album_rows[0]["album_key"] == existing_key
    assert album_rows[0]["release_year"] == 2004
    assert album_rows[0]["metadata"]["release_date"] == "2004-07-16"
    assert featured_rows[0]["album_key"] == existing_key
    assert track_rows[0]["album_key"] == existing_key


def test_targeted_album_rows_keep_existing_identity_for_unresolved_track_years():
    from music_app.services.scan_cache_persistence import (
        _remap_targeted_album_identity_rows,
    )

    paths = [
        "C:/Music/DDT/Studio Records/02.flac",
        "C:/Music/DDT/Studio Records/03.flac",
    ]
    generated_key = "yuri shevchuk / ddt::studio records::year::unresolved"
    existing_key = "yuri shevchuk / ddt::studio records::canonical"
    album_rows = [{
        "artist_key": "yuri shevchuk / ddt",
        "album_key": generated_key,
        "title": "Studio Records",
        "release_year": None,
    }]
    featured_rows = [{
        "album_key": generated_key,
        "artist_key": "yuri shevchuk / ddt",
        "featured_kind": "owner",
    }]
    track_rows = [
        {"album_key": generated_key, "track_key": path}
        for path in paths
    ]

    _remap_targeted_album_identity_rows(
        album_rows=album_rows,
        featured_artist_rows=featured_rows,
        track_rows=track_rows,
        existing_memberships=[
            {
                "private_path": path,
                "album_key": existing_key,
                "album_title": "Studio Records",
                "artist_key": "yuri shevchuk / ddt",
                "release_year": 1999,
            }
            for path in paths
        ],
        separate_release_keys=set(),
    )

    assert album_rows[0]["album_key"] == existing_key
    assert album_rows[0]["release_year"] == 1999
    assert featured_rows[0]["album_key"] == existing_key
    assert {row["album_key"] for row in track_rows} == {existing_key}


def test_targeted_album_rows_accept_an_external_album_artist_correction():
    from music_app.services.scan_cache_persistence import (
        _remap_targeted_album_identity_rows,
    )

    path = "C:/Music/New Artist/Studio Records/02.flac"
    album_rows = [{
        "artist_key": "new artist",
        "album_key": "new artist::studio records",
        "title": "Studio Records",
    }]
    featured_rows = [{
        "album_key": "new artist::studio records",
        "artist_key": "new artist",
        "featured_kind": "owner",
    }]
    track_rows = [{
        "album_key": "new artist::studio records",
        "track_key": path,
    }]

    _remap_targeted_album_identity_rows(
        album_rows=album_rows,
        featured_artist_rows=featured_rows,
        track_rows=track_rows,
        existing_memberships=[{
            "private_path": path,
            "album_key": "old artist::studio records",
            "album_title": "Studio Records",
            "artist_key": "old artist",
        }],
        separate_release_keys=set(),
    )

    assert album_rows[0]["artist_key"] == "new artist"
    assert album_rows[0]["album_key"] == "new artist::studio records"
    assert featured_rows[0]["artist_key"] == "new artist"
    assert featured_rows[0]["album_key"] == "new artist::studio records"
    assert track_rows[0]["album_key"] == "new artist::studio records"


def test_scan_album_upsert_preserves_structural_release_year_authority():
    from music_app.services import scan_cache_persistence

    normalized_sql = _normalized_sql(
        scan_cache_persistence._upsert_local_album_sql()
    )

    assert (
        "release_year = case "
        "when nullif(library.local_albums.metadata ->> 'release_date', '') is not null "
        "then library.local_albums.release_year "
        "else excluded.release_year end"
    ) in normalized_sql


def test_postgres_cover_selection_updates_only_targeted_inventory_rows_transactionally(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    class CoverSelectionConnection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            if "updated_albums" in _normalized_sql(sql):
                return FakeCursor(
                    [
                        {
                            "input_path_count": 2,
                            "resolved_path_count": 2,
                            "selected_album_count": 1,
                            "album_track_file_count": 2,
                            "album_rows_updated": 1,
                            "track_file_rows_updated": 2,
                        }
                    ]
                )
            return cursor

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = CoverSelectionConnection()
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        connect=lambda _url: connection,
    )
    track_paths = {
        "C:/Generated Test Music/Kaipa/Kaipa/disc-1.mp3",
        "C:/Generated Test Music/Kaipa/Kaipa/disc-2.mp3",
    }
    selected_cover_path = Path("C:/Generated Test Music/Kaipa/Kaipa/cover.jpg")
    selected_source_path = Path("C:/Generated Test Music/Kaipa/Kaipa/Art/Front.jpg")

    result = adapter.persist_cover_selection(
        track_paths=track_paths,
        selected_cover_path=selected_cover_path,
        selected_local_cover_source_path=selected_source_path,
        cover_revision="cover-revision-123",
        local_cover_width=2000, local_cover_height=2000,
    )

    assert result == {"album_rows_updated": 1, "track_file_rows_updated": 2}
    mutation_calls = [
        (sql, params)
        for sql, params in connection.executed
        if "updated_albums" in _normalized_sql(sql)
    ]
    assert len(mutation_calls) == 1
    mutation_sql, mutation_params = mutation_calls[0]
    normalized_sql = _normalized_sql(mutation_sql)
    assert "update library.local_albums" in normalized_sql
    assert "update library.local_track_files" in normalized_sql
    assert "library.local_tracks" in normalized_sql
    assert "bootstrap_context.library_id" in normalized_sql
    for stale_remote_field in (
        "remote_cover_url",
        "remote_cover_thumbnail_url",
        "remote_cover_source",
        "remote_cover_source_label",
        "remote_cover_album_url",
        "remote_cover_width",
        "remote_cover_height",
    ):
        assert normalized_sql.count(stale_remote_field) >= 2
    assert normalized_sql.count("- array[") >= 2
    assert normalized_sql.count("%(selected_cover_path)s::text") >= 2
    assert normalized_sql.count("%(selected_local_cover_source_path)s::text") >= 2
    assert normalized_sql.count("%(cover_revision)s::text") >= 2
    assert normalized_sql.count("%(local_cover_width)s::integer") == 2
    assert normalized_sql.count("%(local_cover_height)s::integer") == 2
    assert mutation_params == {
        "track_paths": sorted(track_paths),
        "selected_cover_path": str(selected_cover_path),
        "selected_local_cover_source_path": str(selected_source_path),
        "cover_revision": "cover-revision-123",
        "local_cover_width": 2000, "local_cover_height": 2000,
        # An unguarded write increments the revision first, so its rows carry the current one.
        "cover_revision_after_write_offset": 0,
    }
    assert "'cover_mutation_revision'" in normalized_sql[normalized_sql.index("updated_track_files as"):]
    assert connection.exit_exc_type is None
    inserts = [_normalized_sql(sql) for sql, _params in connection.executed if "insert into library." in _normalized_sql(sql)]
    assert len(inserts) == 2 and "insert into library.cover_mutation_revisions" in inserts[0] and (
        inserts[1].startswith("insert into library.album_cover_save_orders")), (
        "only the cover counter and the album's cover change (0322) may be inserted; inventory rows are only updated"
    )


@pytest.mark.parametrize("cover_selection_origin", ["user", "automatic"])
def test_postgres_cover_selection_persists_normalized_album_origin_and_guards_automatic_writes(
    monkeypatch,
    cover_selection_origin,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    class OriginConnection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            if "updated_albums" in _normalized_sql(sql):
                return FakeCursor([{
                    "input_path_count": 1,
                    "resolved_path_count": 1,
                    "selected_album_count": 1,
                    "album_track_file_count": 1,
                    "album_rows_updated": 1,
                    "track_file_rows_updated": 1,
                    "blocked_by_user_selection": False,
                }])
            return cursor

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = OriginConnection()
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://ownership-test"},
        connect=lambda _url: connection,
    )

    adapter.persist_cover_selection(
        track_paths={"C:/Music/Artist/Album/song.mp3"},
        selected_cover_path=Path("C:/Music/Artist/Album/cover.jpg"),
        cover_revision="revision-1",
        cover_selection_origin=cover_selection_origin,
        reject_if_user_controlled=cover_selection_origin == "automatic",
    )

    sql, params = next(
        (sql, params)
        for sql, params in connection.executed
        if "updated_albums" in _normalized_sql(sql)
    )
    normalized_sql = _normalized_sql(sql)
    assert params["cover_selection_origin"] == cover_selection_origin
    assert "cover_selection_origin" in normalized_sql
    assert "library.local_albums.metadata" in normalized_sql
    assert "library.local_track_files.metadata" in normalized_sql
    track_file_update_sql = normalized_sql.split("updated_track_files as (", 1)[1]
    assert "cover_selection_origin" not in track_file_update_sql
    if cover_selection_origin == "automatic":
        assert "reject_if_user_controlled" in params
        assert "metadata ->> 'cover_selection_origin'" in normalized_sql
        assert "<> 'user'" in normalized_sql


def test_postgres_cover_selection_explicit_clear_removes_album_and_track_authority(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    class ClearSelectionConnection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            if "updated_albums" in _normalized_sql(sql):
                return FakeCursor([{
                    "input_path_count": 1,
                    "resolved_path_count": 1,
                    "selected_album_count": 1,
                    "album_track_file_count": 2,
                    "album_rows_updated": 1,
                    "track_file_rows_updated": 2,
                }])
            return cursor

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = ClearSelectionConnection()
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://clear-cover-test"},
        connect=lambda _url: connection,
    )

    result = adapter.persist_cover_selection(
        track_paths={"C:/Music/Artist/Album/song.mp3"},
        selected_cover_path=None,
        clear_selection=True,
    )

    assert result == {"album_rows_updated": 1, "track_file_rows_updated": 2}
    sql, params = next(
        (sql, params)
        for sql, params in connection.executed
        if "updated_albums" in _normalized_sql(sql)
    )
    normalized_sql = _normalized_sql(sql)
    album_update_sql, track_file_update_sql = normalized_sql.split(
        "updated_track_files as (", 1
    )
    assert "cover_path = %(selected_cover_path)s" in album_update_sql
    assert params["selected_cover_path"] is None
    assert params["cover_revision"] is None
    for cleared_field in (
        "cover_path",
        "cover_revision",
        "selected_local_cover_source_path",
        "cover_selection_origin",
        "remote_cover_url",
        "remote_cover_thumbnail_url",
        "remote_cover_source",
        "remote_cover_source_label",
        "remote_cover_album_url",
        "remote_cover_width",
        "remote_cover_height",
    ):
        assert cleared_field in album_update_sql
    for cleared_track_field in (
        "cover_path",
        "cover_revision",
        "selected_local_cover_source_path",
        "remote_cover_url",
        "remote_cover_thumbnail_url",
        "remote_cover_source",
        "remote_cover_source_label",
        "remote_cover_album_url",
        "remote_cover_width",
        "remote_cover_height",
    ):
        assert cleared_track_field in track_file_update_sql
    assert "cover_selection_origin" not in track_file_update_sql


def test_scan_album_upsert_preserves_existing_cover_selection_origin():
    from music_app.services import scan_cache_persistence

    sql = _normalized_sql(scan_cache_persistence._upsert_local_album_sql())

    assert "else library.local_albums.metadata end || case" in sql
    assert "cover_selection_origin' = 'user' and not coalesce((" in sql
    # A kept user choice keeps its path, or follows the file its recorded revision proves (KNOWN-STALE-COVER-PATH).
    assert (
        "nullif(library.local_albums.metadata ->> 'remote_cover_url', '') is null and "
        "nullif(library.local_albums.metadata ->> 'cover_revision', '') = excluded.metadata ->> 'cover_revision'"
    ) in sql
    assert (
        "then excluded.cover_path else library.local_albums.cover_path end else excluded.cover_path end"
    ) in sql
    assert "cover_selection_provenance', '') <> 'explicit'" in sql
    assert "cover_selection_repair_previous,cover_path" in sql
    assert "cover_selection_repair_previous,cover_revision" in sql


def test_automatic_cover_persistence_reports_concurrent_user_selection_without_writing(
    monkeypatch,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    class ConcurrentUserConnection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            if "updated_albums" in _normalized_sql(sql):
                return FakeCursor([{
                    "input_path_count": 1,
                    "resolved_path_count": 1,
                    "selected_album_count": 1,
                    "album_track_file_count": 1,
                    "album_rows_updated": 0,
                    "track_file_rows_updated": 0,
                    "blocked_by_user_selection": True,
                }])
            return cursor

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = ConcurrentUserConnection()
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://concurrent-user"},
        connect=lambda _url: connection,
    )

    result = adapter.persist_cover_selection(
        track_paths={"C:/Music/Artist/Album/song.mp3"},
        selected_cover_path=Path("C:/Music/Artist/Album/cover.jpg"),
        cover_revision="automatic-revision",
        cover_selection_origin="automatic",
        reject_if_user_controlled=True,
    )

    assert result == {
        "album_rows_updated": 0,
        "track_file_rows_updated": 0,
        "blocked_by_user_selection": True,
    }
    normalized_calls = [_normalized_sql(sql) for sql, _params in connection.executed]
    assert not any(
        "insert into library.cover_mutation_revisions" in sql
        for sql in normalized_calls
    )
    assert [
        "publication-lock"
        if "pg_advisory_xact_lock" in sql
        else "bootstrap-context"
        if "bootstrap_context_ready" in sql
        else "guarded-cover-selection"
        if "updated_albums" in sql
        else "unexpected-write"
        for sql in normalized_calls
    ] == [
        "publication-lock",
        "bootstrap-context",
        "guarded-cover-selection",
    ]


def test_same_art_upgrade_requires_expected_user_origin_and_cover_revision(
    monkeypatch,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    class ExpectedStateConnection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            if "updated_albums" in _normalized_sql(sql):
                return FakeCursor([{
                    "input_path_count": 1,
                    "resolved_path_count": 1,
                    "selected_album_count": 1,
                    "album_track_file_count": 1,
                    "album_rows_updated": 1,
                    "track_file_rows_updated": 1,
                    "blocked_by_user_selection": False,
                    "blocked_by_expected_cover_state": False,
                }])
            return cursor

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = ExpectedStateConnection()
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://same-art-upgrade"},
        connect=lambda _url: connection,
    )

    adapter.persist_cover_selection(
        track_paths={"C:/Music/Artist/Album/song.mp3"},
        selected_cover_path=Path("C:/Music/Artist/Album/cover.jpg"),
        cover_revision="new-revision",
        cover_selection_origin="user",
        expected_cover_selection_origin="user",
        expected_cover_revision="old-revision",
    )

    sql, params = next(
        (sql, params)
        for sql, params in connection.executed
        if "updated_albums" in _normalized_sql(sql)
    )
    normalized_sql = _normalized_sql(sql)
    assert params["expected_cover_selection_origin"] == "user"
    assert params["expected_cover_revision"] == "old-revision"
    assert "metadata ->> 'cover_selection_origin'" in normalized_sql
    assert "metadata ->> 'cover_revision'" in normalized_sql
    assert "blocked_by_expected_cover_state" in normalized_sql


@pytest.mark.parametrize("expected", [(None, None), ("automatic", None), (None, "old"), ("automatic", "old")])
@pytest.mark.parametrize("blocked", [False, True])
def test_explicit_expected_cover_state_guards_partial_and_null_baselines(monkeypatch, expected, blocked):
    from music_app.services import scan_cache_persistence

    class ExpectedConnection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            if "updated_albums" in _normalized_sql(sql):
                return FakeCursor([{
                    "input_path_count": 1, "resolved_path_count": 1,
                    "selected_album_count": 1, "album_track_file_count": 1,
                    "album_rows_updated": 0 if blocked else 1,
                    "track_file_rows_updated": 0 if blocked else 1,
                    "blocked_by_expected_cover_state": blocked,
                }])
            return cursor

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = ExpectedConnection()
    adapter = scan_cache_persistence.PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated-test"},
        connect=lambda _url: connection,
    )
    guards = []
    result = adapter.persist_cover_selection(
        track_paths={"C:/Generated/song.mp3"}, selected_cover_path=Path("C:/Generated/cover.jpg"),
        cover_revision="new", cover_selection_origin="automatic",
        expected_cover_state=expected, commit_guard=lambda commit: (guards.append(True), commit()),
    )
    sql, params = next((sql, params) for sql, params in connection.executed if "updated_albums" in sql)
    assert params["expected_cover_selection_origin"] == (expected[0] or "")
    assert params["expected_cover_revision"] == (expected[1] or "")
    assert "blocked_by_expected_cover_state" in sql
    assert "%(expected_cover_selection_origin)s" in sql
    assert "%(expected_cover_revision)s" in sql
    revision_writes = [sql for sql, _ in connection.executed if "insert into library.cover_mutation_revisions" in _normalized_sql(sql)]
    assert len(revision_writes) == (0 if blocked else 1)
    assert guards == ([] if blocked else [True])
    assert result == ({"album_rows_updated": 0, "track_file_rows_updated": 0, "blocked_by_expected_cover_state": True} if blocked else {"album_rows_updated": 1, "track_file_rows_updated": 1})


@pytest.mark.parametrize("expected", [(), (None,), (None, None, None), "automatic", [None, None], ("invalid", None), (123, None), (None, 123)])
def test_explicit_expected_cover_state_rejects_invalid_input_before_connect(expected):
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    def reject_connect(_url):
        pytest.fail("Invalid expected state must not reach the database")

    adapter = PostgresScanCacheAdapter({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated-test"}, connect=reject_connect)
    with pytest.raises(ValueError):
        adapter.persist_cover_selection(track_paths={"C:/Generated/song.mp3"}, selected_cover_path=Path("C:/Generated/cover.jpg"), cover_revision="new", expected_cover_state=expected)


def test_reject_explicit_selection_requires_expected_state_before_connect():
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated-test"},
        connect=lambda _url: pytest.fail("An unguarded legacy replacement must not connect"),
    )
    with pytest.raises(ValueError, match="expected cover state"):
        adapter.persist_cover_selection(
            track_paths={"C:/Generated/song.mp3"},
            selected_cover_path=Path("C:/Generated/cover.jpg"), cover_revision="new",
            cover_selection_origin="automatic", reject_if_explicit_selection=True,
        )


@pytest.mark.parametrize("legacy", [{"expected_cover_selection_origin": "automatic"}, {"expected_cover_revision": "old"}, {"expected_cover_selection_origin": "automatic", "expected_cover_revision": "old"}])
def test_explicit_expected_cover_state_rejects_legacy_argument_mix(legacy):
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    adapter = PostgresScanCacheAdapter({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated-test"}, connect=lambda _url: pytest.fail("Invalid mixed guards must not connect"))
    with pytest.raises(ValueError):
        adapter.persist_cover_selection(track_paths={"C:/Generated/song.mp3"}, selected_cover_path=Path("C:/Generated/cover.jpg"), cover_revision="new", expected_cover_state=(None, None), **legacy)


@pytest.mark.parametrize("expected", [(None, None), ("automatic", None), (None, "old"), ("automatic", "old")])
def test_cache_wrapper_forwards_explicit_expected_cover_state(monkeypatch, expected):
    from music_app.services import cache
    calls = []
    adapter = SimpleNamespace(persist_cover_selection=lambda **kwargs: calls.append(kwargs) or {"album_rows_updated": 1})
    monkeypatch.setattr(cache, "_select_runtime_scan_cache_adapter", lambda _config: adapter)
    result = cache.persist_cover_selection_for_tracks_for_config({}, {"generated-track"}, Path("generated-cover"), expected_cover_state=expected)
    assert result == {"album_rows_updated": 1}
    assert calls[0]["expected_cover_state"] == expected
    assert "expected_cover_selection_origin" not in calls[0]
    assert "expected_cover_revision" not in calls[0]


@pytest.mark.parametrize("revision", [0, 12])
def test_cache_wrapper_forwards_expected_inventory_revision(monkeypatch, revision):
    from music_app.services import cache

    calls = []
    adapter = SimpleNamespace(
        persist_cover_selection=lambda **kwargs: calls.append(kwargs)
        or {"album_rows_updated": 1}
    )
    monkeypatch.setattr(cache, "_select_runtime_scan_cache_adapter", lambda _config: adapter)

    result = cache.persist_cover_selection_for_tracks_for_config(
        {},
        {"generated-track"},
        Path("generated-cover"),
        expected_inventory_mutation_revision=revision,
    )

    assert result == {"album_rows_updated": 1}
    assert calls[0]["expected_inventory_mutation_revision"] == revision


@pytest.mark.parametrize("rows", [1, 0])
def test_a_cover_look_up_save_hands_its_journaled_album_to_the_relation_owner(monkeypatch, rows):
    """6.5 (option a): a committed Cover Look Up save journals its album for relations (migration 0108); the
    owner that drains it is queued after the commit, off the response path, with no browse request: the keyed
    incremental drain (ensure_pending_relation_projection_ready), never a whole-scope refresh. A save that
    changed nothing queues nothing."""
    from concurrent.futures import Future

    from music_app.services import cache, gallery_projection_postgres as gallery, scoped_relation_projection

    submitted = []

    class Executor:
        """Holds each queued owner, as a busy write executor would: the save must not wait for it."""

        def submit(self, action):
            future = Future()
            submitted.append((action, future))
            return future

    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", Executor())
    monkeypatch.setattr(gallery, "_PENDING", {})
    adapter = SimpleNamespace(persist_cover_selection=lambda **_kwargs: {"album_rows_updated": rows})
    monkeypatch.setattr(cache, "_select_runtime_scan_cache_adapter", lambda _config: adapter)
    drained = []
    monkeypatch.setattr(scoped_relation_projection, "ensure_pending_relation_projection_ready",
                        lambda owner, **_kwargs: drained.append(owner) or {"initialized": True})
    monkeypatch.setattr(gallery, "ensure_gallery_projection_ready",
                        lambda *_a, **_k: pytest.fail("a cover save queued a whole-scope gallery rebuild"))
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": f"postgresql://cover-save-owner-{rows}"}

    result = cache.persist_cover_selection_for_tracks_for_config(
        config, {"/music/Artist/Album/01.flac"}, Path("/music/Artist/Album/cover.jpg"), cover_selection_origin="user",
    )

    assert result == {"album_rows_updated": rows}, "the save returned while its owner is still queued"
    assert config not in drained, "the save does not run the drain itself"
    if not rows:
        assert submitted == [], "a save that changed nothing hands nothing to the owner"
        return
    assert len(submitted) == 1, "one owner queued after the commit"
    action, future = submitted[0]
    future.set_result(action())
    # An earlier test's background owner may still be running and drain its own library here.
    assert [owner for owner in drained if owner == config] == [config], (
        "the queued owner drains the journaled album with no browse request")


def test_a_cover_save_owner_returns_quietly_before_the_relation_projection_is_initialized(monkeypatch, caplog):
    """6.5: startup owns initialization at the incremental builder version. Until then the cover-save owner
    has nothing to drain: it returns without an exception (nothing logged) and builds nothing."""
    from concurrent.futures import Future

    from music_app.services import cache, gallery_projection_postgres as gallery, scoped_relation_projection

    submitted = []

    class Executor:
        def submit(self, action):
            future = Future()
            submitted.append((action, future))
            return future

    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", Executor())
    monkeypatch.setattr(gallery, "_PENDING", {})
    adapter = SimpleNamespace(persist_cover_selection=lambda **_kwargs: {"album_rows_updated": 1})
    monkeypatch.setattr(cache, "_select_runtime_scan_cache_adapter", lambda _config: adapter)
    monkeypatch.setattr(scoped_relation_projection, "ensure_pending_relation_projection_ready",
                        lambda _config, **_kwargs: {"initialized": False})
    monkeypatch.setattr(gallery, "ensure_gallery_projection_ready",
                        lambda *_a, **_k: pytest.fail("an uninitialized projection was rebuilt by a cover save"))
    monkeypatch.setattr(gallery, "_ensure_gallery_projection_ready",
                        lambda *_a, **_k: pytest.fail("an uninitialized projection was rebuilt by a cover save"))

    cache.persist_cover_selection_for_tracks_for_config(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://cover-save-uninitialized"},
        {"/music/Artist/Album/01.flac"}, Path("/music/Artist/Album/cover.jpg"), cover_selection_origin="user",
    )

    assert len(submitted) == 1
    action, future = submitted[0]
    with caplog.at_level("ERROR"):
        future.set_result(action())
    assert future.exception() is None
    assert not [record for record in caplog.records if record.levelname in {"ERROR", "CRITICAL"}], \
        "the owner logged an exception for a projection startup has not initialized yet"


@pytest.mark.parametrize("legacy", [{"expected_cover_selection_origin": "automatic"}, {"expected_cover_revision": "old"}, {"expected_cover_selection_origin": "invalid", "expected_cover_revision": "old"}])
def test_legacy_expected_cover_state_still_rejects_partial_or_invalid_values(legacy):
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    adapter = PostgresScanCacheAdapter({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated-test"}, connect=lambda _url: pytest.fail("Invalid legacy guard must not connect"))
    with pytest.raises(ValueError):
        adapter.persist_cover_selection(track_paths={"C:/Generated/song.mp3"}, selected_cover_path=Path("C:/Generated/cover.jpg"), cover_revision="new", **legacy)


def test_postgres_cover_selection_rejects_stale_inventory_revision_after_lock_before_mutation(
    monkeypatch,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import (
        PostgresScanCacheAdapter,
        ScanCachePublicationSuperseded,
    )

    events: list[str] = []
    publication_lock_sql = _normalized_sql(
        scan_cache_persistence._inventory_publication_advisory_lock_sql(caller="cover_write")
    )
    inventory_revision_sql = _normalized_sql(
        scan_cache_persistence._load_inventory_mutation_revision_sql()
    )

    class StaleInventoryConnection(FakeConnection):
        def execute(self, sql, params=None):
            normalized_sql = _normalized_sql(sql)
            cursor = super().execute(sql, params)
            if normalized_sql == publication_lock_sql:
                events.append("publication-lock")
            elif "bootstrap_context_ready" in normalized_sql:
                events.append("bootstrap-context")
            elif normalized_sql == inventory_revision_sql:
                events.append("inventory-revision-read")
                return FakeCursor([{"inventory_mutation_revision": 12}])
            elif (
                "insert into library.cover_mutation_revisions" in normalized_sql
            ):
                events.append("cover-revision-increment")
            elif "updated_albums" in normalized_sql:
                events.append("cover-mutation")
                return FakeCursor([{
                    "input_path_count": 1,
                    "resolved_path_count": 1,
                    "selected_album_count": 1,
                    "album_track_file_count": 1,
                    "album_rows_updated": 1,
                    "track_file_rows_updated": 1,
                }])
            return cursor

        def commit(self):
            events.append("database-commit")
            super().commit()

        def __exit__(self, exc_type, exc, traceback):
            events.append("transaction-exit")
            return super().__exit__(exc_type, exc, traceback)

    connection = StaleInventoryConnection()
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://stale-cover-inventory"},
        connect=lambda _url: connection,
    )
    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)

    commit_guard_calls = []
    with pytest.raises(
        ScanCachePublicationSuperseded,
        match="Inventory changed while cover selection was prepared",
    ):
        adapter.persist_cover_selection(
            track_paths={"C:/Generated/Artist/Album/song.mp3"},
            selected_cover_path=Path("C:/Generated/Artist/Album/cover.jpg"),
            cover_revision="prepared-cover-revision",
            expected_inventory_mutation_revision=11,
            commit_guard=lambda commit: commit_guard_calls.append(commit),
        )

    assert events == [
        "publication-lock",
        "bootstrap-context",
        "inventory-revision-read",
        "transaction-exit",
    ]
    assert commit_guard_calls == []
    assert connection.commit_calls == 0
    assert connection.exit_exc_type is ScanCachePublicationSuperseded


def test_postgres_cover_selection_invokes_commit_guard_after_mutation_before_exit(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    events: list[str] = []

    class GuardedCommitConnection(FakeConnection):
        def execute(self, sql, params=None):
            normalized_sql = _normalized_sql(sql)
            if "local-inventory-publication" in normalized_sql:
                events.append("publication-lock")
            if "insert into library.cover_mutation_revisions" in normalized_sql:
                events.append("revision-increment")
            cursor = super().execute(sql, params)
            if "updated_albums" in normalized_sql:
                events.append("cover-mutation")
                return FakeCursor(
                    [{
                        "input_path_count": 1,
                        "resolved_path_count": 1,
                        "selected_album_count": 1,
                        "album_track_file_count": 1,
                        "album_rows_updated": 1,
                        "track_file_rows_updated": 1,
                    }]
                )
            return cursor

        def commit(self):
            events.append("database-commit")
            super().commit()

        def __exit__(self, exc_type, exc, traceback):
            events.append("transaction-exit")
            return super().__exit__(exc_type, exc, traceback)

    connection = GuardedCommitConnection()
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://pytest_guarded_cover_commit"},
        connect=lambda _url: connection,
    )
    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)

    def commit_guard(commit_action):
        events.append("guard-enter")
        result = commit_action()
        events.append("guard-exit")
        return result

    result = adapter.persist_cover_selection(
        track_paths={"C:/Generated/Artist/Album/song.mp3"},
        selected_cover_path=Path("C:/Generated/Artist/Album/cover.jpg"),
        cover_revision="selected-revision",
        commit_guard=commit_guard,
    )

    assert result == {"album_rows_updated": 1, "track_file_rows_updated": 1}
    assert connection.commit_calls == 1
    assert events == [
        "publication-lock",
        "revision-increment",
        "cover-mutation",
        "guard-enter",
        "database-commit",
        "guard-exit",
        "transaction-exit",
    ]


def test_postgres_cover_selection_guard_exception_rolls_back_transaction(monkeypatch):
    from music_app.services import scan_cache_persistence

    class GuardFailure(RuntimeError):
        pass

    class Connection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            if "updated_albums" in sql:
                return FakeCursor([{"input_path_count": 1, "resolved_path_count": 1, "selected_album_count": 1, "album_track_file_count": 1, "album_rows_updated": 1, "track_file_rows_updated": 1}])
            return cursor

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = Connection()
    adapter = scan_cache_persistence.PostgresScanCacheAdapter({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated-test"}, connect=lambda _url: connection)
    def reject_commit(_commit):
        raise GuardFailure("Selection changed before commit")
    with pytest.raises(GuardFailure, match="Selection changed"):
        adapter.persist_cover_selection(track_paths={"C:/Generated/song.mp3"}, selected_cover_path=Path("C:/Generated/cover.jpg"), cover_revision="new", expected_cover_state=(None, None), commit_guard=reject_commit)
    assert connection.commit_calls == 0
    assert connection.exit_exc_type is GuardFailure


def test_postgres_cover_selection_accepts_full_album_update_from_partial_track_match(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    class FullAlbumUpdateConnection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            if "updated_albums" in _normalized_sql(sql):
                return FakeCursor(
                    [{
                        "input_path_count": 1,
                        "resolved_path_count": 1,
                        "selected_album_count": 1,
                        "album_track_file_count": 2,
                        "album_rows_updated": 1,
                        "track_file_rows_updated": 2,
                    }]
                )
            return cursor

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://pytest_partial_album_cover"},
        connect=lambda _url: FullAlbumUpdateConnection(),
    )

    result = adapter.persist_cover_selection(
        track_paths={"C:/Generated/Artist/Album/disc-1.mp3"},
        selected_cover_path=Path("C:/Generated/Artist/Album/cover.jpg"),
        cover_revision="selected-revision",
    )

    assert result == {"album_rows_updated": 1, "track_file_rows_updated": 2}


@pytest.mark.parametrize(
    "counts",
    [
        pytest.param((2, 2, 1, 2, 0, 0), id="no-updates"),
        pytest.param((2, 2, 1, 2, 1, 1), id="partial-file-update"),
        pytest.param((2, 2, 1, 2, 2, 2), id="multiple-album-updates"),
        pytest.param((1, 1, 1, 2, 1, 2), id="input-path-count"),
        pytest.param((2, 1, 1, 2, 1, 2), id="resolved-path-count"),
        pytest.param((2, 2, 0, 2, 1, 2), id="selected-album-count"),
        pytest.param((2, 2, 1, 2, 0, 2), id="album-rows-updated"),
        pytest.param((2, 2, 1, 1, 1, 1), id="album-track-file-count"),
        pytest.param((2, 2, 1, 2, 1, 0), id="track-file-rows-updated"),
    ],
)
@pytest.mark.parametrize("linked_remote", [False, True], ids=["local", "remote"])
def test_postgres_cover_selection_guard_failure_reports_safe_counts(
    monkeypatch,
    counts,
    linked_remote,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    result_counts = dict(zip((
        "input_path_count", "resolved_path_count", "selected_album_count",
        "album_track_file_count", "album_rows_updated", "track_file_rows_updated",
    ), counts, strict=True))

    class MismatchConnection(FakeConnection):
        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            if "updated_albums" in _normalized_sql(sql):
                return FakeCursor([result_counts])
            return cursor

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = MismatchConnection()
    database_url = "postgresql://private-user:private-password@example/private-library"
    track_paths = {"C:/Private Music/one.mp3", "C:/Private Music/two.mp3"}
    cover_path = Path("C:/Private Music/cover.jpg")
    remote_url = "https://private.example/cover.jpg?token=private-token"
    cover_revision = "private-cover-hash"
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": database_url},
        connect=lambda _url: connection,
    )

    with pytest.raises(
        RuntimeError,
        match="complete selected album inventory",
    ) as raised:
        adapter.persist_cover_selection(
            track_paths=track_paths,
            selected_cover_path=None if linked_remote else cover_path,
            remote_cover_url=remote_url if linked_remote else None,
            cover_revision=cover_revision,
            commit_guard=lambda _commit: pytest.fail("Failed inventory must not commit"),
        )

    # Tracks that resolve to no album at all are loose tracks, reported as such.
    expected_type = (
        scan_cache_persistence.CoverSelectionWithoutAlbum
        if result_counts["selected_album_count"] == 0
        else RuntimeError
    )
    assert connection.exit_exc_type is expected_type
    assert connection.commit_calls == 0
    message = str(raised.value)
    for private_value in (*track_paths, str(cover_path), remote_url, cover_revision, database_url,
                          "private-user", "private-password", "private-token"):
        assert private_value not in message
    for name, value in {"expected_path_count": len(track_paths), **result_counts}.items():
        assert re.search(rf"\b{re.escape(name)}={value}\b", message), message


def test_cover_selection_success_cannot_be_overwritten_by_an_already_started_scan_publication(
    monkeypatch,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    stale_cover_path = "C:/Generated/Kaipa/Kaipa/Art/Back.jpg"
    selected_cover_path = Path("C:/Generated/Kaipa/Kaipa/cover.jpg")
    track_path = "C:/Generated/Kaipa/Kaipa/01 Musiken ar ljuset.mp3"
    store = {
        "album_cover_path": stale_cover_path,
        "track_file_cover_path": stale_cover_path,
    }
    store_lock = threading.Lock()
    advisory_locks: dict[str, threading.Lock] = {}
    scan_ready_to_commit = threading.Event()
    release_scan = threading.Event()
    selection_finished = threading.Event()

    class TransactionalConnection(FakeConnection):
        def __init__(self, role):
            super().__init__()
            self.role = role
            self.pending_album_cover_path = None
            self.pending_track_file_cover_path = None
            self.held_advisory_locks: list[threading.Lock] = []

        def __exit__(self, exc_type, exc, traceback):
            try:
                if exc_type is None:
                    with store_lock:
                        if self.pending_album_cover_path is not None:
                            store["album_cover_path"] = self.pending_album_cover_path
                        if self.pending_track_file_cover_path is not None:
                            store["track_file_cover_path"] = self.pending_track_file_cover_path
                return super().__exit__(exc_type, exc, traceback)
            finally:
                for advisory_lock in reversed(self.held_advisory_locks):
                    advisory_lock.release()

        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            normalized_sql = _normalized_sql(sql)
            if "pg_advisory_xact_lock" in normalized_sql:
                lock_match = re.search(r"'(album-haven:[^']+)'", sql)
                lock_key = lock_match.group(1) if lock_match else normalized_sql
                advisory_lock = advisory_locks.setdefault(lock_key, threading.Lock())
                advisory_lock.acquire()
                self.held_advisory_locks.append(advisory_lock)
                return FakeCursor([{"pg_advisory_xact_lock": None}])
            if "insert into library.local_albums" in normalized_sql:
                self.pending_album_cover_path = params["cover_path"]
            if "insert into library.local_track_files" in normalized_sql:
                file_entry = params["rows"][0]["metadata"]["scan_cache"]["file_entry"]
                self.pending_track_file_cover_path = file_entry["cover_path"]
                if self.role == "scan":
                    scan_ready_to_commit.set()
                    if not release_scan.wait(timeout=2):
                        raise RuntimeError("Timed out waiting to release the stale scan publication.")
            if "updated_albums" in normalized_sql:
                self.pending_album_cover_path = params["selected_cover_path"]
                self.pending_track_file_cover_path = params["selected_cover_path"]
                return FakeCursor(
                    [{
                        "input_path_count": 1,
                        "resolved_path_count": 1,
                        "selected_album_count": 1,
                        "album_track_file_count": 1,
                        "album_rows_updated": 1,
                        "track_file_rows_updated": 1,
                    }]
                )
            return cursor

    def connect(_database_url):
        role = "scan" if threading.current_thread().name == "stale-cover-scan" else "selection"
        return TransactionalConnection(role)

    stale_inventory_rows = (
        [],
        [{"cover_path": stale_cover_path}],
        [],
        [],
        [
            {
                "private_path": track_path,
                "metadata": {
                    "scan_cache": {
                        "file_entry": {
                            "path": track_path,
                            "cover_path": stale_cover_path,
                        }
                    }
                },
            }
        ],
    )
    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    monkeypatch.setattr(
        scan_cache_persistence,
        "_inventory_rows_from_albums",
        lambda _file_cache, _albums: stale_inventory_rows,
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://pytest_cover_race"},
        connect=connect,
        build_albums=lambda _file_cache, _selected_artists: [],
    )
    errors: list[BaseException] = []
    selection_result: dict[str, int] = {}

    def publish_stale_scan():
        try:
            adapter.save_snapshot(
                {},
                "generated-root",
                10.0,
            )
        except BaseException as exc:  # pragma: no cover - asserted below for thread handoff.
            errors.append(exc)

    def select_cover():
        try:
            selection_result.update(
                adapter.persist_cover_selection(
                    track_paths={track_path},
                    selected_cover_path=selected_cover_path,
                    cover_revision="selected-cover-revision",
                )
            )
        except BaseException as exc:  # pragma: no cover - asserted below for thread handoff.
            errors.append(exc)
        finally:
            selection_finished.set()

    scan_thread = threading.Thread(target=publish_stale_scan, name="stale-cover-scan")
    selection_thread = threading.Thread(target=select_cover, name="local-cover-selection")
    scan_thread.start()
    try:
        assert scan_ready_to_commit.wait(timeout=2)
        selection_thread.start()
        selection_returned_before_scan_commit = selection_finished.wait(timeout=0.2)
    finally:
        release_scan.set()
    scan_thread.join(timeout=2)
    selection_thread.join(timeout=2)

    assert not scan_thread.is_alive()
    assert not selection_thread.is_alive()
    assert errors == []
    assert selection_result == {
        "album_rows_updated": 1,
        "track_file_rows_updated": 1,
    }
    assert store == {
        "album_cover_path": str(selected_cover_path),
        "track_file_cover_path": str(selected_cover_path),
    }, (
        "Local-select reported success before the stale scan committed. "
        f"selection_returned_before_scan_commit={selection_returned_before_scan_commit}"
    )


def test_scan_rows_built_before_cover_selection_keep_the_selection_after_it_commits(
    monkeypatch,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    stale_cover_path = "C:/Generated/Kaipa/Kaipa/Art/Back.jpg"
    selected_cover_path = Path("C:/Generated/Kaipa/Kaipa/cover.jpg")
    track_path = "C:/Generated/Kaipa/Kaipa/01 Musiken ar ljuset.mp3"
    store = {
        "album_cover_path": stale_cover_path,
        "track_file_cover_path": stale_cover_path,
        "cover_mutation_revision": 0,
    }
    store_lock = threading.Lock()
    advisory_locks: dict[str, threading.Lock] = {}
    stale_rows_built = threading.Event()
    allow_scan_transaction = threading.Event()
    scan_connections = []
    scan_errors: list[BaseException] = []

    class RevisionAwareTransaction(FakeConnection):
        def __init__(self, role):
            super().__init__()
            self.role = role
            self.pending_album_cover_path = None
            self.pending_track_file_cover_path = None
            self.held_advisory_locks: list[threading.Lock] = []
            self.rolled_back = False

        def __exit__(self, exc_type, exc, traceback):
            self.rolled_back = exc_type is not None
            try:
                if exc_type is None:
                    with store_lock:
                        if self.pending_album_cover_path is not None:
                            store["album_cover_path"] = self.pending_album_cover_path
                        if self.pending_track_file_cover_path is not None:
                            store["track_file_cover_path"] = self.pending_track_file_cover_path
                        if self.role == "selection":
                            store["cover_mutation_revision"] += 1
                return super().__exit__(exc_type, exc, traceback)
            finally:
                for advisory_lock in reversed(self.held_advisory_locks):
                    advisory_lock.release()

        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            normalized_sql = _normalized_sql(sql)
            if "pg_advisory_xact_lock" in normalized_sql:
                lock_match = re.search(r"'(album-haven:[^']+)'", sql)
                lock_key = lock_match.group(1) if lock_match else normalized_sql
                advisory_lock = advisory_locks.setdefault(lock_key, threading.Lock())
                advisory_lock.acquire()
                self.held_advisory_locks.append(advisory_lock)
                return FakeCursor([{"pg_advisory_xact_lock": None}])
            if isinstance(params, dict) and "cover_changed_after" in params:
                # The scan reads back covers saved after it prepared.
                with store_lock:
                    saved_cover = store["track_file_cover_path"]
                return FakeCursor([{
                    "private_path": track_path, "album_id": 1, "cover_selection_origin": None,
                    "file_entry": {"path": track_path, "cover_path": saved_cover, "cover_revision": "selected-cover-revision"},
                }] if params["cover_changed_after"] < store["cover_mutation_revision"] else [])
            if "cover_mutation_revision" in normalized_sql and "updated_albums" not in normalized_sql:
                with store_lock:
                    revision = store["cover_mutation_revision"]
                return FakeCursor([{"cover_mutation_revision": revision}])
            if "insert into library.local_albums" in normalized_sql:
                self.pending_album_cover_path = params["cover_path"]
            if "insert into library.local_track_files" in normalized_sql:
                file_entry = params["rows"][0]["metadata"]["scan_cache"]["file_entry"]
                self.pending_track_file_cover_path = file_entry["cover_path"]
            if "updated_albums" in normalized_sql:
                self.pending_album_cover_path = params["selected_cover_path"]
                self.pending_track_file_cover_path = params["selected_cover_path"]
                return FakeCursor(
                    [{
                        "input_path_count": 1,
                        "resolved_path_count": 1,
                        "selected_album_count": 1,
                        "album_track_file_count": 1,
                        "album_rows_updated": 1,
                        "track_file_rows_updated": 1,
                    }]
                )
            return cursor

    def connect(_database_url):
        role = "scan" if threading.current_thread().name == "prebuilt-stale-cover-scan" else "selection"
        connection = RevisionAwareTransaction(role)
        if role == "scan":
            scan_connections.append(connection)
        return connection

    stale_inventory_rows = (
        [],
        [{"cover_path": stale_cover_path}],
        [],
        [],
        [
            {
                "private_path": track_path,
                "metadata": {
                    "scan_cache": {
                        "file_entry": {
                            "path": track_path,
                            "cover_path": stale_cover_path,
                        }
                    }
                },
            }
        ],
    )

    def build_stale_inventory_rows(file_cache, _albums):
        if not stale_rows_built.is_set():
            with store_lock:
                assert store["cover_mutation_revision"] == 0
            stale_rows_built.set()
            if not allow_scan_transaction.wait(timeout=2):
                raise RuntimeError("Timed out before stale scan publication was released.")
            return stale_inventory_rows
        # Rebuilt from the scan's entries with the newer cover taken in.
        cover_path = file_cache[track_path]["cover_path"]
        return (
            [], [{"cover_path": cover_path}], [], [],
            [{"private_path": track_path, "metadata": {"scan_cache": {"file_entry": {"path": track_path, "cover_path": cover_path}}}}],
        )

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    monkeypatch.setattr(
        scan_cache_persistence,
        "_inventory_rows_from_albums",
        build_stale_inventory_rows,
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://pytest_cover_revision_race"},
        connect=connect,
        build_albums=lambda _file_cache, _selected_artists: [],
    )

    def publish_prebuilt_stale_scan():
        try:
            adapter.save_snapshot(
                {track_path: {"path": track_path, "cover_path": stale_cover_path}},
                "generated-root",
                11.0,
            )
        except BaseException as exc:  # pragma: no cover - asserted below for thread handoff.
            scan_errors.append(exc)

    scan_thread = threading.Thread(
        target=publish_prebuilt_stale_scan,
        name="prebuilt-stale-cover-scan",
    )
    scan_thread.start()
    try:
        assert stale_rows_built.wait(timeout=2)
        selection_result = adapter.persist_cover_selection(
            track_paths={track_path},
            selected_cover_path=selected_cover_path,
            cover_revision="selected-cover-revision",
        )
        assert selection_result == {
            "album_rows_updated": 1,
            "track_file_rows_updated": 1,
        }
        with store_lock:
            assert store == {
                "album_cover_path": str(selected_cover_path),
                "track_file_cover_path": str(selected_cover_path),
                "cover_mutation_revision": 1,
            }
    finally:
        allow_scan_transaction.set()
    scan_thread.join(timeout=2)

    assert not scan_thread.is_alive()
    assert len(scan_connections) == 1
    assert {
        "scan_rolled_back": scan_connections[0].rolled_back,
        "scan_error_count": len(scan_errors),
        "store": store,
    } == {
        # The scan keeps its save and the cover saved while it ran.
        "scan_rolled_back": False,
        "scan_error_count": 0,
        "store": {
            "album_cover_path": str(selected_cover_path),
            "track_file_cover_path": str(selected_cover_path),
            "cover_mutation_revision": 1,
        },
    }


def test_set_based_track_sql_preserves_scoped_upsert_contract():
    from music_app.services import scan_cache_persistence

    sql = _normalized_sql(scan_cache_persistence._upsert_local_track_sql())

    assert "jsonb_to_recordset(%(rows)s::jsonb)" in sql
    assert "metadata jsonb" in sql
    assert "library.local_albums.library_id = bootstrap_context.library_id" in sql
    assert "library.local_artists.library_id = bootstrap_context.library_id" in sql
    assert "on conflict (library_id, track_key) do update" in sql
    for assignment in (
        "album_id = excluded.album_id",
        "artist_id = excluded.artist_id",
        "title = excluded.title",
        "disc_number = excluded.disc_number",
        "track_number = excluded.track_number",
        "duration_seconds = excluded.duration_seconds",
        "last_seen_at = now()",
        "metadata = library.local_tracks.metadata || excluded.metadata",
    ):
        assert assignment in sql


def test_set_based_track_upsert_skips_unchanged_conflict_rows():
    from music_app.services import scan_cache_persistence

    sql = _normalized_sql(scan_cache_persistence._upsert_local_track_sql())

    assert (
        "where ( library.local_tracks.album_id, library.local_tracks.artist_id, "
        "library.local_tracks.title, library.local_tracks.disc_number, "
        "library.local_tracks.track_number, library.local_tracks.duration_seconds, "
        "library.local_tracks.metadata ) is distinct from ( excluded.album_id, "
        "excluded.artist_id, excluded.title, excluded.disc_number, "
        "excluded.track_number, excluded.duration_seconds, "
        "library.local_tracks.metadata || excluded.metadata )"
    ) in sql


def test_every_track_write_passes_an_images_disc_to_its_sheets_tracks():
    from music_app.services import scan_cache_persistence as persistence

    for sql, source in (
        (persistence._upsert_local_track_sql(), "upserted_tracks"),
        (persistence._finalize_detached_album_restore_sql(), "updated_tracks"),
        (persistence._persist_targeted_inventory_tag_edit_sql(), "updated_tracks"),
        (persistence._persist_structural_album_tag_edit_sql(), "updated_tracks"),
        (persistence._persist_structural_album_tag_edit_sql(updates_release_year=True), "updated_tracks"),
    ):
        assert persistence._cue_tracks_follow_image_disc_cte(source) in sql


@pytest.mark.parametrize("updates_release_year", [False, True])
def test_an_album_save_that_writes_no_disc_leaves_the_sheets_step_out(updates_release_year):
    from music_app.services import scan_cache_persistence as persistence

    without = persistence._persist_structural_album_tag_edit_sql(
        updates_release_year=updates_release_year, writes_disc=False)
    whole = persistence._persist_structural_album_tag_edit_sql(updates_release_year=updates_release_year)
    assert "cue_" not in without
    step = persistence._cue_tracks_follow_image_disc_cte("updated_tracks")
    assert _normalized_sql(whole.replace(f"{step},", "")) == _normalized_sql(without), "nothing else differs"


def test_set_based_track_upsert_reports_albums_that_moved_tracks_left():
    from music_app.services import scan_cache_persistence

    sql = _normalized_sql(scan_cache_persistence._upsert_local_track_sql())

    assert (
        "returning library.local_tracks.id, library.local_tracks.album_id, "
        "library.local_tracks.library_id, library.local_tracks.disc_number )"
    ) in sql
    assert (
        "select distinct previous_track.album_id as vacated_album_id, "
        "upserted_tracks.album_id as successor_album_id from upserted_tracks "
        "join library.local_tracks as previous_track on previous_track.id = upserted_tracks.id "
        "where previous_track.album_id is not null "
        "and previous_track.album_id is distinct from upserted_tracks.album_id;"
    ) in sql


# The read that starts a retirement, answered with an emptied album that holds every kind of carried state.
_EMPTIED_HOLDING_ALL = [{"id": 5, "successor_key": "owner::next", "successor_artist_id": 7, "holds_rating": True, "holds_carried": True,
                         **{kind.holds: False for kind in KINDS}}]


def _move(vacated, successor):
    return {"vacated_album_id": vacated, "successor_album_id": successor}


@pytest.mark.parametrize("vacated_batches, expected", [
    (
        [[_move(7, 9), _move(3, 4)], [_move(7, 9), _move(3, 5)]],
        {"album_ids": [3, 3, 7], "successor_ids": [4, 5, 9], "split_ids": [3]},
    ),
    ([[_move(3, None)], []], {"album_ids": [3], "successor_ids": [None], "split_ids": []}),
    ([[], []], None),
])
def test_track_upsert_retires_only_vacated_albums_in_same_connection(
    monkeypatch, vacated_batches, expected
):
    from music_app.services import scan_cache_persistence

    monkeypatch.setattr(scan_cache_persistence, "_PIPELINE_BATCH_SIZE", 1)
    batches = iter(vacated_batches)

    class VacatingConnection(FakeConnection):
        def execute(self, sql, params=None):
            result = super().execute(sql, params)
            if "holds_rating" in sql:
                return FakeCursor([{**_EMPTIED_HOLDING_ALL[0], "id": album, "successor_key": successor and f"owner::{successor}"}
                                   for album, successor in zip(params["album_ids"], params["successor_ids"])])
            if sql.startswith("select album.id"):
                return FakeCursor([{"id": album} for album in params["album_ids"]])
            return FakeCursor(next(batches)) if "vacated_album_id" in sql else result

    connection = VacatingConnection()
    scan_cache_persistence._upsert_local_tracks_and_retire_vacated_albums(
        connection, [{"track_key": "one"}, {"track_key": "two"}]
    )

    retirement = [
        (sql, params) for sql, params in connection.executed
        if "insert into app.album_ratings" in sql or "delete from library.local_albums" in sql
    ]
    if expected is None:
        assert retirement == []
    else:
        # The read of the choices deletes only what holds nothing: here each album holds ratings.
        (choices_sql, choices_params), *carries, (delete_sql, delete_params) = retirement
        assert choices_sql.startswith("with emptied as materialized")
        assert "delete from library.local_albums" in delete_sql
        assert choices_params == delete_params == expected
        # Nothing is carried where no album took the tracks.
        assert [params for _sql, params in carries] == ([expected] if any(expected["successor_ids"]) else [])


def test_retirement_carries_ratings_then_deletes_every_vacated_album_left_empty():
    from music_app.services import empty_local_album_retirement as retirement

    executed = []
    connection = SimpleNamespace(execute=lambda sql, params: executed.append((sql, params))
                                 or SimpleNamespace(fetchall=lambda: _EMPTIED_HOLDING_ALL if len(executed) <= 2 else []))
    retirement.retire_vacated_local_albums(connection, [(5, 8)])

    # First the emptied albums, then what they hold (no choice here), then the ratings it would drop, for Log History
    # (none here, so no entry). The read of what they hold deletes only an album that holds nothing.
    (read_sql, _), (choices_sql, _), (dropped_sql, _), (carry_sql, _), (delete_sql, params) = executed
    for sql in (read_sql, choices_sql, dropped_sql):
        assert _normalized_sql(retirement.RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL) in _normalized_sql(sql)
    assert params == {"album_ids": [5], "successor_ids": [8], "split_ids": []}
    carry, delete = _normalized_sql(carry_sql), _normalized_sql(delete_sql)
    ratings, disc_ratings, identities, *_ = (_normalized_sql(table.statement()) for table in retirement.CARRIED_TABLES)
    assert "on conflict (library_id, album_key, account_id) do nothing" in ratings
    assert "on conflict (library_id, album_key, account_id, disc_key) do nothing" in disc_ratings
    assert "on conflict (library_id, album_key) do nothing" in identities
    assert "held.provenance" in ratings and "held.provenance" in disc_ratings and "held.decided_by_account_id" in identities
    # One statement for every table, which looks the moved albums up once.
    assert all(_normalized_sql(table.statement()) in carry for table in retirement.CARRIED_TABLES)
    assert {table.table for table in retirement.CARRIED_TABLES} < retirement.ALBUM_CHILD_TABLES
    # An empty row goes whatever it holds; only a track keeps it.
    for sql in (delete, carry):
        assert sql.count(_normalized_sql(retirement.RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL)) == 1
    assert "carried." not in delete


def test_nothing_is_carried_where_no_album_took_the_tracks():
    from music_app.services import empty_local_album_retirement as retirement

    executed = []
    emptied = [{**_EMPTIED_HOLDING_ALL[0], "holds_rating": False, "successor_key": None}]
    connection = SimpleNamespace(execute=lambda sql, params: executed.append(sql)
                                 or SimpleNamespace(fetchall=lambda: emptied if len(executed) <= 2 else []))
    retirement.retire_vacated_local_albums(connection, [(5, None), (6, None)])
    retirement.retire_vacated_local_albums(connection, [])

    # What they hold, what a person chose about them, and the delete.
    assert len(executed) == 3 and executed[1] == retirement._EMPTIED_CHOICES_SQL and retirement._CARRY_SQL not in executed


def test_a_carried_table_may_name_its_album_by_id():
    from music_app.services.empty_local_album_retirement import CarriedTable

    copied = _normalized_sql(CarriedTable("library.notes", keys=("slot",), copied=("note",), album="album_id").statement())
    moved = _normalized_sql(CarriedTable("library.notes", keys=("slot",), moves=True, album="album_id").statement())

    assert "insert into library.notes as own (album_id, slot, note) select held.new_album, held.slot, held.note" in copied
    assert "on conflict (album_id, slot) do nothing" in copied
    assert "set album_id = held.new_album" in moved and "own.slot = held.slot" in moved
    for sql in (copied, moved):
        assert "held.album_id = vacated.album_id" in sql and "library_id" not in sql


def test_set_based_track_file_sql_preserves_scoped_upsert_contract():
    from music_app.services import scan_cache_persistence

    sql = _normalized_sql(scan_cache_persistence._upsert_local_track_file_sql())

    assert "jsonb_to_recordset(%(rows)s::jsonb)" in sql
    assert "metadata jsonb" in sql
    assert "library.local_tracks.library_id = bootstrap_context.library_id" in sql
    assert "library.require_local_track_file_root_id(" in sql
    assert "on conflict (private_path) do update" in sql
    for assignment in (
        "track_id = excluded.track_id",
        "library_root_id = excluded.library_root_id",
        "relative_path = excluded.relative_path",
        "file_size_bytes = excluded.file_size_bytes",
        "modified_at = excluded.modified_at",
        "last_seen_at = now()",
        "metadata = ( library.local_track_files.metadata || excluded.metadata ) #- '{scan_cache,stale_marked_at}'",
    ):
        assert assignment in sql


def test_set_based_track_file_upsert_skips_unchanged_conflict_rows():
    from music_app.services import scan_cache_persistence

    sql = _normalized_sql(scan_cache_persistence._upsert_local_track_file_sql())

    assert (
        "where ( library.local_track_files.track_id, "
        "library.local_track_files.library_root_id, "
        "library.local_track_files.relative_path, "
        "library.local_track_files.file_size_bytes, "
        "library.local_track_files.modified_at, "
        "library.local_track_files.metadata ) is distinct from ( "
        "excluded.track_id, excluded.library_root_id, excluded.relative_path, "
        "excluded.file_size_bytes, excluded.modified_at, "
        "(library.local_track_files.metadata || excluded.metadata) "
        "#- '{scan_cache,stale_marked_at}' )"
    ) in sql


def test_structural_album_edit_scopes_selection_and_completeness_to_active_track_files():
    from music_app.services import scan_cache_persistence

    sql = _normalized_sql(
        scan_cache_persistence._persist_structural_album_tag_edit_sql()
    )

    assert sql.count(
        "library.local_track_files.metadata #>> '{scan_cache,stale}'"
    ) >= 2
    assert sql.count("::boolean, false ) is false") >= 2


def test_structural_album_artist_rename_updates_retained_album_owner():
    from music_app.services import scan_cache_persistence

    sql = _normalized_sql(
        scan_cache_persistence._persist_structural_album_tag_edit_sql()
    )
    destination_artist_position = sql.index("inserted_destination_artist as (")
    renamed_source_position = sql.index("renamed_source_album as (")
    inserted_destination_position = sql.index("inserted_destination_album as (")
    destination_artist_sql = sql[destination_artist_position:renamed_source_position]
    renamed_source_sql = sql[renamed_source_position:inserted_destination_position]

    assert destination_artist_position < renamed_source_position
    assert "input_path_count" not in destination_artist_sql
    assert "source_album_track_files" not in destination_artist_sql
    assert "artist_id = (select id from inserted_destination_artist)" in renamed_source_sql
    assert "%(destination_artist_metadata)s::jsonb" in renamed_source_sql
    assert "updated_renamed_album_owner as (" in renamed_source_sql
    assert "featured_kind = 'owner'" in renamed_source_sql
    assert (
        "library.local_album_featured_artists.artist_id = "
        "validated_source_album.artist_id"
    ) in renamed_source_sql


def test_structural_album_artist_rename_resolves_each_track_artist():
    from music_app.services import scan_cache_persistence

    sql = _normalized_sql(
        scan_cache_persistence._persist_structural_album_tag_edit_sql()
    )

    assert "track_artist_key text" in sql
    assert "track_artist_name text" in sql
    assert "inserted_track_artists as (" in sql
    assert "returning library.local_artists.id, library.local_artists.artist_key" in sql
    assert "resolved_track_artists as materialized (" in sql
    assert (
        "artist_id = case when selected_track_files.file_entry ? 'artist' "
        "or selected_track_files.file_entry ? 'album_artist' then ( select resolved_track_artists.id "
        "from resolved_track_artists where resolved_track_artists.artist_key = "
        "selected_track_files.track_artist_key ) else library.local_tracks.artist_id end"
    ) in sql


@pytest.mark.parametrize("canonical_origin,canonical_provenance", [
    ("automatic", None), ("user", "explicit"),
])
def test_scan_publication_returns_actual_canonical_cover_for_repaired_files(
    monkeypatch, canonical_origin, canonical_provenance,
):
    from music_app.services import scan_cache_persistence

    path = "C:/Music/Artist/Album/01.flac"
    entry = {"path": path, "album": "Album", "album_artist": "Artist",
             "artist": "Artist", "title": "Track", "mtime": 1.0, "size": 123,
             "track_number": 1, "disc_number": 1, "duration_seconds": 180,
             "library_root_id": "main", "cover_path": "C:/Music/Random/cover.png"}
    canonical = {**entry, "album_id": 42, "cover_path": "C:/Music/Artist/Album/selected.png",
                 "cover_revision": "canonical", "cover_selection_origin": canonical_origin,
                 "cover_selection_provenance": canonical_provenance,
                 "local_cover_width": 4000, "local_cover_height": 4000}

    class RepairConnection(FakeConnection):
        rollback_calls = 0

        def __exit__(self, exc_type, exc, traceback):
            result = super().__exit__(exc_type, exc, traceback)
            # Match psycopg's transaction context: commit success, rollback failure.
            if exc_type is None:
                self.commit()
            else:
                self.rollback_calls += 1
            return result

        def execute(self, sql, params=None):
            cursor = super().execute(sql, params)
            if "with repaired_albums as" in sql:
                return FakeCursor([{"private_path": path, "file_entry": canonical}])
            return cursor

    def rebuilt_albums(cache, separate_release_keys):
        albums = scan_cache_persistence.build_albums_from_file_cache(cache, separate_release_keys)
        for album in albums:
            album.cover_selection_repair_previous = {
                "cover_path": entry["cover_path"], "cover_revision": "old",
                "cover_selection_origin": "user",
            }
        return albums

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = RepairConnection()
    adapter = scan_cache_persistence.PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example"},
        connect=lambda _url: connection, build_albums=rebuilt_albums,
    )
    committed = adapter.save_snapshot({path: entry}, "root", 5.0)
    assert committed["repaired_cover_entries"] == {path: canonical}
    assert connection.commit_calls == 1
    queries = [sql for sql, _params in connection.executed]
    repair_index = next(index for index, sql in enumerate(queries) if "with repaired_albums as" in sql)
    assert any("insert into library.local_track_files" in sql for sql in queries[:repair_index])
    repair_sql, params = connection.executed[repair_index]
    assert params["album_keys"] == ["artist::album"]
    for clause in ("owner.account_id = lib.owner_account_id", "roots.is_active is true",
                   "album.library_id = tracks.library_id", "files.scan_cache_stale is false",
                   "local_album_membership_problem", "exception_type"):
        assert clause in repair_sql

    def reject_commit(_action):
        raise RuntimeError("snapshot cancelled before commit")

    with pytest.raises(RuntimeError, match="snapshot cancelled"):
        adapter.save_snapshot({path: entry}, "root", 5.0,
                              publication_commit_guard=reject_commit)
    assert connection.commit_calls == 1
    assert connection.exit_exc_type is RuntimeError
    assert connection.rollback_calls == 1


def test_scan_publication_relies_on_row_local_identity_constraint_without_full_library_reconciliation():
    import inspect

    from music_app.services import scan_cache_persistence

    source = inspect.getsource(
        scan_cache_persistence.PostgresScanCacheAdapter.save_snapshot
    )

    assert "_upsert_local_album_sql()" in source
    assert "_upsert_local_tracks_and_retire_vacated_albums(connection, track_rows, statistics.refresh)" in source
    assert "_upsert_local_track_file_sql()" in source
    assert "_execute_semantic_local_album_reconciliation(connection)" not in source


def test_set_based_batches_unwrap_nested_jsonb_before_wrapping_outer_payload(monkeypatch):
    from music_app.services import scan_cache_persistence

    class FakeJsonb:
        def __init__(self, obj):
            self.obj = obj

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", FakeJsonb)
    connection = FakeConnection()

    scan_cache_persistence._execute_set_based_batches(
        connection,
        "set-based sql",
        [
            {
                "track_key": "track-1",
                "metadata": FakeJsonb(
                    {"scan_cache": {"file_entry": {"album": "Tender Buttons"}}}
                ),
            }
        ],
    )

    outer_payload = connection.executed[0][1]["rows"]
    assert isinstance(outer_payload, FakeJsonb)
    assert outer_payload.obj == [
        {
            "track_key": "track-1",
            "metadata": {
                "scan_cache": {"file_entry": {"album": "Tender Buttons"}}
            },
        }
    ]


def test_postgres_scan_cache_adapter_batches_large_track_publication_setwise(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    row_counts = {
        "artist": 401,
        "album": 401,
        "featured": 401,
        "track": 7_201,
        "track_file": 7_201,
    }
    inventory_rows = (
        [{"row": index} for index in range(row_counts["artist"])],
        [{"row": index} for index in range(row_counts["album"])],
        [
            {
                "album_key": f"album-{index}",
                "artist_key": f"artist-{index}",
                "featured_kind": "owner",
            }
            for index in range(row_counts["featured"])
        ],
        [{"row": index} for index in range(row_counts["track"])],
        [
            {"private_path": f"C:/Music/track-{index}.flac"}
            for index in range(row_counts["track_file"])
        ],
    )
    monkeypatch.setattr(
        scan_cache_persistence,
        "_inventory_rows_from_albums",
        lambda _file_cache, _albums: inventory_rows,
    )
    connection = FakeConnection()
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        build_albums=lambda _file_cache, _selected_artists: [],
    )

    adapter.save_snapshot({}, "root-identity", 5.0)

    pipelined_sql_markers = (
        "insert into library.local_artists",
        "insert into library.local_albums",
        "insert into library.local_album_featured_artists",
    )
    pipelined_execute_indexes = [
        index
        for index, (sql, params) in enumerate(connection.executed)
        if params is not None
        and any(marker in sql for marker in pipelined_sql_markers)
    ]
    track_execute_indexes = [
        index
        for index, (sql, _params) in enumerate(connection.executed)
        if "insert into library.local_tracks" in sql
    ]
    track_file_execute_indexes = [
        index
        for index, (sql, _params) in enumerate(connection.executed)
        if "insert into library.local_track_files" in sql
    ]
    pipeline_batch_size = 1_000
    expected_pipeline_batches = sum(
        (row_count + pipeline_batch_size - 1) // pipeline_batch_size
        for row_count in (
            row_counts["artist"],
            row_counts["album"],
            row_counts["featured"],
        )
    )
    assert connection.pipeline_entries == expected_pipeline_batches
    assert connection.pipeline_exits == expected_pipeline_batches
    assert len(pipelined_execute_indexes) == 1_203
    assert max(connection.pipeline_execute_counts) <= pipeline_batch_size
    assert all(
        connection.execute_pipeline_states[index]
        for index in pipelined_execute_indexes
    )
    assert len(track_execute_indexes) == 8
    assert len(track_file_execute_indexes) == 8
    assert all(
        connection.execute_pipeline_states[index] is False
        for index in [*track_execute_indexes, *track_file_execute_indexes]
    )
    track_batch_sizes = [
        len(connection.executed[index][1]["rows"])
        for index in track_execute_indexes
    ]
    track_file_batch_sizes = [
        len(connection.executed[index][1]["rows"])
        for index in track_file_execute_indexes
    ]
    assert track_batch_sizes == [1_000] * 7 + [201]
    assert track_file_batch_sizes == [1_000] * 7 + [201]
    assert sum(track_batch_sizes) == row_counts["track"]
    assert sum(track_file_batch_sizes) == row_counts["track_file"]
    assert len(pipelined_execute_indexes) + len(track_execute_indexes) + len(track_file_execute_indexes) == 1_219
    assert max(track_execute_indexes) < min(track_file_execute_indexes)
    # Missing files are found after every file row is written (marked only when any exist).
    stale_mark_index = next(
        index
        for index, (sql, _params) in enumerate(connection.executed)
        if sql == scan_cache_persistence._scan_missing_candidates_sql()
    )
    assert max(track_file_execute_indexes) < stale_mark_index
    relation_source_index = next(
        index
        for index, (sql, _params) in enumerate(connection.executed)
        if "as owner_artist_id" in sql
    )
    assert stale_mark_index < relation_source_index
    assert connection.execute_pipeline_states[relation_source_index] is False


def test_cache_update_publishes_only_the_changed_files_albums(monkeypatch):
    """A whole-library cache save stamped stale rows over a running scan's (sandbox2, 14:06)."""
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = FakeConnection()
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )

    def entry(path, album):
        return {"path": path, "mtime": 1.0, "size": 1, "album": album, "album_artist": "Can",
                "artist": "Can", "title": Path(path).stem, "track_number": 1, "disc_number": 1,
                "disc_number_raw": "1", "duration_seconds": 1, "year": 1971, "edition": "", "album_rating": 0,
                "library_root_id": "main", "library_root_category": "main_library", "exception_type": None}

    changed = "C:/Music/Can/Tago Mago/01 Paperhouse.flac"
    file_cache = {
        changed: entry(changed, "Tago Mago"),
        "C:/Music/Can/Tago Mago/02 Mushroom.flac": entry("C:/Music/Can/Tago Mago/02 Mushroom.flac", "Tago Mago"),
        "C:/Music/Can/Ege Bamyasi/01 Pinch.flac": entry("C:/Music/Can/Ege Bamyasi/01 Pinch.flac", "Ege Bamyasi"),
    }

    adapter.save_snapshot(file_cache, "root-identity", 1.0, publish_paths={changed})

    published_paths = sorted(
        row["private_path"]
        for sql, params in connection.executed if "insert into library.local_track_files" in sql
        for row in params["rows"]
    )
    assert published_paths == sorted(path for path in file_cache if "Tago Mago" in path)
    executed_sql = [sql for sql, _params in connection.executed]
    assert scan_cache_persistence._synchronize_local_album_featured_artists_sql() not in executed_sql
    assert scan_cache_persistence._synchronize_targeted_local_album_featured_artists_sql() in executed_sql
    assert scan_cache_persistence._scan_missing_candidates_sql() not in executed_sql


def test_postgres_scan_cache_adapter_saves_inventory_rows(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = FakeConnection()
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )
    file_cache = {
        "C:/Music/Broadcast/Tender Buttons/01 I Found The F.mp3": {
            "path": "C:/Music/Broadcast/Tender Buttons/01 I Found The F.mp3",
            "mtime": 1710000000.0,
            "size": 12345,
            "album": "Tender Buttons",
            "album_artist": "Broadcast",
            "title": "I Found The F",
            "track_number": 1,
            "disc_number": 1,
            "disc_number_raw": "1",
            "artist": "Broadcast",
            "duration_seconds": 178,
            "cover_path": "C:/Music/Broadcast/Tender Buttons/cover.jpg",
            "local_cover_width": 600,
            "local_cover_height": 600,
            "remote_cover_url": None,
            "remote_cover_thumbnail_url": None,
            "remote_cover_source": None,
            "remote_cover_source_label": None,
            "remote_cover_album_url": None,
            "remote_cover_width": None,
            "remote_cover_height": None,
            "year": 2005,
            "edition": "",
            "album_rating": 0,
            "library_root_id": "main",
            "library_root_category": "main_library",
            "exception_type": None,
        },
        "C:/Music/Incoming/problem-file.mp3": {
            "path": "C:/Music/Incoming/problem-file.mp3",
            "mtime": 1710000005.0,
            "size": 999,
            "album": "Loose Tracks",
            "album_artist": "Unknown Artist",
            "title": "Problem File",
            "track_number": None,
            "disc_number": None,
            "disc_number_raw": None,
            "artist": "Unknown Artist",
            "duration_seconds": None,
            "cover_path": None,
            "local_cover_width": None,
            "local_cover_height": None,
            "remote_cover_url": None,
            "remote_cover_thumbnail_url": None,
            "remote_cover_source": None,
            "remote_cover_source_label": None,
            "remote_cover_album_url": None,
            "remote_cover_width": None,
            "remote_cover_height": None,
            "year": None,
            "edition": None,
            "album_rating": 0,
            "library_root_id": "incoming",
            "library_root_category": "hoard",
            "exception_type": "missing_tags",
        }
    }

    adapter.save_snapshot(
        file_cache,
        "root-identity",
        1710000010.0,
    )

    executed_sql = [sql for sql, _params in connection.executed]
    assert any("update library.libraries" in sql for sql in executed_sql)
    assert any("insert into library.local_artists" in sql for sql in executed_sql)
    assert any("insert into library.local_albums" in sql for sql in executed_sql)
    assert any("insert into library.local_album_featured_artists" in sql for sql in executed_sql)
    assert any("delete from library.local_album_featured_artists" in sql for sql in executed_sql)
    assert any("insert into library.local_tracks" in sql for sql in executed_sql)
    assert any("insert into library.local_track_files" in sql for sql in executed_sql)
    assert scan_cache_persistence._scan_missing_candidates_sql() in executed_sql
    # The full publication advances the inventory revision as its last write,
    # so a whole-library save prepared before it is superseded, not applied.
    assert executed_sql[-1] == scan_cache_persistence._increment_inventory_mutation_revision_sql()

    snapshot_params = [
        params for sql, params in connection.executed if "update library.libraries" in sql
    ][0]
    assert snapshot_params["scan_cache"]["library_root_identity"] == "root-identity"
    assert snapshot_params["scan_cache"]["last_scan"] == 1710000010.0
    # 0312: relation views live only in their indexed rows.
    assert "relation_views" not in snapshot_params["scan_cache"]
    assert snapshot_params["scan_cache"]["relation_projection"]["status"] == "stale"

    track_file_rows = [
        row
        for sql, params in connection.executed
        if "insert into library.local_track_files" in sql
        for row in params["rows"]
    ]
    assert len(track_file_rows) == 2
    track_file_params = track_file_rows[0]
    assert track_file_params["private_path"].replace("\\", "/") == (
        "C:/Music/Broadcast/Tender Buttons/01 I Found The F.mp3"
    )
    assert track_file_params["file_size_bytes"] == 12345
    assert track_file_params["metadata"]["scan_cache"]["stale"] is False
    assert track_file_params["metadata"]["scan_cache"]["file_entry"]["album"] == "Tender Buttons"
    cache_only_params = track_file_rows[1]
    assert cache_only_params["private_path"] == "C:/Music/Incoming/problem-file.mp3"
    assert cache_only_params["metadata"]["scan_cache"]["cache_only"] is True
    assert cache_only_params["metadata"]["scan_cache"]["file_entry"]["exception_type"] == "missing_tags"
    stale_params = [
        params for sql, params in connection.executed
        if sql == scan_cache_persistence._scan_missing_candidates_sql()
    ][0]
    assert stale_params["current_paths"] == [
        "C:/Music/Broadcast/Tender Buttons/01 I Found The F.mp3",
        "C:/Music/Incoming/problem-file.mp3",
    ]

    synchronize_params = next(
        params
        for sql, params in connection.executed
        if "delete from library.local_album_featured_artists" in sql
    )
    assert synchronize_params["synchronized_sources"] == [
        "runtime_scan_cache",
        "repair_featured_artist_backfill",
    ]
    assert synchronize_params["current_featured_rows"] == [
        {
            "album_key": "broadcast::tender buttons",
            "artist_key": "broadcast",
            "featured_kind": "owner",
        },
    ]


def test_exception_file_with_album_tags_stays_detached_from_album_inventory(monkeypatch):
    from music_app.services import scan_cache_persistence

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    path = "C:/Music/Incoming/problem-file.mp3"
    file_cache = {
        path: {
            "path": path,
            "mtime": 1.0,
            "size": 123,
            "album": "Loose Tracks",
            "album_artist": "Unknown Artist",
            "artist": "Unknown Artist",
            "title": "Problem File",
            "track_number": None,
            "disc_number": None,
            "duration_seconds": None,
            "exception_type": "missing_tags",
        }
    }

    _artists, album_rows, _featured, track_rows, _track_files = (
        scan_cache_persistence._inventory_rows_from_albums(file_cache, [])
    )

    assert album_rows == []
    assert track_rows[0]["album_key"] is None


def test_explicit_scan_publishes_family_links_before_compilation_aware_ready_metadata_on_same_transaction(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = FakeConnection()
    events = []
    relation_views = {
        "artists": ["Artist One", "Artist Two"],
        "artists_sidebar": ["Artist One"],
        "family_to_artists": {},
        "folder_related": {"Artist One": ["Artist Two"]},
        "sidebar_families": [],
        "alias_to_canonical": {},
        "canonical_to_aliases": {},
    }
    published_relation_timestamps = []

    def replace_family_projection(active_connection, payload, *, relations_last_built):
        assert active_connection is connection
        assert payload["folder_related"] == relation_views["folder_related"]
        assert payload["artists"] == relation_views["artists"]
        assert relations_last_built > 0
        published_relation_timestamps.append(relations_last_built)
        events.append("family_replace")

    published_search_metadata = []

    def replace_search_projection(
        active_connection,
        payload,
        *,
        metadata,
        relations_last_built,
    ):
        assert active_connection is connection
        assert payload["artists"] == relation_views["artists"]
        assert payload["folder_related"] == relation_views["folder_related"]
        assert relations_last_built == published_relation_timestamps[0]
        published_search_metadata.append(dict(metadata))
        events.append("search_replace")

    monkeypatch.setattr(
        scan_cache_persistence,
        "replace_artist_family_projection_in_transaction",
        replace_family_projection,
    )
    monkeypatch.setattr(
        scan_cache_persistence,
        "replace_artist_search_projection_in_transaction",
        replace_search_projection,
        raising=False,
    )
    monkeypatch.setattr(
        scan_cache_persistence,
        "build_relation_views_from_postgres_rows",
        lambda _config, _rows: relation_views,
    )
    monkeypatch.setattr(
        scan_cache_persistence,
        "relation_source_fingerprint",
        lambda _rows: "canonical-fingerprint",
    )
    original_execute = connection.execute

    def execute(sql, params=None):
        if "jsonb_build_object('scan_cache'" in sql:
            events.append("scan_cache_save")
        return original_execute(sql, params)

    connection.execute = execute
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        build_albums=lambda _file_cache, _selected_artists: [],
    )

    adapter.save_snapshot(
        {},
        "root-identity",
        10.0,
        rebuild_relation_projection=True,
    )

    assert events == ["family_replace", "search_replace", "scan_cache_save"]
    snapshot_params = next(
        params
        for sql, params in connection.executed
        if "jsonb_build_object('scan_cache'" in sql
    )
    assert snapshot_params["scan_cache"]["relations_last_built"] == (
        published_relation_timestamps[0]
    )
    assert snapshot_params["scan_cache"]["relation_projection"]["status"] == "ready"
    assert snapshot_params["scan_cache"]["relation_projection"]["source_fingerprint"] == (
        "canonical-fingerprint"
    )
    assert snapshot_params["scan_cache"]["relation_projection"]["built_from_fingerprint"] == (
        "canonical-fingerprint"
    )
    assert snapshot_params["scan_cache"]["relation_projection"]["builder_version"] == (
        scan_cache_persistence.RELATION_PROJECTION_BUILDER_VERSION
    )
    assert published_search_metadata == [
        snapshot_params["scan_cache"]["relation_projection"]
    ]


def test_targeted_structural_relation_patch_avoids_full_source_load(monkeypatch):
    from music_app.services import album_separation_drain
    # The publication is faked here; the save's own separation decision has its live tests.
    monkeypatch.setattr(album_separation_drain, "decide_own_marks", lambda *_arguments: ())
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services import scoped_relation_projection as scoped

    connection = SimpleNamespace(transaction=contextlib.nullcontext)
    published = {"projection_mode": "targeted", "orphaned_source_artists": ["Ovderhead"],
                 "relation_view_patch": {"remove": {"artists": ["Ovderhead"]},
                                         "upsert": {"artists": ["Overhead"]}}}
    calls = []

    def publish(conn, **scope):
        assert conn is connection
        calls.append(scope)
        return published

    def forbidden(*args, **kwargs):
        pytest.fail("the edit wrapper must not load or rebuild full-library relations")

    monkeypatch.setattr(scoped, "publish_affected_relation_projection", publish)
    monkeypatch.setattr(persistence, "load_relation_source_rows_sql", forbidden)
    result = persistence._patch_structural_relation_projection(
        connection,
        previous_entries={"old.flac": {"album_id": 41, "artist": "Ovderhead"}},
        updated_entries={"new.flac": {"album_id": 42, "artist": "Overhead"}},
        source_album_vacated=True,
        affected_album_ids=[43],
        expected_gallery_generation=7,
    )
    assert result is published
    assert calls == [{"album_ids": {41, 42, 43}, "track_paths": {"old.flac", "new.flac"},
                      "reason": "structural_tag_edit", "config": None,
                      "expected_gallery_generation": 7}]


def test_stale_structural_relation_patch_reports_authoritative_orphan(monkeypatch):
    from music_app.services import album_separation_drain
    # The publication is faked here; the save's own separation decision has its live tests.
    monkeypatch.setattr(album_separation_drain, "decide_own_marks", lambda *_arguments: ())
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services import scoped_relation_projection as scoped

    # The indexed publisher owns orphan detection, not a retained legacy snapshot.
    authoritative = {"projection_mode": "targeted", "orphaned_source_artists": ["Ovderhead"]}
    calls = []

    def publish(connection, **scope):
        calls.append(scope)
        return authoritative

    monkeypatch.setattr(scoped, "publish_affected_relation_projection", publish)
    result = persistence._patch_structural_relation_projection(
        SimpleNamespace(transaction=contextlib.nullcontext), previous_entries={"track.flac": {"album_id": 41}},
        updated_entries={}, source_album_vacated=True,
    )
    assert result is authoritative
    assert result["orphaned_source_artists"] == ["Ovderhead"]
    assert calls[0]["album_ids"] == {41}
    assert calls[0]["track_paths"] == {"track.flac"}


def test_targeted_structural_relation_patch_marks_unsafe_shape_stale(monkeypatch):
    from music_app.services import album_separation_drain
    # The publication is faked here; the save's own separation decision has its live tests.
    monkeypatch.setattr(album_separation_drain, "decide_own_marks", lambda *_arguments: ())
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services import scoped_relation_projection as scoped

    # Incompatible indexed evidence never fails the user's save (edits always save, R1): the
    # publication's savepoint rolls back and the journal owner reconciles later. The wrapper never
    # replaces it with a stale snapshot or a global rebuild.
    calls = []

    def reject(connection, **scope):
        calls.append(scope)
        raise RuntimeError("Relation compatibility evidence changed")

    def forbidden(*args, **kwargs):
        pytest.fail("incompatible evidence must not trigger a full rebuild")

    monkeypatch.setattr(scoped, "publish_affected_relation_projection", reject)
    result = persistence._patch_structural_relation_projection(
        SimpleNamespace(transaction=contextlib.nullcontext), previous_entries={"track.flac": {"album_id": 41}},
        updated_entries={}, source_album_vacated=True,
    )
    assert result == {"relation_publication_deferred": True}
    assert len(calls) == 1
    assert calls[0]["album_ids"] == {41}


def test_unrebuilt_projection_with_changed_fingerprint_stays_stale_and_preserves_provenance(
    monkeypatch,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    relation_views = {
        "artists": ["Artist One", "Artist Two"],
        "artists_sidebar": ["Artist One"],
        "family_to_artists": {"artist-one": ["Artist One", "Artist Two"]},
        "folder_related": {"Artist One": ["Artist Two"]},
        "sidebar_families": [],
        "alias_to_canonical": {"Artist Two": "Artist One"},
        "canonical_to_aliases": {"Artist One": ["Artist Two"]},
    }
    connection = FakeConnection(
        snapshot_rows=[
            {
                "scan_cache": {
                    "library_root_identity": "root-identity",
                    "last_scan": 9.0,
                    "relations_last_built": 9.5,
                    "relation_views": relation_views,
                    "relation_projection": {
                        "status": "ready",
                        "builder_version": (
                            scan_cache_persistence.RELATION_PROJECTION_BUILDER_VERSION
                        ),
                        "source_fingerprint": "previous-fingerprint",
                        "built_from_fingerprint": "previous-fingerprint",
                    },
                }
            }
        ]
    )
    replacements = []
    monkeypatch.setattr(
        scan_cache_persistence,
        "replace_artist_family_projection_in_transaction",
        lambda *_args, **_kwargs: replacements.append("replace"),
    )
    monkeypatch.setattr(
        scan_cache_persistence,
        "relation_source_fingerprint",
        lambda _rows: "current-fingerprint",
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        build_albums=lambda _file_cache, _selected_artists: [],
    )

    adapter.save_snapshot(
        {},
        "root-identity",
        10.0,
        relation_views=relation_views,
        relations_last_built=12.5,
    )

    assert replacements == []
    snapshot_params = next(
        params
        for sql, params in connection.executed
        if "jsonb_build_object('scan_cache'" in sql
    )
    projection_metadata = snapshot_params["scan_cache"]["relation_projection"]
    assert projection_metadata["status"] == "stale"
    assert projection_metadata["source_fingerprint"] == "current-fingerprint"
    assert projection_metadata["built_from_fingerprint"] == "previous-fingerprint"


@pytest.mark.parametrize(
    "existing_projection_metadata",
    [
        None,
        {
            "status": "stale",
            "builder_version": "local-relation-builder-v3",
        },
        {
            "status": "ready",
            "builder_version": "local-relation-builder-v2",
        },
    ],
    ids=["missing-metadata", "stale-status", "outdated-builder"],
)
def test_equal_caller_views_do_not_replace_or_certify_unhealthy_existing_projection(
    monkeypatch,
    existing_projection_metadata,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    relation_views = {
        "artists": ["Artist One", "Artist Two"],
        "artists_sidebar": [],
        "family_to_artists": {"artist-one": ["Artist One", "Artist Two"]},
        "folder_related": {"Artist One": ["Artist Two"]},
        "sidebar_families": [],
        "alias_to_canonical": {"Artist Two": "Artist One"},
        "canonical_to_aliases": {"Artist One": ["Artist Two"]},
    }
    existing_scan_cache = {
        "library_root_identity": "root-identity",
        "last_scan": 9.0,
        "relations_last_built": 9.5,
        "relation_views": relation_views,
    }
    if existing_projection_metadata is not None:
        existing_scan_cache["relation_projection"] = existing_projection_metadata
    connection = FakeConnection(
        snapshot_rows=[{"scan_cache": existing_scan_cache}]
    )
    replacements = []
    monkeypatch.setattr(
        scan_cache_persistence,
        "replace_artist_family_projection_in_transaction",
        lambda *_args, **_kwargs: replacements.append("replace"),
    )
    monkeypatch.setattr(
        scan_cache_persistence,
        "relation_source_fingerprint",
        lambda _rows: "current-fingerprint",
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        build_albums=lambda _file_cache, _selected_artists: [],
    )

    adapter.save_snapshot(
        {},
        "root-identity",
        10.0,
        relation_views=relation_views,
        relations_last_built=12.5,
    )

    assert replacements == []
    snapshot_params = next(
        params
        for sql, params in connection.executed
        if "jsonb_build_object('scan_cache'" in sql
    )
    projection_metadata = snapshot_params["scan_cache"]["relation_projection"]
    assert projection_metadata["status"] == "stale"
    assert not (
        projection_metadata.get("status") == "ready"
        and projection_metadata.get("builder_version")
        == scan_cache_persistence.RELATION_PROJECTION_BUILDER_VERSION
    )
    assert projection_metadata["source_fingerprint"] == "current-fingerprint"
    assert projection_metadata.get("built_from_fingerprint") != "current-fingerprint"


def test_postgres_scan_cache_adapter_preserves_existing_relation_snapshot_when_omitted(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = FakeConnection(
        snapshot_rows=[
            {
                "scan_cache": {
                    "library_root_identity": "root-identity",
                    "last_scan": 1700000000.0,
                    "relations_last_built": 1700000001.0,
                    "relation_views": {"artists": ["Broadcast"]},
                }
            }
        ],
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )

    adapter.save_snapshot(
        {
            "C:/Music/Incoming/problem-file.mp3": {
                "path": "C:/Music/Incoming/problem-file.mp3",
                "mtime": 1710000005.0,
                "size": 999,
                "album": "Loose Tracks",
                "album_artist": "Unknown Artist",
                "title": "Problem File",
                "track_number": None,
                "disc_number": None,
                "disc_number_raw": None,
                "artist": "Unknown Artist",
                "duration_seconds": None,
                "cover_path": None,
                "local_cover_width": None,
                "local_cover_height": None,
                "remote_cover_url": None,
                "remote_cover_thumbnail_url": None,
                "remote_cover_source": None,
                "remote_cover_source_label": None,
                "remote_cover_album_url": None,
                "remote_cover_width": None,
                "remote_cover_height": None,
                "year": None,
                "edition": None,
                "album_rating": 0,
                "library_root_id": "incoming",
                "library_root_category": "hoard",
                "exception_type": "missing_tags",
            }
        },
        "root-identity",
        1710000010.0,
    )

    snapshot_params = [
        params for sql, params in connection.executed if "update library.libraries" in sql
    ][0]
    assert snapshot_params["scan_cache"]["last_scan"] == 1710000010.0
    assert snapshot_params["scan_cache"]["relations_last_built"] == 1700000001.0
    # 0312: the existing relations stay in their indexed rows; the snapshot carries no copy.
    assert "relation_views" not in snapshot_params["scan_cache"]
    assert snapshot_params["scan_cache"]["relation_projection"]["status"] == "stale"


def _complete_projection_for_certification(artist):
    return {
        "artists": [artist],
        "artists_sidebar": [{"artist": artist, "count": 1}],
        "family_to_artists": {},
        "folder_related": {artist: set()},
        "sidebar_families": [],
        "alias_to_canonical": {artist: artist},
        "canonical_to_aliases": {artist: [artist]},
    }


def test_postgres_snapshot_without_explicit_rebuild_cannot_certify_caller_legacy_views_as_current(
    monkeypatch,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = FakeConnection()
    legacy_views = _complete_projection_for_certification("Legacy Caller")
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        build_albums=lambda *_args: [],
    )

    adapter.save_snapshot(
        {},
        "root-identity",
        10.0,
        relation_views=legacy_views,
        relations_last_built=12.5,
    )

    snapshot = next(
        params["scan_cache"]
        for sql, params in connection.executed
        if "jsonb_build_object('scan_cache'" in sql
    )
    assert snapshot.get("relation_views", {}) == {}
    assert "Legacy Caller" not in repr(snapshot.get("relation_views", {}))
    metadata = snapshot.get("relation_projection") or {}
    assert metadata["status"] == "stale"
    assert metadata.get("builder_version") != (
        scan_cache_persistence.RELATION_PROJECTION_BUILDER_VERSION
    )


def test_explicit_postgres_rebuild_certifies_only_canonical_source_projection(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = FakeConnection()
    canonical = _complete_projection_for_certification("Canonical Source")
    connection.projection_database.source_rows = [{
        "album_id": 1, "owner_artist_id": 1, "owner_artist_name": "Canonical Source",
        "album_artist": "Canonical Source", "member_artist_id": 1,
        "member_artist_name": "Canonical Source", "featured_kind": "owner",
        "track_file_id": 1, "track_path": "C:/Music/Canonical Source/Album/01.flac",
    }]
    monkeypatch.setattr(
        scan_cache_persistence,
        "build_relation_views_from_postgres_rows",
        lambda _config, _rows: canonical,
    )
    monkeypatch.setattr(
        scan_cache_persistence,
        "relation_source_fingerprint",
        lambda _rows: "canonical-fingerprint",
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        build_albums=lambda *_args: [],
    )

    committed = adapter.save_snapshot(
        {},
        "root-identity",
        10.0,
        relation_views=_complete_projection_for_certification("Legacy Caller"),
        relations_last_built=12.5,
        rebuild_relation_projection=True,
    )

    snapshot = next(
        params["scan_cache"]
        for sql, params in connection.executed
        if "jsonb_build_object('scan_cache'" in sql
    )
    assert "relation_views" not in snapshot
    assert snapshot["relation_projection"]["status"] == "ready"
    assert snapshot["relation_projection"]["builder_version"] == (
        scan_cache_persistence.RELATION_PROJECTION_BUILDER_VERSION
    )
    assert committed["relation_views"]["artists"] == ["Canonical Source"]


def test_unrelated_write_preserves_healthy_current_projection_without_invoking_builder(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    canonical = _complete_projection_for_certification("Persisted Canonical")
    connection = FakeConnection(relation_ready=True, snapshot_rows=[{"scan_cache": {
        "library_root_identity": "root-identity",
        "relation_views": canonical,
        "relations_last_built": 8.0,
        "relation_projection": {
            "status": "ready",
            "builder_version": scan_cache_persistence.RELATION_PROJECTION_BUILDER_VERSION,
            "source_fingerprint": "same",
            "built_from_fingerprint": "same",
        },
    }}])
    monkeypatch.setattr(scan_cache_persistence, "relation_source_fingerprint", lambda _rows: "same")
    connection.projection_database.source_rows = [{
        "album_id": 1, "owner_artist_id": 1, "owner_artist_name": "Persisted Canonical",
        "album_artist": "Persisted Canonical", "member_artist_id": 1,
        "member_artist_name": "Persisted Canonical", "featured_kind": "owner",
        "track_file_id": 1, "track_path": "C:/Music/Persisted Canonical/Album/01.flac",
    }]
    monkeypatch.setattr(
        scan_cache_persistence,
        "build_relation_views_from_postgres_rows",
        lambda *_args: pytest.fail("unrelated write rebuilt a healthy projection"),
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        build_albums=lambda *_args: [],
    )

    adapter.save_snapshot(
        {},
        "root-identity",
        10.0,
        relation_views=_complete_projection_for_certification("Caller Legacy"),
    )

    snapshot = next(
        params["scan_cache"]
        for sql, params in connection.executed
        if "jsonb_build_object('scan_cache'" in sql
    )
    # 0312: the persisted relations stay in their indexed rows; the snapshot carries no copy.
    assert "relation_views" not in snapshot
    assert snapshot["relation_projection"]["status"] == "ready"
    assert snapshot["relation_projection"]["built_from_fingerprint"] == "same"


def test_changed_source_fingerprint_marks_preserved_projection_stale_without_rewriting_provenance(
    monkeypatch,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    canonical = _complete_projection_for_certification("Persisted Canonical")
    connection = FakeConnection(snapshot_rows=[{"scan_cache": {
        "library_root_identity": "root-identity",
        "relation_views": canonical,
        "relations_last_built": 8.0,
        "relation_projection": {
            "status": "ready",
            "builder_version": "local-relation-builder-v5",
            "source_fingerprint": "old",
            "built_from_fingerprint": "old",
        },
    }}])
    monkeypatch.setattr(scan_cache_persistence, "relation_source_fingerprint", lambda _rows: "new")
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        build_albums=lambda *_args: [],
    )

    adapter.save_snapshot({}, "root-identity", 10.0)

    metadata = next(
        params["scan_cache"]["relation_projection"]
        for sql, params in connection.executed
        if "jsonb_build_object('scan_cache'" in sql
    )
    assert metadata["status"] == "stale"
    assert metadata["builder_version"] == "local-relation-builder-v5"
    assert metadata["source_fingerprint"] == "new"
    assert metadata["built_from_fingerprint"] == "old"


def test_postgres_scan_cache_adapter_splits_featured_track_artists_into_featured_rows(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = FakeConnection()
    album = SimpleNamespace(
        key="artist one::album one",
        name="Album One",
        album_artist="Artist One",
        artists=["Artist One"],
        year=2024,
        cover_path=None,
        edition=None,
        root_provenance={"root": "main"},
        tracks=[
            SimpleNamespace(
                path="C:/Music/Artist One/Album One/01 Song One.flac",
                title="Song One",
                artist="Artist One feat. Guest One",
                album="Album One",
                album_artist="Artist One",
                disc_number=1,
                track_number=1,
                duration_seconds=215,
                root_provenance={"root": "main"},
            )
        ],
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        build_albums=lambda _file_cache, _selected_artists: [album],
    )

    adapter.save_snapshot(
        {
            "C:/Music/Artist One/Album One/01 Song One.flac": {
                "path": "C:/Music/Artist One/Album One/01 Song One.flac",
                "mtime": 1710000000.0,
                "size": 12345,
                "album": "Album One",
                "album_artist": "Artist One",
                "title": "Song One",
                "track_number": 1,
                "disc_number": 1,
                "disc_number_raw": "1",
                "artist": "Artist One feat. Guest One",
                "duration_seconds": 215,
                "cover_path": None,
                "year": 2024,
                "edition": None,
                "album_rating": 0,
                "library_root_id": "main",
                "library_root_category": "albums",
                "exception_type": None,
            }
        },
        "root-identity",
        1710000010.0,
    )

    album_params = [
        params for sql, params in connection.executed if "insert into library.local_albums" in sql
    ][0]
    assert album_params["metadata"]["featured_artists"] == ["Guest One"]

    featured_rows = [
        params
        for sql, params in connection.executed
        if params is not None
        and "insert into library.local_album_featured_artists" in sql
    ]
    assert {
        (row["artist_key"], row["featured_kind"])
        for row in featured_rows
    } == {
        ("artist one", "owner"),
        ("guest one", "featured_track_artist"),
    }


@pytest.mark.parametrize("physical_cover", [None, "C:/Music/Broadcast/Tender Buttons/folder.jpg"])
def test_postgres_scan_cache_adapter_loads_snapshot_without_file_cache_json(monkeypatch, physical_cover):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    file_entry = {
        "path": "C:/Music/Broadcast/Tender Buttons/01 I Found The F.mp3",
        "mtime": 1710000000.0,
        "size": 12345,
        "album": "Tender Buttons",
        "album_artist": "Broadcast",
        "title": "I Found The F",
        "track_number": 1,
        "disc_number": 1,
        "disc_number_raw": "1",
        "artist": "Broadcast",
        "duration_seconds": 178,
        "cover_path": physical_cover,
        "local_cover_width": None,
        "local_cover_height": None,
        "remote_cover_url": None,
        "remote_cover_thumbnail_url": None,
        "remote_cover_source": None,
        "remote_cover_source_label": None,
        "remote_cover_album_url": None,
        "remote_cover_width": None,
        "remote_cover_height": None,
        "year": 2005,
        "edition": "",
        "album_rating": 0,
        "library_root_id": "main",
        "library_root_category": "main_library",
        "exception_type": None,
    }
    connection = FakeConnection(
        snapshot_rows=[
            {
                "scan_cache": {
                    "library_root_identity": "root-identity",
                    "last_scan": 1710000010.0,
                    "relations_last_built": 1710000011.0,
                    "relation_views": {"artists": ["Broadcast"]},
                }
            }
        ],
        file_rows=[
            {
                "private_path": file_entry["path"],
                "file_entry": file_entry,
                "cover_path": "C:/Artwork/selected.jpg",
                "cover_selection_origin": "user",
            }
        ],
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )

    file_cache, last_scan, relation_views, relations_last_built, error = adapter.load_snapshot(
        "root-identity",
    )

    assert error is None
    assert last_scan == 1710000010.0
    assert relations_last_built == 1710000011.0
    assert relation_views["artists"] == ["Broadcast"]
    assert list(file_cache) == [file_entry["path"]]
    assert file_cache[file_entry["path"]]["album"] == "Tender Buttons"
    assert file_cache[file_entry["path"]]["size"] == 12345
    assert "selected_cover_path" not in file_cache[file_entry["path"]]
    assert file_cache[file_entry["path"]]["cover_path"] == physical_cover
    load_file_entries = [
        params for sql, params in connection.executed if "metadata #>> '{scan_cache,source}' = %(source)s" in sql
    ]
    # One keyed page holds the whole (small) cache; the repeatable-read and index-walk settings come first.
    assert load_file_entries == [{"source": "runtime_scan_cache", "after": "", "limit": 5000}]
    assert [sql for sql, _params in connection.executed if sql.startswith("set ")] == [
        "set transaction isolation level repeatable read, read only",
        "set local enable_seqscan = off", "set local enable_sort = off"]
    assert len(connection.executed) == 6


@pytest.mark.parametrize("physical_compilation", ["absent", None, True, False])
def test_postgres_scan_cache_hydration_overlays_authoritative_album_compilation_state(
    monkeypatch, physical_compilation,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    track_path = (
        "C:/Music/Control Family/Non-Compilation Cross-Credits/Disc 1/01.mp3"
    )
    file_entry = {
        "path": track_path,
        "mtime": 1710000000.0,
        "size": 12345,
        "album": "Non-Compilation Cross-Credits",
        "album_artist": "Control Signal Lead",
        "title": "Control Signal 1",
        "track_number": 1,
        "disc_number": 1,
        "disc_number_raw": "1",
        "artist": "Control Signal Partner",
        "duration_seconds": 178,
        "cover_path": None,
        "year": 2026,
        "edition": "",
        "album_rating": None,
        "library_root_id": "main",
        "library_root_category": "main_library",
        "exception_type": None,
    }
    from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION, file_metadata_schema_is_current
    file_entry.update(
        metadata_schema_version=FILE_METADATA_SCHEMA_VERSION, release_date=None, embedded_cue=None,
        codec=None, bitrate=None, sample_rate=None, bit_depth=None,
    )
    if physical_compilation != "absent":
        file_entry["compilation_tag"] = physical_compilation
    file_entry = scan_cache_persistence.serialize_file_entry(file_entry)
    connection = FakeConnection(
        snapshot_rows=[
            {
                "scan_cache": {
                    "library_root_identity": "root-identity",
                    "last_scan": 1710000010.0,
                    "relation_views": {},
                }
            }
        ],
        file_rows=[
            {
                "private_path": track_path,
                "file_entry": file_entry,
                "album_is_compilation": False,
            }
        ],
    )
    adapter = PostgresScanCacheAdapter(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": (
                "postgresql://album_haven_app@localhost/app"
            )
        },
        connect=lambda _database_url: connection,
    )

    file_cache, _last_scan, _relation_views, _last_built, error = (
        adapter.load_snapshot("root-identity")
    )

    assert error is None
    assert file_cache[track_path]["is_compilation"] is False
    assert ("compilation_tag" in file_cache[track_path]) is (physical_compilation != "absent")
    if physical_compilation != "absent":
        assert file_cache[track_path]["compilation_tag"] is physical_compilation
    assert file_metadata_schema_is_current(file_cache[track_path]) is (physical_compilation != "absent")
    load_sql = next(
        sql
        for sql, _params in connection.executed
        if "local_track_files.metadata #> '{scan_cache,file_entry}'" in sql
    )
    assert "library.local_albums.metadata ? 'is_compilation'" in load_sql
    assert "as album_is_compilation" in load_sql


def test_postgres_scan_cache_metadata_schema_version_survives_inventory_hydration(monkeypatch):
    from config import PERSISTENCE_BACKEND_POSTGRES
    from music_app.services import library_hydration, scan_cache_persistence
    from music_app.services.library_hydration import hydrate_library_state_from_disk
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    track_path = "C:/Music/Artist/Album/01 Song.mp3"
    file_entry = {
        "path": track_path,
        "mtime": 1710000000.0,
        "size": 12345,
        "album": "Album",
        "album_artist": "Artist",
        "title": "Song",
        "track_number": 1,
        "disc_number": 1,
        "disc_number_raw": "1",
        "artist": "Artist",
        "duration_seconds": 178,
        "cover_path": None,
        "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
        "release_date": None,
        "compilation_tag": None,
        "embedded_cue": None,
        "codec": None,
        "bitrate": None,
        "sample_rate": None,
        "bit_depth": None,
    }
    album = SimpleNamespace(
        key="artist::album",
        name="Album",
        album_artist="Artist",
        artists=["Artist"],
        year=2026,
        cover_path=None,
        edition=None,
        root_provenance=None,
        album_rating=None,
        tracks=[
            SimpleNamespace(
                path=track_path,
                title="Song",
                artist="Artist",
                album="Album",
                album_artist="Artist",
                disc_number=1,
                track_number=1,
                duration_seconds=178,
                root_provenance=None,
            )
        ],
    )
    *_inventory_rows, track_file_rows = scan_cache_persistence._inventory_rows_from_albums(
        {track_path: file_entry},
        [album],
    )
    persisted_file_entry = track_file_rows[0]["metadata"]["scan_cache"]["file_entry"]
    connection = FakeConnection(
        snapshot_rows=[
            {
                "scan_cache": {
                    "library_root_identity": "root-identity",
                    "last_scan": 1710000010.0,
                }
            }
        ],
        file_rows=[
            {
                "private_path": track_path,
                "file_entry": persisted_file_entry,
            }
        ],
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )
    monkeypatch.setattr(
        library_hydration,
        "library_root_cache_identity",
        lambda _config: "root-identity",
    )
    monkeypatch.setattr(
        library_hydration,
        "select_scan_cache_adapter",
        lambda _config: adapter,
    )
    monkeypatch.setattr(
        library_hydration,
        "select_runtime_persistence_adapter",
        lambda _seam_id, _config: SimpleNamespace(
            effective_backend=PERSISTENCE_BACKEND_POSTGRES
        ),
    )
    monkeypatch.setattr(
        library_hydration,
        "load_separate_release_keys",
        lambda _config: set(),
    )
    library_state = {"albums": []}

    hydrated = hydrate_library_state_from_disk(
        library_state,
        {
            "IMAGE_EXTENSIONS": {".jpg"},
        },
        ensure_relations=False,
        validate_cache=False,
    )

    assert hydrated is True
    assert (
        library_state["file_cache"][track_path]["metadata_schema_version"]
        == FILE_METADATA_SCHEMA_VERSION
    )
    assert library_state["scan_metadata_repair_required"] is False


def test_postgres_scan_cache_load_uses_authoritative_private_path():
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    stale_path = "C:/FixtureTemplate/Artist/Album/01.mp3"
    current_path = "C:/FixtureWork/Artist/Album/01.mp3"
    connection = FakeConnection(
        snapshot_rows=[
            {
                "scan_cache": {
                    "library_root_identity": "root-identity",
                    "last_scan": 5.0,
                }
            }
        ],
        file_rows=[
            {
                "private_path": current_path,
                "file_entry": {
                    "path": stale_path,
                    "album": "Album",
                    "album_artist": "Artist",
                    "artist": "Artist",
                    "title": "Track",
                },
            }
        ],
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )

    file_cache, *_metadata = adapter.load_snapshot_strict(
        "root-identity",
    )

    assert set(file_cache) == {current_path}
    assert file_cache[current_path]["path"] == current_path


def test_full_rescan_reads_its_cache_in_keyed_pages_and_steps_aside_after_each(monkeypatch):
    from music_app.services import foreground_requests, scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    paths = [f"C:/Library/Artist/Album/{index:02d}.mp3" for index in range(5)]
    left_out = paths[1]  # a page's last file
    rows = [{"private_path": path, "file_entry": {
        "path": path, "album": "Album", "album_artist": "Artist", "artist": "Artist", "title": path,
    }} for path in paths]
    connection = FakeConnection(
        snapshot_rows=[{"scan_cache": {"library_root_identity": "root-identity", "last_scan": 5.0}}],
        file_rows=rows,
    )
    pages = []
    real_execute = connection.execute

    def execute(sql, params=None):
        if "private_path > %(after)s" in sql:
            # The database's keyed page: at most `limit` files after the last one met, in path order; one the
            # read leaves out is met and has no columns.
            page = [row for row in rows if row["private_path"] > params["after"]][:params["limit"]]
            pages.append((params["after"], [row["private_path"] for row in page]))
            return FakeCursor([{**({**row, "file_entry": None, "private_path": None}
                                   if row["private_path"] == left_out else row), "walked_path": row["private_path"]}
                               for row in page])
        return real_execute(sql, params)

    connection.execute = execute
    pauses = []
    monkeypatch.setattr(scan_cache_persistence, "_SNAPSHOT_PAGE_ROWS", 2)
    monkeypatch.setattr(foreground_requests, "step_aside", lambda _wait: pauses.append(len(pages)) or 0.0)
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )

    file_cache, *_metadata = adapter.load_snapshot_strict("root-identity")

    assert list(file_cache) == [path for path in paths if path != left_out], "every entry once, in path order"
    assert pages == [("", paths[0:2]), (paths[1], paths[2:4]), (paths[3], paths[4:5])]
    assert pauses == [1, 2, 3], "a short page is one step"


def test_postgres_scan_cache_adapter_ignores_mismatched_root_identity(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = FakeConnection(
        snapshot_rows=[{"scan_cache": {"library_root_identity": "other-root", "last_scan": 5.0}}],
        file_rows=[{"private_path": "should-not-load.mp3", "file_entry": {"path": "should-not-load.mp3"}}],
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )

    assert adapter.load_snapshot("root-identity") == ({}, 0.0, {}, 0.0, None)
    # The transaction setting, the bootstrap check and the snapshot row: no file entry is read.
    assert len(connection.executed) == 3


def test_postgres_scan_cache_adapter_strict_load_propagates_original_database_error():
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    database_error = RuntimeError("database connection failed")
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: (_ for _ in ()).throw(database_error),
    )

    with pytest.raises(RuntimeError) as raised:
        adapter.load_snapshot_strict("root-identity")

    assert raised.value is database_error


def test_postgres_scan_cache_adapter_default_load_preserves_compatibility_error_snapshot():
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    database_error = RuntimeError("database connection failed")
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: (_ for _ in ()).throw(database_error),
    )

    assert adapter.load_snapshot("root-identity") == (
        {},
        0.0,
        {},
        0.0,
        "Could not read Postgres scan cache: database connection failed",
    )


def test_postgres_scan_cache_adapter_raises_when_bootstrap_context_is_missing(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = FakeConnection(bootstrap_ready=False)
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )

    with pytest.raises(RuntimeError, match="bootstrap local owner/library context"):
        adapter.save_snapshot({}, "root-identity", 5.0)


def test_select_scan_cache_adapter_rejects_file_runtime_selection(monkeypatch):
    from music_app.services import scan_cache_persistence

    monkeypatch.setattr(
        scan_cache_persistence,
        "is_scan_cache_postgres_available",
        lambda config: False,
    )

    with pytest.raises(ValueError, match="file is not supported for runtime persistence"):
        scan_cache_persistence.select_scan_cache_adapter({"PERSISTENCE_BACKENDS": {"scan_cache": "file"}})


def test_select_scan_cache_adapter_rejects_non_postgres_effective_selection(monkeypatch):
    from types import SimpleNamespace

    from music_app.services import scan_cache_persistence

    monkeypatch.setattr(
        scan_cache_persistence,
        "select_runtime_persistence_adapter",
        lambda seam_id, config: SimpleNamespace(
            requested_backend="postgres",
            effective_backend="file",
        ),
    )

    with pytest.raises(RuntimeError, match="scan_cache runtime persistence selected file"):
        scan_cache_persistence.select_scan_cache_adapter(
            {"PERSISTENCE_BACKENDS": {"scan_cache": "postgres"}}
        )


def test_scan_cache_module_does_not_export_removed_file_runtime_adapters():
    from music_app.services import scan_cache_persistence

    assert not hasattr(scan_cache_persistence, "FileScanCacheAdapter")
    assert not hasattr(
        scan_cache_persistence,
        "select_scan_cache_adapter_with_legacy_fallback",
    )
    assert "backend = \"file\"" not in Path(
        "music_app/services/scan_cache_persistence.py"
    ).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("raw_rating", "expected_rating", "expected_source"),
    [
        (8, 8, "file_tag"),
        (0, None, None),
        (11, None, None),
        ("not-a-rating", None, None),
        (True, None, None),
        (False, None, None),
        (None, None, None),
    ],
)
def test_local_album_inventory_always_replaces_tag_rating_metadata(
    monkeypatch,
    raw_rating,
    expected_rating,
    expected_source,
):
    from music_app.services import scan_cache_persistence

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    album = SimpleNamespace(
        key="broadcast::tender buttons",
        name="Tender Buttons",
        album_artist="Broadcast",
        artists=["Broadcast"],
        year=2005,
        cover_path=None,
        edition=None,
        root_provenance={"root_id": "main"},
        album_rating=raw_rating,
        tracks=[],
    )

    _artists, album_rows, _featured, _tracks, _files = (
        scan_cache_persistence._inventory_rows_from_albums({}, [album])
    )

    assert album_rows[0]["metadata"]["tag_album_rating"] == expected_rating
    assert album_rows[0]["metadata"]["tag_album_rating_source"] == expected_source


@pytest.mark.parametrize("file_ratings, expected", [
    ((0,), None),
    (("0",), None),
    ((0, 7), 7),
    ((8,), 8),
])
def test_a_file_album_rating_of_zero_is_not_rated(file_ratings, expected):
    # Taggers (foobar2000 among them) write 0 for "not rated".
    from music_app.services import scan_cache_persistence

    tracks = [SimpleNamespace(path=f"C:/Music/Machine Head/0{index}.flac") for index in range(len(file_ratings))]
    entries = {track.path: {"album_rating": rating} for track, rating in zip(tracks, file_ratings)}
    album = SimpleNamespace(album_rating=0, tracks=tracks)

    assert scan_cache_persistence._raw_tag_album_rating_from_file_entries(album, entries) == expected


def test_local_album_inventory_persists_cover_ownership_and_remote_provenance(monkeypatch):
    from music_app.services import scan_cache_persistence

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    album = SimpleNamespace(
        key="mastodon::crack the skye fixture 09",
        name="Crack The Skye Fixture 09",
        album_artist="Mastodon",
        artists=["Mastodon"],
        year=2009,
        cover_path="C:/Music/Mastodon/Crack The Skye Fixture 09/cover.jpg",
        cover_revision="sha256:fixture-user-cover",
        cover_selection_origin="user",
        local_cover_width=640,
        local_cover_height=640,
        remote_cover_url="https://covers.example/full.jpg",
        remote_cover_thumbnail_url="https://covers.example/thumb.jpg",
        remote_cover_source="fixture-existing",
        remote_cover_source_label="Fixture Existing Cover",
        remote_cover_album_url="https://covers.example/album",
        remote_cover_width=640,
        remote_cover_height=640,
        edition="Fixture Edition",
        root_provenance={"root_id": "main"},
        album_rating=None,
        tracks=[],
    )

    _artists, album_rows, _featured, _tracks, _files = (
        scan_cache_persistence._inventory_rows_from_albums({}, [album])
    )

    metadata = album_rows[0]["metadata"]
    assert metadata["cover_selection_origin"] == "user"
    assert metadata["local_cover_width"] == 640
    assert metadata["local_cover_height"] == 640
    assert metadata["remote_cover_url"] == "https://covers.example/full.jpg"
    assert metadata["remote_cover_thumbnail_url"] == "https://covers.example/thumb.jpg"
    assert metadata["remote_cover_source"] == "fixture-existing"
    assert metadata["remote_cover_source_label"] == "Fixture Existing Cover"
    assert metadata["remote_cover_album_url"] == "https://covers.example/album"
    assert metadata["remote_cover_width"] == 640
    assert metadata["remote_cover_height"] == 640


def test_local_album_inventory_does_not_publish_null_cover_authority(monkeypatch):
    from music_app.services import scan_cache_persistence

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    album = SimpleNamespace(
        key="mastodon::leviathan",
        name="Leviathan",
        album_artist="Mastodon",
        artists=["Mastodon"],
        year=2004,
        cover_path=None,
        cover_revision=None,
        edition=None,
        root_provenance={"root_id": "main"},
        album_rating=None,
        tracks=[],
    )

    _artists, album_rows, _featured, _tracks, _files = (
        scan_cache_persistence._inventory_rows_from_albums({}, [album])
    )

    metadata = album_rows[0]["metadata"]
    assert "cover_selection_origin" not in metadata
    assert "remote_cover_url" not in metadata


def test_scan_projection_keeps_unrelated_release_identity_from_rejected_mixed_folder(
    monkeypatch,
):
    from music_app.services import scan_cache_persistence

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    artist = "Fixture Artist"
    real_paths = [
        "C:/Music/Fixture Artist/Real Album/01.mp3",
        "C:/Music/Fixture Artist/Real Album/02.mp3",
    ]
    copied_path = "C:/Music/Fixture Artist/Random songs/copied-song.mp3"
    unrelated_path = "C:/Music/Fixture Artist/Random songs/unrelated.mp3"

    def entry(path, album, title, track_number):
        return {
            "path": path,
            "album": album,
            "album_artist": artist,
            "artist": artist,
            "title": title,
            "year": 2026,
            "track_number": track_number,
            "disc_number": 1,
            "duration_seconds": 180,
            "mtime": 1.0,
            "size": 123,
            "library_root_id": "main",
            "cover_path": "C:/Music/Fixture Artist/Random songs/cover.png",
            "cover_selection_origin": "user",
        }

    file_cache = {
        real_paths[0]: entry(real_paths[0], "Real Album", "Song One", 1),
        real_paths[1]: entry(real_paths[1], "Real Album", "Song Two", 2),
        copied_path: entry(copied_path, "Real Album", "Song One", 1),
        unrelated_path: entry(
            unrelated_path,
            "Unrelated Album",
            "Unrelated song",
            8,
        ),
    }
    album = SimpleNamespace(
        key="fixture artist::real album",
        name="Real Album",
        album_artist=artist,
        artists=[artist],
        year=2026,
        cover_path="C:/Music/Fixture Artist/Real Album/cover.png",
        cover_revision="repaired",
        cover_selection_origin="automatic",
        cover_selection_provenance=None,
        cover_selection_repair_previous={
            "cover_path": "C:/Music/Fixture Artist/Random songs/cover.png",
            "cover_selection_origin": "user",
            "cover_revision": "inherited",
        },
        edition=None,
        root_provenance={"root_id": "main"},
        album_rating=None,
        tracks=[
            SimpleNamespace(
                path=path,
                title=title,
                artist=artist,
                album="Real Album",
                album_artist=artist,
                year=2026,
                disc_number=1,
                track_number=index,
                duration_seconds=180,
                edition=None,
                root_provenance={"root_id": "main"},
            )
            for index, (path, title) in enumerate(
                zip(real_paths, ("Song One", "Song Two")),
                start=1,
            )
        ],
    )

    _artists, album_rows, _featured, track_rows, _files = (
        scan_cache_persistence._inventory_rows_from_albums(file_cache, [album])
    )

    unrelated = next(
        row for row in album_rows
        if row["album_key"] == "fixture artist::unrelated album"
    )
    assert unrelated["title"] == "Unrelated Album"
    assert unrelated["cover_path"] is None
    assert "cover_path" not in unrelated["metadata"]
    assert "cover_selection_origin" not in unrelated["metadata"]
    assert "Random songs" not in repr(unrelated)
    assert [row["album_key"] for row in album_rows].count(
        "fixture artist::real album"
    ) == 1
    assert next(row for row in track_rows if row["track_key"] == copied_path)[
        "album_key"
    ] == "fixture artist::real album"
    assert next(row for row in track_rows if row["track_key"] == unrelated_path)[
        "album_key"
    ] == unrelated["album_key"]


@pytest.mark.parametrize(
    ("raw_rating", "expected_candidates"),
    [
        (1, [{"album_key": "broadcast::tender buttons", "tag_album_rating": 1}]),
        (10, [{"album_key": "broadcast::tender buttons", "tag_album_rating": 10}]),
        (0, []),
        (11, []),
        (True, []),
        (False, []),
    ],
)
def test_tag_album_rating_candidates_accept_only_integer_one_through_ten(
    raw_rating,
    expected_candidates,
):
    from music_app.services import scan_cache_persistence

    album = SimpleNamespace(
        key="broadcast::tender buttons",
        album_rating=raw_rating,
    )

    assert scan_cache_persistence._tag_album_rating_candidates([album]) == (
        expected_candidates
    )


def test_postgres_scan_publication_persists_album_compilation_state(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = FakeConnection()
    albums = [
        SimpleNamespace(
            key=f"fixture::{title.casefold()}",
            name=title,
            album_artist=artist,
            artists=[artist],
            is_compilation=is_compilation,
            year=2026,
            cover_path=None,
            edition=None,
            root_provenance={"root_id": "main"},
            album_rating=None,
            tracks=[],
        )
        for title, artist, is_compilation in [
            ("Compilation Contract", "Compilation Artist", True),
            ("Ordinary Contract", "Ordinary Artist", False),
        ]
    ]
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        build_albums=lambda _file_cache, _selected_artists: albums,
    )

    adapter.save_snapshot(
        {},
        "root-identity",
        1710000010.0,
    )

    persisted_album_metadata = {
        params["title"]: params["metadata"]
        for sql, params in connection.executed
        if "insert into library.local_albums" in sql
    }
    assert persisted_album_metadata["Compilation Contract"]["is_compilation"] is True
    assert persisted_album_metadata["Ordinary Contract"]["is_compilation"] is False


def test_local_album_inventory_retains_cover_revision_after_track_metadata_rewrite(
    monkeypatch,
):
    from music_app.services import scan_cache_persistence

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    track_path = "C:/Music/Artist One/Album One/01 - Track One.mp3"
    album = SimpleNamespace(
        key="artist one::album one",
        name="Album One",
        album_artist="Artist One",
        artists=["Artist One"],
        year=2026,
        cover_path="C:/Music/Artist One/Album One/cover.jpg",
        cover_revision="exact-cover-sha256",
        edition="Fixture Edition",
        root_provenance={"root_id": "main"},
        album_rating=None,
        tracks=[
            SimpleNamespace(
                path=track_path,
                title="Track One",
                artist="Guest Artist",
                album="Album One",
                album_artist="Artist One",
                disc_number=1,
                track_number=1,
                duration_seconds=180,
                root_provenance={"root_id": "main"},
            )
        ],
    )
    file_cache = {
        track_path: {
            "path": track_path,
            "size": 123,
            "mtime": 456.0,
            "album": "Album One",
            "album_artist": "Artist One",
            "title": "Track One",
            "track_number": 1,
            "disc_number": 1,
            "artist": "Guest Artist",
            "duration_seconds": 180,
        }
    }

    _artists, album_rows, _featured, _tracks, _files = (
        scan_cache_persistence._inventory_rows_from_albums(file_cache, [album])
    )

    assert album_rows[0]["metadata"]["featured_artists"] == ["Guest Artist"]
    assert album_rows[0]["metadata"]["cover_revision"] == "exact-cover-sha256"


@pytest.mark.parametrize(
    ("album_type", "expected_kind"),
    [(None, "owner"), ("Split", "owner")],
)
def test_local_album_inventory_publishes_proven_shared_members_instead_of_various_artists(
    album_type,
    expected_kind,
    monkeypatch,
):
    from music_app.services import scan_cache_persistence
    from music_app.services.library import build_albums_from_file_cache

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)

    album_name = "Watcher Joint Credit Release"
    members = ("Jordsjø", "Breidablik")
    file_cache = {
        f"C:/Music/Shared/{album_name}/{track_number:02}.mp3": {
            "path": f"C:/Music/Shared/{album_name}/{track_number:02}.mp3",
            "title": f"Track {track_number}",
            "artist": member,
            "album_artist": "Various Artists",
            "album": album_name,
            "year": 2013,
            "track_number": track_number,
            "disc_number": 1,
            "disc_number_raw": "1",
            "duration_seconds": 180,
            "mtime": 1.0,
            "size": 123,
            "album_type": album_type,
        }
        for track_number, member in enumerate(members, start=1)
    }

    albums = build_albums_from_file_cache(file_cache)
    artist_rows, album_rows, featured_rows, *_ = (
        scan_cache_persistence._inventory_rows_from_albums(file_cache, albums)
    )

    assert album_rows[0]["artist_key"] is None
    assert album_rows[0]["metadata"]["is_split_album"] is True
    assert {row["name"] for row in artist_rows} == set(members)
    assert {
        (row["artist_key"], row["featured_kind"])
        for row in featured_rows
        if row["featured_kind"] == expected_kind
    } == {(member.casefold(), expected_kind) for member in members}


def test_local_album_inventory_publishes_joint_credit_members_as_owners(monkeypatch):
    from types import SimpleNamespace

    from music_app.services import scan_cache_persistence

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)

    album = SimpleNamespace(
        key="brian eno & david byrne::my life in the bush of ghosts",
        name="My Life in the Bush of Ghosts",
        album_artist="Brian Eno & David Byrne",
        artists=["Brian Eno", "David Byrne"],
        tracks=[],
        year=1981,
        cover_path=None,
        edition=None,
        release_type="Album",
        root_provenance=None,
        is_compilation=False,
    )

    _artists, albums, featured_rows, *_ = (
        scan_cache_persistence._inventory_rows_from_albums({}, [album])
    )

    assert albums[0]["metadata"]["is_split_album"] is False
    assert {
        (row["artist_key"], row["featured_kind"])
        for row in featured_rows
    } == {("brian eno", "owner"), ("david byrne", "owner")}


def test_postgres_scan_cache_snapshot_seeds_missing_ratings_on_every_publication(monkeypatch):
    # Owner decision 2026-11-08: a relation-only republication that re-keys
    # albums must import their tag ratings like a scan does.
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = FakeConnection()
    seed_calls = []
    for method in (
        "seed_missing_album_ratings_in_transaction",
        "seed_missing_album_disc_ratings_in_transaction",
    ):
        monkeypatch.setattr(
            scan_cache_persistence.PostgresAlbumRatingsService,
            method,
            lambda _self, active_connection, candidates, *, source, method=method: seed_calls.append(
                (method, active_connection is connection, connection.commit_calls, list(candidates), source)
            ),
        )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        build_albums=lambda _file_cache, _selected_artists: [
            SimpleNamespace(
                key="big big train::the underfall yard::year::2021",
                name="The Underfall Yard",
                album_artist="Big Big Train",
                artists=["Big Big Train"],
                year=2021,
                cover_path=None,
                edition=None,
                root_provenance=None,
                album_rating=8,
                tracks=[],
            )
        ],
    )

    adapter.save_snapshot({}, "root-identity", 5.0)

    assert seed_calls == [
        (
            "seed_missing_album_ratings_in_transaction",
            True,
            0,
            [{"album_key": "big big train::the underfall yard::year::2021", "tag_album_rating": 8}],
            "file_tag_scan",
        ),
        ("seed_missing_album_disc_ratings_in_transaction", True, 0, [], "file_tag_scan"),
    ]


def test_postgres_scan_cache_snapshot_seeds_after_inventory_and_snapshot_writes(monkeypatch, caplog):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = FakeConnection()
    events = []
    original_execute = connection.execute

    def execute(sql, params=None):
        if "insert into library.local_albums" in sql:
            events.append("album_inventory")
        if "jsonb_build_object('scan_cache'" in sql:
            events.append("scan_snapshot")
        return original_execute(sql, params)

    connection.execute = execute

    def seed_missing(active_connection, candidates, *, source):
        assert active_connection is connection
        events.append("rating_seed")
        assert candidates == [
            {"album_key": "broadcast::tender buttons", "tag_album_rating": 8}
        ]
        assert source == "file_tag_scan"

    def guard(commit_action):
        events.append("commit_guard_enter")
        commit_action()
        assert connection.commit_calls == 1
        events.append("commit_guard_exit")

    monkeypatch.setattr(
        scan_cache_persistence.PostgresAlbumRatingsService,
        "seed_missing_album_ratings_in_transaction",
        lambda _self, *args, **kwargs: seed_missing(*args, **kwargs),
    )

    def seed_missing_discs(active_connection, candidates, *, source):
        assert active_connection is connection
        assert connection.commit_calls == 0
        events.append("disc_rating_seed")
        assert candidates == []
        assert source == "file_tag_scan"

    monkeypatch.setattr(
        scan_cache_persistence.PostgresAlbumRatingsService,
        "seed_missing_album_disc_ratings_in_transaction",
        lambda _self, *args, **kwargs: seed_missing_discs(*args, **kwargs),
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        build_albums=lambda _file_cache, _selected_artists: [
            SimpleNamespace(
                key="broadcast::tender buttons",
                name="Tender Buttons",
                album_artist="Broadcast",
                artists=["Broadcast"],
                year=2005,
                cover_path=None,
                edition=None,
                root_provenance=None,
                album_rating=8,
                tracks=[],
            )
        ],
    )

    with caplog.at_level("INFO", logger=scan_cache_persistence.__name__):
        adapter.save_snapshot(
            {},
            "root-identity",
            5.0,
            publication_commit_guard=guard,
        )

    # One line of counts and times when it ends; this one publishes no relations.
    line, = [record.getMessage() for record in caplog.records if "Library publication files=" in record.getMessage()]
    assert re.fullmatch(
        r"Library publication files=0 albums=1 lock_wait_ms=\d+ lock_held_ms=\d+ "
        r"facts_ms=0 entries_ms=0 search_tables_ms=0 gallery_ms=0", line), line
    assert events == [
        "album_inventory",
        "scan_snapshot",
        "rating_seed",
        "disc_rating_seed",
        "commit_guard_enter",
        "commit_guard_exit",
    ]


def test_postgres_scan_cache_rating_seed_failure_rolls_back_and_propagates(monkeypatch):
    from music_app.services import scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    connection = FakeConnection()
    seed_error = RuntimeError("rating seed failed")

    def fail_seed(*_args, **_kwargs):
        raise seed_error

    monkeypatch.setattr(
        scan_cache_persistence.PostgresAlbumRatingsService,
        "seed_missing_album_ratings_in_transaction",
        lambda _self, *args, **kwargs: fail_seed(*args, **kwargs),
    )
    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        build_albums=lambda _file_cache, _selected_artists: [],
    )

    with pytest.raises(RuntimeError) as raised:
        adapter.save_snapshot(
            {},
            "root-identity",
            5.0,
        )

    assert raised.value is seed_error
    assert connection.exit_exc_type is RuntimeError
    assert connection.commit_calls == 0
    assert any("jsonb_build_object('scan_cache'" in sql for sql, _params in connection.executed)


@pytest.mark.parametrize("stored_root,expected", [("fixture-root", 1609459200.0), ("other-root", 0.0)])
def test_load_last_scan_reads_only_root_bound_timestamp_metadata(stored_root, expected):
    from contextlib import nullcontext
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    statements = []

    def execute(sql, parameters=None):
        statements.append(sql)
        return FakeCursor([{"library_root_identity": stored_root, "last_scan": 1609459200}])

    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://test/isolated"},
        connect=lambda _url: nullcontext(SimpleNamespace(execute=execute)),
    )
    assert adapter.load_last_scan("fixture-root") == expected
    assert len(statements) == 1
    assert "'last_scan'" in statements[0]
    assert "'library_root_identity'" in statements[0]
    assert "as scan_cache" not in statements[0].lower()
    assert "file_entries" not in statements[0].lower()


def test_targeted_preferred_paths_detects_external_retag_from_uniform_album():
    from music_app.services.scan_cache_persistence import _targeted_preferred_paths

    paths = ["C:/Music/Owner/Album/01.flac", "C:/Music/Owner/Album/02.flac"]
    context = {
        path: {"path": path, "album_artist": "Owner", "album": "Album", "year": 2000}
        for path in paths
    }
    incoming = {paths[1]: {**context[paths[1]], "year": 2001}}
    memberships = [
        {"private_path": path, "album_key": "owner::album"}
        for path in paths
    ]

    assert _targeted_preferred_paths(
        incoming_entries=incoming,
        context_entries=context,
        existing_memberships=memberships,
    ) == {paths[1]}


def test_targeted_preferred_paths_ignores_refresh_of_heterogeneous_year_group():
    from music_app.services.scan_cache_persistence import _targeted_preferred_paths

    paths = ["C:/Music/Owner/Album/01.flac", "C:/Music/Owner/Album/02.flac"]
    context = {
        paths[0]: {"path": paths[0], "album_artist": "Owner", "album": "Album", "year": 2000},
        paths[1]: {"path": paths[1], "album_artist": "Owner", "album": "Album", "year": 2001},
    }
    incoming = {paths[1]: {**context[paths[1]], "year": 2003}}
    memberships = [
        {"private_path": path, "album_key": "owner::album"}
        for path in paths
    ]

    assert _targeted_preferred_paths(
        incoming_entries=incoming,
        context_entries=context,
        existing_memberships=memberships,
    ) == set()


def test_targeted_preferred_paths_ignores_refresh_of_year_split_release_group():
    from music_app.services.scan_cache_persistence import _targeted_preferred_paths

    paths = ["C:/Music/Owner/Album/01.flac", "C:/Music/Owner/Album/02.flac"]
    context = {
        paths[0]: {"path": paths[0], "album_artist": "Owner", "album": "Album", "year": 2000},
        paths[1]: {"path": paths[1], "album_artist": "Owner", "album": "Album", "year": 2001},
    }
    incoming = {paths[1]: {**context[paths[1]], "year": 2003}}
    memberships = [
        {"private_path": paths[0], "album_key": "owner::album::year::2000"},
        {"private_path": paths[1], "album_key": "owner::album::year::2001"},
    ]

    assert _targeted_preferred_paths(
        incoming_entries=incoming,
        context_entries=context,
        existing_memberships=memberships,
    ) == set()


@pytest.mark.parametrize('change', ['reattach', 'delete'])
def test_targeted_watcher_preserves_detached_prewrite_scope(monkeypatch, change):
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services import scoped_relation_projection as scoped
    path = 'C:/Music/Detached/track.flac'
    selected = []

    class Connection(FakeConnection):
        def execute(self, sql, params=None):
            result = super().execute(sql, params)
            if sql == persistence._load_targeted_album_memberships_sql():
                assert 'left join library.local_albums' in sql
                assert 'library.local_tracks.album_id' in sql
                assert 'library.local_tracks.library_id = bootstrap_context.library_id' in sql
                return FakeCursor([{'private_path': path, 'album_id': None, 'album_key': None}]
                                  if path in params['active_paths'] else [])
            if sql == persistence._targeted_missing_candidates_sql():
                return FakeCursor([{'id': 1, 'private_path': path, 'root_id': 'main', 'root_path': ''}])
            if sql == persistence._mark_missing_track_files_sql():
                return FakeCursor([{'affected_album_key': None}])
            if 'as inventory_mutation_revision' in _normalized_sql(sql):
                return FakeCursor([{'inventory_mutation_revision': 1}])
            return result

    monkeypatch.setattr(persistence, 'Jsonb', None)
    monkeypatch.setattr(scoped, 'publish_affected_relation_projection', lambda _connection, **kwargs: selected.append(kwargs) or {})
    adapter = persistence.PostgresScanCacheAdapter(
        {'ALBUM_HAVEN_APP_DATABASE_URL': 'postgresql://detached-watcher-test'}, connect=lambda _: Connection())
    entry = {'path': path, 'album': 'Attached Album', 'album_artist': 'Artist', 'artist': 'Artist',
             'title': 'Track', 'mtime': 1.0, 'size': 123, 'library_root_id': 'main',
             'track_number': 1, 'disc_number': 1, 'duration_seconds': 120}
    kwargs = {'active_file_entries': {path: entry}} if change == 'reattach' else {'active_file_entries': {}, 'deleted_paths': (path,)}
    adapter.persist_targeted_inventory_mutation(root_id='main', **kwargs)
    assert len(selected) == 1
    assert selected[0]['album_ids'] == {0}


@pytest.mark.parametrize("outcome", ["acquired", "held-elsewhere", "lock-query-fails"])
def test_the_metadata_repair_lease_lives_on_a_session_lease_and_is_released_on_every_path(monkeypatch, outcome):
    """BI-15 (6.5): the metadata repair lease is a session advisory lock held across the repair, so it is taken
    on a session lease nobody borrows next (session_connection), never the adapter's pooled lease. Every path
    closes that lease: released after the repair (unlock, then close), not acquired, or the lock query failing."""
    from music_app.services import scan_cache_persistence as persistence

    leases = []

    class Lease:
        autocommit = False

        def __init__(self):
            self.statements, self.closed = [], False

        def execute(self, sql, params=None):
            self.statements.append(sql)
            if outcome == "lock-query-fails":
                raise RuntimeError("lock query failed")
            return SimpleNamespace(fetchone=lambda: {"acquired": outcome == "acquired"},
                                   fetchall=lambda: [{"acquired": outcome == "acquired"}])

        def close(self):
            self.closed = True

    def session_connection(_url):
        leases.append(Lease())
        return leases[-1]

    monkeypatch.setattr(persistence, "session_connection", session_connection, raising=False)
    monkeypatch.setattr(persistence, "_leased_connection",
                        lambda *_a, **_k: pytest.fail("the repair lease's session lock was taken on a pooled lease"))
    adapter = persistence.PostgresScanCacheAdapter({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://repair-lease"})

    if outcome == "lock-query-fails":
        with pytest.raises(RuntimeError, match="lock query failed"):
            adapter.try_acquire_metadata_repair_lease()
    else:
        lease = adapter.try_acquire_metadata_repair_lease()
        if outcome == "acquired":
            assert lease is not None and not leases[0].closed, "the lease holds its session until released"
            lease.release()
            assert any("pg_advisory_unlock" in sql for sql in leases[0].statements)
        else:
            assert lease is None
    assert len(leases) == 1 and leases[0].closed


def test_a_year_split_key_lookup_reads_only_this_librarys_albums_by_its_key_index():
    """PR #159 review M2: under the publication lock the lookup uses (library_id, album_key), never another
    library's albums or a whole-table scan."""
    from music_app.services import scan_cache_persistence

    captured = []

    class Connection:
        def execute(self, sql, params):
            captured.append((" ".join(sql.split()), params))
            return SimpleNamespace(fetchall=lambda: [{"album_key": "artist::album::year::1999"}])

    album_rows = [{"album_key": "artist::album", "release_year": 1999}]
    track_rows = [{"album_key": "artist::album"}]
    scan_cache_persistence._follow_existing_year_split_album_keys(
        Connection(), album_rows=album_rows, featured_artist_rows=[], track_rows=track_rows)

    sql, params = captured[0]
    assert "where album.library_id = " + " ".join(scan_cache_persistence._BOOTSTRAP_LIBRARY_ID_SQL.split()) in sql
    assert "and album.album_key = any(%(keys)s::text[])" in sql
    assert params == {"keys": ["artist::album::year::1999"]}
    assert album_rows[0]["album_key"] == track_rows[0]["album_key"] == "artist::album::year::1999"


def test_only_a_group_holding_a_whole_source_album_rebinds_its_cover_lookup_cards():
    """PR #159 review M1: per group of a multi-group save; a split album's later group is never taken as whole."""
    from music_app.services import scan_cache_persistence

    stored = [("a/1.flac", 1), ("a/2.flac", 1), ("b/1.flac", 2), ("b/2.flac", 2), ("c/1.flac", 3)]

    class Connection:
        def execute(self, sql, params):
            assert "files.private_path=any(%s::text[])" in sql and "scan_cache_stale is false" in sql
            return SimpleNamespace(fetchall=lambda: [
                {"private_path": str(Path(path)), "album_id": album_id} for path, album_id in stored])

    groups = [["a/1.flac", "a/2.flac"], ["b/1.flac"], ["b/2.flac"], ["c/1.flac", "a/1.flac"]]
    assert scan_cache_persistence._whole_source_album_groups(Connection(), groups) == {0}


@pytest.mark.parametrize("include_local_dimensions", [False, True])
def test_cover_selection_drops_a_stale_track_cover_size_unless_it_writes_the_new_one(include_local_dimensions):
    from music_app.services import scan_cache_persistence

    sql = " ".join(scan_cache_persistence._persist_local_cover_selection_sql(
        include_local_dimensions=include_local_dimensions,
    ).split())
    file_entry_update = sql[sql.index("updated_track_files as"):]
    removed = file_entry_update[file_entry_update.index("- array["):file_entry_update.index("]::text[]")]
    # The cover planner trusts a stored size only beside the cover it measured.
    assert "'local_cover_width'" in removed and "'local_cover_height'" in removed
    assert ("%(local_cover_width)s::integer" in file_entry_update) is include_local_dimensions


def test_a_full_scans_publication_does_not_step_aside_for_a_save_that_waits_for_its_lock(monkeypatch):
    """Covers saved meanwhile make it build the albums again, under the lock: it paused there for the requests in
    flight, and one of them can be the save that waits for this lock."""
    from music_app.services import foreground_requests, scan_cache_persistence
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    waits, revisions = [], iter((1, 2))
    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    monkeypatch.setattr(scan_cache_persistence, "_load_cover_mutation_revision", lambda _connection: next(revisions, 2))
    monkeypatch.setattr(scan_cache_persistence, "_with_newer_cover_selections", lambda entries, _newer: dict(entries))
    monkeypatch.setattr(foreground_requests, "busy", lambda: True)
    monkeypatch.setattr(foreground_requests, "wait_until_idle", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(foreground_requests, "monotonic", iter(range(10_000)).__next__)

    def build_albums(_file_cache, _selected_artists):
        waits.append(foreground_requests.step_aside())
        return []

    adapter = PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(), build_albums=build_albums,
    )
    adapter.save_snapshot({}, "root-identity", 5.0)

    assert waits[0] > 0, "before the lock it steps aside"
    assert len(waits) > 1 and set(waits[1:]) == {0.0}
