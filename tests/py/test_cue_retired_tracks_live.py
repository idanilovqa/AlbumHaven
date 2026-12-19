"""Real-Postgres proof that a CUE track whose segment a newer sheet retires is deleted, not left without audio."""

from __future__ import annotations

from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_cue_scan_publication_live import _image_with_sheet, _publish_scan
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

_ONE_TRACK_SHEET = """PERFORMER "Owner"
TITLE "Tide Atlas"
FILE "image.flac" WAVE
  TRACK 01 AUDIO
    TITLE "First"
    INDEX 01 00:00:00
"""


def _cue_tracks(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return sorted(
            (row["title"], row["has_segment"]) for row in connection.execute("""
                select track.title, exists (select 1 from library.cue_track_segments segment
                                            where segment.track_id = track.id) as has_segment
                from library.local_tracks track where track.track_key like 'cue:%'""").fetchall()
        )


def test_live_a_sheet_that_drops_a_track_deletes_that_cue_track(watcher_repair_inventory, monkeypatch):
    fixture = watcher_repair_inventory
    image = _image_with_sheet(fixture, "Tide Atlas", album="Tide Atlas")
    _publish_scan(fixture, [image], monkeypatch)
    assert _cue_tracks(fixture) == [("First", True), ("Second", True)]

    Path(image["path"]).with_name("image.cue").write_text(_ONE_TRACK_SHEET, encoding="utf-8")
    _publish_scan(fixture, [image], monkeypatch)

    assert _cue_tracks(fixture) == [("First", True)], "the retired segment's track is gone, not left without audio"
