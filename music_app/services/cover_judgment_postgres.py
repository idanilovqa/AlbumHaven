"""PostgreSQL authority for cover judgments (migration 0700): the state of each album's cover, the covers fetched by
release id, each picture looked at and what was said about it.

Every statement names one album or release, or reads the waiting ones through their index; none reads the library.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from music_app.services import cover_check_approval
from music_app.services.album_cover_candidate_publisher import _sanitize_candidate
from music_app.services.cover_changes import UNDO_UNTIL_SQL, UNRECORDED_SQL, record_cover_change, record_replacement_later
from music_app.services.cover_judgment import WRONG, AlbumNames, Outcome, PairVerdict, Verdict, covers_are_judged, covers_are_looked_at, same_or_none
from music_app.services.cover_judgment_cost import ExistingCovers
from music_app.services.cover_other_recordings import described, shown_on
from music_app.services.cover_release_fit import songs_of
from music_app.services.cover_web_pages import search_signature
from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql
from music_app.services.musicbrainz_one_file import WHOLE_RELEASE_SIGNAL
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL
from music_app.services.picture_signature import may_be_one_design, same_picture
from music_app.services.postgres_connections import pooled_connection

_LOGGER = logging.getLogger(__name__)

# Longer than any one album takes; a lease left by a stopped process ends by itself.
_LEASE_FOR = timedelta(hours=1)
# The candidates one album's snapshot keeps (album_cover_candidate_publisher).
_SNAPSHOT_LIMIT = 24


def _connect(database_url: str) -> Any:
    return pooled_connection(database_url, workload="background")


_CLAIM_SQL = """
    with due as (
      select states.album_id from library.album_cover_states states
      where states.state = 'waiting' and states.next_attempt_at <= %(now)s
        and (not states.by_id_done and %(fetching)s or states.by_id_done and %(judging)s and exists (select 1 from app.cover_check_settings where enabled))
        and (states.lease_expires_at is null or states.lease_expires_at <= %(now)s)
      -- An existing cover's check (3) comes after every album without a settled cover, unless a hint speaks against it.
      order by (states.priority > 0), (states.priority = 3 and not states.looks_next), states.by_id_done, states.priority, states.next_attempt_at, states.album_id
      limit 1 for update skip locked
    )
    update library.album_cover_states states
    set lease_owner = %(worker_id)s, lease_expires_at = %(lease_expires_at)s, requeued = false,
        attempt_count = states.attempt_count + 1
    from due where states.album_id = due.album_id
    returning states.album_id, states.priority, states.attempt_count, states.by_id_done, states.web_search, states.waiting_since,
              states.free_look, states.asked_from_state,
              (select cover_path from library.local_albums where id = states.album_id) as cover_path
"""
# An album that changed meanwhile stays waiting, and its release's covers are fetched again.
_FINISH_SQL = """
    update library.album_cover_states
    set state = case when requeued or shown then 'waiting' else %(state)s end, reason = %(reason)s, places = %(places)s::jsonb,
        page_url = %(page_url)s, marked = %(marked)s, nothing_against = %(nothing_against)s,
        other_recording = %(other_recording)s::jsonb, checked_at = %(now)s, by_id_done = not requeued,
        looked_at_cover = (select library.shown_cover_key(cover_path, metadata) from library.local_albums where id = %(album_id)s),
        settled_by = case when requeued then settled_by else library.album_settled_by(%(album_id)s) end,
        looks_next = looks_next and requeued, free_look = free_look and requeued,
        asked_from_state = case when requeued or shown then asked_from_state end,
        asked_from_priority = case when requeued or shown then asked_from_priority end,
        -- Found right after all: nothing is suggested over it any more.
        suggested_over = case when %(state)s = 'confirmed' then null else suggested_over end,
        next_attempt_at = case when requeued then %(now)s when shown then %(now)s + interval '1 day' else next_attempt_at end,
        lease_owner = null, lease_expires_at = null, requeued = false, attempt_count = 0
    -- "No cover" for an album that got one since it was claimed. A path whose file is gone was there before.
    from (select %(state)s in ('not_found', 'released_without_cover') and exists (
            select 1 from library.local_albums where id = %(album_id)s and nullif(cover_path, '') is not null
              and cover_path is distinct from %(cover_path)s) as shown) meanwhile
    where album_id = %(album_id)s and lease_owner = %(worker_id)s and state = 'waiting'
"""
_RELEASE_SQL = """
    update library.album_cover_states
    set lease_owner = null, lease_expires_at = null, requeued = false,
        by_id_done = (by_id_done or %(by_id_done)s) and not requeued,
        next_attempt_at = case when requeued then %(now)s else %(at)s end,
        attempt_count = case when requeued or %(by_id_done)s then 0 when %(counted)s then attempt_count else attempt_count - 1 end,
        -- Its release's cover was just put in: it waits for a look at that cover, no longer for a cover.
        priority = case when %(by_id_done)s and priority = 1 and exists (
            select 1 from library.local_albums where id = %(album_id)s and nullif(cover_path, '') is not null) then 2 else priority end
    where album_id = %(album_id)s and lease_owner = %(worker_id)s
