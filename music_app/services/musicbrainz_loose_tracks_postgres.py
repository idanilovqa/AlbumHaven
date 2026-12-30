"""The stored side of loose-track matching (0761): the job's track, read by key, and its stored match."""
from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime

from music_app.services.edits_queue_flat_order import FLAT_NAMES_SQL
from music_app.services.loose_album_scope import LOOSE_FILE_SQL
from music_app.services.loose_track_states import HELD_SQL, HOLD_TRACK_SQL
from music_app.services.musicbrainz_corrections_postgres import leaving_hour_sql
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte, _positive_id
from music_app.services.musicbrainz_loose_tracks import JOB_KIND, LOOSE_TRACK_MATCHER_VERSION, held_values
from music_app.services.musicbrainz_release_identity_postgres import EnrichmentJobQueue

_ENTRY = "files.metadata #>> '{scan_cache,file_entry,%s}'"
_TITLE, _ARTIST, _ALBUM, _YEAR, _LABEL, _SET_APART = (_ENTRY % key for key in (
    "title", "artist", "album", "year", "local_album_membership_problem", "exception_type"))
# The tag values a track is asked with, as its stored match keeps them.
_ASKED = f"""(coalesce(nullif(btrim({_TITLE}), ''), tracks.title), coalesce(btrim({_ARTIST}), ''),
                  coalesce(btrim({_ALBUM}), ''), coalesce(btrim({_YEAR}), ''), coalesce(tracks.duration_seconds, 0))"""

# When a stored match is asked again: MusicBrainz gains recordings and albums.
_ASKED_AGAIN_AFTER = "interval '30 days'"

# A song (``songs``) of the artist's albums that ``tracks`` is a copy of: the same title and length, in an album's own
# file.
_ORIGINAL = """songs.library_id = tracks.library_id and songs.artist_id = tracks.artist_id
               and songs.album_id is not null and songs.id <> tracks.id
               and lower(songs.title) = lower(tracks.title)
               and abs(songs.duration_seconds - tracks.duration_seconds) <= 3
               and exists (select 1 from library.local_track_files held
                           where held.track_id = songs.id and held.scan_cache_stale is false
                             and nullif(held.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '')
                                 is null)"""
# The release track each of those songs is paired with, where its album is matched to a release that is its own; no
# part of a track, and no track in several parts. Read through the artist's tracks, the album's decision and its
# release, each by key.
ORIGINALS_SQL = f"""(
             select jsonb_agg(distinct jsonb_build_object(
                      'title', song ->> 'title', 'album', coalesce(release_groups.title, releases.title),
                      'local_album', albums.title, 'year', decisions.original_year,
                      'group', releases.release_group_mbid, 'release', releases.mbid,
                      'certain', decisions.decision_source = 'manual' or decisions.certainty_tier is null,
                      'artists', (select jsonb_agg(credit -> 'artist_mbid') from jsonb_array_elements(
                                    case when jsonb_typeof(song -> 'artist_credit') = 'array'
                                           and song -> 'artist_credit' <> '[]'::jsonb
                                         then song -> 'artist_credit' else releases.artist_credit end) credits(credit))))
             from library.local_tracks songs
             join library.local_albums albums on albums.library_id = songs.library_id and albums.id = songs.album_id
             join library.local_album_musicbrainz_releases decisions
               on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
              and decisions.state = 'release' and not decisions.no_matching_edition
             join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
             left join integration.musicbrainz_release_groups release_groups
               on release_groups.mbid = releases.release_group_mbid
             cross join lateral jsonb_array_elements(decisions.track_pairing) pairs(pair)
             cross join lateral jsonb_array_elements(releases.media) media(medium)
             cross join lateral jsonb_array_elements(coalesce(medium -> 'tracks', '[]'::jsonb)) listed(song)
             where {_ORIGINAL}
               and case when pair ? 'local_track_id' then (pair ->> 'local_track_id')::bigint = songs.id
                        else (pair ->> 'track_number')::integer = songs.track_number
                             and coalesce(nullif((pair ->> 'disc_number')::integer, 0), 1)
                                 = coalesce(nullif(songs.disc_number, 0), 1) end
               and pair ->> 'joined' = 'false'
               and (medium ->> 'position')::integer = (pair ->> 'release_disc')::integer
               and (song ->> 'position')::integer = (pair ->> 'release_position')::integer)"""

