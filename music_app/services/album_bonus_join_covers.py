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

The join's own statements carry it: its read of the records names the two albums' covers where both were chosen,
with the stored listings of those covers' folders, read by key (``BOTH_CHOSEN_SQL``), and the statement that
records the join applied writes the selection (``SHOWN_SQL``).
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from uuid import uuid4

from music_app.services.album_part_carry_over import COVER_KEYS_SQL
from music_app.services.artbox_same_picture import path_key
from music_app.services.ordered_cover_references import project_selected_cover_metadata
from music_app.services.ordered_cover_selection import current_cover_reference, source_identity
from music_app.services.picture_signature import same_picture

_MOST = 3
_SAVED = """jsonb_array_elements(case when jsonb_typeof({0}.metadata -> 'selected_covers') = 'array'
                                            then {0}.metadata -> 'selected_covers' else '[]'::jsonb end)"""
# The stored picture signatures of the two albums' local covers, by path: from the cover listings of the covers'
# folders, each read by its key (local_cover_inventory.root_key: the folder as written, or as Windows names it).
_SIGNATURES = f"""(select coalesce(jsonb_object_agg(candidate ->> 'path', candidate -> 'picture_signature'),
                                   '{{}}'::jsonb)
     from (select distinct left(cover.path, length(cover.path)
                                  - strpos(reverse(translate(cover.path, chr(92), '/')), '/')) as folder
           from (select main.cover_path as path union all select bonus.cover_path
                 union all select saved ->> 'path' from {_SAVED.format("main")} saved
                 union all select saved ->> 'path' from {_SAVED.format("bonus")} saved) cover
           where cover.path is not null) folders
     join library.local_cover_inventories inventory
       on inventory.library_id = joins.library_id
      and inventory.root_path in (folders.folder, lower(translate(folders.folder, '/', chr(92))))
     cross join jsonb_array_elements(inventory.candidates) as candidate
     where candidate ? 'picture_signature')"""
_FIELDS = f"""(select coalesce(jsonb_object_agg(field.key, field.value), '{{{{}}}}'::jsonb)
               from jsonb_each({{0}}.metadata) as field where field.key = any({COVER_KEYS_SQL}))"""
# A column of the join's record (`joins`, its albums `main` and `bonus`): the two albums' covers where each holds
# one chosen in the app, else null. A main album that remembers a join's cover already takes no other.
BOTH_CHOSEN_SQL = f"""case when main.id <> bonus.id and not main.metadata ? 'cover_before_join'
    and main.metadata ->> 'cover_selection_provenance' = 'explicit'
    and bonus.metadata ->> 'cover_selection_provenance' = 'explicit'
  then jsonb_build_object('album_id', main.id, 'cover_path', main.cover_path, 'metadata', {_FIELDS.format("main")},
                          'bonus_cover_path', bonus.cover_path, 'bonus_metadata', {_FIELDS.format("bonus")},
                          'signatures', {_SIGNATURES}) end"""
# A part of the statement that records the joins applied: the selections of ``both_chosen_covers`` (%(covers)s).
SHOWN_SQL = """update library.local_albums target
  set metadata = target.metadata || given.patch
  from jsonb_to_recordset(%(covers)s::jsonb) as given(album_id bigint, patch jsonb)
  where target.id = given.album_id"""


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


def both_chosen_covers(records: list[Mapping[str, object]]) -> str:
    """For the joins about to be applied (their records, each with its ``both_chosen``): the selection each main
    album shows whose cover and whose bonus album's were both chosen in the app (the module's rule), as the rows
    ``SHOWN_SQL`` writes. A main album's first join counts."""
    pairs: dict[int, tuple[str, Mapping[str, object]]] = {}
    for record in sorted(records, key=lambda record: (record.get("bonus_disc") or 99, str(record["bonus_album_key"]))):
        if chosen := record.get("both_chosen"):
            pairs.setdefault(int(chosen["album_id"]), (str(record["bonus_album_key"]), chosen))
    rows = []
    for album_id, (bonus_key, chosen) in pairs.items():
        shown = joined_covers(
            _covers(chosen["cover_path"], chosen["metadata"]),
            _covers(chosen["bonus_cover_path"], chosen["bonus_metadata"]),
            {path_key(path): signature for path, signature in (chosen.get("signatures") or {}).items()})
        if shown is None:
            continue
        fields = chosen["metadata"]
        rows.append({"album_id": album_id, "patch": {
            "selected_covers": shown,
            "selected_covers_revision": 1 + max(_revision(fields), _revision(chosen["bonus_metadata"])),
            "cover_before_join": {"join": bonus_key, "cover_path": chosen["cover_path"], "fields": fields,
                                  "shown": [chosen["cover_path"], fields.get("remote_cover_url"), shown]}}})
    return json.dumps(rows)
