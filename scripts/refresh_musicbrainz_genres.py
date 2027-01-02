"""Store MusicBrainz's official genre list from the mirror and reclassify every stored tag.

An explicit operator job (migration 0412): the app never refreshes the list on its own. It prints
its progress and only counts, never the database URL.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
from typing import Any, TextIO


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    catalog_factory: Callable[[Mapping[str, object]], Any] | None = None,
    client_factory: Callable[[Mapping[str, object]], Any] | None = None,
) -> int:
    output = sys.stdout if stdout is None else stdout
    errors = sys.stderr if stderr is None else stderr
    environment = os.environ if environ is None else environ
    arguments = _parser().parse_args(tuple(sys.argv[1:] if argv is None else argv))
    config = {key: str(environment.get(key) or "").strip() for key in (
        "ALBUM_HAVEN_APP_DATABASE_URL", "MUSICBRAINZ_BASE_URL", "MUSICBRAINZ_USER_AGENT")}
    last_phase: dict[str, object] = {}

    def progress(step: Mapping[str, object]) -> None:
        phase = str(step.get("phase"))
        if phase == "done":
            return
        # One line per step; the final count of each phase is always printed.
        last_phase.update(step)
        print(f"{phase}: {step.get('done')} of {step.get('total')}", file=output, flush=True)

    try:
        if catalog_factory is None:
            from music_app.services.musicbrainz_genre_catalog_postgres import MusicBrainzGenreCatalogPostgres

            catalog_factory = MusicBrainzGenreCatalogPostgres
        if client_factory is None:
            from music_app.services.musicbrainz_client import MusicBrainzClient

            def client_factory(values: Mapping[str, object]) -> Any:
                return MusicBrainzClient(base_url=str(values.get("MUSICBRAINZ_BASE_URL") or ""),
                                         user_agent=str(values.get("MUSICBRAINZ_USER_AGENT") or "Album Haven"))
        result = catalog_factory(config).refresh(
            client_factory(config), now=datetime.now(timezone.utc), progress=progress,
            batch_size=arguments.batch_size)
    except Exception as error:
        print(f"MusicBrainz genre refresh failed: {type(error).__name__}.", file=errors)
        return 1
    print(f"Stored {result['genres']} MusicBrainz genres and classified {result['tags']} tags.", file=output)
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Store MusicBrainz's official genre list and reclassify every stored tag.")
    parser.add_argument("--batch-size", type=_batch_size, default=500)
    return parser


def _batch_size(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 5_000:
        raise argparse.ArgumentTypeError("batch size must be between 1 and 5000")
    return number


if __name__ == "__main__":
    raise SystemExit(main())
