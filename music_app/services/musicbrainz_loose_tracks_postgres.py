"""The stored side of loose-track matching (0761): the job's track, read by key, and its stored match."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from music_app.services.edits_queue_flat_order import FLAT_NAMES_SQL
from music_app.services.loose_album_scope import LOOSE_FILE_SQL
from music_app.services.musicbrainz_corrections_postgres import leaving_hour_sql
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte, _positive_id
from music_app.services.musicbrainz_loose_tracks import JOB_KIND, LOOSE_TRACK_MATCHER_VERSION
from music_app.services.musicbrainz_release_identity_postgres import EnrichmentJobQueue

_ENTRY = "files.metadata #>> '{scan_cache,file_entry,%s}'"
_TITLE, _ARTIST, _ALBUM, _YEAR, _LABEL, _SET_APART = (_ENTRY % key for key in (
    "title", "artist", "album", "year", "local_album_membership_problem", "exception_type"))
# The tag values a track is asked with, as its stored match keeps them.
_ASKED = f"""(coalesce(nullif(btrim({_TITLE}), ''), tracks.title), coalesce(btrim({_ARTIST}), ''),
                  coalesce(btrim({_ALBUM}), ''), coalesce(btrim({_YEAR}), ''), coalesce(tracks.duration_seconds, 0))"""

# When a stored match is asked again: MusicBrainz gains recordings and albums.
_ASKED_AGAIN_AFTER = "interval '30 days'"

# The leased job's track with what it is asked with, each read by key: the file, its track, the artist's certain
# match, the stored match, and whether a local album of the artist holds a song of that title and length (a copy).
_LOAD_SQL = _active_library_cte() + f"""
    select tracks.library_id, tracks.id as track_id,
           coalesce(nullif(btrim({_TITLE}), ''), tracks.title) as title, coalesce(btrim({_ARTIST}), '') as artist,
           coalesce(btrim({_ALBUM}), '') as album, coalesce(btrim({_YEAR}), '') as year,
           coalesce(tracks.duration_seconds, 0) as duration_seconds,
           {LOOSE_FILE_SQL} as loose,
           {_LABEL} = 'Duplicate track outside album folder' or exists (
             select 1 from library.local_tracks songs
             where songs.library_id = tracks.library_id and songs.artist_id = tracks.artist_id
               and songs.album_id is not null and songs.id <> tracks.id
               and lower(songs.title) = lower(tracks.title)
               and abs(songs.duration_seconds - tracks.duration_seconds) <= 3
               and exists (select 1 from library.local_track_files held
                           where held.track_id = songs.id and held.scan_cache_stale is false
                             and nullif(held.metadata #>> '{{scan_cache,file_entry,local_album_membership_problem}}', '')
                                 is null)) as known_copy,
           nullif(btrim({_SET_APART}), '') is not null as set_apart,
           artist_match.artist_mbid::text as artist_mbid, remote.canonical_name as artist_name,
           stored.track_id is not null and stored.matcher_version = %(matcher_version)s
             and (stored.compared_title, stored.compared_artist, stored.compared_album, stored.compared_year,
                  stored.compared_seconds)
               = {_ASKED}
             and stored.observed_at > now() - {_ASKED_AGAIN_AFTER}
             and not (stored.reason = 'artist_not_matched' and artist_match.artist_mbid is not null) as compared
    from active_library
    join ops.metadata_enrichment_jobs jobs
      on jobs.library_id = active_library.library_id and jobs.id = %(job_id)s and jobs.job_kind = '{JOB_KIND}'
     and jobs.state = 'leased' and jobs.lease_owner = %(worker_id)s
    join library.local_track_files files on files.id = jobs.local_track_file_id and files.scan_cache_stale is false
    join library.local_tracks tracks on tracks.id = files.track_id
    left join library.local_artist_musicbrainz_matches artist_match
      on artist_match.library_id = tracks.library_id and artist_match.local_artist_id = tracks.artist_id
     and artist_match.state = 'matched'
    left join integration.musicbrainz_artists remote on remote.mbid = artist_match.artist_mbid
    left join library.local_track_musicbrainz_matches stored
      on stored.library_id = tracks.library_id and stored.track_id = tracks.id
"""

_STORE_SQL = """
    insert into library.local_track_musicbrainz_matches (
      library_id, track_id, state, reason, compared_title, compared_artist, compared_album, compared_year,
      compared_seconds, matcher_version, observed_at)
    values (%(library_id)s, %(track_id)s, %(state)s, %(reason)s, %(title)s, %(artist)s, %(album)s, %(year)s,
            %(seconds)s, %(matcher_version)s, %(observed_at)s)
    on conflict (library_id, track_id) do update
      set state = excluded.state, reason = excluded.reason, compared_title = excluded.compared_title,
          compared_artist = excluded.compared_artist, compared_album = excluded.compared_album,
          compared_year = excluded.compared_year, compared_seconds = excluded.compared_seconds,
          matcher_version = excluded.matcher_version, observed_at = excluded.observed_at
"""
# A change no longer found goes, unless it was written or undone: those stay for their Undo and their days in the queue.
_DROP_CHANGES_SQL = """
    delete from library.local_track_musicbrainz_corrections
    where library_id = %(library_id)s and track_id = %(track_id)s and field <> all(%(fields)s::text[])
      and written_at is null and decision is distinct from 'undone'
"""
# A track is one item of the queue, so all its changes sort alike.
_FLAT_NAMES = FLAT_NAMES_SQL.format(artist="%(artist)s::text", title="%(album)s::text")
_SORT_CHANGES_SQL = f"""
    update library.local_track_musicbrainz_corrections changes
    set sort_title = named.sort_title, flat_artist = named.flat_artist, flat_title = named.flat_title
    from (select left(lower(%(artist)s::text || ' ' || %(title)s::text), 256) as sort_title, {_FLAT_NAMES}) named
    where library_id = %(library_id)s and track_id = %(track_id)s
      and (changes.sort_title, changes.flat_artist, changes.flat_title)
          is distinct from (named.sort_title, named.flat_artist, named.flat_title)
"""
# A certain change is listed as applied from the moment it is found, and leaves the Edits Queue with the applied rows
# (0768); one that waits for a person stays until it is decided.
# Another value found where the user undid one, the tag unchanged, waits for approval however certain it is, and so does
# every later one there (0949).
_AFTER_UNDO = """(kept.current_value = excluded.current_value
                      and (kept.after_undo or kept.decision is not distinct from 'undone'))"""
_STORE_CHANGES_SQL = f"""
    insert into library.local_track_musicbrainz_corrections as kept (
      library_id, track_id, field, state, current_value, proposed_value, sort_title, leaves_at,
      flat_title, flat_artist)
    select %(library_id)s, %(track_id)s, found.field, found.state, found.current_value, found.proposed_value,
           left(lower(%(artist)s::text || ' ' || %(title)s::text), 256),
           case when found.state = 'certain' then {leaving_hour_sql("%(observed_at)s::timestamptz")}
                else 'infinity' end,
           {_FLAT_NAMES}
    from unnest(%(fields)s::text[], %(states)s::text[], %(current_values)s::text[], %(proposed_values)s::text[])
      as found(field, state, current_value, proposed_value)
    on conflict (library_id, track_id, field) do update
      set state = case when {_AFTER_UNDO} then 'review' else excluded.state end, after_undo = {_AFTER_UNDO},
          leaves_at = case when {_AFTER_UNDO} then 'infinity' else excluded.leaves_at end,
          current_value = excluded.current_value, proposed_value = excluded.proposed_value,
          sort_title = excluded.sort_title, flat_artist = excluded.flat_artist, flat_title = excluded.flat_title,
          decision = null, decided_at = null,
          decided_by_account_id = null, written_at = null, put_back_at = null
      -- The same change found again keeps its decision and its time in the queue; an undone one is not proposed again,
      -- a written one the file shows stays for its Undo, and an old value still owed to the file is put back first.
      where not (
        (kept.current_value, kept.proposed_value) = (excluded.current_value, excluded.proposed_value)
          and (kept.state = excluded.state or kept.after_undo or kept.decision is not distinct from 'undone')
        or kept.written_at is not null and kept.decision is distinct from 'undone'
          and kept.proposed_value = excluded.current_value
        or kept.pending_write is not distinct from 'put_back')
"""
_QUEUE_FILES = f"""
      insert into ops.metadata_enrichment_jobs (
        library_id, local_track_file_id, target_kind, job_kind, reason, state, priority, next_attempt_at, created_at,
        updated_at)
      select files.library_id, files.file_id, 'track_file', '{JOB_KIND}', %(reason)s, 'queued', -10,
             %(observed_at)s, %(observed_at)s, %(observed_at)s
      from files where files.file_id is not null
      on conflict (library_id, local_track_file_id, job_kind)
        where state in ('queued', 'leased', 'retry_wait') and local_track_file_id is not null
      do nothing
      returning 1"""
_LIVE_FILE = """left join lateral (
        select files.id from library.local_track_files files
        where files.track_id = due.track_id and files.scan_cache_stale is false
        order by files.id limit 1
      ) file on true"""
# The matches asked longest ago, the oldest first and a batch at a time, read by 0939's index: one job for each
# track's live file; a track with none counts as asked.
_QUEUE_DUE_SQL = _active_library_cte() + f"""
    , due as materialized (
      select matches.library_id, matches.track_id
      from active_library
      join library.local_track_musicbrainz_matches matches on matches.library_id = active_library.library_id
      where matches.observed_at < %(observed_at)s - {_ASKED_AGAIN_AFTER}
      order by matches.observed_at limit %(limit)s
    ), files as materialized (
      select due.library_id, due.track_id, file.id as file_id from due {_LIVE_FILE}
    ), without_file as (
      update library.local_track_musicbrainz_matches matches set observed_at = %(observed_at)s
      from files
      where files.file_id is null and matches.library_id = files.library_id and matches.track_id = files.track_id
    ), queued as ({_QUEUE_FILES}
    )
    select count(*)::integer as queued from queued
"""
# The artist's loose tracks that waited for its match, through the artist's own tracks.
_QUEUE_ARTIST_SQL = _active_library_cte() + f"""
    , due as materialized (
      select matches.library_id, matches.track_id
      from active_library
      join library.local_tracks tracks
        on tracks.library_id = active_library.library_id and tracks.artist_id = %(local_artist_id)s
      join library.local_artist_musicbrainz_matches artist_match
        on artist_match.library_id = tracks.library_id and artist_match.local_artist_id = tracks.artist_id
       and artist_match.state = 'matched'
      join library.local_track_musicbrainz_matches matches
        on matches.library_id = tracks.library_id and matches.track_id = tracks.id
       and matches.reason = 'artist_not_matched'
    ), files as materialized (
      select due.library_id, due.track_id, file.id as file_id from due {_LIVE_FILE}
    ), queued as ({_QUEUE_FILES}
    )
    select count(*)::integer as queued from queued
"""
_ASKED_SQL = """
    update library.local_track_musicbrainz_matches set observed_at = %(observed_at)s
    where library_id = %(library_id)s and track_id = %(track_id)s
"""
_ASK_AGAIN_BATCH = 200


class LooseTrackJobs(EnrichmentJobQueue):
    job_kind = JOB_KIND

    def load(self, *, job_id: int, worker_id: str) -> dict[str, object] | None:
        params = {"job_id": _positive_id(job_id), "worker_id": str(worker_id),
                  "matcher_version": LOOSE_TRACK_MATCHER_VERSION}
        return self._one(_LOAD_SQL, params) or None

    def store(self, track: Mapping[str, object], decision: Mapping[str, object],
              changes: list[Mapping[str, object]], *, reason: str, observed_at: datetime) -> None:
        """The track's match for the values it was asked with, and the tags it corrects; by its key, in one
        transaction."""
        params = {
            "library_id": track["library_id"], "track_id": track["track_id"], "state": decision["state"],
            "reason": reason, **{name: track[name] for name in ("title", "artist", "album", "year")},
            "seconds": track["duration_seconds"], "matcher_version": LOOSE_TRACK_MATCHER_VERSION,
            "observed_at": observed_at, "fields": [change["field"] for change in changes],
            "states": [change["state"] for change in changes],
            "current_values": [change["current_value"] for change in changes],
            "proposed_values": [change["proposed_value"] for change in changes]}
        with self._connect(self._database_url) as connection:
            connection.execute(_STORE_SQL, params)
            connection.execute(_DROP_CHANGES_SQL, params)
            connection.execute(_SORT_CHANGES_SQL, params)
            if changes:
                connection.execute(_STORE_CHANGES_SQL, params)

    def queue_due(self, *, observed_at: datetime) -> int:
        """Queue a batch of the tracks asked longest ago; how many were queued."""
        return int(self._one(_QUEUE_DUE_SQL, {
            "observed_at": observed_at, "limit": _ASK_AGAIN_BATCH, "reason": "loose_track_asked_again"}).get("queued") or 0)

    def queue_artist(self, local_artist_id: int, *, observed_at: datetime) -> int:
        """Queue the artist's loose tracks that had no matched artist when they were asked; how many were queued."""
        return int(self._one(_QUEUE_ARTIST_SQL, {
            "observed_at": observed_at, "local_artist_id": _positive_id(local_artist_id),
            "reason": "loose_track_artist_matched"}).get("queued") or 0)

    def asked(self, track: Mapping[str, object], *, observed_at: datetime) -> None:
        """The track's stored match, if any, counts as asked now and stays as it is."""
        with self._connect(self._database_url) as connection:
            connection.execute(_ASKED_SQL, {"library_id": track["library_id"], "track_id": track["track_id"],
                                            "observed_at": observed_at})
