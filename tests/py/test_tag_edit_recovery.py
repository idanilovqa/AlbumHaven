from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services import (
    cache,
    library_roots,
    metadata,
    gallery_projection_postgres,
    relation_projection_postgres,
    scan_cache_persistence,
    tag_edit_intents_postgres,
)
from music_app.services.tag_edit_recovery import (
    reconcile_tag_edit_intents,
    reconcile_unfinished_tag_edit_intents_on_startup,
)


PATH = "X:/SyntheticMusic/Fictional Artist/track.mp3"


def intent(old, requested, *, status="prepared"):
    return {
        "id": "intent-1",
        "status": status,
        "changes": [
            {
                "path": PATH,
                "old_values": dict(old),
                "requested_values": dict(requested),
            }
        ],
    }


def run_recovery(intent_payload, physical):
    persisted = []
    restored = []
    failed = []

    def read_values(path, fields):
        assert path == PATH
        if isinstance(physical, BaseException):
            raise physical
        return {field: physical[field] for field in fields}

    summary = reconcile_tag_edit_intents(
        [intent_payload],
        read_physical_values=read_values,
        restore_physical_values=lambda path, values: restored.append((path, dict(values))),
        persist_resolution=lambda **kwargs: persisted.append(dict(kwargs)),
        mark_recovery_failed=lambda intent_id, error: failed.append((intent_id, str(error))),
    )
    return summary, persisted, restored, failed


def _forbid_whole_projection_preparation(monkeypatch):
    """Case 56: recovery saves through the keyed tag-save path. It never requires whole-projection readiness
    and never runs a whole-library preparation (initialize_gallery_membership, the stray-duplicate refresh of
    every album); relations may be not ready at all."""
    def forbidden(name):
        return lambda *_args, **_kwargs: pytest.fail(f"tag edit recovery called {name}")

    monkeypatch.setattr(relation_projection_postgres, "ensure_relation_projection_ready",
                        forbidden("ensure_relation_projection_ready"))
    monkeypatch.setattr(gallery_projection_postgres, "initialize_gallery_membership",
                        forbidden("initialize_gallery_membership"))
    monkeypatch.setattr(gallery_projection_postgres, "_refresh_all_stray_duplicate_ownership",
                        forbidden("_refresh_all_stray_duplicate_ownership"))


def run_startup_recovery(
    monkeypatch,
    tmp_path,
    *,
    file_cache,
    changes,
    physical_values,
    refreshed_entries,
    physical_accesses=None,
    exception_updates=None,
):
    structural_calls = []
    generic_calls = []

    def capture_generic_call(*args, **kwargs):
        captured_kwargs = dict(kwargs)
        captured_kwargs["baseline_file_cache"] = {
            path: dict(entry)
            for path, entry in kwargs["baseline_file_cache"].items()
        }
        generic_calls.append((args, captured_kwargs))

    class IntentRepository:
        def __init__(self, _config):
            pass

        def load_unfinished_intents(self, *args, **kwargs):
            return [{"id": "intent-1", "status": "prepared", "changes": changes}]

        def files_saved_since(self, _intent_id):
            return {}

        def exceptions_set_since(self, _intent_id):
            return {}

        def claim_unfinished_intent(self, _intent_id, **_kwargs):
            return nullcontext(self.load_unfinished_intents()[0])

        def complete_in_transaction(self, *_args, **kwargs):
            if exception_updates is not None:
                exception_updates.append(dict(kwargs["exception_updates"]))

        def mark_recovery_failed(self, *_args):
            raise AssertionError("startup recovery unexpectedly failed")

    class SnapshotAdapter:
        def load_snapshot(self, _root_identity):
            pytest.fail("Recovery must not load the full library snapshot")

        def load_file_entries(self, paths):
            return {path: dict(file_cache[path]) for path in paths if path in file_cache}

    monkeypatch.setattr(
        tag_edit_intents_postgres,
        "PostgresTagEditIntentRepository",
        IntentRepository,
    )
    monkeypatch.setattr(
        library_roots,
        "library_root_cache_identity",
        lambda _config: "active-root",
    )
    monkeypatch.setattr(library_roots, "iter_library_root_paths", lambda _config: [])
    monkeypatch.setattr(
        library_roots,
        "resolve_media_path_within_roots",
        lambda raw_path, _root_paths, **_kwargs: Path(raw_path),
    )
    monkeypatch.setattr(
        scan_cache_persistence,
        "select_scan_cache_adapter",
        lambda _config: SnapshotAdapter(),
    )
    _forbid_whole_projection_preparation(monkeypatch)
    def read_physical(path, fields):
        if physical_accesses is not None:
            physical_accesses.append(str(path))
        return {field: physical_values[str(path)][field] for field in fields}
    monkeypatch.setattr(
        metadata,
        "read_editable_tag_values",
        read_physical,
    )
    monkeypatch.setattr(
        metadata,
        "read_metadata_for_file",
        lambda path: dict(refreshed_entries[str(path)]),
    )
    monkeypatch.setattr(
        cache,
        "persist_structural_tag_edit_for_config",
        lambda *_args, **kwargs: structural_calls.append(dict(kwargs)),
    )
    monkeypatch.setattr(
        cache,
        "save_cache_updates_to_disk_for_config",
        capture_generic_call,
    )

    runtime = SimpleNamespace(
        config={
            "MUSIC_DIR": tmp_path,
        },
        logger=SimpleNamespace(info=lambda *_args: None),
    )
    summary = reconcile_unfinished_tag_edit_intents_on_startup(runtime)
    return summary, structural_calls, generic_calls


