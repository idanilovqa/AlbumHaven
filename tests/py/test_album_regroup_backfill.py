"""The one-time regroup backfill (migration 0444): keyed batches by album id, a resume point committed with each
batch, a 'ready' marker at the end, the folder rule of album_separation_postgres, and matching queued again
for the albums it changes only. The dry run lists how each album would split and writes nothing."""
from __future__ import annotations

import pytest

from music_app.services import album_regroup_backfill as backfill

BASE = "harbor field::tidal atlas"


def _track_rows(*, stored=False):
    """separation_tracks_sql's rows for one family: two folders of one album that hold two different albums."""
    rows = []
    for folder, prefix, count, first_id in (("7/X:/Music/Tidal Atlas (Remaster)", "Remaster", 9, 100),
                                            ("7/X:/Music/Tidal Atlas (Live)", "Live", 10, 200)):
        for number in range(1, count + 1):
            rows.append({"album_key": BASE, "current_key": BASE, "album_id": 5, "track_id": first_id + number,
                         "title": f"{prefix} {number}", "disc_number": 1, "track_number": number,
                         "folder": folder, "stored": stored, "kept": False})
    rows.append({"album_key": "harbor field::low meridian", "current_key": "harbor field::low meridian",
                 "album_id": 6, "track_id": 300, "title": "Song", "disc_number": 1, "track_number": 1,
                 "folder": "7/X:/Music/Low Meridian", "stored": False, "kept": False})
    return rows


class Connection:
    """Answers the backfill's keyed statements from a small library; records every statement and commit."""

    def __init__(self, album_ids, *, state=None, tracks=None):
        self.album_ids = sorted(album_ids)
        self.state = state
        self.tracks = tracks if tracks is not None else _track_rows()
        self.statements: list[tuple[str, dict | None]] = []
        self.commits = 0

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        text = " ".join(sql.split())
        if "from app.bootstrap_owners" in text or text.startswith("select libraries.id"):
            return Rows([{"library_id": 1}])
        if "count(*) as total" in text:
            return Rows([{"total": len(self.album_ids)}])
        if "id > %(after)s" in text:
            after, limit = params["after"], params["limit"]
            return Rows([{"id": i} for i in self.album_ids if i > after][:limit])
        if "with families as" in text:
            return Rows([row for row in self.tracks if row["album_id"] in params["album_ids"]])
        if "from library.album_separation_parts" in text:
            return Rows([])
        if "from library.one_time_grouping_passes where" in text and text.startswith("select"):
            return Rows([dict(self.state)] if self.state else [])
        if text.startswith("insert into library.one_time_grouping_passes"):
            self.state = {"library_id": 1, "pass": params["pass"], "version": params["version"],
                          "status": "building", "resume_after": 0, "done": 0, "changed": 0, "total": params["total"]}
            return Rows([dict(self.state)])
        if "set resume_after" in text:
            done = self.state["done"] + params["done"]
            self.state.update(resume_after=params["resume_after"], done=done, total=max(self.state["total"], done),
                              changed=self.state["changed"] + params["changed"])
            return Rows([dict(self.state)])
        if "set status = 'ready'" in text:
            self.state["status"] = "ready"
            return Rows([])
        if "select id, artist_id from library.local_albums" in text:
            return Rows([{"id": 5, "artist_id": 3}, {"id": 900, "artist_id": 3}])
        if "advisory" in text:
            return Rows([])
        if "relation_projection" in text or "libraries.metadata" in text:
            return Rows([{"library_id": 1}])
        pytest.fail(f"unexpected statement: {text[:120]}")

    def commit(self):
        self.commits += 1


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None


def _writes(connection):
    return [sql for sql, _params in connection.statements
            if " ".join(sql.split()).split(" ", 1)[0].lower() in {"insert", "update", "delete"}]


def test_the_dry_run_lists_how_each_album_would_split_and_writes_nothing():
    connection = Connection([5, 6])
    lines = []
    result = backfill.dry_run(connection, report=lines.append)
    assert [plan["album_id"] for plan in result["changed"]] == [5]
    assert lines[0] == ('album 5 splits into 2 albums: "Tidal Atlas (Live)" (10 tracks); '
                        '"Tidal Atlas (Remaster)" (9 tracks); 10 tracks move')
    assert lines[-1] == "Albums that would change: 1"
    assert _writes(connection) == [] and connection.commits == 0
    assert "X:/Music" not in " ".join(lines), "folder names only, never a path"


def test_the_dry_run_reads_the_library_in_keyed_batches_by_album_id():
    connection = Connection(list(range(1, 8)))
    backfill.dry_run(connection, report=lambda _line: None, batch_albums=3)
    batches = [params["after"] for sql, params in connection.statements if "id > %(after)s" in sql]
    assert batches == [0, 3, 6, 7], "each batch starts after the last album id of the one before"


