"""PostgreSQL authority for local album release identity (MusicBrainz Delivery 2, S1).

One background job per local artist (job kind ``musicbrainz_album_releases``) compares the
artist's albums with the releases of the MusicBrainz artist each album belongs to: its own
per-album identity first, else the artist's accepted match; an artist the matcher left
without one (S2: collaborations, credited performers, "Various Artists") has its albums found
by their release credits. The job runs after the artist's own job, in the same enrichment
queue, and never touches media.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from music_app.services.musicbrainz_enrichment_postgres import (
    ALBUM_COMPARISON_JOB_KIND,
    PLACEHOLDER_ARTIST_NAMES,
    _active_library_cte,
    _aware_utc,
    _bounded_text,
    _connect,
    _positive_id,
    _row_mapping,
    _transaction,
)
from music_app.services.album_local_extras import write_album_leftovers
from music_app.services.album_local_membership import album_tracks_sql
from music_app.services.enrichment_job_leases import job_claimed, jobs_in_work
from music_app.services.filename_evidence import overlay_filename_evidence
from music_app.services.filename_evidence_postgres import refresh_artist_filename_evidence, refresh_filename_evidence
from music_app.services.musicbrainz_cover_credits_postgres import (
    ADVANCE_BACKFILL,
    CLAIM_WORK_ORIGINALS,
    CLAIM_WORK_RECORDING_BROWSE,
    END_BACKFILL,
    END_WORK_RECORDING_BROWSE,
    READ_BACKFILL,
    REREAD_BATCH,
    REREAD_UNDETERMINED_WORKS,
    START_BACKFILL,
    STORE_TRACK_RECORDINGS,
    STORE_WORK_ORIGINALS,
    STORE_WORK_RECORDING_BROWSE,
    TRACK_RECORDINGS_BATCH,
    TRACK_RECORDINGS_DUE,
    WORK_ORIGINALS_BATCH,
    store_recording_works,
)
from music_app.services.musicbrainz_unlink_rules import refused_sql, refuses, suggestions_only_sql
from music_app.services.musicbrainz_evidence import (
    SPECIAL_PURPOSE_ARTISTS,
    collaboration_participants,
    fold,
    has_non_latin_letters,
    title_agreement,
)
from music_app.services.loose_album_scope import LOOSE_FILE_SQL
from music_app.services.musicbrainz_original_year import album_years
from music_app.services.musicbrainz_release_identity import (
    DIAGNOSTICS,
    RELEASE_MATCHER_SCOPES,
    RELEASE_MATCHER_VERSION,
    certainty_marker,
)
from music_app.services.musicbrainz_track_order import track_order_proposals
from music_app.services.musicbrainz_waiting_albums import (
    ASKED_AGAIN, ASKED_FIRST, asked_again_sql, stored_state_sql)
from music_app.services.release_versions import INSTRUMENTAL_IN_TITLE, PART_IN_TITLE
from music_app.services.tracklist_sections import local_disc_number, section_retry_at, untagged_disc

JOB_KIND = ALBUM_COMPARISON_JOB_KIND
_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
_STALE_AFTER = "30 days"

# An artist the matcher left without an identity (a collaboration, a performer credited with
# a composer, a display name such as "Various Artists"): its albums are found by their
# release credits instead. Split artists' undecided albums and manual decisions are left alone.
# A settled collaboration (no single artist MBID) keeps its albums compared the same way.
_CREDITED_ONLY_SQL = ("(matches.decision_source = 'automatic'"
                      " and matches.state in ('manual_review', 'ambiguous', 'not_found', 'collaboration'))")


# An album a job of its artist compares, and so the only one that makes the artist due (an album left out of the
# job would stay due, and queue its artist again on every sweep): one with an accepted match, a per-album identity
# or its credits. A display name ("VA", "Unknown Artist") is never matched: its albums are compared by their tracks.
_COMPARED_ALBUM_SQL = ("""(coalesce(identities.artist_mbid,
                 case when matches.state = 'matched' then matches.artist_mbid end) is not null
                 or """ + _CREDITED_ONLY_SQL + """
                 -- A split name's albums no identity files yet are decided by their own releases (matcher 11).
                 or matches.state = 'per_album'
                 or (coalesce(matches.decision_source, 'automatic') = 'automatic'
                     and lower(btrim(artists.name)) in ("""
                       + ", ".join(f"'{name}'" for name in PLACEHOLDER_ARTIST_NAMES) + ")))")


def _job_albums_sql(job: str) -> str:
    """A job's albums: an artist job's own albums, or an album job's one album with no local
    artist (a job names exactly one of the two, 0403)."""
    return (f"(albums.artist_id = {job}.local_artist_id"
            f" or (albums.id = {job}.local_album_id and albums.artist_id is null))")


# An album with no local artist is compared only with two songs or more.
_TWO_SONGS_SQL = """(select count(*) from """ + album_tracks_sql("albums") + """
                    where tracks.library_id = albums.library_id) >= 2"""
# An artist whose albums are compared: an accepted match, per-album identities or credits.
# A track the matcher compares (``tracks``). Not one whose files are all gone (rows kept, marked stale): an
# album with no such track is left out, and its stored decision stays for when the files return. Not a
# whole-album image an active CUE sheet splits: its CUE tracks are compared instead, as browse shows them. Not a
# CUE track no active sheet plays: a replaced revision's, or the losing sheet's of a doubly played image.
# A compared track has a live file that is no loose track (loose_album_scope): an album of loose tracks
# alone, like one whose files are gone, has no compared track and is matched to no release.
COMPARED_TRACK_SQL = """(
                  not exists (select 1 from library.local_track_files files where files.track_id = tracks.id)
                  or exists (select 1 from library.local_track_files files
                             where files.track_id = tracks.id and files.scan_cache_stale is false
                               and not (""" + LOOSE_FILE_SQL + """)))
                and (tracks.evidence_source is distinct from 'cue_program'
                     or exists (select 1 from library.cue_track_segments segments
                                join library.cue_programs programs
                                  on programs.id = segments.program_id and programs.is_active and programs.is_valid
                                where segments.track_id = tracks.id))
                and not exists (
                  select 1
                  from library.local_track_files files
                  join library.cue_media_sources media
                    on media.library_id = tracks.library_id and media.private_path = files.private_path
                  join library.cue_track_segments segments on segments.media_source_id = media.id
                  join library.cue_programs programs
                    on programs.id = segments.program_id and programs.is_active and programs.is_valid
                  where files.track_id = tracks.id and files.scan_cache_stale is false)"""

_ARTIST_WITH_IDENTITY_SQL = """
    exists (
      select 1 from library.local_albums albums
      left join library.local_album_artist_identities identities
        on identities.library_id = albums.library_id and identities.album_key = albums.album_key
      where albums.library_id = artists.library_id and albums.artist_id = artists.id
        and """ + _COMPARED_ALBUM_SQL + """
        and exists (select 1 from """ + album_tracks_sql("albums") + """
                    where tracks.library_id = albums.library_id)
    )
"""


class EnrichmentJobQueue:
    """Claim and finish one kind of per-artist enrichment job in the shared queue."""

    job_kind = ""

    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._config = config
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for MusicBrainz enrichment.")
        self._connect = connect or _connect

    def claim_due_job(self, *, worker_id: str, now: datetime, lease_duration: timedelta,
                      min_priority: int | None = None) -> dict[str, object] | None:
        """The next due job, highest priority first; ``min_priority`` claims only jobs at or
        above it (the library owner's manual lookups)."""
        claimed_at = _aware_utc(now)
        params = {"worker_id": _bounded_text(worker_id, 128, required=True), "now": claimed_at,
                  "lease_expires_at": claimed_at + lease_duration, "job_kind": self.job_kind,
                  "min_priority": min_priority, "in_work": jobs_in_work()}
        sql = _active_library_cte() + """
            , due_job as (
              select jobs.id from ops.metadata_enrichment_jobs jobs
              join active_library on active_library.library_id = jobs.library_id
              where jobs.job_kind = %(job_kind)s
                and (%(min_priority)s::integer is null or jobs.priority >= %(min_priority)s::integer)
                and ((jobs.state in ('queued', 'retry_wait') and jobs.next_attempt_at <= %(now)s)
                     or (jobs.state = 'leased' and jobs.lease_expires_at <= %(now)s
                         and not (jobs.id = any(%(in_work)s::bigint[]))))
              order by jobs.priority desc, jobs.next_attempt_at, jobs.id
              for update skip locked
              limit 1
            )
            update ops.metadata_enrichment_jobs jobs
            set state = 'leased', lease_owner = %(worker_id)s, lease_expires_at = %(lease_expires_at)s,
                attempt_count = jobs.attempt_count + 1, updated_at = %(now)s
            from due_job where jobs.id = due_job.id
            returning jobs.*;
        """
        job = self._one(sql, params) or None
        job_claimed(job)
        return job

    def finish(self, *, job_id: int, worker_id: str, state: str, classification: str, observed_at: datetime,
               retry_at: datetime | None = None, safe_error: str | None = None, attempted: bool = True) -> bool:
        """``attempted`` False: the job only waited (``wait_for_copies``), which is no attempt."""
        if state not in {"succeeded", "retry_wait", "exhausted"}:
            raise ValueError("Enrichment job state is invalid.")
        params = {"job_id": _positive_id(job_id), "worker_id": _bounded_text(worker_id, 128, required=True),
                  "job_kind": self.job_kind, "state": state,
                  "classification": _bounded_text(classification, 64, required=True),
                  "observed_at": _aware_utc(observed_at), "retry_at": _aware_utc(retry_at) if retry_at else None,
                  "safe_error": _bounded_text(safe_error, 1024) or None, "attempted": attempted}
        sql = """
            update ops.metadata_enrichment_jobs
            set state = %(state)s, lease_owner = null, lease_expires_at = null,
                attempt_count = case when %(attempted)s then attempt_count else greatest(attempt_count - 1, 0) end,
                next_attempt_at = coalesce(%(retry_at)s, next_attempt_at),
                provider_classification = %(classification)s, provider_observed_at = %(observed_at)s,
                last_error = %(safe_error)s, updated_at = %(observed_at)s,
                completed_at = case when %(state)s = 'retry_wait' then null else %(observed_at)s end
            where id = %(job_id)s and job_kind = %(job_kind)s and state = 'leased' and lease_owner = %(worker_id)s
            returning true as updated;
        """
        return bool(self._one(sql, params).get("updated"))

    def _one(self, sql: str, params: dict[str, object]) -> dict[str, object]:
        with self._connect(self._database_url) as connection:
            return _row_mapping(connection.execute(sql, params).fetchone())


class MusicBrainzReleaseIdentityPostgresRepository(EnrichmentJobQueue):
    job_kind = JOB_KIND

    def enqueue(self, *, reason: str, observed_at: datetime, local_artist_id: int | None = None,
                force: bool = False, weekly: bool = False) -> int:
        """Queue album comparison for artists with an identity whose albums have no current
        decision (new albums, an older matcher, older than 30 days, or ``force`` after the
        artist's own match changed; with ``weekly`` also an album not at a release whose week
        is over, ``_week_over_sql``). One active job per artist."""
        params = _enqueue_params(reason=reason, observed_at=observed_at, force=force, weekly=weekly,
                                 local_artist_ids=None if local_artist_id is None else [local_artist_id])
        return int(self._one(_ENQUEUE_ALBUMS, params).get("enqueued") or 0)

    def enqueue_bonus_join_candidates(self, *, observed_at: datetime) -> int:
        """Re-decide only the artists with a bonus-only join candidate (album_bonus_joins): an album of the artist
        with a smaller album of theirs in the same release group that has no decision yet. One read and one
        enqueue of those artists; never the whole library's matching again."""
        with self._connect(self._database_url) as connection:
            artists = [int(_row_mapping(row)["local_artist_id"])
                       for row in connection.execute(_BONUS_JOIN_CANDIDATE_ARTISTS).fetchall()]
            if not artists:
                return 0
            return enqueue_artists(connection, artists, reason="bonus_join_candidates", observed_at=observed_at)

    def artistless_progress(self) -> tuple[int, int]:
        """How many albums with no local artist are compared and how many still wait."""
        row = self._one(_ARTISTLESS_PROGRESS, {})
        return int(row.get("compared") or 0), int(row.get("waiting") or 0)

    def load_context(self, *, job_id: int, worker_id: str) -> list[dict[str, object]]:
        """The leased artist's albums with tracks, grouped by the MusicBrainz artist each
        belongs to (none for albums found by their credits): one resolver context per group. An
        album job (an album with no local artist) is one context, named by its album artist.
        Placeholder tags are read through the albums' file-name evidence (0285), refreshed first for
        this artist's albums only (an album job's own album); each filled field is flagged derived. Each track
        names the stored copy of its album it is of (``mark_copies``); ``CopiesOutOfDate`` while that is not known."""
        # Here, not above: that module reads this one's COMPARED_TRACK_SQL.
        from music_app.services.album_one_copy_postgres import mark_copies

        params = {"job_id": _positive_id(job_id), "worker_id": _bounded_text(worker_id, 128, required=True),
                  "job_kind": JOB_KIND}
        sql = _active_library_cte() + """
            select artists.id as local_artist_id, coalesce(artists.name, albums.metadata->>'album_artist') as local_name,
                   coalesce(identities.artist_mbid,
                            case when matches.state = 'matched' then matches.artist_mbid end)::text as artist_mbid,
                   remote.canonical_name,
                   json_agg(json_build_object(
                     'id', albums.id, 'title', albums.title, 'edition', albums.metadata ->> 'edition',
                     'year', albums.release_year, 'tracks', album_tracks.tracks,
                     'duplicate_of', nullif(albums.metadata -> 'stray_duplicate_of', 'null'::jsonb),
                     'stored_state', """ + stored_state_sql("decision") + """,
                     'stored_release', coalesce(decision.state = 'release' and decision.decision_source = 'automatic', false),
                     'stored_group', coalesce(decision.state = 'release_group' and decision.decision_source = 'automatic', false),
                     'folder_artist', folder_album.artist_name, 'discogs_release', discogs_found.release,
                     'bonus_joins', bonus_joins.records,
                     'filename_evidence', case when evidence.id is not null then json_build_object(
                       'state', evidence.state, 'parsed_album', evidence.parsed_album,
                       'parsed_year', evidence.parsed_year, 'tracks', evidence.tracks) end)
                     order by albums.title, albums.id) as albums
            from active_library
            join ops.metadata_enrichment_jobs jobs
              on jobs.library_id = active_library.library_id and jobs.id = %(job_id)s
             and jobs.job_kind = %(job_kind)s and jobs.state = 'leased' and jobs.lease_owner = %(worker_id)s
            join library.local_albums albums on albums.library_id = jobs.library_id and """ + _job_albums_sql("jobs") + """
            left join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id
            left join library.local_album_artist_identities identities
              on identities.library_id = albums.library_id and identities.album_key = albums.album_key
            left join library.local_album_musicbrainz_releases decision
              on decision.library_id = albums.library_id and decision.album_key = albums.album_key
            left join library.local_album_filename_evidence evidence
              on evidence.library_id = albums.library_id and evidence.subject_kind = 'album'
             and evidence.album_key = albums.album_key
            left join library.local_artist_musicbrainz_matches matches
              on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
            join lateral (
              select json_agg(json_build_object(
                       'id', tracks.id, 'title', tracks.title, 'duration_seconds', tracks.duration_seconds,
                       'disc_number', nullif(tracks.disc_number, 0), 'track_number', tracks.track_number,
                       'artist', track_artists.name, 'folder', track_files.folder,
                       'image', coalesce(track_files.image, false), 'cue_disc', played.disc_number)
                       order by nullif(tracks.disc_number, 0) nulls last, tracks.track_number, tracks.title) as tracks
              from library.local_tracks tracks
              left join library.local_artists track_artists
                on track_artists.library_id = tracks.library_id and track_artists.id = tracks.artist_id
              -- The song's folder under its library root (LOCAL EXTRAS groups by it); never a full path.
              -- A whole-disc image: a CUE sheet's source or a ".iso" rip.
              left join lateral (
                select coalesce(nullif(regexp_replace(substr(replace(files.private_path, chr(92), '/'),
                                                    char_length(rtrim(replace(roots.root_path, chr(92), '/'), '/')) + 2),
                                             '/?[^/]*$', ''), ''), '.') as folder,
                       files.private_path ~* '[.]iso([.][[:alnum:]]+)?$' or exists (
                         select 1 from library.cue_media_sources sources
                         where sources.library_id = tracks.library_id and sources.private_path = files.private_path) as image
                from library.local_track_files files
                join library.library_roots roots on roots.id = files.library_root_id
                where files.track_id = tracks.id and files.scan_cache_stale is false
                order by files.id
                limit 1
              ) track_files on true
              -- A CUE sheet's song carries no disc number of its own: its image file's (matchable_tracks).
              left join lateral (
                select min(nullif(images.disc_number, 0)) as disc_number
                from library.cue_track_segments segments
                join library.cue_media_sources media on media.id = segments.media_source_id
                join library.local_track_files image_files on image_files.private_path = media.private_path
                join library.local_tracks images
                  on images.id = image_files.track_id and images.library_id = tracks.library_id
                 and images.album_id = tracks.album_id
                where segments.track_id = tracks.id and tracks.evidence_source = 'cue_program'
              ) played on true
              where tracks.library_id = albums.library_id and tracks.album_id = albums.id
                and """ + COMPARED_TRACK_SQL + """
              having count(*) > 0
            ) album_tracks on true
            -- G-ROW-20: in a folder Problematic Files flags (the loose-group index, 0294), the one other
            -- album titled as this album's artist names the artist this album's files may belong to.
            left join lateral (
              select min(sibling_artists.name) as artist_name
              from library.local_tracks own_tracks
              join library.local_track_files own_files
                on own_files.track_id = own_tracks.id and own_files.scan_cache_stale is false
               and nullif(own_files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '') is not null
              join library.local_track_files sibling_files
                on sibling_files.library_root_id = own_files.library_root_id
               and sibling_files.scan_physical_parent = own_files.scan_physical_parent
               and sibling_files.scan_cache_stale is false
               and nullif(sibling_files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '') is not null
              join library.local_tracks sibling_tracks
                on sibling_tracks.id = sibling_files.track_id and sibling_tracks.album_id <> albums.id
              join library.local_albums siblings
                on siblings.id = sibling_tracks.album_id and siblings.library_id = albums.library_id
               and lower(btrim(siblings.title)) = lower(btrim(coalesce(artists.name, albums.metadata->>'album_artist')))
              join library.local_artists sibling_artists on sibling_artists.id = siblings.artist_id
              where own_tracks.library_id = albums.library_id and own_tracks.album_id = albums.id
              having count(distinct siblings.id) = 1
            ) folder_album on true
            -- The release Discogs found for the album (the per-album lookup's, else the artist fallback's) and,
            -- asked within 30 days of the job's claim, the MusicBrainz release it is (0446): one more candidate for
            -- the matcher.
            left join library.local_album_discogs_lookups lookups
              on lookups.library_id = albums.library_id and lookups.album_key = albums.album_key and lookups.state = 'found'
            left join library.local_album_discogs_releases kept
              on kept.library_id = albums.library_id and kept.album_key = albums.album_key
            left join lateral (
              select json_build_object(
                       'id', found.id, 'title', found.title, 'tracks', found.tracks,
                       'artists', (select coalesce(json_agg(artist ->> 'name'), '[]'::json)
                                   from jsonb_array_elements(case when jsonb_typeof(found.artists) = 'array'
                                                                  then found.artists else '[]'::jsonb end) artist
                                   where coalesce(artist ->> 'name', '') <> ''),
                       'link', case when links.checked_at > jobs.updated_at - interval '30 days' then json_build_object(
                         'state', links.state, 'release_mbid', links.release_mbid, 'how', links.how) end) as release
              from integration.discogs_releases found
              left join integration.discogs_release_musicbrainz_releases links on links.discogs_release_id = found.id
              where found.id = coalesce(lookups.discogs_release_id, kept.discogs_release_id)
            ) discogs_found on true
            -- The bonus-only joins that made this album the main one (0476): their songs take no part in choosing
            -- its edition, and those it lacks are bonus songs of the record's edition (album_bonus_joins).
            left join lateral (
              select json_agg(json_build_object(
                       'release_mbid', joins.release_mbid, 'track_ids', joins.bonus_track_ids,
                       'edition', case when editions.mbid is not null then json_build_object(
                         'id', editions.mbid, 'release_group_id', editions.release_group_mbid,
                         'media', editions.media) end)
                       order by joins.bonus_album_key) as records
              from library.album_bonus_joins joins
              left join integration.musicbrainz_releases editions on editions.mbid = joins.release_mbid
              where joins.library_id = albums.library_id and joins.main_album_key = albums.album_key
                and joins.state = 'joined'
            ) bonus_joins on true
            left join integration.musicbrainz_artists remote
              on remote.mbid = coalesce(identities.artist_mbid,
                                        case when matches.state = 'matched' then matches.artist_mbid end)
            where jobs.target_kind = 'album' or """ + _COMPARED_ALBUM_SQL + """
            group by artists.id, 2, 3, remote.canonical_name
            order by 3;
        """
        with self._connect(self._database_url) as connection:
            job = _row_mapping(connection.execute(
                "select library_id, local_artist_id, local_album_id from ops.metadata_enrichment_jobs"
                " where id = %(job_id)s"
                " and job_kind = %(job_kind)s and state = 'leased' and lease_owner = %(worker_id)s", params).fetchone())
            if job.get("local_artist_id") is not None:
                refresh_artist_filename_evidence(connection, job["library_id"], job["local_artist_id"])
            elif job.get("local_album_id") is not None:
                refresh_filename_evidence(connection, job["library_id"], [job["local_album_id"]])
            rows = [_row_mapping(row) for row in connection.execute(sql, params).fetchall()]
            for row in rows:
                row["albums"] = [overlay_filename_evidence(album, album.pop("filename_evidence", None))
                                 for album in row.get("albums") or []]
            mark_copies(connection, params["job_id"], [album for row in rows for album in row["albums"]], self._config)
        return rows

    def store_certain_album_artists(self, *, job_id: int, worker_id: str, observed_at: datetime) -> None:
        """The artists the leased job's albums take from the certain releases stored for them. Nothing is asked."""
        params = {"job_id": _positive_id(job_id), "worker_id": _bounded_text(worker_id, 128, required=True)}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                album_ids = [int(_row_mapping(row)["id"])
                             for row in connection.execute(_LEASED_JOB_ALBUMS, params).fetchall()]
                if album_ids:
                    _store_certain_album_artists(connection, album_ids, _aware_utc(observed_at))

    def record(self, *, job_id: int, worker_id: str, outcomes: list[dict[str, object]], observed_at: datetime) -> int:
        """Store the release groups and releases seen with the series each is part of, then
        each compared album's decision. A library owner's manual choice is kept; albums no longer
        present simply have no row."""
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                stored, albums = self._store_outcomes(
                    connection, job_id=job_id, worker_id=worker_id, outcomes=outcomes, observed=_aware_utc(observed_at))
        # The decided albums' data corrections (S4), stored for Problematic Files.
        from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

        try:
            MusicBrainzCorrectionsPostgresRepository(
                {"ALBUM_HAVEN_APP_DATABASE_URL": self._database_url}, connect=self._connect,
            ).refresh(album_ids=[album["local_album_id"] for album in albums if album.get("local_album_id")],
                      observed_at=_aware_utc(observed_at))
        except Exception as exc:
            # The type only: a database message can quote tags.
            logging.getLogger(__name__).warning(
                "MusicBrainz data corrections could not be refreshed: %s.", type(exc).__name__)
        return stored

    def refusal(self, *, job_id: int, worker_id: str, outcomes: list[dict[str, object]],
                observed_at: datetime) -> Exception | None:
        """Why the database would refuse to ``record`` these outcomes, None where it takes them. Nothing is stored."""
        from music_app.services.musicbrainz_refused_data import REFUSED

        try:
            with self._connect(self._database_url) as connection:
                with connection.transaction(force_rollback=True):
                    self._store_outcomes(connection, job_id=job_id, worker_id=worker_id, outcomes=outcomes,
                                         observed=_aware_utc(observed_at))
        except REFUSED as error:
            return error
        return None

    def _store_outcomes(self, connection, *, job_id: int, worker_id: str, outcomes: list[dict[str, object]],
                        observed: datetime) -> tuple[int, list[dict[str, object]]]:
        """``record`` in the caller's transaction: how many albums it decided, and the albums it looked at."""
        groups, releases, albums, editions, originals = {}, {}, [], {}, {}
        for outcome in outcomes:
            groups.update(outcome.get("release_groups") or {})
            editions.update(outcome.get("group_editions") or {})
            originals.update(outcome.get("group_originals") or {})
            releases.update(outcome.get("releases") or {})
            for album in outcome.get("albums") or []:
                albums.append({**album, "artist_mbid": outcome.get("artist_mbid")})
        for group in groups.values():
            connection.execute(_UPSERT_GROUP, _group_params(group, observed))
        for release in releases.values():
            connection.execute(_UPSERT_RELEASE, _release_params(release, groups, observed))
        _replace_series(connection, groups.values(), releases.values(), observed)
        _store_group_editions(connection, editions, observed)
        _store_group_originals(connection, originals, observed)
        # An album the user unlinked is never matched automatically: what the look up found is
        # its suggestion, and it keeps no decision, song sets or proposals of that release.
        albums = _store_suggestions(connection, albums, observed)
        recorded = new_recordings(connection, (album.get("release_group_mbid") for album in albums))
        row = connection.execute(_REPLACE_ALBUMS, {
            "job_id": _positive_id(job_id), "worker_id": _bounded_text(worker_id, 128, required=True),
            "job_kind": JOB_KIND, "observed_at": observed, "matcher_version": RELEASE_MATCHER_VERSION,
            "rows": json.dumps([_album_row(album, groups, releases, observed, recorded) for album in albums]),
        }).fetchone()
        album_ids = [album["local_album_id"] for album in albums if album.get("local_album_id")]
        links = [{"discogs_release_id": int(discogs_release_id), **answer} for outcome in outcomes
                 for discogs_release_id, answer in (outcome.get("discogs_links") or {}).items()]
        if links:
            connection.execute(_UPSERT_DISCOGS_LINKS, {"links": json.dumps(links), "observed_at": observed})
        kept = {str(key): mark for outcome in outcomes for key, mark in (outcome.get("kept") or {}).items()}
        if kept:
            connection.execute(_KEEP_RELEASES, {
                "job_id": _positive_id(job_id), "worker_id": _bounded_text(worker_id, 128, required=True),
                "job_kind": JOB_KIND, "observed_at": observed, "matcher_version": RELEASE_MATCHER_VERSION,
                "kept": json.dumps(kept)})
        for outcome in outcomes:
            if "artist_rename" in outcome:
                _store_artist_rename(connection, job_id, outcome["artist_rename"], observed)
        boxes = sorted({album["release_mbid"] for album in albums
                        if "box_set_discs" in (album.get("signals") or ()) and album.get("release_mbid")})
        if boxes:
            connection.execute(_MARK_BOXSET_PARTS, {"job_id": _positive_id(job_id), "boxes": boxes})
        if album_ids:
            connection.execute(_FILE_SPLIT_ALBUMS_BY_RELEASE, {
                "album_ids": album_ids, "observed_at": observed, "matcher_version": RELEASE_MATCHER_VERSION})
            _store_certain_album_artists(connection, album_ids, observed)
            # An album decided as one file holding its whole release: its file is measured in the
            # background to find the gaps between its songs (one_file_levels_jobs).
            from music_app.services.one_file_levels_jobs import queue_one_file_levels

            queue_one_file_levels(connection, album_ids=album_ids, now=observed)
        _store_leftovers(connection, albums, observed)
        _store_bonus_joins(connection, outcomes, album_ids, observed)
        _store_manual_years(connection, album_ids)
        if album_ids:
            connection.execute(_REPLACE_YEAR_PROPOSALS, {"album_ids": album_ids, "observed_at": observed})
            _replace_track_order_proposals(connection, album_ids, observed)
        return int(_row_mapping(row).get("stored") or 0), albums

    @property
    def database_url(self) -> str:
        """The library database this repository reads: the key a pass reports its progress under."""
        return self._database_url

    def track_recordings_batch(self, *, limit: int = TRACK_RECORDINGS_BATCH) -> dict[str, object]:
        """The next certainly matched albums waiting for their track recordings (0762), each with its release,
        pairing and local tracks, and how many the first pass still has to do (0 once it ended)."""
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                albums = [_row_mapping(row) for row in connection.execute(
                    _active_library_cte() + TRACK_RECORDINGS_DUE, {"limit": max(1, min(int(limit), 100))}).fetchall()]
                connection.execute(_active_library_cte() + (START_BACKFILL if albums else END_BACKFILL))
                progress = _row_mapping(connection.execute(_active_library_cte() + READ_BACKFILL).fetchone()) \
                    if albums else {}
        for album in albums:
            for key in ("track_pairing", "tracks"):
                if isinstance(album.get(key), str):
                    album[key] = json.loads(album[key])
        waiting = 0 if not progress or progress["completed"] else max(0, progress["total"] - progress["done"])
        return {"albums": albums, "waiting": waiting, "total": progress["total"] if waiting else 0}

    def cover_credit_backfill(self) -> dict[str, object] | None:
        """The first pass's ``done``, ``total`` and ``completed`` (one keyed row); None before it starts."""
        with self._connect(self._database_url) as connection:
            row = connection.execute(_active_library_cte() + READ_BACKFILL).fetchone()
        return _row_mapping(row) or None

    def store_track_recordings(self, *, albums: list[dict[str, object]], releases: list[dict[str, object]],
                               observed_at: datetime) -> None:
        """Each album's track recordings, kept only while its decision still names the release they were paired
        with, and the works its releases' recordings cover."""
        observed = _aware_utc(observed_at)
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                store_recording_works(connection, releases, observed)
                if albums:
                    connection.execute(STORE_TRACK_RECORDINGS, {"rows": json.dumps(albums)})
                    connection.execute(ADVANCE_BACKFILL, {"rows": json.dumps(albums), "observed_at": observed})

    def claim_work_originals(self, *, now: datetime, limit: int = WORK_ORIGINALS_BATCH) -> list[str]:
        """Covered works whose original band is due, claimed for a day (0762)."""
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                rows = connection.execute(CLAIM_WORK_ORIGINALS, {"now": _aware_utc(now),
                                                                 "limit": max(1, min(int(limit), 100))}).fetchall()
        return [str(_row_mapping(row)["work_mbid"]) for row in rows]

    def store_work_originals(self, *, works: list[dict[str, object]], observed_at: datetime) -> None:
        """The looked-up works' original bands (found or undetermined), in one statement."""
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(STORE_WORK_ORIGINALS, {"rows": json.dumps(works),
                                                          "observed_at": _aware_utc(observed_at)})

    def reread_undetermined_works(self, *, now: datetime, limit: int = REREAD_BATCH) -> dict[str, object] | None:
        """The next undetermined works of the one-time pass made to wait again (0996), with the pass's ``done``,
        ``total`` and ``completed``; None when no pass runs."""
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                row = connection.execute(REREAD_UNDETERMINED_WORKS, {
                    "now": _aware_utc(now), "limit": max(1, min(int(limit), 1000))}).fetchone()
        return _row_mapping(row) or None

    def claim_work_recording_browse(self, *, now: datetime) -> dict[str, object] | None:
        """The next work with too many recordings to be read further (0998), with the ``progress`` stored for
        it; None when none is due or the marker row of the undetermined works' pass does not exist."""
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                row = connection.execute(CLAIM_WORK_RECORDING_BROWSE, {"now": _aware_utc(now)}).fetchone()
        return _row_mapping(row) or None

    def store_work_recording_browse(self, *, work_mbid: str, progress: dict[str, object], rests: bool,
                                    observed_at: datetime) -> None:
        """How far a work's further read has come; ``rests``: the mirror cut it short, so its claim stays."""
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(STORE_WORK_RECORDING_BROWSE, {
                    "work_mbid": work_mbid, "progress": json.dumps(progress), "rests": bool(rests),
                    "observed_at": _aware_utc(observed_at)})

    def end_work_recording_browse(self, *, work: dict[str, object], observed_at: datetime) -> None:
        """A further read's end: the work's band, or the reason none is named, and no progress kept."""
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(END_WORK_RECORDING_BROWSE, {**work, "observed_at": _aware_utc(observed_at)})

    def claim_section_retry(self, *, now: datetime) -> dict[str, object] | None:
        """The " / " album whose Discogs check is most overdue, held for 15 minutes so another
        lane skips it. None when nothing is due."""
        sql = _active_library_cte() + """
            , due as (
              select decision.library_id, decision.album_key
              from active_library
              join library.local_album_musicbrainz_releases decision on decision.library_id = active_library.library_id
              where decision.discogs_section_retry_at <= %(now)s and decision.state = 'release'
                and decision.decision_source = 'automatic'
              order by decision.discogs_section_retry_at
              limit 1
              for update of decision skip locked
            ), held as (
              update library.local_album_musicbrainz_releases decision
              set discogs_section_retry_at = %(now)s + interval '15 minutes'
              from due where decision.library_id = due.library_id and decision.album_key = due.album_key
              returning decision.library_id, decision.album_key, decision.release_mbid,
                        decision.discogs_section_first_failed_at
            )
            select held.library_id, held.album_key, held.release_mbid::text as release_mbid,
                   held.discogs_section_first_failed_at as first_failed_at, albums.id as local_album_id,
                   albums.title, artists.name as local_name, releases.barcode, album_tracks.tracks
            from held
            join library.local_albums albums
              on albums.library_id = held.library_id and albums.album_key = held.album_key
            join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id
            join integration.musicbrainz_releases releases on releases.mbid = held.release_mbid
            join lateral (
              select json_agg(json_build_object(
                       'title', tracks.title, 'duration_seconds', tracks.duration_seconds,
                       'disc_number', nullif(tracks.disc_number, 0), 'track_number', tracks.track_number)
                       order by nullif(tracks.disc_number, 0) nulls last, tracks.track_number, tracks.title) as tracks
              from library.local_tracks tracks
              where tracks.library_id = albums.library_id and tracks.album_id = albums.id
            ) album_tracks on true;
        """
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                row = connection.execute(sql, {"now": _aware_utc(now)}).fetchone()
        return _row_mapping(row) if row else None

    def store_section_retry(self, *, row: dict[str, object], track_sections: list[dict[str, object]] | None,
                            retry_at: datetime | None, observed_at: datetime) -> None:
        """A definitive answer (``track_sections``, possibly empty) ends the retries; None counts
        one more unavailable answer and schedules ``retry_at`` (None once a week has passed)."""
        failed = track_sections is None
        with self._connect(self._database_url) as connection:
            connection.execute(
                """
                update library.local_album_musicbrainz_releases
                set track_sections = case when %(failed)s then track_sections else %(sections)s::jsonb end,
                    discogs_section_attempts = case when %(failed)s then discogs_section_attempts + 1 else 0 end,
                    discogs_section_first_failed_at = case when %(failed)s then discogs_section_first_failed_at end,
                    discogs_section_retry_at = %(retry_at)s, updated_at = %(observed_at)s
                where library_id = %(library_id)s and album_key = %(album_key)s
                  and release_mbid = %(release_mbid)s::uuid and discogs_section_attempts > 0
                """,
                {"failed": failed, "sections": json.dumps(track_sections or []),
                 "observed_at": _aware_utc(observed_at), "retry_at": _aware_utc(retry_at) if retry_at else None,
                 "library_id": row["library_id"], "album_key": row["album_key"], "release_mbid": row["release_mbid"]})

    def claim_transliteration(self, *, now: datetime) -> dict[str, object] | None:
        """One certain release whose Latin tracklist (S7) is due, with its local albums' track
        titles and those of its album titles beyond Latin and Cyrillic (0256 reads the release's
        language for them), the corrected ones too: never asked, asked more than 30 days ago or before its language
        was stored (0255), and not failed in the last day.
        Only releases with a track or album title beyond Latin and Cyrillic letters are
        considered (the caller decides exactly). The row is written now, its ``failed_at``
        holding it for a day, so another lane skips it and a crash or failure rests it."""
        sql = _active_library_cte() + r"""
            , due as (
              select decision.release_mbid
              from active_library
              join library.local_album_musicbrainz_releases decision
                on decision.library_id = active_library.library_id and decision.state = 'release'
              join library.local_albums albums
                on albums.library_id = decision.library_id and albums.album_key = decision.album_key
              left join integration.musicbrainz_release_transliterations transliteration
                on transliteration.release_mbid = decision.release_mbid
              where (transliteration.checked_at is null or transliteration.language is null
                     or transliteration.checked_at < %(now)s - interval '""" + _STALE_AFTER + r"""')
                and (transliteration.failed_at is null or transliteration.failed_at < %(now)s - interval '1 day')
                and (albums.title ~ '[^\x01-\u024F\u0400-\u052F\u1E00-\u1EFF\u2000-\u206F]'
                     or albums.corrected_title ~ '[^\x01-\u024F\u0400-\u052F\u1E00-\u1EFF\u2000-\u206F]'
                     or exists (select 1 from library.local_tracks tracks
                                where tracks.library_id = albums.library_id and tracks.album_id = albums.id
                                  and tracks.title ~ '[^\x01-\u024F\u0400-\u052F\u1E00-\u1EFF\u2000-\u206F]')
                     -- Asked apart, so that each reads its own partial index (0255, 0775).
                     or exists (select 1 from library.local_tracks tracks
                                where tracks.library_id = albums.library_id and tracks.album_id = albums.id
                                  and tracks.corrected_title ~ '[^\x01-\u024F\u0400-\u052F\u1E00-\u1EFF\u2000-\u206F]'))
              order by transliteration.checked_at nulls first, decision.release_mbid
              limit 1
            ), held as (
              insert into integration.musicbrainz_release_transliterations (
                release_mbid, failed_at, created_at, updated_at)
              select release_mbid, %(now)s, %(now)s, %(now)s from due
              on conflict (release_mbid) do update set failed_at = excluded.failed_at, updated_at = excluded.updated_at
              where (integration.musicbrainz_release_transliterations.checked_at is null
                     or integration.musicbrainz_release_transliterations.language is null
                     or integration.musicbrainz_release_transliterations.checked_at
                        < %(now)s - interval '""" + _STALE_AFTER + r"""')
                and (integration.musicbrainz_release_transliterations.failed_at is null
                     or integration.musicbrainz_release_transliterations.failed_at < %(now)s - interval '1 day')
              returning release_mbid
            )
            select held.release_mbid::text as release_mbid,
                   coalesce((select json_agg(named.title order by tracks.id)
                             from active_library
                             join library.local_album_musicbrainz_releases decision
                               on decision.library_id = active_library.library_id
                              and decision.release_mbid = held.release_mbid and decision.state = 'release'
                             join library.local_albums albums
                               on albums.library_id = decision.library_id and albums.album_key = decision.album_key
                             join library.local_tracks tracks
                               on tracks.library_id = albums.library_id and tracks.album_id = albums.id
                             cross join lateral (values (tracks.title), (tracks.corrected_title)) named(title)
                             where named.title is not null),
                            '[]'::json) as titles,
                   coalesce((select json_agg(named.title order by albums.id)
                             from active_library
                             join library.local_album_musicbrainz_releases decision
                               on decision.library_id = active_library.library_id
                              and decision.release_mbid = held.release_mbid and decision.state = 'release'
                             join library.local_albums albums
                               on albums.library_id = decision.library_id and albums.album_key = decision.album_key
                             cross join lateral (values (albums.title), (albums.corrected_title)) named(title)
                             where named.title ~ '[^\x01-\u024F\u0400-\u052F\u1E00-\u1EFF\u2000-\u206F]'),
                            '[]'::json) as album_titles
            from held;
        """
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                row = connection.execute(sql, {"now": _aware_utc(now)}).fetchone()
        if not row:
            return None
        row = _row_mapping(row)
        titles, album_titles = (json.loads(row[key]) if isinstance(row.get(key), str) else row.get(key) or []
                                for key in ("titles", "album_titles"))
        due = {"release_mbid": row["release_mbid"], "titles": titles}
        return {**due, "album_titles": album_titles} if album_titles else due

    def store_transliteration(self, *, release_mbid: str, transliteration_mbid: str | None,
                              media: list[dict[str, object]], language: str, observed_at: datetime) -> None:
        """MusicBrainz's answer for a claimed release: its Latin pseudo-release and tracklist,
        or none, and its language ("" for none). A failure stores nothing, so the claim rests
        the release a day."""
        with self._connect(self._database_url) as connection:
            connection.execute(
                "update integration.musicbrainz_release_transliterations"
                " set transliteration_mbid = %(transliteration_mbid)s::uuid, media = %(media)s::jsonb,"
                "     language = %(language)s,"
                "     checked_at = %(observed_at)s, failed_at = null, updated_at = %(observed_at)s"
                " where release_mbid = %(release_mbid)s::uuid",
                {"release_mbid": release_mbid, "transliteration_mbid": transliteration_mbid, "language": language,
                 "media": json.dumps(media if transliteration_mbid else [], ensure_ascii=False),
                 "observed_at": _aware_utc(observed_at)})

    def refresh_latin_titles(self, *, limit: int = 25) -> int:
        """The active library's due Latin track titles (0255) and album titles (0256) with their
        search keys; how many albums changed. Search finds tracks and albums by them, so those
        albums' cached searches (and gallery cards) are dropped."""
        from music_app.services.musicbrainz_corrections_postgres import notify_searchable_values_changed
        from music_app.services.track_transliteration import refresh_album_latin_titles, refresh_latin_titles

        album_keys: set[str] = set()
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                library_ids = [int(_row_mapping(row)["library_id"]) for row in connection.execute(
                    _active_library_cte() + " select library_id from active_library").fetchall()]
                if library_ids:
                    album_keys.update(refresh_latin_titles(connection, library_ids=library_ids, limit=limit))
                    album_keys.update(refresh_album_latin_titles(connection, library_ids=library_ids, limit=limit))
        notify_searchable_values_changed(self._database_url, album_keys)
        return len(album_keys)

    def repair_original_years(self, *, limit: int = 500, observed_at: datetime) -> dict[str, object] | None:
        """One keyed batch of the one-time original-year repair (0289): the library's automatic
        album decisions (never one the library owner kept an edit against) recomputed under the current
        year rule from the stored release groups and releases, with their original-year proposals, whose change marks the album for the
        corrections refresh; the artists of decisions the matcher would now make differently
        (``_decided_differently_now``), or the album itself where it has no local artist, are queued once for the
        paced matcher. The batch and its
        cursor commit together. Its progress, or None
        once the completion marker is set."""
        observed = _aware_utc(observed_at)
        params = {"limit": max(1, min(int(limit), 1000)), "observed_at": observed}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_START_YEAR_REPAIR, params)
                state = _row_mapping(connection.execute(_CLAIM_YEAR_REPAIR, params).fetchone())
                if not state or state.get("completed_at") is not None:
                    return None
                rows = [_row_mapping(row) for row in connection.execute(
                    _YEAR_REPAIR_BATCH, {**params, "library_id": state["library_id"],
                                         "after": state.get("after_album_key")}).fetchall()]
                changed = []
                recorded = new_recordings(connection, (row["release_group_mbid"] for row in rows))
                for row in rows:
                    if row.get("kept"):
                        continue
                    years = album_years(
                        {"first_release_date": row.get("first_release_date"), "title": row.get("group_title"),
                         "secondary_types": row.get("secondary_types") or []} if row.get("first_release_date") else None,
                        {"date": row.get("release_date"), "title": row.get("release_title"),
                         "disambiguation": row.get("release_disambiguation"),
                         **recorded.get(str(row["release_mbid"]), {})} if row.get("release_title") else None,
                        album_title=row.get("album_title"))
                    if years != (row.get("original_year"), row.get("edition_year"), row.get("edition_kind")):
                        changed.append({"library_id": row["library_id"], "album_key": row["album_key"],
                                        "album_id": row["album_id"], "original_year": years[0],
                                        "edition_year": years[1], "edition_kind": years[2]})
                requeued = [row for row in rows if not row.get("kept") and _decided_differently_now(row)]
                if requeued:
                    # Here, not above: that module reads this one's queue statement.
                    from music_app.services.album_regroup_backfill import queue_matching

                    queue_matching(connection, state["library_id"], [
                        {"id": row["album_id"], "artist_id": row["local_artist_id"]} for row in requeued],
                        observed, reason="musicbrainz_original_year_repair")
                if changed:
                    connection.execute(_STORE_REPAIRED_YEARS, {"rows": json.dumps(changed)})
                    connection.execute(_REPLACE_YEAR_PROPOSALS, {
                        "album_ids": [row["album_id"] for row in changed], "observed_at": observed})
                progress = _row_mapping(connection.execute(_ADVANCE_YEAR_REPAIR, {
                    "library_id": state["library_id"], "checked": len(rows), "repaired": len(changed),
                    "requeued": len(requeued),
                    "after": rows[-1]["album_key"] if rows else state.get("after_album_key"),
                    "completed": len(rows) < params["limit"], "observed_at": observed}).fetchone())
        return {"checked": int(progress["checked_decisions"]), "total": int(progress["total_decisions"]),
                "repaired": int(progress["repaired_decisions"]), "requeued": int(progress["requeued_decisions"]),
                "completed": progress["completed_at"] is not None}

    def backfill_track_order_proposals(self, *, limit: int = 500, observed_at: datetime) -> dict[str, object] | None:
        """One keyed batch of the one-time track-order backfill (0396): the library's album
        decisions, whatever their source, get the track-order proposals the matcher now writes
        when it decides (``_replace_track_order_proposals``); a new proposal marks its album for
        the corrections refresh. No MusicBrainz request. The batch and its cursor commit
        together. Its progress, or None once the completion marker is set."""
        observed = _aware_utc(observed_at)
        params = {"limit": max(1, min(int(limit), 1000)), "observed_at": observed}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_START_TRACK_ORDER_BACKFILL, params)
                state = _row_mapping(connection.execute(_CLAIM_TRACK_ORDER_BACKFILL, params).fetchone())
                if not state or state.get("completed_at") is not None:
                    return None
                rows = [_row_mapping(row) for row in connection.execute(
                    _TRACK_ORDER_BACKFILL_BATCH, {**params, "library_id": state["library_id"],
                                                  "after": state.get("after_album_key")}).fetchall()]
                album_ids = [row["album_id"] for row in rows]
                proposed = 0
                if album_ids:
                    _replace_track_order_proposals(connection, album_ids, observed)
                    proposed = _row_mapping(connection.execute(
                        _PROPOSED_ORDER_ALBUMS, {"album_ids": album_ids}).fetchone())["albums"]
                progress = _row_mapping(connection.execute(_ADVANCE_TRACK_ORDER_BACKFILL, {
                    "library_id": state["library_id"], "checked": len(rows), "proposed": proposed,
                    "after": rows[-1]["album_key"] if rows else state.get("after_album_key"),
                    "completed": len(rows) < params["limit"], "observed_at": observed}).fetchone())
        return {"checked": int(progress["checked_decisions"]), "total": int(progress["total_decisions"]),
                "proposed": int(progress["proposed_albums"]), "completed": progress["completed_at"] is not None}

    def release_group_editions_batch(self, *, limit: int, observed_at: datetime) -> dict[str, object] | None:
        """The next keyed batch of the one-time release-group editions pass (0408): decided groups
        with no stored editions after the cursor, each with its automatic whole-release decisions'
        albums (tracks, tag year, release, artist names) for the release choice. Starts the
        pass's row once; None once its completion marker is set."""
        params = {"limit": max(1, min(int(limit), 100)), "observed_at": _aware_utc(observed_at)}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_START_GROUP_EDITIONS_BACKFILL, params)
                state = _row_mapping(connection.execute(_CLAIM_GROUP_EDITIONS_BACKFILL).fetchone())
                if not state or state.get("completed_at") is not None:
                    return None
                groups = [str(_row_mapping(row)["release_group_mbid"]) for row in connection.execute(
                    _GROUP_EDITIONS_BATCH, {**params, "library_id": state["library_id"],
                                            "after": state.get("after_release_group_mbid")}).fetchall()]
                albums = [_row_mapping(row) for row in connection.execute(
                    _GROUP_EDITIONS_ALBUMS, {"library_id": state["library_id"], "groups": groups}).fetchall()]
        return {"library_id": state["library_id"], "groups": [
            {"release_group_mbid": group, "albums": [album for album in albums if album["release_group_mbid"] == group]}
            for group in groups]}

    def finish_release_group_editions_batch(self, *, library_id: int, editions: dict[str, list[dict[str, object]]],
                                            requeue_artist_ids: list[int], checked: int, after: str | None,
                                            completed: bool, observed_at: datetime) -> dict[str, object]:
        """Store the batch's groups, queue an album-release job (reason release_choice, never over
        an active one) for each artist whose release the choice would now change, and move the
        cursor, in one transaction. The pass's progress."""
        observed = _aware_utc(observed_at)
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                _store_group_editions(connection, editions, observed)
                requeued = len(connection.execute(_REQUEUE_RELEASE_CHOICE, {
                    "library_id": library_id, "artist_ids": list(requeue_artist_ids)}).fetchall())
                progress = _row_mapping(connection.execute(_ADVANCE_GROUP_EDITIONS_BACKFILL, {
                    "library_id": library_id, "checked": checked, "requeued": requeued, "after": after,
                    "completed": completed, "observed_at": observed}).fetchone())
        return {"checked": int(progress["checked_groups"]), "total": int(progress["total_groups"]),
                "requeued": int(progress["requeued_artists"]), "completed": progress["completed_at"] is not None}

    def release_group_tags_batch(self, *, limit: int, observed_at: datetime) -> dict[str, object] | None:
        """The next keyed batch of the one-time release-group tags pass (0411): decided groups
        stored without tags after the cursor. Starts the pass's row once; None once its
        completion marker is set."""
        params = {"limit": max(1, min(int(limit), 100)), "observed_at": _aware_utc(observed_at)}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_START_GROUP_TAGS_BACKFILL, params)
                state = _row_mapping(connection.execute(_CLAIM_GROUP_TAGS_BACKFILL).fetchone())
                if not state or state.get("completed_at") is not None:
                    return None
                groups = [str(_row_mapping(row)["release_group_mbid"]) for row in connection.execute(
                    _GROUP_TAGS_BATCH, {**params, "library_id": state["library_id"],
                                        "after": state.get("after_release_group_mbid")}).fetchall()]
        return {"library_id": state["library_id"], "groups": groups}

    def finish_release_group_tags_batch(self, *, library_id: int, groups: list[dict[str, object]], checked: int,
                                        after: str | None, completed: bool, observed_at: datetime) -> dict[str, object]:
        """Store the batch's looked-up groups as a resolve stores them (with their series) and move
        the cursor, in one transaction. The pass's progress."""
        observed = _aware_utc(observed_at)
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                for group in groups:
                    connection.execute(_UPSERT_GROUP, _group_params(group, observed))
                _replace_series(connection, groups, [], observed)
                progress = _row_mapping(connection.execute(_ADVANCE_GROUP_TAGS_BACKFILL, {
                    "library_id": library_id, "checked": checked, "after": after,
                    "completed": completed, "observed_at": observed}).fetchone())
        return {"checked": int(progress["checked_groups"]), "total": int(progress["total_groups"]),
                "completed": progress["completed_at"] is not None}

    def backfill_genre_missing_flags(self, *, limit: int, observed_at: datetime) -> dict[str, object] | None:
        """One keyed batch of the one-time pass of 0964: the albums decided to the next release groups after the
        cursor are flagged when their group has no genre. One transaction; its progress, or None once completed."""
        params = {"limit": max(1, min(int(limit), 500)), "observed_at": _aware_utc(observed_at)}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_START_GENRE_MISSING_BACKFILL, params)
                state = _row_mapping(connection.execute(_CLAIM_GENRE_MISSING_BACKFILL).fetchone())
                if not state or state.get("completed_at") is not None:
                    return None
                progress = _row_mapping(connection.execute(_GENRE_MISSING_BATCH, {
                    **params, "library_id": state["library_id"],
                    "after": state.get("after_release_group_mbid")}).fetchone())
        return {"checked": int(progress["checked_groups"]), "total": int(progress["total_groups"]),
                "completed": progress["completed_at"] is not None}

    def stale_release_groups(self, *, limit: int, now: datetime) -> list[dict[str, object]]:
        """The release groups looked up longest ago, more than 30 days, in that order (0938), each with whether an
        album is matched to it."""
        with self._connect(self._database_url) as connection:
            return [_row_mapping(row) for row in connection.execute(
                _STALE_GROUPS, {"limit": max(1, min(int(limit), 100)), "now": _aware_utc(now)}).fetchall()]

    def store_refreshed_groups(self, *, groups: list[dict[str, object]], asked: list[str],
                               observed_at: datetime) -> None:
        """Store the looked-up groups as a resolve stores them (with their series); every group asked for takes the
        new time, one transaction."""
        observed = _aware_utc(observed_at)
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                for group in groups:
                    connection.execute(_UPSERT_GROUP, _group_params(group, observed))
                _replace_series(connection, groups, [], observed)
                connection.execute(
                    "update integration.musicbrainz_release_groups set refreshed_at = %(observed_at)s"
                    " where mbid = any(%(asked)s::uuid[]) and refreshed_at < %(observed_at)s",
                    {"asked": asked, "observed_at": observed})

    def due_editions(self, *, limit: int) -> list[dict[str, object]]:
        """Up to ``limit`` release groups with an album whose edition waits to be placed (0765), each with its stored
        releases (0408) and those albums."""
        with self._connect(self._database_url) as connection:
            groups = [_row_mapping(row) for row in connection.execute(
                _DUE_EDITIONS, {"limit": max(1, min(int(limit), 100))}).fetchall()]
        return [{**group, **{key: _pairing_list(group[key]) for key in ("releases", "albums")}} for group in groups]

    def store_read_editions(self, placements: list[dict[str, object]]) -> int:
        """Store what was read, a placement or that none is known, each only on the release it was read for. How many
        albums still wait."""
        with self._connect(self._database_url) as connection:
            connection.execute(_STORE_READ_EDITIONS, {"rows": json.dumps(placements)})
            return int(_row_mapping(connection.execute(_EDITIONS_LEFT).fetchone())["left"])

    def due_group_originals(self, *, limit: int) -> list[str]:
        """Up to ``limit`` release groups a series lists in several local editions whose original is not stored
        (0957). Only the few hidden editions are read."""
        with self._connect(self._database_url) as connection:
            return [str(_row_mapping(row)["mbid"]) for row in connection.execute(
                _DUE_GROUP_ORIGINALS, {"limit": max(1, min(int(limit), 100))}).fetchall()]

    def store_group_originals(self, originals: dict[str, dict[str, object]], *, observed_at: datetime) -> None:
        with self._connect(self._database_url) as connection:
            _store_group_originals(connection, originals, _aware_utc(observed_at))

    def unsized_series(self, *, limit: int, now: datetime) -> list[str]:
        """Series whose size can still decide their kind, never counted or last counted more
        than 30 days ago, and not failed in the last day; never counted first. A series its
        type or name already makes Featured In, one at the cutoff (a list only grows) and one
        the library owner has classified are never counted."""
        with self._connect(self._database_url) as connection:
            return [str(_row_mapping(row)["mbid"]) for row in connection.execute(
                "select mbid::text from integration.musicbrainz_series"
                " where owner_kind is null and computed_kind = 'series'"
                "   and (size_checked_at is null or size_checked_at < %(now)s - interval '" + _STALE_AFTER + "')"
                "   and (size_failed_at is null or size_failed_at < %(now)s - interval '1 day')"
                " order by size_checked_at nulls first, created_at, mbid limit %(limit)s",
                {"limit": max(1, int(limit)), "now": _aware_utc(now)}).fetchall()]

    def store_series_size(self, *, mbid: str, member_count: int | None, observed_at: datetime) -> None:
        """How many release groups and releases MusicBrainz lists in the series, counted up to
        the cutoff, and when; the computed kind follows. ``None``: the count failed, so the
        series waits a day. A library owner's choice of kind is untouched."""
        with self._connect(self._database_url) as connection:
            if member_count is None:
                connection.execute(
                    "update integration.musicbrainz_series set size_failed_at = %(observed_at)s"
                    " where mbid = %(mbid)s::uuid", {"mbid": mbid, "observed_at": _aware_utc(observed_at)})
                return
            connection.execute(
                "update integration.musicbrainz_series set member_count = %(count)s, size_checked_at = %(observed_at)s,"
                " size_failed_at = null, updated_at = %(observed_at)s where mbid = %(mbid)s::uuid",
                {"mbid": mbid, "count": max(0, int(member_count)), "observed_at": _aware_utc(observed_at)})

    def set_series_owner_kind(self, *, mbid: str, owner_kind: str | None,
                              observed_at: datetime) -> dict[str, object] | None:
        """A series is marked as Series or Featured In from the Series tree
        (5B); ``None`` returns it to the MusicBrainz default. A hidden series is not
        in the tree and stays as it is: ``None`` then, as for an unknown series."""
        if owner_kind not in {"series", "featured_in", None}:
            raise ValueError("Unknown series kind.")
        with self._connect(self._database_url) as connection:
            row = connection.execute(
                "update integration.musicbrainz_series set owner_kind = %(owner_kind)s, updated_at = %(observed_at)s"
                " where mbid = %(mbid)s::uuid and coalesce(owner_kind, computed_kind) <> 'hidden'"
                " returning mbid::text as mbid, coalesce(owner_kind, computed_kind) as kind, owner_kind",
                {"mbid": mbid, "owner_kind": owner_kind, "observed_at": _aware_utc(observed_at)}).fetchone()
        return _row_mapping(row) if row else None


