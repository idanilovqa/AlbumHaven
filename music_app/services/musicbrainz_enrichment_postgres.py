from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any

from music_app.services.album_local_extras import EXTRA_LOCAL_TRACKS_LABEL
from music_app.services.album_one_copy import one_copy
from music_app.services.enrichment_job_leases import job_claimed, jobs_in_work
from music_app.services.filename_evidence import UNKNOWN_ARTISTS
from music_app.services.postgres_connections import pooled_connection


_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
_JOB_KIND = "musicbrainz_artist_enrichment"
# The comparison of one artist's albums with MusicBrainz releases (musicbrainz_release_identity_postgres).
ALBUM_COMPARISON_JOB_KIND = "musicbrainz_album_releases"
_OWNER_SYNC_REASON = "library_menu_sync"
# The album-evidence matcher. Automatic rows decided by an older version are
# re-checked by the next backfill (migration 0174). Version 3 adds box-set discs,
# matched siblings, Last.fm album identifiers and per-album assignment. Version 4
# gives each album the artist it certainly matches, with no margin (owner, 2026-11-08).
# Version 5 reads every release's title, partial and typo titles with their tracks,
# other scripts and code pages, and compares a split artist's undecided albums (2026-11-09).
# Version 6: albums that are certainly a release credited under another name say who the artist is where no
# album's credit names it, and a match under another spelling is settled when all its albums are certain.
MATCHER_VERSION = 6
# Local "artists" that name no artist: never matched, never a problem.
PLACEHOLDER_ARTIST_NAMES = ("various artists", "various artist", "various", "va", "v.a.", "v/a",
                             "unknown", "[unknown]", "artist unknown", *UNKNOWN_ARTISTS)
_NOT_PLACEHOLDER_ARTIST_SQL = "lower(btrim(artists.name)) <> all(%(placeholder_names)s::text[])"
# Delivery 1 enriches album artists only: an artist that owns a local album with
# tracks. Track-only artists (Various Artists or guest credits) get their
# identity from release tracklists in the album-identity delivery.
# MusicBrainz writers for one artist run one at a time. An advisory lock keeps that
# off library.local_artists, whose rows are only pinned FOR KEY SHARE: a stronger
# row lock deadlocked with scan upserts of the same artists.
_ARTIST_ENRICHMENT_LOCK_SQL = (
    "select pg_advisory_xact_lock(hashtextextended("
    "'album-haven:musicbrainz-artist:' || %(local_artist_id)s::text, 0))"
)
_MUSICBRAINZ_ENTITY_LOCK_SQL = (
    "select pg_advisory_xact_lock(hashtextextended("
    "'album-haven:musicbrainz-entity:' || %(artist_mbid)s::text, 0))"
)
# Probed per artist by index. "offset 0" keeps Postgres from turning the
# exists into a semi-join, which hashes every album and track of the library
# even when a sync batch asks about a few hundred artists.
_PRESENT_ALBUM_ARTIST_SQL = """exists (
          select 1
          from library.local_albums owned_albums
          join library.local_tracks owned_tracks
            on owned_tracks.library_id = owned_albums.library_id
           and owned_tracks.album_id = owned_albums.id
          where owned_albums.library_id = artists.library_id
            and owned_albums.artist_id = artists.id
          offset 0
        )"""
_ALBUM_SIGNALS = frozenset({"year", "track_count", "track_list", "durations"})
_MAX_ALIASES = 24
_MAX_CANDIDATES = 25
_MAX_TAGS = 64
_REVIEW_FIELDS = (
    "local_artist_id",
    "local_artist_name",
    "match_state",
    "artist_mbid",
    "canonical_name",
    "native_name",
    "country",
    "genres",
    "confidence",
    "evidence_summary",
    "unresolved_reason",
    "musicbrainz_url",
    "disambiguation",
    "artist_kind",
    "problem_occurrence_id",
    "problem_reason_code",
    "local_album_count",
    "last_checked_at",
    "last_attempt_at",
    "next_attempt_at",
)
_CANDIDATE_REVIEW_FIELDS = (
    "artist_mbid",
    "canonical_name",
    "native_name",
    "disambiguation",
    "artist_kind",
    "country",
    "confidence",
    "evidence_summary",
    "musicbrainz_url",
)


