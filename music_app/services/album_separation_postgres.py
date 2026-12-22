"""The stored parts of separated albums (migration 0422), refreshed for given albums only.

``refresh_album_separation_parts`` reads the given albums' active tracks (title, disc, number, length, physical
folder) and their stored release decisions in one keyed statement, decides each album's parts, and makes the
album's rows in library.album_separation_parts equal the decision: rows only for an album that separates into
two or more parts. The order: a stored MusicBrainz release whose pairs hold most of every folder's tracks, no
release track taken by two folders, keeps the family one album; when MusicBrainz names no release, a Discogs
release holding them so does; only when neither says anything does the folder rule (album_separation) decide. One read however many albums are given
(the relation pass sends it inside its facts read), and a write only when any of them separates or had parts.
Nothing reads the whole library, and nothing reads stored ratings, covers, Rules or earlier rows to decide.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping

from psycopg.rows import dict_row

from music_app.services.album_local_membership import physical_album_folder_sql
from music_app.services.album_separation import folder_separation_parts
from music_app.services.empty_local_album_retirement import retire_vacated_local_albums

_FOLDER = physical_album_folder_sql("files.private_path")



def separation_tracks_sql(album_ids: str) -> str:
    """The family of every album of the SQL array `album_ids` (its base key's album and that album's part
    albums, read through local_albums_part_family_idx), each family album once with its active tracks (none for
    an album without one). `album_key` is the family's base key, as 0422 stores it, `current_key` the album the
    track is on, `stored` whether the family has stored parts and `kept` whether a user kept its folders
    together (album_keep_together). A family whose albums hold stored release decisions has one more row, with
    no folder: `releases`, each decision's source ('musicbrainz' or 'discogs'), album key, release, match
    quality, stored pairs ([{disc_number, track_number, release_disc, release_position}]) and the matched
    tracklist's length. `%(library_id)s` names the library."""
    return f"""
with families as (
  select distinct split_part(album_key, '::part::', 1) as base_key from library.local_albums
  where library_id = %(library_id)s and id = any({album_ids})
), family_releases as (
  select families.base_key, jsonb_agg(decided.release) as releases
  from families
  join library.local_albums family
    on family.library_id = %(library_id)s and split_part(family.album_key, '::part::', 1) = families.base_key
  cross join lateral (
    select jsonb_build_object('source', 'musicbrainz', 'album_key', family.album_key,
      'release', decisions.release_mbid::text, 'quality', decisions.match_quality, 'pairs', decisions.track_pairing,
      'release_tracks', (select count(*) from jsonb_array_elements(coalesce(releases.media, '[]'::jsonb)) media(medium),
                           jsonb_array_elements(coalesce(medium -> 'tracks', '[]'::jsonb)) release_tracks(track)
                         where decisions.disc_position is null
                            or (medium ->> 'position')::integer = decisions.disc_position)) as release
    from library.local_album_musicbrainz_releases decisions
    join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
    where decisions.library_id = family.library_id and decisions.album_key = family.album_key
      and decisions.state = 'release'
    union all
    select jsonb_build_object('source', 'discogs', 'album_key', family.album_key,
      'release', lookups.discogs_release_id::text, 'quality', lookups.match_quality, 'pairs', lookups.track_pairing,
      'release_tracks', case when lookups.disc_position is null then (
        select count(*) from jsonb_array_elements(releases.tracks) release_tracks(track)
        where coalesce(track ->> 'position', '') <> '') end)
    from library.local_album_discogs_lookups lookups
    join integration.discogs_releases releases on releases.id = lookups.discogs_release_id
    where lookups.library_id = family.library_id and lookups.album_key = family.album_key and lookups.state = 'found'
  ) decided
  group by families.base_key
)
select families.base_key as album_key, albums.album_key as current_key, albums.id as album_id, tracks.id as track_id,
  tracks.title, tracks.disc_number, tracks.track_number, tracks.duration_seconds, null::jsonb as releases,
  files.library_root_id::text || '/' || {_FOLDER} as folder,
  exists(select 1 from library.album_separation_parts stored
         where stored.library_id = albums.library_id and stored.album_key = families.base_key) as stored,
  exists(select 1 from library.album_keep_together kept
         where kept.library_id = albums.library_id and kept.album_key = families.base_key) as kept
from families
join library.local_albums albums
  on albums.library_id = %(library_id)s and split_part(albums.album_key, '::part::', 1) = families.base_key
-- Each album's own tracks by album_id: without statistics a join may read the library's tracks.
left join lateral (
  select tracks.id, tracks.title, tracks.disc_number, tracks.track_number, tracks.duration_seconds
  from library.local_tracks tracks
  where tracks.album_id = albums.id and tracks.library_id = albums.library_id offset 0
) tracks on true
left join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
union all
select base_key, null, null, null, null, null, null, null, releases, null, false, false from family_releases
order by album_key, folder nulls first, disc_number nulls first, track_number nulls first, track_id
"""


