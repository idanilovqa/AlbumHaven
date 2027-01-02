"""The stored side of the look-ups by sound (0955): which songs are due, their fingerprints and answers, and what is
suggested. Every read is by key or walks an index of the matches without a certain answer, a batch at a time."""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from psycopg.rows import dict_row

from music_app.services.edits_queue_flat_order import FLAT_NAMES_SQL
from music_app.services.edits_queue_states import leaving_hour_sql
from music_app.services.loose_album_scope import LOOSE_FILE_SQL
from music_app.services.loose_track_states import HELD_SQL, HOLD_TRACK_SQL
from music_app.services.musicbrainz_correction_kinds import SOUND_FIELD
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte
from music_app.services.musicbrainz_loose_tracks import LOOSE_TRACK_MATCHER_VERSION
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL
from music_app.services.postgres_connections import leased_connection

ASKED_AGAIN_AFTER = timedelta(days=30)
# How long an album MusicBrainz lacks waits for Discogs' answer: some are never asked there.
DISCOGS_WAIT = timedelta(days=7)
_BATCH = 200
# The albums without a certain match are read again from the first this long after the last pass.
_ALBUMS_READ_AGAIN = timedelta(hours=6)
# A match just stored may stand before one still being stored, so the cursor stays this far behind.
_SETTLED = timedelta(minutes=5)

# ``matches``: its names and length were tried and found nothing certain. A copy is its original's song, a song set
# apart is a person's choice, and one matched with its folder is the folder's.
TRACK_OPEN_SQL = """(matches.state in ('none', 'review') and matches.matcher_version = %(matcher_version)s
      and matches.reason not in ('set_apart', 'known_copy', 'original_matched', 'folder_match'))"""
# ``decision``: no release, or one less than certain, by the matcher itself (0955's index). An album still being
# compared, or a copy of another one, is not looked up.
ALBUM_OPEN_SQL = """(decision.decision_source = 'automatic'
      and (decision.state = 'unresolved' or decision.certainty_tier is not null)
      and decision.diagnostic is distinct from 'budget_exhausted' and decision.diagnostic is distinct from 'duplicate')"""
# The release group suggested for ``albums`` (``sound``), while the album is still open.
SOUND_RELEASE_JOIN_SQL = f"""left join library.sound_lookups sound
      on sound.library_id = albums.library_id and sound.album_key = albums.album_key and sound.result = 'suggested'
     and exists (select 1 from library.local_album_musicbrainz_releases decision
                 where decision.library_id = albums.library_id and decision.album_key = albums.album_key
                   and {ALBUM_OPEN_SQL})"""
_DISCOGS_HAS_IT = """(exists (select 1 from library.local_album_discogs_lookups lookup
        where lookup.library_id = decision.library_id and lookup.album_key = decision.album_key and lookup.state = 'found')
      or exists (select 1 from library.local_album_discogs_releases kept
        where kept.library_id = decision.library_id and kept.album_key = decision.album_key))"""

