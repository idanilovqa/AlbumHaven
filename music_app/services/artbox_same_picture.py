"""Owner rule (2026-12-08): one picture is never saved into both Album Details artboxes.

Sameness is judged by the picture signatures the album folder's stored cover listing holds
(`picture_signature.same_picture`), and the same file is always the same picture. A picture already
saved in the artbox it is saved into again is kept: Dragonland – Holy Wars' saved shared choice stays
allowed while it remains selected, and once it is unselected the rule applies to it too.

A save reads what it compares in one statement, on the connection it already holds.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import os

from music_app.services.picture_signature import same_picture

FIRST_ARTBOX_REFUSAL = "This art is already in the first artbox"
SECOND_ARTBOX_REFUSAL = "This art is already in the second artbox"

# One row, keyed by the album and its folder: the first artbox's saved local pictures (the album cover and its
# numbered selection), the second artbox's saved local picture, and the folder listing's picture signatures.
ARTBOX_PICTURES_SQL = """
with album as (
  select cover_path, metadata from library.local_albums where id = %(album_id)s
), first_artbox as (
  select album.cover_path as path from album where album.cover_path is not null
  union
  select selected ->> 'path' from album
  cross join jsonb_array_elements(case when jsonb_typeof(album.metadata -> 'selected_covers') = 'array'
    then album.metadata -> 'selected_covers' else '[]'::jsonb end) as selected
  where selected ->> 'kind' = 'local' and selected ->> 'path' is not null
), second_artbox as (
  select cover_path as path from library.local_album_additional_artworks
  where album_id = %(album_id)s and source_kind = 'local' and cover_path is not null
), listed as (
  select candidate from library.local_cover_inventories as inventory
  cross join jsonb_array_elements(inventory.candidates) as candidate
  where inventory.library_id = (select library_id from library.local_albums where id = %(album_id)s)
    and inventory.root_path = %(root)s and candidate ? 'picture_signature'
)
select
  coalesce((select jsonb_agg(path) from first_artbox), '[]'::jsonb) as first_artbox,
  coalesce((select jsonb_agg(path) from second_artbox), '[]'::jsonb) as second_artbox,
  coalesce((select jsonb_object_agg(candidate ->> 'path', candidate -> 'picture_signature') from listed),
    '{}'::jsonb) as signatures
"""


class SamePictureRefused(RuntimeError):
    """A save named a picture the other artbox already uses; the message is the readable answer."""


def path_key(path: object) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def repeats_other_artbox(
    chosen: Iterable[object], other: Iterable[object], *, kept: Iterable[object] = (),
    signatures: Mapping[str, str | None],
) -> bool:
    """Whether a newly chosen picture is the same file as, or looks the same as, one the other artbox uses."""
    signatures = {path_key(path): signature for path, signature in signatures.items()}
    kept_keys = {path_key(path) for path in kept if path}
    other_keys = {path_key(path) for path in other if path}
    other_signatures = [signatures.get(key) for key in other_keys]
    for path in chosen:
        key = path_key(path)
        if key in kept_keys:
            continue
        if key in other_keys:
            return True
        mine = signatures.get(key)
        if mine and any(same_picture(mine, theirs) for theirs in other_signatures):
            return True
    return False


def refuse_repeated_picture(connection, *, album_id: int, album_root, chosen: Iterable[object], into_first: bool) -> None:
    """Raise `SamePictureRefused` when a newly chosen local picture repeats the other artbox's.

    Runs one statement on the save's own connection; nothing is read when nothing local is chosen."""
    from music_app.services.local_cover_inventory import root_key

    chosen = [path for path in chosen if path]
    if not chosen:
        return
    row = connection.execute(ARTBOX_PICTURES_SQL, {
        "album_id": album_id, "root": root_key(album_root) if album_root is not None else None,
    }).fetchone()
    first, second, signatures = (
        (row["first_artbox"], row["second_artbox"], row["signatures"]) if isinstance(row, Mapping) else row
    )
    first, second = list(first or []), list(second or [])
    other, kept = (second, first) if into_first else (first, second)
    if repeats_other_artbox(chosen, other, kept=kept, signatures=dict(signatures or {})):
        raise SamePictureRefused(SECOND_ARTBOX_REFUSAL if into_first else FIRST_ARTBOX_REFUSAL)