"""
# Matching is done with ``albums``: it found the release, or found none. The one place that says what this means.
_MATCHING_IS_DONE = """exists (
             select 1 from library.local_album_musicbrainz_releases decided
             where decided.library_id = albums.library_id and decided.album_key = albums.album_key)"""
# The album's own cover that the app selected, as the file of the folder it is, for a wrong one (``_own_from_the_folder``):
# no file was written, so nothing else proves it the app's. A selection the user saves ends it (0710, 0713).
_SELECTED_FOR_A_WRONG_ONE = """(states.replaced_cover_path is not null and albums.metadata ->> 'selected_covers_by' = 'app'
            and jsonb_array_length(case when jsonb_typeof(albums.metadata -> 'selected_covers') = 'array'
                                        then albums.metadata -> 'selected_covers' end) = 1)"""
_ALBUM_SQL = f"""
    select albums.id as album_id, albums.library_id, albums.album_key, albums.cover_path,
           -- A correction counts from the moment it is made, before it is written into the files.
           coalesce(albums.corrected_title, albums.title) as title, albums.corrected_release_year as corrected_year,
           coalesce(albums.corrected_album_artist, artists.name, albums.metadata ->> 'album_artist', '') as artist,
           library.cover_is_settled(albums.metadata) as settled, library.cover_is_chosen(albums.metadata) as chosen,
           albums.metadata ? 'selected_covers' as has_artbox,
           albums.metadata ->> 'cover_selection_origin' as cover_origin, albums.metadata ->> 'cover_revision' as cover_revision,
           library.cover_is_the_apps(albums.id, albums.metadata) as app_wrote,
           -- Where the cover's file was taken from, when the app put it in.
           (select provenance.source from library.local_cover_provenance provenance
            where provenance.library_id = albums.library_id and provenance.path = albums.cover_path) as cover_source,
           -- A linked cover: the album has no file of it.
           case when nullif(albums.cover_path, '') is null then nullif(albums.metadata ->> 'remote_cover_url', '') end as linked_url,
           albums.metadata ->> 'remote_cover_source' as linked_source, albums.metadata ->> 'remote_cover_album_url' as linked_album_url,
           library.shown_cover_key(albums.cover_path, albums.metadata) as cover_key, states.searched_for_another,
           exists (select 1 from app.cover_check_settings where enabled) as checks_on,
           decision.release_mbid::text as release_mbid,
           coalesce(decision.release_group_mbid, releases.release_group_mbid)::text as release_group_mbid,
           coalesce(decision.decision_source <> 'automatic' or decision.certainty_tier is null, false) as release_certain,
           releases.title as release_title, releases.country as release_country,
           -- Every title the album's release group is known by: its own, what tells it from others of its name, and
           -- those of its releases (0408: one row a group, at most 100 releases). The question names some of them
           -- (cover_judgment.known_titles), so that a subtitle on the cover is not read as another release.
           array(select distinct known.title
                 from (select groups.title union all select groups.disambiguation
                       union all select edition ->> 'title' from integration.musicbrainz_release_group_editions editions
                                 cross join lateral jsonb_array_elements(editions.releases) edition
                                 where editions.release_group_mbid = groups.mbid) known(title)
                 where nullif(known.title, '') is not null) as known_titles,
           discogs.title as discogs_title,
           substring(releases.release_date from '^[0-9]{{4}}')::integer as release_year,
           substring(groups.first_release_date from '^[0-9]{{4}}')::integer as group_year,
           (select string_agg(coalesce(credit ->> 'name', '') || coalesce(credit ->> 'join_phrase', ''), '' order by place)
            from jsonb_array_elements(coalesce(releases.artist_credit, groups.artist_credit)) with ordinality credits(credit, place)
           ) as release_artist,
           array(select credit ->> 'artist_mbid' from jsonb_array_elements(coalesce(releases.artist_credit, groups.artist_credit)) credit
                 where credit ->> 'artist_mbid' is not null) as release_artist_mbids,
           discogs.id as discogs_release_id, discogs.master_id as discogs_master_id, found.release_id is not null as discogs_certain,
           substring(discogs.release_year from '^[0-9]{{4}}')::integer as discogs_year,
           (select image ->> 'url' from jsonb_array_elements(coalesce(discogs.images, '[]'::jsonb)) with ordinality listed(image, place)
            where image ->> 'type' = 'primary' order by place limit 1) as discogs_url,
           (select image ->> 'thumb_url' from jsonb_array_elements(coalesce(discogs.images, '[]'::jsonb)) with ordinality listed(image, place)
            where image ->> 'type' = 'primary' order by place limit 1) as discogs_thumbnail_url,
           snapshots.candidates, states.state as cover_state,
           -- The cover the album's editions share (0718), as they are listed for the group it is matched to now.
           case when fronts.main_looked_for = coalesce(decision.release_group_mbid, releases.release_group_mbid)::text
                then fronts.main_cover end as main_cover,
           case when fronts.state = 'waiting'
                then fronts.main_looked_for is not distinct from coalesce(decision.release_group_mbid, releases.release_group_mbid)::text
                end as main_read,
           -- The app put its cover in for a wrong one, which Undo brings back.
           states.replaced_cover_path is not null and library.cover_is_the_apps(albums.id, albums.metadata) as replaced,
           coalesce({_SELECTED_FOR_A_WRONG_ONE}, false) as own_from_folder,
           -- That replacement has no record of its change (cover_changes): its look writes one.
           states.replaced_cover_path is not null and {UNRECORDED_SQL}
             and (library.cover_is_the_apps(albums.id, albums.metadata) or coalesce({_SELECTED_FOR_A_WRONG_ONE}, false))
             as replacement_unrecorded,
           -- The library's "Fix certain cover problems automatically" (library_roots.COVER_FIXES): on unless turned off.
           coalesce((select settings.settings_payload ->> 'cover_fixes' from library.library_root_settings settings
                     where settings.library_id = albums.library_id), 'automatic') <> 'off' as fixes_covers,
           -- A save of the user's was accepted for this album's cover (0322): it is theirs, whatever else is stored.
           exists (select 1 from library.album_cover_save_orders orders
                   where orders.album_id = albums.id and orders.accepted_order is not null) as save_accepted,
           -- The second artbox holds up to three covers (0375).
           array(select cover_path from library.local_album_additional_artworks
                 where album_id = albums.id and source_kind = 'local' and slot = 1 order by position) as additional_cover_paths,
           -- What tells this album from another release of its name (cover_release_fit): its own tracks, in order.
           (select coalesce(json_agg(json_build_object(
                      'id', tracks.id, 'title', coalesce(tracks.corrected_title, tracks.title), 'duration_seconds', tracks.duration_seconds,
                      'disc_number', nullif(tracks.disc_number, 0), 'track_number', tracks.track_number,
                      -- A whole disc in one file has no songs to compare, as the matcher reads it.
                      'image', coalesce((
                        select files.private_path ~* '[.]iso([.][[:alnum:]]+)?$' or exists (
                                 select 1 from library.cue_media_sources sources
                                 where sources.library_id = tracks.library_id and sources.private_path = files.private_path)
                        from library.local_track_files files
                        where files.track_id = tracks.id and files.scan_cache_stale is false order by files.id limit 1), false))
                      order by nullif(tracks.disc_number, 0) nulls last, tracks.track_number, tracks.title), '[]'::json)
            from library.local_tracks tracks where tracks.library_id = albums.library_id and tracks.album_id = albums.id
              and {COMPARED_TRACK_SQL}) as tracks,
           -- The matched release's own songs, for an album that is one file (cover_release_fit.songs_of).
           releases.media as release_media, coalesce('{WHOLE_RELEASE_SIGNAL}' = any(decision.signals), false) as whole_release_in_one_file,
           -- A search that ran; the check's own rows began at no time (_INSERT_COVERS_SQL).
           coalesce(snapshots.status <> 'running' and snapshots.started_at > coalesce(states.names_changed_at, to_timestamp(0)), false) as searched,
           -- Nothing is looked for before matching is done with the album.
           not {_MATCHING_IS_DONE} as undecided,
           -- Matching or album research can still bring this album a cover by id, or a page to read.
           not {_MATCHING_IS_DONE} or exists (select 1 from library.research_queue research where research.subject_kind = 'album'
                        and research.library_id = albums.library_id and research.album_key = albums.album_key) as still_matching,
           array(select pages.url from library.web_release_pages pages
                 where pages.library_id = albums.library_id and pages.album_key = albums.album_key and pages.rejected_at is null
                 -- An artist has many links, and each is on every album of theirs.
                 order by pages.proves_album desc, pages.origin is not distinct from 'artist_link', pages.url limit 4) as web_pages,
           -- The pages that say which album this is, and what research noticed about the cover it shows (0714).
           library.album_proving_pages(albums.library_id, albums.album_key) as proving_pages,
           library.shown_cover_hint(albums.library_id, albums.album_key, albums.metadata) as cover_hint
    from library.local_albums albums
    left join library.album_cover_states states on states.album_id = albums.id
    left join library.album_edition_checks fronts on fronts.album_id = albums.id
    left join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key and decision.state <> 'unresolved'
    left join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
    left join integration.musicbrainz_release_groups groups
      on groups.mbid = coalesce(decision.release_group_mbid, releases.release_group_mbid)
    left join library.local_album_discogs_editions edition
      on edition.library_id = albums.library_id and edition.album_key = albums.album_key and edition.state = 'matched'
    cross join lateral (select {discogs_release_id_sql("albums")} as release_id) found
    left join integration.discogs_releases discogs on discogs.id = coalesce(found.release_id, edition.discogs_release_id)
    left join library.local_album_cover_candidate_snapshots snapshots on snapshots.album_id = albums.id
    where albums.id = %(album_id)s
"""
_ALBUM_BY_KEY_SQL = _ALBUM_SQL.replace("albums.id = %(album_id)s", "albums.library_id = %(library_id)s and albums.album_key = %(album_key)s")
_ALBUM = "library_id = %(library_id)s and album_key = %(album_key)s"
_SAVE_PICTURE_SQL = """
    insert into library.album_cover_pictures as pictures (
      library_id, album_key, url, source, by_id, entity_id, album_url, width, height, signature, problem)
    values (%(library_id)s, %(album_key)s, %(url)s, %(source)s, %(by_id)s, %(entity_id)s, %(album_url)s, %(width)s, %(height)s,
            %(signature)s, %(problem)s)
    on conflict (library_id, album_key, md5(url)) do update
    set source = excluded.source, by_id = excluded.by_id, entity_id = excluded.entity_id, album_url = excluded.album_url,
        width = excluded.width, height = excluded.height, signature = excluded.signature, problem = excluded.problem, only_compared = false, seen_at = now()
"""
_SAVE_VERDICT_SQL = """
    insert into library.album_cover_verdicts (
      library_id, album_key, signature, names_signature, same_album, verdict, reason, marked, nothing_against, second_opinion_due,
      provider, model, judged_at, weighed_hint, clearly_wrong, paper_strip, second_look, seen)
    values (%(library_id)s, %(album_key)s, %(signature)s, %(names_signature)s, %(same_album)s, %(verdict)s, %(reason)s, %(marked)s,
            %(nothing_against)s, %(due)s, %(provider)s, %(model)s, %(now)s, %(weighed_hint)s, %(clear)s, %(paper_strip)s,
            %(second_look)s, %(seen)s::jsonb)
    on conflict (library_id, album_key, md5(signature)) do update
    set names_signature = excluded.names_signature, same_album = excluded.same_album, verdict = excluded.verdict,
        reason = excluded.reason, marked = excluded.marked,
        nothing_against = excluded.nothing_against, second_opinion_due = excluded.second_opinion_due,
        provider = excluded.provider, model = excluded.model, judged_at = excluded.judged_at, weighed_hint = excluded.weighed_hint,
        clearly_wrong = excluded.clearly_wrong, paper_strip = excluded.paper_strip, second_look = excluded.second_look,
        seen = excluded.seen
"""
_SAVE_PAIR_SQL = """
    insert into library.album_cover_pair_verdicts (
      library_id, album_key, first_signature, second_signature, names_signature, same_album, verdict, original, reason, provider, model,
      judged_at, cleaner, second_opinion_due, question_version, paper_strip)
    values (%(library_id)s, %(album_key)s, %(first)s, %(second)s, %(names_signature)s, %(same_album)s, %(verdict)s, %(original)s, %(reason)s,
            %(provider)s, %(model)s, %(now)s, %(cleaner)s, %(due)s, %(question_version)s, %(paper_strip)s)
    on conflict (library_id, album_key, md5(first_signature), md5(second_signature)) do update
    set names_signature = excluded.names_signature, same_album = excluded.same_album, verdict = excluded.verdict,
        original = excluded.original, reason = excluded.reason, provider = excluded.provider, model = excluded.model, judged_at = excluded.judged_at,
        cleaner = excluded.cleaner, second_opinion_due = excluded.second_opinion_due, question_version = excluded.question_version,
        paper_strip = excluded.paper_strip
"""
# Covers fetched by id join what a search found, for Cover Look Up: the generation and its state stay the search's own.
_INSERT_COVERS_SQL = """
    insert into library.local_album_cover_candidate_snapshots (
      album_id, search_generation, search_kind, status, revision, candidates, started_at, finished_at)
    values (%(album_id)s, gen_random_uuid(), 'automatic', 'completed', 1, %(covers)s::jsonb, to_timestamp(0), now())
    on conflict (album_id) do nothing
"""
_ADD_COVERS_SQL = """
    update library.local_album_cover_candidate_snapshots
    set candidates = candidates || %(covers)s::jsonb, revision = revision + 1, updated_at = now()
    where album_id = %(album_id)s