# The leased job's track with what it is asked with, each read by key: the file, its track, the artist's certain
# match, the stored match, and whether a local album of the artist holds a song of that title and length (a copy).
# A person's look up asks again whatever was asked before.
_LOAD_SQL = _active_library_cte() + f"""
    select tracks.library_id, tracks.id as track_id,
           coalesce(nullif(btrim({_TITLE}), ''), tracks.title) as title, coalesce(btrim({_ARTIST}), '') as artist,
           coalesce(btrim({_ALBUM}), '') as album, coalesce(btrim({_YEAR}), '') as year,
           coalesce(tracks.duration_seconds, 0) as duration_seconds,
           regexp_replace(files.private_path, '^.*[/' || chr(92) || chr(92) || ']', '') as file_name,
           files.private_path, roots.root_path,
           {LOOSE_FILE_SQL} as loose,
           {_LABEL} = 'Duplicate track outside album folder' or exists (
             select 1 from library.local_tracks songs where {_ORIGINAL}) as known_copy,
           {ORIGINALS_SQL} as originals,
           nullif(btrim({_SET_APART}), '') is not null as set_apart,
           stored.untagged_folder_id is not null as of_folder,
           artist_match.artist_mbid::text as artist_mbid, remote.canonical_name as artist_name,
           jobs.reason <> 'manual_lookup' and stored.track_id is not null and stored.matcher_version = %(matcher_version)s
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
    left join library.library_roots roots on roots.id = files.library_root_id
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
      where local_track_musicbrainz_matches.untagged_folder_id is null
    returning track_id
"""
# A change no longer found goes, unless it was written or undone: those stay for their Undo and their days in the queue.
# One found by the song's sound (0955) goes only for a certain match. An approved one stays to be written while the tag
# is still the one it was approved over (%(held)s): the approval is the user's, and a look-up takes none back.
_DROP_CHANGES_SQL = f"""{HOLD_TRACK_SQL}
    delete from library.local_track_musicbrainz_corrections
    where library_id = %(library_id)s and track_id = %(track_id)s and field <> all(%(fields)s::text[])
      and written_at is null and decision is distinct from 'undone'
      and (decision is distinct from 'approved' or current_value is distinct from %(held)s::jsonb ->> field)
      and (found_by = 'names' or %(state)s = 'certain')
      and {HELD_SQL}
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
    order by found.field
    on conflict (library_id, track_id, field) do update
      set state = case when {_AFTER_UNDO} then 'review' else excluded.state end, after_undo = {_AFTER_UNDO},
          leaves_at = case when {_AFTER_UNDO} then 'infinity' else excluded.leaves_at end,
          current_value = excluded.current_value, proposed_value = excluded.proposed_value,
          sort_title = excluded.sort_title, flat_artist = excluded.flat_artist, flat_title = excluded.flat_title,
          decision = null, decided_at = null, found_by = 'names',
          decided_by_account_id = null, written_at = null, put_back_at = null, write_failed_at = null
      -- The same change found again keeps its decision and its time in the queue; an undone one is not proposed again,
      -- a written one the file shows stays for its Undo, and an old value still owed to the file is put back first.
      -- An approved one stays to be written, however certain it is now and whatever else is found for the same tag.
      where not (
        (kept.current_value, kept.proposed_value) = (excluded.current_value, excluded.proposed_value)
          and (kept.state = excluded.state or kept.after_undo or kept.decision is not distinct from 'undone')
        or kept.decision is not distinct from 'approved' and kept.written_at is null
          and kept.current_value = excluded.current_value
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
# The artist's loose tracks that waited for its match, and its copies of songs whose album was decided since they were
# compared: each copy once a decision. Read through the artist's own tracks; the copies are joined to the songs by
# their title. The artist is named by its id or by one of its albums.
_QUEUE_ARTIST_SQL = _active_library_cte() + f"""
    , songs as materialized (
      select tracks.library_id, tracks.id, tracks.artist_id, tracks.album_id, lower(tracks.title) as title,
             tracks.duration_seconds
      from active_library
      join library.local_tracks tracks
        on tracks.library_id = active_library.library_id
       and tracks.artist_id = coalesce(%(local_artist_id)s::bigint, (
             select artist_id from library.local_albums where id = %(local_album_id)s::bigint))
    ), asked as materialized (
      select songs.*, matches.reason, matches.observed_at
      from songs
      join library.local_track_musicbrainz_matches matches
        on matches.library_id = songs.library_id and matches.track_id = songs.id
       and matches.reason in ('artist_not_matched', 'known_copy', 'original_matched')
    ), due as materialized (
      select asked.library_id, asked.id as track_id
      from asked
      join library.local_artist_musicbrainz_matches artist_match
        on artist_match.library_id = asked.library_id and artist_match.local_artist_id = asked.artist_id
       and artist_match.state = 'matched'
      where asked.reason = 'artist_not_matched'
      union
      select asked.library_id, asked.id
      from asked
      join songs originals on originals.title = asked.title and originals.id <> asked.id
       and abs(originals.duration_seconds - asked.duration_seconds) <= 3
      join library.local_albums albums on albums.library_id = originals.library_id and albums.id = originals.album_id
      join library.local_album_musicbrainz_releases decisions
        on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
       and decisions.observed_at > asked.observed_at
      where asked.reason in ('known_copy', 'original_matched')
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
        transaction. Nothing where its folder was matched as a whole since it was asked: the song goes with that."""
        params = {
            "library_id": track["library_id"], "track_id": track["track_id"], "state": decision["state"],
            "reason": reason, **{name: track[name] for name in ("title", "artist", "album", "year")},
            "seconds": track["duration_seconds"], "matcher_version": LOOSE_TRACK_MATCHER_VERSION,
            "observed_at": observed_at, "fields": [change["field"] for change in changes],
            "states": [change["state"] for change in changes],
            "current_values": [change["current_value"] for change in changes],
            "proposed_values": [change["proposed_value"] for change in changes], "held": json.dumps(held_values(track))}
        with self._connect(self._database_url) as connection:
            if not connection.execute(_STORE_SQL, params).fetchone():
                return
            connection.execute(_DROP_CHANGES_SQL, params)
            connection.execute(_SORT_CHANGES_SQL, params)
            if changes:
                connection.execute(_STORE_CHANGES_SQL, params)

    def queue_due(self, *, observed_at: datetime) -> int:
        """Queue a batch of the tracks asked longest ago; how many were queued."""
        return int(self._one(_QUEUE_DUE_SQL, {
            "observed_at": observed_at, "limit": _ASK_AGAIN_BATCH, "reason": "loose_track_asked_again"}).get("queued") or 0)

    def queue_artist(self, local_artist_id: int, *, observed_at: datetime) -> int:
        """Queue the artist's copies whose originals' albums were decided since, and its loose tracks that had no
        matched artist when they were asked; how many were queued."""
        return self._queue_of(_positive_id(local_artist_id), None, observed_at)

    def queue_album(self, local_album_id: int, *, observed_at: datetime) -> int:
        """As ``queue_artist``, for the artist of this album."""
        return self._queue_of(None, _positive_id(local_album_id), observed_at)

    def _queue_of(self, local_artist_id: int | None, local_album_id: int | None, observed_at: datetime) -> int:
        return int(self._one(_QUEUE_ARTIST_SQL, {
            "observed_at": observed_at, "local_artist_id": local_artist_id, "local_album_id": local_album_id,
            "reason": "loose_track_artist_matched"}).get("queued") or 0)

    def asked(self, track: Mapping[str, object], *, observed_at: datetime) -> None:
        """The track's stored match, if any, counts as asked now and stays as it is."""
        with self._connect(self._database_url) as connection:
            connection.execute(_ASKED_SQL, {"library_id": track["library_id"], "track_id": track["track_id"],
                                            "observed_at": observed_at})
