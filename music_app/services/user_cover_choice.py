"""A user's click on an image file wins over an automatic write that lands while the save waits, and over nothing else.

The save reads the image before it waits for any lock. Under its folder locks and the publication lock it compares
the file again. Changed bytes are replaced by the clicked ones only when the automatic writer stamped exactly those
bytes on the album it wrote them for, in a commit after the read. Origin proves nothing: an upgrade of a user's album
keeps 'user', and a scan or a recovery records an outside edit as 'automatic'. An edit outside the app or another
user's save keeps the newer bytes: the waiting save writes nothing and fails readably.

Newest accepted save wins (0322): the order is taken when the click is accepted, at the read. A save never writes
the clicked bytes back over a file that a newer accepted save has already selected, and an album's cover takes no
save older than one already applied to it (`persist_cover_selection(accepted_order=...)`).
"""
from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from music_app.services.album_local_membership import physical_album_folder_sql
from music_app.services.library_album_index import library_album_index

_WRITE_BACKS_STATE_KEY = "_cover_write_backs"
IMAGE_CHANGED_MESSAGE = "That image changed, choose again."
NEWER_SAVE_MESSAGE = "A newer cover choice was already saved."


class ChosenImageChanged(RuntimeError):
    def __init__(self, message: str = IMAGE_CHANGED_MESSAGE) -> None:
        super().__init__(message)


class NewerCoverSaveApplied(ChosenImageChanged):
    """An older accepted save reached an album or a cover file after a newer one: it is dropped, the newer pick stays."""

    def __init__(self) -> None:
        super().__init__(NEWER_SAVE_MESSAGE)


def accept_cover_save(connection: Any) -> int:
    """The order of a user's cover save, taken when it is accepted and never when it applies."""
    return int(connection.execute("select nextval('library.cover_save_order') as accepted_order").fetchone()[
        "accepted_order"])


@dataclass(frozen=True)
class ChosenImage:
    path: Path
    raw_bytes: bytes
    revision: str
    file_state: tuple[int, int, int]
    write_ids_before: frozenset[str]
    accepted_order: int | None  # None: taken when the save claims the file
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True)
class WriteBack:
    """An automatic write the save replaces with the clicked bytes, and the albums that recorded it."""

    chosen: ChosenImage
    replaced_bytes: bytes
    album_ids: tuple[int, ...]
    # Each corrected track with its album's recorded origin, which a write-back never changes.
    track_origins: dict[str, str | None]

    @property
    def track_paths(self) -> tuple[str, ...]:
        return tuple(self.track_origins)


def read_chosen_image(connect: Callable[[], Any], path: Path) -> ChosenImage:
    """Before any lock: the clicked bytes, then the automatic writes already recorded for that file.

    In this order a write that commits between the two reads is not new under the lock, so the save fails readably.
    The save is accepted here, after the bytes it shows were read.
    """
    return read_chosen_images(connect, [path])[0]


def read_chosen_images(connect: Callable[[], Any], paths: list[Path]) -> list[ChosenImage]:
    """read_chosen_image for every image of one save, on one connection: all the clicked bytes, then their writes."""
    files = []
    for path in paths:
        with path.open("rb") as image:
            files.append((path, _file_state(os.fstat(image.fileno())), image.read()))
    with connect() as connection:
        recorded = [_automatic_writes(connection, path, accept=True) for path, _state, _bytes in files]
    chosen = []
    for (path, file_state, raw_bytes), writes in zip(files, recorded):
        before = frozenset(str(write["write_id"]) for write in writes if write["write_id"] is not None)
        chosen.append(ChosenImage(
            path, raw_bytes, hashlib.sha256(raw_bytes).hexdigest(), file_state, before,
            int(writes[0]["accepted_order"]),
        ))
    return chosen


def expected_cover_file(
    path: Path, raw_bytes: bytes, *, accepted_order: int | None = None,
    dimensions: tuple[int | None, int | None] = (None, None),
) -> ChosenImage:
    """The bytes a user's save expects in a file it selects or has downloaded, known without reading the file again.

    An automatic write that put other bytes there is therefore always newer than the save's.
    `accepted_order` is the save's own; None is accepted under the lock.
    """
    return ChosenImage(path, raw_bytes, hashlib.sha256(raw_bytes).hexdigest(), _NO_FILE_STATE, frozenset(),
                       accepted_order, *dimensions)


def measure_if_replaced(chosen: ChosenImage, decode_dimensions) -> ChosenImage:
    """Under the folder locks, before the publication lock, where no automatic write can land any more.

    Only a replaced image needs the clicked bytes' size, for the write-back's records.
    """
    try:
        if _file_state(chosen.path.stat()) == chosen.file_state:
            return chosen
    except OSError:
        return chosen  # settle_chosen_image refuses it
    width, height = decode_dimensions(chosen.raw_bytes)
    return replace(chosen, width=width, height=height)