def _date(value: object) -> str | None:
    text = str(value or "").strip()
    return text if _DATE.match(text) else None


def _text(value: object, limit: int) -> str | None:
    text = str(value or "").strip()
    return text[:limit] or None


def _group_params(group: dict[str, object], observed: datetime) -> dict[str, object]:
    return {"mbid": group["id"], "title": _text(group.get("title"), 1024) or "[untitled]",
            "primary_type": _text(group.get("primary_type"), 64),
            "secondary_types": [str(kind)[:64] for kind in group.get("secondary_types") or [] if kind],
            "first_release_date": _date(group.get("first_release_date")),
            "disambiguation": _text(group.get("disambiguation"), 1024),
            "genres": json.dumps([{"name": str(genre["name"])[:128], "count": int(genre.get("count") or 0)}
                                  for genre in group.get("genres") or [] if genre.get("name")][:20]),
            # A lookup without tags (None) keeps the stored ones; never fetched is null.
            "tags": json.dumps([{"name": str(tag["name"])[:128], "count": int(tag.get("count") or 0)}
                                for tag in group["tags"] if tag.get("name")][:40]) if "tags" in group else None,
            "observed_at": observed}


def _release_params(release: dict[str, object], groups: dict[str, object], observed: datetime) -> dict[str, object]:
    group_id = release.get("release_group_id")
    return {"mbid": release["id"], "release_group_mbid": group_id if group_id in groups else None,
            "title": _text(release.get("title"), 1024) or "[untitled]", "release_date": _date(release.get("date")),
            "country": _text(release.get("country"), 8), "barcode": _text(release.get("barcode"), 64),
            "status": _text(release.get("status"), 64), "disambiguation": _text(release.get("disambiguation"), 1024),
            "artist_credit": json.dumps(release.get("artist_credit") or []),
            "media": json.dumps(release.get("media") or []), "observed_at": observed}