"""
# The one "a better cover waits" mark the automatic search sets too (0041), once per cover.
_SUGGEST_SQL = """
    update library.local_album_cover_candidate_snapshots snapshots
    set automatic_improvement_revision = automatic_improvement_revision + 1,
        automatic_improvement_candidate_id = candidate ->> 'id', best_candidate_id = candidate ->> 'id', updated_at = now()
    from jsonb_array_elements((select candidates from library.local_album_cover_candidate_snapshots
                               where album_id = %(album_id)s)) as listed(candidate)
    where snapshots.album_id = %(album_id)s and snapshots.status <> 'running' and candidate ->> 'url' = %(url)s
      and snapshots.automatic_improvement_candidate_id is distinct from candidate ->> 'id'
"""


# The last eight, each once.
_TOLD = """suggestions_told = (array_append(array_remove(suggestions_told, %(key)s), %(key)s))[
    greatest(1, cardinality(array_remove(suggestions_told, %(key)s)) - 6):]"""
# What was said about this album: by the question to the letter, or by another wording of it.
_SAID_OF_IT = "(names_signature = %(names_signature)s or same_album = %(same_album)s)"


def _asked_by(names: AlbumNames) -> dict[str, str]:
    return {"names_signature": names.signature, "same_album": names.same_album}


class CoverJudgmentPostgresRepository:
    _scope = cover_check_approval.COVER_CHECKS

    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = _url(config)
        if not self._database_url:
            raise RuntimeError("Database configuration is required for cover judgments.")
        self._connect = connect or _connect

    def _rows(self, sql: str, params: Mapping[str, object]) -> list[dict[str, object]]:
        with self._connect(self._database_url) as connection:
            return [dict(row) for row in connection.execute(sql, params).fetchall()]

    def _write(self, sql: str, params: Mapping[str, object]) -> None:
        with self._connect(self._database_url) as connection, connection.transaction():
            connection.execute(sql, params)

    # --- The albums that wait ---

    def claim(self, *, worker_id: str, now: datetime, judging: bool, fetching: bool = True) -> dict[str, object] | None:
        """The next album: one whose release's covers are still to be fetched with ``fetching``, one to judge with
        ``judging`` and with the server's switch on."""
        with self._connect(self._database_url) as connection, connection.transaction():
            row = connection.execute(_CLAIM_SQL, {"worker_id": worker_id, "now": now, "judging": judging, "fetching": fetching,
                                                  "lease_expires_at": now + _LEASE_FOR}).fetchone()
        return {**row, "worker_id": worker_id} if row else None

    def finish(self, entry: Mapping[str, object], outcome: Outcome, *, now: datetime) -> None:
        self._write(_FINISH_SQL, {
            "album_id": entry["album_id"], "worker_id": entry["worker_id"], "cover_path": entry["cover_path"], "state": outcome.state, "reason": outcome.reason,
            "places": json.dumps(outcome.places), "page_url": outcome.page_url, "marked": outcome.marked,
            "nothing_against": outcome.nothing_against, "now": now,
            "other_recording": outcome.other_recording and json.dumps(outcome.other_recording)})

    def may_ask(self, entry: Mapping[str, object]) -> bool:
        """The administrator's approval, read before each question: ended, it stops the album at hand too."""
        with self._connect(self._database_url) as connection, connection.transaction():
            return cover_check_approval.count_album(connection, entry, self._scope)

    def put_back(self, entry: Mapping[str, object], *, at: datetime, now: datetime, counted: bool = False,
                 by_id_done: bool = False) -> None:
        self._write(_RELEASE_SQL, {"album_id": entry["album_id"], "worker_id": entry["worker_id"], "at": at, "now": now,
                                   "counted": counted, "by_id_done": by_id_done})

    def as_before_asked(self, entry: Mapping[str, object]) -> bool:
        """Takes an album that was asked for, or whose right cover another release brought back, off the line and puts it
        where it was before, in one statement: its state and its place, with the reason, the places and all else that
        was said of its cover, which waiting never took away. False for one whose cover changed meanwhile, or that was asked for before its place was kept."""
        with self._connect(self._database_url) as connection, connection.transaction():
            return connection.execute("""
                update library.album_cover_states
                set state = asked_from_state, priority = asked_from_priority, by_id_done = true, attempt_count = 0,
                    asked_from_state = null, asked_from_priority = null, free_look = false,
                    lease_owner = null, lease_expires_at = null
                where album_id = %(album_id)s and lease_owner = %(worker_id)s and state = 'waiting' and not requeued
                  and asked_from_state is not null and asked_from_priority is not null
                returning album_id
            """, {"album_id": entry["album_id"], "worker_id": entry["worker_id"]}).fetchone() is not None

    def wait_unasked(self, entry: Mapping[str, object]) -> None:
        """The album waits in the line of one nobody asked about: without a cover, or with one that is not settled."""
        self._write("""
            update library.album_cover_states states
            set free_look = false, priority = case when exists (
                  select 1 from library.local_albums albums
                  where albums.id = states.album_id and nullif(albums.cover_path, '') is not null) then 2 else 1 end
            where states.album_id = %(album_id)s and states.lease_owner = %(worker_id)s
        """, {"album_id": entry["album_id"], "worker_id": entry["worker_id"]})

    # --- The album ---

    def album(self, album_id: object) -> dict[str, object] | None:
        rows = self._rows(_ALBUM_SQL, {"album_id": album_id})
        return {**rows[0], "tracks": songs_of(rows[0])} if rows else None

    def fronts(self, entity: str, mbid: str, *, since: datetime) -> list[dict[str, object]] | None:
        """What the archive answered about the release; None when it was not asked since then."""
        rows = self._rows("select fronts from integration.cover_art_archive_fronts"
                          " where entity = %(entity)s and mbid = %(mbid)s and looked_at >= %(since)s",
                          {"entity": entity, "mbid": mbid, "since": since})
        return list(rows[0]["fronts"]) if rows else None

    def save_fronts(self, entity: str, mbid: str, fronts: Sequence[Mapping[str, object]], *, now: datetime) -> None:
        self._write("insert into integration.cover_art_archive_fronts (entity, mbid, fronts, looked_at)"
                    " values (%(entity)s, %(mbid)s, %(fronts)s::jsonb, %(now)s)"
                    " on conflict (entity, mbid) do update set fronts = excluded.fronts, looked_at = excluded.looked_at",
                    {"entity": entity, "mbid": mbid, "fronts": json.dumps(list(fronts)), "now": now})

    def other_recordings(self, group: object, *, since: datetime) -> list[dict[str, object]] | None:
        """What is known of the release groups this one could be mistaken for; None when not read since then."""
        rows = self._rows("select others from integration.release_group_namesakes"
                          " where release_group_mbid = %(group)s and looked_at >= %(since)s", {"group": group, "since": since})
        return list(rows[0]["others"]) if rows else None

    def save_other_recordings(self, group: object, others: Sequence[Mapping[str, object]], *, now: datetime) -> None:
        self._write("insert into integration.release_group_namesakes (release_group_mbid, others, looked_at)"
                    " values (%(group)s, %(others)s::jsonb, %(now)s) on conflict (release_group_mbid) do update"
                    " set others = excluded.others, looked_at = excluded.looked_at",
                    {"group": group, "others": json.dumps(list(others)), "now": now})

    def pictures(self, album: Mapping[str, object]) -> dict[str, dict[str, object]]:
        """Every online picture looked at for the album, by address. One that was gone is tried again after a month."""
        return {str(row["url"]): row for row in self._rows(
            f"select url, source, by_id, entity_id, album_url, width, height, signature, problem, only_compared, paper_strip"
            f" from library.album_cover_pictures where {_ALBUM}"
            " and not (problem is not distinct from 'gone' and seen_at < now() - interval '30 days')", album)}

    def edition_pictures(self, album: Mapping[str, object]) -> list[dict[str, object]]:
        return self._rows("select url, thumbnail_url, source, found_by, year, edition, album_url, signature, problem, added_at"
                          f" from library.album_edition_pictures where {_ALBUM} order by id", album)

    def saw_a_strip(self, album: Mapping[str, object], urls: Sequence[str]) -> None:
        """A paper strip lies over the artwork of these pictures: Cover Look Up lists them after one without it."""
        self._write(f"update library.album_cover_pictures set paper_strip = true where {_ALBUM} and url = any(%(urls)s)", {**album, "urls": list(urls)})

    def save_picture(self, album: Mapping[str, object], picture: Mapping[str, object]) -> None:
        self._write(_SAVE_PICTURE_SQL, {**picture, "library_id": album["library_id"], "album_key": album["album_key"]})

    # --- What was said ---

    def verdicts(self, album: Mapping[str, object], names: AlbumNames) -> list[dict[str, object]]:
        return self._rows("select signature, verdict, reason, marked, nothing_against, second_opinion_due, weighed_hint, clearly_wrong, paper_strip, second_look, seen,"
                          " seen is not null or reread_at is not null as under_guard"
                          " from library.album_cover_verdicts"
                          f" where {_ALBUM} and {_SAID_OF_IT} order by id", {**album, **_asked_by(names)})

    def save_verdict(self, album: Mapping[str, object], signature: str, verdict: Verdict, *, names: AlbumNames,
                     provider: str, model: str, now: datetime, second_opinion_due: bool = False, weighed_hint: str | None = None) -> None:
        self._write(_SAVE_VERDICT_SQL, {
            "library_id": album["library_id"], "album_key": album["album_key"], "signature": signature,
            **_asked_by(names), "verdict": verdict.verdict, "reason": verdict.reason, "marked": verdict.marked,
            "nothing_against": verdict.nothing_against, "due": second_opinion_due, "provider": provider, "model": model[:128], "now": now,
            "weighed_hint": weighed_hint, "clear": verdict.clear, "paper_strip": verdict.paper_strip,
            "second_look": verdict.second_look, "seen": verdict.seen and json.dumps(verdict.seen, ensure_ascii=False)})

    def pair_verdicts(self, album: Mapping[str, object], names: AlbumNames) -> list[dict[str, object]]:
        return self._rows("select first_signature, second_signature, verdict, original, reason, cleaner, second_opinion_due,"
                          " question_version, paper_strip"
                          f" from library.album_cover_pair_verdicts where {_ALBUM} and {_SAID_OF_IT} order by judged_at, id",
                          {**album, **_asked_by(names)})

    def save_pair_verdict(self, album: Mapping[str, object], first: str, second: str, verdict: PairVerdict, *,
                          names: AlbumNames, provider: str, model: str, now: datetime,
                          second_opinion_due: bool = False, question_version: int | None = None) -> None:
        self._write(_SAVE_PAIR_SQL, {
            "library_id": album["library_id"], "album_key": album["album_key"], "first": first, "second": second,
            **_asked_by(names), "verdict": verdict.verdict, "original": verdict.original,
            "cleaner": verdict.cleaner, "question_version": question_version, "due": second_opinion_due, "reason": verdict.reason,
            "paper_strip": verdict.paper_strip,
            "provider": provider, "model": model[:128], "now": now})

    # --- Cover Look Up ---

    def list_covers(self, album: Mapping[str, object], covers: Sequence[Mapping[str, object]]) -> None:
        """Adds covers fetched by id to the album's found ones; not while a search is writing them. As the reader wants
        them: one other address would hide the whole list."""
        covers = [cover for cover in map(_sanitize_candidate, covers) if cover]
        with self._connect(self._database_url) as connection, connection.transaction():
            row = connection.execute("select status, candidates from library.local_album_cover_candidate_snapshots"
                                     " where album_id = %(album_id)s for update", album).fetchone()
            listed = [] if row is None else list(row["candidates"])
            known = {candidate.get("url") for candidate in listed}
            added = [cover for cover in covers if cover["url"] not in known][:max(0, _SNAPSHOT_LIMIT - len(listed))]
            if not added or row is not None and row["status"] == "running":
                return
            params = {"album_id": album["album_id"], "covers": json.dumps(added)}
            if row is None:
                connection.execute(_INSERT_COVERS_SQL, params)
            else:
                connection.execute(_ADD_COVERS_SQL, params)

    def suggest_cover(self, album: Mapping[str, object], url: str) -> None:
        """Marks a found cover for the library owner's look: Cover Look Up suggests it, nothing is changed."""
        listed = _sanitize_candidate({"url": url})
        if listed:
            self._write(_SUGGEST_SQL, {"album_id": album["album_id"], "url": listed["url"]})

    # --- A cover found wrong ---

    def searched_for_another(self, album: Mapping[str, object], names: AlbumNames) -> None:
        """The free search for a cover in place of the wrong one was made under these names, and its covers were judged."""
        self._write("update library.album_cover_states set searched_for_another = %(names)s where album_id = %(album_id)s",
                    {"album_id": album["album_id"], "names": names.signature})

    def keep_for_the_estimate(self, album: Mapping[str, object], said: str | None, *, own_cover_proven: bool) -> None:
        """What the cost estimate counts of an existing cover (``cover_check_settings``)."""
        self._write("update library.album_cover_states set shown_cover_said = %(said)s, own_cover_proven = %(proven)s where album_id = %(album_id)s",
                    {"album_id": album["album_id"], "said": said, "proven": own_cover_proven})

    def remember_replaced(self, album: Mapping[str, object], kept: str, *, key: str, connection: Any = None,
                          change: Mapping[str, object] | None = None) -> None:
        """The file that keeps the replaced cover. ``key``: the pair counts as told, for an Undo says no to it.
        ``connection``: the transaction that saves the new selection, so that neither is kept without the other.
        ``change``: a cover the app changed by itself for a certain problem is recorded and told in Log History
        (``record_cover_change``), in the same transaction."""
        sql = f"update library.album_cover_states set replaced_cover_path = %(kept)s, {_TOLD} where album_id = %(album_id)s"
        params = {"album_id": album["album_id"], "kept": kept, "key": key}

        def write(connection: Any) -> None:
            connection.execute(sql, params)
            if change is not None:
                record_cover_change(connection, album, kept, change)
        if connection is not None:
            write(connection)
            return
        with self._connect(self._database_url) as own, own.transaction():
            write(own)

    def remember_put_in(self, album: Mapping[str, object], change: Mapping[str, object]) -> None:
        """A cover put in for an album that had none is recorded and told in Log History (``record_cover_change``). A
        picture kept for an earlier replacement, whose cover is gone, is no longer what Undo brings back."""
        with self._connect(self._database_url) as connection, connection.transaction():
            connection.execute("update library.album_cover_states set replaced_cover_path = null"
                               " where album_id = %(album_id)s and replaced_cover_path is not null", {"album_id": album["album_id"]})
            record_cover_change(connection, album, None, change)

    def record_replacement_later(self, album: Mapping[str, object]) -> None:
        """For an album that shows a cover the app put in for another one, with Undo, and has no record of that change."""
        with self._connect(self._database_url) as connection, connection.transaction():
            record_replacement_later(connection, int(album["album_id"]))

    def folder_pictures(self, album: Mapping[str, object], folder: object, track_paths: Collection[str] = ()) -> list[dict[str, object]]:
        """The image files of the album's folder whose picture signature a stored listing has (``local_cover_inventory``).
        A listing is kept by the folder Cover Look Up resolved for the album's tracks, which for one in part folders can
        be another than ``folder``: so both are read, each by its key, in one statement. None of a folder that was never
        listed; nothing is listed here."""
        from music_app.services.local_cover_inventory import context_key, root_key

        rows = self._rows("""
            select listed.candidates from library.local_cover_inventories listed
            where listed.library_id = %(library_id)s and listed.indexed_revision > 0
              and listed.root_path = any(array[%(root)s, (
                select contexts.root_path from library.local_cover_inventory_contexts contexts
                where contexts.library_id = %(library_id)s and contexts.context_key = %(context)s)])
        """, {"library_id": album["library_id"], "root": root_key(folder), "context": context_key(track_paths)})
        return [dict(listed) for row in rows for listed in row["candidates"]
                if isinstance(listed, Mapping) and listed.get("path") and listed.get("picture_signature")]

    def suggest_instead(self, album: Mapping[str, object], cover: Mapping[str, object], *, because: str | None, key: str = "",
                        ) -> dict[str, object] | None:
        """Suggests a proven cover in place of the wrong one the album shows, listed in Cover Look Up whether or not there is
        room. ``because`` None: the shown one is right, but has a paper strip or shows the album's main cover only in a frame
        or in part, which only Cover Look Up tells. None while a search writes that list, or once the album shows another cover
        than the one looked at."""
        listed = _sanitize_candidate(cover)
        if listed is None:
            return None
        with self._connect(self._database_url) as connection, connection.transaction():
            row = connection.execute("select status, candidates from library.local_album_cover_candidate_snapshots"
                                     " where album_id = %(album_id)s for update", album).fetchone()
            if row is not None and row["status"] == "running":
                return None
            found = [] if row is None else list(row["candidates"])
            known = next((candidate for candidate in found if candidate.get("url") == listed["url"]), None)
            params = {"album_id": album["album_id"], "cover_key": album["cover_key"], "url": listed["url"], "key": key,
                      "because": because, "id": (known or listed)["id"]}
            state = connection.execute("""
                update library.album_cover_states states
                set suggested_candidate_id = %(id)s, suggested_because = %(because)s,
                    suggested_over = case when %(because)s::text is not null then %(cover_key)s end,
                    clean_suggested_over = case when %(because)s::text is null then %(cover_key)s end
                from library.local_albums albums
                where states.album_id = %(album_id)s and albums.id = states.album_id
                  and library.shown_cover_key(albums.cover_path, albums.metadata) = %(cover_key)s
                returning %(key)s = any(states.suggestions_told) as told""", params).fetchone()
            if state is None:
                return None
            if row is None:
                connection.execute(_INSERT_COVERS_SQL, {**params, "covers": json.dumps([listed])})
            elif known is None:
                connection.execute("update library.local_album_cover_candidate_snapshots set candidates = %(covers)s::jsonb,"
                                   " revision = revision + 1, updated_at = now() where album_id = %(album_id)s",
                                   {**params, "covers": json.dumps([*found[:_SNAPSHOT_LIMIT - 1], listed])})
            if because is not None:
                connection.execute(_SUGGEST_SQL, params)
                # Problematic Files names the suggested cover: another one for the same reason changes its item too.
                connection.execute("select library.mark_problematic_album_dirty(library_id, id) from library.local_albums"
                                   " where id = %(album_id)s", params)
            generation = connection.execute("select search_generation from library.local_album_cover_candidate_snapshots"
                                            " where album_id = %(album_id)s", params).fetchone()["search_generation"]
        return {"cover": known or listed, "told": state["told"], "generation": str(generation)}

    def suggestion_told(self, album: Mapping[str, object], key: str) -> None:
        self._write(f"update library.album_cover_states set {_TOLD} where album_id = %(album_id)s",
                    {"album_id": album["album_id"], "key": key})