def test_recovery_finishes_fully_written_files_forward():
    payload = intent(
        {"album": "Old", "title": "Old title", "exception_type": "non_album_rarity"},
        {"album": "New", "title": "New title", "exception_type": ""},
    )

    summary, persisted, restored, failed = run_recovery(
        payload,
        {"album": "New", "title": "New title"},
    )

    assert summary == {"completed": 1, "rolled_back": 0, "reconciled_external": 0, "failed": 0}
    assert restored == []
    assert failed == []
    assert persisted == [
        {
            "intent": payload,
            "resolved_values": {PATH: {"album": "New", "title": "New title"}},
            "exception_updates": {PATH: ""},
            "status": "completed",
            "last_error": None,
        }
    ]


def test_recovery_keeps_wholly_old_files_and_rolls_back_database_state():
    payload = intent({"album": "Old"}, {"album": "New"})

    summary, persisted, restored, failed = run_recovery(payload, {"album": "Old"})

    assert summary["rolled_back"] == 1
    assert restored == []
    assert failed == []
    assert persisted[0]["resolved_values"] == {PATH: {"album": "Old"}}
    assert persisted[0]["status"] == "rolled_back"


def test_recovery_restores_mixed_old_and_requested_fields_to_old_values():
    payload = intent(
        {"album": "Old", "title": "Old title"},
        {"album": "New", "title": "New title"},
    )

    summary, persisted, restored, failed = run_recovery(
        payload,
        {"album": "New", "title": "Old title"},
    )

    assert summary["rolled_back"] == 1
    assert restored == [(PATH, {"album": "Old", "title": "Old title"})]
    assert failed == []
    assert persisted[0]["resolved_values"] == {
        PATH: {"album": "Old", "title": "Old title"}
    }
    assert persisted[0]["status"] == "rolled_back"


def test_recovery_preserves_external_value_and_repairs_postgres_to_reality():
    payload = intent(
        {"album": "Old", "exception_type": "non_album_rarity"},
        {"album": "Requested", "exception_type": ""},
    )

    summary, persisted, restored, failed = run_recovery(
        payload,
        {"album": "External editor value"},
    )

    assert summary["reconciled_external"] == 1
    assert restored == []
    assert failed == []
    assert persisted[0]["resolved_values"] == {
        PATH: {"album": "External editor value"}
    }
    assert persisted[0]["exception_updates"] == {PATH: "non_album_rarity"}
    assert persisted[0]["status"] == "reconciled_external"
    assert "external" in persisted[0]["last_error"].lower()


def test_recovery_keeps_unreadable_intent_retryable_and_continues():
    payload = intent({"album": "Old"}, {"album": "New"})

    summary, persisted, restored, failed = run_recovery(
        payload,
        FileNotFoundError(PATH),
    )

    assert summary["failed"] == 1
    assert persisted == []
    assert restored == []
    assert failed == [("intent-1", PATH)]


def test_exception_only_recovery_does_not_require_reading_the_media_file():
    payload = intent(
        {"exception_type": "non_album_rarity"},
        {"exception_type": ""},
        status="files_verified",
    )
    persisted = []

    summary = reconcile_tag_edit_intents(
        [payload],
        read_physical_values=lambda *_args: (_ for _ in ()).throw(
            AssertionError("exception-only recovery read media")
        ),
        restore_physical_values=lambda *_args: None,
        persist_resolution=lambda **kwargs: persisted.append(dict(kwargs)),
        mark_recovery_failed=lambda *_args: None,
    )

    assert summary["completed"] == 1
    assert persisted[0]["exception_updates"] == {PATH: ""}


def test_custom_collection_recovery_is_app_owned_and_does_not_read_media():
    payload = intent(
        {"exception_type": "", "custom_collection_name": ""},
        {"exception_type": "Custom Collection", "custom_collection_name": "Road trip"},
        status="files_verified",
    )
    persisted = []
    summary = reconcile_tag_edit_intents(
        [payload],
        read_physical_values=lambda *_args: pytest.fail("collection recovery read media"),
        restore_physical_values=lambda *_args: pytest.fail("collection recovery wrote media"),
        persist_resolution=lambda **kwargs: persisted.append(dict(kwargs)),
        mark_recovery_failed=lambda *_args: pytest.fail("collection recovery failed"),
    )
    assert summary["completed"] == 1
    assert persisted[0]["exception_updates"][PATH] == {
        "exception_type": "Custom Collection",
        "custom_collection_name": "Road trip",
    }