class MusicBrainzEnrichmentPostgresRepository:
    """Current-library PostgreSQL authority for artist enrichment state."""

    def __init__(
        self,
        config: Mapping[str, object],
        *,
        connect: Callable[[str], Any] | None = None,
    ) -> None:
        self._database_url = str(config.get(_DATABASE_URL_KEY) or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for MusicBrainz enrichment.")
        self._connect = connect or _connect

    def enqueue_eligible_artists(self, *, reason: str, observed_at: datetime) -> dict[str, int]:
        """Every eligible artist of the current library, in one statement (scan and startup triggers)."""
        params = {
            **_enqueue_params(reason, observed_at, retry_recent_unresolved=reason == _OWNER_SYNC_REASON),
            "after_artist_id": 0,
            "through_artist_id": _MAX_ARTIST_ID,
        }
        row = self._execute_one(_active_library_cte() + _ENQUEUE_ELIGIBLE_SQL, params)
        return {"enqueued_count": _integer(row.get("enqueued_count"))}

    def request_artist_sync(self, *, reason: str, observed_at: datetime) -> dict[str, object] | None:
        """Starts the owner's sync of the current library (one keyed row) unless one is running; its progress."""
        params = {
            "reason": _bounded_text(reason, 128, required=True),
            "retry_recent_unresolved": reason == _OWNER_SYNC_REASON,
            "observed_at": _aware_utc(observed_at),
        }
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_request_artist_sync_sql(), params)
                row = connection.execute(_read_artist_sync_sql(), params).fetchone()
        return _sync_progress(row)

    def read_artist_sync(self) -> dict[str, object]:
        """The current library's sync progress: one keyed row (none yet reads as complete)."""
        with self._connect(self._database_url) as connection:
            row = connection.execute(_read_artist_sync_sql(), {}).fetchone()
        return _sync_progress(row) or {"enqueued_count": 0, "completed": True}

    def run_artist_sync_batch(self, *, batch_size: int, observed_at: datetime) -> dict[str, object] | None:
        """Enqueues the eligible artists among the next ``batch_size`` artists (by id) of the oldest
        requested sync; its progress, or None when no sync is waiting."""
        batch = max(1, int(batch_size))
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                sync = _row_mapping(connection.execute(_NEXT_ARTIST_SYNC_SQL).fetchone())
                if not sync:
                    return None
                window = _row_mapping(connection.execute(_ARTIST_SYNC_WINDOW_SQL, {
                    "library_id": sync["library_id"], "after_artist_id": sync["next_artist_id"], "batch": batch,
                }).fetchone())
                artist_count = _integer(window.get("artist_count"))
                through_artist_id = window.get("through_artist_id") or sync["next_artist_id"]
                enqueued = 0
                if artist_count:
                    params = {
                        **_enqueue_params(sync["reason"], observed_at,
                                          retry_recent_unresolved=bool(sync["retry_recent_unresolved"])),
                        "library_id": sync["library_id"],
                        "after_artist_id": sync["next_artist_id"],
                        "through_artist_id": through_artist_id,
                    }
                    enqueued = _integer(_row_mapping(connection.execute(
                        _SYNC_LIBRARY_CTE + _ENQUEUE_ELIGIBLE_SQL, params,
                    ).fetchone()).get("enqueued_count"))
                row = connection.execute(_ADVANCE_ARTIST_SYNC_SQL, {
                    "library_id": sync["library_id"],
                    "through_artist_id": through_artist_id,
                    "enqueued": enqueued,
                    "completed": artist_count < batch,
                    "observed_at": _aware_utc(observed_at),
                }).fetchone()
        return {"library_id": sync["library_id"], **(_sync_progress(row) or {})}

    def enqueue_artist(
        self,
        *,
        local_artist_id: int,
        reason: str,
        observed_at: datetime,
    ) -> dict[str, bool]:
        params = {
            "local_artist_id": _positive_id(local_artist_id),
            "reason": _bounded_text(reason, 128, required=True),
            "observed_at": _aware_utc(observed_at),
            "job_kind": _JOB_KIND,
        }
        sql = _active_library_cte() + """
            , eligible_artist as (
              select artists.id as local_artist_id, active_library.library_id
              from active_library
              join library.local_artists artists
                on artists.library_id = active_library.library_id
               and artists.id = %(local_artist_id)s
            ), inserted as (
              insert into ops.metadata_enrichment_jobs (
                library_id, local_artist_id, target_kind, job_kind, reason,
                state, next_attempt_at, created_at, updated_at
              )
              select library_id, local_artist_id, 'artist', %(job_kind)s,
                     %(reason)s, 'queued', %(observed_at)s, %(observed_at)s,
                     %(observed_at)s
              from eligible_artist
              on conflict (library_id, local_artist_id, job_kind)
                where state in ('queued', 'leased', 'retry_wait')
              do nothing
              returning 1
            )
            select exists (select 1 from inserted) as enqueued;
        """
        return {"enqueued": bool(self._execute_one(sql, params).get("enqueued"))}

    def claim_due_job(
        self,
        *,
        worker_id: str,
        now: datetime,
        lease_duration: timedelta,
    ) -> dict[str, object] | None:
        claimed_at = _aware_utc(now)
        if not isinstance(lease_duration, timedelta) or lease_duration <= timedelta(0):
            raise ValueError("MusicBrainz lease duration must be positive.")
        params = {
            "worker_id": _bounded_text(worker_id, 128, required=True),
            "now": claimed_at,
            "lease_expires_at": claimed_at + lease_duration,
            "job_kind": _JOB_KIND,
            "in_work": jobs_in_work(),
        }
        sql = _active_library_cte() + """
            , due_job as (
              select jobs.id
              from ops.metadata_enrichment_jobs jobs
              join active_library on active_library.library_id = jobs.library_id
              where jobs.target_kind = 'artist'
                and jobs.job_kind = %(job_kind)s
                and (
                  (
                    jobs.state in ('queued', 'retry_wait')
                    and jobs.next_attempt_at <= %(now)s
                  )
                  or (
                    jobs.state = 'leased'
                    and jobs.lease_expires_at <= %(now)s
                    and not (jobs.id = any(%(in_work)s::bigint[]))
                  )
                )
              order by jobs.priority desc, jobs.next_attempt_at, jobs.id
              for update skip locked
              limit 1
            )
            update ops.metadata_enrichment_jobs jobs
            set state = 'leased',
                lease_owner = %(worker_id)s,
                lease_expires_at = %(lease_expires_at)s,
                attempt_count = jobs.attempt_count + 1,
                updated_at = %(now)s
            from due_job
            where jobs.id = due_job.id
            returning jobs.*;
        """
        job = self._execute_one(sql, params) or None
        job_claimed(job)
        return job

    def load_album_folders(self, *, job_id: int, worker_id: str) -> dict[int, list[str]]:
        """Each album of the leased job's artist: the folders holding its files, as "<root id>:
        <path under that root>" with forward slashes, for a split name's folder
        fallback. Kept apart from the artist context, which carries no file paths; this
        returns no absolute path either."""
        params = {
            "job_id": _positive_id(job_id),
            "worker_id": _bounded_text(worker_id, 128, required=True),
        }
        with self._connect(self._database_url) as connection:
            rows = connection.execute(_active_library_cte() + f"""
                select held.album_id, held.folders
                from active_library
                join ops.metadata_enrichment_jobs jobs
                  on jobs.library_id = active_library.library_id and jobs.id = %(job_id)s
                 and jobs.target_kind = 'artist' and jobs.state = 'leased' and jobs.lease_owner = %(worker_id)s
                join library.local_albums albums
                  on albums.library_id = jobs.library_id and albums.artist_id = jobs.local_artist_id
                cross join lateral ({_FOLDERS_OF_ALBUM_SQL}) held
            """, params).fetchall()
        return {int(_row_mapping(row)["album_id"]): list(_row_mapping(row)["folders"] or []) for row in rows}

    def load_artist_context(
        self,
        *,
        job_id: int,
        worker_id: str,
    ) -> dict[str, object] | None:
        # Here, not above: that module reads a module that reads this one.
        from music_app.services.album_one_copy_postgres import apply_copies, copies_sql
        from music_app.services.problematic_index import DUPLICATE_RESULTS_VERSION

        params = {
            "job_id": _positive_id(job_id),
            "worker_id": _bounded_text(worker_id, 128, required=True),
            "version": DUPLICATE_RESULTS_VERSION,
        }
        sql = _active_library_cte() + """
            select
              jobs.id as job_id,
              coalesce(folders.album_folders, '{}'::json) as album_folders,
              coalesce(copies.copies, '[]'::json) as copies,
              artists.id as local_artist_id,
              artists.name as local_name,
              coalesce(albums.album_titles, array[]::text[]) as album_titles,
              coalesce(album_evidence.albums, '[]'::json) as albums,
              coalesce(siblings.sibling_matches, '[]'::json) as sibling_matches,
              remote.canonical_name as existing_canonical_name,
              coalesce(identifiers.hinted_artist_mbids, array[]::text[])
                as hinted_artist_mbids,
              assertion.artist_mbid as existing_assertion_mbid,
              assertion.confidence as existing_assertion_confidence,
              matches.artist_mbid::text as existing_artist_mbid,
              matches.state as existing_match_state,
              coalesce(matches.decision_source = 'manual', false) as manual_decision,
              coalesce(remote.refreshed_at >= now() - interval '30 days', false)
                as projection_is_fresh
            from active_library
            join ops.metadata_enrichment_jobs jobs
              on jobs.library_id = active_library.library_id
             and jobs.id = %(job_id)s
             and jobs.target_kind = 'artist'
             and jobs.state = 'leased'
             and jobs.lease_owner = %(worker_id)s
            join library.local_artists artists
              on artists.library_id = active_library.library_id
             and artists.id = jobs.local_artist_id
            left join library.local_artist_musicbrainz_matches matches
              on matches.library_id = active_library.library_id
             and matches.local_artist_id = artists.id
            left join integration.musicbrainz_artists remote
              on remote.mbid = matches.artist_mbid
            left join lateral (
              select array_agg(distinct albums.title order by albums.title)
                as album_titles
              from library.local_albums albums
              where albums.library_id = active_library.library_id
                and albums.artist_id = artists.id
            ) albums on true
            left join lateral (
              -- Album evidence: year, and track titles and durations in order.
              select json_agg(json_build_object(
                       'id', album_rows.id, 'title', album_rows.title, 'year', album_rows.release_year,
                       'lastfm_release_mbid', album_rows.lastfm_release_mbid,
                       'tracks', album_rows.tracks,
                       'identity', album_rows.identity) order by album_rows.title) as albums
              from (
                select local_albums.id, local_albums.title, local_albums.release_year,
                       -- The album's stored artist identity, so a library owner's choice is kept and counts
                       -- as a decided neighbour.
                       (select json_build_object('mbid', identity.artist_mbid::text, 'source', identity.decision_source)
                        from library.local_album_artist_identities identity
                        where identity.library_id = local_albums.library_id
                          and identity.album_key = local_albums.album_key) as identity,
                       -- An album-level identifier counts only once its title agrees.
                       case when local_albums.evidence_source = 'lastfm.public.albums'
                            then local_albums.mbid::text end as lastfm_release_mbid,
                       coalesce(json_agg(json_build_object(
                         'id', tracks.id, 'title', tracks.title, 'duration_seconds', tracks.duration_seconds,
                         'disc_number', nullif(tracks.disc_number, 0), 'track_number', tracks.track_number)
                         order by coalesce(nullif(tracks.disc_number, 0), 1), tracks.track_number, tracks.title)
                         filter (where tracks.id is not null), '[]'::json) as tracks
                from library.local_albums local_albums
                left join library.local_tracks tracks
                  on tracks.library_id = local_albums.library_id
                 and tracks.album_id = local_albums.id
                where local_albums.library_id = active_library.library_id
                  and local_albums.artist_id = artists.id
                group by local_albums.id, local_albums.title, local_albums.release_year
                -- An album row a rescan left without tracks is no evidence.
                having count(tracks.id) > 0
              ) album_rows
            ) album_evidence on true
            left join lateral (
              -- Matched local artists under another spelling of this name ("The
              -- Devin Townsend Project", "Chick Corea"): their MBID is a candidate,
              -- still decided on this artist's own albums.
              select json_agg(json_build_object(
                       'local_artist_id', sibling_rows.id, 'name', sibling_rows.name,
                       'mbid', sibling_rows.artist_mbid, 'canonical_name', sibling_rows.canonical_name)
                     ) as sibling_matches
              from (
                select siblings.id, siblings.name, sibling_matches.artist_mbid::text as artist_mbid,
                       sibling_remote.canonical_name
                from library.local_artists siblings
                join library.local_artist_musicbrainz_matches sibling_matches
                  on sibling_matches.library_id = siblings.library_id
                 and sibling_matches.local_artist_id = siblings.id
                 and sibling_matches.state = 'matched'
                 and sibling_matches.artist_mbid is not null
                left join integration.musicbrainz_artists sibling_remote
                  on sibling_remote.mbid = sibling_matches.artist_mbid
                where siblings.library_id = active_library.library_id
                  and siblings.id <> artists.id
                  and """ + _loose_name_key_sql("siblings.name") + """ = """ + _loose_name_key_sql("artists.name") + """
                order by siblings.id
                limit 5
              ) sibling_rows
            ) siblings on true
            left join lateral (
              -- A stored local artist MBID (Last.fm) and the MusicBrainz artists the Discogs
              -- fallback led to (barcodes first) are search hints, not embedded evidence.
              select array_agg(hint order by rank) as hinted_artist_mbids
              from (
                select artists.mbid::text as hint, 0 as rank where artists.mbid is not null
                union all
                select item->>'artist_mbid', case when item->>'via' = 'barcode' then 1 else 2 end
                from library.local_artist_discogs_identities discogs
                cross join jsonb_array_elements(discogs.musicbrainz_hints) item
                where discogs.library_id = artists.library_id and discogs.local_artist_id = artists.id
              ) hints
            ) identifiers on true
            left join lateral (
              select assertions.mbid::text as artist_mbid, assertions.confidence
              from library.local_artist_mbid_assertions assertions
              where assertions.artist_id = artists.id
                and assertions.mbid is not null
                and assertions.mbid_assertion_state in ('confirmed', 'high_confidence')
              order by assertions.confidence desc nulls last,
                       assertions.observed_at desc,
                       assertions.id desc
              limit 1
            ) assertion on true
            -- With the context, in its one statement: where each album's files sit (the split name's folder
            -- fallback), and which stored copy each file is of.
            left join lateral (
              select json_object_agg(held.album_id, held.folders) as album_folders
              from library.local_albums albums
              cross join lateral (""" + _FOLDERS_OF_ALBUM_SQL + """) held
              where albums.library_id = active_library.library_id and albums.artist_id = artists.id
            ) folders on true
            left join lateral (
              select json_agg(json_build_object(
                       'id', stored.id, 'out_of_date', stored.out_of_date, 'tracks', stored.tracks)) as copies
              from (""" + copies_sql("""(
                select albums.id, albums.library_id, albums.album_key, albums.title from library.local_albums albums
                where albums.library_id = active_library.library_id and albums.artist_id = artists.id) asked""") + """) stored
            ) copies on true;
        """
        with self._connect(self._database_url) as connection:
            row = _row_mapping(connection.execute(sql, params).fetchone())
        albums = row.get("albums") or []
        folders = row.pop("album_folders", None) or {}
        apply_copies(albums, {int(stored["id"]): stored for stored in row.pop("copies", None) or []})
        for album in albums:
            album["folders"] = list(folders.get(str(album["id"])) or [])
        for album in albums:
            # An album held more than once counts each song once.
            held = one_copy(album, stored=True)
            album["tracks"] = [{key: track.get(key) for key in ("title", "duration_seconds")}
                               for track in (held if held["copies"] else album)["tracks"]]
        return row or None

    def schedule_retry(
        self,
        *,
        job_id: int,
        worker_id: str,
        classification: str,
        retry_at: datetime,
        safe_error: str,
        observed_at: datetime,
    ) -> bool:
        params = {
            "job_id": _positive_id(job_id),
            "worker_id": _bounded_text(worker_id, 128, required=True),
            "classification": _bounded_text(classification, 64, required=True),
            "retry_at": _aware_utc(retry_at),
            "safe_error": _bounded_text(safe_error, 1024, required=True),
            "observed_at": _aware_utc(observed_at),
        }
        if params["retry_at"] < params["observed_at"]:
            raise ValueError("MusicBrainz retry time cannot precede the observation time.")
        sql = _active_library_cte() + """
            update ops.metadata_enrichment_jobs jobs
            set state = 'retry_wait',
                next_attempt_at = %(retry_at)s,
                lease_owner = null,
                lease_expires_at = null,
                provider_classification = %(classification)s,
                provider_observed_at = %(observed_at)s,
                last_error = %(safe_error)s,
                updated_at = %(observed_at)s
            from active_library
            where jobs.library_id = active_library.library_id
              and jobs.id = %(job_id)s
              and jobs.target_kind = 'artist'
              and jobs.state = 'leased'
              and jobs.lease_owner = %(worker_id)s
            returning true as updated, jobs.local_artist_id;
        """
        return self._update_job_and_sync_problem(
            sql,
            params,
            provider_reason=_provider_problem_reason(params["classification"]),
            provider_context=params["safe_error"],
        )

    def complete_job(
        self,
        *,
        job_id: int,
        worker_id: str,
        state: str,
        classification: str,
        safe_error: str | None,
        observed_at: datetime,
        preserve_existing: bool,
    ) -> bool:
        terminal_state = str(state or "").strip()
        if terminal_state not in {"succeeded", "needs_review", "exhausted"}:
            raise ValueError("MusicBrainz job completion state is invalid.")
        params = {
            "job_id": _positive_id(job_id),
            "worker_id": _bounded_text(worker_id, 128, required=True),
            "state": terminal_state,
            "classification": _bounded_text(classification, 64, required=True),
            "safe_error": _bounded_text(safe_error, 1024) or None,
            "observed_at": _aware_utc(observed_at),
            "preserve_existing": bool(preserve_existing),
        }
        sql = _active_library_cte() + """
            update ops.metadata_enrichment_jobs jobs
            set state = %(state)s,
                lease_owner = null,
                lease_expires_at = null,
                provider_classification = %(classification)s,
                provider_observed_at = %(observed_at)s,
                last_error = %(safe_error)s,
                completed_at = %(observed_at)s,
                updated_at = %(observed_at)s
            from active_library
            where jobs.library_id = active_library.library_id
              and jobs.id = %(job_id)s
              and jobs.target_kind = 'artist'
              and jobs.state = 'leased'
              and jobs.lease_owner = %(worker_id)s
            returning true as updated, jobs.local_artist_id;
        """
        return self._update_job_and_sync_problem(
            sql,
            params,
            provider_reason=(
                _provider_problem_reason(params["classification"])
                if terminal_state == "exhausted"
                else None
            ),
            provider_context=params["safe_error"] or "MusicBrainz provider attempts were exhausted.",
        )

    def _update_job_and_sync_problem(
        self,
        sql: str,
        params: dict[str, object],
        *,
        provider_reason: str | None,
        provider_context: str,
    ) -> bool:
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                row = _row_mapping(connection.execute(sql, params).fetchone())
                if row.get("updated"):
                    connection.execute(_sync_problem_sql(), _problem_params(
                        local_artist_id=row.get("local_artist_id"),
                        observed_at=params["observed_at"],
                        job_id=params["job_id"],
                        provider_reason=provider_reason,
                        provider_context=provider_context,
                    ))
        return bool(row.get("updated"))

    def artist_mbids_without_details(self, mbids: list[str]) -> set[str]:
        """Those of the artists with no stored lookup or search answer (a release credit stores
        a name alone, never a sort name)."""
        with self._connect(self._database_url) as connection:
            rows = connection.execute(
                """
                select requested.mbid::text as mbid
                from unnest(%(mbids)s::uuid[]) as requested(mbid)
                left join integration.musicbrainz_artists artists on artists.mbid = requested.mbid
                where artists.sort_name is null
                """,
                {"mbids": [_mbid(mbid) for mbid in mbids]},
            ).fetchall()
        return {str(_row_mapping(row)["mbid"]) for row in rows}

    def replace_candidates(
        self,
        *,
        local_artist_id: int,
        candidates: list[dict[str, object]],
        match_state: str,
        evidence_summary: str,
        observed_at: datetime,
    ) -> int:
        local_artist_id = _positive_id(local_artist_id)
        observed_at = _aware_utc(observed_at)
        normalized = _candidate_rows(candidates)
        params = _candidate_array_params(normalized)
        params.update({
            "local_artist_id": local_artist_id,
            "match_state": _candidate_match_state(match_state),
            "evidence_summary": _bounded_text(evidence_summary, 2048, required=True),
            "observed_at": observed_at,
            "matcher_version": MATCHER_VERSION,
        })
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_ARTIST_ENRICHMENT_LOCK_SQL, params)
                connection.execute(_delete_candidates_sql(), params)
                connection.execute(_upsert_candidate_artists_sql(), params)
                connection.execute(_insert_candidates_sql(), params)
                row = _row_mapping(connection.execute(_upsert_candidate_match_sql(), params).fetchone())
                # A candidate outcome means no album was certain: earlier automatic
                # album identities no longer hold.
                connection.execute(_replace_album_identities_sql(clear_suggestions=True), {
                    **params, "album_identities": "[]", "unchecked_album_ids": []})
                connection.execute(_mark_matcher_version_sql(), params)
                connection.execute(_sync_problem_sql(), _problem_params(
                    local_artist_id=local_artist_id, observed_at=observed_at,
                ))
        return _integer(row.get("candidate_count"))

    def record_automatic_outcome(
        self,
        *,
        local_artist_id: int,
        state: str,
        artist: dict[str, object] | None,
        confidence: float,
        evidence_summary: str,
        observed_at: datetime,
        credit_name: str | None = None,
        album_evidence: list[dict[str, object]] | None = None,
        album_identities: list[dict[str, object]] | None = None,
        identity_artists: list[dict[str, object]] | None = None,
        album_suggestions: list[dict[str, object]] | None = None,
        album_suggestions_unchecked: list[object] | None = None,
        album_credit_status: str | None = None,
        collaboration: list[dict[str, object]] | None = None,
    ) -> dict[str, object]:
        """``album_identities`` are the albums a MusicBrainz artist certainly holds;
        ``identity_artists`` names those artists (a split's). ``album_suggestions`` are only
        proposed for albums left undecided; ``album_suggestions_unchecked`` albums keep theirs.
        ``album_credit_status``: a match its albums' release credits made, recorded with the match
        row as it was, for Undo: 'unconfirmed' stays for the library owner's review, 'auto' (credited under
        the local name) does not; one the library owner undid is not made again. ``collaboration``: the
        credit a local collaboration is settled as (state 'collaboration'), recorded the same way;
        an undone one is not made again."""
        if album_credit_status not in {None, "unconfirmed", "auto"}:
            raise ValueError("Album-credit match status is invalid.")
        if (collaboration is not None) != (state == "collaboration") or (collaboration is not None and not (
                2 <= len(collaboration) <= 32 and all(_optional_mbid(part.get("artist_mbid")) for part in collaboration))):
            raise ValueError("Collaboration credit is invalid.")
        projection = _artist_projection(artist)
        aliases = projection["aliases"] if projection else []
        tags = projection["tags"] if projection else []
        params = {
            "local_artist_id": _positive_id(local_artist_id),
            "provider_state": _bounded_text(state, 64, required=True),
            "match_state": _automatic_match_state(state, projection),
            "confidence": _confidence(confidence),
            "evidence_summary": _bounded_text(evidence_summary, 2048, required=True),
            "observed_at": _aware_utc(observed_at),
            "credit_name": _bounded_text(credit_name, 512) or None,
            "album_evidence": _album_evidence(album_evidence),
            "matcher_version": MATCHER_VERSION,
            **_projection_params(projection),
            **_alias_array_params(aliases),
            **_tag_array_params(tags),
        }
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_ARTIST_ENRICHMENT_LOCK_SQL, params)
                if params["artist_mbid"]:
                    connection.execute(_MUSICBRAINZ_ENTITY_LOCK_SQL, params)
                if album_credit_status or collaboration:
                    before = _row_mapping(connection.execute(
                        _COLLABORATION_PRIOR_SQL if collaboration else _ALBUM_CREDIT_PRIOR_SQL, params).fetchone())
                    if before.get("undone"):
                        return {"protected": True}
                row = _row_mapping(connection.execute(_automatic_outcome_sql(), params).fetchone())
                connection.execute(_mark_matcher_version_sql(), params)
                if (album_credit_status or collaboration) and not row.get("protected"):
                    prior = (json.dumps(before.get("prior_match"), default=str)
                             if before.get("prior_match") is not None else None)
                    if collaboration:
                        connection.execute(_RECORD_COLLABORATION_SQL, {
                            **params, "prior_match": prior, "credit": json.dumps([
                                {key: part.get(key) for key in ("artist_mbid", "name", "artist_name", "join_phrase")}
                                for part in collaboration])})
                    else:
                        connection.execute(_RECORD_ALBUM_CREDIT_MATCH_SQL, {
                            **params, "credit_status": album_credit_status, "prior_match": prior})
                if not row.get("protected"):
                    if params["artist_mbid"]:
                        connection.execute(_MARK_RENAMED_ALBUMS_SQL, params)
                    connection.execute(_upsert_identity_artists_sql(), {
                        **params, "identity_artists": json.dumps([
                            {key: value for key, value in _artist_projection(item, required=True).items()
                             if key not in {"aliases", "tags"}}
                            for item in identity_artists or []])})
                    connection.execute(_replace_album_identities_sql(clear_suggestions=True), {
                        **params, "album_identities": _album_identities(album_identities),
                        "unchecked_album_ids": [
                            _positive_id(album_id) for album_id in album_suggestions_unchecked or []]})
                    suggested = _album_suggestions(album_suggestions)
                    if suggested:
                        connection.execute(_insert_album_suggestions_sql(), {
                            **params, "album_suggestions": json.dumps(suggested)})
                connection.execute(_sync_problem_sql(), _problem_params(
                    local_artist_id=params["local_artist_id"], observed_at=params["observed_at"],
                ))
        return row

    def load_album_credit_evidence(self, *, local_artist_id: int) -> dict[str, object]:
        """The artist's name, match row (None if never checked), the MBID the library owner undid for it and
        the MBID of its album-credit match still to confirm, and each of its albums matched to a
        MusicBrainz release, with that release's credit; ``elsewhere`` holds those certainly matched to a release
        credited under another name."""
        params = {"local_artist_id": _positive_id(local_artist_id)}
        with self._connect(self._database_url) as connection:
            rows = [_row_mapping(row) for row in connection.execute(_album_credit_evidence_sql(), params).fetchall()]
        first = rows[0] if rows else {}
        return {"match": ({"state": first["match_state"], "decision_source": first["decision_source"]}
                          if first.get("match_state") else None),
                "undone_mbid": first.get("undone_mbid"), "unconfirmed_mbid": first.get("unconfirmed_mbid"),
                "local_name": first.get("local_name"),
                **{name: [{"local_album_id": row["local_album_id"], "local_title": row["local_title"],
                           "release_group_mbid": row["release_group_mbid"], "release_mbid": row["release_mbid"],
                           "songs": int(row["songs"] or 0),
                           "longest_track_seconds": float(row["longest_track_seconds"] or 0),
                           "whole": bool(row.get("whole")), "credits": list(row["credits"] or [])}
                          for row in rows if row.get("local_album_id") and bool(row.get("credited_elsewhere")) is other]
                   for name, other in (("albums", False), ("elsewhere", True))}}

    def settle_album_credit_match(self, *, local_artist_id: int, artist_mbid: str, evidence_summary: str,
                                  observed_at: datetime) -> bool:
        """An unconfirmed album-credit match whose artist carries the local name leaves review
        (status 'auto'); False when it is no longer the artist's match or not unconfirmed."""
        params = {"local_artist_id": _positive_id(local_artist_id), "artist_mbid": str(artist_mbid),
                  "evidence_summary": _bounded_text(evidence_summary, 2048, required=True),
                  "observed_at": _aware_utc(observed_at)}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                settled = connection.execute(_SETTLE_ALBUM_CREDIT_MATCH_SQL, params).fetchone() is not None
                if settled:
                    connection.execute(_sync_problem_sql(), _problem_params(
                        local_artist_id=params["local_artist_id"], observed_at=params["observed_at"]))
        return settled

    def assign_manual_match(
        self,
        *,
        local_artist_id: int,
        actor_account_id: int,
        artist: dict[str, object],
        confidence: float,
        evidence_summary: str,
        observed_at: datetime,
        request_ref: str,
    ) -> bool:
        projection = _artist_projection(artist, required=True)
        params = {
            "local_artist_id": _positive_id(local_artist_id),
            "actor_account_id": _positive_id(actor_account_id),
            "confidence": _confidence(confidence),
            "evidence_summary": _bounded_text(evidence_summary, 2048, required=True),
            "observed_at": _aware_utc(observed_at),
            "request_ref": _bounded_text(request_ref, 512, required=True),
            **_projection_params(projection),
            **_alias_array_params(projection["aliases"]),
            **_tag_array_params(projection["tags"]),
        }
        statements = (
            _manual_artist_sql(),
            _manual_aliases_sql(),
            _manual_country_sql(),
            _manual_tags_sql(),
            *_manual_decision_sql(),
        )
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_ARTIST_ENRICHMENT_LOCK_SQL, params)
                connection.execute(_MUSICBRAINZ_ENTITY_LOCK_SQL, params)
                cursors = [connection.execute(sql, params) for sql in statements]
                result = _row_mapping(cursors[-1].fetchone())
                if result.get("assigned"):
                    connection.execute(_sync_problem_sql(), _problem_params(
                        local_artist_id=params["local_artist_id"], observed_at=params["observed_at"],
                    ))
                    connection.execute(_COMPARE_ASSIGNED_ALBUMS_SQL, params)
        return bool(result.get("assigned"))

    def list_album_credit_matches(self, *, limit: int = 100, after_artist_id: int = 0) -> list[dict[str, object]]:
        """Unconfirmed artist matches made from album release credits, one page in artist order."""
        params = {"limit": max(1, min(int(limit), _ALBUM_CREDIT_BATCH)), "after": max(0, int(after_artist_id))}
        with self._connect(self._database_url) as connection:
            rows = connection.execute(_album_credit_list_sql(), params).fetchall()
        return [_row_mapping(row) for row in rows]

    def keep_album_credit_matches(self, *, local_artist_ids: list[int], actor_account_id: int,
                                  observed_at: datetime, request_ref: str) -> list[int]:
        """The library owner keeps these unconfirmed album-credit matches: each becomes the library owner's own
        assignment of the same MBID, as Keep in Problematic Files does. Returns the artists kept."""
        kept = []
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                rows = connection.execute(_ALBUM_CREDIT_PENDING_SQL, {
                    "local_artist_ids": _artist_batch(local_artist_ids)}).fetchall()
                for row in map(_row_mapping, rows):
                    params = {
                        "local_artist_id": int(row["local_artist_id"]), "artist_mbid": row["artist_mbid"],
                        "actor_account_id": _positive_id(actor_account_id), "confidence": 1.0,
                        "evidence_summary": "Owner kept the MusicBrainz artist its albums credit.",
                        "observed_at": _aware_utc(observed_at),
                        "request_ref": _bounded_text(request_ref, 512, required=True),
                    }
                    connection.execute(_ARTIST_ENRICHMENT_LOCK_SQL, params)
                    cursors = [connection.execute(sql, params) for sql in _manual_decision_sql()]
                    if _row_mapping(cursors[-1].fetchone()).get("assigned"):
                        connection.execute(_sync_problem_sql(), _problem_params(
                            local_artist_id=params["local_artist_id"], observed_at=params["observed_at"]))
                        kept.append(params["local_artist_id"])
        return kept

    def undo_album_credit_matches(self, *, local_artist_ids: list[int], observed_at: datetime) -> list[int]:
        """Undo these unconfirmed album-credit matches: each artist's match row returns to what
        it was (none if it had none) and the same match is never made again. A match changed
        since (a re-check, the library owner's choice) is left alone. Returns the artists undone."""
        undone = []
        observed = _aware_utc(observed_at)
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                rows = connection.execute(_ALBUM_CREDIT_PENDING_SQL, {
                    "local_artist_ids": _artist_batch(local_artist_ids)}).fetchall()
                for row in map(_row_mapping, rows):
                    params = {"local_artist_id": int(row["local_artist_id"]), "observed_at": observed}
                    connection.execute(_ARTIST_ENRICHMENT_LOCK_SQL, params)
                    if not connection.execute(_UNDO_ALBUM_CREDIT_MATCH_SQL, params).fetchone():
                        continue
                    connection.execute(_REMOVE_ALBUM_CREDIT_MATCH_SQL, params)
                    connection.execute(_RESTORE_PRIOR_MATCH_SQL, params)
                    connection.execute(_sync_problem_sql(), _problem_params(
                        local_artist_id=params["local_artist_id"], observed_at=observed))
                    undone.append(params["local_artist_id"])
        return undone

    def undo_collaborations(self, *, local_artist_ids: list[int], observed_at: datetime) -> list[int]:
        """Undo these settled collaborations: each artist's match row returns to what it was and the
        same collaboration is never made again. One changed since (a re-check, the library owner's choice)
        is left alone. Returns the artists undone."""
        undone = []
        observed = _aware_utc(observed_at)
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                for local_artist_id in _artist_batch(local_artist_ids):
                    params = {"local_artist_id": local_artist_id, "observed_at": observed}
                    connection.execute(_ARTIST_ENRICHMENT_LOCK_SQL, params)
                    if not connection.execute(_UNDO_COLLABORATION_SQL, params).fetchone():
                        continue
                    connection.execute(_REMOVE_ALBUM_CREDIT_MATCH_SQL, params)
                    connection.execute(_RESTORE_COLLABORATION_PRIOR_SQL, params)
                    connection.execute(_sync_problem_sql(), _problem_params(
                        local_artist_id=local_artist_id, observed_at=observed))
                    undone.append(local_artist_id)
        return undone

    def refresh_artist_projection(
        self,
        *,
        local_artist_id: int,
        artist: dict[str, object],
        observed_at: datetime,
    ) -> bool:
        projection = _artist_projection(artist, required=True)
        params = {
            "local_artist_id": _positive_id(local_artist_id),
            "observed_at": _aware_utc(observed_at),
            **_projection_params(projection),
            **_alias_array_params(projection["aliases"]),
            **_tag_array_params(projection["tags"]),
        }
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_ARTIST_ENRICHMENT_LOCK_SQL, params)
                connection.execute(_MUSICBRAINZ_ENTITY_LOCK_SQL, params)
                row = _row_mapping(connection.execute(_refresh_artist_sql(), params).fetchone())
                connection.execute(_refresh_aliases_sql(), params)
                connection.execute(_MARK_RENAMED_ALBUMS_SQL, params)
                connection.execute(_refresh_country_sql(), params)
                connection.execute(_refresh_tags_sql(), params)
        return bool(row.get("refreshed"))

    def list_present_artist_review(
        self, *, limit: int | None = None, after_id: int | None = None,
    ) -> list[dict[str, object]]:
        """Present artists in name order: ``limit`` of them after the artist ``after_id``."""
        with self._connect(self._database_url) as connection:
            rows = connection.execute(_artist_review_sql(single_artist=False), _page_params(limit, after_id)).fetchall()
        return [_review_row(row) for row in rows]

    def list_artist_attention(
        self, *, limit: int | None = None, after_id: int | None = None, problems_only: bool = False,
    ) -> list[dict[str, object]]:
        """Present artists with an active problem or a pending first lookup (only a problem with
        ``problems_only``) in name order: ``limit`` of them after the artist ``after_id``."""
        with self._connect(self._database_url) as connection:
            rows = connection.execute(
                _artist_attention_sql(problems_only=problems_only), _page_params(limit, after_id),
            ).fetchall()
        return [_attention_row(row) for row in rows]

    def list_album_attention(
        self, *, album_key: str | None = None, library_id: int | None = None,
    ) -> list[dict[str, object]]:
        """Present albums MusicBrainz has no info on (an automatic contribution flag, S5), with
        a song set it has on no release (0288), or a split name's album left undecided with some
        evidence ("MBID: Artist undecided", 0259), all or one, each with its labels: the
        owner's Problematic Files album rows. A caller that knows the library names it (``library_id``) and the
        reads do not look the local library up."""
        library = _active_library_cte() if library_id is None else _SYNC_LIBRARY_CTE
        scope = {"album_key": album_key, "library_id": library_id}
        with self._connect(self._database_url) as connection:
            flagged = connection.execute(library + _ALBUM_ATTENTION_SQL, {
                **scope, "not_found": MUSICBRAINZ_ALBUM_NOT_FOUND_LABEL, "extra": EXTRA_LOCAL_TRACKS_LABEL}).fetchall()
            undecided = connection.execute(library + _ARTIST_UNDECIDED_SQL, scope).fetchall()
        albums = {row["album_key"]: row for row in map(_row_mapping, flagged)}
        for row in map(_row_mapping, undecided):
            evidence = {field: row.pop(field, None) for field in ("track_count", "candidates")}
            album = albums.setdefault(row["album_key"], {**row, "labels": []})
            album["labels"] = [*(album.get("labels") or []), MUSICBRAINZ_ARTIST_UNDECIDED_LABEL]
            album["artist_undecided"] = evidence
        return list(albums.values())

    def read_artist_status(
        self, *, since: str = "", cursor: str = "", limit: int, changes: bool = False,
    ) -> dict[str, object]:
        """The Gallery's artist status: ``unchanged`` for a current ``since`` (a revision this method
        answered); with ``changes``, only the artists whose status changed after it; else the
        attention list. Each answer is one page; ``next_cursor`` continues it.

        A revision names the snapshot a reader saw and the Gallery alias identity it grouped by.
        Every status change after that snapshot is stamped with a later transaction, so an
        unchanged status is one keyed probe; a changed alias identity answers the whole list.
        """
        from music_app.services.library_browse_postgres import _relation_alias_maps_cache_identity_sql

        with self._connect(self._database_url) as connection:
            identity = _row_mapping(connection.execute(_relation_alias_maps_cache_identity_sql()).fetchone())
            alias_identity = str(identity.get("relation_alias_fingerprint") or "")
            position = _status_cursor(cursor)
            if position is None:
                since_xmin = _revision_xmin(since, alias_identity)
            else:
                since_xmin = position[0] if len(position) == 3 else None
            meta = _row_mapping(connection.execute(_status_meta_sql(), {"since_xmin": since_xmin}).fetchone())
            if meta.get("indexing_total") is not None:
                return {"artists": [], "revision": "", "delta": False, "next_cursor": "",
                        "indexing": {"counted": _integer(meta.get("indexing_counted")),
                                     "total": _integer(meta.get("indexing_total"))}}
            revision = f"{meta['snapshot_xmin']}.{alias_identity}"
            if since_xmin is not None and position is None and not meta.get("changed"):
                return {"unchanged": True, "revision": since}
            delta = since_xmin is not None and (changes or position is not None)
            if delta:
                after_xid, after_id = (position[1], position[2]) if position else ("0", 0)
                rows = connection.execute(_status_changes_sql(), {
                    "since_xmin": since_xmin, "after_xid": after_xid, "after_id": after_id, "limit": limit + 1,
                }).fetchall()
            else:
                rows = connection.execute(
                    _artist_attention_sql(problems_only=False), _page_params(limit + 1, position[0] if position else None),
                ).fetchall()
        mapped = [_row_mapping(row) for row in rows]
        page, more = mapped[:limit], len(mapped) > limit
        last = page[-1] if more else None
        next_cursor = "" if last is None else json.dumps(
            [since_xmin, str(last["changed_xid"]), int(last["local_artist_id"])] if delta
            else [int(last["local_artist_id"])],
            separators=(",", ":"),
        )
        return {"artists": [_attention_row(row) for row in page], "revision": revision, "delta": delta,
                "next_cursor": next_cursor}

    def get_artist_problem(self, *, local_artist_id: int) -> dict[str, object] | None:
        params = {"local_artist_id": _positive_id(local_artist_id)}
        with self._connect(self._database_url) as connection:
            row = connection.execute(_artist_review_sql(single_artist=True), params).fetchone()
            if not row:
                return None
            candidates = connection.execute(_artist_candidates_sql(), params).fetchall()
        result = _review_row(row)
        result["candidates"] = [_candidate_review_row(candidate) for candidate in candidates]
        return result

    def list_accepted_artist_mbids(self) -> list[str]:
        """MBIDs of artists matched automatically or assigned by the owner."""
        with self._connect(self._database_url) as connection:
            rows = connection.execute(
                _active_library_cte() + """
                select distinct matches.artist_mbid::text as artist_mbid
                from library.local_artist_musicbrainz_matches matches
                join active_library on active_library.library_id = matches.library_id
                where matches.state = 'matched' and matches.artist_mbid is not null
                order by 1
                """
            ).fetchall()
        return [str(_row_mapping(row)["artist_mbid"]) for row in rows]

    def refresh_artist_external_links(self, *, artist_mbid: str, discogs_artist_id: object) -> bool:
        """Store a refreshed Discogs link only; the artist's match is not touched."""
        row = self._execute_one(
            """
            with refreshed as (
              update integration.musicbrainz_artists
              set discogs_artist_id = %(discogs_artist_id)s::bigint
              where mbid = %(artist_mbid)s::uuid
                and discogs_artist_id is distinct from %(discogs_artist_id)s::bigint
              returning 1
            )
            select count(*)::integer as changed from refreshed
            """,
            {"artist_mbid": _mbid(artist_mbid), "discogs_artist_id": _discogs_artist_id(discogs_artist_id)},
        )
        return bool(_integer(row.get("changed")))

    def _execute_one(self, sql: str, params: dict[str, object]) -> dict[str, object]:
        with self._connect(self._database_url) as connection:
            row = connection.execute(sql, params).fetchone()
        return _row_mapping(row)


