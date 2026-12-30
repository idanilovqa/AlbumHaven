"""Trial only, never merged: where the time of a scan publication goes, statement by statement, on made-up songs."""
from __future__ import annotations

import cProfile
import io
import logging
import pstats
import re
import sys
from collections import defaultdict
from time import perf_counter

import psycopg

from music_app.services import scan_cache_persistence as persistence
from tests.e2e.support import isolatedPostgres
from tests.py.test_changed_rows_measurement_postgres import SONGS, OneSession, _entries
from tests.py.test_isolated_postgres_live import _finish_live_startup, watcher_repair_inventory  # noqa: F401

SPENT: dict[str, list[float]] = defaultdict(lambda: [0, 0.0])


def _asked_by() -> str:
    """The app's function that sent the statement, past the ones that only pass statements on."""
    frame = sys._getframe(2)
    while frame is not None:
        name, file = frame.f_code.co_name, frame.f_code.co_filename.replace("\\", "/")
        if "/music_app/" in file and not name.startswith(("_execute_", "<")):
            return f"{file.rsplit('/', 1)[1][:-3]}.{name}"
        frame = frame.f_back
    return "test"


def _target(query) -> str:
    text = query if isinstance(query, str) else str(query)
    written = re.search(r"\b(insert into|update|delete from|merge into)\s+([\w.]+)", text, re.I)
    read = re.search(r"\bfrom\s+([\w.]+)", text, re.I)
    if written:
        return f"{written.group(1).lower()} {written.group(2)}"
    return f"read {read.group(1)}" if read else text.strip().split("(")[0][:40]


def _note(name: str, begun: float) -> None:
    entry = SPENT[name]
    entry[0] += 1
    entry[1] += perf_counter() - begun


class TimedCursor(psycopg.Cursor):
    def execute(self, query, *args, **kwargs):
        begun = perf_counter()
        try:
            return super().execute(query, *args, **kwargs)
        finally:
            _note(f"{_asked_by()} | {_target(query)}", begun)

    def executemany(self, query, *args, **kwargs):
        begun = perf_counter()
        try:
            return super().executemany(query, *args, **kwargs)
        finally:
            _note(f"{_asked_by()} | many: {_target(query)}", begun)


class TimedPipeline:
    """A pipeline's statements answer at its end, so the wait there is counted under the app's function."""

    def __init__(self, pipeline, asked_by):
        self.pipeline, self.asked_by = pipeline, asked_by

    def __enter__(self):
        return self.pipeline.__enter__()

    def __exit__(self, *error):
        begun = perf_counter()
        try:
            return self.pipeline.__exit__(*error)
        finally:
            _note(f"{self.asked_by} | end of a pipeline", begun)


class TimedSession(OneSession):
    def __init__(self, url):
        super().__init__(url)
        self.connection.cursor_factory = TimedCursor
        opened = self.connection.pipeline
        self.connection.pipeline = lambda: TimedPipeline(opened(), _asked_by())

    def __exit__(self, *error):
        begun = perf_counter()
        super().__exit__(*error)
        _note("commit", begun)


def test_steps(watcher_repair_inventory, capsys):  # noqa: F811
    from music_app.services.scoped_relation_projection import ensure_pending_relation_projection_ready

    fixture = watcher_repair_inventory
    roots = {item["id"] for item in fixture.roots}
    root = fixture.roots[0]["path"]

    def say(text):
        with capsys.disabled():
            print(f"[steps] {text}", flush=True)

    # The app's own line names how long the publication lock was waited for and held.
    app_lines = logging.Handler()
    app_lines.emit = lambda record: "publication" in record.getMessage() and say(f"app: {record.getMessage()}")
    logger = persistence._LOGGER
    logger.addHandler(app_lines)
    logger.setLevel(logging.INFO)

    fixture.adapter.save_snapshot(_entries(root), "watcher-repair", 1.0, observed_library_root_ids=roots)
    _finish_live_startup(fixture.config)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.autocommit = True
        connection.execute("analyze")
    session = TimedSession(fixture.runtime_url)
    version = 0

    def publish(changed, profile=None):
        nonlocal version
        version += 1
        entries = _entries(root, changed, version)
        adapter = persistence.PostgresScanCacheAdapter(fixture.config, connect=session)
        SPENT.clear()
        begun = perf_counter()
        if profile is not None:
            profile.enable()
        adapter.save_snapshot(entries, "watcher-repair", 2.0, observed_library_root_ids=roots)
        if profile is not None:
            profile.disable()
        seconds = perf_counter() - begun
        spent = {name: list(entry) for name, entry in SPENT.items()}
        begun = perf_counter()
        ensure_pending_relation_projection_ready(fixture.config)
        return seconds, spent, perf_counter() - begun

    try:
        publish(3000)  # the first one plans and loads
        for changed in (0, 300, 3000, 0, 300, 3000):
            seconds, spent, afterwards = publish(changed)
            database = sum(entry[1] for entry in spent.values())
            say(f"changed={changed} of {SONGS}: {seconds:.2f} s, database {database:.2f} s, "
                f"app {seconds - database:.2f} s, relations afterwards {afterwards:.2f} s")
            for name, (count, time) in sorted(spent.items(), key=lambda item: -item[1][1])[:22]:
                if time >= 0.05:
                    say(f"  {time:6.2f} s {count:6d}x {name}")
        for changed in (0, 3000):
            profile = cProfile.Profile()
            seconds, _spent, _afterwards = publish(changed, profile)
            say(f"profile changed={changed}: {seconds:.2f} s with the profiler's own cost")
            for order, lines in (("cumulative", 45), ("tottime", 20)):
                text = io.StringIO()
                pstats.Stats(profile, stream=text).strip_dirs().sort_stats(order).print_stats(lines)
                for line in text.getvalue().splitlines():
                    if re.match(r"\s*[\d/]+\s+[\d.]+", line):
                        say(f"  {order[:3]} {line.strip()}")
    finally:
        session.connection.close()