def test_terminal_intents_are_ignored_when_recovery_is_repeated():
    payload = intent({"album": "Old"}, {"album": "New"}, status="completed")
    calls = []

    summary = reconcile_tag_edit_intents(
        [payload],
        read_physical_values=lambda *_args: calls.append("read"),
        restore_physical_values=lambda *_args: calls.append("restore"),
        persist_resolution=lambda **_kwargs: calls.append("persist"),
        mark_recovery_failed=lambda *_args: calls.append("failed"),
    )

    assert summary == {"completed": 0, "rolled_back": 0, "reconciled_external": 0, "failed": 0}
    assert calls == []


SECOND = "X:/SyntheticMusic/Fictional Artist/second.mp3"


def _two_file_recovery(old, requested, physical):
    payload = {"id": "intent-2", "status": "prepared", "changes": [
        {"path": path, "old_values": dict(old), "requested_values": dict(requested)} for path in (PATH, SECOND)
    ]}
    persisted, restored = [], []
    summary = reconcile_tag_edit_intents(
        [payload],
        read_physical_values=lambda path, fields: {field: physical[path][field] for field in fields},
        restore_physical_values=lambda path, values: restored.append((path, dict(values))),
        persist_resolution=lambda **kwargs: persisted.append(dict(kwargs)),
        mark_recovery_failed=lambda *_args: pytest.fail("recovery failed"),
    )
    return summary, persisted, restored


def test_recovery_completes_a_partly_saved_edit_that_keeps_every_track_in_its_album():
    """EDIT-TAGS-PARTIAL-SAVE (owner, 2026-12-08): a save that wrote one file and left the other at its old
    value is a partial save the owner accepts, so recovery completes it file by file and puts nothing back."""
    summary, persisted, restored = _two_file_recovery(
        {"title": "Old"}, {"title": "New"}, {PATH: {"title": "New"}, SECOND: {"title": "Old"}},
    )

    assert summary["completed"] == 1
    assert restored == []
    assert persisted[0]["status"] == "completed"
    assert persisted[0]["resolved_values"] == {PATH: {"title": "New"}, SECOND: {"title": "Old"}}


def test_recovery_still_puts_back_an_album_moving_edit_left_half_written():
    summary, persisted, restored = _two_file_recovery(
        {"album": "Old"}, {"album": "New"}, {PATH: {"album": "New"}, SECOND: {"album": "Old"}},
    )

    assert summary["rolled_back"] == 1
    assert restored == [(PATH, {"album": "Old"}), (SECOND, {"album": "Old"})]


def _missing_file_startup_recovery(monkeypatch, tmp_path, *, requested, present):
    """A partial save whose record still lists its unsaved, missing file (the narrowing write failed, then the
    server stopped). The roots are real, so a file that is not on disk is seen as missing."""
    root = tmp_path / "media"
    paths = [root / "Artist" / "Album" / name for name in ("01 kept.mp3", "02 cut.mp3")]
    paths[0].parent.mkdir(parents=True)
    for path in paths[:present]:
        path.write_bytes(b"media")
    raw = [str(path) for path in paths]
    calls = []

    class IntentRepository:
        def __init__(self, _config):
            pass

        def load_unfinished_intents(self, **_kwargs):
            return [{"id": "intent-missing", "status": "prepared", "changes": [
                {"path": path, "old_values": {field: "Old" for field in requested},
                 "requested_values": dict(requested)} for path in raw
            ]}]

        def files_saved_since(self, _intent_id):
            return {}

        def exceptions_set_since(self, _intent_id):
            return {}

        def claim_unfinished_intent(self, _intent_id, **_kwargs):
            return nullcontext(self.load_unfinished_intents()[0])

        def complete_in_transaction(self, _connection, intent_id, **kwargs):
            calls.append(("complete", intent_id, kwargs))

        def mark_terminal(self, intent_id, **kwargs):
            calls.append(("terminal", intent_id, kwargs))

        def mark_recovery_failed(self, intent_id, error, **_kwargs):
            calls.append(("failed", intent_id, str(error)))

    class Adapter:
        def load_file_entries(self, wanted):
            return {path: {"path": path, "title": "Old", "album": "Album", "duration_seconds": 200} for path in wanted}

    persisted = []
    monkeypatch.setattr(tag_edit_intents_postgres, "PostgresTagEditIntentRepository", IntentRepository)
    monkeypatch.setattr(library_roots, "library_root_cache_identity", lambda _config: "active-root")
    monkeypatch.setattr(library_roots, "iter_library_root_paths", lambda _config: [root.resolve()])
    monkeypatch.setattr(scan_cache_persistence, "select_scan_cache_adapter", lambda _config: Adapter())
    _forbid_whole_projection_preparation(monkeypatch)
    monkeypatch.setattr(metadata, "read_editable_tag_values", lambda path, fields: dict(requested))
    monkeypatch.setattr(metadata, "read_metadata_for_file", lambda path: {
        "path": str(path), "duration_seconds": 200, **requested})

    def persist(*_args, before_commit, **kwargs):
        persisted.append(kwargs)
        before_commit(object())

    monkeypatch.setattr(cache, "persist_structural_tag_edit_for_config", persist)
    summary = reconcile_unfinished_tag_edit_intents_on_startup(SimpleNamespace(
        config={"MUSIC_DIR": root}, logger=SimpleNamespace(info=lambda *_a: None, error=lambda *_a, **_k: None),
    ))
    return summary, calls, persisted, [str(path.resolve()) for path in paths], raw