# The eligible-artist enqueue, after a library CTE named active_library, for the artists with ids in
# (after_artist_id, through_artist_id]: it withdraws automatic outcomes of placeholder names and queues one
# job per present artist whose identity is missing or due.
_ENQUEUE_ELIGIBLE_SQL = """            , placeholder_artists as (
              select artists.id as local_artist_id, active_library.library_id
              from active_library
              join library.local_artists artists
                on artists.library_id = active_library.library_id
               and artists.id > %(after_artist_id)s and artists.id <= %(through_artist_id)s
              where not (""" + _NOT_PLACEHOLDER_ARTIST_SQL + """)
            ), retired_candidates as (
              delete from library.local_artist_musicbrainz_candidates candidates
              using placeholder_artists
              where candidates.library_id = placeholder_artists.library_id
                and candidates.local_artist_id = placeholder_artists.local_artist_id
                and not exists (
                  select 1 from library.local_artist_musicbrainz_matches manual
                  where manual.library_id = candidates.library_id
                    and manual.local_artist_id = candidates.local_artist_id
                    and manual.decision_source = 'manual')
              returning 1
            ), retired_matches as (
              -- "Various" or "Unknown Artist" is no artist identity: an automatic
              -- outcome for one is withdrawn, an owner's own choice is kept.
              update library.local_artist_musicbrainz_matches matches
              set state = 'not_found', artist_mbid = null, confidence = 0, credit_name = null,
                  album_evidence = null, associated_artist_mbids = null, selected_at = null, last_verified_at = null,
                  evidence_summary = 'Not an artist: a display name such as Various Artists.',
                  updated_at = %(observed_at)s
              from placeholder_artists
              where matches.library_id = placeholder_artists.library_id
                and matches.local_artist_id = placeholder_artists.local_artist_id
                and matches.decision_source <> 'manual'
                and (matches.state <> 'not_found' or matches.artist_mbid is not null)
              returning 1
            ), retired_problems as (
              update library.metadata_enrichment_problems problems
              set lifecycle_state = 'resolved', resolved_at = %(observed_at)s,
                  resolution_source = 'not_an_artist'
              from placeholder_artists
              where problems.library_id = placeholder_artists.library_id
                and problems.local_artist_id = placeholder_artists.local_artist_id
                and problems.target_kind = 'artist'
                and problems.lifecycle_state = 'active'
                and not exists (
                  select 1 from library.local_artist_musicbrainz_matches manual
                  where manual.library_id = problems.library_id
                    and manual.local_artist_id = problems.local_artist_id
                    and manual.decision_source = 'manual')
              returning 1
            ), eligible_artists as (
              select distinct artists.id as local_artist_id, active_library.library_id
              from active_library
              join library.local_artists artists
                on artists.library_id = active_library.library_id
               and artists.id > %(after_artist_id)s and artists.id <= %(through_artist_id)s
              left join library.local_artist_musicbrainz_matches matches
                on matches.library_id = active_library.library_id
               and matches.local_artist_id = artists.id
              where """ + _PRESENT_ALBUM_ARTIST_SQL + """
                and """ + _NOT_PLACEHOLDER_ARTIST_SQL + """
                and (
                  matches.id is null
                  or (
                    matches.decision_source <> 'manual'
                    and matches.matcher_version < %(matcher_version)s
                  )
                  or (
                    not (matches.decision_source = 'manual')
                    and not (
                      matches.state = 'matched'
                      and matches.last_verified_at is not null
                      and matches.last_verified_at >= %(observed_at)s - interval '30 days'
                    )
                    and (
                      %(retry_recent_unresolved)s
                      or matches.state in ('matched', 'pending')
                      or matches.last_observed_at < %(observed_at)s - interval '7 days'
                    )
                  )
                )
            ), inserted as (
              insert into ops.metadata_enrichment_jobs (
                library_id, local_artist_id, target_kind, job_kind, reason,
                state, next_attempt_at, created_at, updated_at
              )
              select library_id, local_artist_id, 'artist', %(job_kind)s,
                     %(reason)s, 'queued', %(observed_at)s, %(observed_at)s,
                     %(observed_at)s
              from eligible_artists
              on conflict (library_id, local_artist_id, job_kind)
                where state in ('queued', 'leased', 'retry_wait')
              do nothing
              returning 1
            )
            select count(*)::integer as enqueued_count from inserted;
        """
_MAX_ARTIST_ID = 9223372036854775807
_SYNC_LIBRARY_CTE = "with active_library as (select %(library_id)s::bigint as library_id)"


def _request_artist_sync_sql() -> str:
    return _active_library_cte() + """
        insert into library.musicbrainz_artist_syncs as syncs (library_id, reason, retry_recent_unresolved, requested_at)
        select active_library.library_id, %(reason)s, %(retry_recent_unresolved)s, %(observed_at)s from active_library
        on conflict (library_id) do update
          set reason = excluded.reason, retry_recent_unresolved = excluded.retry_recent_unresolved,
              requested_at = excluded.requested_at, next_artist_id = 0, enqueued_count = 0, completed_at = null
          where syncs.completed_at is not null;
    """