def open_cover_searches_page(config: Mapping[str, object], *, after: int, limit: int) -> list[tuple[int, str, set[str]]]:
    """One page of albums that show a marked cover of the app's: position, key and current track files. None while covers are not
    checked: what such a search found would go in unseen."""
    if not covers_are_judged(config):
        return []
    with _connect(_url(config)) as connection:
        rows = connection.execute("""
            with page as (
              select states.album_id, albums.album_key
              from library.album_cover_states states join library.local_albums albums on albums.id = states.album_id
              where states.marked and states.album_id > %(after)s and not library.cover_is_settled(albums.metadata)
                -- One that came with the album is only told about: a search would put another in its place.
                and library.cover_is_the_apps(albums.id, albums.metadata)
                and exists (select 1 from app.cover_check_settings where enabled)
              order by states.album_id limit %(limit)s
            )
            select page.album_id, page.album_key, array_remove(array_agg(files.private_path), null) as paths
            from page
            left join library.local_tracks tracks on tracks.album_id = page.album_id
            left join library.local_track_files files on files.track_id = tracks.id
              and coalesce((files.metadata #>> '{scan_cache,stale}')::boolean, false) is false
            group by page.album_id, page.album_key order by page.album_id
        """, {"after": after, "limit": limit}).fetchall()
    return [(row["album_id"], row["album_key"], set(row["paths"])) for row in rows]


