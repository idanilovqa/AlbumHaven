"""Diagnosis on a trial branch: what a tag save after a 30-minute pause costs. GitHub's Windows runners only, never part of the app.

Before each save the page asks for one of five states. All of them pass the pause without waiting: every pool runs its idle
timer 15 times, and every pooled connection expires, is renewed by the pool and is warmed by the app's own warm-up.
  before      one session connection kept open, as before the change
  after       three kept open
  planned     three, and the save's big statement was planned once on the new save connection (EXPLAIN, read-only)
  cold plan   as after; the big statement is explained and rolled back twice before it runs (its save time does not count)
  warm plan   as planned; explained and rolled back twice as well
The files hold numbers and the names of tables, indexes and triggers only.
"""
from __future__ import annotations

import ctypes
import json
import os
import struct
import sys
import threading
import time
from pathlib import Path
from time import perf_counter

FOLDER = Path(__file__).resolve().parents[3] / "test-results" / "regression-gates" / "pause-probe"
REQUEST, ANSWER = FOLDER / "request.json", FOLDER / "answer.json"
IDLE_PERIODS = 15  # 30 minutes of 120 s
_mode = {"explain": False, "number": 0}


class _BigStatement(str):
    """The statement of the stage structural_sql, so the lease below recognises it."""


def _write(path: Path, value: object) -> None:
    partial = path.with_suffix(".partial")
    partial.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")
    os.replace(partial, path)


def _pages(node: dict, found: dict) -> None:
    children = node.get("Plans") or []
    name = node.get("Index Name") or node.get("Relation Name") or node["Node Type"]
    row = found.setdefault(f'{node["Node Type"]} {name}', [0, 0])
    for index, field in enumerate(("Shared Hit Blocks", "Shared Read Blocks")):
        row[index] += max(0, node.get(field, 0) - sum(child.get(field, 0) for child in children))
    for child in children:
        _pages(child, found)


def _explained(connection, query: str, params) -> dict:
    row = connection.execute("explain (analyze, buffers, format json) " + query, params).fetchone()
    plan = next(iter(row.values()))
    plan = (json.loads(plan) if isinstance(plan, str) else plan)[0]
    pages: dict[str, list[int]] = {}
    _pages(plan["Plan"], pages)
    planning = plan.get("Planning") or {}
    return {
        "planning_ms": plan["Planning Time"], "execution_ms": plan["Execution Time"],
        "planning_pages": [planning.get("Shared Hit Blocks", 0), planning.get("Shared Read Blocks", 0)],
        "pages": {name: value for name, value in pages.items() if any(value)},
        "triggers": [[row.get("Trigger Name"), row.get("Relation"), row.get("Time"), row.get("Calls")]
                     for row in plan.get("Triggers") or []],
    }


def _install() -> None:
    from music_app.services import postgres_connections, scan_cache_persistence

    statement = scan_cache_persistence._persist_structural_album_tag_edit_sql
    scan_cache_persistence._persist_structural_album_tag_edit_sql = (
        lambda **options: _BigStatement(statement(**options))
    )
    execute = postgres_connections._PooledLease.execute

    def measured(self, query, *args, **kwargs):
        if isinstance(query, _BigStatement) and _mode["explain"]:
            _mode["explain"] = False
            rounds = []
            for _round in range(2):
                self._connection.execute("savepoint pause_probe")
                rounds.append(_explained(self._connection, str(query), args[0]))
                self._connection.execute("rollback to savepoint pause_probe")
            _write(FOLDER / f'plan-{os.getpid()}-{_mode["number"]}.json', rounds)
        return execute(self, query, *args, **kwargs)

    postgres_connections._PooledLease.execute = measured


def _plan_only(connection) -> float:
    """What a warm-up could do: plan the statement in a read-only transaction. It matches nothing and runs nothing."""
    from music_app.services import postgres_connections, scan_cache_persistence

    none, params = "/album-haven-warm-up/none", {}
    params.update(
        changed_paths=[none],
        input_rows=scan_cache_persistence._jsonb([{
            "private_path": none, "track_artist_key": "none", "track_artist_name": "none", "file_entry": {},
        }]),
        destination_album_key=none, destination_artist_key="none", destination_artist_name="none",
        destination_artist_metadata=scan_cache_persistence._jsonb({}), destination_album_title="none",
        destination_release_year=2000, destination_release_date="2000", destination_edition="",
        destination_separate_release_key="none", updates_release_year=False,
        destination_is_explicit_separate=False, destination_is_owner_separate=False,
        source=scan_cache_persistence._SOURCE,
    )
    started = perf_counter()
    connection.read_only = True
    try:
        query = scan_cache_persistence._persist_structural_album_tag_edit_sql(updates_release_year=False)
        connection.execute("explain " + str(query), params)
    finally:
        connection.rollback()
        postgres_connections._restore_session_defaults(connection)
    return round((perf_counter() - started) * 1000, 1)


def _wait(condition, what: str) -> None:
    deadline = perf_counter() + 30
    while not condition():
        if perf_counter() > deadline:
            raise RuntimeError(f"timed out: {what}")
        time.sleep(0.02)


