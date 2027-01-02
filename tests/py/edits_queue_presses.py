"""What an Edits Queue row says after each press, one table for the page (tests/js/runtime/musicbrainz-corrections.test.js)
and for the reads of the queue."""
from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

PRESSES = json.loads((Path(__file__).parents[1] / "fixtures" / "edits-queue-row-after-each-press.json").read_text("utf-8"))
KEYS = ("album_key", "field", "disc_number", "track_number", "current_value", "proposed_value")


def row_says(row: Mapping[str, object], name: str) -> dict[str, object]:
    """What the page tells of a row it reads (musicbrainz-corrections.js: editsQueueWhereText); ``name``: the row's own
    name its change is about."""
    app = row["state"] != "undone" and (row["state"] != "pending" or row["shown"])
    return {"state": row["state"], "section": row["section"], "app": "new" if app else "old",
            "file": "new" if row["state"] == "written" else "at the next write" if row["to_write"] else "old",
            "named": {row["proposed_value"]: "new", row["current_value"]: "old"}[row[name]]}
