from __future__ import annotations

import pytest

from music_app.services.library_settings import save_library_settings_and_start_refresh


def test_save_library_settings_workflow_uses_injected_root_settings_writer():
    seen = []
    library_state: dict[str, object] = {}
    refresh_calls = []
    watcher_root_calls = []

    result = save_library_settings_and_start_refresh(
        {"MUSIC_DIR": "C:\\Music"},
        {"settings": True},
        library_state=library_state,
        start_background_refresh=lambda **kwargs: refresh_calls.append(kwargs),
        build_status_payload=lambda: {"scan_in_progress": True},
        save_root_settings=lambda config, payload: seen.append((config, payload)) or {"normalized": True},
        load_root_settings=lambda _config: {},
        replace_watch_roots=lambda roots: watcher_root_calls.append(roots),
    )

    assert seen == [({"MUSIC_DIR": "C:\\Music"}, {"settings": True})]
    assert library_state["last_error"] is None
    # Case 65 (6.5): the save's scan looks up covers only for the albums it adds, never the whole library.
    assert "pending_cover_refresh_after_scan" not in library_state
    assert "pending_cover_refresh_force_search" not in library_state
    assert refresh_calls == [{"force": True, "scan_mode": "library_settings_update"}]
    assert watcher_root_calls == [[]]
    assert result == {
        "settings": {"normalized": True},
        "status": {"scan_in_progress": True},
        "refresh_started": True,
        "refresh_queued": False,
    }


def test_save_library_settings_replaces_live_watcher_roots_before_refresh():
    sequence = []
    normalized = {
        "main_library_roots": [{"id": "main", "path": "C:\\Music"}],
        "hoarding_library_roots": [{"id": "hoard", "path": "D:\\Hoard"}],
        "new_arrivals_roots": [{"id": "new", "path": "E:\\Incoming"}],
    }

    save_library_settings_and_start_refresh(
        {},
        normalized,
        library_state={},
        start_background_refresh=lambda **kwargs: sequence.append(("refresh", kwargs)),
        build_status_payload=lambda: {},
        save_root_settings=lambda _config, _payload: normalized,
        load_root_settings=lambda _config: {},
        replace_watch_roots=lambda roots: sequence.append(("watch", roots)),
    )

    assert sequence == [
        (
            "watch",
            [
                {"id": "main", "path": "C:\\Music", "category": "main_library_roots"},
                {"id": "hoard", "path": "D:\\Hoard", "category": "hoarding_library_roots"},
                {"id": "new", "path": "E:\\Incoming", "category": "new_arrivals_roots"},
            ],
        ),
        ("refresh", {"force": True, "scan_mode": "library_settings_update"}),
    ]


def test_saved_settings_still_refresh_when_watcher_attachment_fails(caplog):
    sequence = []
    state = {}
    normalized = {"main_library_roots": [{"id": "new", "path": "C:/Music"}]}

    def replace(_roots):
        sequence.append("attach")
        raise OSError("private native watch path")

    result = save_library_settings_and_start_refresh(
        {}, normalized, library_state=state,
        save_root_settings=lambda *_args: sequence.append("persist") or normalized,
        load_root_settings=lambda _config: {},
        replace_watch_roots=replace,
        start_background_refresh=lambda **_kwargs: sequence.append("refresh"),
        build_status_payload=lambda: {"scan_in_progress": True},
    )
    assert sequence == ["persist", "attach", "refresh"]
    assert result["settings"] == normalized
    assert result["refresh_started"] is True
    assert result["watcher_warning"] == "Automatic library updates are unavailable. Run Full Rescan after library changes."
    assert "private native" not in str(result)
    assert "private native" not in caplog.text
    assert "OSError" in caplog.text


@pytest.mark.parametrize("roots_changed", [True, False])
def test_save_library_settings_during_a_scan_saves_and_queues_one_reconcile_only_for_changed_roots(roots_changed):
    seen = []
    queued = []
    library_state = {"scan_in_progress": True, "last_error": "shown", "pending_cover_refresh_after_scan": False}

    result = save_library_settings_and_start_refresh(
        {},
        {"settings": True},
        library_state=library_state,
        start_background_refresh=lambda **kwargs: pytest.fail("a running scan is never started again"),
        build_status_payload=lambda: {},
        save_root_settings=lambda config, payload: seen.append((config, payload)) or {"roots": "after" if roots_changed else "before"},
        load_root_settings=lambda _config: {"roots": "before"},
        load_root_identity=lambda _config: "roots-after",
        queue_root_change_scan=lambda identity: queued.append(identity) or True,
    )

    assert seen == [({}, {"settings": True})]
    assert queued == (["roots-after"] if roots_changed else [])
    assert (result["refresh_started"], result["refresh_queued"]) == (False, roots_changed)
    assert library_state == {"scan_in_progress": True, "last_error": "shown", "pending_cover_refresh_after_scan": False}