def _read_artist_sync_sql() -> str:
    return _active_library_cte() + """
        select syncs.enqueued_count, syncs.completed_at is not null as completed
        from library.musicbrainz_artist_syncs syncs
        join active_library on active_library.library_id = syncs.library_id;
    """


_NEXT_ARTIST_SYNC_SQL = """
        select syncs.library_id, syncs.reason, syncs.retry_recent_unresolved, syncs.next_artist_id
        from library.musicbrainz_artist_syncs syncs
        where syncs.completed_at is null
        order by syncs.requested_at, syncs.library_id
        limit 1
        for update skip locked
"""
_ARTIST_SYNC_WINDOW_SQL = """
        select max(window_artists.id) as through_artist_id, count(*)::integer as artist_count
        from (
          select artists.id from library.local_artists artists
          where artists.library_id = %(library_id)s and artists.id > %(after_artist_id)s
          order by artists.id
          limit %(batch)s
        ) window_artists
"""
_ADVANCE_ARTIST_SYNC_SQL = """
        update library.musicbrainz_artist_syncs syncs
        set next_artist_id = %(through_artist_id)s,
            enqueued_count = syncs.enqueued_count + %(enqueued)s,
            completed_at = case when %(completed)s then %(observed_at)s end
        where syncs.library_id = %(library_id)s
        returning syncs.enqueued_count, syncs.completed_at is not null as completed
"""


def _enqueue_params(reason: object, observed_at: datetime, *, retry_recent_unresolved: bool) -> dict[str, object]:
    return {
        "reason": _bounded_text(reason, 128, required=True),
        "observed_at": _aware_utc(observed_at),
        "job_kind": _JOB_KIND,
        # Background triggers re-try a recorded unresolved outcome only after
        # a cool-off; the owner's explicit sync re-tries it immediately.
        "retry_recent_unresolved": retry_recent_unresolved,
        "matcher_version": MATCHER_VERSION,
        "placeholder_names": list(PLACEHOLDER_ARTIST_NAMES),
    }


def _sync_progress(row: object) -> dict[str, object] | None:
    progress = _row_mapping(row)
    if not progress:
        return None
    return {"enqueued_count": _integer(progress.get("enqueued_count")), "completed": bool(progress.get("completed"))}


def _connect(database_url: str) -> Any:
    return pooled_connection(database_url, workload="background")


# One artist: its name and match row, then each album the release stage matched to a release,
# with that release's artist credit in credit order.
def _album_credit_evidence_sql() -> str:
    return _active_library_cte() + """
    select artists.name as local_name, matches.state as match_state, matches.decision_source,
           undone.artist_mbid::text as undone_mbid, unconfirmed.artist_mbid::text as unconfirmed_mbid,
           albums.id as local_album_id, albums.title as local_title,
           decisions.release_group_mbid::text as release_group_mbid, decisions.release_mbid::text as release_mbid,
           'artist_differs' = any(decisions.signals) as credited_elsewhere,
           (decisions.certainty_tier is null
            and decisions.signals @> array['track_list', 'track_count', 'durations']) as whole,
           (select count(distinct lower(tracks.title)) from library.local_tracks tracks
            where tracks.album_id = albums.id and tracks.library_id = albums.library_id) as songs,
           (select coalesce(max(tracks.duration_seconds), 0)::float from library.local_tracks tracks
            where tracks.album_id = albums.id and tracks.library_id = albums.library_id) as longest_track_seconds,
           -- With each looked-up artist's sort name and aliases: a collaboration's part may name it so.
           coalesce((select json_agg(json_build_object(
                       'artist_mbid', credits.artist_mbid::text, 'name', credits.credited_name,
                       'artist_name', credits.artist_name, 'join_phrase', credits.join_phrase,
                       'sort_name', remote.sort_name,
                       'aliases', array(select aliases.alias_name from integration.musicbrainz_artist_aliases aliases
                                        where aliases.artist_mbid = credits.artist_mbid
                                        order by aliases.alias_normalized limit 64))
                       order by credits.position)
                     from library.local_album_musicbrainz_credits credits
                     left join integration.musicbrainz_artists remote on remote.mbid = credits.artist_mbid
                     where credits.library_id = decisions.library_id and credits.album_key = decisions.album_key),
                    '[]'::json) as credits
    from active_library
    join library.local_artists artists
      on artists.library_id = active_library.library_id and artists.id = %(local_artist_id)s
    left join library.local_artist_musicbrainz_matches matches
      on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
    left join library.local_artist_musicbrainz_album_credit_matches undone
      on undone.library_id = artists.library_id and undone.local_artist_id = artists.id and undone.status = 'undone'
    left join library.local_artist_musicbrainz_album_credit_matches unconfirmed
      on unconfirmed.library_id = artists.library_id and unconfirmed.local_artist_id = artists.id
     and unconfirmed.status = 'unconfirmed' and matches.state = 'matched' and matches.decision_source = 'automatic'
     and unconfirmed.artist_mbid = matches.artist_mbid
    left join library.local_albums albums
      on albums.library_id = artists.library_id and albums.artist_id = artists.id
    -- An album read through file names says nothing of its artist, and one matched to a release credited under
    -- another name only where that match is certain (``elsewhere``): no evidence here otherwise.
    left join library.local_album_musicbrainz_releases decisions
      on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
     and decisions.state = 'release' and not ('file_names' = any(decisions.signals))
     and (not ('artist_differs' = any(decisions.signals)) or decisions.certainty_tier is null)
    where albums.id is null or decisions.album_key is not null
    order by albums.id
"""


# An album-credit match: whether the library owner undid this MBID for this artist, and the match row as
# it is before the match is made (Undo restores it).
_ALBUM_CREDIT_PRIOR_SQL = """
    select exists (
             select 1 from library.local_artist_musicbrainz_album_credit_matches credit
             where credit.local_artist_id = %(local_artist_id)s and credit.status = 'undone'
               and credit.artist_mbid = %(artist_mbid)s::uuid) as undone,
           (select to_jsonb(matches) from library.local_artists artists
            join library.local_artist_musicbrainz_matches matches
              on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
            where artists.id = %(local_artist_id)s) as prior_match
"""

# A collaboration settled as its albums' credit: whether the library owner undid one for this artist, and
# the match row as it is before (Undo restores it).
_COLLABORATION_PRIOR_SQL = """
    select exists (
             select 1 from library.local_artist_musicbrainz_collaborations collaboration
             where collaboration.local_artist_id = %(local_artist_id)s and collaboration.status = 'undone') as undone,
           (select to_jsonb(matches) from library.local_artists artists
            join library.local_artist_musicbrainz_matches matches
              on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
            where artists.id = %(local_artist_id)s) as prior_match
"""

_RECORD_COLLABORATION_SQL = """
    insert into library.local_artist_musicbrainz_collaborations (
      library_id, local_artist_id, credit, album_evidence, status, prior_match, matched_at
    )
    select artists.library_id, artists.id, %(credit)s::jsonb, coalesce(%(album_evidence)s::jsonb, '[]'), 'auto',
           %(prior_match)s::jsonb, %(observed_at)s
    from library.local_artists artists
    where artists.id = %(local_artist_id)s
    on conflict (library_id, local_artist_id) do update
    set credit = excluded.credit, album_evidence = excluded.album_evidence, status = excluded.status,
        prior_match = excluded.prior_match, matched_at = excluded.matched_at, reviewed_at = null
"""

_RECORD_ALBUM_CREDIT_MATCH_SQL = """
    insert into library.local_artist_musicbrainz_album_credit_matches (
      library_id, local_artist_id, artist_mbid, album_evidence, status, prior_match, matched_at
    )
    select artists.library_id, artists.id, %(artist_mbid)s::uuid, %(album_evidence)s::jsonb, %(credit_status)s,
           %(prior_match)s::jsonb, %(observed_at)s
    from library.local_artists artists
    where artists.id = %(local_artist_id)s
    on conflict (library_id, local_artist_id) do update
    set artist_mbid = excluded.artist_mbid, album_evidence = excluded.album_evidence, status = excluded.status,
        prior_match = excluded.prior_match, matched_at = excluded.matched_at, reviewed_at = null
"""


# A match the album credits made before the same-name rule, still the artist's match, whose artist
# carries the local name: no longer to confirm, with the same-name decision note.
_SETTLE_ALBUM_CREDIT_MATCH_SQL = """
    with settled as (
      update library.local_artist_musicbrainz_album_credit_matches credit
      set status = 'auto'
      from library.local_artists artists
      join library.local_artist_musicbrainz_matches matches
        on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
      where artists.id = %(local_artist_id)s
        and credit.library_id = artists.library_id and credit.local_artist_id = artists.id
        and credit.status = 'unconfirmed' and credit.artist_mbid = %(artist_mbid)s::uuid
        and matches.state = 'matched' and matches.decision_source = 'automatic'
        and matches.artist_mbid = credit.artist_mbid
      returning credit.library_id, credit.local_artist_id
    )
    update library.local_artist_musicbrainz_matches matches
    set evidence_summary = %(evidence_summary)s, updated_at = %(observed_at)s
    from settled
    where matches.library_id = settled.library_id and matches.local_artist_id = settled.local_artist_id
    returning matches.local_artist_id
"""


_ALBUM_CREDIT_BATCH = 200


def _artist_batch(local_artist_ids: list[int]) -> list[int]:
    """One bounded batch of distinct artist ids."""
    ids = sorted({_positive_id(value) for value in local_artist_ids})
    if len(ids) > _ALBUM_CREDIT_BATCH:
        raise ValueError(f"At most {_ALBUM_CREDIT_BATCH} artists at once.")
    return ids


def _album_credit_list_sql() -> str:
    return _active_library_cte() + """
        select credit.local_artist_id, artists.name as local_artist_name, credit.artist_mbid::text as artist_mbid,
               remote.canonical_name, credit.album_evidence, credit.matched_at
        from active_library
        join library.local_artist_musicbrainz_album_credit_matches credit
          on credit.library_id = active_library.library_id and credit.status = 'unconfirmed'
        join library.local_artists artists
          on artists.library_id = credit.library_id and artists.id = credit.local_artist_id
        -- Still the artist's match: a later check or the library owner may have changed it.
        join library.local_artist_musicbrainz_matches matches
          on matches.library_id = credit.library_id and matches.local_artist_id = credit.local_artist_id
         and matches.state = 'matched' and matches.decision_source = 'automatic'
         and matches.artist_mbid = credit.artist_mbid
        left join integration.musicbrainz_artists remote on remote.mbid = credit.artist_mbid
        where credit.local_artist_id > %(after)s
        order by credit.local_artist_id
        limit %(limit)s
    """


# The batch's artists whose album-credit match is still unconfirmed and still their match.
_ALBUM_CREDIT_PENDING_SQL = """
    select credit.local_artist_id, credit.artist_mbid::text as artist_mbid
    from library.local_artists artists
    join library.local_artist_musicbrainz_album_credit_matches credit
      on credit.library_id = artists.library_id and credit.local_artist_id = artists.id
    join library.local_artist_musicbrainz_matches matches
      on matches.library_id = credit.library_id and matches.local_artist_id = credit.local_artist_id
    where artists.id = any(%(local_artist_ids)s::bigint[])
      and credit.status = 'unconfirmed' and matches.state = 'matched'
      and matches.decision_source = 'automatic' and matches.artist_mbid = credit.artist_mbid
    order by credit.local_artist_id
"""


_UNDO_ALBUM_CREDIT_MATCH_SQL = """
    update library.local_artist_musicbrainz_album_credit_matches credit
    set status = 'undone', reviewed_at = %(observed_at)s
    from library.local_artists artists
    join library.local_artist_musicbrainz_matches matches
      on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
    where artists.id = %(local_artist_id)s
      and credit.library_id = artists.library_id and credit.local_artist_id = artists.id
      and credit.status = 'unconfirmed' and matches.state = 'matched'
      and matches.decision_source = 'automatic' and matches.artist_mbid = credit.artist_mbid
    returning credit.local_artist_id
"""

# Undo: the album-credit match row goes, and the match row as it was before returns (with its
# own id); none when the artist had none.
_REMOVE_ALBUM_CREDIT_MATCH_SQL = """
    delete from library.local_artist_musicbrainz_matches matches
    using library.local_artists artists
    where artists.id = %(local_artist_id)s
      and matches.library_id = artists.library_id and matches.local_artist_id = artists.id
"""

_RESTORE_PRIOR_MATCH_SQL = """
    insert into library.local_artist_musicbrainz_matches overriding system value
    select (jsonb_populate_record(null::library.local_artist_musicbrainz_matches, credit.prior_match)).*
    from library.local_artists artists
    join library.local_artist_musicbrainz_album_credit_matches credit
      on credit.library_id = artists.library_id and credit.local_artist_id = artists.id
    where artists.id = %(local_artist_id)s and credit.prior_match is not null
"""

# Undo a settled collaboration still the artist's match: never made again, and the match row as
# it was before returns (none when the artist had none).
_UNDO_COLLABORATION_SQL = """
    update library.local_artist_musicbrainz_collaborations collaboration
    set status = 'undone', reviewed_at = %(observed_at)s
    from library.local_artists artists
    join library.local_artist_musicbrainz_matches matches
      on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
    where artists.id = %(local_artist_id)s
      and collaboration.library_id = artists.library_id and collaboration.local_artist_id = artists.id
      and collaboration.status = 'auto' and matches.state = 'collaboration' and matches.decision_source = 'automatic'
    returning collaboration.local_artist_id
"""

_RESTORE_COLLABORATION_PRIOR_SQL = """
    insert into library.local_artist_musicbrainz_matches overriding system value
    select (jsonb_populate_record(null::library.local_artist_musicbrainz_matches, collaboration.prior_match)).*
    from library.local_artists artists
    join library.local_artist_musicbrainz_collaborations collaboration
      on collaboration.library_id = artists.library_id and collaboration.local_artist_id = artists.id
    where artists.id = %(local_artist_id)s and collaboration.prior_match is not null
"""


def _transaction(connection: Any) -> Any:
    transaction = getattr(connection, "transaction", None)
    return transaction() if callable(transaction) else nullcontext()


def _loose_name_key_sql(column: str) -> str:
    """A name without case, accents, a leading article or punctuation. Only finds
    sibling candidates; the matcher compares their names with its own keys. Lowered under
    ICU, as library.fold_search_accents does: a C-locale lower() keeps "À" uppercase."""
    return (
        "regexp_replace(regexp_replace(regexp_replace(normalize(lower(" + column + ' collate "und-x-icu"), NFKD), '
        "'[\\u0300-\\u036f]', '', 'g'), '^(the|a|an)[^[:alnum:]]+', ''), '[^[:alnum:]]+', '', 'g')"
    )


def _active_library_cte(*, owner: bool = False, known: bool = False) -> str:
    """``active_library``: its ``library_id``; with ``owner`` also ``owner_account_id``. With ``known`` the statement
    takes ``%(library_id)s``, the library an earlier statement of the same transaction resolved, and resolves it
    itself only when that is null: the library's condition stays, its two reads are not made again."""
    if known:
        return """
        with active_library as (
          select coalesce(%(library_id)s::bigint, (
            select library.libraries.id
            from app.bootstrap_owners
            join library.libraries
              on library.libraries.owner_account_id = app.bootstrap_owners.account_id
             and library.libraries.name = 'Local Library'
             and library.libraries.library_kind = 'local'
            where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
            limit 1)) as library_id
        )
    """
    return """
        with active_library as (
          select library.libraries.id as library_id""" + (", library.libraries.owner_account_id" if owner else "") + """
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
    """


def _authorized_artist_cte() -> str:
    return _active_library_cte() + """
        , authorized_artist as (
          select artists.id as local_artist_id, active_library.library_id
          from active_library
          join library.local_artists artists
            on artists.library_id = active_library.library_id
          join app.accounts actor
            on actor.id = %(actor_account_id)s
           and actor.is_active is true
           and actor.disabled_at is null
          where artists.id = %(local_artist_id)s
            and (
              exists (
                select 1 from app.bootstrap_owners owner
                where owner.account_id = actor.id
                  and owner.owner_key = 'local-bootstrap-owner'
              )
              or exists (
                select 1 from app.capabilities capability
                where capability.account_id = actor.id
                  and capability.capability_key = 'library.metadata_matches.review'
                  and capability.scope_kind = 'library'
                  and capability.scope_id = active_library.library_id
              )
            )
          for key share of artists
          for update of actor
        )
    """


def _row_mapping(row: object) -> dict[str, object]:
    if isinstance(row, Mapping):
        return {str(key): value for key, value in row.items()}
    if hasattr(row, "keys"):
        return {str(key): row[key] for key in row.keys()}
    return {}