# One statement each: the next matches after the cursor, those to look up marked, and the cursor moved.
_FIND_TRACKS_SQL = _active_library_cte() + f"""
    , place as materialized (
      select active_library.library_id, cursors.observed_at, cursors.track_id
      from active_library left join library.sound_lookup_cursors cursors
        on cursors.library_id = active_library.library_id and cursors.kind = 'track'
    ), batch as materialized (
      select matches.* from place
      join library.local_track_musicbrainz_matches matches on matches.library_id = place.library_id
      where matches.observed_at < %(settled)s
        and (matches.observed_at, matches.track_id)
            > (coalesce(place.observed_at, '-infinity'), coalesce(place.track_id, 0))
      order by matches.observed_at, matches.track_id limit {_BATCH}
    ), marked as (
      insert into library.sound_lookups as kept (library_id, track_id, due_at)
      select matches.library_id, matches.track_id, %(now)s from batch matches where {TRACK_OPEN_SQL}
      on conflict (track_id) where track_id is not null do update set due_at = least(kept.due_at, excluded.due_at)
      returning 1
    ), moved as (
      insert into library.sound_lookup_cursors as cursors (library_id, kind, observed_at, track_id)
      select library_id, 'track', observed_at, track_id from batch order by observed_at desc, track_id desc limit 1
      on conflict (library_id, kind) do update set observed_at = excluded.observed_at, track_id = excluded.track_id
    )
    select (select count(*) from batch)::integer as read, (select count(*) from marked)::integer as marked
"""
_FIND_ALBUMS_SQL = _active_library_cte() + f"""
    , place as materialized (
      select active_library.library_id, coalesce(cursors.album_key, '') as album_key
      from active_library left join library.sound_lookup_cursors cursors
        on cursors.library_id = active_library.library_id and cursors.kind = 'album'
      where cursors.passed_at is null or cursors.passed_at < %(read_again)s
    ), batch as materialized (
      select decision.library_id, decision.album_key, {ALBUM_OPEN_SQL} as open
      from place
      join library.local_album_musicbrainz_releases decision
        on decision.library_id = place.library_id and decision.album_key > place.album_key
      where decision.decision_source = 'automatic'
        and (decision.state = 'unresolved' or decision.certainty_tier is not null)
      order by decision.album_key limit {_BATCH}
    ), marked as (
      insert into library.sound_lookups (library_id, album_key, due_at)
      select library_id, album_key, %(now)s from batch where open
      on conflict (library_id, album_key) do nothing
      returning 1
    ), moved as (
      insert into library.sound_lookup_cursors as cursors (library_id, kind, album_key, passed_at)
      select place.library_id, 'album',
             case when count(batch.album_key) = {_BATCH} then max(batch.album_key) else '' end,
             case when count(batch.album_key) < {_BATCH} then %(now)s::timestamptz end
      from place left join batch on true group by place.library_id
      on conflict (library_id, kind) do update set album_key = excluded.album_key, passed_at = excluded.passed_at
    )
    select (select count(*) from batch)::integer as read, (select count(*) from marked)::integer as marked
"""
_CLAIM_SQL = _active_library_cte() + """
    , due as (
      select lookups.id from active_library
      join library.sound_lookups lookups on lookups.library_id = active_library.library_id
      where lookups.due_at <= %(now)s and (lookups.leased_until is null or lookups.leased_until <= %(now)s)
      order by lookups.due_at, lookups.id limit 1
      for update of lookups skip locked
    )
    update library.sound_lookups lookups set leased_until = %(leased_until)s from due where lookups.id = due.id
    returning lookups.id, lookups.library_id, lookups.track_id, lookups.album_key, lookups.created_at,
              lookups.result, lookups.release_group_mbid::text as release_group_mbid
"""
# The next approved release group, held, with who approved it, by the index of the approved ones: none waits, none read.
_CLAIM_APPROVED_SQL = _active_library_cte() + f"""
    , approved as (
      select lookups.id, decision.decided_by_account_id
      from active_library
      join library.sound_lookups lookups on lookups.library_id = active_library.library_id
       and lookups.approved_at is not null
      join library.local_album_musicbrainz_correction_decisions decision
        on decision.library_id = lookups.library_id and decision.album_key = lookups.album_key
       and decision.field = '{SOUND_FIELD}' and decision.disc_number = 0 and decision.track_number = 0
       and decision.current_value = '' and decision.proposed_value = lookups.release_group_mbid::text
      where decision.decision = 'approved' and (lookups.leased_until is null or lookups.leased_until <= %(now)s)
      order by lookups.approved_at, lookups.id limit 1
      for update of lookups skip locked
    )
    update library.sound_lookups lookups set leased_until = %(leased_until)s from approved where lookups.id = approved.id
    returning lookups.id, lookups.library_id, lookups.track_id, lookups.album_key,
              lookups.release_group_mbid::text as release_group_mbid, approved.decided_by_account_id
"""
# That approval, if it still stands, held until the save that asks has ended: one taken back meanwhile waits for it. And
# whether its album is still open, as its row in the Edits Queue needs. A release saved after this read is not missed:
# the save then finds another revision.
_APPROVAL_STATE_SQL = f"""
    select case when {ALBUM_OPEN_SQL} then 'open'
                -- Still being compared: open again, or decided, after the artist's next job.
                when decision.diagnostic = 'budget_exhausted' then 'waits'
                when decision.release_group_mbid::text = approval.proposed_value then 'has_it'
                else 'not_open' end as state
    from library.local_album_musicbrainz_correction_decisions approval
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = approval.library_id and decision.album_key = approval.album_key
    where approval.library_id = %(library_id)s and approval.album_key = %(album_key)s and approval.field = '{SOUND_FIELD}'
      and approval.disc_number = 0 and approval.track_number = 0 and approval.current_value = ''
      and approval.proposed_value = %(release_group_mbid)s::text and approval.decision = 'approved'
    for share of approval
"""
_DELETE_APPROVAL_SQL = f"""
    delete from library.local_album_musicbrainz_correction_decisions
    where library_id = %(library_id)s and album_key = %(album_key)s and field = '{SOUND_FIELD}'
      and disc_number = 0 and track_number = 0 and current_value = '' and proposed_value = %(release_group_mbid)s::text
      and decision = 'approved'
"""
# A song (``tracks``) with its live file, its place in it and what was stored of its sound. A song of a CUE sheet that
# splits an image is the image's part.
_SONG_COLUMNS = """
           tracks.id as track_id, tracks.title, tracks.duration_seconds as seconds,
           coalesce(sources.private_path, file.private_path) as path, roots.root_path,
           coalesce(segments.start_frame / 75.0, 0) as start_seconds, segments.track_id is not null as in_image,
           sounds.file_size_bytes, sounds.modified_at_ns, sounds.start_seconds as asked_start, sounds.seconds as asked_seconds,
           sounds.fingerprint, sounds.answer, sounds.recordings, sounds.asked_at"""