def _url(config: Mapping[str, object]) -> str:
    return str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()


def cover_is_left_to_check(config: Mapping[str, object], track_paths: Collection[str]) -> bool:
    """Whether the album of these files gets another cover from the check alone: the check is on, and the cover is not
    one that came with the album: the check never replaces those, also after it looked at one on request."""
    if not covers_are_judged(config) or not track_paths:
        return False
    with _connect(_url(config)) as connection:
        return connection.execute("""
            select 1 from app.cover_check_settings settings
            where settings.enabled and exists (
              select 1 from library.local_track_files files
              join library.local_tracks tracks on tracks.id = files.track_id
              join library.album_cover_states states on states.album_id = tracks.album_id
              join library.local_albums albums on albums.id = tracks.album_id
              where files.private_path = %(path)s and states.state <> 'not_checked'
                and (nullif(albums.cover_path, '') is null or library.cover_is_the_apps(albums.id, albums.metadata)))
        """, {"path": min(track_paths)}).fetchone() is not None


def matched_cover_facts(config: Mapping[str, object], track_paths: Collection[str]) -> dict[str, object] | None:
    """What the search by artist and title must respect in an album that is matched to a release
    (``cover_other_recordings.why_not_put_in``): its first year, the signatures of its release's own covers, the other
    recordings of its name (None: not read yet), and whether its own cover is still to be fetched. None for an album without a match."""
    if not track_paths or not _url(config):
        return None
    with _connect(_url(config)) as connection:
        row = connection.execute("""
            select substring(groups.first_release_date from '^[0-9]{4}')::integer as year,
                   coalesce(states.state = 'waiting' and not states.by_id_done, false) as by_id_open,
                   namesakes.others,
                   array(select pictures.signature from library.album_cover_pictures pictures
                         where pictures.library_id = albums.library_id and pictures.album_key = albums.album_key
                           and pictures.by_id in ('release', 'release_group') and pictures.signature is not null
                           and pictures.problem is null and pictures.entity_id in (decision.release_mbid::text, matched.group_mbid::text)) as own
            from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id
            join library.local_albums albums on albums.id = tracks.album_id
            join library.local_album_musicbrainz_releases decision
              on decision.library_id = albums.library_id and decision.album_key = albums.album_key and decision.state <> 'unresolved'
            left join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
            cross join lateral (select coalesce(decision.release_group_mbid, releases.release_group_mbid) as group_mbid) matched
            left join integration.musicbrainz_release_groups groups on groups.mbid = matched.group_mbid
            left join integration.release_group_namesakes namesakes on namesakes.release_group_mbid = matched.group_mbid
            left join library.album_cover_states states on states.album_id = albums.id
            where files.private_path = %(path)s
            limit 1
        """, {"path": min(track_paths)}).fetchone()
    if row is None:
        return None
    # Without the worker that fetches covers by id, nothing is on its way.
    fetching = config.get("MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED", config.get("MUSICBRAINZ_ENRICHMENT_ENABLED")) is True
    return {**row, "by_id_open": bool(row["by_id_open"]) and fetching}


def linked_cover_url(config: Mapping[str, object], album_id: object) -> str | None:
    """The address an album without a cover file shows its cover from."""
    with pooled_connection(_url(config)) as connection:
        row = connection.execute("select metadata ->> 'remote_cover_url' as url from library.local_albums"
                                 " where id = %s and nullif(cover_path, '') is null", (album_id,)).fetchone()
        return row and row["url"]


# --- Cover Look Up and Admin ---

# "Check cover": for a cover the owner doubts, also a chosen one, or to search again for one that was not found. While
# covers are not checked, or on a server without a Claude key, the free look alone is asked for (``_checks``): it asks
# no one and leaves nothing waiting for an answer.
_CHECKABLE = """(nullif(albums.cover_path, '') is not null or nullif(albums.metadata ->> 'remote_cover_url', '') is not null
   or not library.cover_is_settled(albums.metadata))
  and (%(judged)s and exists (select 1 from app.cover_check_settings where enabled)
       or %(looked_at)s and not (states.state = 'waiting' and states.by_id_done))"""


def _checks(config: Mapping[str, object]) -> dict[str, bool]:
    """What ``_CHECKABLE`` goes by: whether this server can ask about covers, and whether it looks at them free of charge."""
    return {"judged": covers_are_judged(config), "looked_at": covers_are_looked_at(config)}


# Covers of other editions the app put beside the album's own, which one of the selection that is, and only until the
# user saves a selection: from then on the artbox is the user's.
_ADDED_SQL = """
  select count(*) - 1 as covers, max(checks.kept_selection_id) as kept_selection_id
  from library.album_edition_checks checks
  cross join lateral jsonb_array_elements(albums.metadata -> 'selected_covers') cover
  where checks.album_id = albums.id and checks.kept_selection_id is not null
    and albums.metadata ->> 'selected_covers_by' = 'app'
  having count(*) > 1 and bool_or(cover ->> 'selection_id' = checks.kept_selection_id)"""


# The migrations whose columns the cover check reads with every album it claims, or writes with every answer it pays
# for, oldest first: a statement that reads no row, and the migration it needs.
REQUIRED_MIGRATIONS = (
    ("select free_look, asked_from_state, asked_from_priority from library.album_cover_states limit 0",
     "0720_look_again_at_anothers_cover_after_a_release_change.sql"),
    ("select seen, reread_at from library.album_cover_verdicts limit 0", "0721_keep_what_the_check_saw_on_a_cover.sql"),
    # Written with every cover the check changes by itself, in that change's transaction.
    ("select ended_as from library.album_cover_changes limit 0", "0722_record_automatic_cover_changes.sql"),
    # The walk over existing covers that starts by itself (``queue_next_existing_covers``).
    ("select looked_under, (select rule_version from library.existing_cover_pass limit 1) from library.album_cover_states limit 0",
     "0723_walk_existing_covers_by_itself.sql"),
)


def missing_cover_check_migration(config: Mapping[str, object], *, connect: Callable[[str], Any] = pooled_connection) -> str | None:
    """The first migration this database still needs before covers can be checked, asked once when the worker starts:
    statements that read no row. None when their columns are there."""
    from psycopg import errors

    for statement, migration in REQUIRED_MIGRATIONS:
        try:
            with connect(_url(config)) as connection:
                connection.execute(statement)
        except (errors.UndefinedColumn, errors.UndefinedTable):
            return migration
    return None


def ask_for_cover_check(config: Mapping[str, object], album_id: int) -> bool:
    """Puts one album first in line. False for one the user chose no cover for, or on a server that looks at no covers.
    While covers are not checked the free look still comes, and nothing is asked (``_CLAIM_SQL``)."""
    if not covers_are_looked_at(config):
        return False
    with pooled_connection(_url(config)) as connection, connection.transaction():
        connection.execute("delete from library.album_cover_pictures pictures using library.local_albums albums"
                           " where albums.id = %(album_id)s and pictures.library_id = albums.library_id"
                           " and pictures.album_key = albums.album_key and pictures.problem = 'gone'", {"album_id": album_id})
        return connection.execute(f"""
            update library.album_cover_states states
            set state = 'waiting', priority = 0, by_id_done = false, attempt_count = 0, next_attempt_at = now(),
                waiting_since = now(), requeued = states.lease_owner is not null,
                -- Where it was, for a free look that finds nothing to say (``as_before_asked``). Asked for twice, or while
                -- it waits for the free look of another release (0795), the first.
                asked_from_state = case when states.state = 'waiting' and (states.priority = 0 or states.free_look and states.asked_from_state is not null)
                                        then states.asked_from_state else states.state end,
                asked_from_priority = case when states.state = 'waiting' and (states.priority = 0 or states.free_look and states.asked_from_state is not null)
                                           then states.asked_from_priority else states.priority end
            from library.local_albums albums
            where states.album_id = %(album_id)s and albums.id = states.album_id and {_CHECKABLE}
            returning states.album_id
        """, {"album_id": album_id, **_checks(config)}).fetchone() is not None


