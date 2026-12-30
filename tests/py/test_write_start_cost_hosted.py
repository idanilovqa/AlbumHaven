"""Evidence only, never merged: where the time of a write's start goes. The start's statement of two commits in turns
on one database, beside the read of the first page alone, on a warm connection, each split into planning, running and
commit; then the plan with its buffers and triggers, as it stands and without each foreign key and index."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import types
from pathlib import Path
from statistics import median

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_musicbrainz_loose_track_edits_live import NOW, _seed
from tests.py.test_musicbrainz_write_tries_live import _album, _owner, _run

ROOT = Path(__file__).resolve().parents[2]
SERVICE = "music_app/services/musicbrainz_write_tries.py"
COMMITS = ("0feea44652b0bf1f37c2c2b78c2dcd9818d2046d", "28b201d5e60267f207c1363815936ba508617a72")
TABLE = "library.musicbrainz_write_tries"
WITHOUT = {
    "as it stands": "",
    "without the library's foreign key": f"alter table {TABLE} drop constraint musicbrainz_write_tries_library_id_fkey",
    "without the album's foreign key": f"alter table {TABLE} drop constraint musicbrainz_write_tries_album_id_fkey",
    "without any foreign key": f"alter table {TABLE} drop constraint musicbrainz_write_tries_library_id_fkey,"
                               " drop constraint musicbrainz_write_tries_album_id_fkey,"
                               " drop constraint musicbrainz_write_tries_track_id_fkey",
    "without the due index": "drop index library.musicbrainz_write_tries_due_idx",
    "without the album index": "drop index library.musicbrainz_write_tries_album_idx",
}

pytestmark = pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="Runs on a hosted runner only.")


def _service(commit):
    url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}.git"
    assert subprocess.run(["git", "fetch", "--no-tags", "--depth=1", url, commit], cwd=ROOT, capture_output=True,
                          timeout=300).returncode == 0
    source = subprocess.run(["git", "show", f"{commit}:{SERVICE}"], cwd=ROOT, capture_output=True, timeout=60)
    assert source.returncode == 0
    module = types.ModuleType(f"write_tries_{commit[:9]}")
    sys.modules[module.__name__] = module
    exec(compile(source.stdout.decode("utf-8"), SERVICE, "exec"), module.__dict__)
    return module


def _explained(connection, sql, params, *, analyze=True):
    options = "analyze, buffers" if analyze else "summary"
    return [next(iter(row.values())) for row in connection.execute(f"explain ({options}) {sql}", params).fetchall()]


def _ms(lines, name):
    return sum(float(line.split(":")[1].split()[0]) for line in lines if line.strip().startswith(name))


def test_where_the_time_of_a_writes_start_goes(watcher_repair_inventory, capsys):
    from music_app.services import musicbrainz_corrections_postgres as corrections

    fixture = watcher_repair_inventory
    _seed(fixture, "review")
    library, owner = _album(fixture)["library_id"], _owner(fixture)
    starts = {commit[:9]: _service(commit)._START_ALL_SQL for commit in COMMITS}
    assert len(set(starts.values())) == 1, "the start is the same statement in both commits"
    statements = {"page alone": corrections._WRITE_ALBUMS_SQL, **starts}
    params = {"account_id": owner, "now": NOW, "anew": True, "may_write": True, "after_title": "", "after_key": "",
              "limit": 50}
    printed = []
    _run(fixture, "insert into library.local_albums (library_id, album_key, title)"
                  " select %s, 'write ' || number, 'Write ' || number from generate_series(1, 1000) number", (library,))
    for count in (1, 1000):
        _run(fixture, "insert into library.local_album_musicbrainz_correction_groups (library_id, album_key, section,"
                      " grouping, sort_title, row_count, leaves_at, album_count) select %s, 'write ' || number, 'write',"
                      " 'chosen', 'write ' || number, 1, 'infinity', 1 from generate_series(1, %s) number"
                      " on conflict do nothing", (library, count))
        for settled in (False, True):
            if settled:
                isolatedPostgres.settle_maintenance(fixture.setup_url)
            label = f"{count} albums, statistics {'as a running server keeps them' if settled else 'as just inserted'}"
            taken = {name: {"plan": [], "run": [], "commit": []} for name in statements}
            with isolatedPostgres._connect(fixture.setup_url) as connection:
                for _round in range(17):
                    for name, sql in statements.items():
                        plan = _ms(_explained(connection, sql, params, analyze=False), "Planning Time")
                        connection.commit()
                        at = time.perf_counter()
                        connection.execute(sql, params).fetchall()
                        ran = time.perf_counter()
                        connection.commit()
                        done = time.perf_counter()
                        if _round > 1:  # The first two fill the caches.
                            for part, value in (("plan", plan), ("run", (ran - at) * 1000), ("commit", (done - ran) * 1000)):
                                taken[name][part].append(value)
                        connection.execute(f"delete from {TABLE}")
                        connection.commit()
                for name, parts in taken.items():
                    printed.append(f"{label}: {name}: " + ", ".join(
                        f"{part} median {median(values):.2f} max {max(values):.2f}" for part, values in parts.items())
                        + " ms (run includes its planning)")
                for name, change in WITHOUT.items():
                    if change and count == 1:
                        continue
                    lines, times = [], []
                    for _round in range(5):
                        if change:
                            connection.execute(change)
                        lines = _explained(connection, starts[COMMITS[1][:9]], params)
                        times.append(_ms(lines, "Execution Time"))
                        connection.rollback()
                    printed.append(f"{label}: {name}: execution median {median(times):.2f} ms; " + "; ".join(
                        line.strip() for line in lines if line.strip().startswith("Trigger")))
                    if not change:
                        printed += [f"    {line}" for line in lines]
    with capsys.disabled():
        print("\n" + "\n".join(f"[write-start] {line[:230]}" for line in printed).encode("ascii", "replace").decode(),
              flush=True)