_SONG_JOINS = """
    join lateral (
      select files.* from library.local_track_files files
      where files.track_id = tracks.id and files.scan_cache_stale is false order by files.id limit 1
    ) file on true
    left join library.library_roots roots on roots.id = file.library_root_id
    left join library.cue_track_segments segments on segments.track_id = tracks.id
    left join library.cue_media_sources sources on sources.id = segments.media_source_id
    left join library.track_sounds sounds on sounds.track_id = tracks.id"""
_TRACK_SQL = f"""
    select matches.compared_title, matches.compared_artist, matches.compared_album, matches.compared_year,
           {TRACK_OPEN_SQL} as open, {_SONG_COLUMNS}
    from library.local_track_musicbrainz_matches matches
    join library.local_tracks tracks on tracks.id = matches.track_id {_SONG_JOINS}
    where matches.library_id = %(library_id)s and matches.track_id = %(track_id)s
      and exists (select 1 from library.local_track_files files where files.id = file.id and {LOOSE_FILE_SQL})
"""
_ALBUM_SQL = f"""
    select albums.id as album_id, albums.title, decision.release_group_mbid::text as release_group_mbid,
           {ALBUM_OPEN_SQL} and not (decision.state = 'unresolved' and {_DISCOGS_HAS_IT}) as open,
           decision.state = 'unresolved' and not exists (
             select 1 from library.local_album_discogs_lookups lookup
             where lookup.library_id = decision.library_id and lookup.album_key = decision.album_key) as discogs_waits
    from library.local_albums albums
    join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
    where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
"""
_ALBUM_SONGS_SQL = f"""
    select {_SONG_COLUMNS}
    from library.local_tracks tracks {_SONG_JOINS}
    where tracks.library_id = %(library_id)s and tracks.album_id = %(album_id)s and tracks.duration_seconds > 0
      and {COMPARED_TRACK_SQL}
    order by coalesce(nullif(tracks.disc_number, 0), 1), tracks.track_number, tracks.id
"""
_STORE_SOUND_SQL = """
    insert into library.track_sounds as sounds (
      library_id, track_id, file_size_bytes, modified_at_ns, start_seconds, seconds, fingerprint, answer, recordings, asked_at)
    values (%(library_id)s, %(track_id)s, %(file_size_bytes)s, %(modified_at_ns)s, %(start_seconds)s, %(seconds)s,
            %(fingerprint)s, %(answer)s, %(recordings)s::jsonb, %(now)s)
    on conflict (track_id) do update
      set file_size_bytes = excluded.file_size_bytes, modified_at_ns = excluded.modified_at_ns,
          start_seconds = excluded.start_seconds, seconds = excluded.seconds, fingerprint = excluded.fingerprint,
          answer = excluded.answer, recordings = excluded.recordings, asked_at = excluded.asked_at
"""
# A release group approved before, and found again, is approved.
_FINISH_SQL = f"""
    update library.sound_lookups lookups
    set result = %(result)s, release_group_mbid = %(release_group_mbid)s::uuid,
        release_group_title = %(release_group_title)s, songs = %(songs)s, asked = %(asked)s, agreeing = %(agreeing)s,
        due_at = %(due_at)s, leased_until = null, finished_at = %(now)s,
        approved_at = (
          select decision.decided_at from library.local_album_musicbrainz_correction_decisions decision
          where decision.library_id = lookups.library_id and decision.album_key = lookups.album_key
            and decision.field = '{SOUND_FIELD}' and decision.disc_number = 0 and decision.track_number = 0
            and decision.current_value = '' and decision.proposed_value = %(release_group_mbid)s::uuid::text
            and decision.decision = 'approved')
    where id = %(id)s
"""
# A change the matching by names proposes, or a person decided, is never replaced by one found by sound. A certain one is
# applied from the moment it is found, as the names' own (musicbrainz_loose_tracks_postgres).
_DROP_SOUND_CHANGES_SQL = f"""{HOLD_TRACK_SQL}
    delete from library.local_track_musicbrainz_corrections
    where library_id = %(library_id)s and track_id = %(track_id)s and field <> all(%(fields)s::text[])
      and found_by = 'sound' and decision is null and written_at is null and {HELD_SQL}
"""
_STORE_SOUND_CHANGES_SQL = f"""
    insert into library.local_track_musicbrainz_corrections as kept (
      library_id, track_id, field, state, current_value, proposed_value, leaves_at, sort_title, flat_title, flat_artist,
      found_by)
    select %(library_id)s, %(track_id)s, found.field, found.state, found.current_value, found.proposed_value,
           case when found.state = 'certain' then {leaving_hour_sql("%(now)s::timestamptz")} else 'infinity' end,
           left(lower(%(artist)s::text || ' ' || %(title)s::text), 256),
           {FLAT_NAMES_SQL.format(artist="%(artist)s::text", title="%(album)s::text")}, 'sound'
    from unnest(%(fields)s::text[], %(states)s::text[], %(current_values)s::text[], %(proposed_values)s::text[])
      as found(field, state, current_value, proposed_value)
    order by found.field
    on conflict (library_id, track_id, field) do update
      set state = excluded.state, leaves_at = excluded.leaves_at,
          current_value = excluded.current_value, proposed_value = excluded.proposed_value,
          sort_title = excluded.sort_title, flat_title = excluded.flat_title, flat_artist = excluded.flat_artist
      where kept.found_by = 'sound' and kept.decision is null and kept.written_at is null
        and (kept.state, kept.current_value, kept.proposed_value)
            is distinct from (excluded.state, excluded.current_value, excluded.proposed_value)
"""