def _series_rows(entity: dict[str, object]) -> list[dict[str, object]]:
    return [{"mbid": part["mbid"], "name": str(part.get("name") or "")[:1024] or "[untitled]",
             "type": _text(part.get("type"), 64), "disambiguation": _text(part.get("disambiguation"), 1024),
             "number": _text(part.get("number"), 64), "ordering_key": part.get("ordering_key")}
            for part in entity.get("series") or [] if isinstance(part, dict) and part.get("mbid")]


def _replace_series(connection, groups, releases, observed: datetime) -> None:
    """Each looked-up release group and release gets exactly the series MusicBrainz named
    for it. A lookup made without series relations (no ``series`` key) changes nothing."""
    looked_up = [(table, column, entity) for table, column, entities in (
        ("integration.musicbrainz_release_group_series", "release_group_mbid", groups),
        ("integration.musicbrainz_release_series", "release_mbid", releases)) for entity in entities
        if isinstance(entity.get("series"), list)]
    series = {row["mbid"]: row for _table, _column, entity in looked_up for row in _series_rows(entity)}
    if series:
        connection.execute(_UPSERT_SERIES, {"series": json.dumps(list(series.values())), "observed_at": observed})
    for table, column, entity in looked_up:
        params = {"mbid": entity["id"], "series": json.dumps(_series_rows(entity))}
        connection.execute(f"delete from {table} where {column} = %(mbid)s::uuid", params)
        connection.execute(
            f"insert into {table} ({column}, series_mbid, ordering_number, ordering_key)"
            " select distinct on (rows.mbid) %(mbid)s::uuid, rows.mbid, rows.number, rows.ordering_key"
            " from jsonb_to_recordset(%(series)s::jsonb) as rows(mbid uuid, number text, ordering_key integer)",
            params)