# Approved Delivery 1 issue copy for Problematic Files. ``MBID:`` names identity
# results, including metadata still pending for a matched artist; ``MusicBrainz:``
# names the provider.
_PENDING_REASONS = (
    "musicbrainz_mirror_replication_pending",
    # A matched entity that stops resolving is mirror catch-up; the prior match is kept.
    "musicbrainz_matched_entity_unavailable",
)
PROBLEM_LABELS = {
    "musicbrainz_artist_not_found": "MBID: Not found",
    "musicbrainz_artist_ambiguous": "MBID: Multiple matches",
    "musicbrainz_artist_metadata_conflict": "MBID: Metadata conflict",
    # One artist has the name but no album confirms it.
    "musicbrainz_manual_review_required": "MBID: Unconfirmed match",
    **{reason: "MBID: Metadata pending" for reason in _PENDING_REASONS},
    "musicbrainz_provider_retry_exhausted": "MusicBrainz: Provider unavailable",
}
# Every other app surface, such as the Gallery, says only "Metadata pending".
APP_PROBLEM_LABELS = {**PROBLEM_LABELS, **{reason: "Metadata pending" for reason in _PENDING_REASONS}}
MUSICBRAINZ_ALBUM_NOT_FOUND_LABEL = "MBID: Album not found"
MUSICBRAINZ_ARTIST_UNDECIDED_LABEL = "MBID: Artist undecided"


def _problem_label_sql(column: str = "problem.reason_code") -> str:
    cases = " ".join(f"when '{reason}' then '{label}'" for reason, label in PROBLEM_LABELS.items())
    return f"case {column} {cases} else null end"


# The current library's id, evaluated once, so the keyset reads below range one library's index.
_LIBRARY_ID_SQL = "(select active_library.library_id from active_library)"
# Lists answer nothing while the one-time count of pre-existing artists runs (migration 0369).
_ATTENTION_COUNTED_SQL = f"""not exists (
          select 1 from library.musicbrainz_artist_attention_backfills backfills
          where backfills.library_id = {_LIBRARY_ID_SQL} and backfills.completed_at is null)"""
# Keyset position after the page's last artist (``after_id``; 0 before the first), in its stored name order.
_AFTER_ARTIST_SQL = f"""(lower(attention.artist_name), attention.local_artist_id) > (coalesce((
            select lower(after_artist.artist_name) from library.musicbrainz_artist_attention after_artist
            where after_artist.library_id = {_LIBRARY_ID_SQL}
              and after_artist.local_artist_id = %(after_id)s), ''), %(after_id)s)"""


def _page_params(limit: int | None, after_id: int | None) -> dict[str, object]:
    return {"limit": limit, "after_id": int(after_id or 0)}


def _status_cursor(cursor: str) -> tuple | None:
    """A status page cursor: ``[artist_id]`` (the list) or ``[since_xmin, xid, artist_id]`` (changes)."""
    try:
        value = json.loads(cursor) if cursor else None
    except (TypeError, ValueError):
        return None
    if isinstance(value, list) and len(value) == 1 and type(value[0]) is int:
        return (value[0],)
    if (isinstance(value, list) and len(value) == 3 and all(isinstance(part, str) and part.isdigit() for part in value[:2])
            and type(value[2]) is int):
        return value[0], value[1], value[2]
    return None


def _revision_xmin(revision: str, alias_identity: str) -> str | None:
    """The snapshot xmin of a revision this alias identity issued, else None (answer the whole list)."""
    xmin, separator, identity = str(revision or "").partition(".")
    return xmin if separator and xmin.isdigit() and identity == alias_identity else None


def _status_meta_sql() -> str:
    """One keyed row: the reader's snapshot, the backfill's progress, and whether any status changed
    in a transaction the ``since_xmin`` snapshot had not seen."""
    return _active_library_cte() + f"""
        select pg_snapshot_xmin(pg_current_snapshot())::text as snapshot_xmin,
               backfills.counted as indexing_counted, backfills.total as indexing_total,
               %(since_xmin)s::text is not null and exists (
                 select 1 from library.musicbrainz_artist_attention attention
                 where attention.library_id = {_LIBRARY_ID_SQL}
                   and attention.changed_xid >= %(since_xmin)s::text::xid8) as changed
        from (select 1) one
        left join library.musicbrainz_artist_attention_backfills backfills
          on backfills.library_id = {_LIBRARY_ID_SQL} and backfills.completed_at is null
    """


def _attention_columns_sql(visible: str) -> str:
    return f"""
          attention.local_artist_id,
          attention.artist_name as local_artist_name,
          case when ({visible}) and attention.problem_occurrence_id is null then 'pending' end as match_state,
          case when {visible} then attention.problem_occurrence_id end as problem_occurrence_id,
          case when {visible} then attention.problem_reason_code end as problem_reason_code,
          case when {visible} then {_problem_label_sql("attention.problem_reason_code")} end as unresolved_reason,
          attention.present_album_count as local_album_count"""


_ATTENTION_VISIBLE_SQL = (
    "attention.present_album_count > 0 and (attention.problem_occurrence_id is not null or attention.pending)"
)


def _artist_attention_sql(*, problems_only: bool = False) -> str:
    """Present artists with an active problem or a pending first lookup, one keyset page in name
    order, read from the per-artist attention rows (migration 0369) through their partial index."""
    wanted = ("attention.problem_occurrence_id is not null" if problems_only
              else "(attention.problem_occurrence_id is not null or attention.pending)")
    return _active_library_cte() + f"""
        select {_attention_columns_sql("true")},
          exists (
            select 1
            from library.musicbrainz_contribution_flags flags
            where flags.library_id = attention.library_id
              and flags.target_kind = 'artist'
              and flags.local_artist_id = attention.local_artist_id
              and flags.source = 'automatic'
          ) as musicbrainz_has_no_info
        from library.musicbrainz_artist_attention attention
        where attention.library_id = {_LIBRARY_ID_SQL}
          and attention.present_album_count > 0
          and {wanted}
          and {_AFTER_ARTIST_SQL}
          and {_ATTENTION_COUNTED_SQL}
        order by lower(attention.artist_name), attention.local_artist_id
        limit %(limit)s;
    """


def _status_changes_sql() -> str:
    """Artists whose status changed in a transaction the ``since_xmin`` snapshot had not seen, in
    stamp order; an artist that no longer needs attention comes back with no state."""
    return _active_library_cte() + f"""
        select {_attention_columns_sql(_ATTENTION_VISIBLE_SQL)},
          attention.changed_xid::text as changed_xid
        from library.musicbrainz_artist_attention attention
        where attention.library_id = {_LIBRARY_ID_SQL}
          and attention.changed_xid >= %(since_xmin)s::text::xid8
          and (attention.changed_xid, attention.local_artist_id) > (%(after_xid)s::text::xid8, %(after_id)s)
        order by attention.changed_xid, attention.local_artist_id
        limit %(limit)s;
    """


def _artist_review_sql(*, single_artist: bool) -> str:
    """Stored-projection review rows for present artists in the current library, one keyset page
    in name order (or one artist), driven by the per-artist attention rows (migration 0369).

    ``pending`` is reported only while a first lookup is queued or running.
    """
    selection = ("and attention.local_artist_id = %(local_artist_id)s" if single_artist
                 else f"and {_AFTER_ARTIST_SQL}\n          and {_ATTENTION_COUNTED_SQL}")
    page = "" if single_artist else "limit %(limit)s"
    return _active_library_cte() + f"""
        select
          attention.local_artist_id,
          attention.artist_name as local_artist_name,
          case
            when matches.state is not null then matches.state
            when job.state in ('queued', 'leased') then 'pending'
            else 'unmatched'
          end as match_state,
          matches.artist_mbid::text as artist_mbid,
          remote.canonical_name,
          remote.preferred_native_name as native_name,
          remote.disambiguation,
          remote.artist_kind,
          coalesce(country.country_name, country.country_code) as country,
          coalesce(genres.names, array[]::text[]) as genres,
          coalesce(matches.confidence, 0) as confidence,
          left(coalesce(problem.safe_display_context, matches.evidence_summary,
                        'Awaiting MusicBrainz review.'), 2048) as evidence_summary,
          {_problem_label_sql()} as unresolved_reason,
          problem.id as problem_occurrence_id,
          problem.reason_code as problem_reason_code,
          -- The albums that hold a song: a row kept, empty, for songs renamed onto another album is none.
          attention.present_album_count as local_album_count,
          matches.last_observed_at as last_checked_at,
          job.provider_observed_at as last_attempt_at,
          case when job.state in ('queued', 'retry_wait') then job.next_attempt_at end
            as next_attempt_at,
          case when matches.artist_mbid is not null
            then 'https://musicbrainz.org/artist/' || matches.artist_mbid::text
            else null
          end as musicbrainz_url
        from library.musicbrainz_artist_attention attention
        left join library.local_artist_musicbrainz_matches matches
          on matches.library_id = attention.library_id
         and matches.local_artist_id = attention.local_artist_id
        left join integration.musicbrainz_artists remote
          on remote.mbid = matches.artist_mbid
        left join lateral (
          select
            (array_agg(countries.country_code order by countries.country_code))[1] as country_code,
            (array_agg(countries.country_name order by countries.country_code))[1] as country_name
          from integration.musicbrainz_artist_countries countries
          where countries.artist_mbid = matches.artist_mbid
        ) country on true
        left join lateral (
          select array_agg(display.tag_name order by display.display_rank) as names
          from integration.musicbrainz_artist_display_genres display
          where display.artist_mbid = matches.artist_mbid
        ) genres on true
        left join library.metadata_enrichment_problems problem
          on problem.library_id = attention.library_id
         and problem.id = attention.problem_occurrence_id
        left join lateral (
          select jobs.state, jobs.next_attempt_at, jobs.provider_observed_at
          from ops.metadata_enrichment_jobs jobs
          where jobs.library_id = attention.library_id
            and jobs.local_artist_id = attention.local_artist_id
          order by jobs.updated_at desc, jobs.id desc
          limit 1
        ) job on true
        where attention.library_id = {_LIBRARY_ID_SQL}
          and attention.present_album_count > 0
          {selection}
        order by lower(attention.artist_name), attention.local_artist_id
        {page};
    """


def _artist_candidates_sql() -> str:
    return _active_library_cte() + """
        select
          candidates.artist_mbid::text as artist_mbid,
          remote.canonical_name,
          remote.preferred_native_name as native_name,
          remote.disambiguation,
          remote.artist_kind,
          coalesce(country.country_name, country.country_code) as country,
          candidates.candidate_score as confidence,
          candidates.evidence_summary,
          'https://musicbrainz.org/artist/' || candidates.artist_mbid::text as musicbrainz_url
        from active_library
        join library.local_artist_musicbrainz_candidates candidates
          on candidates.library_id = active_library.library_id
         and candidates.local_artist_id = %(local_artist_id)s
        join integration.musicbrainz_artists remote
          on remote.mbid = candidates.artist_mbid
        left join lateral (
          select
            (array_agg(countries.country_code order by countries.country_code))[1] as country_code,
            (array_agg(countries.country_name order by countries.country_code))[1] as country_name
          from integration.musicbrainz_artist_countries countries
          where countries.artist_mbid = candidates.artist_mbid
        ) country on true
        order by candidates.candidate_score desc, remote.canonical_name, candidates.artist_mbid;
    """


def _candidate_review_row(row: object) -> dict[str, object]:
    source = _row_mapping(row)
    result = {field: source.get(field) for field in _CANDIDATE_REVIEW_FIELDS}
    result["evidence_summary"] = _bounded_text(result.get("evidence_summary"), 2048)
    return result


_ATTENTION_FIELDS = (
    "local_artist_id",
    "local_artist_name",
    "match_state",
    "problem_occurrence_id",
    "problem_reason_code",
    "unresolved_reason",
    "local_album_count",
    "musicbrainz_has_no_info",
)


# After a statement head defining ``active_library``.
_ALBUM_ATTENTION_SQL = """
    , flagged as (
      -- "MBID: Album not found": no release of the artist has the album's title (S5).
      select flags.library_id, flags.album_key, %(not_found)s::text as label
      from active_library
      join library.musicbrainz_contribution_flags flags
        on flags.library_id = active_library.library_id and flags.target_kind = 'album'
       and flags.source = 'automatic' and flags.reason = 'missing_from_musicbrainz'
       and (%(album_key)s::text is null or flags.album_key = %(album_key)s::text)
      union
      -- "MBID: Extra local tracks": a song set MusicBrainz has on no release (0288).
      select leftovers.library_id, leftovers.album_key, %(extra)s::text
      from active_library
      join library.local_album_musicbrainz_leftovers leftovers
        on leftovers.library_id = active_library.library_id and leftovers.outcome = 'none'
       and (%(album_key)s::text is null or leftovers.album_key = %(album_key)s::text)
    ), labelled as (
      select library_id, album_key, array_agg(label order by label = %(not_found)s::text desc, label) as labels
      from flagged group by library_id, album_key
    )
    select albums.album_key, albums.title as album_title, albums.release_year as year, albums.cover_path,
           artists.id as local_artist_id, artists.name as artist_name, flags.labels
    from labelled flags
    join library.local_albums albums on albums.library_id = flags.library_id and albums.album_key = flags.album_key
    join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id
    where exists (select 1 from library.local_tracks tracks
                  join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
                  where tracks.library_id = albums.library_id and tracks.album_id = albums.id)
    order by albums.title, albums.album_key;
"""


# One album's candidate artists (``suggestions``), as "MBID: Artist undecided" lists them, the favoured
# first; each artist and its first country read by key. Shared with the Problematic Files index's label row.
ARTIST_UNDECIDED_CANDIDATES_SQL = """
      jsonb_agg(jsonb_build_object(
        'artist_mbid', suggestions.artist_mbid, 'canonical_name', remote.canonical_name,
        'disambiguation', remote.disambiguation, 'artist_kind', remote.artist_kind,
        'discogs_artist_id', remote.discogs_artist_id,
        'country', (select countries.country_code from integration.musicbrainz_artist_countries countries
                    where countries.artist_mbid = suggestions.artist_mbid order by countries.country_code limit 1),
        'found', suggestions.found_count, 'sampled', suggestions.sampled_count,
        'folder_album', suggestions.folder_album, 'favoured', suggestions.favoured)
        order by suggestions.favoured desc, suggestions.found_count desc, suggestions.artist_mbid)"""


# Starts from the stored suggestions (a handful of albums), never from the library. An album
# decided since, the library owner's choice included, or whose name is no longer split, is not listed.
_ARTIST_UNDECIDED_SQL = """
    select albums.album_key, albums.title as album_title, albums.release_year as year, albums.cover_path,
           albums.artist_id as local_artist_id, artists.name as artist_name,
           album_tracks.track_count, proposed.candidates
    from (
      select suggestions.library_id, suggestions.album_key, """ + ARTIST_UNDECIDED_CANDIDATES_SQL + """ as candidates
      from active_library
      join library.local_album_artist_suggestions suggestions
        on suggestions.library_id = active_library.library_id
       and (%(album_key)s::text is null or suggestions.album_key = %(album_key)s::text)
      join integration.musicbrainz_artists remote on remote.mbid = suggestions.artist_mbid
      group by suggestions.library_id, suggestions.album_key
    ) proposed
    join library.local_albums albums
      on albums.library_id = proposed.library_id and albums.album_key = proposed.album_key
    left join library.local_artists artists
      on artists.library_id = albums.library_id and artists.id = albums.artist_id
    join library.local_artist_musicbrainz_matches matches
      on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
     and matches.state = 'per_album'
    join lateral (
      select count(*)::integer as track_count
      from library.local_tracks tracks
      where tracks.library_id = albums.library_id and tracks.album_id = albums.id
    ) album_tracks on album_tracks.track_count > 0
    where not exists (
      select 1 from library.local_album_artist_identities identities
      where identities.library_id = albums.library_id and identities.album_key = albums.album_key)
    order by albums.title, albums.album_key;
"""


def _attention_row(row: object) -> dict[str, object]:
    source = _row_mapping(row)
    return {field: source.get(field) for field in _ATTENTION_FIELDS}


def _review_row(row: object) -> dict[str, object]:
    source = _row_mapping(row)
    result = {field: source.get(field) for field in _REVIEW_FIELDS}
    result["evidence_summary"] = _bounded_text(result.get("evidence_summary"), 2048)
    genres = result.get("genres")
    result["genres"] = list(genres)[:3] if isinstance(genres, (list, tuple)) else []
    return result


