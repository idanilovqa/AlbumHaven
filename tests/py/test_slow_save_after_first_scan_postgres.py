"""Trial only, never merged: one save after a first scan with the shorter end once took 3.6 s. Three first scans with
either end, in turn, each followed by saves while a second connection looks ten times a second at what this process does
and what its connections wait for. A save over half a second is printed with what was seen during it, with its statements
by time, and with any moment the whole computer stood still. No values are printed: only the app's own functions and the
beginnings of its statements, kinds of waits, table names and counts."""
from __future__ import annotations

import multiprocessing
import sys
import threading
import time
from time import perf_counter

import psycopg

from music_app.services import scan_cache_persistence as persistence
from tests.e2e.support import isolatedPostgres
from tests.py import test_first_scan_times_postgres as times
from tests.py import test_search_index_waiting_lists_postgres as waiting
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

_ORDER = ["both changes", "short lists"] * 3
_SLOW_MS = 500
_STOOD_STILL = 0.2  # seconds a process that only sleeps may come late
# Every role sees its own connections' waits and all locks. The server's cleaner and its analyze show by the lock they
# hold on a table (ShareUpdateExclusiveLock of another process) and by the counts.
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
# Cleaned, analyzed, rows changed since, and the rows the planner believes in.
_TABLES = """select stats.relname, autovacuum_count, autoanalyze_count, n_mod_since_analyze, reltuples::int as known
             from pg_stat_user_tables stats join pg_class on pg_class.oid = stats.relid
             where stats.schemaname = 'library' and stats.relname in ('local_tracks', 'local_track_files',
               'local_albums', 'local_artists', 'gallery_membership_entries') order by 1"""


def _rows(connection, query):
    return [tuple(row.values()) for row in connection.execute(query).fetchall()]


def _tables(fixture):
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return _rows(connection, _TABLES)


def _heartbeat(ended, answers):
    """A process without work of its own: when it wakes late, the computer stood still, not the app."""
    late, before = [], time.time()
    while not ended.is_set():
        time.sleep(0.02)
        now = time.time()
        if now - before > _STOOD_STILL:
            late.append((before, round(now - before, 2)))
        before = now
    answers.put(late)


def _time_statements(patch, statements):
    """Each statement and commit this thread sends, with its time, into the last list of `statements`."""
    saving, execute, commit = threading.get_ident(), psycopg.Cursor.execute, psycopg.Connection.commit

    def timed(call, name):
        def run(target, *args, **kwargs):
            begun = perf_counter()
            try:
                return call(target, *args, **kwargs)
            finally:
                if threading.get_ident() == saving and statements:
                    text = name or " ".join(str(args[0]).split())
                    statements[-1].append((round((perf_counter() - begun) * 1000), f"{text[:110]} #{len(text)}"))
        return run

    patch.setattr(psycopg.Cursor, "execute", timed(execute, None))
    patch.setattr(psycopg.Connection, "commit", timed(commit, "commit"))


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
            at, frames = perf_counter(), sys._current_frames()
            stacks = {thread.name: _own_functions(frames.get(thread.ident))
                      for thread in threading.enumerate() if thread is not threading.current_thread()}
            looked = {name: _rows(connection, query) for name, query in _LOOKS.items()}
            seen.append((at, {"threads": {name: stack for name, stack in stacks.items() if stack}, **looked}))


def _watched_saves(fixture, capsys, monkeypatch):
    arms, spawn = iter(_ORDER), multiprocessing.get_context("spawn")

    def saves(config, root, _albums, _turns):
        seen, ended, took, every = [], threading.Event(), {"one song": [], "30 songs": [], "loop": []}, []
        statements, resting, answers = [], spawn.Event(), spawn.Queue()
        tables_first, clocks_apart = _tables(fixture), time.time() - perf_counter()
        heart = spawn.Process(target=_heartbeat, args=(resting, answers), daemon=True)
        watcher = threading.Thread(target=_watch, args=(fixture, seen, ended), daemon=True)
        adapter = persistence.PostgresScanCacheAdapter(config)  # a new one, as the unwatched saves have
        heart.start()
        watcher.start()
        with monkeypatch.context() as patch:
            _time_statements(patch, statements)
            for turn in range(20, 80):  # songs that are stored already
                for kind, songs in (("one song", times._album(root, 9000 - turn, turn + 1)),
                                    ("30 songs", waiting._thirty_songs(root, turn) if turn % 2 == 0 else None)):
                    if songs is None:
                        continue
                    statements.append([])
                    begun = perf_counter()
                    adapter.persist_targeted_inventory_mutation(
                        root_id="repair-main", active_file_entries=songs, caller="tag_edit")
                    done = perf_counter()
                    took[kind].append(round((done - begun) * 1000))
                    every.append((kind, begun, done))
        ended.set()
        resting.set()
        watcher.join(30)
        began = every[0][1]
        still = [(round(at - clocks_apart - began, 1), late) for at, late in answers.get(timeout=60)]
        slow = [number for number, (_kind, begun, done) in enumerate(every) if (done - begun) * 1000 > _SLOW_MS]
        with capsys.disabled():
            print(f"[slow-save] {next(arms)}: {len(every)} saves, {len(slow)} over {_SLOW_MS} ms; {len(seen)} looks;"
                  f" the computer stood still (s after the first save, s long) {still}", flush=True)
            print(f"[slow-save]   tables before {tables_first}, after {_tables(fixture)}; server"
                  f" {[look['server'] for _at, look in (seen[:1] + seen[-1:])]}", flush=True)
            for number in slow:
                kind, begun, done = every[number]
                print(f"[slow-save] save {number} ({kind}), {begun - began:.1f} s after the first:"
                      f" {round((done - begun) * 1000)} ms, {sum(ms for ms, _text in statements[number])} of them in"
                      f" {len(statements[number])} statements, the longest {sorted(statements[number], reverse=True)[:5]}",
                      flush=True)
                for at, look in seen:
                    if begun - 0.3 <= at <= done + 0.3:
                        print(f"[slow-save]   {at - begun:+.2f} s {look}", flush=True)
        return took

    return saves


def test_what_a_slow_save_after_a_first_scan_waits_for(  # noqa: F811
    watcher_repair_inventory, capsys, monkeypatch,
):
    # The savers beside the batches run in processes of their own and keep the unwatched saves.
    monkeypatch.setattr(waiting, "_saves", _watched_saves(watcher_repair_inventory, capsys, monkeypatch))
    waiting.compare(watcher_repair_inventory, capsys, monkeypatch, _ORDER)
