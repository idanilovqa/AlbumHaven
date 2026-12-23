"""Albums held as one file whose CUE sheet may be written now, handed to the corrections writer's own task.

Two places learn it: the levels lane after it stores a file's levels (one_file_levels_jobs, its ``on_measured``),
and every refresh of the albums' corrections (musicbrainz_corrections_postgres), which a new decision reaches (a
rematch or a release the user picked: its levels are already there, so it is not measured again). Both only hand the
album's key over; the writer writes one album at a time, as Write to files does, and its catch-up at start finds any
album handed over while it was not listening.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable

_logger = logging.getLogger(__name__)
_listener: Callable[[list[str]], object] | None = None


def listen(listener: Callable[[list[str]], object] | None) -> None:
    """The writer's own hand-off (None: nobody listens, and the next start's catch-up writes them)."""
    global _listener
    _listener = listener


def request_sheets(album_keys: Iterable[str]) -> None:
    """Hand the albums to the writer; never raises, so the lane that learnt it goes on."""
    keys = [str(key) for key in album_keys if key]
    if not keys or _listener is None:
        return
    try:
        _listener(keys)
    except Exception as error:
        _logger.warning(f"One-file albums were not handed to the writer ({type(error).__name__}).")
