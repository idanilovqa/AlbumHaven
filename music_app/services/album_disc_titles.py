"""One album whose disc folders carry their disc marker in the album tag: "… (CD1)", "… (CD2)".

In one album folder (the build's bucket container) and one edition, the buckets of album titles that differ only
by a disc marker, for two or more different discs, are one album under the title without the marker; a file with
no disc tag takes the marker's disc. The build works on copies, so the stored tags keep the marker, which
Problematic Files names. A lone marked title keeps its name.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import MutableMapping

ALBUM_DISC_MARKER = re.compile(
    r"(?<![A-Za-z0-9])(?:cd|disc|disk)\s*[-_.]?\s*(?P<number>\d{1,2})(?![A-Za-z0-9])",
    re.IGNORECASE,
)

BucketKey = tuple[str, str, str]  # (container, folded album title, folded edition)


def clean_album_disc_marker(album_name: str) -> tuple[str, int] | None:
    """The album name without its disc marker, and the marker's disc; None without one."""
    text = str(album_name or "").strip()
    match = ALBUM_DISC_MARKER.search(text)
    if not text or not match:
        return None
    try:
        disc_number = int(match.group("number"))
    except Exception:
        return None
    if disc_number <= 0:
        return None

    cleaned = f"{text[:match.start()]}{text[match.end():]}"
    cleaned = re.sub(r"\s*[\(\[\{]\s*[\)\]\}]\s*", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"^[\s\-_.:|/]+", "", cleaned).strip()
    cleaned = re.sub(r"[\s\-_.:|/]+$", "", cleaned).strip()
    cleaned = re.sub(r"\s+([)\]\}])", r"\1", cleaned)
    cleaned = re.sub(r"([(\[\{])\s+", r"\1", cleaned)

    if not cleaned or cleaned == text:
        return None
    return cleaned, disc_number


def join_disc_marked_titles(buckets: MutableMapping[BucketKey, list[dict[str, object]]]) -> None:
    """Moves the disc-marked buckets of one title into one bucket under the unmarked title, in place."""
    marked: dict[BucketKey, dict[int, BucketKey]] = defaultdict(dict)
    for key in buckets:
        if parsed := clean_album_disc_marker(key[1]):
            title, disc = parsed
            marked[(key[0], title.casefold(), key[2])].setdefault(disc, key)
    for home, keys_by_disc in marked.items():
        if len(keys_by_disc) < 2:
            continue
        joined = buckets.setdefault(home, [])
        for disc, key in sorted(keys_by_disc.items()):
            for entry in buckets.pop(key):
                cleaned = clean_album_disc_marker(str(entry.get("album") or ""))
                joined.append({**entry, "album": cleaned[0] if cleaned else entry.get("album"),
                               "disc_number": entry.get("disc_number") or disc})
