"""The stored side of loose-track matching (0761): the job's track, read by key, and its stored match."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from music_app.services.album_local_membership import KEPT_LOOSE_LABEL
from music_app.services.loose_album_scope import LOOSE_FILE_SQL
from music_app.services.musicbrainz_corrections_postgres import leaving_hour_sql
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte, _positive_id
from music_app.services.musicbrainz_loose_tracks import JOB_KIND, LOOSE_TRACK_MATCHER_VERSION
from music_app.services.musicbrainz_release_identity_postgres import EnrichmentJobQueue

_ENTRY = "files.metadata #>> '{scan_cache,file_entry,%s}'"
_TITLE, _ARTIST, _ALBUM, _LABEL, _SET_APART = (_ENTRY % key for key in (
    "title", "artist", "album", "local_album_membership_problem", "exception_type"))
# The album the track is asked with: none while the tag holds what the app itself filled in.
_ASKED_ALBUM = f"case when {_LABEL} = '{KEPT_LOOSE_LABEL}' then '' else coalesce(btrim({_ALBUM}), '') end"

# When a stored match is asked again: MusicBrainz gains recordings and albums, and an artist not matched then may be
# matched now.
_ASKED_AGAIN_AFTER, _UNMATCHED_ASKED_AGAIN_AFTER = "interval '30 days'", "interval '7 days'"

# The leased job's track with what it is asked with, each read by key: the file, its track, the artist's certain
# match, the stored match, and whether a local album of the artist holds a song of that title and length (a copy).
_LOAD_SQL = _active_library_cte() + f"""
    select tracks.library_id, tracks.id as track_id,
           coalesce(nullif(btrim({_TITLE}), ''), tracks.title) as title, coalesce(btrim({_ARTIST}), '') as artist,
           {_ASKED_ALBUM} as album, coalesce(tracks.duration_seconds, 0) as duration_seconds,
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
           artist_match.artist_mbid::text as artist_mbid,
           stored.track_id is not null and stored.matcher_version = %(matcher_version)s
             and (stored.compared_title, stored.compared_artist, stored.compared_album, stored.compared_seconds)
               = (coalesce(nullif(btrim({_TITLE}), ''), tracks.title), coalesce(btrim({_ARTIST}), ''),
                  {_ASKED_ALBUM}, coalesce(tracks.duration_seconds, 0))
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
    left join library.local_track_musicbrainz_matches stored
      on stored.library_id = tracks.library_id and stored.track_id = tracks.id
"""

_SAME_CHANGE = """((matches.state, matches.compared_title, matches.proposed_title)
                  is not distinct from (excluded.state, excluded.compared_title, excluded.proposed_title))"""

# A certain title is listed as applied from the moment it is found, and leaves the Edits Queue with the applied rows
# (0768); one that waits for a person stays until it is decided.
_STORE_SQL = f"""
    insert into library.local_track_musicbrainz_matches as matches (
      library_id, track_id, state, reason, compared_title, compared_artist, compared_album, compared_seconds,
      proposed_title, proposed_album, matcher_version, observed_at, leaves_at)
    values (%(library_id)s, %(track_id)s, %(state)s, %(reason)s, %(title)s, %(artist)s, %(album)s, %(seconds)s,
            %(proposed_title)s, %(proposed_album)s, %(matcher_version)s, %(observed_at)s,
            case when %(state)s = 'certain' then {leaving_hour_sql("%(observed_at)s::timestamptz")}
                 else 'infinity' end)
    on conflict (library_id, track_id) do update
      set state = excluded.state, reason = excluded.reason, compared_title = excluded.compared_title,
          compared_artist = excluded.compared_artist, compared_album = excluded.compared_album,
          compared_seconds = excluded.compared_seconds, proposed_title = excluded.proposed_title,
          proposed_album = excluded.proposed_album, matcher_version = excluded.matcher_version,
          observed_at = excluded.observed_at,
          -- The same change found again keeps its decision and its time in the queue.
          decision = case when {_SAME_CHANGE} then matches.decision end,
          decided_at = case when {_SAME_CHANGE} then matches.decided_at end,
          decided_by_account_id = case when {_SAME_CHANGE} then matches.decided_by_account_id end,
          written_at = null, put_back_at = null,
          leaves_at = case when {_SAME_CHANGE} then matches.leaves_at else excluded.leaves_at end
      -- A written title the file now shows stays as it is, for its Undo and its days in the Edits Queue; an undone
      -- one is not proposed again for the same title.
      where not (
        (matches.written_at is not null and matches.decision is distinct from 'undone'
         and matches.proposed_title = excluded.compared_title)
        or (matches.decision = 'undone' and matches.compared_title = excluded.compared_title
            and matches.proposed_title is not distinct from excluded.proposed_title))
