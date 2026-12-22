"""Owner rule (2026-11-29): a track whose Album tag is non-empty belongs to that album.

An exception (Interview, Non-album rarity, a Custom Collection) and a non-empty Album tag never coexist
after a save, in the files or in the library: setting an exception clears the Album tag, and setting a
non-empty Album tag clears the exception. The client confirms either change first; this rule keeps it
true for every save path (Edit Tags, Problematic Files, Loose Tracks and restart recovery).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping


class AlbumExceptionConflict(ValueError):
    """One save asked for both a non-empty Album tag and an exception on the same track."""


def resolve_album_exception(
    entry: Mapping[str, object],
    repairs: dict[str, str],
    app_owned_updates: dict[str, str],
    *,
    normalize_exception: Callable[[object], str],
) -> None:
    """Adjust one track's requested edits in place so the saved Album tag and exception never coexist.

    ``repairs`` are the file tag changes and ``app_owned_updates`` the library-owned exception and
    collection changes. A track neither edit touches keeps what it has (a legacy pair is left to the
    next edit of either field)."""
    sets_album = "album" in repairs and bool(str(repairs["album"] or "").strip())
    sets_exception = "exception_type" in app_owned_updates and bool(
        normalize_exception(app_owned_updates["exception_type"])
    )
    if sets_album and sets_exception:
        raise AlbumExceptionConflict(
            "A track with an Album tag belongs to that album and can't also have an exception."
        )
    album = str(repairs.get("album", entry.get("album")) or "").strip()
    exception = normalize_exception(app_owned_updates.get("exception_type", entry.get("exception_type")))
    if not album or not exception:
        return
    if sets_exception:
        repairs["album"] = ""
    elif sets_album:
        app_owned_updates["exception_type"] = ""