_TRACKS_SQL = separation_tracks_sql("%(album_ids)s")

# One statement makes the given albums' rows equal the decision: the rows it no longer holds go, the decided
# ones are written; returns the album keys whose rows changed.
_WRITE_SQL = """
with decided(album_key, folder, part_index, part_count) as (
  select * from unnest(%(album_keys)s::text[], %(folders)s::text[], %(indexes)s::int[], %(counts)s::int[])
), dropped as (
  delete from library.album_separation_parts parts
  where parts.library_id = %(library_id)s and parts.album_key = any(%(stored_keys)s::text[])
    and (parts.album_key, parts.folder, parts.part_index, parts.part_count) not in (select * from decided)
  returning parts.album_key
), written as (
  insert into library.album_separation_parts (library_id, album_key, folder, part_index, part_count, decided_by)
  select %(library_id)s, album_key, folder, part_index, part_count, 'folder_rule' from decided
  on conflict (library_id, album_key, folder) do update
    set part_index = excluded.part_index, part_count = excluded.part_count, decided_by = excluded.decided_by,
        updated_at = now()
    where (album_separation_parts.part_index, album_separation_parts.part_count, album_separation_parts.decided_by)
      is distinct from (excluded.part_index, excluded.part_count, excluded.decided_by)
  returning album_key
)
select album_key from dropped union select album_key from written
"""


def refresh_album_separation_parts(connection, library_id: int, album_ids: Iterable[int]) -> tuple[str, ...]:
    """Decide and store the parts of the given albums; returns the album keys whose rows changed, so a
    repeat call changes nothing."""
    ids = sorted({int(album_id) for album_id in album_ids})
    if not ids:
        return ()
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_TRACKS_SQL, {"library_id": int(library_id), "album_ids": ids}).fetchall()
    return store_album_separation_parts(connection, library_id, rows)


def decide_album_separation(rows: Iterable[Mapping[str, object]]):
    """The folder rule's decision for the albums in `rows` (separation_tracks_sql), nothing written: the tracks
    by family, the families with stored parts, the decided part rows ({album_keys, folders, indexes, counts}) and
    the track moves that put each family's tracks on its parts' albums."""
    tracks_by_album: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    stored_keys: list[str] = []
    # In the read's order, which an aggregate the relation pass reads it through need not keep.
    order = lambda row: (str(row["album_key"]), row["folder"] is not None, str(row["folder"] or ""),
                         row["disc_number"] is not None, row["disc_number"] or 0,
                         row["track_number"] is not None, row["track_number"] or 0)
    releases_by_album: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    for row in sorted(rows, key=order):
        album_key = str(row["album_key"])
        if row["stored"] and album_key not in stored_keys:
            stored_keys.append(album_key)
        if row["folder"] is not None:
            tracks_by_album[album_key].append(row)
        releases_by_album[album_key].extend(_json_list(row.get("releases")))
    decided: dict[str, list[object]] = {"album_keys": [], "folders": [], "indexes": [], "counts": []}
    for album_key, tracks in tracks_by_album.items():
        # A user's Edit Tags merge is never split back, and a family one stored release covers is that release:
        # either stays one album.
        if any(track.get("kept") for track in tracks) or release_covers(tracks, releases_by_album[album_key]):
            continue
        parts = folder_separation_parts(tracks)
        if len(parts) < 2:
            continue
        for index, folders in enumerate(parts):
            for folder in folders:
                decided["album_keys"].append(album_key)
                decided["folders"].append(folder)
                decided["indexes"].append(index)
                decided["counts"].append(len(parts))
    return tracks_by_album, stored_keys, decided, _part_moves(tracks_by_album, decided)


