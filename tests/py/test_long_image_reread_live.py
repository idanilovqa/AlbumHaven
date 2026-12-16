"""The one-time re-read of long single-file albums (scripts/reread_long_single_file_albums.py) on real PostgreSQL.

Only a single live file of 20 minutes or more, never read for an embedded CUE sheet, is listed. Its re-read goes
through the watcher's targeted reconciliation: an embedded sheet becomes CUE tracks, and the file is no longer
listed, with or without a sheet.
"""
from __future__ import annotations

from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

SHEET = """PERFORMER "Image Artist"
TITLE "Image Album"
FILE "{name}" WAVE
  TRACK 01 AUDIO
    TITLE "Opening"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "Closing"
    INDEX 01 12:00:00
"""


def _image(fixture, folder, album, duration, *, read=False):
    entry = fixture.entry(f"Image Artist/{folder}/{album}.flac", album=album, artist="Image Artist")
    entry.update(album_artist="Image Artist", duration_seconds=duration)
    if read:
        entry["embedded_cue"] = None
    return entry


def test_live_only_unread_long_single_file_albums_are_listed_and_a_reread_splits_an_embedded_sheet(
        watcher_repair_inventory, capsys):
    fixture = watcher_repair_inventory
    two = [fixture.entry(f"Image Artist/Two/{number}.flac", album="Two Files", artist="Image Artist")
           for number in (1, 2)]
    for entry in two:
        entry.update(album_artist="Image Artist", duration_seconds=1500)
    fixture.seed(
        _image(fixture, "Sheet", "With Sheet", 1500), _image(fixture, "Plain", "No Sheet", 1300),
        _image(fixture, "Short", "Short One", 1100), _image(fixture, "Read", "Already Read", 1500, read=True),
        *two,
    )
    from music_app.services import long_image_reread
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        found = long_image_reread.candidates(connection)
    assert sorted(Path(row["private_path"]).stem for row in found) == ["No Sheet", "With Sheet"]

    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    def reader(path):
        entry = {**_image(fixture, path.parent.name, path.stem, 1500 if path.stem == "With Sheet" else 1300)}
        entry["embedded_cue"] = SHEET.format(name=path.name) if path.stem == "With Sheet" else None
        entry["mtime"], entry["size"] = path.stat().st_mtime, path.stat().st_size
        return entry

    reconciler = TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots, metadata_reader=reader)
    script = _script()
    assert script.main([], config=fixture.config, connect=lambda: isolatedPostgres._connect(fixture.runtime_url)) == 0
    assert "never read for an embedded CUE sheet: 2" in capsys.readouterr().out

    totals = long_image_reread.reread(
        found, reconcile=lambda request: reconciler.reconcile(request, require_stable_writes=False),
        connect=lambda: isolatedPostgres._connect(fixture.runtime_url), report=print)

    assert totals == {"split": 1, "no_sheet": 1, "missing": 0, "not_read": 0}
    assert "[2/2]" in capsys.readouterr().out
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert long_image_reread.candidates(connection) == []


def _script():
    import importlib.util

    path = Path(__file__).parents[2] / "scripts" / "reread_long_single_file_albums.py"
    spec = importlib.util.spec_from_file_location("reread_long_single_file_albums", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
