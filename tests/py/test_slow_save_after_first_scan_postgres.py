"""Trial only, never merged: one save after a first scan with the shorter end once took 3.6 s. Three first scans with
either end, in turn, each followed by saves while a second connection looks ten times a second at what this process does
and what its connections wait for. A save over half a second is printed with what was seen during it. No values are
printed: only the app's own functions, kinds of waits, table names and counts."""
from __future__ import annotations

import sys
import threading
import time
from time import perf_counter

from music_app.services import scan_cache_persistence as persistence
from tests.e2e.support import isolatedPostgres
from tests.py import test_first_scan_times_postgres as times
from tests.py import test_search_index_waiting_lists_postgres as waiting
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

_SLOW_MS = 500
# Every role sees its own connections' waits and all locks; the server's cleaner shows by its counts and locks.
_LOOKS = {
    "connections": """select activity.pid, state, wait_event_type, wait_event, split_part(ltrim(query), ' ', 1) as verb,
                        round(extract(epoch from clock_timestamp() - xact_start)::numeric, 2)::float as open_for,
                        pg_blocking_pids(activity.pid) as blocked_by
                      from pg_stat_activity activity
                      where datname = current_database() and usename = current_user and pid <> pg_backend_pid()
                        and (state <> 'idle' or cardinality(pg_blocking_pids(activity.pid)) > 0)""",
    "strong locks": """select locks.pid, coalesce(relation::regclass::text, locktype) as held_on, mode, granted
                       from pg_locks locks
                       where pid <> pg_backend_pid() and (not granted or mode in ('ShareUpdateExclusiveLock',
                         'ShareLock', 'ShareRowExclusiveLock', 'ExclusiveLock', 'AccessExclusiveLock'))
                         and locktype not in ('virtualxid', 'transactionid')""",
    "server": """select (select sum(autovacuum_count)::int from pg_stat_user_tables) as vacuums,
                   (select sum(autoanalyze_count)::int from pg_stat_user_tables) as analyzes,
                   (select num_timed + num_requested from pg_stat_checkpointer)::int as checkpoints""",
}


def _own_functions(frame):
    names = []
    while frame is not None:
        code = frame.f_code
        if "music_app" in code.co_filename:
            names.append(f"{code.co_name}:{frame.f_lineno}")
        frame = frame.f_back
    return " < ".join(names[:5])


def _watch(fixture, seen, ended):
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        connection.autocommit = True
        while not ended.wait(0.1):
            at = perf_counter()
            stacks = {thread.name: _own_functions(sys._current_frames().get(thread.ident))
                      for thread in threading.enumerate() if thread is not threading.current_thread()}
            looked = {name: [tuple(row.values()) for row in connection.execute(query).fetchall()]
                      for name, query in _LOOKS.items()}
            seen.append((at, {"threads": {name: stack for name, stack in stacks.items() if stack}, **looked}))


def _watched_saves(fixture, capsys):
    def saves(config, root, _albums, _turns):
        adapter = persistence.PostgresScanCacheAdapter(config)  # a new one, as the unwatched saves have
        seen, ended, took, every = [], threading.Event(), {"one song": [], "30 songs": [], "loop": []}, []
        watcher = threading.Thread(target=_watch, args=(fixture, seen, ended), daemon=True)
        watcher.start()
        # Each save's songs are stored already; twice as many saves as the run that met the slow one.
        for turn in range(20, 80):
            for kind, songs in (("one song", times._album(root, 9000 - turn, turn + 1)),
                                ("30 songs", waiting._thirty_songs(root, turn) if turn % 2 == 0 else None)):
                if songs is None:
                    continue
                begun = perf_counter()
                adapter.persist_targeted_inventory_mutation(
                    root_id="repair-main", active_file_entries=songs, caller="tag_edit")
                done = perf_counter()
                took[kind].append(round((done - begun) * 1000))
                every.append((kind, begun, done))
        ended.set()
        watcher.join(30)
        with capsys.disabled():
            print(f"[slow-save] {time.strftime('%H:%M:%S')} {len(every)} saves, {len(seen)} looks; the server at first"
                  f" {seen[0][1]['server'] if seen else None}, at last {seen[-1][1]['server'] if seen else None}", flush=True)
            for number, (kind, begun, done) in enumerate(every):
                if (done - begun) * 1000 < _SLOW_MS:
                    continue
                print(f"[slow-save] save {number} ({kind}), {begun - every[0][1]:.1f} s after the first:"
                      f" {round((done - begun) * 1000)} ms", flush=True)
                for at, look in seen:
                    if begun - 0.3 <= at <= done + 0.3:
                        print(f"[slow-save]   {at - begun:+.2f} s {look}", flush=True)
        return took

    return saves


def test_what_a_slow_save_after_a_first_scan_waits_for(  # noqa: F811
    watcher_repair_inventory, capsys, monkeypatch,
):
    # The savers beside the batches run in processes of their own and keep the unwatched saves.
    monkeypatch.setattr(waiting, "_saves", _watched_saves(watcher_repair_inventory, capsys))
    waiting.compare(watcher_repair_inventory, capsys, monkeypatch, ["both changes", "short lists"] * 3)
