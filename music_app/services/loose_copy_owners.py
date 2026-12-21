"""The album a loose single track copies, kept on the track (``local_tracks.album_id``), per changed track.

A track the membership rule calls "Single track in a folder of unrelated tracks" builds no album of its own.
When it is a song of exactly one album of the same album artist at its place (same folded title, disc and
track number, within 2 s: copy_folder_links' copy rule, through 0415's index), its track names that album, as
an outside-folder duplicate's track does. The album's duplicate result then loads it with the album's own
tracks: its song keeps the Problematic Files duplicate mark and Duplicate copies lists the copy, while the
label keeps the copy off the album's card. When it no longer qualifies, the track names no album again.

Keyed: the relation pass hands in the paths it publishes and the albums it publishes, whose own loose copies are
re-checked; each song is one index lookup. Returns the albums gained or lost, for the pass to publish.
"""
from __future__ import annotations

from collections.abc import Iterable

from music_app.services.album_local_membership import LONE_TRACK_LABEL
from music_app.services.copy_folder_links import _COPY_OF

_LABEL = "files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}'"

_REFRESH_SQL = f"""
    with given_files as materialized (
      select files.track_id, files.metadata from library.local_track_files files
      where files.private_path = any(%(paths)s::text[]) and files.scan_cache_stale is false
      union
      select files.track_id, files.metadata from library.local_tracks owned
      cross join lateral (select files.track_id, files.metadata from library.local_track_files files
                          where files.track_id = owned.id and files.scan_cache_stale is false offset 0) files
      where owned.album_id = any(%(album_ids)s::bigint[])
    ), given as materialized (
      select tracks.id, tracks.album_id as previous_album_id,
        library.duplicate_identity_text(tracks.title) as title_identity, tracks.track_number,
        coalesce(nullif(tracks.disc_number, 0), 1) as disc, tracks.duration_seconds,
        library.duplicate_identity_text(files.metadata #>> '{{scan_cache,file_entry,album_artist}}')
          as artist_identity
      from given_files files
      cross join lateral (select tracks.* from library.local_tracks tracks where tracks.id = files.track_id
                          offset 0) tracks
      where tracks.library_id = %(library_id)s and {_LABEL} = %(label)s
    ), owners as materialized (
      select given.id, min(other.album_id) as owner_id, count(distinct other.album_id) as choices
      from given
      cross join lateral (
        select other.album_id from library.local_tracks other
        where other.track_number is not null and other.id <> given.id and other.album_id is not null
          and {_COPY_OF.format(mine='given')}
        offset 0) other
      cross join lateral (select albums.artist_id, albums.metadata from library.local_albums albums
                          where albums.id = other.album_id offset 0) albums
      left join lateral (select artists.name from library.local_artists artists
                         where artists.id = albums.artist_id offset 0) artists on true
      where given.track_number is not null and given.title_identity <> '' and given.artist_identity <> ''
        and library.duplicate_identity_text(coalesce(nullif(albums.metadata ->> 'album_artist', ''), artists.name))
            = given.artist_identity
      group by given.id
    ), desired as materialized (
      select given.id, given.previous_album_id,
        case when owners.choices = 1 then owners.owner_id end as album_id
      from given left join owners using (id)
    ), updated as (
      update library.local_tracks tracks set album_id = desired.album_id
      from desired
      where tracks.id = desired.id and tracks.album_id is distinct from desired.album_id
      returning desired.previous_album_id, desired.album_id
    )
    select previous_album_id as album_id from updated where previous_album_id is not null
    union select album_id from updated where album_id is not null
"""


def refresh_loose_copy_owners(connection, library_id: int, *, paths: Iterable[str] = (),
                              album_ids: Iterable[int] = ()) -> set[int]:
    """Point the loose single tracks among ``paths`` and those ``album_ids`` hold at the album they copy."""
    paths = sorted({str(path) for path in paths if path})
    album_ids = sorted({int(value) for value in album_ids if value and int(value) > 0})
    if not paths and not album_ids:
        return set()
    return {int(row["album_id"]) for row in connection.execute(_REFRESH_SQL, {
        "library_id": library_id, "paths": paths, "album_ids": album_ids, "label": LONE_TRACK_LABEL}).fetchall()}