_NEW_RECORDINGS = """
    select edition ->> 'release_mbid' as release_mbid, (edition ->> 'new_recording_year')::integer as year
    from integration.musicbrainz_release_group_editions editions
    cross join lateral jsonb_array_elements(editions.releases) edition
    where editions.release_group_mbid = any(%(groups)s::uuid[]) and edition ? 'new_recording_year'
"""


def new_recordings(connection, group_mbids) -> dict[str, dict[str, int]]:
    """Of these groups' stored editions, each that is a new recording of its album, as ``album_years`` reads it."""
    groups = sorted({str(mbid) for mbid in group_mbids if mbid})
    rows = connection.execute(_NEW_RECORDINGS, {"groups": groups}).fetchall() if groups else []
    return {row["release_mbid"]: {"new_recording_year": row["year"]} for row in map(_row_mapping, rows)}


def _album_row(album: dict[str, object], groups: dict[str, object], releases: dict[str, object],
               observed: datetime, recorded: dict[str, dict[str, int]] | None = None) -> dict[str, object]:
    main = album.get("main_disc") or {}
    unavailable = bool(album.get("discogs_sections_unavailable"))
    original = album.get("original_release_mbid")
    diagnostic = album.get("diagnostic")
    edition = album.get("edition") if album.get("state") == "release" else None
    decided = album.get("state") in {"release", "release_group"}
    tier, evidence = certainty_marker(album.get("state"), album.get("signals"))
    original_year, edition_year, edition_kind = album_years(
        # Its first version or its new recording, undecided (``recordings_tied``): neither year is its own yet.
        groups.get(album.get("release_group_mbid")) if decided and not album.get("recordings_tied") else None,
        {**(releases.get(album.get("release_mbid")) or {}), **(recorded or {}).get(str(album.get("release_mbid")), {})}
        if album.get("state") == "release" else None,
        album_title=album.get("local_title"))
    return {"local_album_id": album.get("local_album_id"), "state": album.get("state"),
            "artist_mbid": album.get("artist_mbid"), "release_group_mbid": album.get("release_group_mbid"),
            "release_mbid": album.get("release_mbid"),
            "original_release_mbid": original if original in releases else None,
            "disc_position": album.get("disc_position"),
            "diagnostic": diagnostic if diagnostic in DIAGNOSTICS else None,
            "main_disc_count": main.get("main_disc_count"), "main_disc_source": main.get("source"),
            "track_artists": album.get("track_artists") or [], "track_sections": album.get("track_sections") or [],
            "disc_names": album.get("disc_names") or [], "artist_names": album.get("artist_names") or [],
            "signals": list(album.get("signals") or []),
            "certainty_tier": tier, "uncertain_evidence": evidence,
            # Discogs did not answer: a fresh retry schedule starts now.
            "discogs_section_first_failed_at": observed.isoformat() if unavailable else None,
            "discogs_section_retry_at": section_retry_at(observed, observed).isoformat() if unavailable else None,
            "match_quality": (edition or {}).get("match_quality"),
            "track_pairing": (edition or {}).get("track_pairing") or [],
            "unpaired_release_positions": (edition or {}).get("unpaired_release_positions") or [],
            "track_order_cause": (edition or {}).get("track_order_cause"),
            "file_runs": (edition or {}).get("file_runs") or [],
            "no_matching_edition": bool((edition or {}).get("no_matching_edition")),
            "track_order_differs": bool((edition or {}).get("track_order_differs")),
            "edition_placement": (edition or {}).get("placement"),
            "edition_own_tracks": (edition or {}).get("own_tracks") or [],
            "original_year": original_year, "edition_year": edition_year, "edition_kind": edition_kind}


_UPSERT_GROUP_EDITIONS = """
    insert into integration.musicbrainz_release_group_editions (release_group_mbid, releases, refreshed_at)
    select rows.release_group_mbid, rows.releases, %(observed_at)s
    from jsonb_to_recordset(%(rows)s::jsonb) as rows(release_group_mbid uuid, releases jsonb)
    on conflict (release_group_mbid) do update set releases = excluded.releases, refreshed_at = excluded.refreshed_at
"""


def _store_group_editions(connection, editions: dict[str, list[dict[str, object]]], observed: datetime) -> None:
    """Each browsed group's releases, one row per group (0408)."""
    if editions:
        connection.execute(_UPSERT_GROUP_EDITIONS, {"observed_at": observed, "rows": json.dumps(
            [{"release_group_mbid": mbid, "releases": rows} for mbid, rows in editions.items()])})


_DUE_GROUP_ORIGINALS = """
    select distinct hidden.release_group_mbid::text as mbid
    from library.series_hidden_editions hidden
    where not exists (select 1 from integration.musicbrainz_release_group_originals originals
                      where originals.release_group_mbid = hidden.release_group_mbid)
    order by mbid
    limit %(limit)s
"""
_UPSERT_GROUP_ORIGINALS = """
    insert into integration.musicbrainz_release_group_originals (release_group_mbid, release_mbid, tracks, read_at)
    select rows.release_group_mbid, rows.release_mbid, rows.tracks, %(observed_at)s
    from jsonb_to_recordset(%(rows)s::jsonb) as rows(release_group_mbid uuid, release_mbid uuid, tracks jsonb)
    order by rows.release_group_mbid
    on conflict (release_group_mbid) do update
      set release_mbid = excluded.release_mbid, tracks = excluded.tracks, read_at = excluded.read_at
      where (integration.musicbrainz_release_group_originals.release_mbid,
             integration.musicbrainz_release_group_originals.tracks)
            is distinct from (excluded.release_mbid, excluded.tracks)
"""


def _store_group_originals(connection, originals: dict[str, dict[str, object]], observed: datetime) -> None:
    """Each browsed group's original release and its songs, one row per group (0957)."""
    if originals:
        connection.execute(_UPSERT_GROUP_ORIGINALS, {"observed_at": observed, "rows": json.dumps(
            [{"release_group_mbid": mbid, **original} for mbid, original in originals.items()])})


def _replace_track_order_proposals(connection, album_ids: list[int], observed_at: datetime) -> None:
    """The batch's track-order proposals for Edits Queue: for a certain release whose order
    differs from the files', the moves that put them in its order (one proposal per album); for
    one in order, an untagged disc's missing disc tag; none otherwise. Proposals of other kinds are never touched here."""
    wanted = []
    for row in map(_row_mapping, connection.execute(_REORDERED_DECISIONS, {"album_ids": album_ids}).fetchall()):
        local_places = [(disc, number) for disc, number in _pairing_list(row.get("local_places"))]
        untagged = untagged_disc(disc for disc, _number in local_places)
        moves = track_order_proposals(_pairing_list(row.get("track_pairing")),
                                      one_disc=row.get("disc_position") is not None,
                                      extras=[(local_disc_number(disc, untagged), int(number or 0))
                                              for disc, number in local_places],
                                      disc_counts={int(item["position"]): int(item["count"])
                                                   for item in _pairing_list(row.get("disc_counts"))},
                                      in_order=row.get("match_quality") == "order_exact")
        if len({(move["field"], move["disc_number"], move["track_number"]) for move in moves}) != len(moves):
            # One album naming a place twice would fail the whole batch's upsert: it proposes nothing.
            logging.getLogger(__name__).warning("Track-order proposals skipped for an album that names a place twice")
            continue
        wanted.extend({"library_id": row["library_id"], "album_key": row["album_key"],
                       "release_group_mbid": row["release_group_mbid"], "release_mbid": row["release_mbid"], **move}
                      for move in moves)
    connection.execute(_REPLACE_TRACK_ORDER_PROPOSALS, {"album_ids": album_ids, "rows": json.dumps(wanted),
                                                        "observed_at": observed_at})


# How many of a backfill batch's albums have a proposed order.
_PROPOSED_ORDER_ALBUMS = """
    select count(*) as albums
    from library.local_albums albums
    where albums.id = any(%(album_ids)s::bigint[])
      and exists (select 1 from library.local_album_musicbrainz_proposals proposal
                  where proposal.library_id = albums.library_id and proposal.album_key = albums.album_key
                    and proposal.kind = 'track_order')
"""

# The one-time track-order backfill (0396), on the original-year repair's pattern: its row is
# started once, counting the library's album decisions; a completed row is its marker.
_START_TRACK_ORDER_BACKFILL = _active_library_cte() + """
    insert into library.musicbrainz_track_order_backfill (library_id, total_decisions, started_at)
    select active_library.library_id,
           (select count(*) from library.local_album_musicbrainz_releases decision
            where decision.library_id = active_library.library_id),
           %(observed_at)s
    from active_library
    where not exists (select 1 from library.musicbrainz_track_order_backfill backfill
                      where backfill.library_id = active_library.library_id)
    on conflict (library_id) do nothing
"""

_CLAIM_TRACK_ORDER_BACKFILL = _active_library_cte() + """
    select backfill.library_id, backfill.after_album_key, backfill.completed_at
    from library.musicbrainz_track_order_backfill backfill
    join active_library on active_library.library_id = backfill.library_id
    for update of backfill
"""

_TRACK_ORDER_BACKFILL_BATCH = """
    select decision.album_key, albums.id as album_id
    from library.local_album_musicbrainz_releases decision
    join library.local_albums albums
      on albums.library_id = decision.library_id and albums.album_key = decision.album_key
    where decision.library_id = %(library_id)s
      and (%(after)s::text is null or decision.album_key > %(after)s::text)
    order by decision.album_key
    limit %(limit)s
    for update of decision
"""

_ADVANCE_TRACK_ORDER_BACKFILL = """
    update library.musicbrainz_track_order_backfill
    set checked_decisions = checked_decisions + %(checked)s, proposed_albums = proposed_albums + %(proposed)s,
        after_album_key = %(after)s, completed_at = case when %(completed)s then %(observed_at)s end
    where library_id = %(library_id)s
    returning total_decisions, checked_decisions, proposed_albums, completed_at
"""


# The one-time release-group editions pass (0408), on the track-order backfill's pattern: its
# row is started once, counting the library's decided groups with no stored editions.
_START_GROUP_EDITIONS_BACKFILL = _active_library_cte() + """
    insert into library.musicbrainz_release_group_editions_backfill (library_id, total_groups, started_at)
    select active_library.library_id,
           (select count(distinct decision.release_group_mbid)
            from library.local_album_musicbrainz_releases decision
            where decision.library_id = active_library.library_id and decision.state = 'release'
              and decision.release_group_mbid is not null
              and not exists (select 1 from integration.musicbrainz_release_group_editions editions
                              where editions.release_group_mbid = decision.release_group_mbid)),
           %(observed_at)s
    from active_library
    where not exists (select 1 from library.musicbrainz_release_group_editions_backfill backfill
                      where backfill.library_id = active_library.library_id)
    on conflict (library_id) do nothing
"""

_CLAIM_GROUP_EDITIONS_BACKFILL = _active_library_cte() + """
    select backfill.library_id, backfill.after_release_group_mbid::text, backfill.completed_at
    from library.musicbrainz_release_group_editions_backfill backfill
    join active_library on active_library.library_id = backfill.library_id
    for update of backfill
"""

# The next decided groups after the cursor with no stored editions, walked in index order (0408).
_GROUP_EDITIONS_BATCH = """
    select decision.release_group_mbid::text
    from library.local_album_musicbrainz_releases decision
    where decision.library_id = %(library_id)s and decision.state = 'release'
      and decision.release_group_mbid is not null
      and (%(after)s::uuid is null or decision.release_group_mbid > %(after)s::uuid)
      and not exists (select 1 from integration.musicbrainz_release_group_editions editions
                      where editions.release_group_mbid = decision.release_group_mbid)
    group by decision.release_group_mbid
    order by decision.release_group_mbid
    limit %(limit)s
"""

_GROUP_EDITIONS_ALBUMS = """
    select decision.release_group_mbid::text, decision.release_mbid::text, albums.id, albums.title,
           albums.release_year as year, albums.artist_id, artists.name as local_name,
           remote.canonical_name, album_tracks.tracks, groups.first_release_date, groups.title as group_title
    from library.local_album_musicbrainz_releases decision
    join library.local_albums albums
      on albums.library_id = decision.library_id and albums.album_key = decision.album_key
    join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id
    left join integration.musicbrainz_artists remote on remote.mbid = decision.artist_mbid
    left join integration.musicbrainz_release_groups groups on groups.mbid = decision.release_group_mbid
    join lateral (
      select json_agg(json_build_object(
               'title', tracks.title, 'duration_seconds', tracks.duration_seconds,
               'disc_number', nullif(tracks.disc_number, 0), 'track_number', tracks.track_number)
               order by nullif(tracks.disc_number, 0) nulls last, tracks.track_number, tracks.title) as tracks
      from library.local_tracks tracks
      where tracks.library_id = albums.library_id and tracks.album_id = albums.id
      having count(*) > 0
    ) album_tracks on true
    where decision.library_id = %(library_id)s
      and decision.release_group_mbid = any(%(groups)s::uuid[])
      and decision.state = 'release' and decision.disc_position is null
      and decision.decision_source = 'automatic'
    order by decision.release_group_mbid, albums.id
"""

_REQUEUE_RELEASE_CHOICE = """
    insert into ops.metadata_enrichment_jobs (
      library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
    select %(library_id)s, artists.id, 'artist', '""" + JOB_KIND + """', 'release_choice', 'queued', now(), now(), now()
    from library.local_artists artists
    where artists.library_id = %(library_id)s and artists.id = any(%(artist_ids)s::bigint[])
    order by artists.id
    on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
    do nothing
    returning id
"""

_ADVANCE_GROUP_EDITIONS_BACKFILL = """
    update library.musicbrainz_release_group_editions_backfill
    set checked_groups = checked_groups + %(checked)s, requeued_artists = requeued_artists + %(requeued)s,
        after_release_group_mbid = coalesce(%(after)s::uuid, after_release_group_mbid),
        completed_at = case when %(completed)s then %(observed_at)s end
    where library_id = %(library_id)s
    returning total_groups, checked_groups, requeued_artists, completed_at
"""


# The one-time release-group tags pass (0411), on the editions pass's pattern: its row is started
# once, counting the library's decided groups stored without tags.
_START_GROUP_TAGS_BACKFILL = _active_library_cte() + """
    insert into library.musicbrainz_release_group_tags_backfill (library_id, total_groups, started_at)
    select active_library.library_id,
           (select count(distinct decision.release_group_mbid)
            from library.local_album_musicbrainz_releases decision
            join integration.musicbrainz_release_groups release_groups
              on release_groups.mbid = decision.release_group_mbid and release_groups.tags is null
            where decision.library_id = active_library.library_id and decision.release_group_mbid is not null),
           %(observed_at)s
    from active_library
    where not exists (select 1 from library.musicbrainz_release_group_tags_backfill backfill
                      where backfill.library_id = active_library.library_id)
    on conflict (library_id) do nothing
"""

