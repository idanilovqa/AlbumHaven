"""A watcher or scan pass that marks a selected file missing before the save arrives (2026-12-08, FTC-TAGS-044).

The save used to be refused ("These tracks are no longer in the library"). A file still gone now reaches the
writer with its last-known entry and fails as missing, counted and named; a file back on disk is given one settle
pause, one wait for the watcher's publication and one re-read, so a drop-and-re-add does not refuse the save."""
from __future__ import annotations

import pytest

from music_app.routes import api_wave_a_asgi_routes as routes


class Repository:
    """The library inventory: active rows, rows marked missing, and a watcher pass that may re-add the missing
    ones by the time a publication wait returns."""

    def __init__(self, *, active=(), missing=(), readds_on_publication=False):
        self.active = {path: {"path": path, "album": "Active"} for path in active}
        self.missing = {path: {"path": path, "album": "Last known"} for path in missing}
        self.readds_on_publication = readds_on_publication
        self.reads: list[tuple[frozenset[str], bool]] = []
        self.waits: list[float] = []

    def build_album_payloads_by_track_paths(self, _paths):
        return []

    def build_track_file_entries_by_paths(self, paths, *, missing=False):
        self.reads.append((frozenset(paths), missing))
        source = self.missing if missing else self.active
        return {path: dict(source[path]) for path in paths if path in source}

    def wait_for_inventory_publication(self, *, timeout_seconds):
        self.waits.append(timeout_seconds)
        if self.readds_on_publication and len(self.waits) > 1:  # the save's own publication wait comes first
            for path in list(self.missing):
                self.active[path] = {"path": path, "album": "Re-added"}
                del self.missing[path]
        return True


def _edit_state(monkeypatch, repository, paths, *, wait_seconds=2.0, update=None):
    from music_app.services import scan_cache_persistence

    monkeypatch.setattr(routes, "PostgresLibraryBrowseRepository", lambda _config: repository)
    monkeypatch.setattr(routes, "_library_state", lambda _request: {"file_cache": {}})
    monkeypatch.setattr(routes, "_app_config", lambda _request: {})
    monkeypatch.setattr(scan_cache_persistence, "edit_save_lock_wait_seconds", lambda _config: wait_seconds)
    payload = {
        "album": {"name": "Album", "tracks": [{"path": path, "title": f"Song {index}"}
                                              for index, path in enumerate(paths)]},
        "updates": {path: dict(update or {"year": "2001"}) for path in paths},
    }
    return routes._postgres_exception_only_edit_state(object(), payload)


def test_a_file_cut_before_the_save_reaches_the_writer_instead_of_being_refused(monkeypatch, tmp_path):
    kept = str(tmp_path / "01 kept.mp3")
    cut = str(tmp_path / "02 cut.mp3")
    (tmp_path / "01 kept.mp3").write_bytes(b"mp3")
    repository = Repository(active=[kept], missing=[cut])

    state = _edit_state(monkeypatch, repository, [kept, cut])

    assert state["file_cache"][cut]["album"] == "Last known"
    assert state["file_cache"][kept]["album"] == "Active"


def test_a_file_a_pass_dropped_and_re_adds_is_saved_with_its_re_added_entry(monkeypatch, tmp_path):
    returning = tmp_path / "03 returning.mp3"
    returning.write_bytes(b"mp3")
    repository = Repository(missing=[str(returning)], readds_on_publication=True)
    sleeps: list[float] = []
    monkeypatch.setattr(routes, "_marked_missing_sleep", sleeps.append)

    state = _edit_state(monkeypatch, repository, [str(returning)])

    assert state["file_cache"][str(returning)]["album"] == "Re-added"
    assert sleeps == [routes._WATCHER_SETTLE_SECONDS]


@pytest.mark.parametrize("wait_seconds", [0.5, 2.0, 10.0])
def test_a_file_on_disk_that_is_not_re_added_costs_a_fixed_number_of_reads_whatever_the_wait(
        monkeypatch, tmp_path, wait_seconds):
    stuck = tmp_path / "04 stuck.mp3"
    stuck.write_bytes(b"mp3")
    repository = Repository(missing=[str(stuck)])
    sleeps: list[float] = []
    monkeypatch.setattr(routes, "_marked_missing_sleep", sleeps.append)

    with pytest.raises(routes.EditTagsTracksNotInLibrary, match="Song 0"):
        _edit_state(monkeypatch, repository, [str(stuck)], wait_seconds=wait_seconds)

    assert sleeps == [min(routes._WATCHER_SETTLE_SECONDS, wait_seconds)]
    # The selection, its re-read after the save's publication wait, the missing rows, one re-read: no polling.
    assert repository.reads == [
        (frozenset({str(stuck)}), False), (frozenset({str(stuck)}), False),
        (frozenset({str(stuck)}), True), (frozenset({str(stuck)}), False),
    ]
    assert repository.waits == [wait_seconds, wait_seconds]


def test_a_track_the_library_never_held_keeps_the_named_refusal(monkeypatch, tmp_path):
    repository = Repository()

    with pytest.raises(routes.EditTagsTracksNotInLibrary, match="Song 0"):
        _edit_state(monkeypatch, repository, [str(tmp_path / "05 unknown.mp3")])


def test_an_exception_only_edit_of_a_cut_file_is_not_saved_against_its_last_known_row(monkeypatch, tmp_path):
    """No media write means no writer to fail it, so a gone file stays a batch error (owner design, 2026-08-13)."""
    cut = str(tmp_path / "06 cut.mp3")
    repository = Repository(missing=[cut])

    with pytest.raises(routes.EditTagsTracksNotInLibrary, match="Song 0"):
        _edit_state(monkeypatch, repository, [cut], update={"exception_type": "Non-album rarity"})
