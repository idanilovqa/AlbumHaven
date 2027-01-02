"""Whether MusicBrainz's source still has every name Album Haven fills in its series page with.

    python scripts/check_musicbrainz_series_form.py

Reads the public source files named in ``musicbrainz_seeding.SERIES_SOURCE`` from GitHub, at the branch musicbrainz.org
runs, and compares them with the names the app uses. It opens no page of musicbrainz.org and sends nothing there.
Exit code 0: every name is still there. 1: something is gone, and the page needs repair in ``musicbrainz_seeding``.
2: GitHub did not answer, so nothing is known. A file that changed and still has every name is only mentioned.
"""
from __future__ import annotations

import hashlib
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from music_app.services.musicbrainz_seeding import SERIES_SOURCE  # noqa: E402


def read_source(path: str) -> bytes | None:
    """The file as it is now; None when it is no longer there."""
    url = f"https://raw.githubusercontent.com/{SERIES_SOURCE['repository']}/{SERIES_SOURCE['branch']}/{path}"
    try:
        with urllib.request.urlopen(url, timeout=30) as answer:
            return answer.read()
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def check(read: Callable[[str], bytes | None] = read_source) -> tuple[list[str], list[str]]:
    """``(broken, changed)``: what the app relies on that is gone, and the files that only changed since they were read."""
    broken, changed = [], []
    for path, file in SERIES_SOURCE["files"].items():
        source = read(path)
        if source is None:
            broken.append(f"{path} is gone.")
            continue
        text = source.decode("utf-8", "replace")
        missing = [f"{path} no longer has: {needed}" for needed in file["has"] if needed not in text]
        broken += missing
        if not missing and hashlib.sha1(b"blob %d\0" % len(source) + source, usedforsecurity=False).hexdigest() != file["blob"]:
            changed.append(path)
    return broken, changed


def main() -> int:
    try:
        broken, changed = check()
    except OSError as error:
        print(f"GitHub did not answer ({type(error).__name__}). Nothing was checked.")
        return 2
    for path in changed:
        print(f"Changed since {SERIES_SOURCE['read_on']}, every name still there: {path}")
    for line in broken:
        print(f"BROKEN: {line}")
    print("The series page needs repair: see musicbrainz_seeding.SERIES_SOURCE." if broken
          else "Every name the app uses is still in MusicBrainz's source.")
    return 1 if broken else 0


if __name__ == "__main__":
    raise SystemExit(main())
