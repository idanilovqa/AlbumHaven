"""The one-time grouping passes' start (one_time_grouping_passes): a library whose passes are all ready at their
current versions costs one keyed read and queues nothing; a pass of an older version, or not yet run, is pending,
in the order regroup, carry, copy labels; switched off, the start reads nothing."""
from __future__ import annotations

import pytest

from music_app.services import one_time_grouping_passes as passes


class Connection:
    def __init__(self, ready):
        self.ready = ready
        self.statements = []

    def execute(self, sql, params=None):
        self.statements.append(" ".join(sql.split()))
        rows = ([{"library_id": 7}] if "from app.bootstrap_owners" in sql
                else [{"pass": name, "version": version} for name, version in self.ready])
        return type("Rows", (), {"fetchone": lambda _self: rows[0] if rows else None,
                                 "fetchall": lambda _self: list(rows)})()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _current():
    return [(name, version) for name, version in passes._versions().items()]


def test_all_ready_at_their_versions_is_nothing_pending_and_queues_nothing(monkeypatch):
    connection = Connection(_current())
    assert passes.pending_passes(connection) == []
    assert len(connection.statements) == 2, "the library and its ready passes: two keyed reads"

    import music_app.worker as worker

    monkeypatch.setattr(worker, "enqueue", lambda *_a, **_k: pytest.fail("nothing pending: nothing queued"))
    runner = passes.GroupingPasses({"ALBUM_HAVEN_APP_DATABASE_URL": "x", passes.ENABLED_KEY: "1"},
                                   connect=lambda _url: Connection(_current()))
    runner.start()
    assert runner._thread is None


def test_a_pass_of_an_older_version_or_not_yet_run_is_pending_in_order():
    versions = dict(_current())
    connection = Connection([("regroup", versions["regroup"] - 1), ("copy_labels", versions["copy_labels"])])
    assert passes.pending_passes(connection) == ["regroup", "carry"]


def test_switched_off_the_start_reads_nothing():
    runner = passes.GroupingPasses({"ALBUM_HAVEN_APP_DATABASE_URL": "x", passes.ENABLED_KEY: "0"},
                                   connect=lambda _url: pytest.fail("off: no connection"))
    runner.start()


def test_a_pass_that_stops_ends_the_run_and_later_passes_wait(monkeypatch):
    from music_app.services import album_copy_label_pass, album_part_carry_over, album_regroup_backfill

    ran = []

    class Commits(Connection):
        def commit(self):
            pass

    monkeypatch.setattr(album_regroup_backfill, "apply", lambda *_a, **_k: ran.append("regroup") or {"ready": True})
    monkeypatch.setattr(album_part_carry_over, "carry_pass", lambda *_a, **_k: ran.append("carry") or {"ready": False})
    monkeypatch.setattr(album_copy_label_pass, "apply", lambda *_a, **_k: pytest.fail("waits for carry"))
    assert passes.run_passes({}, Commits([]), report=lambda _line: None) is False
    assert ran == ["regroup", "carry"]
