"""Diagnosis on a trial branch, never merged: what a new database connection costs the timed artist-family search.

Start 1 is not counted. Then every three starts run in three ways, in changing order: "now" changes nothing, "open" has the
gallery and search pool open one more connection as the search takes its first one, "open, not warmed" leaves out the later
warm-up as well. Kept in memory and written as one line when the app stops: the connections lent, opened and warmed around the
search, and the most that each pool had lent at once. Routes and numbers only."""
from __future__ import annotations

import json
import os
import threading
import time
from collections import defaultdict
from itertools import permutations
from urllib.parse import parse_qs

WAYS = ("now", "open", "open, not warmed")
QUERY = "neal morse"
BEFORE_SECONDS, AFTER_SECONDS = 2.0, 4.0


def way_of(start: int) -> str:
    if start < 2:
        return "not counted"
    block, place = divmod(start - 2, 3)
    return tuple(permutations(WAYS))[block % 6][place]


class _Probe:
    def __init__(self, start: int):
        self.start, self.way = start, way_of(start)
        self.events: list[dict] = []
        self.lent: dict[str, int] = defaultdict(int)
        self.most: dict[str, int] = defaultdict(int)
        self.searched_at = None
        self.lock = threading.Lock()

    def note(self, what: str, **more) -> None:
        self.events.append({"at": time.time(), "what": what, **more})

    def install(self) -> None:
        from music_app.services import foreground_requests, postgres_connections as pools

        observe, configure = pools._observe_pool_lease, pools._configure_new_connection
        warm, warm_later = pools._warm_connection, pools._warm_pool_later

        def name_of(pool) -> str:
            key = next((key for key, one in tuple(pools._pools.items()) if one is pool), ())
            return f"{key[1]}{f' level {key[2]}' if len(key) > 2 else ''}" if key else "unknown"

        def observed(observer, event, *, workload, elapsed_ms, pool):
            scope = foreground_requests.current_request()
            name, opens = name_of(pool), False
            with self.lock:
                if event != "timeout":
                    self.lent[name] += 1 if event == "acquired" else -1
                    self.most[name] = max(self.most[name], self.lent[name])
                lent = self.lent[name]
                if self.searched_at is None and scope is not None and event == "acquired":
                    asked = parse_qs(scope.get("query_string", b"").decode("latin-1"))
                    if asked.get("q", [""])[0].casefold() == QUERY:
                        self.searched_at, opens = time.time(), self.way.startswith("open")
            self.note(event, pool=name, lent=lent, ms=round(elapsed_ms, 1),
                      route=foreground_requests.request_route(scope) if scope is not None else threading.current_thread().name)
            if opens:
                browse = next(one for key, one in tuple(pools._pools.items()) if len(key) == 2 and key[1] == "browse")
                with pools._resize_lock:
                    minimum, size = browse.min_size, browse.get_stats()["pool_size"]
                    self.note("asked for one more", pool="browse", open=size)
                    browse.resize(min(size + 1, browse.max_size), browse.max_size)
                    browse.resize(minimum, browse.max_size)
            return observe(observer, event, workload=workload, elapsed_ms=elapsed_ms, pool=pool)

        def configured(connection, pool_key, warmer_key):
            self.note("opened", pool=str(pool_key[1]))
            return configure(connection, pool_key, warmer_key)

        def warmed(connection, reads):
            self.note("warm-up begins")
            try:
                return warm(connection, reads)
            finally:
                self.note("warm-up ends", whole=bool(getattr(connection, "_album_haven_warmed", False)))

        def warmed_later(pool_key, reads):
            if self.way == "open, not warmed" and self.searched_at is not None:
                return None
            return warm_later(pool_key, reads)

        pools._observe_pool_lease, pools._configure_new_connection = observed, configured
        pools._warm_connection, pools._warm_pool_later = warmed, warmed_later

    def write(self) -> None:
        searched = self.searched_at
        near = [] if searched is None else [
            {**event, "at": round((event["at"] - searched) * 1000)} for event in tuple(self.events)
            if searched - BEFORE_SECONDS <= event["at"] <= searched + AFTER_SECONDS]
        openings = [[event["pool"], None if searched is None else round(event["at"] - searched, 1)]
                    for event in tuple(self.events) if event["what"] == "opened"]
        print("[pool-probe] " + json.dumps({
            "start": self.start, "way": self.way, "searched_at": searched, "most_lent": dict(self.most),
            "opened": openings, "near": near}, separators=(",", ":")), flush=True)


def install() -> _Probe | None:
    start = os.environ.get("PLAYWRIGHT_PERF_VERIFICATION_ATTEMPT")
    if os.environ.get("GITHUB_ACTIONS") != "true" or not start:
        return None
    probe = _Probe(int(start))
    probe.install()
    return probe