@pytest.mark.parametrize("requested", [{"title": "New"}, {"album": "New"}], ids=["title", "album"])
def test_startup_recovery_completes_a_partial_save_whose_record_still_lists_a_missing_file(
    monkeypatch, tmp_path, requested,
):
    """Owner (2026-12-08): the narrowing write failed and the server stopped before finishing. Recovery completes
    the save of the file that is there, and the record keeps only that file; it is never marked failed."""
    summary, calls, persisted, resolved, raw = _missing_file_startup_recovery(
        monkeypatch, tmp_path, requested=requested, present=1,
    )

    assert summary == {"completed": 1, "rolled_back": 0, "reconciled_external": 0, "failed": 0}
    assert [call[0] for call in calls] == ["complete"]
    assert calls[0][2]["unsaved_paths"] == [raw[1]]
    assert calls[0][2]["status"] == "completed"
    assert persisted[0]["changed_paths"] == {raw[0]}


def test_startup_recovery_settles_a_record_whose_every_file_is_missing(monkeypatch, tmp_path):
    summary, calls, persisted, _resolved, raw = _missing_file_startup_recovery(
        monkeypatch, tmp_path, requested={"title": "New"}, present=0,
    )

    assert summary == {"completed": 0, "rolled_back": 1, "reconciled_external": 0, "failed": 0}
    # The record keeps its files: the database refuses one without any.
    assert [(call[0], call[2]["status"], call[2].get("unsaved_paths")) for call in calls] == [
        ("terminal", "rolled_back", None),
    ]
    assert persisted == []


def test_startup_recovery_saves_the_edit_while_relations_are_not_ready(monkeypatch, tmp_path):
    """Case 56 (a) and (c): with relations not ready (startup has not prepared them), recovery still saves
    the user's edit, raises nothing and fails nothing. It runs no whole-projection preparation (the harness
    fails on ensure_relation_projection_ready, initialize_gallery_membership and the stray-duplicate refresh of
    every album) and saves through the keyed tag-save path: no in-transaction relation rebuild, the albums
    journaled for the relation owner."""
    path = str(tmp_path / 'selected.mp3')
    summary, structural, generic = run_startup_recovery(
        monkeypatch, tmp_path,
        file_cache={path: {'album': 'Old'}},
        changes=[{'path': path, 'old_values': {'album': 'Old'}, 'requested_values': {'album': 'New'}}],
        physical_values={path: {'album': 'New'}}, refreshed_entries={path: {'album': 'New'}},
    )
    assert summary == {'completed': 1, 'rolled_back': 0, 'reconciled_external': 0, 'failed': 0}
    assert generic == []
    assert len(structural) == 1 and structural[0]['updated_file_entries'] == {path: {'album': 'New'}}
    assert structural[0]['rebuild_relation_projection'] is False


def test_startup_recovery_dispatches_external_identity_changes_but_not_file_statistics(monkeypatch, tmp_path):
    path = str(tmp_path / 'selected.mp3')
    before = {'title': 'Old', 'album_artist': 'Old artist', 'year': 2026, 'mtime': 1, 'size': 10}
    after = {**before, 'title': 'Requested', 'album_artist': 'External artist', 'year': 2025,
             'mtime': 2, 'size': 20, 'cover_revision': 'external'}
    summary, calls, generic = run_startup_recovery(
        monkeypatch, tmp_path, file_cache={path: before},
        changes=[{'path': path, 'old_values': {'title': 'Old'}, 'requested_values': {'title': 'Requested'}}],
        physical_values={path: {'title': 'Requested'}}, refreshed_entries={path: after},
    )
    assert summary['completed'] == 1
    assert generic == []
    assert calls[0]['changed_field_names'] == {'title', 'album_artist', 'year'}
    assert calls[0]['updated_file_entries'] == {path: after}


