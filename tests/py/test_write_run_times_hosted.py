"""Evidence only, never merged: what linking a write to its run costs, with and without it in turns on one database."""
from __future__ import annotations

import asyncio
import os
import statistics
import time

import pytest

from music_app.services.musicbrainz_history_undo import record_write_rows
from music_app.services.musicbrainz_write_runs import WriteRun
from tests.py.test_edits_always_save_rows_postgres import _rows, edit_route  # noqa: F401 (live fixture)
from tests.py.test_musicbrainz_release_identity_postgres import NOW
from tests.py.test_write_run_undo_postgres import ALBUM, SECOND_ALBUM, run  # noqa: F401 (live fixture)

pytestmark = pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="Runs on a hosted runner only.")


def _told(capsys, name, times):
    with capsys.disabled():
        for label, taken in times.items():
            print(f"[write-run-times] {name} {label}: median {statistics.median(taken):.2f} ms,"
                  f" lowest {min(taken):.2f}, highest {max(taken):.2f}, {len(taken)} times", flush=True)


def test_the_statement_that_records_a_writes_rows(run, capsys):  # noqa: F811
    rows = run.due(ALBUM)
    [track] = _rows(run.route.setup_url, "select track_id from library.local_track_files where private_path = %s",
                    (run.songs[0],))
    linked = WriteRun(account_id=None, origin="request", started_at=NOW)
    times = {"without": [], "with": []}
    for number in range(400):
        for label in ("without", "with") if number % 2 else ("with", "without"):
            stored = {"linked": linked.params(run.library["id"], [
                linked.write(f"tags:{number + 10_000}", changes=len(rows), album_key="k")])} if label == "with" else {}
            began = time.perf_counter()
            record_write_rows(run.route.config, library_id=run.library["id"], rows=rows, album_key=run.keys[ALBUM],
                              undo_ref=f"tags:{number + (10_000 if label == 'with' else 50_000)}",
                              files={place: ([track["track_id"]], ["title"]) for place in range(len(rows))}, **stored)
            times[label].append((time.perf_counter() - began) * 1000)
    assert _rows(run.route.setup_url, "select count(*) as n from library.musicbrainz_write_run_writes")[0]["n"] == 400
    _told(capsys, "the rows of one album's write", times)


def test_the_start_and_the_whole_of_a_write(run, capsys, monkeypatch):  # noqa: F811
    from music_app.routes import musicbrainz_corrections_writer_asgi as writer_module

    real, starts, wholes = writer_module.WriteRun, {"without": [], "with": []}, {"without": [], "with": []}
    in_order = []
    # The first turn is not measured: it pays for what the app does only once.
    for number in range(-1, 8):
        for label in ("without", "with") if number % 2 else ("with", "without"):
            monkeypatch.setattr(writer_module, "WriteRun", real if label == "with" else lambda **_run: None)
            by, first = run.writer(), []
            if label == "without":
                async def no_end(_run):
                    return None
                monkeypatch.setattr(by, "_end_run", no_end)
            write_album = by._write_album

            async def noted(*args):
                first.append(time.perf_counter())
                return await write_album(*args)

            monkeypatch.setattr(by, "_write_album", noted)
            rows = run.due(ALBUM, SECOND_ALBUM)
            began = time.perf_counter()
            run.write(rows, by=by)
            taken = (time.perf_counter() - began) * 1000
            in_order.append(f"{'not measured, ' if number < 0 else ''}{label} {taken:.0f}")
            if number >= 0:
                wholes[label].append(taken)
                starts[label].append((first[0] - began) * 1000)
            # Back to where it was, for the next turn.
            from music_app.services.musicbrainz_history_undo import HistoryUndo
            refs = [entry["undo_ref"] for entry in run.entries("musicbrainz_correction")][-2:]
            for ref in refs:
                assert asyncio.run(HistoryUndo(run.route.config, write_tags=by.put_back_tags).undo(
                    ref, actor_account_id=None)) == {"undone": True}
            with_rows = [{key: row[key] for key in ("album_key", "field", "disc_number", "track_number", "current_value",
                                                    "proposed_value")} for row in rows]
            run.repository.decide(decision="redo", from_states=("undone",), actor_account_id=None, observed_at=NOW, rows=with_rows)
            run.repository.refresh(observed_at=NOW)
    _told(capsys, "the start of a write", starts)
    _told(capsys, "a write of two albums, real files", wholes)
    with capsys.disabled():
        print(f"[write-run-times] in order, ms: {'; '.join(in_order)}", flush=True)
