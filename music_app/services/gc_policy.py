"""Keeps the cyclic garbage collector's full passes short in the long-running server.

A full collection stops every thread while it walks every object the collector tracks. Once
start-up is done the process holds a large set that lives for good (modules, classes, warmed
caches); walking it again on every pass made each full pass take 50-170 ms on CI hosts, so a
save that allocates heavily paused the requests running beside it for that long, often twice in
a row. Frozen once warm-up is done, that set moves to the permanent generation and later passes
walk only what was created since. Objects freed by reference counting are still freed.
"""

from __future__ import annotations

import gc


def freeze_startup_objects() -> int:
    """Collects once, then freezes every survivor; returns how many objects are frozen."""
    gc.collect()
    gc.freeze()
    return gc.get_freeze_count()
