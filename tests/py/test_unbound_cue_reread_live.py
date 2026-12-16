"""The one-time re-read of image albums whose CUE sheet never bound (scripts/reread_unbound_cue_images.py), on real
PostgreSQL.

A CUE sheet always wins: an image renamed after its sheet was written still shows the sheet's tracks, never the
image and never both. A sheet stored before the sheet bound to its folder's one image is listed; its re-read goes
through the watcher's targeted reconciliation and stores the sheet's tracks. A sheet beside two images is never
listed: which one it plays is unknown.
"""
from __future__ import annotations

from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_cue_scan_publication_live import _cue_state, _publish_walked_scan
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

SHEET = """PERFORMER "Owner"
TITLE "{album}"
FILE "{album}.by.uploader.flac" WAVE
  TRACK 01 AUDIO
    TITLE "First"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "Second"
    INDEX 01 00:10:00
"""


def _image(fixture, folder, name):
    entry = fixture.entry(f"Owner/{folder}/{name}.flac", album=folder)
    entry.update(album_artist="Owner", duration_seconds=20, embedded_cue=None)
    return entry


def test_live_an_unbound_sheet_beside_one_image_is_reread_into_its_tracks_and_never_beside_two(
        watcher_repair_inventory, monkeypatch, capsys):
    from music_app.services import library_indexing, unbound_cue_reread

    fixture = watcher_repair_inventory
    root = Path(fixture.roots[0]["path"])
    images = [_image(fixture, "Concert", "Concert"), _image(fixture, "Pair", "Pair"), _image(fixture, "Pair", "Encore")]
    for folder in ("Concert", "Pair"):
        (root / "Owner" / folder / f"{folder}.cue").write_text(SHEET.format(album=folder), encoding="utf-8")
    fixture.seed(*images)

    # Stored as before the fix: neither sheet plays a file.
    with monkeypatch.context() as before:
        before.setattr(library_indexing, "sheet_image", lambda *_args: None)
        stored = library_indexing.discover_cue_sources(
            root, [root / "Owner" / folder / f"{folder}.cue" for folder in ("Concert", "Pair")],
            metadata_by_path={entry["path"]: entry for entry in images}, supported_extensions={".flac"},
            root_id=fixture.roots[0]["id"])
        _publish_walked_scan(fixture, {entry["path"]: entry for entry in images}, stored, monkeypatch)
    programs, tracks, _albums = _cue_state(fixture)
    assert [programs[f"Owner/{folder}/{folder}.cue"]["is_active"] for folder in ("Concert", "Pair")] == [False, False]
    assert tracks == []

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        found = unbound_cue_reread.candidates(connection)
        concert = connection.execute(
            "select id from library.local_albums where title = 'Concert'").fetchone()["id"]
    assert [(row["album_id"], Path(row["image_path"]).name) for row in found] == [(concert, "Concert.flac")]

    script = _script()
    assert script.main([], config=fixture.config, connect=lambda: isolatedPostgres._connect(fixture.runtime_url)) == 0
    assert f"never bound to the image: 1\nalbum {concert}\n" in capsys.readouterr().out

    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    def reader(path):
        entry = {**_image(fixture, path.parent.name, path.stem)}
        entry["mtime"], entry["size"] = path.stat().st_mtime, path.stat().st_size
        return entry

    reconciler = TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots, metadata_reader=reader)
    totals = unbound_cue_reread.reread(
        found, reconcile=lambda request: reconciler.reconcile(request, require_stable_writes=False),
        connect=lambda: isolatedPostgres._connect(fixture.runtime_url), report=print)

    assert totals == {"split": 1, "missing": 0, "not_split": 0}
    programs, tracks, _albums = _cue_state(fixture)
    sheet = "Owner/Concert/Concert.cue"
    assert (programs[sheet]["is_valid"], programs[sheet]["is_active"], programs[sheet]["problems"]) == (True, True, [])
    assert tracks == [(sheet, "First", "Concert"), (sheet, "Second", "Concert")]
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        # Never both: the image is the active sheet's media, which the album's track list shows in its place
        # (library_browse_postgres' eligible album tracks).
        media = connection.execute(unbound_cue_reread._OUTCOME_SQL, {"path": found[0]["image_path"]}).fetchone()
        assert unbound_cue_reread.candidates(connection) == []
    assert media["cue_tracks"] == 2


def _script():
    import importlib.util

    path = Path(__file__).parents[2] / "scripts" / "reread_unbound_cue_images.py"
    spec = importlib.util.spec_from_file_location("reread_unbound_cue_images", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