_CLAIM_GROUP_TAGS_BACKFILL = _active_library_cte() + """
    select backfill.library_id, backfill.after_release_group_mbid::text, backfill.completed_at
    from library.musicbrainz_release_group_tags_backfill backfill
    join active_library on active_library.library_id = backfill.library_id
    for update of backfill
"""

# The next decided groups after the cursor stored without tags, walked in index order (0411).
_GROUP_TAGS_BATCH = """
    select decision.release_group_mbid::text
    from library.local_album_musicbrainz_releases decision
    join integration.musicbrainz_release_groups release_groups
      on release_groups.mbid = decision.release_group_mbid and release_groups.tags is null
    where decision.library_id = %(library_id)s and decision.release_group_mbid is not null
      and (%(after)s::uuid is null or decision.release_group_mbid > %(after)s::uuid)
    group by decision.release_group_mbid
    order by decision.release_group_mbid
    limit %(limit)s
"""

_ADVANCE_GROUP_TAGS_BACKFILL = """
    update library.musicbrainz_release_group_tags_backfill
    set checked_groups = checked_groups + %(checked)s,
        after_release_group_mbid = coalesce(%(after)s::uuid, after_release_group_mbid),
        completed_at = case when %(completed)s then %(observed_at)s end
    where library_id = %(library_id)s
    returning total_groups, checked_groups, completed_at
"""

# The one-time pass flagging albums decided before 0964 whose release group has no genre, on the tags pass's pattern:
# its row is started once, counting the library's decided groups.
_START_GENRE_MISSING_BACKFILL = _active_library_cte() + """
    insert into library.musicbrainz_genre_missing_backfill (library_id, total_groups, started_at)
    select active_library.library_id,
           (select count(distinct decision.release_group_mbid)
            from library.local_album_musicbrainz_releases decision
            where decision.library_id = active_library.library_id and decision.release_group_mbid is not null),
           %(observed_at)s
    from active_library
    where not exists (select 1 from library.musicbrainz_genre_missing_backfill backfill
                      where backfill.library_id = active_library.library_id)
    on conflict (library_id) do nothing
"""

_CLAIM_GENRE_MISSING_BACKFILL = _active_library_cte() + """
    select backfill.library_id, backfill.after_release_group_mbid::text, backfill.completed_at
    from library.musicbrainz_genre_missing_backfill backfill
    join active_library on active_library.library_id = backfill.library_id
    for update of backfill
"""

# The next decided groups after the cursor, walked in index order (0411); 0964's function sets the flag of each
# album decided to one of them, by key, and the cursor moves in the same statement.
_GENRE_MISSING_BATCH = """
    with batch as (
      select decision.release_group_mbid
      from library.local_album_musicbrainz_releases decision
      where decision.library_id = %(library_id)s and decision.release_group_mbid is not null
        and (%(after)s::uuid is null or decision.release_group_mbid > %(after)s::uuid)
      group by decision.release_group_mbid
      order by decision.release_group_mbid
      limit %(limit)s
    ), flagged as (
      select library.refresh_genre_missing_flags(
        array_agg(decision.library_id), array_agg(decision.album_key), array_agg(decision.release_group_mbid))
      from library.local_album_musicbrainz_releases decision
      join batch on batch.release_group_mbid = decision.release_group_mbid
      where decision.library_id = %(library_id)s
      having count(*) > 0
    ), walked as (
      select count(*) as checked, max(batch.release_group_mbid::text)::uuid as last from batch
    )
    update library.musicbrainz_genre_missing_backfill backfill
    set checked_groups = backfill.checked_groups + walked.checked,
        after_release_group_mbid = coalesce(walked.last, backfill.after_release_group_mbid),
        completed_at = case when walked.checked < %(limit)s then %(observed_at)s end
    from walked left join flagged on true
    where backfill.library_id = %(library_id)s
    returning backfill.total_groups, backfill.checked_groups, backfill.completed_at
"""


# The groups looked up longest ago, by the index of that time (0938); whether an album uses one, by the decisions'
# own (library, group) index.
_STALE_GROUPS = _active_library_cte() + """
    , oldest as materialized (
      select groups.mbid, groups.refreshed_at from integration.musicbrainz_release_groups groups
      where groups.refreshed_at < %(now)s - interval '""" + _STALE_AFTER + """'
      order by groups.refreshed_at, groups.mbid
      limit %(limit)s
    )
    select oldest.mbid::text as mbid,
           exists (select 1 from library.local_album_musicbrainz_releases decision
                   where decision.library_id = (select active_library.library_id from active_library)
                     and decision.release_group_mbid = oldest.mbid) as decided
    from oldest
    order by oldest.refreshed_at, oldest.mbid
"""

# The albums whose edition waits to be placed (0765), by its partial index.
_DUE = """decision.library_id = active_library.library_id and decision.edition_read_due
             and decision.state = 'release' and decision.release_group_mbid is not null"""

_DUE_EDITIONS = _active_library_cte() + f"""
    , batch as (
      select decision.release_group_mbid,
             jsonb_agg(jsonb_build_object(
               'album_key', decision.album_key, 'release_mbid', decision.release_mbid,
               'disc_position', decision.disc_position, 'track_pairing', decision.track_pairing)
               order by decision.album_key) as albums
      from active_library
      join library.local_album_musicbrainz_releases decision on {_DUE}
      group by decision.release_group_mbid
      order by decision.release_group_mbid
      limit %(limit)s
    )
    select batch.release_group_mbid::text, batch.albums,
           (select editions.releases from integration.musicbrainz_release_group_editions editions
            where editions.release_group_mbid = batch.release_group_mbid) as releases
    from batch
    order by batch.release_group_mbid
"""

_STORE_READ_EDITIONS = _active_library_cte() + """
    update library.local_album_musicbrainz_releases decision
    set edition_placement = rows.placement, edition_own_tracks = rows.own_tracks, edition_read_due = false,
        edition_unplaced_release_mbid = case when rows.placement is null then rows.release_mbid end
    from active_library, jsonb_to_recordset(%(rows)s::jsonb) as rows(
      album_key text, release_mbid uuid, placement text, own_tracks jsonb)
    where decision.library_id = active_library.library_id and decision.album_key = rows.album_key
      and decision.release_mbid = rows.release_mbid and decision.edition_placement is null
"""

_EDITIONS_LEFT = _active_library_cte() + f"""
    select count(*) as left from active_library join library.local_album_musicbrainz_releases decision on {_DUE}
"""


def _pairing_list(pairing: object) -> list[dict[str, object]]:
    return json.loads(pairing) if isinstance(pairing, str) else list(pairing or [])


_REORDERED_DECISIONS = """
    select albums.library_id, albums.album_key, decision.track_pairing, decision.disc_position,
           decision.match_quality, decision.release_group_mbid::text, decision.release_mbid::text,
           -- Each local track's place, the pairing's and the extras'; a track placed on another edition's disc
           -- or release (0288) is not this order's.
           (select coalesce(jsonb_agg(jsonb_build_array(tracks.disc_number, tracks.track_number)), '[]'::jsonb)
            from library.local_tracks tracks
            where tracks.library_id = albums.library_id and tracks.album_id = albums.id
              and not exists (select 1 from library.local_album_musicbrainz_leftovers leftovers
                              where leftovers.library_id = albums.library_id
                                and leftovers.album_key = albums.album_key
                                and leftovers.outcome in ('edition_disc', 'own_release')
                                and tracks.id = any(leftovers.track_ids))) as local_places,
           -- The edition's track count per disc, for the extras placed after it.
           (select coalesce(jsonb_agg(jsonb_build_object(
                     'position', coalesce((item ->> 'position')::int, ordinality),
                     'count', coalesce((item ->> 'track_count')::int,
                                       jsonb_array_length(coalesce(item -> 'tracks', '[]'::jsonb))))), '[]'::jsonb)
            from integration.musicbrainz_releases released
            cross join lateral jsonb_array_elements(released.media) with ordinality as media(item, ordinality)
            where released.mbid = decision.release_mbid) as disc_counts
    from library.local_albums albums
    join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
    where albums.id = any(%(album_ids)s::bigint[])
      and decision.state = 'release'
      -- Crossed title tags are fixed by the titles, never by moving files. An album in order
      -- proposes only an untagged disc's disc.
      and (decision.match_quality = 'reordered'
           and decision.track_order_cause is distinct from 'titles_on_wrong_files'
           -- Files that follow a Discogs version's order (album_discogs_lookup) are not reordered.
           and not exists (select 1 from library.local_album_discogs_lookups lookups
                           where lookups.library_id = decision.library_id
                             and lookups.album_key = decision.album_key and lookups.order_release_id is not null)
           or decision.match_quality = 'order_exact' and decision.track_pairing @> '[{"disc_number": 0}]')
"""

# An album's order is proposed whole or not at all: where another kind already holds one of
# its places, none of its moves is proposed.
_REPLACE_TRACK_ORDER_PROPOSALS = """
    with moves as (
      select * from jsonb_to_recordset(%(rows)s::jsonb) as rows(
        library_id bigint, album_key text, field text, disc_number integer, track_number integer,
        current_value text, proposed_value text, release_group_mbid uuid, release_mbid uuid, extra boolean)
    ), wanted as (
      select * from moves
      where not exists (
        select 1 from moves blocked
        join library.local_album_musicbrainz_proposals held
          on (held.library_id, held.album_key, held.field, held.disc_number, held.track_number)
           = (blocked.library_id, blocked.album_key, blocked.field, blocked.disc_number, blocked.track_number)
         and held.kind is distinct from 'track_order'
        where (blocked.library_id, blocked.album_key) = (moves.library_id, moves.album_key))
    ), stale as (
      delete from library.local_album_musicbrainz_proposals proposal
      using library.local_albums albums
      where albums.id = any(%(album_ids)s::bigint[])
        and proposal.library_id = albums.library_id and proposal.album_key = albums.album_key
        and proposal.kind = 'track_order'
        and not exists (select 1 from wanted where (wanted.library_id, wanted.album_key, wanted.field,
                                                    wanted.disc_number, wanted.track_number)
                                                 = (proposal.library_id, proposal.album_key, proposal.field,
                                                    proposal.disc_number, proposal.track_number))
      returning 1
    )
    insert into library.local_album_musicbrainz_proposals (
      library_id, album_key, field, disc_number, track_number, current_value, proposed_value, kind,
      release_group_mbid, release_mbid, observed_at, extra)
    select library_id, album_key, field, disc_number, track_number, current_value, proposed_value, 'track_order',
           release_group_mbid, release_mbid, %(observed_at)s, extra
    from wanted
    on conflict (library_id, album_key, field, disc_number, track_number) do update
    set current_value = excluded.current_value, proposed_value = excluded.proposed_value,
        release_group_mbid = excluded.release_group_mbid, release_mbid = excluded.release_mbid,
        observed_at = excluded.observed_at, extra = excluded.extra
    where (library.local_album_musicbrainz_proposals.current_value,
           library.local_album_musicbrainz_proposals.proposed_value,
           library.local_album_musicbrainz_proposals.extra)
          is distinct from (excluded.current_value, excluded.proposed_value, excluded.extra)
"""


def _store_manual_years(connection, album_ids: list[int]) -> None:
    """A library owner's manual decision keeps its choice; only its years are filled, from the
    release group and release it names, so the original year shows on every album."""
    if not album_ids:
        return
    rows = connection.execute(_MANUAL_YEAR_SOURCES, {"album_ids": album_ids}).fetchall()
    rows = [_row_mapping(row) for row in rows]
    recorded = new_recordings(connection, (row.get("release_group_mbid") for row in rows))
    years = []
    for row in rows:
        original, edition, kind = album_years(
            {"first_release_date": row.get("first_release_date"), "title": row.get("group_title"),
             "secondary_types": row.get("secondary_types") or []} if row.get("first_release_date") else None,
            {"date": row.get("release_date"), "title": row.get("release_title"),
             "disambiguation": row.get("release_disambiguation"),
             **recorded.get(str(row.get("release_mbid")), {})} if row.get("release_title") else None,
            album_title=row.get("album_title"))
        years.append({"library_id": row["library_id"], "album_key": row["album_key"], "original_year": original,
                      "edition_year": edition, "edition_kind": kind})
    if years:
        connection.execute(_STORE_MANUAL_YEARS, {"rows": json.dumps(years)})


_MANUAL_YEAR_SOURCES = """
    select decision.library_id, decision.album_key, albums.title as album_title,
           decision.release_group_mbid, decision.release_mbid,
           release_groups.first_release_date, release_groups.title as group_title, release_groups.secondary_types,
           releases.release_date, releases.title as release_title,
           releases.disambiguation as release_disambiguation
    from library.local_albums albums
    join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
    left join integration.musicbrainz_release_groups release_groups
      on release_groups.mbid = decision.release_group_mbid
    left join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
    where albums.id = any(%(album_ids)s::bigint[]) and decision.decision_source = 'manual'
"""

# A release Discogs found for the album since its automatic decision, which named no release: the MusicBrainz
# release that Discogs release is may decide it (0446). Once compared again, the decision is newer.
_DISCOGS_FOUND_SINCE_SQL = """(releases.state <> 'release' and (
         exists (select 1 from library.local_album_discogs_lookups lookups
                 where lookups.library_id = albums.library_id and lookups.album_key = albums.album_key
                   and lookups.state = 'found' and lookups.observed_at > releases.observed_at)
         or exists (select 1 from library.local_album_discogs_releases kept
                    where kept.library_id = albums.library_id and kept.album_key = albums.album_key
                      and kept.observed_at > releases.observed_at)))"""

# The MusicBrainz release each asked Discogs release is, or none: one row per Discogs release (0446).
_UPSERT_DISCOGS_LINKS = """
    insert into integration.discogs_release_musicbrainz_releases (discogs_release_id, state, release_mbid, how,
                                                                 checked_at)
    select (link ->> 'discogs_release_id')::bigint, link ->> 'state', (link ->> 'release_mbid')::uuid,
           link ->> 'how', %(observed_at)s
    from jsonb_array_elements(%(links)s::jsonb) link
    join integration.discogs_releases found on found.id = (link ->> 'discogs_release_id')::bigint
    on conflict (discogs_release_id) do update
    set state = excluded.state, release_mbid = excluded.release_mbid, how = excluded.how,
        checked_at = excluded.checked_at
"""

# A decision an older matcher made that the versions since can change: any made before the last
# version that re-checks everything; before the last "uncertain" one, any but a release whose tracks pair in
# order; else one without a release of an album whose title or edition names a number, or a release of a group with one
# whose title or note says "instrumental" (read by the group, musicbrainz_releases_release_group_idx).
def older_matcher_sql(albums: str, decision: str, *, all_before: str, uncertain_before: str, parts_before: str) -> str:
    return f"""({decision}.matcher_version < {all_before}
         or ({decision}.matcher_version < {uncertain_before}
             and not ({decision}.state = 'release' and {decision}.match_quality is not distinct from 'order_exact'
                      and {decision}.certainty_tier is null))
         or ({decision}.matcher_version < {last_scoped("discs")} and {decision}.state = 'release'
             and {decision}.main_disc_source is distinct from 'single_disc' and {decision}.main_disc_source is not null)
         or ({decision}.matcher_version < {parts_before} and case when {decision}.state <> 'release'
             then concat_ws(' ', {albums}.title, {albums}.metadata ->> 'edition') ~ '{PART_IN_TITLE}'
             -- As a value: the planner may answer an exists() by reading every release.
             else (select true from integration.musicbrainz_releases noted
                   where noted.release_group_mbid = {decision}.release_group_mbid
                     and concat_ws(' ', noted.title, noted.disambiguation) ~* '{INSTRUMENTAL_IN_TITLE}'
                   limit 1) is not null end))"""


def last_scoped(scope: str) -> int:
    """The last matcher version of this scope, 0 for none."""
    return max((version for version, of in RELEASE_MATCHER_SCOPES.items() if of == scope), default=0)


_OLDER_MATCHER_SQL = older_matcher_sql("albums", "releases", all_before="%(recheck_all_before)s",
                                       uncertain_before="%(recheck_uncertain_before)s", parts_before="%(recheck_parts_before)s")

def _never_asked_sql(asked: str) -> str:
    """An album without a decision (``albums`` left joined to ``releases``) is due, but one the user unlinked never gets
    one (``_store_suggestions``): it is due until a job of its own (``asked``, a condition on ``jobs``) has looked it up
    since the unlink, and again when that look up is as old as any other decision may get."""
    return f"""(releases.album_key is null and not exists (
                   select 1 from library.local_album_release_unlinks unlinks
                   join ops.metadata_enrichment_jobs jobs on jobs.library_id = unlinks.library_id
                   where unlinks.library_id = albums.library_id and unlinks.album_key = albums.album_key
                     -- Only one release refused: due as any other album, until a look-up found just that one.
                     and {suggestions_only_sql("unlinks")}
                     and {asked} and jobs.job_kind = %(job_kind)s and jobs.state = 'succeeded'
                     and jobs.updated_at >= greatest(unlinks.unlinked_at,
                                                     %(observed_at)s - interval '{_STALE_AFTER}')))"""


def _week_over_sql(owner: str) -> str:
    """An album not at a release (``releases``) is asked again each week, as MusicBrainz may list it by now: at the hour
    of the week its artist's (or its own) id names, so one matching run's albums are not all due at once again. One
    decided less than three days before that hour waits for the next."""
    return f"""(%(weekly)s and releases.state <> 'release'
                          and releases.observed_at < date_bin(interval '7 days', %(observed_at)s,
                                timestamptz '2024-01-01 00:00+00' + mod({owner}.id, 168) * interval '1 hour')
                              - interval '3 days')"""


