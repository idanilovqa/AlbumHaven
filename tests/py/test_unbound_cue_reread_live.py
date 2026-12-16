"""The one-time re-read of image albums whose CUE sheet never bound (scripts/reread_unbound_cue_images.py), on real
PostgreSQL.

A CUE sheet always wins: an image shows the sheet's tracks, never the image and never both. Listed: a sheet stored
before it bound to its folder's one renamed image, and a WavPack image (a stream inside a disc image) stored
without a duration beside the sheet naming it, which could not be stored. Each re-read goes through the watcher's
targeted reconciliation and stores the sheet's tracks. A sheet beside two images is never listed: which one it
plays is unknown.
"""
from __future__ import annotations

from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_cue_scan_publication_live import _cue_state, _publish_walked_scan
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

SHEET = """PERFORMER "Owner"
TITLE "{album}"
FILE "{file}" WAVE
  TRACK 01 AUDIO
    TITLE "First"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "Second"
    INDEX 01 00:10:00
"""


def _image(fixture, folder, name, suffix=".flac", duration=20):
    entry = fixture.entry(f"Owner/{folder}/{name}{suffix}", album=folder)
    entry.update(album_artist="Owner", duration_seconds=duration, embedded_cue=None)
    return entry


def test_live_an_unbound_sheet_beside_one_image_is_reread_into_its_tracks_and_never_beside_two(
        watcher_repair_inventory, monkeypatch, capsys):
    from music_app.services import library_indexing, unbound_cue_reread

    fixture = watcher_repair_inventory
    root = Path(fixture.roots[0]["path"])
    fixture.config["SUPPORTED_EXTENSIONS"] = {".flac", ".wv"}
    images = [_image(fixture, "Concert", "Concert"), _image(fixture, "Pair", "Pair"), _image(fixture, "Pair", "Encore"),
              _image(fixture, "Untimed", "Untimed.iso", ".wv", None)]
    for folder in ("Concert", "Pair"):
        (root / "Owner" / folder / f"{folder}.cue").write_text(
            SHEET.format(album=folder, file=f"{folder}.by.uploader.flac"), encoding="utf-8")
    (root / "Owner" / "Untimed" / "Untimed.cue").write_text(
        SHEET.format(album="Untimed", file="Untimed.iso.wv"), encoding="utf-8")
    fixture.seed(*images)

    # Stored as before the fix: neither sheet plays a file.
    with monkeypatch.context() as before:
        before.setattr(library_indexing, "sheet_image", lambda *_args: None)
        stored = library_indexing.discover_cue_sources(
            root, [root / "Owner" / folder / f"{folder}.cue" for folder in ("Concert", "Pair", "Untimed")],
            metadata_by_path={entry["path"]: entry for entry in images}, supported_extensions={".flac", ".wv"},
            root_id=fixture.roots[0]["id"])
        _publish_walked_scan(fixture, {entry["path"]: entry for entry in images}, stored, monkeypatch)
    programs, tracks, _albums = _cue_state(fixture)
    assert [programs[f"Owner/{folder}/{folder}.cue"]["is_active"] for folder in ("Concert", "Pair")] == [False, False]
    assert "Owner/Untimed/Untimed.cue" not in programs, "a sheet whose image has no duration is never stored"
    assert tracks == []

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        found = unbound_cue_reread.candidates(connection)
        albums = {row["title"]: row["id"] for row in connection.execute(
            "select id, title from library.local_albums").fetchall()}
    assert [(row["album_id"], Path(row["image_path"]).name) for row in found] == sorted(
        [(albums["Concert"], "Concert.flac"), (albums["Untimed"], "Untimed.iso.wv")])

    script = _script()
    assert script.main([], config=fixture.config, connect=lambda: isolatedPostgres._connect(fixture.runtime_url)) == 0
    assert "never bound to the image: 2\n" in capsys.readouterr().out

    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    def reader(path):
        entry = {**_image(fixture, path.parent.name, path.stem, path.suffix)}
        entry["mtime"], entry["size"] = path.stat().st_mtime, path.stat().st_size
        return entry

    reconciler = TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots, metadata_reader=reader)
    totals = unbound_cue_reread.reread(
        found, reconcile=lambda request: reconciler.reconcile(request, require_stable_writes=False),
        connect=lambda: isolatedPostgres._connect(fixture.runtime_url), report=print)

    assert totals == {"split": 2, "missing": 0, "not_split": 0}
    programs, tracks, _albums = _cue_state(fixture)
    for folder in ("Concert", "Untimed"):
        sheet = f"Owner/{folder}/{folder}.cue"
        assert (programs[sheet]["is_valid"], programs[sheet]["is_active"], programs[sheet]["problems"]) == (
            True, True, [])
    assert tracks == [(f"Owner/{folder}/{folder}.cue", title, folder)
                      for folder in ("Concert", "Untimed") for title in ("First", "Second")]
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        # Never both: each image is its active sheet's media, which the album's track list shows in its place
        # (library_browse_postgres' eligible album tracks).
        media = [connection.execute(unbound_cue_reread._OUTCOME_SQL, {"path": row["image_path"]}).fetchone()
                 for row in found]
        assert unbound_cue_reread.candidates(connection) == []
    assert [row["cue_tracks"] for row in media] == [2, 2]


def _script():
    import importlib.util

    path = Path(__file__).parents[2] / "scripts" / "reread_unbound_cue_images.py"
    spec = importlib.util.spec_from_file_location("reread_unbound_cue_images", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