def _json_list(value: object) -> list:
    if isinstance(value, str):
        value = json.loads(value)
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, list) else []


def _local_position(disc: object, number: object) -> tuple[int, int] | None:
    try:
        number = int(number or 0)
        disc = int(disc or 0) or 1
    except (TypeError, ValueError):
        return None
    return (disc, number) if number > 0 else None


def _release_holds(tracks: list[Mapping[str, object]], decisions: list[Mapping[str, object]]) -> bool:
    """True when one release's stored pairs (``decisions``: the family albums' decisions naming it) hold most of
    every folder's tracks and no two folders' tracks take one release track. A pair names its local track by
    disc and number, so it is the album's own track at that place; two folders' tracks there take one release
    track. A decision whose pairs were never stored counts only when its tracklist pairs in order, is long
    enough for the album's tracks, and those tracks hold one place each."""
    taken: dict[tuple, str] = {}
    paired: dict[str, set[int]] = defaultdict(set)
    for decision in decisions:
        if decision.get("quality") == "ambiguous":
            continue
        own = [track for track in tracks if track["current_key"] == decision.get("album_key")]
        pairs = _json_list(decision.get("pairs"))
        if pairs:
            at: dict[tuple[int, int], list[Mapping[str, object]]] = defaultdict(list)
            for track in own:
                if (position := _local_position(track.get("disc_number"), track.get("track_number"))) is not None:
                    at[position].append(track)
            matched = [(track, ("release", pair.get("release_disc"), pair.get("release_position")))
                       for pair in pairs for track in at.get(_local_position(
                           pair.get("disc_number"), pair.get("track_number")), ())]
        elif (decision.get("quality") == "order_exact" and int(decision.get("release_tracks") or 0) >= len(own)
              and len({_local_position(t.get("disc_number"), t.get("track_number")) for t in own}) == len(own)):
            matched = [(track, ("order", decision.get("album_key"), index)) for index, track in enumerate(own)]
        else:
            continue
        for track, slot in matched:
            if taken.setdefault(slot, str(track["folder"])) != str(track["folder"]):
                return False
            paired[str(track["folder"])].add(int(track["track_id"]))
    sizes: dict[str, int] = defaultdict(int)
    for track in tracks:
        sizes[str(track["folder"])] += 1
    return all(2 * len(paired[folder]) > size for folder, size in sizes.items())


def release_covers(tracks: list[Mapping[str, object]], releases: list[Mapping[str, object]]) -> bool:
    """True when a stored release holds the family's tracks folder by folder (_release_holds): MusicBrainz
    first, then Discogs when MusicBrainz names no release. Only then, when neither says anything, does the
    folder rule decide."""
    for source in ("musicbrainz", "discogs"):
        decisions: dict[str, list[Mapping[str, object]]] = defaultdict(list)
        for decision in releases:
            if decision.get("source") == source:
                decisions[str(decision.get("release"))].append(decision)
        if decisions:
            return any(_release_holds(tracks, named) for named in decisions.values())
    return False


def store_album_separation_parts(connection, library_id: int, rows: Iterable[Mapping[str, object]]) -> tuple[str, ...]:
    """Make the stored parts of the albums in `rows` (separation_tracks_sql, in its order) equal the folder
    rule's decision; returns the album keys whose rows changed. Nothing is written, and no statement sent,
    when none of them separates or had parts."""
    _tracks, stored_keys, decided, moves = decide_album_separation(rows)
    if not stored_keys and not decided["album_keys"] and not moves:
        return ()
    with connection.cursor(row_factory=dict_row) as cursor:
        changed = {str(row["album_key"]) for row in cursor.execute(
            _WRITE_SQL, {"library_id": int(library_id), "stored_keys": stored_keys, **decided}).fetchall()}
        if moves:
            changed.update(str(row["key"]) for row in cursor.execute(
                "select library.move_album_part_tracks(%(library_id)s, %(track_ids)s::bigint[], %(keys)s::text[]) as key",
                {"library_id": int(library_id), "track_ids": [move[0] for move in moves],
                 "keys": [move[1] for move in moves]}).fetchall())
            # A part its tracks left is retired as any emptied album is: what it holds for the whole album is
            # carried to the album its tracks joined when that one holds none, and a row still holding a choice
            # is kept. An album that keeps tracks is never touched.
            retire_vacated_local_albums(connection, sorted({(move[2], move[3]) for move in moves}))
    return tuple(sorted(changed))


