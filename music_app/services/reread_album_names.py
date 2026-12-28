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
from music_app.services.utils import earlier_text_readings, misread_text_reading


def _reread_albums(
    album_rows: Iterable[Mapping[str, object]],
    track_rows: Iterable[Mapping[str, object]],
    file_entries: Mapping[str, Mapping[str, object]],
) -> list[dict[str, object]]:
    """The incoming albums with a misread album or album artist tag, and the names those tags were shown as before."""
    is_misread: dict[str, bool] = {}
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
            if text not in is_misread:
                is_misread[text] = misread_text_reading(text) is not None
            if is_misread[text]:
                names_by_album.setdefault(album_key, {}).setdefault(field, set()).update(earlier_text_readings(text))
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
      join library.local_tracks as track on track.library_id = library_row.id and track.track_key = path.value
      where track.album_id is not null
      group by reread.album_key
      having count(distinct track.album_id) = 1
    )
    update library.local_albums as album
    set title = reread.title, artist_id = artist.id
    from reread
    join stored on stored.album_key = reread.album_key
    cross join library_row
    join library.local_artists as artist
      on artist.library_id = library_row.id and artist.artist_key = reread.artist_key
    where album.id = stored.album_id
      and album.library_id = library_row.id
      and album.semantic_identity_discriminator = ''
      and (album.title, album.artist_id) is distinct from (reread.title, artist.id)
      and (lower(btrim(album.title)) = lower(btrim(reread.title))
           or reread.earlier_titles ? btrim(album.title))
      and (album.artist_id = artist.id or exists (
        select 1 from library.local_artists as earlier
        where earlier.id = album.artist_id and reread.earlier_artists ? btrim(earlier.name)))
      and album.release_year is not distinct from reread.release_year
      and lower(btrim(coalesce(album.metadata ->> 'edition', ''))) = lower(btrim(coalesce(reread.edition, '')))
      and not exists (
        select 1 from library.local_tracks as other
        join library.local_track_files as file on file.track_id = other.id and file.scan_cache_stale is false
        where other.album_id = album.id and not reread.paths ? other.track_key)
      and not exists (
        select 1 from library.local_albums as named
        where named.library_id = album.library_id and named.id <> album.id
          and (named.album_key = reread.album_key
               or named.artist_id = artist.id
               and lower(btrim(named.title)) = lower(btrim(reread.title))
               and named.release_year is not distinct from reread.release_year
               and lower(btrim(coalesce(named.metadata ->> 'edition', ''))) =
                   lower(btrim(coalesce(reread.edition, '')))));
"""
