"""Read-only: the folders a "folder of its own numbering is its own release" rule would catch (not built).

Lists every folder that holds songs of an album whose main folder is another one, numbered 1..n without gaps,
with at least one song at another position than on the album: the album, the folder's songs with both
positions, and whether a stored MusicBrainz or Discogs release has exactly those songs by title and length.
Folder names only, never a path. It writes nothing; its connection is read-only.

    python scripts/ep_folders_dry_run.py
"""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: Sequence[str] | None = None, *, config: dict[str, object] | None = None, connect=None) -> int:
    import argparse

    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(
        tuple(sys.argv[1:] if argv is None else argv))
    from music_app.services import ep_folder_dry_run
    from music_app.services.relation_projection_postgres import _connect

    if config is None:
        from music_app import _build_runtime_config

        config = _build_runtime_config()
    connect = connect or (lambda: _connect(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")))
    with connect() as connection:
        connection.execute("set transaction read only")
        ep_folder_dry_run.dry_run(connection, report=lambda line: print(line, flush=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
