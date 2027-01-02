"""The covers of a bonus join whose two albums each hold a cover chosen in the app.

Such a join is applied like any other (album_bonus_join_apply). The joined album then shows both: its own saved
covers first, in their order, then the bonus album's that are other pictures, up to the three a saved selection holds
(ordered_cover_references). Nothing new is stored: it is the album's saved cover selection, the one Album Details
saves. The album's main cover stays its own.

Two covers are one picture when they are the same source (the same file, the same address), or two files whose
stored picture signatures say so (picture_signature.same_picture, from the folders' stored cover listings). No file
is opened here: a file without a stored signature is another picture. With nothing to add, the album keeps the one
cover and no selection is made.

The main album's row remembers what it showed before (``cover_before_join``, as for a cover the join carries:
album_part_carry_over.COVER_ON_BONUS_JOIN_SQL) and shows it again when the join is no longer applied, unless its
covers were changed since. The bonus album's row keeps its own throughout.

Keyed reads: the joined records' two albums, then the listings of those covers' folders. One write for the batch.
"""
from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from music_app.services.album_part_carry_over import COVER_KEYS
from music_app.services.artbox_same_picture import path_key
from music_app.services.local_cover_inventory import root_key
from music_app.services.ordered_cover_references import project_selected_cover_metadata
from music_app.services.ordered_cover_selection import current_cover_reference, source_identity
from music_app.services.picture_signature import same_picture

_MOST = 3
# The joined records whose two albums each hold a cover chosen in the app, a main album's first join first. A main
# album that remembers a join's cover already takes no other.
_BOTH_CHOSEN_SQL = """
select main.id as album_id, joins.bonus_album_key, main.cover_path, main.metadata,
       bonus.cover_path as bonus_cover_path, bonus.metadata as bonus_metadata
from library.album_bonus_joins joins
join library.local_albums main on main.library_id = joins.library_id and main.album_key = joins.main_album_key
join library.local_albums bonus on bonus.library_id = joins.library_id and bonus.album_key = joins.bonus_album_key
where joins.library_id = %(library_id)s and joins.bonus_album_key = any(%(keys)s::text[])
  and joins.state = 'joined' and main.id <> bonus.id
  and main.metadata ->> 'cover_selection_provenance' = 'explicit'
  and bonus.metadata ->> 'cover_selection_provenance' = 'explicit'
  and not main.metadata ? 'cover_before_join'
order by main.id, joins.bonus_disc nulls last, joins.bonus_album_key
"""
_SIGNATURES_SQL = """
select candidate ->> 'path' as path, candidate ->> 'picture_signature' as signature
from library.local_cover_inventories inventory
cross join jsonb_array_elements(inventory.candidates) as candidate
where inventory.library_id = %(library_id)s and inventory.root_path = any(%(roots)s::text[])
  and candidate ? 'picture_signature'
"""
_SHOW_SQL = """
update library.local_albums target
set metadata = target.metadata || given.patch
from jsonb_to_recordset(%(rows)s::jsonb) as given(album_id bigint, patch jsonb)
where target.id = given.album_id
"""


def _covers(cover_path: object, metadata: object) -> list[dict[str, object]]:
    """The album's saved covers in their order, else its one cover; none when what is stored cannot be read."""
    try:
        saved = project_selected_cover_metadata(metadata)
        if saved:
            return saved["selected_covers"]
        current = current_cover_reference(cover_path=cover_path, metadata=metadata)
    except ValueError:
        return []
    return [current] if current else []


def _same(one: Mapping[str, object], other: Mapping[str, object], signatures: Mapping[str, object]) -> bool:
    if source_identity(one) == source_identity(other):
        return True
    if one["kind"] != "local" or other["kind"] != "local":
        return False
    if path_key(one["path"]) == path_key(other["path"]):
        return True
    return same_picture(signatures.get(path_key(one["path"])), signatures.get(path_key(other["path"])))


def joined_covers(main: list[dict[str, object]], bonus: list[dict[str, object]],
                  signatures: Mapping[str, object]) -> list[dict[str, object]] | None:
    """The joined album's covers: the main album's, then the bonus album's that are other pictures, three at most.
    None when the bonus album adds none. ``signatures``: stored picture signatures by ``path_key``."""
    if not main:
        return None
    shown = [dict(cover) for cover in main]
    for cover in bonus:
        if len(shown) < _MOST and not any(_same(cover, held, signatures) for held in shown):
            shown.append({key: value for key, value in cover.items() if key != "selection_id"})
    if len(shown) == len(main):
        return None
    return [cover if cover.get("selection_id") else {**cover, "selection_id": str(uuid4())} for cover in shown]


def _revision(metadata: Mapping[str, object]) -> int:
    revision = metadata.get("selected_covers_revision")
    return revision if type(revision) is int and revision >= 0 else 0


def show_both_chosen_covers(cursor: Any, library_id: int, bonus_keys: list[str]) -> None:
    """For the joins just applied: each main album whose cover and whose bonus album's cover were both chosen in
    the app shows both (the module's rule)."""
    pairs: dict[int, Mapping[str, object]] = {}
    for row in cursor.execute(_BOTH_CHOSEN_SQL, {"library_id": int(library_id), "keys": bonus_keys}).fetchall():
        pairs.setdefault(int(row["album_id"]), row)
    covers = {album_id: (_covers(row["cover_path"], row["metadata"]),
                         _covers(row["bonus_cover_path"], row["bonus_metadata"])) for album_id, row in pairs.items()}
    paths = {str(cover["path"]) for sides in covers.values() for side in sides for cover in side
             if cover["kind"] == "local"}
    signatures = {path_key(row["path"]): row["signature"] for row in cursor.execute(_SIGNATURES_SQL, {
        "library_id": int(library_id), "roots": sorted({root_key(os.path.dirname(path)) for path in paths}),
    }).fetchall()} if paths else {}
    rows = []
    for album_id, (main, bonus) in covers.items():
        shown = joined_covers(main, bonus, signatures)
        if shown is None:
            continue
        metadata = pairs[album_id]["metadata"]
        rows.append({"album_id": album_id, "patch": {
            "selected_covers": shown,
            "selected_covers_revision": 1 + max(_revision(metadata), _revision(pairs[album_id]["bonus_metadata"])),
            "cover_before_join": {
                "join": pairs[album_id]["bonus_album_key"], "cover_path": pairs[album_id]["cover_path"],
                "fields": {key: metadata[key] for key in COVER_KEYS if key in metadata},
                "shown": [pairs[album_id]["cover_path"], metadata.get("remote_cover_url"), shown]}}})
    if rows:
        cursor.execute(_SHOW_SQL, {"rows": json.dumps(rows)})
