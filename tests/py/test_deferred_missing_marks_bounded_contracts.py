"""A full scan's deferred missing marks (deferred_missing_marks.run) do bounded work per batch (BI-07, BI-08).

Every batch runs the same statements, and probes the disk once per folder and root it names, never per file;
a library with many more missing files only runs more batches.
"""
from __future__ import annotations

from datetime import datetime, timezone

from music_app.services import deferred_missing_marks, library_reachability
from music_app.services.scan_cache_persistence import mark_deferred_missing_batch
from tests.py.bounded_interactions import OperationCounts, _checked_in_entries, measure_scale_pair

INTERACTION = "py:services/deferred_missing_marks.py#run"
FILES_PER_FOLDER = 10


class _Rows:
    def fetchall(self):
        return []

    def fetchone(self):
        return None


class _CountingConnection:
    def __init__(self, counts):
        self.counts = counts

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.counts.transactions += 1
        return False

    def execute(self, *_args, **_kwargs):
        self.counts.sql_statements += 1
        return _Rows()


def test_each_deferred_batch_runs_flat_statements_and_probes_each_folder_once(monkeypatch, tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    probes = []
    readable = library_reachability.folder_is_readable
    monkeypatch.setattr(library_reachability, "folder_is_readable", lambda path: probes.append(str(path)) or readable(path))

    def run(files):
        counts, worst = OperationCounts(), OperationCounts()
        job = deferred_missing_marks.MissingMarkJob(
            candidates=tuple({"id": index, "private_path": str(root / f"folder-{index // FILES_PER_FOLDER}" / f"{index}.flac"),
                              "root_id": "root", "root_path": str(root)} for index in range(files)),
            unreachable_root_ids=(), unreachable_paths=(), published_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        )

        def counted_batch(connection, batch, marked_job):
            before_sql, before_probes = counts.sql_statements, len(probes)
            mark_deferred_missing_batch(connection, batch, marked_job)
            worst.sql_statements = max(worst.sql_statements, counts.sql_statements - before_sql)
            folders = len({row["private_path"].rsplit("\\", 1)[0].rsplit("/", 1)[0] for row in batch})
            # A folder (and its root) is probed at most once per batch, never once per file.
            assert len(probes) - before_probes <= 2 * folders + 1
            worst.stat_calls = max(worst.stat_calls, len(probes) - before_probes)

        monkeypatch.setattr(deferred_missing_marks, "BATCH_FILES", 50)
        done = deferred_missing_marks.run(job, connect=lambda: _CountingConnection(counts), mark_batch=counted_batch,
                                          stop=lambda: False, step_aside=lambda: None)
        assert done["files"] == files and counts.transactions == done["batches"]
        return worst

    entry = _checked_in_entries()[INTERACTION]
    measure_scale_pair(
        interaction_id=INTERACTION,
        small=entry["cardinalities"]["small"],
        large=entry["cardinalities"]["production"],
        run=run,
        budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )
