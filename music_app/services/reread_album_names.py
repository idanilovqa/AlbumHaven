"""Give a stored album the right reading of its misread name, in place.

An album stored under a wrong reading of its tag ("РљР»РёРЅ" for "Клин") would become a second album at its next save,
and what the user chose for it (cover, ratings, versions) would stay on the emptied first one. Its row takes the right
title and artist instead; the save's key adoption (`_execute_semantic_local_album_key_adoptions`) then re-keys it with
everything that names it. The tags did not change, only their reading: any other rename is left to the save.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import json
from typing import Any

from music_app.services.metadata import entry_with_original_tag_text
from music_app.services.utils import earlier_text_readings


def _reread_albums(
    album_rows: Iterable[Mapping[str, object]],
    track_rows: Iterable[Mapping[str, object]],
    file_entries: Mapping[str, Mapping[str, object]],
) -> list[dict[str, object]]:
    """The incoming albums whose album or album artist tag may have been shown under another reading, and those."""
    readings_by_text: dict[str, set[str]] = {}
    names_by_album: dict[str, dict[str, set[str]]] = {}
    paths_by_album: dict[str, list[str]] = {}
    for track in track_rows:
        album_key, path = str(track.get("album_key") or ""), str(track.get("track_key") or "")
        entry = file_entries.get(path)
        if not album_key or not isinstance(entry, Mapping):
            continue
        paths_by_album.setdefault(album_key, []).append(path)
        tags = entry_with_original_tag_text(dict(entry))
        for field in ("album", "album_artist"):
            text = str(tags.get(field) or "").strip()
            if text not in readings_by_text:
                readings_by_text[text] = earlier_text_readings(text)
            if readings_by_text[text]:
                names_by_album.setdefault(album_key, {}).setdefault(field, set()).update(readings_by_text[text])
    if not names_by_album:
        return []
    reread = []
    for album in album_rows:
        names = names_by_album.get(str(album.get("album_key") or ""))
        if names is None or not album.get("artist_key"):
            continue
        metadata = album.get("metadata")
        metadata = getattr(metadata, "obj", metadata)
        reread.append({
            "artist_key": album["artist_key"], "album_key": album["album_key"], "title": album["title"],
            "release_year": album.get("release_year"),
            "edition": (metadata if isinstance(metadata, Mapping) else {}).get("edition"),
            "paths": paths_by_album[str(album["album_key"])],
            "earlier_titles": sorted(names.get("album", ())),
            "earlier_artists": sorted(names.get("album_artist", ())),
        })
    return reread


def rename_reread_albums(
    connection: Any,
    album_rows: Iterable[Mapping[str, object]],
    track_rows: Iterable[Mapping[str, object]],
    file_entries: Mapping[str, Mapping[str, object]],
    store_artists: Callable[[set[str]], None] | None = None,
) -> None:
    """Rename the stored rows of the incoming albums whose tags read right now; no statement when there is none.

    `store_artists` stores the artists of the given keys first, where the save has not yet done so."""
    reread = _reread_albums(album_rows, track_rows, file_entries)
    if not reread:
        return
    if store_artists is not None:
        store_artists({str(album["artist_key"]) for album in reread})
    connection.execute(_RENAME_SQL, {"reread_albums": json.dumps(reread), "input_row_count": len(reread)})


# Left to the save as before: an album whose files are spread over several rows, a row that also holds another album's
# present file, a separate release, and a right name that another row already has.
# Every stored row is found by its key: a lookup with "offset 0" runs once for each renamed album or path and cannot
# be turned into a join. Joined, a library without statistics was read whole through an index that leads with
# library_id, once for each renamed album.
_RENAME_SQL = """
    with reread as materialized (
      select * from jsonb_to_recordset(%(reread_albums)s::jsonb) as reread(
        artist_key text, album_key text, title text, release_year integer, edition text,
        paths jsonb, earlier_titles jsonb, earlier_artists jsonb)
      limit %(input_row_count)s -- the input size, for the planner
    ),
    library_row as materialized (
      select libraries.id
      from app.bootstrap_owners as owners
      join library.libraries as libraries on libraries.owner_account_id = owners.account_id
       and libraries.name = 'Local Library' and libraries.library_kind = 'local'
      where owners.owner_key = 'local-bootstrap-owner'
      limit 1
    ),
    stored as materialized (
      select reread.album_key, min(track.album_id) as album_id
      from reread
      cross join library_row
      cross join lateral jsonb_array_elements_text(reread.paths) as path(value)
      cross join lateral (
        select keyed.album_id from library.local_tracks as keyed
        where keyed.library_id = library_row.id and keyed.track_key = path.value offset 0
      ) as track
      where track.album_id is not null
      group by reread.album_key
      having count(distinct track.album_id) = 1
    ),
    renamed as materialized (
      select album.id, album.title as stored_title, album.artist_id as stored_artist_id,
             reread.title, artist.id as artist_id
      from reread
      join stored on stored.album_key = reread.album_key
      cross join library_row
      cross join lateral (
        select keyed.* from library.local_albums as keyed where keyed.id = stored.album_id offset 0
      ) as album
      cross join lateral (
        select keyed.id from library.local_artists as keyed
        where keyed.library_id = library_row.id and keyed.artist_key = reread.artist_key offset 0
      ) as artist
      where album.library_id = library_row.id
        and album.semantic_identity_discriminator = ''
        and (album.title, album.artist_id) is distinct from (reread.title, artist.id)
        and (lower(btrim(album.title)) = lower(btrim(reread.title))
             or reread.earlier_titles ? btrim(album.title))
        and (album.artist_id = artist.id or exists (
          select 1 from library.local_artists as earlier
          where earlier.id = album.artist_id and reread.earlier_artists ? btrim(earlier.name) offset 0))
        and album.release_year is not distinct from reread.release_year
        and lower(btrim(coalesce(album.metadata ->> 'edition', ''))) = lower(btrim(coalesce(reread.edition, '')))
        and not exists (
          select 1 from (
            select keyed.id, keyed.track_key from library.local_tracks as keyed
            where keyed.album_id = album.id offset 0
          ) as other
          cross join lateral (
            select 1 from library.local_track_files as keyed
            where keyed.track_id = other.id and keyed.scan_cache_stale is false offset 0
          ) as file
          where not reread.paths ? other.track_key offset 0)
        and not exists (
          select 1 from library.local_albums as named
          where named.library_id = library_row.id and named.album_key = reread.album_key
            and named.id <> album.id offset 0)
        -- By its artist, who is of this library: a library_id here would lead back to that index.
        and not exists (
          select 1 from library.local_albums as named
          where named.artist_id = artist.id
            and lower(btrim(named.title)) = lower(btrim(reread.title))
            and named.id <> album.id
            and named.release_year is not distinct from reread.release_year
            and lower(btrim(coalesce(named.metadata ->> 'edition', ''))) =
                lower(btrim(coalesce(reread.edition, ''))) offset 0)
    )
    update library.local_albums as album
    set title = renamed.title, artist_id = renamed.artist_id
    from renamed
    where album.id = renamed.id
      and (album.title, album.artist_id) is not distinct from (renamed.stored_title, renamed.stored_artist_id)
"""
