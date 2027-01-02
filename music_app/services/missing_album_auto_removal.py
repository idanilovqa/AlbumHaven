"""Remove missing albums the user never touched, when every file was truly deleted.

Owner decision 2026-11-08, corrected 2026-11-18, the one exception to "nothing is removed without
confirmation": New Arrivals files added by mistake and deleted again leave no trace. All must hold:

1. Every file of the album is in a New Arrivals root. Any other source keeps a deleted album as
   "Files missing" until the owner confirms its removal.
2. Every file is missing with reason "deleted". An "unreachable" file, or any file still
   present, keeps it. A dropped drive or share can never remove anything.
3. Nothing user-owned refers to it: no user rating of the album or a disc, play, play preference, loop, scrobble
   or love, MusicBrainz/Discogs link, tag edit or text correction, version/split/merge marking, Problematic
   Files ignore, or "Keep" of a missing album, and nothing else a person can decide about an album
   (emptied_album_choices.KINDS: an artist or release picked or unlinked, tag exceptions, Edits Queue decisions).
   Artwork never counts: neither the cover, found in the folder or chosen in the app, nor Additional Artwork.

A touched New Arrivals album stays "Files missing" like any other source.

Albums are removed through library.confirm_missing_album_removal, as a confirmed removal is;
loose tracks through library.remove_deleted_loose_track (migration 0120). Both functions
re-check under row locks that every file is deleted and no root is unhealthy.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, NamedTuple

from music_app.services.emptied_album_choices import KINDS


class AutoRemoval(NamedTuple):
    album_keys: list[str]
    loose_track_ids: list[int]

    def __bool__(self) -> bool:
        return bool(self.album_keys or self.loose_track_ids)


def remove_untouched_deleted(connection: Any, file_ids: Iterable[int]) -> AutoRemoval:
    """Remove the albums and loose tracks of these missing files that qualify."""
    album_keys = []
    track_ids = []
    qualifying = untouched_deleted(connection, file_ids)
    for album_key in qualifying.album_keys:
        removed = connection.execute(
            "select * from library.confirm_missing_album_removal(%(album_key)s)", {"album_key": album_key},
        ).fetchone()
        if int(_value(removed, "removed_album_count") or 0) == 1:
            album_keys.append(album_key)
    for track_id in qualifying.loose_track_ids:
        removed = connection.execute(
            "select * from library.remove_deleted_loose_track(%(track_id)s)", {"track_id": track_id},
        ).fetchone()
        if int(_value(removed, "removed_track_count") or 0) == 1:
            track_ids.append(track_id)
    return AutoRemoval(album_keys, track_ids)


def untouched_deleted(connection: Any, file_ids: Iterable[int]) -> AutoRemoval:
    """The albums and loose tracks of these missing files that qualify. Nothing is removed."""
    ids = sorted({int(file_id) for file_id in file_ids})
    if not ids:
        return AutoRemoval([], [])
    # One set-based read for every candidate: it runs inside the publication transaction (PR #159 review H3).
    rows = connection.execute(_UNTOUCHED_DELETED_SQL, {"file_ids": ids}).fetchall()
    return AutoRemoval(
        [str(key) for row in rows if (key := _value(row, "album_key")) is not None],
        [int(_value(row, "track_id")) for row in rows if _value(row, "album_key") is None],
    )


def _value(row: object, key: str) -> object:
    if row is None:
        return None
    return row[key] if isinstance(row, dict) or hasattr(row, "keys") else row[0]


# An album-key mark relates to the album when the keys are equal or one extends the other
# (year-split and separate-release keys append "::..." to the album key).
_KEY_RELATED = "({key} = albums.album_key or starts_with({key}, albums.album_key || '::') " \
               "or starts_with(albums.album_key, {key} || '::'))"

# What a person decided about the album (alias `album`), pictures left out: a cover never counts.
_DECIDED_SQL = " or ".join(f"exists (select 1 from {kind.held})" for kind in KINDS
                           if kind.holds not in {"holds_additional_artwork", "holds_chosen_cover",
                                                 "holds_separate_release"})  # its own check is below

# The candidates are every track of an album with a deleted file, and each loose track with one, read once.
# A track is touched when any of its files is present or not "deleted" (an unreachable file never removes
# anything), when any file is outside a New Arrivals root (owner 2026-11-18: automatic removal is a New
# Arrivals rule; another source keeps its album as "Files missing" until the owner confirms), or when user
# data refers to it, by file path (plays, preferences, scrobbles and loves are often stored with no track id)
# or by track id. Each reference is an indexed lookup per candidate (migration 0314 adds the path indexes).
_UNTOUCHED_DELETED_SQL = f"""
    with deleted_files as materialized (
      select tracks.id as track_id, tracks.album_id
      from library.local_track_files files
      join library.local_tracks tracks on tracks.id = files.track_id
      where files.id = any(%(file_ids)s::bigint[])
    ), candidate_albums as materialized (
      select distinct album_id from deleted_files where album_id is not null
    ), candidate_tracks as materialized (
      select tracks.id as track_id, tracks.album_id, tracks.library_id
      from candidate_albums
      join library.local_tracks tracks on tracks.album_id = candidate_albums.album_id
      union
      select tracks.id, tracks.album_id, tracks.library_id
      from deleted_files
      join library.local_tracks tracks on tracks.id = deleted_files.track_id
      where deleted_files.album_id is null
    ), candidate_files as materialized (
      select files.id, files.track_id, files.private_path, files.scan_cache_stale, files.library_root_id,
             files.metadata #>> '{{scan_cache,missing_reason}}' as missing_reason, candidate_tracks.library_id
      from candidate_tracks
      join library.local_track_files files on files.track_id = candidate_tracks.track_id
    ), touched_tracks as materialized (
      select track_id from candidate_files
        where scan_cache_stale is false or missing_reason is distinct from 'deleted'
      union select files.track_id from candidate_files files
        left join library.library_roots roots on roots.id = files.library_root_id
        where roots.root_kind is distinct from 'new_arrivals'
      -- A correction "Write in tags" wrote; the detected-corrections table is derived from tags.
      union select files.track_id from candidate_files files
        join library.local_track_file_text_correction_writes w on w.track_file_id = files.id
      union select files.track_id from candidate_files files
        where exists (select 1 from library.tag_edit_intents intent
                      where intent.changes @> jsonb_build_array(jsonb_build_object('path', files.private_path)))
      union select files.track_id from candidate_files files
        join app.track_preferences p on p.track_key = files.private_path
      union select files.track_id from candidate_files files
        join integration.listen_history h on h.track_key = files.private_path
      union select files.track_id from candidate_files files
        join integration.pending_scrobbles s on s.track_key = files.private_path
      union select files.track_id from candidate_files files
        join integration.lastfm_loved_tracks l on l.track_key = files.private_path
      union select files.track_id from candidate_files files
        join library.exception_overrides o on o.library_id = files.library_id and o.track_key = files.private_path
      union select t.track_id from candidate_tracks t join app.track_preferences p on p.track_id = t.track_id
      union select t.track_id from candidate_tracks t join app.saved_loops l on l.track_id = t.track_id
      union select t.track_id from candidate_tracks t join app.saved_loop_orders l on l.track_id = t.track_id
      union select t.track_id from candidate_tracks t join integration.listen_history h on h.track_id = t.track_id
      union select t.track_id from candidate_tracks t join integration.pending_scrobbles s on s.track_id = t.track_id
      union select t.track_id from candidate_tracks t
        join integration.lastfm_loved_tracks l on l.track_id = t.track_id
      union select t.track_id from candidate_tracks t join library.exception_overrides o on o.track_id = t.track_id
      union select t.track_id from candidate_tracks t join library.local_mbid_assertions m on m.track_id = t.track_id
    )
    select album_key, track_id from (
      select albums.album_key, null::bigint as track_id
      from library.local_albums albums
      join candidate_albums on candidate_albums.album_id = albums.id
      where not exists (
          select 1 from candidate_tracks join touched_tracks using (track_id)
          where candidate_tracks.album_id = albums.id
        )
        and not exists (select 1 from app.album_ratings r
                        where r.library_id = albums.library_id and r.album_key = albums.album_key
                          and r.provenance is distinct from 'file_tag_scan')
        and not exists (select 1 from app.album_disc_ratings r
                        where r.library_id = albums.library_id and r.album_key = albums.album_key
                          and r.provenance is distinct from 'file_tag_scan')
        and not exists (select 1 from library.local_albums album where album.id = albums.id and ({_DECIDED_SQL}))
        and not exists (select 1 from library.local_mbid_assertions m where m.album_id = albums.id)
        and not exists (select 1 from library.separate_releases s
                        where s.library_id = albums.library_id and {_KEY_RELATED.format(key='s.release_key')})
        and not exists (select 1 from library.ignored_versions v
                        where v.library_id = albums.library_id and {_KEY_RELATED.format(key='v.version_key')})
        and not exists (select 1 from library.manual_versions m
                        where m.library_id = albums.library_id
                          and ({_KEY_RELATED.format(key='m.child_key')} or {_KEY_RELATED.format(key='m.parent_key')}))
        and not exists (select 1 from library.ignored_repairs i
                        where i.library_id = albums.library_id
                          and ({_KEY_RELATED.format(key='i.repair_key')} or i.metadata ->> 'album_key' = albums.album_key))
        and not (albums.metadata ? 'missing_kept_at')
      union all
      -- A loose track has no album-level marks; its own touches are the album's per-track ones.
      select null, candidate_tracks.track_id
      from candidate_tracks
      where candidate_tracks.album_id is null
        and not exists (select 1 from touched_tracks where touched_tracks.track_id = candidate_tracks.track_id)
    ) qualifying
    order by album_key nulls last, track_id
"""