# Album comparison for artists with an identity: those with albums due, or ``force`` (every
# artist, and every album without one when no artist is named).
_ENQUEUE_ALBUMS = _active_library_cte() + """
    , eligible as (
      select artists.library_id, artists.id as local_artist_id
      from active_library
      join library.local_artists artists on artists.library_id = active_library.library_id
      left join library.local_artist_musicbrainz_matches matches
        on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
      where (%(local_artist_ids)s::bigint[] is null or artists.id = any(%(local_artist_ids)s::bigint[]))
        and """ + _ARTIST_WITH_IDENTITY_SQL + """
        and (%(force)s or exists (
          select 1 from library.local_albums albums
          left join library.local_album_musicbrainz_releases releases
            on releases.library_id = albums.library_id and releases.album_key = albums.album_key
          left join library.local_album_artist_identities identities
            on identities.library_id = albums.library_id and identities.album_key = albums.album_key
          where albums.library_id = artists.library_id and albums.artist_id = artists.id
            and """ + _COMPARED_ALBUM_SQL + """
            and exists (select 1 from library.local_tracks tracks
                        where tracks.library_id = albums.library_id and tracks.album_id = albums.id
                          and """ + COMPARED_TRACK_SQL + """)
            and (""" + _never_asked_sql("jobs.local_artist_id = artists.id") + """
                 or (releases.decision_source = 'automatic'
                     and (""" + _OLDER_MATCHER_SQL + """
                          or """ + asked_again_sql("releases") + """
                          or """ + _DISCOGS_FOUND_SINCE_SQL + """
                          or """ + _week_over_sql("artists") + """
                          or releases.observed_at < %(observed_at)s - interval '""" + _STALE_AFTER + """')))))
    ), inserted as (
      insert into ops.metadata_enrichment_jobs (
        library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at,
        created_at, updated_at)
      select library_id, local_artist_id, 'artist', %(job_kind)s, %(reason)s, 'queued',
             %(observed_at)s, %(observed_at)s, %(observed_at)s
      from eligible
      on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
      do nothing
      returning 1
    ), albums_due as (
      -- The sweep also queues each album with no local artist whose decision is due, one job each.
      select albums.library_id, albums.id as local_album_id
      from active_library
      join library.local_albums albums on albums.library_id = active_library.library_id and albums.artist_id is null
      left join library.local_album_musicbrainz_releases releases
        on releases.library_id = albums.library_id and releases.album_key = albums.album_key
      where %(local_artist_ids)s::bigint[] is null
        and """ + _TWO_SONGS_SQL + """
        and exists (select 1 from library.local_tracks tracks
                    where tracks.library_id = albums.library_id and tracks.album_id = albums.id
                      and """ + COMPARED_TRACK_SQL + """)
        and (%(force)s or """ + _never_asked_sql("jobs.local_album_id = albums.id") + """
             or (releases.decision_source = 'automatic'
                 and (""" + _OLDER_MATCHER_SQL + """
                      or """ + asked_again_sql("releases") + """
                      or """ + _DISCOGS_FOUND_SINCE_SQL + """
                      or """ + _week_over_sql("albums") + """
                      or releases.observed_at < %(observed_at)s - interval '""" + _STALE_AFTER + """')))
    ), albums_inserted as (
      insert into ops.metadata_enrichment_jobs (
        library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
      select library_id, local_album_id, 'album', %(job_kind)s, %(reason)s, 'queued',
             %(observed_at)s, %(observed_at)s, %(observed_at)s
      from albums_due
      on conflict (library_id, local_album_id, job_kind)
        where state in ('queued', 'leased', 'retry_wait') and local_album_id is not null
      do nothing
      returning 1
    )
    select ((select count(*) from inserted) + (select count(*) from albums_inserted))::integer as enqueued;
"""

# Albums with no local artist, compared and still waiting: the album jobs' progress.
_ARTISTLESS_PROGRESS = _active_library_cte() + """
    select count(*) filter (where releases.album_key is not null)::integer as compared,
           count(*) filter (where releases.album_key is null)::integer as waiting
    from active_library
    join library.local_albums albums on albums.library_id = active_library.library_id and albums.artist_id is null
    left join library.local_album_musicbrainz_releases releases
      on releases.library_id = albums.library_id and releases.album_key = albums.album_key
    where """ + _TWO_SONGS_SQL + """;
"""


def _decided_differently_now(row: Mapping[str, object]) -> bool:
    """An automatic decision the matcher now makes from evidence it never stored: an album whose
    untagged tracks sit beside a tagged disc (no longer folded into disc 1), a disc of a larger
    release matched without its tracks compared, or an album in another script than
    Latin matched to a Pseudo-Release or to a Latin-script release (the original script comes
    first)."""
    if row.get("mixed_discs"):
        return True
    if row.get("disc_position") and not {"track_list", "durations"} & set(row.get("signals") or []):
        return True
    if row.get("state") != "release":
        return False
    if not has_non_latin_letters(row.get("album_title"), *(row.get("track_titles") or [])):
        return False
    remote = [row.get("release_title"), *(track.get("title") for medium in row.get("release_media") or []
                                          for track in medium.get("tracks") or [])]
    return row.get("release_status") == "Pseudo-Release" or not has_non_latin_letters(*remote)


# Artists with a bonus-only join candidate and no decision for it yet: two albums of the artist decided into one
# release group, one with more songs. Album rows by their group's decisions, songs counted per album by key.
_BONUS_JOIN_CANDIDATE_ARTISTS = _active_library_cte() + """
    , grouped as (
      select albums.id, albums.artist_id, albums.album_key, decisions.release_group_mbid,
             (select count(*) from library.local_tracks tracks where tracks.album_id = albums.id) as songs
      from active_library
      join library.local_album_musicbrainz_releases decisions on decisions.library_id = active_library.library_id
      join library.local_albums albums
        on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
      where decisions.release_group_mbid is not null and albums.artist_id is not null
    )
    select distinct small.artist_id as local_artist_id
    from grouped small
    join grouped large
      on large.artist_id = small.artist_id and large.release_group_mbid = small.release_group_mbid
     and large.id <> small.id and large.songs > small.songs
    where small.songs > 0
      and not exists (select 1 from library.album_bonus_joins joins cross join active_library
                      where joins.library_id = active_library.library_id and joins.bonus_album_key = small.album_key)
    order by 1
"""

# Bonus-only join decisions (0476) for the job's own albums: one upsert of the job's rows, and a decision of an
# album that now has none (no larger album in its group) goes. A joined bonus album, emptied, is not in the
# job, so its decision stays; one the user took apart (user_apart) is neither replaced nor removed. The user's
# choice follows the songs, whatever key their album has: a decision for an album holding more than half of the
# songs of a record the user took apart (album_bonus_joins_user_apart_songs_idx) is stored apart as the user's.
# The record under the key the album had goes once no album has that key.
# Whole discs of one release (album_bonus_joins._full_disc_sets, ``whole_disc``): while the user holds one of them
# apart, no other disc of the set is joined anew; it is stored apart as a main disc. A disc already joined and
# applied stays joined: only the user takes a join apart.
_STORE_BONUS_JOINS = """
    with incoming as (
      select bonus.library_id, bonus.album_key as bonus_album_key, main.album_key as main_album_key, rows.*,
             exists (select 1 from library.album_bonus_joins apart
                     where apart.reason = 'user_apart' and apart.bonus_track_ids && rows.bonus_track_ids
                       and apart.library_id = bonus.library_id and apart.bonus_album_key <> bonus.album_key
                       and 2 * (select count(*) from unnest(apart.bonus_track_ids) taken(id)
                                where taken.id = any(rows.bonus_track_ids))
                           > cardinality(apart.bonus_track_ids)) as user_apart
      from jsonb_to_recordset(%(rows)s::jsonb) as rows(
        bonus_album_id bigint, main_album_id bigint, state text, reason text, release_mbid uuid,
        bonus_track_ids bigint[], bonus_signature text, main_signature text, bonus_places jsonb, bonus_disc integer,
        main_track_ids bigint[], whole_disc boolean)
      join library.local_albums bonus on bonus.id = rows.bonus_album_id
      left join library.local_albums main on main.id = rows.main_album_id and main.library_id = bonus.library_id
    ), waiting_sets as (
      select distinct disc.library_id, disc.main_album_key
      from incoming disc
      left join library.album_bonus_joins own
        on own.library_id = disc.library_id and own.bonus_album_key = disc.bonus_album_key
       and own.reason = 'user_apart'
      where disc.whole_disc and disc.main_album_key is not null and (disc.user_apart or own.id is not null)
    ), decided as (
      select incoming.library_id, incoming.bonus_album_key, incoming.user_apart, incoming.bonus_track_ids,
             incoming.bonus_signature,
             case when not hold.held then incoming.state else 'apart' end as state,
             case when not hold.held then incoming.reason else 'main_disc' end as reason,
             case when not hold.held then incoming.main_album_key end as main_album_key,
             case when not hold.held then incoming.release_mbid end as release_mbid,
             case when not hold.held then incoming.main_signature end as main_signature,
             case when not hold.held then incoming.bonus_places end as bonus_places,
             case when not hold.held then incoming.bonus_disc end as bonus_disc,
             case when not hold.held then incoming.main_track_ids end as main_track_ids
      from incoming
      left join waiting_sets waits
        on incoming.whole_disc and waits.library_id = incoming.library_id
       and waits.main_album_key = incoming.main_album_key
      left join library.album_bonus_joins standing
        on standing.library_id = incoming.library_id and standing.bonus_album_key = incoming.bonus_album_key
       and standing.state = 'joined' and standing.applied_at is not null
      cross join lateral (select waits.main_album_key is not null and standing.id is null as held) hold
    ), left_key as (
      delete from library.album_bonus_joins apart
      using incoming
      where incoming.user_apart and apart.reason = 'user_apart'
        and apart.bonus_track_ids && incoming.bonus_track_ids and apart.library_id = incoming.library_id
        and apart.bonus_album_key <> incoming.bonus_album_key
        and not exists (select 1 from library.local_albums left_album
                        where left_album.library_id = apart.library_id
                          and left_album.album_key = apart.bonus_album_key)
    ), stored as (
      insert into library.album_bonus_joins (library_id, bonus_album_key, state, reason, source, main_album_key,
                                             release_mbid, bonus_track_ids, bonus_signature, main_signature, decided_at,
                                             bonus_places, bonus_disc, main_track_ids)
      select library_id, bonus_album_key, case when user_apart then 'apart' else state end,
             case when user_apart then 'user_apart' else reason end, 'musicbrainz',
             case when not user_apart then main_album_key end, case when not user_apart then release_mbid end,
             bonus_track_ids, bonus_signature, case when not user_apart then main_signature end, %(observed_at)s,
             case when not user_apart then bonus_places end, case when not user_apart then bonus_disc end,
             case when not user_apart then main_track_ids end
      from decided
      on conflict (library_id, bonus_album_key) do update
      set state = excluded.state, reason = excluded.reason, source = excluded.source,
          main_album_key = excluded.main_album_key, release_mbid = excluded.release_mbid,
          bonus_track_ids = excluded.bonus_track_ids, bonus_signature = excluded.bonus_signature,
          main_signature = excluded.main_signature, main_track_ids = excluded.main_track_ids,
          decided_at = excluded.decided_at,
          bonus_places = excluded.bonus_places, bonus_disc = excluded.bonus_disc
      -- A join the user took apart stays apart: only the user joins it again.
      where album_bonus_joins.reason is distinct from 'user_apart'
      returning bonus_album_key
    )
    delete from library.album_bonus_joins joins
    using library.local_albums albums
    where albums.id = any(%(album_ids)s::bigint[]) and joins.library_id = albums.library_id
      and joins.bonus_album_key = albums.album_key and joins.source = 'musicbrainz'
      and joins.reason is distinct from 'user_apart'
      and not exists (select 1 from incoming where incoming.bonus_album_key = albums.album_key)
"""


def _store_bonus_joins(connection, outcomes, album_ids: list[int], observed: datetime) -> None:
    """The job's bonus-only join decisions (album_bonus_joins). An album stored without its decision (an album the
    user unlinked) joins nothing: its decision, or one naming it as the main album, is stored apart."""
    stored = set(album_ids)
    rows = []
    for outcome in outcomes:
        for row in outcome.get("bonus_joins") or []:
            if row["state"] == "joined" and not {row["bonus_album_id"], row["main_album_id"]} <= stored:
                row = {**row, "state": "apart", "reason": "uncertain_match", "main_album_id": None,
                       "release_mbid": None, "main_signature": None, "main_track_ids": None}
            if row["bonus_album_id"] in stored:
                rows.append(row)
    if album_ids:
        connection.execute(_STORE_BONUS_JOINS, {"rows": json.dumps(rows), "album_ids": album_ids,
                                                "observed_at": observed})


def _candidate_rows(row: Mapping[str, object], album: Mapping[str, object]) -> list[dict[str, object]]:
    """An undecided album's candidates as suggestion rows, best first, without a release the user refused."""
    count = int(album.get("local_track_count") or 0)
    kept = [item for item in album.get("candidates") or []
            if not refuses(row, {"release_group_mbid": item["release_group"]["id"]})]
    return [{"library_id": row["library_id"], "album_key": row["album_key"], "rank": rank,
             "release_group_mbid": item["release_group"]["id"], "title": _text(item["release_group"]["title"], 1024),
             "first_release_date": _date(item["release_group"].get("first_release_date")),
             "title_agrees": item["title_agreement"] in {"exact", "fuzzy"}, "tracks_agree": item["tracks_agree"],
             "track_count": count, "artist_name": _text(item["artist_name"], 1024),
             "release_track_count": item["release_track_count"] or None, "release_year": item["year"]}
            for rank, item in enumerate(kept, start=1)]


def _store_suggestions(connection, albums: list[dict[str, object]], observed: datetime) -> list[dict[str, object]]:
    """Each looked-up album's suggestion (0427, read by MusicBrainz Info) is replaced: the release group found
    for an album the user unlinked (0271's unlinks), which is never decided, the group an outcome only
    suggests (part of an edition in another order), or up to five groups compared for an album left undecided
    (musicbrainz_release_candidates); none for any other. An album not asked yet keeps its
    suggestion. An album that refuses one release only (0973) is decided as any other, but never to that one.
    Returns the outcomes to store, without those of albums that take none."""
    album_ids = sorted({int(album["local_album_id"]) for album in albums
                        if album.get("local_album_id") and album.get("diagnostic") != "budget_exhausted"})
    if not album_ids:
        return albums
    rows = {int(row["id"]): row for row in map(_row_mapping, connection.execute(
        _LOOKED_UP_ALBUMS, {"album_ids": album_ids}).fetchall())}
    refusing = {int(album["local_album_id"]) for album in albums
                if (row := rows.get(int(album.get("local_album_id") or 0))) and row["only_this_release"]
                and album.get("state") in {"release", "release_group"} and refuses(row, album)}
    unlinked = refusing | {album_id for album_id, row in rows.items()
                           if row["unlinked"] and not row["only_this_release"]}
    suggested = []
    for album in albums:
        row = rows.get(int(album.get("local_album_id") or 0))
        if row is None:
            continue
        if int(row["id"]) in unlinked and album.get("state") in {"release", "release_group"}:
            group, agreement = album.get("release_group_mbid"), album.get("title_agreement")
        else:
            group, agreement = (album.get("suggestion") or {}).get("release_group_mbid"), \
                (album.get("suggestion") or {}).get("title_agreement")
        if not group and album.get("state") == "unresolved":
            suggested.extend(_candidate_rows(row, album))
        if not group:
            continue
        tracks_agree = len((album.get("edition") or {}).get("track_pairing") or [])
        suggested.append({"library_id": row["library_id"], "album_key": row["album_key"], "rank": 1,
                          "release_group_mbid": group,
                          "title_agrees": agreement in {"exact", "fuzzy"}, "tracks_agree": tracks_agree,
                          "track_count": max(int(album.get("local_track_count") or 0), tracks_agree)})
    connection.execute(_CLEAR_SUGGESTIONS, {"album_ids": album_ids})
    named = {row["release_group_mbid"]: row for row in suggested if "title" in row}
    if named:
        connection.execute(_INSERT_NAMED_GROUPS, {"rows": json.dumps(list(named.values())), "observed_at": observed})
    if refusing:
        # What an earlier look-up found for these songs no longer stands.
        connection.execute(_CLEAR_REFUSING_DECISIONS, {"album_ids": sorted(refusing)})
    if suggested:
        connection.execute(_INSERT_SUGGESTIONS, {"rows": json.dumps(suggested), "observed_at": observed,
                                                 "matcher_version": RELEASE_MATCHER_VERSION})
    return [album for album in albums if int(album.get("local_album_id") or 0) not in unlinked]


# A split name's album without an identity, certainly decided to a release credited to one of the artists the
# name's albums were suggested or filed under (a part separated from an album has no suggestions of its own,
# and the album it left may still hold older ones; only this lookup's decision counts): filed under that artist, as Assign artist would file it, but automatic (a manual choice wins
# and the artist's re-check keeps it, 0177's evidence method "release"); its artist suggestions end.
_FILE_SPLIT_ALBUMS_BY_RELEASE = """
    with decided as (
      select albums.library_id, albums.album_key, credited.artist_mbid, decisions.release_mbid,
             lower(btrim(local_artists.name)) is distinct from lower(btrim(remote.canonical_name)) as tag_differs
      from library.local_albums albums
      join library.local_artists local_artists
        on local_artists.library_id = albums.library_id and local_artists.id = albums.artist_id
      join library.local_artist_musicbrainz_matches matches
        on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
       and matches.state = 'per_album'
      join library.local_album_musicbrainz_releases decisions
        on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
       and decisions.state = 'release' and decisions.decision_source = 'automatic'
       and not ('artist_differs' = any(decisions.signals))
      join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
      cross join lateral (select (releases.artist_credit -> 0 ->> 'artist_mbid')::uuid as artist_mbid) credited
      join integration.musicbrainz_artists remote on remote.mbid = credited.artist_mbid
      where albums.id = any(%(album_ids)s::bigint[]) and jsonb_array_length(releases.artist_credit) = 1
        and exists (select 1 from library.local_albums named
                    where named.library_id = albums.library_id and named.artist_id = albums.artist_id
                      and (exists (select 1 from library.local_album_artist_suggestions suggestions
                                   where suggestions.library_id = named.library_id
                                     and suggestions.album_key = named.album_key
                                     and suggestions.artist_mbid = credited.artist_mbid)
                           or exists (select 1 from library.local_album_artist_identities identities
                                      where identities.library_id = named.library_id
                                        and identities.album_key = named.album_key
                                        and identities.artist_mbid = credited.artist_mbid)))
    ), filed as (
      insert into library.local_album_artist_identities (
        library_id, album_key, artist_mbid, decision_source, evidence, tag_differs, matcher_version,
        created_at, updated_at)
      select library_id, album_key, artist_mbid, 'automatic',
             jsonb_build_object('method', 'release', 'release_mbid', release_mbid), tag_differs,
             %(matcher_version)s, %(observed_at)s, %(observed_at)s
      from decided
      on conflict (library_id, album_key) do nothing
      returning library_id, album_key
    )
    delete from library.local_album_artist_suggestions suggestions using filed
    where suggestions.library_id = filed.library_id and suggestions.album_key = filed.album_key
"""