def test_startup_recovery_album_artist_uses_only_selected_inventory(monkeypatch, tmp_path):
    path = str(tmp_path / 'selected.mp3')
    unrelated = str(tmp_path / 'unrelated.mp3')
    previous = {'album': 'Album', 'album_artist': 'To', 'artist': 'To/Die/For'}
    summary, structural, generic = run_startup_recovery(
        monkeypatch, tmp_path,
        file_cache={path: previous, unrelated: {'album': 'Unrelated'}},
        changes=[{'path': path, 'old_values': {'album_artist': 'To'},
                  'requested_values': {'album_artist': 'To/Die/For'}}],
        physical_values={path: {'album_artist': 'To/Die/For'}},
        refreshed_entries={path: {**previous, 'album_artist': 'To/Die/For'}},
    )
    assert summary == {'completed': 1, 'rolled_back': 0, 'reconciled_external': 0, 'failed': 0}
    assert generic == []
    assert len(structural) == 1
    assert structural[0]['changed_field_names'] == {'album_artist'}
    assert structural[0]['previous_file_entries'] == {path: previous}
    assert set(structural[0]['updated_file_entries']) == {path}
    assert callable(structural[0]['before_commit'])


def test_startup_recovery_uses_scoped_persistence_for_album_and_year_change(
    monkeypatch,
    tmp_path,
):
    track_path = str(tmp_path / "track-01.mp3")
    previous_entry = {
        "album": "Old album",
        "year": "2024",
        "title": "Opening",
        "track_number": "1",
    }
    resolved_entry = {
        **previous_entry,
        "album": "New album",
        "year": "2025",
    }

    summary, structural_calls, generic_calls = run_startup_recovery(
        monkeypatch,
        tmp_path,
        file_cache={track_path: previous_entry},
        changes=[
            {
                "path": track_path,
                "old_values": {"album": "Old album", "year": "2024"},
                "requested_values": {"album": "New album", "year": "2025"},
            }
        ],
        physical_values={track_path: {"album": "New album", "year": "2025"}},
        refreshed_entries={
            track_path: {"album": "New album", "year": "2025", "title": "Opening"}
        },
    )

    assert summary["completed"] == 1
    assert generic_calls == []
    assert len(structural_calls) == 1
    assert structural_calls[0]["updated_file_entries"] == {track_path: resolved_entry}
    assert structural_calls[0]["previous_file_entries"] == {track_path: previous_entry}
    assert structural_calls[0]["changed_field_names"] == {"album", "year"}


@pytest.mark.parametrize(
    "requested_updates",
    [
        pytest.param({"album": "New album"}, id="album"),
        pytest.param({"year": "2025"}, id="year"),
        pytest.param(
            {"album_artist": "New artist"},
            id="album-artist",
        ),
        pytest.param({"edition": "Deluxe"}, id="edition"),
        pytest.param(
            {"album": "New album", "album_artist": "New artist"},
            id="album-and-album-artist",
        ),
        pytest.param(
            {"album": "New album", "exception_type": "Non-album rarity"},
            id="album-and-exception-targeted",
        ),
        pytest.param(
            {"year": "2025", "edition": "Deluxe"},
            id="year-and-edition",
        ),
        pytest.param({"exception_type": "Non-album rarity"}, id="exception-only"),
        pytest.param({"exception_type": "Custom Collection", "custom_collection_name": "Mix"}, id="collection"),
    ],
)
def test_startup_recovery_dispatches_from_exact_changed_field_set(
    monkeypatch,
    tmp_path,
    requested_updates,
):
    track_path = str(tmp_path / "track-01.mp3")
    previous_entry = {
        "album": "Old album",
        "album_artist": "Old artist",
        "year": "2024",
        "edition": "",
        "exception_type": "",
        "custom_collection_name": None,
        "title": "Opening",
        "track_number": "1",
    }
    resolved_entry = {**previous_entry, **requested_updates}
    old_values = {
        field: previous_entry[field]
        for field in requested_updates
    }
    # Owner rule (2026-11-29): the file's non-empty Album tag makes the track that album's, so an exception
    # recovered beside it is cleared; the two never coexist after recovery.
    expected_entry = (
        {**resolved_entry, "exception_type": None, "custom_collection_name": None}
        if resolved_entry["album"] and resolved_entry["exception_type"] else resolved_entry
    )

    summary, structural_calls, generic_calls = run_startup_recovery(
        monkeypatch,
        tmp_path,
        file_cache={track_path: previous_entry},
        changes=[
            {
                "path": track_path,
                "old_values": old_values,
                "requested_values": requested_updates,
            }
        ],
        physical_values={track_path: requested_updates},
        refreshed_entries={track_path: resolved_entry},
    )

    assert summary["completed"] == 1
    assert generic_calls == []
    assert len(structural_calls) == 1
    call = structural_calls[0]
    assert call["changed_field_names"] == set(requested_updates)
    assert call["rebuild_relation_projection"] is False, "the keyed tag-save path (case 56)"
    assert call["updated_file_entries"] == {track_path: expected_entry}
    assert call["previous_file_entries"] == {track_path: previous_entry}
    assert callable(call["before_commit"])


