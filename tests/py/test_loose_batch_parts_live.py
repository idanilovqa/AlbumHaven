"""Evidence only, never merged: what each part of a loose batch of Approve all costs, and of a folder's decision."""

from __future__ import annotations

import statistics
import time

from psycopg import Rollback

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_loose_times_warm_live import NOW, TRACK_BATCH, _Kept, _seed, _with_artists

TRIES = 30
# The parts of the statement, by the name each has in it.
PARTS = ("page", "listed", "wanted", "taken", "busy", "held", "written", "counted")


def _parts(document):
    """The milliseconds until each part's last row, with what it waited for of the parts before it; the whole one's."""
    plan, found = document[0]["Plan"], {}

    def walk(node):
        name = node.get("Subplan Name", "")
        if name.startswith("CTE "):
            found[name[4:]] = node["Actual Total Time"]
        for part in node.get("Plans", ()):
            walk(part)

    walk(plan)
    triggers = sum(trigger["Time"] for trigger in document[0].get("Triggers", ()))
    return {**found, "triggers": triggers, "planning": document[0]["Planning Time"], "whole": document[0]["Execution Time"]}


def test_live_the_parts_of_a_loose_batch(watcher_repair_inventory, monkeypatch, capsys):
    from music_app.services import loose_track_states
    from music_app.services.musicbrainz_correction_decision_runs import MusicBrainzCorrectionDecisionRuns

    fixture, asked = watcher_repair_inventory, {}
    _seed(fixture, *["review"] * (3 * TRACK_BATCH))
    _with_artists(fixture)
    write_many = loose_track_states.write_many

    def heard(connection, statement, params, **how):
        asked.update(statement=statement, params=params)
        return write_many(connection, statement, params, **how)

    monkeypatch.setattr(loose_track_states, "write_many", heard)
    kept, lines = _Kept(), []
    try:
        runs = MusicBrainzCorrectionDecisionRuns(fixture.config, connect=kept)
        assert runs.start(action="approve", sections=["review"], actor_account_id=None, observed_at=NOW) is not None
        assert runs.decide_next(observed_at=NOW) == (True, 0, None)
        assert runs.decide_next(observed_at=NOW)[1] == 2 * TRACK_BATCH
    finally:
        kept.close()
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("select 1")
        params = {**asked["params"], "after": asked["params"]["after"] or 0}
        # The same page each time, undecided again by the rollback; the first five are not counted, as they warm up.
        connection.execute("update library.local_track_musicbrainz_corrections set decision = null, decided_at = null")
        connection.commit()
        taken = []
        for _try in range(TRIES + 5):
            with connection.transaction() as tried:
                connection.execute("select set_config('album_haven.loose_counts', 'statement', true)")
                (answer,) = connection.execute("explain (analyze, format json) " + asked["statement"], params).fetchone().values()
                taken.append(_parts(answer))
                raise Rollback(tried)
        for part in (*PARTS, "triggers", "planning", "whole"):
            if part in taken[-1]:
                lines.append(f"explained, {part}: {statistics.median(times[part] for times in taken[5:]):.3f}")

        def each(name, call):
            times = []
            for _try in range(200):
                started = time.perf_counter()
                call()
                times.append(time.perf_counter() - started)
            lines.append(f"{name}: {statistics.median(times) * 1000:.3f}")

        def savepoint():
            with connection.transaction():
                pass

        def pipeline():
            with connection.pipeline():
                connection.execute("select 1")

        connection.execute("select 1")
        each("one trip", lambda: connection.execute("select 1").fetchall())
        each("a savepoint and its release, two trips", savepoint)
        each("one statement in a pipeline of its own", pipeline)
    assert "wanted as materialized" in asked["statement"]
    with capsys.disabled():
        print("".join(f"\n[loose-parts] {line} ms" for line in lines), flush=True)