def settle_chosen_image(connection: Any, chosen: ChosenImage) -> WriteBack | None:
    """Under the folder locks and the publication lock, before the save writes a row: None when nothing changed.

    Either way the save claims the clicked file with its accepted order, so an older waiting save cannot write over
    what this one accepted.
    """
    newer_claim = _claim_file(connection, chosen)  # rolled back with the save when it fails
    try:
        if _file_state(chosen.path.stat()) == chosen.file_state:
            return None  # the usual save: untouched since the read, so it isn't opened again
        current = chosen.path.read_bytes()  # the clicked file only; no other file is read or decoded here
    except OSError as error:
        raise ChosenImageChanged() from error
    if current == chosen.raw_bytes:
        return None
    if newer_claim:
        raise ChosenImageChanged()  # a later accepted pick selected what the file shows now: it stays
    album_ids = tuple(int(write["album_id"]) for write in _new_automatic_writes(connection, chosen, current))
    rows = connection.execute(_RECORD_WRITE_BACK_SQL, {
        "album_ids": list(album_ids), "revision": chosen.revision, "width": chosen.width, "height": chosen.height,
    }).fetchall()
    return WriteBack(chosen, current, album_ids, {str(row["private_path"]): row["origin"] for row in rows})


def replaced_by_automatic_write(connection: Any, chosen: ChosenImage) -> bytes | None:
    """Under the publication lock, writing no row: the bytes of an automatic write that replaced the file since the
    save read or wrote it, None when it still holds the save's bytes. Any other change fails the save readably."""
    try:
        current = chosen.path.read_bytes()
    except OSError as error:
        raise ChosenImageChanged() from error
    if current == chosen.raw_bytes:
        return None
    _new_automatic_writes(connection, chosen, current)
    return current


def _new_automatic_writes(connection: Any, chosen: ChosenImage, current: bytes) -> list[Any]:
    """The automatic writes that put `current` into the file, one of them after the save read it."""
    revision = hashlib.sha256(current).hexdigest()
    writes = [
        write for write in _automatic_writes(connection, chosen.path)
        if write["is_current"] and write["revision"] == revision
    ]
    if not any(str(write["write_id"]) not in chosen.write_ids_before for write in writes):
        raise ChosenImageChanged()
    return writes


# Matches no file, so settling reads and compares its bytes.
_NO_FILE_STATE = (0, 0, 0)


def _file_state(stat: os.stat_result) -> tuple[int, int, int]:
    """Every write changes it: a replace gives a new file id, a write in place a new time or size."""
    return (stat.st_ino, stat.st_size, stat.st_mtime_ns)


def apply_write_back(library_state: dict[str, object], write_back: WriteBack) -> None:
    """After the commit, under the runtime cache lock: only the corrected albums change, and nothing reads a file."""
    entries = library_state.get("file_cache")
    if not isinstance(entries, dict):
        return
    previous = {path: entry for path in write_back.track_paths if isinstance(entry := entries.get(path), dict)}
    if not previous:
        return
    chosen = write_back.chosen
    # As the commit recorded it: the automatic job's own publication may not have run yet.
    fields = {"cover_path": str(chosen.path), "cover_revision": chosen.revision}
    if chosen.width and chosen.height:
        fields.update(local_cover_width=chosen.width, local_cover_height=chosen.height)
    # Only these entries change and no key is added, so the library's cache is patched in place, never copied.
    sequence, written_back = library_state.get(_WRITE_BACKS_STATE_KEY) or (0, {})
    owned = {path: {**fields, "cover_selection_origin": write_back.track_origins[path]} for path in previous}
    for path, entry in previous.items():
        entries[path] = {**entry, **owned[path]}
        written_back[path] = sequence + 1
    library_state[_WRITE_BACKS_STATE_KEY] = (sequence + 1, written_back)
    for album in library_album_index(library_state).albums_with_any_track(previous):
        tracks = [track for track in getattr(album, "tracks", None) or () if str(getattr(track, "path", "")) in previous]
        if not tracks:
            continue
        for item in (album, *tracks):
            path = str(getattr(tracks[0] if item is album else item, "path", ""))
            for field, value in owned[path].items():
                if hasattr(item, field):
                    setattr(item, field, value)


def write_back_sequence(library_state: dict[str, object]) -> int:
    """A cover run reads this when it starts, for `written_back_since` when it publishes."""
    return (library_state.get(_WRITE_BACKS_STATE_KEY) or (0, {}))[0]


def written_back_since(library_state: dict[str, object], path: str, sequence: int) -> bool:
    return (library_state.get(_WRITE_BACKS_STATE_KEY) or (0, {}))[1].get(path, 0) > sequence


def commit_with_write_back(
    write_back: WriteBack | None,
    commit: Callable[[], object],
    *,
    replace_bytes: Callable[[Path, bytes], None],
) -> object:
    """The file write, then the commit; a failure of either puts the automatic write's bytes back."""
    if write_back is None:
        return commit()
    path = write_back.chosen.path
    try:
        if path.read_bytes() != write_back.replaced_bytes:
            raise ChosenImageChanged()
        replace_bytes(path, write_back.chosen.raw_bytes)
        return commit()
    except Exception:
        if path.is_file() and path.read_bytes() == write_back.chosen.raw_bytes:
            replace_bytes(path, write_back.replaced_bytes)
        raise