def test_startup_recovery_leaves_sibling_discovery_to_scoped_persistence_for_blank_album_change(
    monkeypatch,
    tmp_path,
):
    changed_path = str(tmp_path / "track-01.mp3")
    sibling_path = str(tmp_path / "track-02.mp3")
    previous_cache = {
        changed_path: {
            "album": "Numbered album",
            "title": "Opening",
            "track_number": "1",
        },
        sibling_path: {
            "album": "Numbered album",
            "title": "Second",
            "track_number": "2",
        },
    }
    resolved_changed_entry = {**previous_cache[changed_path], "album": ""}

    summary, structural_calls, generic_calls = run_startup_recovery(
        monkeypatch,
        tmp_path,
        file_cache=previous_cache,
        changes=[
            {
                "path": changed_path,
                "old_values": {"album": "Numbered album"},
                "requested_values": {"album": ""},
            }
        ],
        physical_values={changed_path: {"album": ""}},
        refreshed_entries={
            changed_path: {
                "album": "",
                "title": "Opening",
                "track_number": "1",
            }
        },
    )

    assert summary["completed"] == 1
    assert generic_calls == []
    assert len(structural_calls) == 1
    assert structural_calls[0]["changed_paths"] == {changed_path}
    assert structural_calls[0]["updated_file_entries"] == {
        changed_path: resolved_changed_entry,
    }


def test_startup_recovery_rejects_journal_paths_outside_configured_media_roots(
    monkeypatch,
    tmp_path,
):
    configured_root = tmp_path / "media"
    configured_root.mkdir()
    outside_path = tmp_path / "outside" / "track.mp3"
    outside_path.parent.mkdir()
    outside_path.write_bytes(b"journal recovery must not read this file")
    failed = []
    load_calls = []
    metadata_calls = []

    class IntentRepository:
        def __init__(self, _config):
            pass

        def load_unfinished_intents(self, *args, **kwargs):
            load_calls.append((args, kwargs))
            self.rows = [
                {
                    "id": "intent-outside-root",
                    "library_root_identity": "active-root",
                    "status": "prepared",
                    "changes": [
                        {
                            "path": str(outside_path),
                            "old_values": {"album": "Old"},
                            "requested_values": {"album": "New"},
                        }
                    ],
                },
                {
                    "id": "intent-outside-root-exception-only",
                    "library_root_identity": "active-root",
                    "status": "prepared",
                    "changes": [
                        {
                            "path": str(outside_path),
                            "old_values": {"exception_type": ""},
                            "requested_values": {
                                "exception_type": "Non-album rarity"
                            },
                        }
                    ],
                }
            ]

            return self.rows

        def files_saved_since(self, _intent_id):
            return {}

        def exceptions_set_since(self, _intent_id):
            return {}

        def claim_unfinished_intent(self, intent_id, **_kwargs):
            return nullcontext(next(row for row in self.rows if row["id"] == intent_id))

        def mark_recovery_failed(self, intent_id, error):
            failed.append((intent_id, str(error)))

    class SnapshotAdapter:
        def load_snapshot(self, _root_identity):
            return {}, None, {}, None, None

    def reject_outside_path(raw_path, _root_paths, **_kwargs):
        assert Path(raw_path) == outside_path
        return None

    def record_metadata_access(operation):
        def access(*args, **kwargs):
            metadata_calls.append((operation, args, kwargs))
            raise AssertionError(f"startup recovery attempted metadata {operation}")

        return access

    monkeypatch.setattr(
        tag_edit_intents_postgres,
        "PostgresTagEditIntentRepository",
        IntentRepository,
    )
    monkeypatch.setattr(
        library_roots,
        "library_root_cache_identity",
        lambda _config: "active-root",
    )
    monkeypatch.setattr(library_roots, "iter_library_root_paths", lambda _config: [])
    monkeypatch.setattr(
        library_roots,
        "resolve_media_path_within_roots",
        reject_outside_path,
    )
    monkeypatch.setattr(
        scan_cache_persistence,
        "select_scan_cache_adapter",
        lambda _config: SnapshotAdapter(),
    )
    monkeypatch.setattr(
        metadata,
        "read_editable_tag_values",
        record_metadata_access("read"),
    )
    monkeypatch.setattr(
        metadata,
        "apply_text_repairs_to_file",
        record_metadata_access("restore"),
    )

    runtime = SimpleNamespace(
        config={
            "MUSIC_DIR": configured_root,
        },
        logger=SimpleNamespace(info=lambda *_args: None),
    )

    summary = reconcile_unfinished_tag_edit_intents_on_startup(runtime)

    assert load_calls
    assert summary["failed"] == 2
    assert {intent_id for intent_id, _error in failed} == {
        "intent-outside-root",
        "intent-outside-root-exception-only",
    }
    assert all(
        "not one configured existing media file" in error
        for _intent_id, error in failed
    )
    assert metadata_calls == []


