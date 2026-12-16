"""One-time: re-read the image albums whose CUE sheet never bound to its renamed image.

A CUE sheet always wins: an image with a sheet shows the sheet's tracks. A sheet whose FILE line names a file its
folder lacks (the image was renamed after the sheet was written) now plays the folder's one audio file. A sheet
stored before that left its image as one track; this re-reads exactly those sheets and images, one folder at a
time, through the watcher's targeted reconciliation, so each image becomes its sheet's tracks.

Order: stop the app (every writer), apply the migrations, run this, then start the app. Use the same
environment as the app's launcher. Dry run by default: it prints the count and the album ids.

    python scripts/reread_unbound_cue_images.py           list the albums; change nothing
    python scripts/reread_unbound_cue_images.py --apply   re-read them, with progress

A rerun lists only the sheets still unbound, so a stopped run continues where it ended.
"""
from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: Sequence[str] | None = None, *, config: dict[str, object] | None = None, connect=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="re-read the listed files (default: list them only)")
    arguments = parser.parse_args(tuple(sys.argv[1:] if argv is None else argv))

    from music_app.services import unbound_cue_reread
    from music_app.services.postgres_connections import pooled_connection

    if config is None:
        from music_app import _build_runtime_config

        config = _build_runtime_config()
    connect = connect or (lambda: pooled_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")))
    with connect() as connection:
        found = unbound_cue_reread.candidates(connection)
    print(f"Image albums whose CUE sheet never bound to the image: {len(found)}", flush=True)
    for row in found:
        print(f"album {row['album_id']}", flush=True)
    if not arguments.apply:
        print("Dry run only; pass --apply to re-read them.", flush=True)
        return 0

    from music_app.services.library_roots import get_library_roots
    from music_app.services.scan_cache_persistence import select_scan_cache_adapter
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    reconciler = TargetedLibraryReconciler(
        config, repository=select_scan_cache_adapter(config), root_definitions=get_library_roots(config))
    totals = unbound_cue_reread.reread(
        found, reconcile=lambda request: reconciler.reconcile(request, require_stable_writes=False),
        connect=connect, report=lambda line: print(line, flush=True))
    print("Done: {split} split into CUE tracks, {missing} file missing, {not_split} not split.".format(**totals),
          flush=True)
    return 1 if totals["not_split"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