def _claim_file(connection: Any, chosen: ChosenImage) -> bool:
    """Claims the clicked file for this save; True when a save accepted after it already claimed the file."""
    return claim_cover_file(connection, chosen.path, chosen.accepted_order)[1]


def claim_cover_file(connection: Any, path: Path, accepted_order: int | None) -> tuple[int, bool]:
    """Claims a cover file for a user's save (None: accepted now) in its transaction.

    Returns the save's order and whether a save accepted after it already claimed the file.
    """
    row = connection.execute(_CLAIM_FILE_SQL, {"cover_path": str(path), "accepted_order": accepted_order}).fetchone()
    return int(row["accepted_order"]), bool(row["newer"])


def _automatic_writes(connection: Any, path: Path, *, accept: bool = False) -> list[Any]:
    """With `accept`, the same statement also takes the save's accepted order, on a row of its own if none matched."""
    query = _ACCEPT_AND_READ_AUTOMATIC_WRITES_SQL if accept else _AUTOMATIC_WRITES_SQL
    return connection.execute(query, {"cover_path": str(path)}).fetchall()


# An automatic job only writes cover.jpg beside its own album's files, so one 0088 range per root finds its album.
# Every stamp there counts as seen at the read. It is a current write only on the album it names (0035's merge can
# copy it), while that album still records the stamped bytes for this file.
_AUTOMATIC_WRITES_SQL = f"""
select albums.id as album_id,
       albums.metadata #>> '{{cover_automatic_write,id}}' as write_id,
       albums.metadata #>> '{{cover_automatic_write,revision}}' as revision,
       coalesce(
         albums.metadata #>> '{{cover_automatic_write,album_id}}' = albums.id::text
         and albums.metadata #>> '{{cover_automatic_write,revision}}' = albums.metadata ->> 'cover_revision'
         and library.local_path_key(albums.cover_path) = library.local_path_key(%(cover_path)s::text),
         false
       ) as is_current
from library.library_roots roots
join lateral (
  select files.track_id
  from library.local_track_files files
  where files.library_root_id = roots.id
    and files.scan_cache_stale is false
    and {physical_album_folder_sql("files.private_path")} = {physical_album_folder_sql("%(cover_path)s::text")}
  offset 0
) folder_files on true
join library.local_tracks tracks on tracks.id = folder_files.track_id
join library.local_albums albums on albums.id = tracks.album_id
where roots.is_active
  and albums.metadata #>> '{{cover_automatic_write,id}}' is not null
group by albums.id
"""

_ACCEPT_AND_READ_AUTOMATIC_WRITES_SQL = f"""
with accepted as materialized (select nextval('library.cover_save_order') as accepted_order),
writes as ({_AUTOMATIC_WRITES_SQL})
select accepted.accepted_order, writes.album_id, writes.write_id, writes.revision, writes.is_current
from accepted left join writes on true
"""

_CLAIM_FILE_SQL = """
with accepted as materialized (
  select coalesce(%(accepted_order)s::bigint, nextval('library.cover_save_order')) as accepted_order
), previous as (
  select accepted_order from library.cover_file_save_claims
  where path_key = library.local_path_key(%(cover_path)s::text)
), claimed as (
  insert into library.cover_file_save_claims as claims (path_key, accepted_order)
  select library.local_path_key(%(cover_path)s::text), accepted.accepted_order from accepted
  on conflict (path_key) do update set accepted_order = greatest(claims.accepted_order, excluded.accepted_order)
)
select accepted.accepted_order,
       coalesce((select accepted_order from previous) > accepted.accepted_order, false) as newer
from accepted
"""

_RECORD_WRITE_BACK_SQL = """
with correction as (
  select jsonb_strip_nulls(jsonb_build_object(
    'cover_revision', %(revision)s::text,
    'local_cover_width', %(width)s::integer,
    'local_cover_height', %(height)s::integer
  )) as fields
),
corrected_albums as (
  update library.local_albums albums
  set metadata = (coalesce(albums.metadata, '{}'::jsonb) - 'cover_automatic_write') || correction.fields
  from correction
  where albums.id = any(%(album_ids)s::bigint[])
  returning albums.id, albums.metadata ->> 'cover_selection_origin' as origin
)
update library.local_track_files files
set metadata = jsonb_set(
  files.metadata, '{scan_cache,file_entry}',
  coalesce(files.metadata #> '{scan_cache,file_entry}', '{}'::jsonb) || correction.fields
)
from correction, library.local_tracks tracks, corrected_albums
where tracks.id = files.track_id
  and tracks.album_id = corrected_albums.id
returning files.private_path, corrected_albums.origin
"""
