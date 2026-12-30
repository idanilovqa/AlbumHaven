"""A name or number that a page writes before every track title: "Artist - Album - 01 Song".

It is removed only where it stands before every title of the page; the number may count up. So a song named like its album,
and one that begins with a number, stay whole.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

_AFTER_NAME = r"\s*(?:[-–—:|~]+|\.\s)\s*"
_NUMBER = re.compile(r"\W*0*(\d{1,3})(?:\s*[-–—.:)\]|]+\s*|\s+)(?=.*\w)")


def without_prefix(tracks: Sequence[Mapping[str, object]], *names: object) -> list[dict[str, object]] | None:
    """``tracks`` ({disc, title, …}) without the ``names`` (the artist, the album) and the number that stand before every
    title, in whatever order; None when nothing does."""
    if len(tracks) < 2:
        return None
    titles = before = [str(track["title"]) for track in tracks]
    prefixes = [re.compile(r"\W*" + r"[\W_]+".join(map(re.escape, words)) + _AFTER_NAME + r"(?=.*\w)", re.IGNORECASE)
                for name in names if (words := re.findall(r"[^\W_]+", str(name or "")))]
    numbered = False
    while True:
        shorter = next((cut for prefix in prefixes if (cut := _cut(titles, prefix))), None)
        if shorter is None and not numbered and (shorter := _cut(titles, _NUMBER)):
            numbered = True
            if not _counts_up([int(_NUMBER.match(title)[1]) for title in titles], tracks):
                break
        if shorter is None:
            break
        titles = shorter
    return [{**track, "title": title} for track, title in zip(tracks, titles)] if titles is not before else None


def _cut(titles: Sequence[str], prefix: re.Pattern[str]) -> list[str] | None:
    found = [prefix.match(title) for title in titles]
    return [title[match.end():].strip() for title, match in zip(titles, found)] if all(found) else None


def _counts_up(numbers: Sequence[int], tracks: Sequence[Mapping[str, object]]) -> bool:
    """Whether they are the tracks' own numbers: from one on, or anew on each disc."""
    on_disc: dict[object, int] = {}
    places = []
    for track in tracks:
        on_disc[track.get("disc")] = on_disc.get(track.get("disc"), 0) + 1
        places.append(on_disc[track.get("disc")])
    return list(numbers) in (places, list(range(1, len(tracks) + 1)))


__all__ = ["without_prefix"]