@pytest.mark.parametrize("busy", [True, False])
def test_startup_recovery_claims_one_intent_at_a_time_before_reconciling(monkeypatch, tmp_path, busy):
    from contextlib import contextmanager
    from music_app.services import tag_edit_recovery as recovery
    events = []
    class Repository:
        def __init__(self, _config):
            pass
        def load_unfinished_intents(self, **_kwargs):
            return [{"id": "one"}, {"id": "two"}]
        def files_saved_since(self, _intent_id):
            return {}

        def exceptions_set_since(self, _intent_id):
            return {}

        @contextmanager
        def claim_unfinished_intent(self, intent_id, **_kwargs):
            events.append(("claim", intent_id))
            try:
                yield None if busy else {"id": intent_id}
            finally:
                events.append(("release", intent_id))
    class Adapter:
        def load_snapshot(self, *_args):
            events.append(("snapshot", None))
            return {}, None, {}, None, None
    def reconcile(_runtime, _repository, claimed, *, at_start):
        assert at_start
        events.append(("reconcile", claimed["id"]))
        return {"completed": 1, "rolled_back": 0, "reconciled_external": 0, "failed": 0}
    monkeypatch.setattr(tag_edit_intents_postgres, "PostgresTagEditIntentRepository", Repository)
    monkeypatch.setattr(library_roots, "library_root_cache_identity", lambda _config: "root")
    monkeypatch.setattr(scan_cache_persistence, "select_scan_cache_adapter", lambda _config: Adapter())
    _forbid_whole_projection_preparation(monkeypatch)
    monkeypatch.setattr(recovery, "_reconcile_claimed_tag_edit_intent", reconcile, raising=False)
    runtime = SimpleNamespace(config={}, logger=SimpleNamespace(info=lambda *_args: None))
    summary = recovery.reconcile_unfinished_tag_edit_intents_on_startup(runtime)
    if busy:
        assert summary["completed"] == 0
        assert events == [("claim", "one"), ("release", "one"), ("claim", "two"), ("release", "two")]
    else:
        assert summary["completed"] == 2
        assert events == [("claim", "one"), ("reconcile", "one"), ("release", "one"), ("claim", "two"), ("reconcile", "two"), ("release", "two")]


@pytest.mark.parametrize(
    ("payload", "queued"),
    [
        # 2026-12-06, sandbox1: a media write that failed left its intent "prepared" until a restart.
        ({"ok": False, "failure_stage": "media_verification", "edit_outcome": "failed_rolled_back"}, True),
        ({"ok": False, "failure_stage": "media_write", "edit_outcome": "recovery_pending"}, True),
        # A save task owns the intent from here: its finalizer settles it.
        ({"ok": False, "save_task_id": "task-1", "save_task_status": "failed"}, False),
        ({"ok": True, "save_task_id": "task-1", "save_task_status": "completed"}, False),
    ],
)
def test_a_failed_save_settles_its_prepared_intent_now_not_at_the_next_start(monkeypatch, payload, queued):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services import tag_edit_catch_up

    calls = []
    monkeypatch.setattr(tag_edit_catch_up, "queue_tag_edit_catch_up", lambda config, intent_id: calls.append(intent_id))
    routes._settle_unfinished_failed_intent({}, "intent-1", payload)
    assert calls == (["intent-1"] if queued else [])


def test_recovery_never_writes_the_rating_tag_a_save_journaled_before_ratings_moved_into_the_app():
    from music_app.services.tag_edit_recovery import _normalized_changes

    changes = _normalized_changes([{"path": "/music/a.mp3", "old_values": {"title": "A", "album_rating": "6"},
                                    "requested_values": {"title": "B", "album_rating": "8"}}])

    assert [(change["path"], change["old_values"], change["requested_values"]) for change in changes] == [
        ("/music/a.mp3", {"title": "A"}, {"title": "B"})]


def test_recovery_puts_back_the_other_tags_of_a_save_that_also_noted_the_files_rating():
    from music_app.services.tag_edit_recovery import _normalized_changes

    change, = _normalized_changes([{
        "path": "/music/a.mp3", "old_values": {"title": "Shown", "album_rating": "6"},
        "requested_values": {"title": "B", "album_rating": "8"},
        "held_tags": {"title": ["A"], "albumrating": ["6"]}}])

    assert (change["held_tags"], change["old_values"]) == ({"title": ["A"]}, {"title": "A"})