def test_save_library_settings_starts_the_reconcile_when_the_scan_ended_during_the_save():
    started = []
    library_state = {"scan_in_progress": True}

    def save(_config, _payload):
        library_state["scan_in_progress"] = False
        return {"roots": "after"}

    result = save_library_settings_and_start_refresh(
        {},
        {},
        library_state=library_state,
        start_background_refresh=lambda **kwargs: started.append(kwargs),
        build_status_payload=lambda: {},
        save_root_settings=save,
        load_root_settings=lambda _config: {"roots": "before"},
        load_root_identity=lambda _config: "roots-after",
        queue_root_change_scan=lambda _identity: False,
    )

    assert started == [{"force": True, "scan_mode": "library_settings_update"}]
    assert (result["refresh_started"], result["refresh_queued"]) == (True, False)
    assert "pending_cover_refresh_after_scan" not in library_state, "no whole-library cover refresh (case 65)"


def test_a_save_without_the_corrections_mode_keeps_the_stored_mode_and_starts_no_scan_for_the_same_roots():
    stored = {"main_library_roots": [{"id": "main", "path": "C:/Music"}], "metadata_corrections": "write_tags"}
    saved = []

    result = save_library_settings_and_start_refresh(
        {},
        {"main_library_roots": [{"id": "main", "path": "C:/Music"}]},
        library_state={},
        start_background_refresh=lambda **_kwargs: pytest.fail("the same roots need no scan"),
        build_status_payload=lambda: {},
        save_root_settings=lambda _config, payload: saved.append(payload) or dict(payload),
        load_root_settings=lambda _config: stored,
        load_root_identity=lambda _config: pytest.fail("no scan is queued for the same roots"),
    )

    assert saved == [stored]
    assert result["settings"]["metadata_corrections"] == "write_tags"
    assert (result["refresh_started"], result["refresh_queued"]) == (False, False)


def _roots(**categories):
    return {category: [{"id": root_id, "path": path} for root_id, path in roots] for category, roots in categories.items()}


def test_a_root_change_indexes_only_the_added_and_removed_roots():
    # Owner, 2026-12-01: "Yes, only changed folders". No full scan starts.
    previous = _roots(main_library_roots=[("main", "C:/Music")], hoarding_library_roots=[("old", "C:/Old")])
    saved = _roots(main_library_roots=[("main", "C:/Music")], hoarding_library_roots=[("hoard", "C:/Hoard")],
                   new_arrivals_roots=[("arrivals", "C:/Arrivals")])
    refresh_calls, reconciled = [], []

    result = save_library_settings_and_start_refresh(
        {}, {"settings": True}, library_state={},
        start_background_refresh=lambda **kwargs: refresh_calls.append(kwargs),
        build_status_payload=lambda: {},
        save_root_settings=lambda _config, _payload: saved,
        load_root_settings=lambda _config: previous,
        reconcile_root_changes=lambda added, removed: reconciled.append((added, removed)) or True,
    )

    assert refresh_calls == []
    assert reconciled == [(
        [{"id": "hoard", "path": "C:/Hoard", "category": "hoarding_library_roots"},
         {"id": "arrivals", "path": "C:/Arrivals", "category": "new_arrivals_roots"}],
        [{"id": "old", "path": "C:/Old", "category": "hoarding_library_roots"}],
    )]
    assert result["refresh_started"] is False and result["roots_reconciling"] is True


def test_a_moved_root_path_is_indexed_as_a_changed_root_and_an_unchanged_save_indexes_nothing():
    previous = _roots(main_library_roots=[("main", "C:/Music")])
    moved = _roots(main_library_roots=[("main", "D:/Music")])
    reconciled = []

    def save(settings_before, settings_after):
        return save_library_settings_and_start_refresh(
            {}, {"settings": True}, library_state={}, start_background_refresh=lambda **_kwargs: None,
            build_status_payload=lambda: {}, save_root_settings=lambda _config, _payload: settings_after,
            load_root_settings=lambda _config: settings_before,
            reconcile_root_changes=lambda added, removed: reconciled.append((added, removed)) or True,
        )

    save(previous, moved)
    assert reconciled == [([{"id": "main", "path": "D:/Music", "category": "main_library_roots"}],
                           [{"id": "main", "path": "C:/Music", "category": "main_library_roots"}])]
    assert "roots_reconciling" not in save(previous, previous)
    assert len(reconciled) == 1
