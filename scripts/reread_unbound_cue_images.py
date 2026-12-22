"""One-time: re-read the image albums whose CUE sheet never bound to the image, that show two track sets, or that
show a short pregap as its own hidden track.

A CUE sheet always wins: an image with a sheet shows that sheet's tracks, one set. Listed: a sheet whose FILE line
names a file its folder lacks (it now plays the folder's one audio file), a WavPack disc image stored without a
duration beside its sheet (or alone, read again for its length), and an image both its folder's sheet and the
cuesheet in its own tags played (the folder's sheet now wins), and an image whose sheet's pregap under ten seconds
is still its own "Hidden Track One Audio" track (it now plays as the start of track 1). This re-reads exactly those
sheets and images, one folder at a time, through the watcher's targeted reconciliation, so each image becomes one
sheet's tracks.

Order: stop the app (every writer), apply the migrations, run this, then start the app. Use the same
environment as the app's launcher. Dry run by default: it prints the count and the album ids.

    python scripts/reread_unbound_cue_images.py           list the albums; change nothing
    python scripts/reread_unbound_cue_images.py --apply   re-read them, with progress

A rerun lists only the images still unbound, doubled or with a short hidden track, so a stopped run continues where
it ended.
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
    print("Image albums whose CUE sheet never bound to the image, bound twice or keeps a short hidden track,"
          " or whose lone WavPack image has no length:"
          f" {len(found)}", flush=True)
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
    print("Done: {split} split into one CUE track set, {timed} given their length, {missing} file missing,"
          " {not_split} not split, {not_timed} still without a length.".format(**totals), flush=True)
    return 1 if totals["not_split"] or totals["not_timed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