def test_applying_stores_the_split_publishes_and_queues_only_the_changed_albums_then_marks_ready():
    connection = Connection([5, 6])
    refreshed, published, queued = [], [], []

    def refresh(_connection, library_id, ids, _config):
        refreshed.append(list(ids))
        return (BASE, BASE + "::part::abc") if 5 in ids else ()

    lines = []
    result = backfill.apply(
        connection, {"ALBUM_HAVEN_APP_DATABASE_URL": "x"}, report=lines.append, batch_albums=1,
        refresh=refresh, publish=lambda _c, **values: published.append(values),
        queue=lambda _c, library_id, albums, _now: queued.append(sorted(album["id"] for album in albums)))
    assert refreshed == [[5], [6]], "one keyed batch at a time"
    assert [(values["album_ids"], values["album_keys"]) for values in published] == [
        ([5, 900], [BASE, BASE + "::part::abc"])], "only the batch whose albums changed is published"
    assert queued == [[5, 900]], "matching is queued again for the changed albums only"
    assert connection.state == {"library_id": 1, "pass": "regroup", "version": backfill.VERSION, "status": "ready",
                                "resume_after": 6, "done": 2, "changed": 2, "total": 2}
    assert connection.commits == 3, "each batch commits with its resume point, then the marker"
    assert result == {"done": 2, "total": 2, "changed": 2, "ready": True}
    assert lines[0] == "Regrouped 1 of 2 albums (2 changed in this batch)"


def test_a_stopped_run_resumes_after_its_last_committed_batch():
    connection = Connection([5, 6, 7], state={"library_id": 1, "version": backfill.VERSION, "status": "building",
                                              "pass": "regroup", "resume_after": 5, "done": 1, "changed": 0, "total": 3})
    refreshed = []
    backfill.apply(connection, {}, report=lambda _line: None, batch_albums=1,
                   refresh=lambda _c, _library, ids, _config: refreshed.append(list(ids)) or (),
                   publish=lambda *_a, **_k: pytest.fail("nothing changed"),
                   queue=lambda *_a: pytest.fail("nothing changed"))
    assert refreshed == [[6], [7]]
    assert connection.state["status"] == "ready" and connection.state["done"] == 3


def test_a_ready_backfill_does_nothing_and_an_older_version_starts_again():
    ready = Connection([5], state={"library_id": 1, "version": backfill.VERSION, "status": "ready",
                                   "pass": "regroup", "resume_after": 5, "done": 1, "changed": 0, "total": 1})
    lines = []
    backfill.apply(ready, {}, report=lines.append, refresh=lambda *_a: pytest.fail("ready: no batch"))
    assert lines == ["The regroup backfill already finished; nothing to do."] and _writes(ready) == []

    older = Connection([5], state={"library_id": 1, "version": backfill.VERSION - 1, "status": "ready",
                                   "pass": "regroup", "resume_after": 5, "done": 1, "changed": 0, "total": 1})
    refreshed = []
    backfill.apply(older, {}, report=lambda _line: None, refresh=lambda _c, _l, ids, _config: refreshed.append(ids) or ())
    assert refreshed == [[5]] and older.state["version"] == backfill.VERSION


def test_matching_is_queued_for_the_changed_albums_artists_and_their_artistless_albums_only():
    from datetime import datetime, timezone

    statements = []

    class Recording:
        def execute(self, sql, params=None):
            assert "priority" not in sql, "automatic work never runs at the priority of a started look up"
            assert "musicbrainz_lookup_requests" not in sql, "nor shows a look up card"
            statements.append(params)

    backfill.queue_matching(Recording(), 1, [{"id": 5, "artist_id": 3}, {"id": 900, "artist_id": 3},
                                             {"id": 77, "artist_id": None}], datetime.now(timezone.utc))
    artist, album = statements
    assert artist["local_artist_ids"] == [3] and artist["force"] is True and artist["reason"] == backfill.REASON
    assert album["album_ids"] == [77]


def _script():
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "regroup_albums_once", Path(__file__).resolve().parents[2] / "scripts" / "regroup_albums_once.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


def test_the_script_is_a_dry_run_by_default(monkeypatch):
    script = _script()
    calls = []
    monkeypatch.setattr(backfill, "dry_run", lambda connection, report, config: calls.append("dry"))
    monkeypatch.setattr(backfill, "apply", lambda *a, **k: calls.append("apply"))

    class Open:
        def __enter__(self):
            return object()

        def __exit__(self, *_exc):
            return False

    assert script.main([], config={}, connect=Open) == 0
    assert script.main(["--apply"], config={}, connect=Open) == 0
    assert calls == ["dry", "apply"]


def test_a_batch_the_publication_refuses_stops_the_script_with_a_reason(monkeypatch, capsys):
    script = _script()

    def refused(*_a, **_k):
        raise RuntimeError("Library relation index is not ready.")

    monkeypatch.setattr(backfill, "apply", refused)
    rolled_back = []

    class Open:
        def __enter__(self):
            return type("C", (), {"rollback": lambda self: rolled_back.append(True)})()

        def __exit__(self, *_exc):
            return False

    assert script.main(["--apply"], config={}, connect=Open) == 1
    assert rolled_back == [True]
    assert "Stopped: Library relation index is not ready." in capsys.readouterr().out
