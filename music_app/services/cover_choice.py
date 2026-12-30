"""Whether the user chose an album's cover in the app: the one test for everything that changes a cover by itself.

A real choice is one of three things, and each of them blocks an automatic change (the other cover is then only
suggested): a cover saved as an explicit choice; an ordered selection a person saved; a save of the user's that was
accepted for the album (migration 0322). A saved origin "user" with none of these is no choice: albums from before
origins were kept carry it, and nothing tells them apart, so it never blocks.
"""
from __future__ import annotations

from collections.abc import Mapping


def metadata_says_chosen(metadata: Mapping[str, object] | None) -> bool:
    """What the album's own metadata says of a choice, to the letter as ``library.cover_is_chosen`` reads it in SQL
    (migration 0710): explicit provenance, or an origin "user" with an ordered selection that is not the app's own."""
    metadata = metadata or {}
    return (metadata.get("cover_selection_provenance") == "explicit"
            or metadata.get("cover_selection_origin") == "user" and "selected_covers" in metadata
            and metadata.get("selected_covers_by") != "app")


def user_chose_the_cover(*, by_metadata: object, save_accepted: object) -> bool:
    """``by_metadata``: ``metadata_says_chosen``, or the album row's ``chosen`` (the SQL function over the same metadata).
    ``save_accepted``: the album has an accepted save order."""
    return bool(by_metadata or save_accepted)
