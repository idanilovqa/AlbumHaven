"""One box album from a box folder's CD folders, each part tagged as its own title and credit.

In one album folder (the build's bucket container, which CD folders fold to) and one edition, the buckets whose
album titles share the part before ": ", whose files all sit in disc folders on different discs, and whose credits
share their leading name, are one album: the shared title and name, each disc subtitled with the rest of its own
title. The build joins copies, so the stored tags never change. When the release matcher has decided the box's
release, that release names the album instead; this is the local name until then, never an invented one.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import MutableMapping
from pathlib import PureWindowsPath

from music_app.services.album_local_membership import DISC_FOLDER

BucketKey = tuple[str, str, str]  # (container, folded album title, folded edition)
_CREDIT_JOINER = re.compile(r"\s+(?:with|feat\.?|featuring|and|&)\s+|\s*,\s*", re.IGNORECASE)


def _leading_name(credit: object) -> str:
    return _CREDIT_JOINER.split(str(credit or "").strip(), maxsplit=1)[0].strip()


def _in_disc_folder(entry: dict[str, object]) -> bool:
    return bool(DISC_FOLDER.search(PureWindowsPath(str(entry.get("path") or "").replace("/", "\\")).parent.name))


def _discs(files: list[dict[str, object]]) -> set[int] | None:
    found = set()
    for entry in files:
        try:
            found.add(int(str(entry.get("disc_number") or "").strip()))
        except ValueError:
            return None
    return found


def join_box_discs(buckets: MutableMapping[BucketKey, list[dict[str, object]]]) -> None:
    """Moves the parts of each box into one bucket under the shared title, in place."""
    by_box: dict[BucketKey, list[BucketKey]] = defaultdict(list)
    for key in buckets:
        prefix, separator, rest = key[1].partition(": ")
        if separator and prefix.strip() and rest.strip():
            by_box[(key[0], prefix.strip(), key[2])].append(key)
    for home, keys in by_box.items():
        if len(keys) < 2 or home in buckets:
            continue
        parts = [buckets[key] for key in keys]
        discs = [_discs(files) for files in parts]
        names = {_leading_name(entry.get("album_artist") or entry.get("artist")).casefold()
                 for files in parts for entry in files}
        if (None in discs or sum(map(len, discs)) != len(set().union(*discs)) or len(names) != 1 or "" in names
                or not all(_in_disc_folder(entry) for files in parts for entry in files)):
            continue
        joined = buckets.setdefault(home, [])
        for _first, key in sorted(zip(map(min, discs), keys)):
            for entry in buckets.pop(key):
                title, _separator, subtitle = str(entry.get("album") or "").partition(": ")
                joined.append({**entry, "album": title.strip(),
                               "album_artist": _leading_name(entry.get("album_artist") or entry.get("artist")),
                               "disc_subtitle": entry.get("disc_subtitle") or subtitle.strip()})