"""


# The matches asked longest ago, the oldest first and a batch at a time, each read by 0939's two indexes: one job for
# each track's live file; a track with none counts as asked. A title written, or undone by a person, is settled.
_QUEUE_DUE_SQL = _active_library_cte() + f"""
    , due as materialized (
      (select matches.library_id, matches.track_id
       from active_library
       join library.local_track_musicbrainz_matches matches on matches.library_id = active_library.library_id
       where matches.written_at is null and matches.decision is distinct from 'undone'
         and matches.observed_at < %(observed_at)s - {_ASKED_AGAIN_AFTER}
       order by matches.observed_at limit %(limit)s)
      union
      (select matches.library_id, matches.track_id
       from active_library
       join library.local_track_musicbrainz_matches matches on matches.library_id = active_library.library_id
       where matches.reason = 'artist_not_matched'
         and matches.observed_at < %(observed_at)s - {_UNMATCHED_ASKED_AGAIN_AFTER}
       order by matches.observed_at limit %(limit)s)
    ), files as materialized (
      select due.library_id, due.track_id, file.id as file_id
      from due
      left join lateral (
        select files.id from library.local_track_files files
        where files.track_id = due.track_id and files.scan_cache_stale is false
        order by files.id limit 1
      ) file on true
    ), without_file as (
      update library.local_track_musicbrainz_matches matches set observed_at = %(observed_at)s
      from files
      where files.file_id is null and matches.library_id = files.library_id and matches.track_id = files.track_id
    ), queued as (
      insert into ops.metadata_enrichment_jobs (
        library_id, local_track_file_id, target_kind, job_kind, reason, state, priority, next_attempt_at, created_at,
        updated_at)
      select files.library_id, files.file_id, 'track_file', '{JOB_KIND}', 'loose_track_asked_again', 'queued', -10,
             %(observed_at)s, %(observed_at)s, %(observed_at)s
      from files where files.file_id is not null
      on conflict (library_id, local_track_file_id, job_kind)
        where state in ('queued', 'leased', 'retry_wait') and local_track_file_id is not null
      do nothing
      returning 1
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

    def store(self, track: Mapping[str, object], decision: Mapping[str, object], *, reason: str,
              observed_at: datetime) -> None:
        """The track's match for the values it was asked with; one upsert by its key."""
        with self._connect(self._database_url) as connection:
            connection.execute(_STORE_SQL, {
                "library_id": track["library_id"], "track_id": track["track_id"], "state": decision["state"],
                "reason": reason, "title": track["title"], "artist": track["artist"], "album": track["album"],
                "seconds": track["duration_seconds"], "proposed_title": decision["title"],
                "proposed_album": decision["album"], "matcher_version": LOOSE_TRACK_MATCHER_VERSION,
                "observed_at": observed_at})

    def queue_due(self, *, observed_at: datetime) -> int:
        """Queue a batch of the tracks asked longest ago; how many were queued."""
        return int(self._one(_QUEUE_DUE_SQL, {"observed_at": observed_at, "limit": _ASK_AGAIN_BATCH}).get("queued") or 0)

    def asked(self, track: Mapping[str, object], *, observed_at: datetime) -> None:
        """The track's stored match, if any, counts as asked now and stays as it is."""
        with self._connect(self._database_url) as connection:
            connection.execute(_ASKED_SQL, {"library_id": track["library_id"], "track_id": track["track_id"],
                                            "observed_at": observed_at})