def _integer(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _positive_id(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("MusicBrainz persistence reference is invalid.")
    return value


def _aware_utc(value: object) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("MusicBrainz persistence timestamp must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _bounded_text(value: object, limit: int, *, required: bool = False) -> str:
    text = " ".join(str(value or "").split()).strip()[:limit]
    if required and not text:
        raise ValueError("Required MusicBrainz persistence text is missing.")
    return text


def _country_code(value: object) -> str | None:
    code = _bounded_text(value, 8).upper()
    return code if len(code) == 2 and code.isalpha() else None


def _confidence(value: object) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("MusicBrainz confidence is invalid.") from None
    if not 0 <= number <= 1:
        raise ValueError("MusicBrainz confidence is invalid.")
    return number


def _mbid(value: object) -> str:
    text = str(value or "").strip().lower()
    try:
        parsed = uuid.UUID(text)
    except (ValueError, AttributeError):
        raise ValueError("MusicBrainz artist identifier is invalid.") from None
    if parsed.int == 0 or str(parsed) != text:
        raise ValueError("MusicBrainz artist identifier is invalid.")
    return text


def _match_state(value: object) -> str:
    state = str(value or "").strip().casefold()
    if state not in {"pending", "matched", "ambiguous", "not_found", "conflict", "manual_review"}:
        raise ValueError("MusicBrainz artist match state is invalid.")
    return state


def _candidate_match_state(value: object) -> str:
    state = _match_state(value)
    if state == "matched":
        raise ValueError("Candidate replacement cannot select an artist match.")
    return state


def _automatic_match_state(state: object, artist: dict[str, object] | None) -> str:
    normalized = str(state or "").strip().casefold()
    if normalized == "matched" and artist:
        return "matched"
    if normalized in {"ambiguous", "not_found", "conflict", "manual_review", "per_album", "collaboration"}:
        return normalized
    return "pending"


def _artist_projection(
    artist: object,
    *,
    required: bool = False,
) -> dict[str, object] | None:
    if not isinstance(artist, Mapping):
        if required:
            raise ValueError("MusicBrainz artist projection is required.")
        return None
    projection = {
        "mbid": _mbid(artist.get("mbid")),
        "canonical_name": _bounded_text(artist.get("canonical_name"), 512, required=True),
        "sort_name": _bounded_text(artist.get("sort_name"), 512) or None,
        "preferred_native_name": _bounded_text(artist.get("preferred_native_name"), 512) or None,
        "artist_kind": _bounded_text(artist.get("artist_type") or artist.get("artist_kind"), 64) or None,
        "disambiguation": _bounded_text(artist.get("disambiguation"), 1024) or None,
        "country_code": _bounded_text(artist.get("country_code"), 8).upper() or None,
        "country_name": _bounded_text(artist.get("country_name"), 128) or None,
        # 0257: where MusicBrainz names no country, the area it gives ("Springfield") labels a split name.
        "area_mbid": _optional_mbid(artist.get("area_mbid")),
        "area_name": _bounded_text(artist.get("area_name"), 256) or None,
        "discogs_artist_id": _discogs_artist_id(artist.get("discogs_artist_id")),
        "aliases": _alias_rows(artist.get("aliases")),
        "tags": _artist_tag_rows(artist),
    }
    if projection["country_code"] and (
        len(str(projection["country_code"])) != 2 or not str(projection["country_code"]).isalpha()
    ):
        projection["country_code"] = None
    return projection


def _alias_rows(value: object) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    seen: set[str] = set()
    for raw in value if isinstance(value, list) else []:
        if not isinstance(raw, Mapping):
            continue
        name = _bounded_text(raw.get("name"), 512)
        normalized = _bounded_text(raw.get("normalized") or raw.get("normalized_name"), 512)
        if not name or not normalized or normalized in seen:
            continue
        seen.add(normalized)
        rows.append({
            "name": name,
            "normalized": normalized,
            "sort_name": _bounded_text(raw.get("sort_name"), 512) or None,
            "locale": _bounded_text(raw.get("locale"), 32) or None,
            "kind": _bounded_text(raw.get("type") or raw.get("kind"), 64) or None,
            "primary": bool(raw.get("primary")),
        })
        if len(rows) >= _MAX_ALIASES:
            break
    return rows


def _tag_rows(value: object) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    seen: set[str] = set()
    for raw in value if isinstance(value, list) else []:
        if not isinstance(raw, Mapping):
            continue
        name = _bounded_text(raw.get("name"), 256)
        normalized = _bounded_text(raw.get("normalized") or raw.get("normalized_name"), 256)
        if not name or not normalized or normalized in seen:
            continue
        seen.add(normalized)
        rows.append({
            "name": name,
            "normalized": normalized,
            "count": _integer(raw.get("count") if "count" in raw else raw.get("vote_count")),
            "is_genre": bool(raw.get("is_genre")),
        })
        if len(rows) >= _MAX_TAGS:
            break
    return rows


def _artist_tag_rows(artist: Mapping[str, object]) -> list[dict[str, object]]:
    rows = _tag_rows(artist.get("tags"))
    by_name = {str(row["normalized"]): row for row in rows}
    for genre in _tag_rows(artist.get("genres")):
        genre["is_genre"] = True
        existing = by_name.get(str(genre["normalized"]))
        if existing is not None:
            existing["count"] = genre["count"]
            existing["is_genre"] = True
            continue
        if len(rows) >= _MAX_TAGS:
            break
        rows.append(genre)
        by_name[str(genre["normalized"])] = genre
    return rows


def _candidate_rows(value: object) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    seen: set[str] = set()
    for raw in value if isinstance(value, list) else []:
        if not isinstance(raw, Mapping):
            continue
        mbid = _mbid(raw.get("artist_mbid") or raw.get("mbid"))
        if mbid in seen:
            continue
        seen.add(mbid)
        raw_score = raw.get("candidate_score") if "candidate_score" in raw else raw.get("score")
        try:
            score = float(raw_score)
        except (TypeError, ValueError):
            raise ValueError("MusicBrainz candidate confidence is invalid.") from None
        if 1 < score <= 100:
            score /= 100
        rows.append({
            "mbid": mbid,
            "canonical_name": _bounded_text(raw.get("canonical_name"), 512, required=True),
            "disambiguation": _bounded_text(raw.get("disambiguation"), 1024) or None,
            "artist_kind": _bounded_text(raw.get("artist_kind") or raw.get("artist_type"), 64) or None,
            "country_code": _country_code(raw.get("country_code")),
            "sort_name": _bounded_text(raw.get("sort_name"), 512) or None,
            "area_mbid": _optional_mbid(raw.get("area_mbid")),
            "area_name": _bounded_text(raw.get("area_name"), 256) or None,
            "score": _confidence(score),
            "evidence": _bounded_text(raw.get("evidence_summary"), 2048, required=True),
            "rejection": _bounded_text(raw.get("rejection_reason"), 512) or None,
        })
        if len(rows) >= _MAX_CANDIDATES:
            break
    return rows


def _projection_params(projection: dict[str, object] | None) -> dict[str, object]:
    projection = projection or {}
    return {
        "artist_mbid": projection.get("mbid"),
        "canonical_name": projection.get("canonical_name"),
        "sort_name": projection.get("sort_name"),
        "preferred_native_name": projection.get("preferred_native_name"),
        "artist_kind": projection.get("artist_kind"),
        "disambiguation": projection.get("disambiguation"),
        "country_code": projection.get("country_code"),
        "country_name": projection.get("country_name"),
        "area_mbid": projection.get("area_mbid"),
        "area_name": projection.get("area_name"),
        "discogs_artist_id": projection.get("discogs_artist_id"),
    }


def _discogs_artist_id(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 1 <= value <= 999_999_999_999 else None


def _alias_array_params(rows: list[dict[str, object]]) -> dict[str, object]:
    return {
        "alias_names": [row["name"] for row in rows],
        "alias_normalized": [row["normalized"] for row in rows],
        "alias_sort_names": [row["sort_name"] for row in rows],
        "alias_locales": [row["locale"] for row in rows],
        "alias_kinds": [row["kind"] for row in rows],
        "alias_primary": [row["primary"] for row in rows],
    }


def _tag_array_params(rows: list[dict[str, object]]) -> dict[str, object]:
    return {
        "tag_names": [row["name"] for row in rows],
        "tag_normalized": [row["normalized"] for row in rows],
        "tag_counts": [row["count"] for row in rows],
        "tag_is_genre": [row["is_genre"] for row in rows],
    }


def _candidate_array_params(rows: list[dict[str, object]]) -> dict[str, object]:
    return {
        "candidate_mbids": [row["mbid"] for row in rows],
        "candidate_names": [row["canonical_name"] for row in rows],
        "candidate_disambiguations": [row["disambiguation"] for row in rows],
        "candidate_kinds": [row["artist_kind"] for row in rows],
        "candidate_countries": [row["country_code"] for row in rows],
        "candidate_sort_names": [row["sort_name"] for row in rows],
        "candidate_area_mbids": [row["area_mbid"] for row in rows],
        "candidate_area_names": [row["area_name"] for row in rows],
        "candidate_scores": [row["score"] for row in rows],
        "candidate_evidence": [row["evidence"] for row in rows],
        "candidate_rejections": [row["rejection"] for row in rows],
    }


_PROVIDER_PROBLEM_REASONS = {
    "catch_up_pending": "musicbrainz_mirror_replication_pending",
    "provider_unavailable": "musicbrainz_provider_retry_exhausted",
    "rate_limited": "musicbrainz_provider_retry_exhausted",
}


def _album_evidence(evidence: object) -> str | None:
    """The albums behind a credited-name or disc match, as stored JSON."""
    if not isinstance(evidence, list):
        return None
    rows = []
    for item in evidence[:64]:
        if not isinstance(item, Mapping):
            continue
        rows.append({
            "local_album_id": _integer(item.get("local_album_id")) or None,
            "local_title": _bounded_text(item.get("local_title"), 512) or None,
            "release_group_mbid": _optional_mbid(item.get("release_group_mbid")),
            "release_mbid": _optional_mbid(item.get("release_mbid")),
            "disc_position": _integer(item.get("disc_position")) or None,
            "signals": sorted({str(signal) for signal in item.get("signals") or ()
                               if str(signal) in _ALBUM_SIGNALS}),
        })
    return json.dumps(rows) if rows else None


def _album_identities(identities: object) -> str:
    """The albums a MusicBrainz artist certainly holds, as JSON rows for the identity table."""
    rows = []
    for item in identities if isinstance(identities, list) else []:
        if not isinstance(item, Mapping):
            continue
        album_id, artist_mbid = _integer(item.get("local_album_id")), _optional_mbid(item.get("artist_mbid"))
        if not album_id or not artist_mbid:
            continue
        rows.append({
            "local_album_id": album_id, "artist_mbid": artist_mbid, "tag_differs": bool(item.get("tag_differs")),
            "evidence": {
                "local_title": _bounded_text(item.get("local_title"), 512) or None,
                "release_group_mbid": _optional_mbid(item.get("release_group_mbid")),
                "release_mbid": _optional_mbid(item.get("release_mbid")),
                "disc_position": _integer(item.get("disc_position")) or None,
                "signals": sorted({str(signal) for signal in item.get("signals") or () if str(signal) in _ALBUM_SIGNALS}),
                # A split name's undecided album: how it was decided.
                **_undecided_album_evidence(item),
            },
        })
    return json.dumps(rows)


def _album_suggestions(suggestions: object) -> list[dict[str, object]]:
    """The artists proposed for each undecided album, one row each."""
    rows = []
    for item in suggestions if isinstance(suggestions, list) else []:
        album_id = _integer(item.get("local_album_id"))
        favoured = _optional_mbid(item.get("favoured_mbid"))
        for artist in item.get("artists") or []:
            mbid = _optional_mbid(artist.get("artist_mbid"))
            if album_id and mbid:
                rows.append({
                    "local_album_id": album_id, "artist_mbid": mbid,
                    "found_count": _integer(artist.get("found")), "sampled_count": _integer(artist.get("sampled")),
                    "folder_album": _bounded_text(artist.get("folder_album"), 1024) or None,
                    "favoured": mbid == favoured,
                })
    return rows


_UNDECIDED_ALBUM_METHODS = frozenset({"recordings", "release", "folder"})


def _undecided_album_evidence(item: Mapping[str, object]) -> dict[str, object]:
    """The recordings sample and the counts it found, or the artist folder relative to its
    library root (never an absolute path)."""
    method = str(item.get("method") or "")
    if method not in _UNDECIDED_ALBUM_METHODS:
        return {}
    evidence: dict[str, object] = {"method": method}
    if method == "folder":
        folder = _bounded_text(item.get("folder"), 512)
        if folder and not (folder.startswith(("/", "\\")) or ":" in folder[:3]):
            evidence["folder"] = folder
        return evidence
    found = item.get("found") if isinstance(item.get("found"), Mapping) else {}
    evidence["sampled_titles"] = [_bounded_text(title, 512) for title in list(item.get("sampled_titles") or [])[:3]]
    evidence["found"] = {mbid: int(count) for mbid, count in
                         ((_optional_mbid(key), _integer(value)) for key, value in found.items()) if mbid}
    return evidence


def _optional_mbid(value: object) -> str | None:
    """A secondary identifier: None when missing or malformed, never an error."""
    try:
        return _mbid(value) if value else None
    except ValueError:
        return None


def _provider_problem_reason(classification: object) -> str | None:
    return _PROVIDER_PROBLEM_REASONS.get(str(classification or ""))


def _problem_params(
    *,
    local_artist_id: object,
    observed_at: datetime,
    job_id: object = None,
    provider_reason: str | None = None,
    provider_context: str = "MusicBrainz evidence requires review.",
) -> dict[str, object]:
    return {
        "local_artist_id": _positive_id(local_artist_id),
        "observed_at": observed_at,
        "job_id": _positive_id(job_id) if job_id is not None else None,
        "provider_reason": provider_reason,
        "provider_context": _bounded_text(provider_context, 2048, required=True),
    }


def _sync_problem_sql() -> str:
    """Make the artist's active MI-02 problem follow its stored match.

    Identity outcomes come from the match row as written, so a protected
    manual or matched decision never opens a problem. Provider and mirror
    catch-up problems open only while no durable identity outcome exists.
    A matched artist resolves every active problem.
    """
    return _active_library_cte() + """
        , desired as (
          select
            active_library.library_id,
            artists.id as local_artist_id,
            matches.state as match_state,
            matches.decision_source,
            case
              when matches.state = 'not_found' then 'musicbrainz_artist_not_found'
              when matches.state = 'ambiguous' then 'musicbrainz_artist_ambiguous'
              when matches.state = 'conflict' then 'musicbrainz_artist_metadata_conflict'
              when matches.state = 'manual_review' then 'musicbrainz_manual_review_required'
              -- A match its albums' release credits made stays to confirm until the library owner keeps it.
              when album_credit.unconfirmed then 'musicbrainz_manual_review_required'
              when matches.state is null or matches.state = 'pending'
                then %(provider_reason)s::text
              else null
            end as reason_code,
            left(
              case
                when matches.state in ('not_found', 'ambiguous', 'conflict', 'manual_review')
                     or album_credit.unconfirmed
                  then matches.evidence_summary
                else %(provider_context)s
              end,
              2048
            ) as safe_display_context,
            (
              select count(*)::integer
              from library.local_artist_musicbrainz_candidates candidates
              where candidates.library_id = active_library.library_id
                and candidates.local_artist_id = artists.id
            ) as candidate_count
          from active_library
          join library.local_artists artists
            on artists.library_id = active_library.library_id
           and artists.id = %(local_artist_id)s
          left join library.local_artist_musicbrainz_matches matches
            on matches.library_id = active_library.library_id
           and matches.local_artist_id = artists.id
          cross join lateral (
            select exists (
              select 1 from library.local_artist_musicbrainz_album_credit_matches credit
              where credit.library_id = active_library.library_id
                and credit.local_artist_id = artists.id
                and credit.status = 'unconfirmed'
                and matches.state = 'matched'
                and matches.decision_source = 'automatic'
                and credit.artist_mbid = matches.artist_mbid
            ) as unconfirmed
          ) album_credit
        ), resolved as (
          update library.metadata_enrichment_problems problems
          set lifecycle_state = 'resolved',
              resolved_at = %(observed_at)s,
              resolution_source = case
                when desired.match_state = 'matched'
                  then coalesce(desired.decision_source, 'automatic') || '_match'
                when desired.match_state = 'per_album' then 'automatic_per_album'
                when desired.match_state = 'collaboration' then 'automatic_collaboration'
                else 'reclassified'
              end
          from desired
          where problems.library_id = desired.library_id
            and problems.local_artist_id = desired.local_artist_id
            and problems.target_kind = 'artist'
            and problems.lifecycle_state = 'active'
            and problems.reason_code is distinct from desired.reason_code
            and (desired.match_state in ('matched', 'per_album', 'collaboration') or desired.reason_code is not null)
          returning problems.id
        )
        insert into library.metadata_enrichment_problems (
          library_id, local_artist_id, target_kind, reason_code, lifecycle_state,
          safe_display_context, candidate_count, related_job_id, observed_at,
          first_observed_at, last_observed_at
        )
        select desired.library_id, desired.local_artist_id, 'artist', desired.reason_code,
               'active', desired.safe_display_context, desired.candidate_count,
               %(job_id)s, %(observed_at)s, %(observed_at)s, %(observed_at)s
        from desired
        where desired.reason_code is not null
        on conflict (library_id, local_artist_id, reason_code) where lifecycle_state = 'active'
        do update set
          safe_display_context = excluded.safe_display_context,
          candidate_count = excluded.candidate_count,
          related_job_id = coalesce(
            excluded.related_job_id,
            library.metadata_enrichment_problems.related_job_id
          ),
          observed_at = excluded.observed_at,
          last_observed_at = excluded.last_observed_at;
    """


def _upsert_identity_artists_sql() -> str:
    """The MusicBrainz artists a split artist's albums belong to, so their identities resolve,
    with their country codes (the "Twin Name (Poland)" label needs it). A re-check that brings no
    country never removes a stored one."""
    return """
        with rows as (
          select * from jsonb_to_recordset(%(identity_artists)s::jsonb) as rows(
            mbid uuid, canonical_name text, sort_name text, preferred_native_name text, artist_kind text,
            disambiguation text, discogs_artist_id bigint, country_code text, area_mbid uuid, area_name text)
        ), upserted as (
          insert into integration.musicbrainz_artists (
            mbid, canonical_name, sort_name, preferred_native_name, artist_kind,
            disambiguation, discogs_artist_id, area_mbid, area_name, refreshed_at, created_at, updated_at
          )
          select rows.mbid, rows.canonical_name, rows.sort_name, rows.preferred_native_name, rows.artist_kind,
                 rows.disambiguation, rows.discogs_artist_id, rows.area_mbid, rows.area_name,
                 %(observed_at)s, %(observed_at)s, %(observed_at)s
          from rows
          on conflict (mbid) do update
          -- A listing from album credits alone never blanks what a full lookup stored.
          set canonical_name = excluded.canonical_name,
              sort_name = coalesce(excluded.sort_name, integration.musicbrainz_artists.sort_name),
              artist_kind = coalesce(excluded.artist_kind, integration.musicbrainz_artists.artist_kind),
              disambiguation = coalesce(excluded.disambiguation, integration.musicbrainz_artists.disambiguation),
              area_mbid = coalesce(excluded.area_mbid, integration.musicbrainz_artists.area_mbid),
              area_name = coalesce(excluded.area_name, integration.musicbrainz_artists.area_name),
              updated_at = excluded.updated_at
          returning mbid
        )
        insert into integration.musicbrainz_artist_countries (artist_mbid, country_code, provenance, observed_at)
        select rows.mbid, rows.country_code, 'musicbrainz', %(observed_at)s
        from rows
        join upserted on upserted.mbid = rows.mbid
        where rows.country_code is not null
        on conflict (artist_mbid, country_code) do nothing;
    """


def _replace_album_identities_sql(*, clear_suggestions: bool = False) -> str:
    """An artist's automatic album identities become exactly this re-check's certain albums;
    a library owner's own album choice is kept. Only rows that change are written: 0258 marks the
    gallery out of date when an identity is added, removed or names another artist, so a
    re-check that decides the same albums must leave them untouched.

    ``clear_suggestions``: the re-check's suggestions replace the artist's in the same statement, apart from
    albums it could not check (``%(unchecked_album_ids)s``)."""
    cleared = """
        ), cleared as (
          delete from library.local_album_artist_suggestions suggestions
          using artist_albums
          where suggestions.library_id = artist_albums.library_id
            and suggestions.album_key = artist_albums.album_key
            and not (artist_albums.id = any(%(unchecked_album_ids)s::bigint[]))
          returning 1""" if clear_suggestions else ""
    return _active_library_cte() + """
        , artist_albums as (
          select albums.id, albums.library_id, albums.album_key
          from active_library
          join library.local_albums albums
            on albums.library_id = active_library.library_id
           and albums.artist_id = %(local_artist_id)s
        ), wanted as (
          select artist_albums.library_id, artist_albums.album_key, rows.artist_mbid, rows.evidence, rows.tag_differs
          from jsonb_to_recordset(%(album_identities)s::jsonb)
            as rows(local_album_id bigint, artist_mbid uuid, tag_differs boolean, evidence jsonb)
          join artist_albums on artist_albums.id = rows.local_album_id
        ), removed as (
          delete from library.local_album_artist_identities identities
          using artist_albums
          where identities.library_id = artist_albums.library_id
            and identities.album_key = artist_albums.album_key
            and identities.decision_source = 'automatic'
            -- A split name's album filed by its own certain release (the release matcher's) stays.
            and identities.evidence ->> 'method' is distinct from 'release'
            and not exists (select 1 from wanted where wanted.library_id = identities.library_id
                                                   and wanted.album_key = identities.album_key)
          returning 1""" + cleared + """
        )
        insert into library.local_album_artist_identities (
          library_id, album_key, artist_mbid, decision_source, evidence, tag_differs,
          matcher_version, created_at, updated_at
        )
        select wanted.library_id, wanted.album_key, wanted.artist_mbid, 'automatic',
               wanted.evidence, wanted.tag_differs, %(matcher_version)s, %(observed_at)s, %(observed_at)s
        from (select count(*) from removed) removed_count
        cross join wanted
        on conflict (library_id, album_key) do update
        set artist_mbid = excluded.artist_mbid,
            evidence = excluded.evidence,
            tag_differs = excluded.tag_differs,
            matcher_version = excluded.matcher_version,
            updated_at = excluded.updated_at
        where library.local_album_artist_identities.decision_source <> 'manual'
          and (library.local_album_artist_identities.artist_mbid, library.local_album_artist_identities.evidence,
               library.local_album_artist_identities.tag_differs, library.local_album_artist_identities.matcher_version)
              is distinct from (excluded.artist_mbid, excluded.evidence, excluded.tag_differs, excluded.matcher_version);
    """


# The folders holding the files of the album ``albums`` names, as "<root id>:<path under that root>" with forward
# slashes: one row, or none for an album with no file under its root. No absolute path.
_FOLDERS_OF_ALBUM_SQL = """
    select album_tracks.album_id,
           json_agg(distinct roots.id::text || ':' || case
             when strpos(under_root.rest, '/') > 0
             then regexp_replace(under_root.rest, '/[^/]*$', '') else '' end) as folders
    from library.local_tracks album_tracks
    join library.local_track_files files
      on files.track_id = album_tracks.id and files.scan_cache_stale is false
    join library.library_roots roots on roots.id = files.library_root_id
    cross join lateral (
      select substr(translate(files.private_path, chr(92), '/'),
                    length(rtrim(translate(roots.root_path, chr(92), '/'), '/')) + 2) as rest
    ) under_root
    where album_tracks.library_id = albums.library_id and album_tracks.album_id = albums.id
      and starts_with(lower(translate(files.private_path, chr(92), '/')),
                      lower(rtrim(translate(roots.root_path, chr(92), '/'), '/')) || '/')
    group by album_tracks.album_id
"""


def _insert_album_suggestions_sql() -> str:
    """Only for the artist's albums still without an identity: one decided since, the library owner's
    choice included, gets no suggestion. Writes no identity."""
    return _active_library_cte() + """
        insert into library.local_album_artist_suggestions (
          library_id, album_key, artist_mbid, found_count, sampled_count, folder_album, favoured,
          matcher_version, observed_at
        )
        select albums.library_id, albums.album_key, remote.mbid, rows.found_count, rows.sampled_count,
               rows.folder_album, rows.favoured, %(matcher_version)s, %(observed_at)s
        from jsonb_to_recordset(%(album_suggestions)s::jsonb) as rows(
          local_album_id bigint, artist_mbid uuid, found_count integer, sampled_count integer,
          folder_album text, favoured boolean)
        cross join active_library
        join library.local_albums albums
          on albums.id = rows.local_album_id and albums.library_id = active_library.library_id
         and albums.artist_id = %(local_artist_id)s
        join integration.musicbrainz_artists remote on remote.mbid = rows.artist_mbid
        where not exists (
          select 1 from library.local_album_artist_identities identities
          where identities.library_id = albums.library_id and identities.album_key = albums.album_key)
        on conflict (library_id, album_key, artist_mbid) do nothing;
    """


def _delete_candidates_sql() -> str:
    return _active_library_cte() + """
        , active_artist as (
          select artists.id, active_library.library_id
          from active_library
          join library.local_artists artists
            on artists.library_id = active_library.library_id
           and artists.id = %(local_artist_id)s
          for key share of artists
        )
        delete from library.local_artist_musicbrainz_candidates candidates
        using active_artist
        where candidates.library_id = active_artist.library_id
          and candidates.local_artist_id = active_artist.id;
    """


def _upsert_candidate_artists_sql() -> str:
    return _active_library_cte() + """
        , active_artist as (
          select artists.id
          from active_library
          join library.local_artists artists
            on artists.library_id = active_library.library_id
           and artists.id = %(local_artist_id)s
        )
        , candidate_rows as (
          select rows.*
          from active_artist
          cross join unnest(
            %(candidate_mbids)s::uuid[], %(candidate_names)s::text[],
            %(candidate_disambiguations)s::text[], %(candidate_kinds)s::text[],
            %(candidate_countries)s::text[], %(candidate_sort_names)s::text[],
            %(candidate_area_mbids)s::uuid[], %(candidate_area_names)s::text[]
          ) as rows(mbid, canonical_name, disambiguation, artist_kind, country_code,
                    sort_name, area_mbid, area_name)
        ), upserted as (
          insert into integration.musicbrainz_artists (
            mbid, canonical_name, disambiguation, artist_kind, sort_name, area_mbid, area_name,
            refreshed_at, created_at, updated_at
          )
          select mbid, canonical_name, disambiguation, artist_kind, sort_name, area_mbid, area_name,
                 %(observed_at)s, %(observed_at)s, %(observed_at)s
          from candidate_rows
          on conflict (mbid) do update
          set canonical_name = excluded.canonical_name,
              disambiguation = coalesce(excluded.disambiguation, integration.musicbrainz_artists.disambiguation),
              artist_kind = coalesce(excluded.artist_kind, integration.musicbrainz_artists.artist_kind),
              sort_name = coalesce(excluded.sort_name, integration.musicbrainz_artists.sort_name),
              area_mbid = coalesce(excluded.area_mbid, integration.musicbrainz_artists.area_mbid),
              area_name = coalesce(excluded.area_name, integration.musicbrainz_artists.area_name),
              refreshed_at = excluded.refreshed_at,
              updated_at = excluded.updated_at
          returning mbid
        )
        insert into integration.musicbrainz_artist_countries (
          artist_mbid, country_code, provenance, observed_at
        )
        select candidate_rows.mbid, candidate_rows.country_code,
               'musicbrainz_lookup', %(observed_at)s
        from candidate_rows
        join upserted on upserted.mbid = candidate_rows.mbid
        where candidate_rows.country_code is not null
        on conflict (artist_mbid, country_code) do nothing;
    """


def _insert_candidates_sql() -> str:
    return _active_library_cte() + """
        insert into library.local_artist_musicbrainz_candidates (
          library_id, local_artist_id, artist_mbid, candidate_score,
          evidence_summary, rejection_reason, observed_at
        )
        select active_library.library_id, artists.id, rows.mbid, rows.score,
               rows.evidence, rows.rejection, %(observed_at)s
        from active_library
        join library.local_artists artists
          on artists.library_id = active_library.library_id
         and artists.id = %(local_artist_id)s
        cross join unnest(
          %(candidate_mbids)s::uuid[], %(candidate_scores)s::numeric[],
          %(candidate_evidence)s::text[], %(candidate_rejections)s::text[]
        ) as rows(mbid, score, evidence, rejection);
    """


def _upsert_candidate_match_sql() -> str:
    return _active_library_cte() + """
        , upserted as (
          insert into library.local_artist_musicbrainz_matches (
            library_id, local_artist_id, state, decision_source, confidence,
            evidence_summary, provider_classification, provider_observed_at,
            first_observed_at, last_observed_at, created_at, updated_at
          )
          select active_library.library_id, artists.id, %(match_state)s,
                 'automatic', 0, %(evidence_summary)s, %(match_state)s,
                 %(observed_at)s, %(observed_at)s, %(observed_at)s,
                 %(observed_at)s, %(observed_at)s
          from active_library
          join library.local_artists artists
            on artists.library_id = active_library.library_id
           and artists.id = %(local_artist_id)s
          on conflict (library_id, local_artist_id) do update
          set state = excluded.state,
              associated_artist_mbids = null,
              confidence = excluded.confidence,
              evidence_summary = excluded.evidence_summary,
              provider_classification = excluded.provider_classification,
              provider_observed_at = excluded.provider_observed_at,
              last_observed_at = excluded.last_observed_at,
              updated_at = excluded.updated_at
          where library.local_artist_musicbrainz_matches.decision_source <> 'manual'
            and not (
              library.local_artist_musicbrainz_matches.state = 'matched'
              and library.local_artist_musicbrainz_matches.artist_mbid is not null
              and %(match_state)s <> 'conflict'
            )
          returning 1
        )
        select count(*)::integer as candidate_count
        from library.local_artist_musicbrainz_candidates candidates
        join active_library on active_library.library_id = candidates.library_id
        where candidates.local_artist_id = %(local_artist_id)s;
    """


def _mark_matcher_version_sql() -> str:
    """Record that the current matcher decided (or confirmed) an automatic row,
    including a protected match the new evidence left in place."""
    return _active_library_cte() + """
        update library.local_artist_musicbrainz_matches matches
        set matcher_version = %(matcher_version)s
        from active_library
        where matches.library_id = active_library.library_id
          and matches.local_artist_id = %(local_artist_id)s
          and matches.decision_source <> 'manual'
          and matches.matcher_version < %(matcher_version)s;
    """


def _automatic_outcome_sql() -> str:
    return _active_library_cte() + """
        , active_artist as (
          select artists.id, active_library.library_id,
                 """ + _PRESENT_ALBUM_ARTIST_SQL + """ as is_present
          from active_library
          join library.local_artists artists
            on artists.library_id = active_library.library_id
           and artists.id = %(local_artist_id)s
          for key share of artists
        ), upsert_artist as (
          insert into integration.musicbrainz_artists (
            mbid, canonical_name, sort_name, preferred_native_name, artist_kind,
            disambiguation, discogs_artist_id, area_mbid, area_name, refreshed_at, created_at, updated_at
          )
          select %(artist_mbid)s::uuid, %(canonical_name)s, %(sort_name)s,
                 %(preferred_native_name)s, %(artist_kind)s, %(disambiguation)s,
                 %(discogs_artist_id)s::bigint, %(area_mbid)s::uuid, %(area_name)s,
                 %(observed_at)s, %(observed_at)s, %(observed_at)s
          from active_artist
          where %(artist_mbid)s::uuid is not null
          on conflict (mbid) do update
          set canonical_name = excluded.canonical_name,
              sort_name = excluded.sort_name,
              preferred_native_name = excluded.preferred_native_name,
              artist_kind = excluded.artist_kind,
              disambiguation = excluded.disambiguation,
              discogs_artist_id = excluded.discogs_artist_id,
              -- 0257: a lookup without an area never blanks a stored one.
              area_mbid = coalesce(excluded.area_mbid, integration.musicbrainz_artists.area_mbid),
              area_name = coalesce(excluded.area_name, integration.musicbrainz_artists.area_name),
              refreshed_at = excluded.refreshed_at,
              updated_at = excluded.updated_at
          returning mbid
        ), removed_aliases as (
          delete from integration.musicbrainz_artist_aliases aliases
          using upsert_artist
          where aliases.artist_mbid = upsert_artist.mbid
          returning 1
        ), inserted_aliases as (
          insert into integration.musicbrainz_artist_aliases (
            artist_mbid, alias_name, alias_normalized, sort_name, locale,
            alias_kind, is_primary_for_locale, provenance, observed_at
          )
          select upsert_artist.mbid, rows.name, rows.normalized, rows.sort_name,
                 rows.locale, rows.kind, rows.is_primary, 'musicbrainz',
                 %(observed_at)s
          from upsert_artist
          cross join (select count(*) from removed_aliases) removed
          cross join unnest(
            %(alias_names)s::text[], %(alias_normalized)s::text[],
            %(alias_sort_names)s::text[], %(alias_locales)s::text[],
            %(alias_kinds)s::text[], %(alias_primary)s::boolean[]
          ) as rows(name, normalized, sort_name, locale, kind, is_primary)
          returning 1
        ), removed_countries as (
          delete from integration.musicbrainz_artist_countries countries
          using upsert_artist
          where countries.artist_mbid = upsert_artist.mbid
          returning 1
        ), inserted_country as (
          insert into integration.musicbrainz_artist_countries (
            artist_mbid, country_code, country_name, provenance, observed_at
          )
          select upsert_artist.mbid, %(country_code)s, %(country_name)s,
                 'musicbrainz', %(observed_at)s
          from upsert_artist
          cross join (select count(*) from removed_countries) removed
          where %(country_code)s::text is not null
          returning 1
        ), removed_tags as (
          delete from integration.musicbrainz_artist_tags tags
          using upsert_artist
          where tags.artist_mbid = upsert_artist.mbid
          returning 1
        ), inserted_tags as (
          insert into integration.musicbrainz_artist_tags (
            artist_mbid, tag_name, tag_normalized, vote_count, is_genre,
            provenance, observed_at
          )
          select upsert_artist.mbid, rows.name, rows.normalized, rows.vote_count,
                 rows.is_genre, 'musicbrainz', %(observed_at)s
          from upsert_artist
          cross join (select count(*) from removed_tags) removed
          cross join unnest(
            %(tag_names)s::text[], %(tag_normalized)s::text[],
            %(tag_counts)s::integer[], %(tag_is_genre)s::boolean[]
          ) as rows(name, normalized, vote_count, is_genre)
          returning 1
        ), upsert_match as (
          insert into library.local_artist_musicbrainz_matches (
            library_id, local_artist_id, artist_mbid, state, decision_source,
            confidence, evidence_summary, selected_at, last_verified_at,
            provider_classification, provider_observed_at, first_observed_at,
            last_observed_at, created_at, updated_at, credit_name, album_evidence,
            associated_artist_mbids
          )
          select active_artist.library_id, active_artist.id,
                 (select mbid from upsert_artist), %(match_state)s, 'automatic',
                 %(confidence)s, %(evidence_summary)s,
                 case when %(match_state)s = 'matched' then %(observed_at)s else null end,
                 case when %(match_state)s = 'matched' then %(observed_at)s else null end,
                 %(provider_state)s, %(observed_at)s, %(observed_at)s,
                 %(observed_at)s, %(observed_at)s, %(observed_at)s,
                 case when %(match_state)s = 'matched' then %(credit_name)s else null end,
                 case when %(match_state)s = 'matched' then %(album_evidence)s::jsonb else null end,
                 -- 0178's person-plus-band column is no longer written (owner 2026-11-14);
                 -- every outcome clears a stale value.
                 null::uuid[]
          from active_artist
          where active_artist.is_present or %(provider_state)s = 'not_present'
          on conflict (library_id, local_artist_id) do update
          set artist_mbid = excluded.artist_mbid,
              state = excluded.state,
              credit_name = excluded.credit_name,
              album_evidence = excluded.album_evidence,
              associated_artist_mbids = excluded.associated_artist_mbids,
              confidence = excluded.confidence,
              evidence_summary = excluded.evidence_summary,
              selected_at = excluded.selected_at,
              last_verified_at = excluded.last_verified_at,
              provider_classification = excluded.provider_classification,
              provider_observed_at = excluded.provider_observed_at,
              last_observed_at = excluded.last_observed_at,
              updated_at = excluded.updated_at
          where library.local_artist_musicbrainz_matches.decision_source <> 'manual'
            and not (
              library.local_artist_musicbrainz_matches.state = 'matched'
              and library.local_artist_musicbrainz_matches.artist_mbid is not null
              and %(match_state)s not in ('matched', 'per_album')
            )
            -- A settled collaboration gives way only to a confident outcome.
            and not (
              library.local_artist_musicbrainz_matches.state = 'collaboration'
              and %(match_state)s not in ('matched', 'per_album', 'collaboration')
            )
          returning 1
        )
        select
          exists (
            select 1
            from library.local_artist_musicbrainz_matches protected_match
            join active_artist
              on active_artist.library_id = protected_match.library_id
             and active_artist.id = protected_match.local_artist_id
            where protected_match.decision_source = 'manual'
          )
          or not exists (select 1 from upsert_match) as protected;
    """


def _manual_artist_sql() -> str:
    return _authorized_artist_cte() + """
        insert into integration.musicbrainz_artists (
          mbid, canonical_name, sort_name, preferred_native_name, artist_kind,
          disambiguation, discogs_artist_id, area_mbid, area_name, refreshed_at, created_at, updated_at
        )
        select %(artist_mbid)s::uuid, %(canonical_name)s, %(sort_name)s,
               %(preferred_native_name)s, %(artist_kind)s, %(disambiguation)s,
               %(discogs_artist_id)s::bigint, %(area_mbid)s::uuid, %(area_name)s,
                 %(observed_at)s, %(observed_at)s, %(observed_at)s
        from authorized_artist
        on conflict (mbid) do update
        set canonical_name = excluded.canonical_name,
            sort_name = excluded.sort_name,
            preferred_native_name = excluded.preferred_native_name,
            artist_kind = excluded.artist_kind,
            disambiguation = excluded.disambiguation,
            discogs_artist_id = excluded.discogs_artist_id,
            -- 0257: a lookup without an area never blanks a stored one.
            area_mbid = coalesce(excluded.area_mbid, integration.musicbrainz_artists.area_mbid),
            area_name = coalesce(excluded.area_name, integration.musicbrainz_artists.area_name),
            refreshed_at = excluded.refreshed_at,
            updated_at = excluded.updated_at;
    """


def _matched_artist_cte() -> str:
    return _active_library_cte() + """
        , matched_artist as (
          select matches.artist_mbid
          from active_library
          join library.local_artist_musicbrainz_matches matches
            on matches.library_id = active_library.library_id
           and matches.local_artist_id = %(local_artist_id)s
           and matches.state = 'matched'
           and matches.artist_mbid = %(artist_mbid)s::uuid
        )
    """


def _refresh_artist_sql() -> str:
    return _matched_artist_cte() + """
        , refreshed_artist as (
          insert into integration.musicbrainz_artists (
            mbid, canonical_name, sort_name, preferred_native_name, artist_kind,
            disambiguation, discogs_artist_id, area_mbid, area_name, refreshed_at, created_at, updated_at
          )
          select artist_mbid, %(canonical_name)s, %(sort_name)s,
                 %(preferred_native_name)s, %(artist_kind)s, %(disambiguation)s,
                 %(discogs_artist_id)s::bigint, %(area_mbid)s::uuid, %(area_name)s,
                 %(observed_at)s, %(observed_at)s, %(observed_at)s
          from matched_artist
          on conflict (mbid) do update
          set canonical_name = excluded.canonical_name,
              sort_name = excluded.sort_name,
              preferred_native_name = excluded.preferred_native_name,
              artist_kind = excluded.artist_kind,
              disambiguation = excluded.disambiguation,
              discogs_artist_id = excluded.discogs_artist_id,
              -- 0257: a lookup without an area never blanks a stored one.
              area_mbid = coalesce(excluded.area_mbid, integration.musicbrainz_artists.area_mbid),
              area_name = coalesce(excluded.area_name, integration.musicbrainz_artists.area_name),
              refreshed_at = excluded.refreshed_at,
              updated_at = excluded.updated_at
          returning true as refreshed
        )
        update library.local_artist_musicbrainz_matches matches
        set last_verified_at = %(observed_at)s,
            updated_at = %(observed_at)s
        from active_library, refreshed_artist
        where matches.library_id = active_library.library_id
          and matches.local_artist_id = %(local_artist_id)s
          and matches.state = 'matched'
          and matches.artist_mbid = %(artist_mbid)s::uuid
        returning refreshed_artist.refreshed;
    """


# An artist found by its albums alone is the tag's only under one of its names (musicbrainz_corrections_postgres.
# _ARTIST_NAMES_SQL), which this write may have changed: its albums with a stored change of album artist are compared
# again. By key: this artist's albums, and those of which it is the identity.
_MARK_RENAMED_ALBUMS_SQL = """
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select found.id
    from (select matched.id, matched.library_id, matched.album_key
          from library.local_artist_musicbrainz_matches matches
          join library.local_albums matched
            on matched.artist_id = matches.local_artist_id and matched.library_id = matches.library_id
          where matches.local_artist_id = %(local_artist_id)s and matches.artist_mbid = %(artist_mbid)s::uuid
            and matches.credit_name is not null and matches.decision_source <> 'manual'
          union
          select identified.id, identified.library_id, identified.album_key
          from library.local_album_artist_identities identity
          join library.local_albums identified
            on identified.library_id = identity.library_id and identified.album_key = identity.album_key
          where identity.artist_mbid = %(artist_mbid)s::uuid and identity.tag_differs
            and identity.decision_source <> 'manual') found
    -- Looked up album by album: as a join, a large library's stored changes were all read.
    cross join lateral (select 1 from library.local_album_musicbrainz_correction_rows correction
                        where correction.library_id = found.library_id and correction.album_key = found.album_key
                          and correction.field = 'album_artist'
                        limit 1) changed
"""


def _refresh_aliases_sql() -> str:
    return _matched_artist_cte() + """
        , removed as (
          delete from integration.musicbrainz_artist_aliases aliases
          using matched_artist
          where aliases.artist_mbid = matched_artist.artist_mbid
          returning 1
        )
        insert into integration.musicbrainz_artist_aliases (
          artist_mbid, alias_name, alias_normalized, sort_name, locale,
          alias_kind, is_primary_for_locale, provenance, observed_at
        )
        select matched_artist.artist_mbid, rows.name, rows.normalized,
               rows.sort_name, rows.locale, rows.kind, rows.is_primary,
               'musicbrainz', %(observed_at)s
        from matched_artist
        cross join (select count(*) from removed) removed_count
        cross join unnest(
          %(alias_names)s::text[], %(alias_normalized)s::text[],
          %(alias_sort_names)s::text[], %(alias_locales)s::text[],
          %(alias_kinds)s::text[], %(alias_primary)s::boolean[]
        ) as rows(name, normalized, sort_name, locale, kind, is_primary);
    """


def _refresh_country_sql() -> str:
    return _matched_artist_cte() + """
        , removed as (
          delete from integration.musicbrainz_artist_countries countries
          using matched_artist
          where countries.artist_mbid = matched_artist.artist_mbid
          returning 1
        )
        insert into integration.musicbrainz_artist_countries (
          artist_mbid, country_code, country_name, provenance, observed_at
        )
        select matched_artist.artist_mbid, %(country_code)s, %(country_name)s,
               'musicbrainz', %(observed_at)s
        from matched_artist
        cross join (select count(*) from removed) removed_count
        where %(country_code)s::text is not null;
    """


def _refresh_tags_sql() -> str:
    return _matched_artist_cte() + """
        , removed as (
          delete from integration.musicbrainz_artist_tags tags
          using matched_artist
          where tags.artist_mbid = matched_artist.artist_mbid
          returning 1
        )
    """ + _insert_artist_tags_sql(source="matched_artist", barrier="removed")


def _manual_aliases_sql() -> str:
    return _authorized_artist_cte() + """
        , removed as (
          delete from integration.musicbrainz_artist_aliases aliases
          using authorized_artist
          where aliases.artist_mbid = %(artist_mbid)s::uuid
          returning 1
        )
        insert into integration.musicbrainz_artist_aliases (
          artist_mbid, alias_name, alias_normalized, sort_name, locale,
          alias_kind, is_primary_for_locale, provenance, observed_at
        )
        select %(artist_mbid)s::uuid, rows.name, rows.normalized,
               rows.sort_name, rows.locale, rows.kind, rows.is_primary,
               'musicbrainz', %(observed_at)s
        from authorized_artist
        cross join (select count(*) from removed) removed_count
        cross join unnest(
          %(alias_names)s::text[], %(alias_normalized)s::text[],
          %(alias_sort_names)s::text[], %(alias_locales)s::text[],
          %(alias_kinds)s::text[], %(alias_primary)s::boolean[]
        ) as rows(name, normalized, sort_name, locale, kind, is_primary);
    """


def _manual_country_sql() -> str:
    return _authorized_artist_cte() + """
        , removed as (
          delete from integration.musicbrainz_artist_countries countries
          using authorized_artist
          where countries.artist_mbid = %(artist_mbid)s::uuid
          returning 1
        )
        insert into integration.musicbrainz_artist_countries (
          artist_mbid, country_code, country_name, provenance, observed_at
        )
        select %(artist_mbid)s::uuid, %(country_code)s, %(country_name)s,
               'musicbrainz', %(observed_at)s
        from authorized_artist
        cross join (select count(*) from removed) removed_count
        where %(country_code)s::text is not null;
    """


def _manual_tags_sql() -> str:
    return _authorized_artist_cte() + """
        , removed as (
          delete from integration.musicbrainz_artist_tags tags
          using authorized_artist
          where tags.artist_mbid = %(artist_mbid)s::uuid
          returning 1
        )
    """ + _insert_artist_tags_sql(source="authorized_artist", barrier="removed")


def _manual_decision_sql() -> tuple[str, ...]:
    """The library owner's assignment of an artist already stored: the match, its job, then the assertion,
    album-credit review and audit (it answers whether the assignment was made)."""
    return _manual_match_sql(), _manual_job_completion_sql(), _manual_record_sql()


def _manual_match_sql() -> str:
    return _authorized_artist_cte() + """
        insert into library.local_artist_musicbrainz_matches (
          library_id, local_artist_id, artist_mbid, state, decision_source,
          confidence, evidence_summary, selected_at, decided_by_account_id,
          last_verified_at, provider_classification, provider_observed_at,
          first_observed_at, last_observed_at, created_at, updated_at
        )
        select library_id, local_artist_id, %(artist_mbid)s::uuid, 'matched',
               'manual', %(confidence)s, %(evidence_summary)s, %(observed_at)s,
               %(actor_account_id)s, %(observed_at)s, 'manual', %(observed_at)s,
               %(observed_at)s, %(observed_at)s, %(observed_at)s, %(observed_at)s
        from authorized_artist
        on conflict (library_id, local_artist_id) do update
        set artist_mbid = excluded.artist_mbid,
            state = 'matched',
            decision_source = 'manual',
            associated_artist_mbids = null,
            confidence = excluded.confidence,
            evidence_summary = excluded.evidence_summary,
            selected_at = excluded.selected_at,
            decided_by_account_id = excluded.decided_by_account_id,
            last_verified_at = excluded.last_verified_at,
            provider_classification = excluded.provider_classification,
            provider_observed_at = excluded.provider_observed_at,
            last_observed_at = excluded.last_observed_at,
            updated_at = excluded.updated_at;
    """


def _manual_job_completion_sql() -> str:
    return _authorized_artist_cte() + """
        update ops.metadata_enrichment_jobs jobs
        set state = 'succeeded',
            lease_owner = null,
            lease_expires_at = null,
            provider_classification = 'manual',
            provider_observed_at = %(observed_at)s,
            last_error = null,
            completed_at = %(observed_at)s,
            updated_at = %(observed_at)s
        from authorized_artist
        where jobs.library_id = authorized_artist.library_id
          and jobs.local_artist_id = authorized_artist.local_artist_id
          and jobs.target_kind = 'artist'
          and jobs.job_kind <> '""" + ALBUM_COMPARISON_JOB_KIND + """'
          and jobs.state in ('queued', 'leased', 'retry_wait');
    """


# The assigned artist's albums are compared again at once, as after an automatic match. One row by its key: a
# comparison already waiting is due now, and one at work starts again, its worker's lease gone, since it compares
# under the match before this one. An artist with no album to compare leaves a job that finds nothing to do.
_COMPARE_ASSIGNED_ALBUMS_SQL = _active_library_cte() + """
    insert into ops.metadata_enrichment_jobs (
      library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
    select library_id, %(local_artist_id)s, 'artist', '""" + ALBUM_COMPARISON_JOB_KIND + """',
           'artist_identity_changed', 'queued', %(observed_at)s, %(observed_at)s, %(observed_at)s
    from active_library
    on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
    do update set reason = excluded.reason, state = 'queued', lease_owner = null, lease_expires_at = null,
                  next_attempt_at = excluded.next_attempt_at, updated_at = excluded.updated_at;
"""


def _manual_record_sql() -> str:
    """What a manual match leaves behind, in one statement so the artist is read once: its assertion, the review
    of an unconfirmed or automatic album-credit match (kept when the library owner chose the same MBID, else
    undone and never made again) and the audit event."""
    return _authorized_artist_cte() + """
        , asserted as (
          insert into library.local_artist_mbid_assertions (
            artist_id, evidence_source, mbid, mbid_assertion_state, confidence,
            explanation, observed_at, source_payload
          )
          select local_artist_id, 'manual_musicbrainz_review', %(artist_mbid)s::uuid,
                 'confirmed', %(confidence)s, %(evidence_summary)s,
                 %(observed_at)s, '{}'::jsonb
          from authorized_artist
        ), reviewed as (
          update library.local_artist_musicbrainz_album_credit_matches credit
          set status = case when credit.artist_mbid = %(artist_mbid)s::uuid then 'kept' else 'undone' end,
              reviewed_at = %(observed_at)s
          from authorized_artist
          where credit.library_id = authorized_artist.library_id
            and credit.local_artist_id = authorized_artist.local_artist_id
            and credit.status in ('unconfirmed', 'auto')
        ), audited as (
          insert into app.security_audit_events (
            actor_account_id, target_account_id, event_category, outcome,
            reason_code, request_ref, occurred_at, metadata
          )
          select %(actor_account_id)s, %(actor_account_id)s,
                 'library_metadata_match', 'success',
                 'musicbrainz_artist_manual_assignment', %(request_ref)s,
                 %(observed_at)s,
                 jsonb_build_object('local_artist_id', local_artist_id,
                                    'artist_mbid', %(artist_mbid)s::text)
          from authorized_artist
          returning 1
        )
        select exists (select 1 from audited) as assigned;
    """


def _insert_artist_tags_sql(
    *,
    source: str | None = None,
    barrier: str | None = None,
) -> str:
    if source:
        barrier_sql = f"cross join (select count(*) from {barrier}) barrier_count " if barrier else ""
        source_sql = f"from {source} {barrier_sql}cross join "
    else:
        source_sql = "from "
    return f"""
        insert into integration.musicbrainz_artist_tags (
          artist_mbid, tag_name, tag_normalized, vote_count, is_genre,
          provenance, observed_at
        )
        select %(artist_mbid)s::uuid, rows.name, rows.normalized, rows.vote_count,
               rows.is_genre, 'musicbrainz', %(observed_at)s
        {source_sql}unnest(
          %(tag_names)s::text[], %(tag_normalized)s::text[],
          %(tag_counts)s::integer[], %(tag_is_genre)s::boolean[]
        ) as rows(name, normalized, vote_count, is_genre);
    """
