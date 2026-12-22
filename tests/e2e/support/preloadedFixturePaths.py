"""The media root a prepared fixture database stores its track paths under.

A preloaded fixture's app start rebases every stored track and cover path when that root is not the runner's
media root (isolatedLibraryApp.rebase_preloaded_fixture_paths). A library image restored on another runner must
already carry this runner's root, or each start rewrites the whole library (P9-CI-047): the image restore refuses
such an image with this same reading (scripts/ci/functional-golden-image.py).
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any


def stored_media_root(connection: Any) -> Path | None:
    """The root the first stored track path sits under, or None for a library without track paths."""
    row = connection.execute(
        """
        select private_path, relative_path
        from library.local_track_files
        where nullif(relative_path, '') is not null
        order by id
        limit 1
        """
    ).fetchone()
    if row is None:
        return None
    private_path, relative_path = row
    relative_parts = PurePosixPath(str(relative_path)).parts
    if not relative_parts or any(part in {"", ".", ".."} for part in relative_parts):
        raise RuntimeError("Prepared fixture contains an invalid relative media path.")
    root = Path(str(private_path)).resolve(strict=False)
    for _part in relative_parts:
        root = root.parent
    return root
