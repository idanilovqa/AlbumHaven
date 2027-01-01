"""Planner statistics inside a bulk scan save (migration 0486)."""
from __future__ import annotations

from collections.abc import Iterator
import logging
from typing import Any

_LOGGER = logging.getLogger(__name__)

# A save is bulk when it writes more tracks than this. Below it, reading whole tables per row stays under about half a
# million rows, which costs less than the analyzes would.
BULK_SAVE_TRACKS = 500
# ... and more than this many times the tracks the planner knows of. A table that grew less keeps usable plans: the
# server's own analyze follows a tenth of growth. So a rescan of a known library never analyzes.
BULK_SAVE_GROWTH = 4
# The first refresh inside a row-by-row upsert. At 300 rows the planner prices a lookup by key below reading the whole
# table; at 100 it does not, and that plan would last for the rest of the upsert.
FIRST_REFRESH_ROWS = 300


class BulkSaveStatistics:
    """Refreshes the statistics of the tables a bulk scan save fills, in the save's own transaction, a fixed number
    of times. Any other save, and one whose role may not analyze, runs exactly as without it.

    Each refresh holds SHARE UPDATE EXCLUSIVE on those tables until the save commits. Readers and row writers do not
    wait for it. Two saves never meet there, because each first takes the inventory publication lock; the server's
    own vacuum skips a locked table; and a concurrent index build waits for a save that wrote its table anyway.

    A new library's first scan refreshes once after its own commit, in a transaction that does nothing else and
    without that lock: no save waits for it, and it can at most wait for another refresh."""

    def __init__(self, connection: Any, track_count: int, *, whole_snapshot: bool) -> None:
        self._connection = connection
        self._active = whole_snapshot and track_count > BULK_SAVE_TRACKS and self._may_refresh(track_count)

    def _may_refresh(self, track_count: int) -> bool:
        row = self._connection.execute(
            """select tracks.reltuples as known_tracks,
                      coalesce(has_function_privilege(
                        to_regprocedure('library.analyze_bulk_scan_save_tables()'), 'execute'), false) as allowed
               from pg_class tracks where tracks.oid = 'library.local_tracks'::regclass"""
        ).fetchone()
        if track_count <= BULK_SAVE_GROWTH * row["known_tracks"]:  # -1: never analyzed
            return False
        if not row["allowed"]:
            _LOGGER.warning("This bulk library save runs without refreshed table statistics and may be slow: "
                            "library.analyze_bulk_scan_save_tables() is missing or not granted to the app role.")
        return row["allowed"]

    def refresh(self) -> None:
        if self._active:
            self._connection.execute("select library.analyze_bulk_scan_save_tables()")

    def parts(self, rows: list[dict[str, object]], *, first: int | None = None) -> Iterator[list[dict[str, object]]]:
        """`rows` for a row-by-row upsert, whole or as the `first` ones and the rest, with a refresh after each part."""
        if not self._active:
            yield rows
            return
        split = len(rows) if first is None else first
        for part in (rows[:split], rows[split:]):
            if part:
                yield part
                self.refresh()