def _pause(state: str) -> dict:
    from music_app.services import postgres_connections

    session_kept = 1 if state == "before" else 3
    postgres_connections._SAVE_POOLS["session", 0] = session_kept
    pools = {key[1:]: pool for key, pool in list(postgres_connections._pools.items())}
    session = pools["session",]
    session.resize(session_kept, session.max_size)
    ready = session_kept - 1  # the job listener holds one
    _wait(lambda: session.get_stats()["pool_available"] >= ready, "session connections")
    for pool in pools.values():
        for _period in range(IDLE_PERIODS):
            pool._shrink_pool()
    for key, pool in pools.items():
        if key == ("session",) or not pool.max_lifetime:
            continue
        for old in list(pool._pool):
            old._expire_at = 0.0
        for _connection in range(len(pool._pool)):
            pool.putconn(pool.getconn(timeout=5))
        _wait(lambda pool=pool: pool.get_stats()["pool_available"] >= pool.min_size, f"{key} renewed")
        if key[0] == "save":
            _wait(lambda pool=pool: all(getattr(one, "_album_haven_warmed", False) for one in list(pool._pool)),
                  f"{key} warmed")
    answer = {"session_ready": session.get_stats()["pool_available"], "planned_ms": {}}
    if state in ("planned", "warm plan"):
        for key, pool in pools.items():
            if key[0] == "save":
                connection = pool.getconn(timeout=5)
                try:
                    answer["planned_ms"][" ".join(map(str, key))] = _plan_only(connection)
                finally:
                    pool.putconn(connection)
    _mode["explain"] = state in ("cold plan", "warm plan")
    return answer


def _empty_file_cache() -> int:
    """Drops the clean file pages no process uses, of every file alike."""
    advapi32, kernel32, ntdll = ctypes.WinDLL("advapi32"), ctypes.WinDLL("kernel32"), ctypes.WinDLL("ntdll")
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    token, luid = ctypes.c_void_p(), ctypes.c_int64()
    advapi32.OpenProcessToken(ctypes.c_void_p(kernel32.GetCurrentProcess()), 0x28, ctypes.byref(token))
    advapi32.LookupPrivilegeValueW(None, "SeProfileSingleProcessPrivilege", ctypes.byref(luid))
    privileges = ctypes.create_string_buffer(struct.pack("<IqI", 1, luid.value, 2), 16)
    advapi32.AdjustTokenPrivileges(token, False, privileges, 0, None, None)
    kernel32.CloseHandle(token)
    command = ctypes.c_int(4)  # MemoryPurgeStandbyList
    status = ntdll.NtSetSystemInformation(80, ctypes.byref(command), 4) & 0xFFFFFFFF
    if status:
        raise RuntimeError(f"the file cache was not emptied: {status}")
    return status


def _private_bytes() -> dict[int, int]:
    ntdll, buffer, size = ctypes.WinDLL("ntdll"), ctypes.create_string_buffer(8 * 1024 * 1024), ctypes.c_uint32()
    if ntdll.NtQuerySystemInformation(5, buffer, len(buffer), ctypes.byref(size)):
        return {}
    found, offset = {}, 0
    while True:
        found[struct.unpack_from("<Q", buffer, offset + 80)[0]] = struct.unpack_from("<Q", buffer, offset + 200)[0]
        following = struct.unpack_from("<I", buffer, offset)[0]
        if not following:
            return found
        offset += following


def _connection_memory(config) -> dict:
    """The private memory of an idle connection: its server process, and this process' share."""
    import psycopg

    before = _private_bytes()[os.getpid()]
    connections = [psycopg.connect(config["ALBUM_HAVEN_APP_DATABASE_URL"]) for _ in range(20)]
    try:
        after = _private_bytes()
        servers = [after.get(connection.info.backend_pid, 0) for connection in connections]
        return {"server_kb": sorted(value // 1024 for value in servers),
                "client_kb_each": (after[os.getpid()] - before) // 1024 // len(connections)}
    finally:
        for connection in connections:
            connection.close()


def _serve(config) -> None:
    done, measured = 0, False
    while True:
        time.sleep(0.05)
        if not REQUEST.exists():
            continue
        request = json.loads(REQUEST.read_text(encoding="utf-8"))
        if request["number"] == done:
            continue
        done = _mode["number"] = request["number"]
        _mode["explain"] = False
        try:
            if not measured:
                measured = True
                _write(FOLDER / f"memory-{os.getpid()}.json", _connection_memory(config))
            answer = {"number": done, **_pause(request["state"])}
            if request["empty"]:
                _empty_file_cache()
        except Exception as error:
            answer = {"number": done, "error": f"{type(error).__name__}: {error}" if isinstance(error, RuntimeError)
                      else type(error).__name__}
        _write(ANSWER, answer)


def start_in_app(config) -> None:
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true":
        return
    FOLDER.mkdir(parents=True, exist_ok=True)
    REQUEST.unlink(missing_ok=True)
    ANSWER.unlink(missing_ok=True)
    _install()
    threading.Thread(target=_serve, args=(config,), daemon=True, name="pause-probe").start()