def test_a_save_that_journaled_no_intent_queues_nothing(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services import tag_edit_catch_up

    calls = []
    monkeypatch.setattr(tag_edit_catch_up, "queue_tag_edit_catch_up", lambda *args: calls.append(args))
    routes._settle_unfinished_failed_intent({}, "", {"ok": False, "failure_stage": "media_write"})
    assert calls == []


def test_the_catch_up_rolls_back_a_prepared_intent_whose_files_were_put_back(monkeypatch):
    """The catch-up a failed save queues resolves its intent from the real files: files holding the old values
    roll the intent back, so it never stays "prepared"."""
    from contextlib import contextmanager
    from music_app.services import tag_edit_catch_up, tag_edit_recovery as recovery

    prepared = intent({"year": "2000"}, {"year": "200"})
    resolved = []

    class Repository:
        def __init__(self, _config):
            pass

        def files_saved_since(self, _intent_id):
            return {}

        def exceptions_set_since(self, _intent_id):
            return {}

        @contextmanager
        def claim_unfinished_intent(self, intent_id, **_kwargs):
            yield dict(prepared, id=intent_id)

    def reconcile(_runtime, _repository, claimed):
        return reconcile_tag_edit_intents(
            [claimed],
            read_physical_values=lambda _path, _fields: {"year": "2000"},
            restore_physical_values=lambda *_args: pytest.fail("old files are not rewritten"),
            persist_resolution=lambda **kwargs: resolved.append(kwargs["status"]),
            mark_recovery_failed=lambda *_args: pytest.fail("recovery must not fail"),
        )

    monkeypatch.setattr(tag_edit_intents_postgres, "PostgresTagEditIntentRepository", Repository)
    monkeypatch.setattr(library_roots, "library_root_cache_identity", lambda _config: "root")
    monkeypatch.setattr(recovery, "_reconcile_claimed_tag_edit_intent", reconcile)
    summary = tag_edit_catch_up.queue_tag_edit_catch_up({}, "intent-1").result(timeout=10)
    assert summary["rolled_back"] == 1
    assert resolved == ["rolled_back"]


def test_a_catch_up_that_keeps_failing_backs_off_instead_of_retrying_every_half_second(monkeypatch):
    """Sandbox1, 2026-12-07: a save whose file had gone missing failed its catch-up, and every retry started
    over at the first 0.5 s delay, so it ran about twice a second forever. Each retry must wait longer."""
    from music_app.services import tag_edit_catch_up

    attempts = []
    monkeypatch.setattr(tag_edit_catch_up, "_WAITING", {})  # only this test's save is counted
    monkeypatch.setattr(tag_edit_catch_up, "_reconcile_intent", lambda intent_id, *, config: attempts.append(intent_id) or {
        "completed": 0, "rolled_back": 0, "reconciled_external": 0, "failed": 1})
    timers = []

    class Timer:
        def __init__(self, delay, _function):
            timers.append(delay)
            self.daemon = False

        def start(self):
            pass

    monkeypatch.setattr(tag_edit_catch_up.threading, "Timer", Timer)
    clock = [1000.0]
    monkeypatch.setattr(tag_edit_catch_up, "monotonic", lambda: clock[0])
    tag_edit_catch_up.queue_tag_edit_catch_up({}, "missing-file-intent").result(timeout=10)
    for _ in range(6):
        clock[0] += 3600
        assert tag_edit_catch_up.retry_waiting_catch_ups() == 1
        tag_edit_catch_up._EXECUTOR.submit(lambda: None).result(timeout=10)
    assert len(attempts) == 7
    assert timers == list(tag_edit_catch_up._RETRY_DELAYS)
    clock[0] += 30
    assert tag_edit_catch_up.retry_waiting_catch_ups() == 0


@pytest.mark.parametrize("current, kept", [("Interview", True), ("", False)])
def test_recovery_keeps_an_exception_chosen_after_the_stopped_save(monkeypatch, tmp_path, current, kept):
    path = str(tmp_path / "track.mp3")
    entry = {"path": path, "title": "Old", "album": "", "exception_type": current or None}
    written = []

    summary, structural_calls, _generic = run_startup_recovery(
        monkeypatch, tmp_path, file_cache={path: entry},
        changes=[{"path": path, "old_values": {"title": "Old", "exception_type": ""},
                  "requested_values": {"title": "New", "exception_type": "non_album_rarity"}}],
        physical_values={path: {"title": "New"}}, refreshed_entries={path: {"title": "New", "album": ""}},
        exception_updates=written,
    )
    structural_calls[0]["before_commit"](object())

    assert summary["completed"] == 1
    saved = structural_calls[0]["updated_file_entries"][path]
    assert (saved["title"], saved["exception_type"]) == ("New", current if kept else "non_album_rarity")
    assert written == [{} if kept else {path: "non_album_rarity"}]
