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
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock


def freeze_startup_objects() -> int:
    """Freezes what exists without collecting first; returns how many objects are frozen.

    Requests are already served at this moment, and the pass stopped them all for about 80 ms, up to 257. It found
    100 objects of at most 0.2 MB: that little stays until the process ends."""
    gc.freeze()
    return gc.get_freeze_count()


_NO_FULL_PASS = 1_000_000_000
_holding = Lock()
_holders = 0
_usual_threshold = 0


@contextmanager
def without_full_passes() -> Iterator[None]:
    """For work that builds a whole library's worth of objects that all live on: no full pass runs inside the block,
    the short passes over young objects do. A rescan's load and grouping had a full pass every 1 to 3 s, each over
    everything built so far and each stopping every request, 0.1 s at first and 0.9 s at the end.

    At its end what exists is frozen, as after start-up, or the next full pass would walk all of it at once. It is
    not collected first: that is the same pass. A reference cycle that is garbage at that moment stays until the
    process ends; everything else is still freed by its reference count. Work that fails or is stopped freezes
    nothing: what it built is let go."""
    global _holders, _usual_threshold
    with _holding:
        if _holders == 0:
            young, middle, _usual_threshold = gc.get_threshold()
            gc.set_threshold(young, middle, _NO_FULL_PASS)
        _holders += 1
    finished = False
    try:
        yield
        finished = True
    finally:
        with _holding:
            _holders -= 1
            if _holders == 0:
                if finished:
                    gc.freeze()
                gc.set_threshold(*gc.get_threshold()[:2], _usual_threshold)
