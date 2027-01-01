"""One-time: decide again the grouping of albums scanned before the current grouping rules (migration 0444).

Albums go in keyed batches by album id. The folder rule (album_separation_postgres) decides each album's parts
again; an album that separates or joins again is published and queued for MusicBrainz matching again, and
only such an album. Each batch commits with the resume point, so a stopped run continues after its last
finished batch, and the end marks the backfill ready. Use the same environment as the app's launcher; the app
may run, since each batch takes the publication locks a save takes. Dry run by default: it lists how each
album would split and changes nothing.

    python scripts/regroup_albums_once.py           list the albums that would change; change nothing
    python scripts/regroup_albums_once.py --apply   regroup them, with progress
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
    parser.add_argument("--apply", action="store_true", help="regroup the albums (default: list them only)")
    arguments = parser.parse_args(tuple(sys.argv[1:] if argv is None else argv))

    from music_app.services import album_regroup_backfill
    from music_app.services.relation_projection_postgres import _connect

    if config is None:
        from music_app import _build_runtime_config

        config = _build_runtime_config()
    connect = connect or (lambda: _connect(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")))
    report = lambda line: print(line, flush=True)
    with connect() as connection:
        if not arguments.apply:
            album_regroup_backfill.dry_run(connection, report=report, config=config)
            report("Dry run only; pass --apply to regroup them.")
            return 0
        try:
            album_regroup_backfill.apply(connection, config, report=report)
        except RuntimeError as error:
            # A batch the publication refuses (an index not ready, reconciliation pending) rolls back whole; the
            # next run resumes at that batch.
            connection.rollback()
            report(f"Stopped: {error} Run again once the library is ready; it resumes where it stopped.")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