def with_cover_check(config: Mapping[str, object], album_id: int, snapshot: Mapping[str, object] | None,
                     ) -> tuple[Mapping[str, object] | None, dict[str, object] | None]:
    """For Cover Look Up: the album's found covers with what the check said about each, and its cover's state."""
    try:
        with pooled_connection(_url(config)) as connection:
            state = connection.execute(f"""
                select states.state, states.reason, states.places, states.page_url,
                       case when states.state = 'not_sure' then states.other_recording end as other_recording,
                       -- For a cover an earlier paid search did not find, the day of that search: later looks reuse its answer.
                       coalesce(case when states.state in ('not_found', 'released_without_cover')
                                then (states.web_search ->> 'searched_at')::timestamptz end, states.checked_at) as checked_at,
                       states.state = 'waiting' and states.priority = 0 as asked, {_CHECKABLE} as can_check,
                       -- The matched release's own cover, suggested in place of a doubted one. The mark alone may be the search's.
                       case when states.state = 'not_sure' and not states.nothing_against then (
                         select snapshots.automatic_improvement_candidate_id
                         from library.local_album_cover_candidate_snapshots snapshots
                         join library.local_album_musicbrainz_releases matches
                           on matches.library_id = albums.library_id and matches.album_key = albums.album_key
                         where snapshots.album_id = states.album_id and snapshots.automatic_improvement_candidate_id
                           in ('release:' || matches.release_mbid, 'release_group:' || matches.release_group_mbid,
                               'edition:' || md5(fronts.main_cover ->> 'url'))) end as suggested_id,
                       added.covers as added_covers, added.kept_selection_id,
                       states.state = 'confirmed' and (library.cover_is_the_apps(albums.id, albums.metadata)
                                                       or {_SELECTED_FOR_A_WRONG_ONE}) as put_in,
                       -- Named so that the edge turns it into a reference; Undo selects it.
                       case when library.cover_is_the_apps(albums.id, albums.metadata) or {_SELECTED_FOR_A_WRONG_ONE}
                            then states.replaced_cover_path end as candidate_cover_path,
                       case when states.suggested_over = library.shown_cover_key(albums.cover_path, albums.metadata)
                            then states.suggested_candidate_id end as suggested_instead,
                       case when states.clean_suggested_over = library.shown_cover_key(albums.cover_path, albums.metadata)
                            then states.suggested_candidate_id end as suggested_clean,
                       states.suggested_because as looks_wrong,
                       -- Of a cover the app changed by itself (cover_changes): until when Undo is offered. A cover put in
                       -- that has no such record keeps its Undo.
                       changed.undo_until, changed.undo_until is null or now() < changed.undo_until as can_undo
                from library.album_cover_states states join library.local_albums albums on albums.id = states.album_id
                left join library.album_edition_checks fronts on fronts.album_id = states.album_id
                left join lateral ({_ADDED_SQL}) added on true
                -- The record of the replacement the album keeps a picture for, or of the cover it got where it had none,
                -- by the album's key (0722's index).
                left join lateral (select {UNDO_UNTIL_SQL} as undo_until from library.album_cover_changes changes
                                   where changes.album_id = states.album_id and changes.ended_at is null
                                     and (changes.kept_cover_path = states.replaced_cover_path
                                          or changes.kind = 'put_in' and states.replaced_cover_path is null)
                                   order by changes.id desc limit 1) changed on true
                where states.album_id = %(album_id)s
            """, {"album_id": album_id, **_checks(config)}).fetchone()
            found = (snapshot or {}).get("candidates")
            urls = [str(cover["url"]) for cover in found or () if isinstance(cover, Mapping) and cover.get("url")]
            reasons = cover_reasons(connection, album_id, urls) if urls else {}
            covers = best_first(connection, album_id, found, urls) if urls else found
    except Exception as error:
        # The covers can still be looked at and chosen.
        _LOGGER.warning("What the cover check said could not be read (%s).", type(error).__name__)
        return snapshot, None
    if reasons or covers is not found:
        snapshot = {**snapshot, "candidates": [
            {**cover, "check": reasons[str(cover.get("url"))]}
            if isinstance(cover, Mapping) and str(cover.get("url")) in reasons else cover for cover in covers]}
    if state is None:
        return snapshot, None
    # Of a cover that looks wrong, chosen in the app or not: what is suggested in its place, until the album shows another.
    instead, clean = state.pop("suggested_instead"), state.pop("suggested_clean")
    state["suggested_id"] = instead or clean or state["suggested_id"]
    if not instead:
        state["looks_wrong"] = None
    return snapshot, {**state, "checked_at": state["checked_at"] and state["checked_at"].isoformat(),
                      "undo_until": state["undo_until"] and state["undo_until"].isoformat(),
                      # Without a Claude key too: the free look is the app's own, and the key adds only the paid half.
                      "can_check": bool(state["can_check"])}


def best_first(connection: Any, album_id: int, covers: Sequence[object], urls: Sequence[str]) -> Sequence[object]:
    """The covers in their order, but the album's main one first, and one with a paper strip after the last one that shows
    its artwork without it."""
    rows = connection.execute(
        "select pictures.url, pictures.signature, pictures.paper_strip,"
        " fronts.main_cover ->> 'url' as main_url, fronts.main_cover ->> 'signature' as main_signature"
        " from library.local_albums albums left join library.album_edition_checks fronts on fronts.album_id = albums.id"
        " left join library.album_cover_pictures pictures on pictures.library_id = albums.library_id and pictures.album_key = albums.album_key"
        " and pictures.signature is not null and pictures.url = any(%(urls)s) where albums.id = %(album_id)s",
        {"album_id": album_id, "urls": list(urls)[:_SNAPSHOT_LIMIT]}).fetchall()
    seen = {str(row["url"]): row for row in rows if row["url"]}
    main_url, main_signature = (rows[0]["main_url"], rows[0]["main_signature"]) if rows else (None, None)

    def is_the_main(cover: object) -> bool:
        url = str(cover.get("url")) if main_url and isinstance(cover, Mapping) else None
        return url is not None and (url == main_url or url in seen and same_picture(seen[url]["signature"], main_signature))
    ordered = sorted(covers, key=lambda cover: not is_the_main(cover))
    for cover in list(ordered):
        strip = isinstance(cover, Mapping) and seen.get(str(cover.get("url")))
        if not strip or not strip["paper_strip"]:
            continue
        clean = [place for place, other in enumerate(ordered) if isinstance(other, Mapping) and (row := seen.get(str(other.get("url"))))
                 and not row["paper_strip"] and may_be_one_design(strip["signature"], row["signature"])]
        if clean and clean[-1] > (place := ordered.index(cover)):
            ordered.insert(clean[-1], ordered.pop(place))
    return ordered if ordered != list(covers) else covers


def cover_reasons(connection: Any, album_id: int, urls: Sequence[str]) -> dict[str, dict[str, object]]:
    """What was said about each of the album's pictures as the album is named and matched now, by address."""
    params = {"album_id": album_id, "urls": list(urls)[:_SNAPSHOT_LIMIT]}
    pictures = connection.execute(
        "select pictures.url, pictures.signature, pictures.by_id, pictures.entity_id from library.album_cover_pictures pictures"
        " join library.local_albums albums on albums.library_id = pictures.library_id and albums.album_key = pictures.album_key"
        " where albums.id = %(album_id)s and pictures.signature is not null"
        " and (pictures.url = any(%(urls)s) or pictures.by_id in ('release', 'release_group'))",
        params).fetchall()
    album = connection.execute(_ALBUM_SQL, params).fetchone() if pictures else None
    if album is None:
        return {}
    verdicts = connection.execute(
        f"select signature, verdict, reason from library.album_cover_verdicts where {_ALBUM}"
        f" and {_SAID_OF_IT} and not second_opinion_due order by judged_at desc limit 64",
        {"library_id": album["library_id"], "album_key": album["album_key"], **_asked_by(AlbumNames.of(album))}).fetchall()
    said = {str(picture["url"]): same_or_none(verdicts, str(picture["signature"])) for picture in pictures}
    reasons = {url: {"verdict": row["verdict"], "reason": row["reason"]} for url, row in said.items() if row is not None}
    known = connection.execute("select others from integration.release_group_namesakes where release_group_mbid = %(group)s",
                               {"group": album["release_group_mbid"]}).fetchone() if album["release_group_mbid"] else None
    ids = {str(album["release_mbid"]), str(album["release_group_mbid"])}
    own = [str(picture["signature"]) for picture in pictures
           if picture["by_id"] in ("release", "release_group") and picture["entity_id"] in ids]
    for picture in pictures if known else ():
        signature = str(picture["signature"])
        other = shown_on(signature, known["others"])
        if other is not None and not any(same_picture(mine, signature) for mine in own):
            reasons[str(picture["url"])] = {"verdict": WRONG, "reason": f"This is the cover of {described(other)}, another recording."}
    return reasons


# Both are index counts (0713). An album whose free look is still to come counts as not judged: what was said of its cover
# may be about an earlier one.
_EXISTING_SQL = """
    select count(*) as albums, count(*) filter (where not by_id_done) as unread,
           count(*) filter (where not by_id_done or shown_cover_said is null) as unjudged,
           count(*) filter (where not by_id_done or shown_cover_said is null and not own_cover_proven) as unjudged_unproven,
           count(*) filter (where by_id_done and shown_cover_said = 'wrong') as wrong,
           count(*) filter (where by_id_done and shown_cover_said = 'wrong' and not own_cover_proven) as wrong_unproven
    from library.album_cover_states where state = 'waiting' and priority = 3
"""
_ANSWERS_SQL = """
    select count(*) as answered, count(*) filter (where shown_cover_said = 'wrong') as answered_wrong
    from library.album_cover_states where shown_cover_said is not null
"""


