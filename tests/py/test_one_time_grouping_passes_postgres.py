"""The one-time grouping passes on real isolated PostgreSQL (0464): the worker's run does regroup, carry, copy
labels and bonus joins in that order, each batch committed with its resume point, so a run stopped inside any pass resumes there;
once all are ready nothing is pending, and a pass whose version is older runs once more."""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

_BATCH_LINES = ("Regrouped ", "Carried over ", "Checked ")


def _rows(connection):
    return {row["pass"]: (row["status"], int(row["done"])) for row in connection.execute(
        "select pass, status, done from library.one_time_grouping_passes").fetchall()}


def test_live_the_passes_run_in_order_resume_inside_each_and_then_stay_done(watcher_repair_inventory):
    from music_app.services import album_regroup_backfill
    from music_app.services import one_time_grouping_passes as passes

    fixture = watcher_repair_inventory
    entries = []
    for number in range(1, 4):
        entry = fixture.entry(f"Corran Vale/Brightwater/{number:02}.flac", album="Brightwater")
        entry.update(title=f"Brightwater song {number}", track_number=number, duration_seconds=180 + number)
        entries.append(entry)
    fixture.seed(*entries)
    lines: list[str] = []
    started_at = [0]

    def batches():
        return sum(line.startswith(_BATCH_LINES) for line in lines)

    def one_batch():
        # Stops right after this run's first committed batch: the next run starts inside the same pass.
        return batches() > started_at[0]

    def run(**options):
        started_at[0] = batches()
        return passes.run_passes(fixture.config, connection, report=lines.append, **options)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        albums = connection.execute("select count(*) as n from library.local_albums").fetchone()["n"]
        assert passes.pending_passes(connection) == ["regroup", "carry", "copy_labels", "bonus_joins"]
        assert run(stopped=one_batch) is False
        assert _rows(connection) == {"regroup": ("building", albums)}, "stopped inside regroup, its batch committed"
        assert run(stopped=one_batch) is False
        assert _rows(connection) == {"regroup": ("ready", albums), "carry": ("building", albums)}
        assert run(stopped=one_batch) is True
        assert _rows(connection) == {"regroup": ("ready", albums), "carry": ("ready", albums),
                                     "copy_labels": ("ready", 0), "bonus_joins": ("ready", 0)}
        assert passes.pending_passes(connection) == [], "all ready: the next start queues nothing"

        connection.execute("update library.one_time_grouping_passes set version = %s where pass = 'regroup'",
                           (album_regroup_backfill.VERSION - 1,))
        connection.commit()
        assert passes.pending_passes(connection) == ["regroup"], "an older version runs once more"
        assert run() is True
        assert _rows(connection)["regroup"] == ("ready", albums)
    assert [line for line in lines if line.startswith(_BATCH_LINES)] == [
        f"Regrouped {albums} of {albums} albums (0 changed in this batch)",
        f"Carried over {albums} of {albums} albums (0 parts took something in this batch)",
        f"Regrouped {albums} of {albums} albums (0 changed in this batch)"]
