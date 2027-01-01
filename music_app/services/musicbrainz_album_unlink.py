"""Unlink one album from MusicBrainz: the one service behind Edit Tags' Continue & Unlink and a
cleared MBID in MusicBrainz Info. It changes this album only.

Nothing is blocked from matching afterwards, but no match is selected for the album
automatically until the user picks one. An album that took some of the songs of an unlinked album has
an unlink of ``only_this_release`` (0973): every other release is matched as usual.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from music_app.services.discogs_album_editions_postgres import follow_corrected_values
from music_app.services.musicbrainz_album_filing import unfile_album
from music_app.services.musicbrainz_enrichment_postgres import _aware_utc, _row_mapping
from music_app.services.musicbrainz_lookup_queue_postgres import start_album_lookup


def unlink(connection: Any, library_id: int, album_key: str, actor_account_id: int | None, now: datetime) -> bool:
    """In the caller's transaction. False when the album had no match to remove. Never follow
    it with ``notify_searchable_values_changed``: that does library-wide work for one album."""
    observed = _aware_utc(now)
    params = {"library_id": library_id, "album_key": album_key, "account_id": actor_account_id, "now": observed}
    if not _row_mapping(connection.execute(_UNLINK_SQL, params).fetchone()).get("unlinked"):
        return False
    follow_corrected_values(connection, [album_key])
    unfile_album(connection, library_id, album_key)
    start_album_lookup(connection, album_key=album_key, actor_account_id=actor_account_id, observed_at=observed)
    return True


def end_suggestions_only(connection: Any, library_id: int, album_key: str) -> None:
    """The user picked a match: in the caller's transaction, the album leaves suggestions-only
    and its stored suggestions go with it."""
    connection.execute(f"delete from library.local_album_release_unlinks where {_THIS_ALBUM};",
                       {"library_id": library_id, "album_key": album_key})


_THIS_ALBUM = "library_id = %(library_id)s and album_key = %(album_key)s"

_UNLINK_SQL = f"""
    with removed_release as (
      delete from library.local_album_musicbrainz_releases where {_THIS_ALBUM}
      returning release_group_mbid, release_mbid
    ), removed_identity as (
      delete from library.local_album_artist_identities where {_THIS_ALBUM}
      returning artist_mbid
    ), marked as (
      insert into library.local_album_release_unlinks (
        library_id, album_key, unlinked_release_group_mbid, unlinked_release_mbid, unlinked_by_account_id,
        unlinked_at)
      select %(library_id)s, %(album_key)s, (select release_group_mbid from removed_release limit 1),
             (select release_mbid from removed_release limit 1), %(account_id)s, %(now)s
      where exists (select 1 from removed_release where release_group_mbid is not null)
         or exists (select 1 from removed_identity)
      on conflict (library_id, album_key) do update
      set unlinked_release_group_mbid = excluded.unlinked_release_group_mbid,
          unlinked_release_mbid = excluded.unlinked_release_mbid,
          unlinked_by_account_id = excluded.unlinked_by_account_id, unlinked_at = excluded.unlinked_at,
          only_this_release = false
      returning 1
    ), removed_exceptions as (
      delete from library.local_album_tag_exceptions where {_THIS_ALBUM} and exists (select 1 from marked)
    ), removed_rows as (
      delete from library.local_album_musicbrainz_correction_rows where {_THIS_ALBUM} and exists (select 1 from marked)
    ), removed_failures as (
      delete from library.local_album_musicbrainz_correction_failures where {_THIS_ALBUM} and exists (select 1 from marked)
    ), removed_summary as (
      delete from library.local_album_musicbrainz_corrections where {_THIS_ALBUM} and exists (select 1 from marked)
    ), removed_groups as (
      -- Its Edits Queue counts, but not those of a finished split or conversion: it stays until it leaves by itself.
      delete from library.local_album_musicbrainz_correction_groups where {_THIS_ALBUM} and exists (select 1 from marked)
        and not (section in ('applied', 'state_written') and exists (
          select 1 from library.replaced_file_changes finished
          where finished.library_id = local_album_musicbrainz_correction_groups.library_id
            and finished.album_key = local_album_musicbrainz_correction_groups.album_key
            and finished.kind = local_album_musicbrainz_correction_groups.grouping))
    ), album as (
      update library.local_albums set corrected_title = null, corrected_album_artist = null,
        corrected_release_year = null, corrected_edition = null
      where {_THIS_ALBUM} and exists (select 1 from marked)
      returning id
    ), tracks as (
      update library.local_tracks set corrected_title = null, corrected_artist = null, corrected_track_number = null
      from album
      where local_tracks.album_id = album.id
        and (local_tracks.corrected_title is not null or local_tracks.corrected_artist is not null
             or local_tracks.corrected_track_number is not null)
    )
    select exists (select 1 from marked) as unlinked;
"""
