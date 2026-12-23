"""One-time: files a folder of their own album's songs holds lose "Duplicate track outside album folder" (0464).

That label was stored before a folder of one album's songs, complete or not, counted as the album's copy. The pass
reads only labelled files, in keyed batches by file id, and clears the label where the current rule gives none;
the cleared albums are published again. Each batch commits with the resume point, so a stopped run continues
after its last finished batch, and the end marks the pass ready: a second run does nothing. Use the same
environment as the app's launcher; the app may run, since each batch takes the publication locks a save takes.

    python scripts/relabel_album_copies_once.py   clear the labels, with progress
"""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: Sequence[str] | None = None, *, config: dict[str, object] | None = None, connect=None) -> int:
    from music_app.services import album_copy_label_pass
    from music_app.services.relation_projection_postgres import _connect

    if config is None:
        from music_app import _build_runtime_config

        config = _build_runtime_config()
    connect = connect or (lambda: _connect(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")))
    report = lambda line: print(line, flush=True)
    with connect() as connection:
        try:
            album_copy_label_pass.apply(connection, config, report=report)
        except RuntimeError as error:
            # A batch the publication refuses rolls back whole; the next run resumes at that batch.
            connection.rollback()
            report(f"Stopped: {error} Run again once the library is ready; it resumes where it stopped.")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