def approval_state(connection: Any, approval: Mapping[str, object]) -> str:
    """Read in the save's own transaction, before it locks the album: ``approval`` names the library, album and group.
    "open": save it; "waits", "has_it" or "not_open" (_APPROVAL_STATE_SQL); "taken_back"."""
    row = connection.execute(_APPROVAL_STATE_SQL, approval).fetchone()
    return str(row["state"]) if row else "taken_back"


def _tell(connection, lookup: Mapping[str, object], became: str) -> None:
    """Tell open pages, with the transaction (0189), that the album's approved release is being saved or is not after all."""
    connection.execute("select library.note_change(%s, null, 'sound_releases', %s, %s)", (
        lookup["library_id"], f"sound_release_{became}_album_keys", [lookup["album_key"]]))


class SoundLookups:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or leased_connection

    def find_due(self, *, now: datetime) -> int:
        """Mark what became due since the last time, a batch of loose tracks and one of albums; how many matches were
        read. Nothing read: nothing is left to find for now."""
        params = {"now": now, "settled": now - _SETTLED, "read_again": now - _ALBUMS_READ_AGAIN,
                  "matcher_version": LOOSE_TRACK_MATCHER_VERSION}
        return sum(int(self._rows(sql, params)[0]["read"]) for sql in (_FIND_TRACKS_SQL, _FIND_ALBUMS_SQL))

    def claim(self, *, now: datetime, lease: timedelta) -> dict[str, object] | None:
        """The look-up due longest, held for ``lease``."""
        return next(iter(self._rows(_CLAIM_SQL, {"now": now, "leased_until": now + lease})), None)

    def claim_approved(self, *, now: datetime, lease: timedelta) -> dict[str, object] | None:
        """The look-up whose release group was approved first and is not saved yet, held for ``lease``."""
        with self._connect(self._database_url) as connection:
            with connection.cursor(row_factory=dict_row) as cursor:
                approved = cursor.execute(_CLAIM_APPROVED_SQL, {"now": now, "leased_until": now + lease}).fetchone()
            if approved:
                _tell(connection, approved, "saving")  # An open Edits Queue says so on its row.
        return dict(approved) if approved else None

    def load(self, lookup: Mapping[str, object]) -> dict[str, object] | None:
        """The look-up's ``songs`` and what names them; None where it is no longer open."""
        params = {"library_id": lookup["library_id"], "track_id": lookup["track_id"], "album_key": lookup["album_key"],
                  "matcher_version": LOOSE_TRACK_MATCHER_VERSION}
        if lookup["track_id"] is not None:
            [track] = self._rows(_TRACK_SQL, params) or [None]
            return {**track, "songs": [track]} if track and track["open"] else None
        [album] = self._rows(_ALBUM_SQL, params) or [None]
        if not album or not album["open"]:
            return None
        return {**album, "songs": self._rows(_ALBUM_SONGS_SQL, {**params, "album_id": album["album_id"]})}

    def store_sound(self, lookup: Mapping[str, object], song: Mapping[str, object], file: Mapping[str, int], *,
                    fingerprint: str | None, answer: str, recordings: list[Mapping[str, object]], now: datetime) -> None:
        with self._connect(self._database_url) as connection:
            connection.execute(_STORE_SOUND_SQL, {
                "library_id": lookup["library_id"], "track_id": song["track_id"], **file,
                "start_seconds": song["start_seconds"], "seconds": song["seconds"], "fingerprint": fingerprint,
                "answer": answer, "recordings": json.dumps(recordings), "now": now})

    def again_at(self, lookup: Mapping[str, object], due_at: datetime) -> None:
        """Nothing is known yet; the look-up is due again then."""
        with self._connect(self._database_url) as connection:
            connection.execute("update library.sound_lookups set due_at = %s, leased_until = null where id = %s",
                               (due_at, lookup["id"]))

    def hold(self, lookup: Mapping[str, object], until: datetime) -> None:
        """Leave the look-up as it is until then: an approved release is not saved for now."""
        with self._connect(self._database_url) as connection:
            connection.execute("update library.sound_lookups set leased_until = %s where id = %s", (until, lookup["id"]))
            _tell(connection, lookup, "held")

    def finish(self, lookup: Mapping[str, object], found: Mapping[str, object], *, due_at: datetime, now: datetime,
               track: Mapping[str, object] | None = None, changes: list[Mapping[str, object]] = ()) -> None:
        """What was found, and of a loose ``track`` the tags it corrects, in one transaction."""
        with self._connect(self._database_url) as connection:
            if track is not None:
                self._store_changes(connection, lookup, track, changes, now)
            connection.execute(_FINISH_SQL, {
                "id": lookup["id"], "due_at": due_at, "now": now, "result": found["result"],
                **{name: found.get(name) for name in (
                    "release_group_mbid", "release_group_title", "songs", "asked", "agreeing")}})

    def drop(self, lookup: Mapping[str, object]) -> None:
        """No longer open: a certain match, a person's choice or its file is gone. What was suggested goes with it."""
        with self._connect(self._database_url) as connection:
            if lookup["track_id"] is not None:
                connection.execute(_DROP_SOUND_CHANGES_SQL, {
                    "library_id": lookup["library_id"], "track_id": lookup["track_id"], "fields": []})
            connection.execute("delete from library.sound_lookups where id = %s", (lookup["id"],))

    def give_up(self, lookup: Mapping[str, object]) -> None:
        """The album has another release now: its look-up goes, and with it the approval, which a later look-up that finds
        the same release group would else take as given."""
        with self._connect(self._database_url) as connection:
            connection.execute(_DELETE_APPROVAL_SQL, {
                name: lookup[name] for name in ("library_id", "album_key", "release_group_mbid")})
            connection.execute("delete from library.sound_lookups where id = %s", (lookup["id"],))

    @staticmethod
    def _store_changes(connection, lookup: Mapping[str, object], track: Mapping[str, object],
                       changes: list[Mapping[str, object]], now: datetime) -> None:
        params = {"now": now, "states": [change["state"] for change in changes],
                  "library_id": lookup["library_id"], "track_id": lookup["track_id"],
                  "title": track["compared_title"], "artist": track["compared_artist"], "album": track["compared_album"],
                  "fields": [change["field"] for change in changes],
                  "current_values": [change["current_value"] for change in changes],
                  "proposed_values": [change["proposed_value"] for change in changes]}
        connection.execute(_DROP_SOUND_CHANGES_SQL, params)
        if changes:
            connection.execute(_STORE_SOUND_CHANGES_SQL, params)

    def _rows(self, sql: str, params: Mapping[str, object]) -> list[dict[str, object]]:
        with self._connect(self._database_url) as connection:
            with connection.cursor(row_factory=dict_row) as cursor:
                return [dict(row) for row in cursor.execute(sql, params).fetchall()]