# The covers an administrator's start lets wait for a look (``queue_existing_cover_checks``), and the walk that starts
# by itself (``queue_next_existing_covers``): of ``states`` and its ``albums``.
_EXISTING_DUE = """states.state = 'not_checked'
                   or states.state in ('chosen', 'not_sure')
                      and states.looked_at_cover is distinct from library.shown_cover_key(albums.cover_path, albums.metadata)
                   -- Told as another recording's, perhaps while covers were not checked. An answer it has is not asked for again.
                   or states.state = 'not_sure' and states.other_recording is not null
                   -- Or was looked at twice, here or in another copy of the library, whose answer may have come since.
                   or states.state = 'not_sure' and exists (
                     select from library.album_cover_verdicts verdicts
                     where verdicts.library_id = albums.library_id and verdicts.album_key = albums.album_key
                       and (verdicts.second_look in ('agrees', 'differs')
                            -- Or was asked about anew elsewhere since its last look, and that answer was brought in.
                            or verdicts.seen is not null and verdicts.judged_at > states.checked_at))
                   -- Or waits for an approval that verdicts brought in since may spare it.
                   or states.state = 'waiting' and states.priority = 3 and states.by_id_done and states.lease_owner is null"""
_SHOWS_A_COVER = "(nullif(albums.cover_path, '') is not null or nullif(albums.metadata ->> 'remote_cover_url', '') is not null)"


def cover_check_settings(config: Mapping[str, object]) -> dict[str, object]:
    """The switch, its approval, and how many albums wait: without a cover, with one that is not settled, asked for,
    and with an existing cover an administrator had checked (``ExistingCovers``)."""
    with pooled_connection(_url(config)) as connection:
        enabled = connection.execute("select enabled from app.cover_check_settings").fetchone()
        waiting = {row["priority"]: row["albums"] for row in connection.execute(
            "select priority, count(*) as albums from library.album_cover_states where state = 'waiting' group by priority")}
        existing = ExistingCovers(**connection.execute(_EXISTING_SQL).fetchone(), **connection.execute(_ANSWERS_SQL).fetchone())
        approval = cover_check_approval.approval_of(connection)
        walk = connection.execute("select rule_version, walked_albums as walked, total_albums as total, completed_at"
                                  " from library.existing_cover_pass").fetchone()
    return {"enabled": bool(enabled and enabled["enabled"]), "missing": waiting.get(1, 0), "unsettled": waiting.get(2, 0),
            "asked": waiting.get(0, 0), "existing": existing, "approval": approval,
            # The walk over existing covers that starts by itself: None before its first batch.
            "existing_pass": {**walk, "completed_at": walk["completed_at"] and walk["completed_at"].isoformat()} if walk else None}


def queue_existing_cover_checks(config: Mapping[str, object]) -> int:
    """Lets every cover an album shows wait for a look, after all albums without a settled cover. One pass over the
    library at once, started by an administrator or ``scripts/cover_answers.py look``; the worker's own walk takes the
    same albums a batch at a time (``queue_next_existing_covers``). How many wait shows as ``existing`` in
    ``cover_check_settings``. A right one stays; for a wrong one see ``_AlbumStep.instead_of_the_wrong_one``. One that was
    chosen, or left in doubt, is looked at once, until the album shows another."""
    with pooled_connection(_url(config)) as connection, connection.transaction():
        return connection.execute(f"""
            update library.album_cover_states states
            set state = 'waiting', priority = 3, by_id_done = false, attempt_count = 0, next_attempt_at = now(), waiting_since = now(),
                free_look = false
            from library.local_albums albums
            where albums.id = states.album_id and ({_EXISTING_DUE}) and {_SHOWS_A_COVER}
        """).rowcount


# The free look at the covers albums came with starts by itself (migration 0723). The number rises when a free rule
# changes what such a look can find: every album is then walked once more.
EXISTING_COVER_RULE = 1
# How many albums one batch walks, and so the most it lets wait. The worker takes a batch only when no album waits for
# it, and rests ``cover_judgment_worker.EXISTING_COVER_PAUSE_SECONDS`` after one that had nothing to look at.
EXISTING_COVER_BATCH = 50
_PASS_ROW_SQL = "select rule_version, after_album_id, completed_at is not null as completed from library.existing_cover_pass for update"
# The one count of the library, made when a pass begins: what its progress is shown against.
_PASS_START_SQL = """
    insert into library.existing_cover_pass as walk (rule_version, total_albums)
    values (%(rule)s, (select count(*) from library.album_cover_states))
    on conflict (only_one) do update
    set rule_version = excluded.rule_version, total_albums = excluded.total_albums, after_album_id = 0, walked_albums = 0,
        started_at = now(), completed_at = null
    where walk.rule_version < excluded.rule_version
"""
# One batch by the states' primary key. Of its albums, those wait that ``queue_existing_cover_checks`` would let wait,
# and one found right whose shown cover is no longer the one that was looked at: the net for a change nothing woke the
# album for, taken with the next rule version. An album this pass took stays as it is (``looked_under``), and so does
# one a worker holds. ``free_look``: while covers are not checked, the look leaves nothing waiting for an answer.
_PASS_BATCH_SQL = f"""
    with batch as (
      select album_id from library.album_cover_states where album_id > %(after)s order by album_id limit %(limit)s
    ), taken as (
      update library.album_cover_states states
      set state = 'waiting', priority = 3, by_id_done = false, attempt_count = 0, next_attempt_at = now(), waiting_since = now(),
          free_look = true, looked_under = %(rule)s, asked_from_state = null, asked_from_priority = null
      from batch, library.local_albums albums
      where states.album_id = batch.album_id and albums.id = batch.album_id and states.lease_owner is null
        and states.looked_under is distinct from %(rule)s
        and ({_EXISTING_DUE} or states.state = 'confirmed'
             and states.looked_at_cover <> library.shown_cover_key(albums.cover_path, albums.metadata))
        and {_SHOWS_A_COVER}
      returning states.album_id
    )
    select (select count(*) from batch) as walked, (select max(album_id) from batch) as last, (select count(*) from taken) as taken
"""


def queue_next_existing_covers(config: Mapping[str, object], *, rule: int = EXISTING_COVER_RULE, limit: int = EXISTING_COVER_BATCH,
                               connect: Callable[[str], Any] = pooled_connection) -> int | None:
    """The next batch of the walk over existing covers: how many of its albums now wait for their look. None once every
    album was walked under this rule version; from then on a call reads the walk's one row and nothing else. The cursor
    only moves forward, and moves in the transaction that lets the batch's albums wait, so a stop loses and repeats
    nothing. An album that changes after the cursor passed it comes back by the wake-ups of its own change."""
    with connect(_url(config)) as connection, connection.transaction():
        walk = connection.execute(_PASS_ROW_SQL).fetchone()
        if walk is None or walk["rule_version"] < rule:
            connection.execute(_PASS_START_SQL, {"rule": rule})
            walk = connection.execute(_PASS_ROW_SQL).fetchone()
        if walk is None or walk["rule_version"] != rule or walk["completed"]:
            return None  # Done; or a newer version of the app has begun its own pass.
        batch = connection.execute(_PASS_BATCH_SQL, {"after": walk["after_album_id"], "limit": limit, "rule": rule}).fetchone()
        if not batch["walked"]:
            connection.execute("update library.existing_cover_pass set completed_at = now() where only_one")
            return None
        connection.execute("update library.existing_cover_pass set after_album_id = %(last)s, walked_albums = walked_albums + %(walked)s"
                           " where only_one", {"last": batch["last"], "walked": batch["walked"]})
        return int(batch["taken"])


