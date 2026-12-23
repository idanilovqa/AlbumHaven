"""One-time: give the parts of albums separated before carry-over what the album held at the split.

A part takes only what it lacks and what its album held unchanged since the part was created (its album
rating, disc ratings of its discs, artist identity, ignored versions, manual version links, album-wide
Problematic Files ignores); everything else the album changed later is listed, not copied. Dry run by default.

    python scripts/carry_album_parts_once.py           list the parts and what cannot be copied; change nothing
    python scripts/carry_album_parts_once.py --apply   copy what is proven, in one transaction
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
    parser.add_argument("--apply", action="store_true", help="copy what is proven (default: list only)")
    arguments = parser.parse_args(tuple(sys.argv[1:] if argv is None else argv))

    from music_app.services.album_part_carry_over import repair_earlier_splits
    from music_app.services.relation_projection_postgres import _connect

    if config is None:
        from music_app import _build_runtime_config

        config = _build_runtime_config()
    connect = connect or (lambda: _connect(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")))
    with connect() as connection:
        repair_earlier_splits(connection, apply=arguments.apply, report=lambda line: print(line, flush=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
