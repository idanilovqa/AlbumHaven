"""Diagnosis on a trial branch: a tag save after pauses of 5, 11 and 30 minutes. GitHub's Windows runners only, never part of the app.

Each repetition runs the app one way, in turn:
  before   one session connection kept open; a save's connections live 600 s
  after    three kept open; a save's connections live 3600 s
A simulated pause makes every pooled connection older by its length and runs every pool's idle timer as often as the pause
would; the pools then act by themselves. A real pause waits. "general" is a simulated one after which the big statement and
its triggers must use the server's general plans, the worst a long life could lead to.
The files hold numbers and the names of the ways only.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from time import monotonic, perf_counter

RESULTS = Path(__file__).resolve().parents[3] / "test-results"
FOLDER = RESULTS / "regression-gates" / "pause-probe"
REQUEST, ANSWER = FOLDER / "request.json", FOLDER / "answer.json"
IDLE_PERIOD_SECONDS = 120
_mode = {"number": 0, "general": False, "way": ""}


class _BigStatement(str):
    """The statement of the stage structural_sql, so the lease below recognises it."""


def _write(path: Path, value: object) -> None:
    partial = path.with_suffix(".partial")
    partial.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")
    os.replace(partial, path)


def _install() -> None:
    from music_app.services import postgres_connections, scan_cache_persistence

    kept = RESULTS / "repetitions"
    finished = len(list(kept.iterdir())) if kept.exists() else 0
    _mode["way"] = "after" if finished % 2 else "before"
    if _mode["way"] == "before":
        postgres_connections._SAVE_POOLS["session", 0] = 1
        postgres_connections._SAVE_MAX_LIFETIME_SECONDS = 600

    statement = scan_cache_persistence._persist_structural_album_tag_edit_sql
    scan_cache_persistence._persist_structural_album_tag_edit_sql = (
        lambda **options: _BigStatement(statement(**options))
    )
    execute = postgres_connections._PooledLease.execute

    def measured(self, query, *args, **kwargs):
        if not isinstance(query, _BigStatement):
            return execute(self, query, *args, **kwargs)
        connection, general = self._connection, _mode["general"]
        _mode["general"] = False
        if general:
            connection.execute("set local plan_cache_mode = force_generic_plan")
            kwargs["prepare"] = True
        started = perf_counter()
        result = execute(self, query, *args, **kwargs)
        ms = round((perf_counter() - started) * 1000, 1)
        if general:
            connection.execute("set local plan_cache_mode = auto")
        lifetime = 600 if _mode["way"] == "before" else 3600
        uses = getattr(connection, "_pause_probe_uses", 0) + 1
        connection._pause_probe_uses = uses
        _write(FOLDER / f'big-{_mode["number"]}.json', {
            "big_ms": ms, "general": general, "uses_of_connection": uses,
            "age_s": round(lifetime - (connection._expire_at - monotonic())),
        })
        return result

    postgres_connections._PooledLease.execute = measured


def _wait(condition, what: str) -> None:
    deadline = perf_counter() + 30
    while not condition():
        if perf_counter() > deadline:
            raise RuntimeError(f"timed out: {what}")
        time.sleep(0.02)


def _pools() -> dict:
    from music_app.services import postgres_connections

    return {key[1:]: pool for key, pool in list(postgres_connections._pools.items())}


def _settled() -> None:
    """The last save's work on the pools is done: what it gave back too old is replaced and warmed."""
    for key, pool in _pools().items():
        if key[0] != "save":
            continue
        _wait(lambda pool=pool: pool.get_stats()["pool_available"] >= max(1, pool.min_size), f"{key} open")
        _wait(lambda pool=pool: all(getattr(one, "_album_haven_warmed", False) for one in list(pool._pool)),
              f"{key} warmed")


def _general_plans() -> int:
    """How many times the server used a general plan on the save connections, asked before the pause."""
    used = 0
    for key, pool in _pools().items():
        for connection in list(pool._pool) if key[0] == "save" else ():
            row = connection.execute(
                "select coalesce(sum(generic_plans), 0)::bigint as used from pg_prepared_statements", prepare=False,
            ).fetchone()
            connection.rollback()
            used += int(row["used"])
    return used


def _pause(minutes: int, real: bool) -> dict:
    _settled()
    general_plans = _general_plans()
    if real:
        time.sleep(minutes * 60)
    else:
        for pool in _pools().values():
            if pool.max_lifetime:
                for connection in list(pool._pool):
                    connection._expire_at -= minutes * 60
            for _period in range(minutes * 60 // IDLE_PERIOD_SECONDS):
                pool._shrink_pool()
    pools = _pools()
    return {
        "way": _mode["way"], "general_plans": general_plans,
        "session_ready": pools["session",].get_stats()["pool_available"],
        "save_ready": {" ".join(map(str, key)): pool.get_stats()["pool_available"]
                       for key, pool in pools.items() if key[0] == "save"},
    }


def _serve() -> None:
    done = 0
    while True:
        time.sleep(0.05)
        if not REQUEST.exists():
            continue
        request = json.loads(REQUEST.read_text(encoding="utf-8"))
        if request["number"] == done:
            continue
        done = _mode["number"] = request["number"]
        try:
            answer = {"number": done, **_pause(request["minutes"], request["real"])}
            _mode["general"] = request["general"]
        except Exception as error:
            answer = {"number": done, "error": f"{type(error).__name__}: {error}" if isinstance(error, RuntimeError)
                      else type(error).__name__}
        _write(ANSWER, answer)


def start_in_app() -> None:
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true":
        return
    FOLDER.mkdir(parents=True, exist_ok=True)
    REQUEST.unlink(missing_ok=True)
    ANSWER.unlink(missing_ok=True)
    _install()
    threading.Thread(target=_serve, daemon=True, name="pause-probe").start()