# Everything Claude was paid for about an album's covers, for another database of the same library: what it said about a
# picture, what about two of them, and what a web search of an earlier version found. Each is known by the album's key, the pictures'
# signatures, and the names and release it was asked with, never by a row's id. One statement for each, by album key.
_OF_ALBUM = "join library.local_albums albums on albums.library_id = {0}.library_id and albums.album_key = {0}.album_key"
_PAGE = "where {0}.library_id = %(library_id)s and {0}.id > %(after)s order by {0}.id limit %(limit)s"
_EXPORTS = {
    "picture": f"""
        select verdicts.id, albums.album_key, verdicts.signature, verdicts.names_signature, verdicts.same_album, verdicts.verdict, verdicts.reason,
               verdicts.marked, verdicts.nothing_against, verdicts.second_opinion_due, verdicts.provider, verdicts.model, verdicts.judged_at,
               verdicts.weighed_hint, verdicts.clearly_wrong, verdicts.paper_strip, verdicts.second_look, verdicts.seen
        from library.album_cover_verdicts verdicts {_OF_ALBUM.format("verdicts")} {_PAGE.format("verdicts")}""",
    "pair": f"""
        select pairs.id, albums.album_key, pairs.first_signature, pairs.second_signature, pairs.names_signature, pairs.same_album, pairs.verdict,
               pairs.original, pairs.cleaner, pairs.reason, pairs.second_opinion_due, pairs.question_version,
               pairs.provider, pairs.model, pairs.judged_at, pairs.paper_strip
        from library.album_cover_pair_verdicts pairs {_OF_ALBUM.format("pairs")} {_PAGE.format("pairs")}""",
    "web_search": """
        select states.album_id as id, albums.album_key, states.web_search
        from library.album_cover_states states join library.local_albums albums on albums.id = states.album_id
        where albums.library_id = %(library_id)s and states.album_id > %(after)s and states.web_search is not null
        order by states.album_id limit %(limit)s""",
}
# An answer of the same question stays, unless only the first of its two is there, or it called a cover wrong before such
# a cover was looked at twice. One about other names gives way only
# to one about the names the album has here (``current``). About two pictures the answer to the newer wording of the
# question also wins. An album that is not here gets nothing.
_TAKE_OVER = """
    where stored.names_signature = excluded.names_signature and stored.second_opinion_due and not excluded.second_opinion_due
       or stored.names_signature <> excluded.names_signature and %(current)s
"""
# A file from before an answer named its album does not take that name from the same answer here: an album corrected since
# is found by nothing else, and would be asked about again.
_SAME_ALBUM = """coalesce(excluded.same_album, case when stored.names_signature = excluded.names_signature then stored.same_album end)"""
_IMPORTS = {
    "picture": f"""
        insert into library.album_cover_verdicts as stored (
          library_id, album_key, signature, names_signature, same_album, verdict, reason, marked, nothing_against, second_opinion_due,
          provider, model, judged_at, weighed_hint, clearly_wrong, paper_strip, second_look, seen)
        select %(library_id)s, albums.album_key, %(signature)s, %(names_signature)s, %(same_album)s, %(verdict)s, %(reason)s, %(marked)s,
               %(nothing_against)s, %(second_opinion_due)s, %(provider)s, %(model)s, %(judged_at)s, %(weighed_hint)s, %(clearly_wrong)s, %(paper_strip)s,
               %(second_look)s, %(seen)s::jsonb
        from library.local_albums albums where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
        on conflict (library_id, album_key, md5(signature)) do update
        set names_signature = excluded.names_signature, same_album = {_SAME_ALBUM}, verdict = excluded.verdict, marked = excluded.marked,
            reason = excluded.reason, provider = excluded.provider, model = excluded.model, judged_at = excluded.judged_at,
            nothing_against = excluded.nothing_against, second_opinion_due = excluded.second_opinion_due,
            weighed_hint = excluded.weighed_hint, clearly_wrong = excluded.clearly_wrong,
            paper_strip = excluded.paper_strip, second_look = excluded.second_look, seen = excluded.seen""" + _TAKE_OVER + """
           -- One read under the rule about a cover's own words outranks one from before it, whatever either says.
           or stored.names_signature = excluded.names_signature and excluded.seen is not null and stored.seen is null
              and not excluded.second_opinion_due
           or stored.names_signature = excluded.names_signature and stored.verdict = 'wrong' and not stored.clearly_wrong
              and (stored.second_look is null or stored.second_look = 'could_agree') and excluded.second_look in ('agrees', 'differs')""",
    "pair": f"""
        insert into library.album_cover_pair_verdicts as stored (
          library_id, album_key, first_signature, second_signature, names_signature, same_album, verdict, original, cleaner, reason,
          second_opinion_due, question_version, provider, model, judged_at, paper_strip)
        select %(library_id)s, albums.album_key, %(first_signature)s, %(second_signature)s, %(names_signature)s, %(same_album)s, %(verdict)s,
               %(original)s, %(cleaner)s, %(reason)s, %(second_opinion_due)s, %(question_version)s, %(provider)s, %(model)s, %(judged_at)s, %(paper_strip)s
        from library.local_albums albums where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
        on conflict (library_id, album_key, md5(first_signature), md5(second_signature)) do update
        set names_signature = excluded.names_signature, same_album = {_SAME_ALBUM}, verdict = excluded.verdict, original = excluded.original,
            cleaner = excluded.cleaner, reason = excluded.reason, provider = excluded.provider, model = excluded.model,
            judged_at = excluded.judged_at, second_opinion_due = excluded.second_opinion_due,
            question_version = excluded.question_version, paper_strip = excluded.paper_strip
        where stored.names_signature = excluded.names_signature and not excluded.second_opinion_due
              and (stored.second_opinion_due and (excluded.question_version < stored.question_version) is not true
                   or stored.question_version < excluded.question_version)
           or stored.names_signature <> excluded.names_signature and %(current)s""",
    # Its signature names the artist, title and release searched for: the album's look uses it only while they are the same.
    "web_search": """
        update library.album_cover_states states set web_search = %(web_search)s::jsonb
        from library.local_albums albums
        where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s and states.album_id = albums.id
          and states.state <> 'chosen' and (states.web_search is null
            or states.web_search ->> 'signature' <> %(web_search)s::jsonb ->> 'signature' and %(current)s)""",
}


# The album of an answer that is here already and is about other names.
_IN_THE_WAY = {kind: f"select albums.id from library.local_albums albums {here}"
                     " where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s limit 1" for kind, here in {
    "picture": """join library.album_cover_verdicts stored on stored.library_id = albums.library_id and stored.album_key = albums.album_key
        and md5(stored.signature) = md5(%(signature)s) and stored.names_signature <> %(names_signature)s""",
    "pair": """join library.album_cover_pair_verdicts stored on stored.library_id = albums.library_id and stored.album_key = albums.album_key
        and md5(stored.first_signature) = md5(%(first_signature)s) and md5(stored.second_signature) = md5(%(second_signature)s)
        and stored.names_signature <> %(names_signature)s""",
    "web_search": """join library.album_cover_states states on states.album_id = albums.id
        and states.web_search ->> 'signature' <> %(names_signature)s""",
}.items()}


# An answer stored before ``same_album`` was: the same one, brought in again, says it.
_KEEP_SAME_ALBUM = {kind: f"""
    update library.{table} set same_album = %(same_album)s
    where {_ALBUM} and {pictures} and names_signature = %(names_signature)s and same_album is null""" for kind, table, pictures in (
        ("picture", "album_cover_verdicts", "md5(signature) = md5(%(signature)s)"),
        ("pair", "album_cover_pair_verdicts",
         "md5(first_signature) = md5(%(first_signature)s) and md5(second_signature) = md5(%(second_signature)s)"))}


def export_cover_answers(config: Mapping[str, object], library_id: int, kind: str, *, after: int = 0, limit: int = 500,
                         ) -> tuple[list[dict[str, object]], int]:
    """One page of a kind of ``_EXPORTS``. The second value is where the next page begins."""
    with pooled_connection(_url(config)) as connection:
        rows = connection.execute(_EXPORTS[kind], {"library_id": library_id, "after": after, "limit": limit}).fetchall()
    return ([{"kind": kind, **{name: value.isoformat() if isinstance(value, datetime) else value
                               for name, value in row.items() if name != "id"}} for row in rows], rows[-1]["id"] if rows else after)


def import_cover_answers(config: Mapping[str, object], library_id: int, answers: Sequence[Mapping[str, object]]) -> int:
    """Stores exported answers, one keyed write for each, and returns how many were taken over; a second time none is.
    No cover, artbox or album's state changes. An answer counts only where the album is still asked about by the same
    names and release and has the same pictures, so what differs here is asked anew and never judged by it."""
    stored = 0
    with pooled_connection(_url(config)) as connection, connection.transaction():
        for answer in answers:
            values = {"question_version": None, "nothing_against": False, "same_album": None, "weighed_hint": None, "clearly_wrong": False, "paper_strip": None,
                      "second_look": None, "seen": None,
                      **answer, "library_id": library_id, "current": False}
            values["seen"] = None if values["seen"] is None else json.dumps(values["seen"], ensure_ascii=False)
            if answer["kind"] == "web_search":
                values["web_search"] = json.dumps(answer["web_search"])
            elif not answer.get("same_album"):  # A file from before it was kept.
                values["same_album"] = _of_the_same_wording(connection, library_id, answer)
            statement = _IMPORTS[str(answer["kind"])]
            taken = connection.execute(statement, values).rowcount
            if not taken and _is_about_its_names_here(connection, library_id, answer):
                taken = connection.execute(statement, {**values, "current": True}).rowcount
            if not taken and values["same_album"]:
                taken = connection.execute(_KEEP_SAME_ALBUM[str(answer["kind"])], values).rowcount
            stored += taken
    return stored


def _of_the_same_wording(connection: Any, library_id: int, answer: Mapping[str, object]) -> str | None:
    """``AlbumNames.same_album`` for an answer to the very question the album here would be asked. Of another nothing is known."""
    album = connection.execute(_ALBUM_BY_KEY_SQL, {"library_id": library_id, "album_key": answer["album_key"]}).fetchone()
    names = album and AlbumNames.of(album)
    return names.same_album if names and names.signature == answer["names_signature"] else None


def _is_about_its_names_here(connection: Any, library_id: int, answer: Mapping[str, object]) -> bool:
    """Whether the answer in the way of this one is about other names than the album's here, and this one is about those."""
    row = connection.execute(_IN_THE_WAY[str(answer["kind"])], {
        **answer, "library_id": library_id, "names_signature": answer.get("names_signature") or answer["web_search"]["signature"],
    }).fetchone()
    album = row and connection.execute(_ALBUM_SQL, {"album_id": row["id"]}).fetchone()
    if not album:
        return False
    names = AlbumNames.of(album)
    if answer["kind"] == "web_search":
        return answer["web_search"]["signature"] == search_signature(names.artist, names.title, names.release)
    return answer["names_signature"] == names.signature or answer.get("same_album") == names.same_album


def approve_cover_checks(config: Mapping[str, object], *, albums: int, cost_limit_usd: Decimal) -> None:
    with pooled_connection(_url(config)) as connection, connection.transaction():
        cover_check_approval.approve(connection, albums=albums, cost_limit_usd=cost_limit_usd)


def stop_cover_checks(config: Mapping[str, object]) -> None:
    with pooled_connection(_url(config)) as connection, connection.transaction():
        cover_check_approval.stop(connection)
