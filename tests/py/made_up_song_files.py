"""Tag saves of songs that exist only by their path, with a stand-in for the tag writer.

A save reads what each file holds before it writes, and a failed one gives it back. For made-up songs the library's
entry says what the file held, and the test's own writer puts it back, so the test sees that write like any other.
"""
from __future__ import annotations

from music_app.services import edit_workflows
from music_app.services.held_tags import HeldTags


def _shown(entry, field) -> str:
    return str((entry.get("release_date") or entry.get("year") if field == "year" else entry.get(field)) or "")


def use_made_up_song_files(monkeypatch) -> None:
    held: dict[str, dict[str, str]] = {}
    workers = []
    write_media_tags, run_edit_jobs = edit_workflows._write_media_tags, edit_workflows._run_edit_jobs

    def read(repair_jobs, _workers, meanwhile=None):
        if meanwhile is not None:
            meanwhile()
        held.update({path: {field: _shown(entry, field) for field in repairs} for path, entry, repairs in repair_jobs})
        return edit_workflows.HeldTagsByPath(
            {path: HeldTags({}, dict(repairs)) for path, _entry, repairs in repair_jobs})

    def write(apply_repairs_worker, *args):
        workers.append(apply_repairs_worker)
        return write_media_tags(apply_repairs_worker, *args)

    def put_back(path, _held):
        _path, changed, fields = workers[-1](path, held[path])
        if not changed or set(fields) != set(held[path]):
            raise RuntimeError(f"{path} was not put back")

    def run(**options):
        return run_edit_jobs(**{"held_tags": read(options["repair_jobs"], 1), **options})

    monkeypatch.setattr(edit_workflows, "read_held_tags", read)
    monkeypatch.setattr(edit_workflows, "_write_media_tags", write)
    monkeypatch.setattr(edit_workflows, "put_back_tags_worker", put_back)
    monkeypatch.setattr(edit_workflows, "_run_edit_jobs", run)