_LEASED_JOB_ALBUMS = """
    select albums.id
    from ops.metadata_enrichment_jobs job
    join library.local_albums albums on albums.library_id = job.library_id and """ + _job_albums_sql("job") + """
    where job.id = %(job_id)s and job.state = 'leased' and job.lease_owner = %(worker_id)s
"""
# The looked-up albums whose release is certain, in exact order and credited to one artist, while their own artist
# has no MusicBrainz match: that credit is the album's identity, never its artist's (two albums decide an artist).
_CERTAIN_ALBUM_CREDITS = """
    select albums.library_id, albums.album_key, albums.title, releases.title as release_title,
           credited.artist_mbid::text as artist_mbid, remote.canonical_name, decisions.release_mbid::text as release_mbid,
           releases.artist_credit -> 0 ->> 'name' as credited_name,
           coalesce(nullif(btrim(albums.metadata ->> 'album_artist'), ''), local_artists.name) as local_name
    from library.local_albums albums
    join library.local_album_musicbrainz_releases decisions
      on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
     and decisions.state = 'release' and decisions.decision_source = 'automatic'
     and decisions.certainty_tier is null and decisions.match_quality = 'order_exact'
    join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
    cross join lateral (select (releases.artist_credit -> 0 ->> 'artist_mbid')::uuid as artist_mbid) credited
    join integration.musicbrainz_artists remote on remote.mbid = credited.artist_mbid
    left join library.local_artists local_artists
      on local_artists.library_id = albums.library_id and local_artists.id = albums.artist_id
    left join library.local_album_artist_identities identities
      on identities.library_id = albums.library_id and identities.album_key = albums.album_key
    where albums.id = any(%(album_ids)s::bigint[]) and jsonb_array_length(releases.artist_credit) = 1
      -- With its identity stored, the album is looked up as that artist's.
      and case when identities.album_key is null then decisions.artist_mbid is null
               else identities.decision_source = 'automatic' and identities.evidence ? 'certain_album' end
"""
# An album no longer certain, or certain of another artist, loses or changes what its release gave it; an identity
# chosen by hand or found by the artist's own check is never touched. ``tag_differs`` would show the artist's name in
# place of the tag at once: left false, another name is shown and written only as the change the Edits Queue lists.
_REPLACE_CERTAIN_ALBUM_ARTISTS = """
    with wanted as (
      select * from jsonb_to_recordset(%(rows)s::jsonb)
        as rows(library_id bigint, album_key text, artist_mbid uuid, release_mbid uuid)
    ), removed as (
      delete from library.local_album_artist_identities identities
      using library.local_albums albums
      where albums.id = any(%(album_ids)s::bigint[])
        and identities.library_id = albums.library_id and identities.album_key = albums.album_key
        and identities.decision_source = 'automatic' and identities.evidence ? 'certain_album'
        and not exists (select 1 from wanted where wanted.library_id = identities.library_id
                                               and wanted.album_key = identities.album_key)
    )
    insert into library.local_album_artist_identities as identities (
      library_id, album_key, artist_mbid, decision_source, evidence, tag_differs, matcher_version, created_at, updated_at)
    select library_id, album_key, artist_mbid, 'automatic',
           jsonb_build_object('method', 'release', 'release_mbid', release_mbid, 'certain_album', true), false,
           %(matcher_version)s, %(observed_at)s, %(observed_at)s
    from wanted
    on conflict (library_id, album_key) do update
    set artist_mbid = excluded.artist_mbid, evidence = excluded.evidence,
        matcher_version = excluded.matcher_version, updated_at = excluded.updated_at
    where identities.decision_source = 'automatic' and identities.evidence ? 'certain_album'
      and (identities.artist_mbid, identities.evidence) is distinct from (excluded.artist_mbid, excluded.evidence)
"""


def names_album_artist(row: dict[str, object]) -> bool:
    """Whether a certain album's one credited artist is the album's own: a real artist, on a release titled as the
    album is, and not one of several the album's tag joins ("Ada North & Fen Ash" keeps both names)."""
    if str(row["artist_mbid"]) in SPECIAL_PURPOSE_ARTISTS:
        return False
    names = {fold(row.get(key)) for key in ("canonical_name", "credited_name")} - {""}
    if fold(row.get("local_name")) not in names and names & {
            fold(part) for part in collaboration_participants(row.get("local_name"))}:
        return False
    return title_agreement(row.get("title"), row.get("release_title"), tuple(
        str(row[key]) for key in ("local_name", "canonical_name") if row.get(key))) is not None


def _store_certain_album_artists(connection, album_ids: list[int], observed: datetime) -> None:
    """The looked-up albums' own artist identities from their certain releases: two keyed statements."""
    found = [_row_mapping(row) for row in connection.execute(_CERTAIN_ALBUM_CREDITS, {"album_ids": album_ids}).fetchall()]
    rows = [{key: row[key] for key in ("library_id", "album_key", "artist_mbid", "release_mbid")}
            for row in found if names_album_artist(row)]
    connection.execute(_REPLACE_CERTAIN_ALBUM_ARTISTS, {
        "rows": json.dumps(rows), "album_ids": album_ids, "observed_at": observed,
        "matcher_version": RELEASE_MATCHER_VERSION})


_LOOKED_UP_ALBUMS = """
    select albums.id, albums.library_id, albums.album_key, unlinks.album_key is not null as unlinked,
           coalesce(unlinks.only_this_release, false) as only_this_release, unlinks.unlinked_release_group_mbid,
           unlinks.unlinked_release_mbid
    from library.local_albums albums
    left join library.local_album_release_unlinks unlinks
      on unlinks.library_id = albums.library_id and unlinks.album_key = albums.album_key
    where albums.id = any(%(album_ids)s::bigint[])
"""
_CLEAR_SUGGESTIONS = """
    delete from library.local_album_musicbrainz_release_suggestions suggestions
    using library.local_albums albums
    where albums.id = any(%(album_ids)s::bigint[])
      and suggestions.library_id = albums.library_id and suggestions.album_key = albums.album_key
"""
_CLEAR_REFUSING_DECISIONS = """
    delete from library.local_album_musicbrainz_releases decided
    using library.local_albums albums
    where albums.id = any(%(album_ids)s::bigint[])
      and decided.library_id = albums.library_id and decided.album_key = albums.album_key
      and decided.decision_source = 'automatic'
"""
# A candidate's group as the look-up named it; what a full look-up stored of it stays.
_INSERT_NAMED_GROUPS = """
    insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)
    select rows.release_group_mbid, coalesce(rows.title, '[untitled]'), rows.first_release_date, %(observed_at)s
    from jsonb_to_recordset(%(rows)s::jsonb) as rows(release_group_mbid uuid, title text, first_release_date text)
    on conflict (mbid) do nothing
"""
_INSERT_SUGGESTIONS = """
    insert into library.local_album_musicbrainz_release_suggestions (
      library_id, album_key, rank, release_group_mbid, title_agrees, tracks_agree, track_count, artist_name,
      release_track_count, release_year, matcher_version, observed_at)
    select rows.library_id, rows.album_key, rows.rank, groups.mbid, rows.title_agrees, rows.tracks_agree,
           rows.track_count, rows.artist_name, rows.release_track_count, rows.release_year, %(matcher_version)s,
           %(observed_at)s
    from jsonb_to_recordset(%(rows)s::jsonb) as rows(
      library_id bigint, album_key text, rank smallint, release_group_mbid uuid, title_agrees boolean,
      tracks_agree integer, track_count integer, artist_name text, release_track_count integer, release_year smallint)
    join integration.musicbrainz_release_groups groups on groups.mbid = rows.release_group_mbid
"""


def _store_leftovers(connection, albums: list[dict[str, object]], observed: datetime) -> tuple[str, ...]:
    """Each album's song sets its release lacks (LOCAL EXTRAS, 0288), in the album rows'
    transaction: an album outcome without ``leftovers`` keeps its stored sets, an empty list
    clears them. Returns the album keys whose sets changed."""
    given = {int(album["local_album_id"]): [{"observed_at": observed, **entry} for entry in album["leftovers"]]
             for album in albums if album.get("local_album_id") and album.get("leftovers") is not None}
    if not given:
        return ()
    by_library: dict[int, dict[str, object]] = {}
    for row in connection.execute(_ALBUM_KEYS_BY_ID, {"album_ids": sorted(given)}).fetchall():
        row = _row_mapping(row)
        by_library.setdefault(int(row["library_id"]), {})[row["album_key"]] = given[int(row["id"])]
    changed: list[str] = []
    for library_id, leftovers in by_library.items():
        changed.extend(write_album_leftovers(connection, library_id, leftovers))
    return tuple(changed)


_ALBUM_KEYS_BY_ID = """
    select id, library_id, album_key from library.local_albums where id = any(%(album_ids)s::bigint[])
"""


# _ENQUEUE_ALBUMS for artists the caller names, whatever their albums' decisions: without its reads of the library.
_ENQUEUE_ARTISTS = _active_library_cte() + """
    , inserted as (
      insert into ops.metadata_enrichment_jobs (
        library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at,
        created_at, updated_at)
      select artists.library_id, artists.id, 'artist', %(job_kind)s, %(reason)s, 'queued',
             %(observed_at)s, %(observed_at)s, %(observed_at)s
      from active_library
      join library.local_artists artists on artists.library_id = active_library.library_id
      left join library.local_artist_musicbrainz_matches matches
        on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
      where artists.id = any(%(local_artist_ids)s::bigint[])
        and """ + _ARTIST_WITH_IDENTITY_SQL + """
      on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
      do nothing
      returning 1
    )
    select count(*)::integer as enqueued from inserted;
"""


def enqueue_artists(connection, local_artist_ids: list[int], *, reason: str, observed_at: datetime) -> int:
    """Queue the artists' albums to be compared, in the caller's transaction: one statement, one job for each artist
    with an identity that has none waiting."""
    return int(_row_mapping(connection.execute(_ENQUEUE_ARTISTS, _enqueue_params(
        reason=reason, observed_at=observed_at, force=True, local_artist_ids=local_artist_ids)).fetchone())
        .get("enqueued") or 0)


def _enqueue_params(*, reason: str, observed_at: datetime, force: bool,
                    local_artist_ids: list[int] | None, weekly: bool = False) -> dict[str, object]:
    return {"reason": _bounded_text(reason, 128, required=True), "observed_at": _aware_utc(observed_at),
            "job_kind": JOB_KIND, "matcher_version": RELEASE_MATCHER_VERSION, "force": bool(force),
            "weekly": bool(weekly),
            "recheck_all_before": last_scoped("all"), "recheck_uncertain_before": last_scoped("uncertain"),
            "recheck_parts_before": last_scoped("parts"),
            "local_artist_ids": None if local_artist_ids is None else [_positive_id(i) for i in local_artist_ids]}


# The one-time original-year repair (0289). Its row is started once, counting the library's
# automatic album decisions; a completed row is the marker that it never runs again.
_START_YEAR_REPAIR = _active_library_cte() + """
    insert into library.musicbrainz_original_year_repair (library_id, total_decisions, started_at)
    select active_library.library_id,
           (select count(*) from library.local_album_musicbrainz_releases decision
            where decision.library_id = active_library.library_id and decision.decision_source = 'automatic'),
           %(observed_at)s
    from active_library
    where not exists (select 1 from library.musicbrainz_original_year_repair repair
                      where repair.library_id = active_library.library_id)
    on conflict (library_id) do nothing
"""

# The repair's row, locked: one batch at a time, whichever worker runs it.
_CLAIM_YEAR_REPAIR = _active_library_cte() + """
    select repair.library_id, repair.after_album_key, repair.completed_at
    from library.musicbrainz_original_year_repair repair
    join active_library on active_library.library_id = repair.library_id
    for update of repair
"""

# The next keyed batch of automatic decisions, with what the year rule reads.
_YEAR_REPAIR_BATCH = """
    select decision.library_id, decision.album_key, albums.id as album_id, albums.title as album_title,
           albums.artist_id as local_artist_id, decision.state, decision.disc_position, decision.signals,
           decision.release_group_mbid, decision.release_mbid,
           -- The library owner kept an edit against this match in Problematic Files: never touched here.
           exists (select 1 from library.local_album_tag_exceptions kept
                   where kept.library_id = decision.library_id and kept.album_key = decision.album_key) as kept,
           releases.status as release_status, releases.media as release_media,
           album_tracks.track_titles, album_tracks.mixed_discs,
           decision.original_year, decision.edition_year, decision.edition_kind,
           groups.title as group_title, groups.secondary_types, groups.first_release_date,
           releases.title as release_title, releases.release_date, releases.disambiguation as release_disambiguation
    from library.local_album_musicbrainz_releases decision
    join library.local_albums albums
      on albums.library_id = decision.library_id and albums.album_key = decision.album_key
    -- Its track titles, and whether untagged tracks sit beside a tagged disc (their own disc 0).
    cross join lateral (
      select array_agg(tracks.title) as track_titles,
             bool_or(coalesce(tracks.disc_number, 0) = 0) and bool_or(coalesce(tracks.disc_number, 0) > 0)
               as mixed_discs
      from library.local_tracks tracks
      where tracks.library_id = albums.library_id and tracks.album_id = albums.id
    ) album_tracks
    left join integration.musicbrainz_release_groups groups on groups.mbid = decision.release_group_mbid
    left join integration.musicbrainz_releases releases
      on releases.mbid = decision.release_mbid and decision.state = 'release'
    where decision.library_id = %(library_id)s and decision.decision_source = 'automatic'
      and (%(after)s::text is null or decision.album_key > %(after)s::text)
    order by decision.album_key
    limit %(limit)s
    for update of decision
"""

_STORE_REPAIRED_YEARS = """
    update library.local_album_musicbrainz_releases decision
    set original_year = rows.original_year, edition_year = rows.edition_year, edition_kind = rows.edition_kind
    from jsonb_to_recordset(%(rows)s::jsonb) as rows(
      library_id bigint, album_key text, original_year smallint, edition_year smallint, edition_kind text)
    where decision.library_id = rows.library_id and decision.album_key = rows.album_key
      and decision.decision_source = 'automatic'
"""

_ADVANCE_YEAR_REPAIR = """
    update library.musicbrainz_original_year_repair
    set checked_decisions = checked_decisions + %(checked)s, repaired_decisions = repaired_decisions + %(repaired)s,
        requeued_decisions = requeued_decisions + %(requeued)s,
        after_album_key = %(after)s, completed_at = case when %(completed)s then %(observed_at)s end
    where library_id = %(library_id)s
    returning total_decisions, checked_decisions, repaired_decisions, requeued_decisions, completed_at
"""


# Years only: a manual decision's state, release ids and source are never touched here.
_STORE_MANUAL_YEARS = """
    update library.local_album_musicbrainz_releases decision
    set original_year = rows.original_year, edition_year = rows.edition_year, edition_kind = rows.edition_kind
    from jsonb_to_recordset(%(rows)s::jsonb) as rows(
      library_id bigint, album_key text, original_year smallint, edition_year smallint, edition_kind text)
    where decision.library_id = rows.library_id and decision.album_key = rows.album_key
      and decision.decision_source = 'manual'
      and (decision.original_year, decision.edition_year, decision.edition_kind)
          is distinct from (rows.original_year, rows.edition_year, rows.edition_kind)
"""


# The batch's original-year proposals for Edits Queue: one where the tag year differs from the
# decision's original year, none otherwise. Other fields' proposals are never touched here.
_REPLACE_YEAR_PROPOSALS = """
    with batch as (
      select albums.library_id, albums.album_key, albums.release_year, decision.original_year,
             decision.release_group_mbid, decision.release_mbid
      from library.local_albums albums
      join library.local_album_musicbrainz_releases decision
        on decision.library_id = albums.library_id and decision.album_key = albums.album_key
      where albums.id = any(%(album_ids)s::bigint[])
    ), wanted as (
      select library_id, album_key, coalesce(release_year::text, '') as current_value,
             original_year::text as proposed_value, release_group_mbid, release_mbid
      from batch
      where original_year is not null and release_year is distinct from original_year
    ), stale as (
      delete from library.local_album_musicbrainz_proposals proposal
      using batch
      where proposal.library_id = batch.library_id and proposal.album_key = batch.album_key
        and proposal.field = 'year'
        and not exists (select 1 from wanted where wanted.library_id = proposal.library_id
                                               and wanted.album_key = proposal.album_key)
      returning 1
    )
    insert into library.local_album_musicbrainz_proposals (
      library_id, album_key, field, disc_number, track_number, current_value, proposed_value, kind,
      release_group_mbid, release_mbid, observed_at)
    select library_id, album_key, 'year', 0, 0, current_value, proposed_value, 'original_year',
           release_group_mbid, release_mbid, %(observed_at)s
    from wanted
    on conflict (library_id, album_key, field, disc_number, track_number) do update
    set current_value = excluded.current_value, proposed_value = excluded.proposed_value, kind = excluded.kind,
        release_group_mbid = excluded.release_group_mbid, release_mbid = excluded.release_mbid,
        observed_at = excluded.observed_at
    where (library.local_album_musicbrainz_proposals.current_value,
           library.local_album_musicbrainz_proposals.proposed_value,
           library.local_album_musicbrainz_proposals.kind)
          is distinct from (excluded.current_value, excluded.proposed_value, excluded.kind)
"""


def _upsert_group_sql(*, with_credit: bool = False) -> str:
    """``with_credit`` also stores ``artist_credit``; without it a stored credit stays."""
    column, value, update = ("artist_credit, ", "%(artist_credit)s::jsonb, ", "artist_credit = excluded.artist_credit, ") \
        if with_credit else ("", "", "")
    return f"""
    insert into integration.musicbrainz_release_groups (
      mbid, title, primary_type, secondary_types, first_release_date, disambiguation, genres, tags,
      {column}refreshed_at, created_at, updated_at)
    values (%(mbid)s::uuid, %(title)s, %(primary_type)s, %(secondary_types)s::text[], %(first_release_date)s,
            %(disambiguation)s, %(genres)s::jsonb, %(tags)s::jsonb,
            {value}%(observed_at)s, %(observed_at)s, %(observed_at)s)
    on conflict (mbid) do update
    set title = excluded.title, primary_type = excluded.primary_type, secondary_types = excluded.secondary_types,
        first_release_date = excluded.first_release_date, disambiguation = excluded.disambiguation,
        genres = excluded.genres, tags = coalesce(excluded.tags, integration.musicbrainz_release_groups.tags),
        {update}refreshed_at = excluded.refreshed_at, updated_at = excluded.updated_at;
"""


_UPSERT_GROUP = _upsert_group_sql()
_UPSERT_GROUP_WITH_CREDIT = _upsert_group_sql(with_credit=True)

_UPSERT_SERIES = """
    insert into integration.musicbrainz_series (mbid, name, series_type, disambiguation, refreshed_at, created_at,
                                                updated_at)
    select rows.mbid, rows.name, rows.type, rows.disambiguation, %(observed_at)s, %(observed_at)s, %(observed_at)s
    from jsonb_to_recordset(%(series)s::jsonb) as rows(mbid uuid, name text, type text, disambiguation text)
    on conflict (mbid) do update
    set name = excluded.name, series_type = excluded.series_type, disambiguation = excluded.disambiguation,
        refreshed_at = excluded.refreshed_at, updated_at = excluded.updated_at;
"""

# The job's local artist renamed to its MusicBrainz name (matcher 12): one row per local artist, changed
# only when its values change (each change marks the artist's albums for the corrections refresh).
# -- depends on: 0443_add_musicbrainz_artist_renames.sql
_UPSERT_ARTIST_RENAME = """
    insert into library.local_artist_musicbrainz_renames (
      library_id, local_artist_id, local_name, credit_name, artist_mbid, confirmed_by_album_key,
      matcher_version, observed_at)
    select jobs.library_id, jobs.local_artist_id, %(local_name)s, %(credit_name)s, %(artist_mbid)s::uuid,
           albums.album_key, %(matcher_version)s, %(observed_at)s
    from ops.metadata_enrichment_jobs jobs
    join library.local_albums albums on albums.library_id = jobs.library_id and albums.id = %(album_id)s
    where jobs.id = %(job_id)s and jobs.local_artist_id is not null
    on conflict (library_id, local_artist_id) do update
    set local_name = excluded.local_name, credit_name = excluded.credit_name, artist_mbid = excluded.artist_mbid,
        confirmed_by_album_key = excluded.confirmed_by_album_key, matcher_version = excluded.matcher_version,
        observed_at = excluded.observed_at
    where (library.local_artist_musicbrainz_renames.local_name, library.local_artist_musicbrainz_renames.credit_name,
           library.local_artist_musicbrainz_renames.artist_mbid,
           library.local_artist_musicbrainz_renames.confirmed_by_album_key)
          is distinct from (excluded.local_name, excluded.credit_name, excluded.artist_mbid,
                            excluded.confirmed_by_album_key)
"""
# -- depends on: 0443_add_musicbrainz_artist_renames.sql
_DELETE_ARTIST_RENAME = """
    delete from library.local_artist_musicbrainz_renames renames
    using ops.metadata_enrichment_jobs jobs
    where jobs.id = %(job_id)s and renames.library_id = jobs.library_id
      and renames.local_artist_id = jobs.local_artist_id
"""


