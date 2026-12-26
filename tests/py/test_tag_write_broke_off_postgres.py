"""A tag write that breaks off, through the real save route and Postgres: neither the reconciliation that follows a
failed save nor the one at the next start writes into that file or closes its record."""
from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

from tests.py.test_edits_always_save_rows_postgres import (  # noqa: F401 (live fixture)
    ALBUM, _post_edit, _rows, edit_route,
)
from tests.py.test_edits_always_save_verified_postgres import _file_album, _until

BROKE_OFF = "the app could not finish writing the file"


def _records(route):
    return _rows(route.setup_url, "select id::text, status, changes from library.tag_edit_intents")


def test_live_a_file_whose_write_broke_off_is_written_by_nobody_again(edit_route, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services import tag_edit_catch_up
    from music_app.services.tag_edit_recovery import reconcile_unfinished_tag_edit_intents_on_startup

    paths = list(edit_route.entries)
    broken, write = paths[1], routes._apply_repairs_worker

    def write_or_break_off(path, values):
        result = write(path, values)
        if str(path) == broken:
            with open(path, "ab") as media:
                media.write(b"moved audio")
            error = RuntimeError("the drive went away")
            error.tag_write_step, error.file_unchanged = "save", False
            raise error
        return result

    monkeypatch.setattr(routes, "_apply_repairs_worker", write_or_break_off)
    reconciled = []
    reconcile = tag_edit_catch_up._reconcile_intent
    monkeypatch.setattr(tag_edit_catch_up, "_reconcile_intent", lambda *args, **kwargs: (
        lambda summary: reconciled.append(summary) or summary)(reconcile(*args, **kwargs)))

    status, payload, _elapsed = _post_edit(edit_route, {path: {"album": "Moved Album"} for path in paths})

    assert (status, payload["edit_outcome"], payload["failure_stage"]) == (500, "recovery_pending", "media_unfinished")
    left_as = Path(broken).read_bytes()
    assert _until(lambda: reconciled) is not None, "the reconciliation after the failed save never ran"
    monkeypatch.setattr(routes, "_apply_repairs_worker", write)
    runtime = SimpleNamespace(config=edit_route.config, logger=logging.getLogger(__name__))

    for summary in (reconciled[0], reconcile_unfinished_tag_edit_intents_on_startup(runtime)):
        assert summary["left_alone"] == 1 and not summary["rolled_back"] and not summary["completed"], summary
        assert Path(broken).read_bytes() == left_as, "old tags were written into a file whose write broke off"
        (record,) = _records(edit_route)
        assert record["status"] not in {"completed", "rolled_back", "reconciled_external"}
        assert {change["path"]: change.get("left_alone") for change in record["changes"]}[broken] == BROKE_OFF
    assert [_file_album(path) for path in (paths[0], paths[2])] == [ALBUM, ALBUM]


def test_live_the_record_tells_begun_writes_until_the_save_has_settled_its_files(edit_route):
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository

    repository = PostgresTagEditIntentRepository(edit_route.config)
    changes = [{"path": f"X:/fictional/{name}.mp3", "old_values": {"title": "Old"}, "requested_values": {"title": "New"},
                "file_before": [1234, 1790000000.1234567]} for name in ("one", "two", "three")]
    first, second, third = (change["path"] for change in changes)

    def prepared():
        return repository.prepare_intent(library_root_identity="fictional", changes=changes)

    def record(intent_id):
        return next(row for row in _records(edit_route) if row["id"] == intent_id)

    verified = prepared()
    assert record(verified)["changes"] == changes
    repository.mark_files_verified(verified)
    repository.mark_recovery_failed(verified, "the library was busy")
    assert not any("file_before" in change for change in record(verified)["changes"])

    stopped = prepared()
    repository.mark_recovery_failed(stopped, "a file was held", unsaved_paths=[third])
    assert [change["file_before"] for change in record(stopped)["changes"]] == [changes[0]["file_before"]] * 2
    repository.leave_files_alone(stopped, {second: BROKE_OFF})
    kept = record(stopped)
    assert kept["status"] == "recovery_failed"
    assert [(change["path"], change["left_alone"]) for change in kept["changes"]] == [(second, BROKE_OFF)]

    failed = prepared()
    repository.settle_failed_save(failed, left_alone={first: BROKE_OFF})
    settled = record(failed)
    assert settled["status"] == "prepared" and not any("file_before" in change for change in settled["changes"])
    assert [change.get("left_alone") for change in settled["changes"]] == [BROKE_OFF, None, None]