def part_album_key(base_key: str, first_folder: str) -> str:
    """The album of a separated part other than the one keeping the album's key: the base key and a digest of
    the part's first folder, so a key never shows a path and the same folder always gets the same album."""
    return f"{base_key}::part::{hashlib.sha1(first_folder.encode('utf-8')).hexdigest()[:12]}"


def _part_moves(tracks_by_album: Mapping[str, list[Mapping[str, object]]],
                decided: Mapping[str, list[object]]) -> list[tuple[int, str, int, int | None]]:
    """The (track id, album key, album id it leaves, album id it joins when that album exists) moves that put each family's tracks on its parts' albums. The part holding the
    earliest track still on the base key keeps the key (with its id and everything chosen for the album); every
    other part has its own album. A family that is one album has all its tracks on the base key."""
    folders_by_part: dict[str, dict[int, list[str]]] = defaultdict(lambda: defaultdict(list))
    for album_key, folder, index in zip(decided["album_keys"], decided["folders"], decided["indexes"]):
        folders_by_part[album_key][index].append(folder)
    moves: list[tuple[int, str, int, int | None]] = []
    for base_key, tracks in tracks_by_album.items():
        album_ids = {str(track["current_key"]): int(track["album_id"]) for track in tracks}
        targets: dict[str, str] = {}
        parts = folders_by_part.get(base_key)
        if parts:
            on_base = [track for track in tracks if track["current_key"] == base_key] or list(tracks)
            keeper_folder = min(on_base, key=lambda track: int(track["track_id"]))["folder"]
            for folders in parts.values():
                key = base_key if keeper_folder in folders else part_album_key(base_key, sorted(folders)[0])
                targets.update((folder, key) for folder in folders)
        for track in tracks:
            target = targets.get(str(track["folder"]), base_key)
            if track["current_key"] != target:
                moves.append((int(track["track_id"]), target, int(track["album_id"]), album_ids.get(target)))
    return moves


_KEEP_TOGETHER_SQL = f"""
with destination as (
  select albums.id, albums.library_id, split_part(albums.album_key, '::part::', 1) as base_key
  from library.local_albums albums where albums.id = %(destination_album_id)s
), source as (
  select albums.library_id, split_part(albums.album_key, '::part::', 1) as base_key
  from library.local_albums albums where albums.id = %(source_album_id)s
), cleared as (
  -- Tracks taken out of a kept album to another album: the user separated them, so the decision goes.
  delete from library.album_keep_together kept
  using source, destination
  where kept.library_id = source.library_id and kept.album_key = source.base_key
    and source.base_key <> destination.base_key
  returning kept.album_key
), folders as (
  select distinct files.library_root_id::text || '/' || {_FOLDER} as folder
  from destination
  join library.local_tracks tracks on tracks.album_id = destination.id and tracks.library_id = destination.library_id
  join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
)
insert into library.album_keep_together (library_id, album_key, folder, account_id)
select destination.library_id, destination.base_key, folders.folder, %(account_id)s
from destination cross join folders
where (select count(*) from folders) > 1
  and exists (select 1 from library.local_albums base
              where base.library_id = destination.library_id and base.album_key = destination.base_key)
on conflict (library_id, album_key, folder) do update
  set account_id = excluded.account_id, decided_at = now()
"""


def record_edit_tags_keep_together(connection, *, source_album_id: int, destination_album_id: int,
                                   account_id: int | None) -> None:
    """An Edit Tags save moved tracks from one album to another: the destination's folders, when it now holds
    two or more, are kept together by the user (so separation never splits them back), and a kept album the
    tracks left for another album loses its decision. Only the Edit Tags save calls this, for an album its
    group changed; one keyed statement."""
    if not source_album_id or not destination_album_id or source_album_id == destination_album_id:
        return
    connection.execute(_KEEP_TOGETHER_SQL, {"source_album_id": int(source_album_id),
                                            "destination_album_id": int(destination_album_id),
                                            "account_id": account_id})