# The albums a rename covers: every album of the job's local artist, decided or not, except one already
# tagged with the credited name. An unchanged album keeps its row (no mark); one that leaves the list loses
# it. Keyed by the artist's albums.
# -- depends on: 0443_add_musicbrainz_artist_renames.sql
_UPSERT_ARTIST_RENAME_ALBUMS = """
    with listed as (
      select albums.library_id, albums.album_key, jobs.local_artist_id
      from ops.metadata_enrichment_jobs jobs
      join library.local_albums albums
        on albums.library_id = jobs.library_id and albums.artist_id = jobs.local_artist_id
      where jobs.id = %(job_id)s and jobs.local_artist_id is not null
        and lower(btrim(coalesce(albums.metadata ->> 'album_artist', ''))) <> lower(btrim(%(credit_name)s))
    ), gone as (
      delete from library.local_album_musicbrainz_artist_renames renames
      using ops.metadata_enrichment_jobs jobs
      where jobs.id = %(job_id)s and renames.library_id = jobs.library_id
        and renames.local_artist_id = jobs.local_artist_id
        and not exists (select 1 from listed where listed.library_id = renames.library_id
                                               and listed.album_key = renames.album_key)
    )
    insert into library.local_album_musicbrainz_artist_renames (library_id, album_key, local_artist_id)
    select library_id, album_key, local_artist_id from listed
    on conflict (library_id, album_key) do update set local_artist_id = excluded.local_artist_id
    where library.local_album_musicbrainz_artist_renames.local_artist_id <> excluded.local_artist_id
"""


def _store_artist_rename(connection, job_id: int, rename: dict[str, object] | None, observed: datetime) -> None:
    """Store the job's artist rename and the albums it covers (the artist row first), or drop it when the
    rename no longer holds (its album list goes with it)."""
    if not rename:
        connection.execute(_DELETE_ARTIST_RENAME, {"job_id": _positive_id(job_id)})
        return
    connection.execute(_UPSERT_ARTIST_RENAME, {
        "job_id": _positive_id(job_id), "album_id": int(rename["confirmed_by_album_id"]),
        "local_name": _bounded_text(rename["local_name"], 512, required=True),
        "credit_name": _bounded_text(rename["credit_name"], 512, required=True),
        "artist_mbid": str(rename["artist_mbid"]), "matcher_version": RELEASE_MATCHER_VERSION,
        "observed_at": observed})
    connection.execute(_UPSERT_ARTIST_RENAME_ALBUMS, {
        "job_id": _positive_id(job_id), "credit_name": _bounded_text(rename["credit_name"], 512, required=True)})


# Albums of the job's library decided to one box set on their own disc numbers (matcher 12): two or more
# holding disjoint discs are its parts, each marked with the box position of its first local disc (0442);
# otherwise plain release decisions. Read and written by the release index, per box just stored.
_MARK_BOXSET_PARTS = """
    with parts as (
      select decisions.library_id, decisions.album_key, decisions.release_mbid,
             array(select distinct (entry ->> 'disc_number')::integer
                   from jsonb_array_elements(decisions.track_pairing) entry
                   where entry ? 'disc_number') as discs
      from library.local_album_musicbrainz_releases decisions
      join ops.metadata_enrichment_jobs jobs on jobs.id = %(job_id)s and jobs.library_id = decisions.library_id
      where decisions.release_mbid = any(%(boxes)s::uuid[]) and decisions.state = 'release'
        and decisions.decision_source = 'automatic' and 'box_set_discs' = any(decisions.signals)
    ), boxes as (
      select parts.library_id, parts.release_mbid, count(distinct parts.album_key) >= 2
             and count(disc) = count(distinct disc) as joined
      from parts cross join unnest(parts.discs) disc
      group by parts.library_id, parts.release_mbid
    ), marked as (
      select parts.library_id, parts.album_key,
             case when boxes.joined then 'boxset_part_of_local_albums' end as diagnostic,
             case when boxes.joined then (select min(disc) from unnest(parts.discs) disc) end as disc_position
      from parts join boxes using (library_id, release_mbid)
    )
    update library.local_album_musicbrainz_releases decisions
    set diagnostic = marked.diagnostic, disc_position = marked.disc_position
    from marked
    where decisions.library_id = marked.library_id and decisions.album_key = marked.album_key
      and (decisions.diagnostic, decisions.disc_position) is distinct from (marked.diagnostic, marked.disc_position)
"""


_UPSERT_RELEASE = """
    insert into integration.musicbrainz_releases (
      mbid, release_group_mbid, title, release_date, country, barcode, status, disambiguation, artist_credit, media,
      refreshed_at, created_at, updated_at)
    values (%(mbid)s::uuid, %(release_group_mbid)s::uuid, %(title)s, %(release_date)s, %(country)s, %(barcode)s,
            %(status)s, %(disambiguation)s, %(artist_credit)s::jsonb, %(media)s::jsonb, %(observed_at)s,
            %(observed_at)s, %(observed_at)s)
    on conflict (mbid) do update
    set release_group_mbid = coalesce(excluded.release_group_mbid, integration.musicbrainz_releases.release_group_mbid),
        title = excluded.title, release_date = excluded.release_date, country = excluded.country,
        barcode = excluded.barcode, status = excluded.status, disambiguation = excluded.disambiguation,
        artist_credit = excluded.artist_credit, media = excluded.media, refreshed_at = excluded.refreshed_at,
        updated_at = excluded.updated_at;
"""

# The release or release group an album holds stays where the job's requests ended before it was compared whole
# (settle_waiting): only when it was asked, and whether the next job asks it first, are stored. kept: {album id: mark}.
_KEEP_RELEASES = _active_library_cte() + """
    , job as (
      select jobs.library_id, jobs.local_artist_id, jobs.local_album_id, jobs.target_kind
      from ops.metadata_enrichment_jobs jobs
      join active_library on active_library.library_id = jobs.library_id
      where jobs.id = %(job_id)s and jobs.job_kind = %(job_kind)s and jobs.state = 'leased'
        and jobs.lease_owner = %(worker_id)s
    )
    update library.local_album_musicbrainz_releases decision
    set signals = array_append(array(select signal from unnest(decision.signals) signal
                                     where signal <> all(array['""" + ASKED_AGAIN + """', '""" + ASKED_FIRST + """'])), kept.mark),
        matcher_version = %(matcher_version)s, observed_at = %(observed_at)s, updated_at = %(observed_at)s
    from job
    cross join jsonb_each_text(%(kept)s::jsonb) as kept(album_id, mark)
    join library.local_albums albums on albums.library_id = job.library_id and albums.id = kept.album_id::bigint
     and """ + _job_albums_sql("job") + """
    where decision.library_id = albums.library_id and decision.album_key = albums.album_key
      and decision.state in ('release', 'release_group') and decision.decision_source = 'automatic'
"""

# Rows only for the leased job's own artist's albums; the artist MBID must be stored (a
# per-album identity or the accepted match), else the album keeps no artist link.
_REPLACE_ALBUMS = _active_library_cte() + """
    , job as (
      select jobs.library_id, jobs.local_artist_id, jobs.local_album_id, jobs.target_kind
      from ops.metadata_enrichment_jobs jobs
      join active_library on active_library.library_id = jobs.library_id
      where jobs.id = %(job_id)s and jobs.job_kind = %(job_kind)s and jobs.state = 'leased'
        and jobs.lease_owner = %(worker_id)s
    ), incoming as (
      select albums.library_id, albums.album_key, rows.*
      from job
      cross join jsonb_to_recordset(%(rows)s::jsonb) as rows(
        local_album_id bigint, state text, artist_mbid uuid, release_group_mbid uuid, release_mbid uuid,
        original_release_mbid uuid, disc_position integer, diagnostic text, main_disc_count integer,
        main_disc_source text, track_artists jsonb, track_sections jsonb, disc_names jsonb, artist_names jsonb,
        signals text[],
        discogs_section_first_failed_at timestamptz, discogs_section_retry_at timestamptz,
        match_quality text, track_pairing jsonb, unpaired_release_positions jsonb, track_order_cause text, file_runs jsonb,
        no_matching_edition boolean, track_order_differs boolean,
        original_year smallint, edition_year smallint, edition_kind text, certainty_tier text,
        uncertain_evidence text[], edition_placement text, edition_own_tracks jsonb)
      join library.local_albums albums
        on albums.library_id = job.library_id and """ + _job_albums_sql("job") + """
       and albums.id = rows.local_album_id
      where not exists (select 1 from library.local_album_release_unlinks unlinks
                        where unlinks.library_id = albums.library_id and unlinks.album_key = albums.album_key
                          and case when unlinks.only_this_release then """ + refused_sql("unlinks", "rows") + """
                              else true end)
    ), stored as (
      insert into library.local_album_musicbrainz_releases (
        library_id, album_key, state, artist_mbid, release_group_mbid, release_mbid, original_release_mbid,
        disc_position, diagnostic, main_disc_count, main_disc_source, track_artists, track_sections, disc_names,
        artist_names, signals, discogs_section_attempts, discogs_section_first_failed_at, discogs_section_retry_at,
        match_quality, track_pairing, unpaired_release_positions, track_order_cause, file_runs, no_matching_edition,
        track_order_differs, original_year,
        edition_year, edition_kind, certainty_tier, uncertain_evidence, edition_placement, edition_own_tracks,
        decision_source, matcher_version, observed_at, created_at, updated_at)
      select incoming.library_id, incoming.album_key, incoming.state,
             (select mbid from integration.musicbrainz_artists where mbid = incoming.artist_mbid),
             incoming.release_group_mbid, incoming.release_mbid, incoming.original_release_mbid,
             incoming.disc_position, incoming.diagnostic, incoming.main_disc_count, incoming.main_disc_source,
             coalesce(incoming.track_artists, '[]'::jsonb), coalesce(incoming.track_sections, '[]'::jsonb),
             coalesce(incoming.disc_names, '[]'::jsonb), coalesce(incoming.artist_names, '[]'::jsonb),
             coalesce(incoming.signals, '{}'::text[]),
             case when incoming.discogs_section_first_failed_at is null then 0 else 1 end,
             incoming.discogs_section_first_failed_at, incoming.discogs_section_retry_at,
             incoming.match_quality, coalesce(incoming.track_pairing, '[]'::jsonb),
             coalesce(incoming.unpaired_release_positions, '[]'::jsonb), incoming.track_order_cause,
             coalesce(incoming.file_runs, '[]'::jsonb), coalesce(incoming.no_matching_edition, false),
             coalesce(incoming.track_order_differs, false), incoming.original_year, incoming.edition_year,
             incoming.edition_kind, incoming.certainty_tier, incoming.uncertain_evidence,
             incoming.edition_placement, coalesce(incoming.edition_own_tracks, '[]'::jsonb), 'automatic',
             %(matcher_version)s, %(observed_at)s, %(observed_at)s, %(observed_at)s
      from incoming
      on conflict (library_id, album_key) do update
      set state = excluded.state, artist_mbid = excluded.artist_mbid,
          release_group_mbid = excluded.release_group_mbid, release_mbid = excluded.release_mbid,
          original_release_mbid = excluded.original_release_mbid, disc_position = excluded.disc_position,
          diagnostic = excluded.diagnostic, main_disc_count = excluded.main_disc_count,
          main_disc_source = excluded.main_disc_source, track_artists = excluded.track_artists,
          -- Discogs did not answer: the same release keeps the headings it had.
          track_sections = case
            when excluded.discogs_section_attempts > 0
             and library.local_album_musicbrainz_releases.release_mbid = excluded.release_mbid
            then library.local_album_musicbrainz_releases.track_sections else excluded.track_sections end,
          disc_names = excluded.disc_names, artist_names = excluded.artist_names,
          discogs_section_attempts = excluded.discogs_section_attempts,
          discogs_section_first_failed_at = excluded.discogs_section_first_failed_at,
          discogs_section_retry_at = excluded.discogs_section_retry_at,
          match_quality = excluded.match_quality, track_pairing = excluded.track_pairing,
          unpaired_release_positions = excluded.unpaired_release_positions,
          track_order_cause = excluded.track_order_cause, file_runs = excluded.file_runs, no_matching_edition = excluded.no_matching_edition,
          track_order_differs = excluded.track_order_differs, original_year = excluded.original_year,
          edition_year = excluded.edition_year, edition_kind = excluded.edition_kind,
          certainty_tier = excluded.certainty_tier, uncertain_evidence = excluded.uncertain_evidence,
          edition_placement = excluded.edition_placement, edition_own_tracks = excluded.edition_own_tracks,
          signals = excluded.signals, matcher_version = excluded.matcher_version,
          observed_at = excluded.observed_at, updated_at = excluded.updated_at
      where library.local_album_musicbrainz_releases.decision_source <> 'manual'
      returning library_id, album_key, state, release_group_mbid, release_mbid, disc_position, diagnostic,
                no_matching_edition, signals
    ), wanted as (
      -- "MusicBrainz has no info" (S5): no release of the artist has this album's title; or its
      -- release lists a heading as a track; or no edition of its release matches the files, or a
      -- release has the album's title but other tracks (never matched). A manual decision is never
      -- stored here, so it never raises a flag.
      select library_id, album_key, release_group_mbid,
             case when release_group_mbid is null and diagnostic = 'no_title_match' then 'missing_from_musicbrainz'
                  when diagnostic = 'musicbrainz_tracklist_malformed' then diagnostic
                  when no_matching_edition or diagnostic = 'tracks_differ' then 'musicbrainz_no_matching_edition'
                  -- A partial copy: the files hold part of the decided edition, in order.
                  when state = 'release' and 'partial_copy' = any(signals) then 'musicbrainz_incomplete'
             end as reason
      from stored
    ), flagged as (
      insert into library.musicbrainz_contribution_flags (
        library_id, target_kind, album_key, source, reason, created_at, updated_at)
      select library_id, 'album', album_key, 'automatic', reason, %(observed_at)s, %(observed_at)s
      from wanted where reason is not null
      on conflict (library_id, album_key, source, reason) where target_kind = 'album' do nothing
      returning 1
    ), cleared as (
      -- One flag per reason: the matcher clears only its own reasons the album no longer has, once
      -- the album resolves or another of its reasons replaces it; an album still unresolved keeps
      -- its flag, except "no matching edition", which describes a kept release. Manual flags
      -- and other writers' automatic reasons stay.
      delete from library.musicbrainz_contribution_flags flags using wanted
      where flags.library_id = wanted.library_id and flags.album_key = wanted.album_key
        and flags.target_kind = 'album' and flags.source = 'automatic'
        and flags.reason in ('missing_from_musicbrainz', 'musicbrainz_tracklist_malformed',
                             'musicbrainz_no_matching_edition', 'musicbrainz_incomplete')
        and flags.reason is distinct from wanted.reason
        and (wanted.release_group_mbid is not null or wanted.reason is not null
             or flags.reason in ('musicbrainz_no_matching_edition', 'musicbrainz_incomplete'))
      returning 1
    ), lengths_missing as (
      -- "MBID: Remote info update needed": the decided release lists a track of the compared
      -- disc (or of every disc) without a length. Its media is the stored release's, read by primary key; a
      -- release stored without its tracks names no missing length.
      select stored.library_id, stored.album_key,
             coalesce(bool_or(tracks.track is not null
                              and coalesce((tracks.track ->> 'length')::numeric, 0) <= 0), false) as missing
      from stored
      left join integration.musicbrainz_releases releases on releases.mbid = stored.release_mbid
      left join lateral jsonb_array_elements(coalesce(releases.media, '[]'::jsonb)) media(medium)
        on stored.disc_position is null or (media.medium ->> 'position')::integer = stored.disc_position
      left join lateral jsonb_array_elements(coalesce(media.medium -> 'tracks', '[]'::jsonb)) tracks(track) on true
      where stored.state = 'release'
      group by stored.library_id, stored.album_key
    ), length_flagged as (
      insert into library.musicbrainz_contribution_flags (
        library_id, target_kind, album_key, source, reason, created_at, updated_at)
      select library_id, 'album', album_key, 'automatic', 'musicbrainz_track_length_missing',
             %(observed_at)s, %(observed_at)s
      from lengths_missing where missing
      on conflict (library_id, album_key, source, reason) where target_kind = 'album' do nothing
      returning 1
    ), length_cleared as (
      -- Cleared when the decided release has every length, or the album is no longer decided to a release.
      delete from library.musicbrainz_contribution_flags flags using stored
      where flags.library_id = stored.library_id and flags.album_key = stored.album_key
        and flags.target_kind = 'album' and flags.source = 'automatic'
        and flags.reason = 'musicbrainz_track_length_missing'
        and not exists (select 1 from lengths_missing
                        where lengths_missing.library_id = stored.library_id
                          and lengths_missing.album_key = stored.album_key and lengths_missing.missing)
      returning 1
    )
    select count(*)::integer as stored from stored;
"""


def album_track_pairing(connection: Any, *, library_id: int, album_key: str) -> dict[str, object] | None:
    """How a certainly matched album's local tracks pair with its MusicBrainz edition, for the
    data correction (S4): ``release_mbid`` (the edition), ``match_quality`` and ``pairing`` from
    (disc_number, track_number) to (release_disc, release_position), stored for every release
    decision; readers follow it when ``reordered`` and pair by position when ``order_exact``.
    ``ambiguous`` pairs nothing and goes to review. None when the album has no certain release
    or was decided before track order."""
    row = connection.execute(
        """
        select release_mbid::text as release_mbid, match_quality, track_pairing, track_order_differs
        from library.local_album_musicbrainz_releases
        where library_id = %(library_id)s and album_key = %(album_key)s and state = 'release'
          and match_quality is not null
        """,
        {"library_id": library_id, "album_key": album_key},
    ).fetchone()
    return parse_track_pairing(_row_mapping(row)) if row else None


def parse_track_pairing(row: Mapping[str, object]) -> dict[str, object] | None:
    """album_track_pairing's answer from a decision row with release_mbid, match_quality,
    track_pairing and track_order_differs (None before the album was re-checked). ``pairing`` maps
    places; ``entries`` keeps every stored entry as it is (its join and local_track_id), since files
    without track tags, or a suite's parts, can share a place or a release track."""
    if not row.get("match_quality"):
        return None
    pairing = row.get("track_pairing")
    if isinstance(pairing, str):
        pairing = json.loads(pairing)
    return {"release_mbid": row.get("release_mbid"), "match_quality": row["match_quality"],
            "track_order_differs": bool(row.get("track_order_differs")),
            "pairing": {(int(item["disc_number"]), int(item["track_number"])):
                        (int(item["release_disc"]), int(item["release_position"])) for item in pairing or []},
            "entries": [dict(item) for item in pairing or []]}
