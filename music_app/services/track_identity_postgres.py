"""PostgreSQL authority for track identities, recordings and works (MusicBrainz Delivery 5, migration 0560).

Work arrives per album: triggers append marks, ``claim_album`` takes one album at a time and ``finish_album``
stores its result in one transaction. Every statement is keyed by the album, its recordings or one work; none
reads the library. ``track_identity`` holds the rules, ``track_identity_worker`` the provider calls.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from music_app.services.album_details_facts import FACTS_VERSION
from music_app.services.album_details_facts_postgres import store_release_facts
from music_app.services.album_lineup_postgres import store_release_performers
from music_app.services.loose_album_scope import LOOSE_FILE_SQL
from music_app.services.musicbrainz_corrections_postgres import album_display_rows
from music_app.services.musicbrainz_enrichment_postgres import (
    _active_library_cte,
    _aware_utc,
    _connect,
    _row_mapping,
    _transaction,
)
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL
from music_app.services.title_languages import possible_languages, settled_language
from music_app.services.track_identity import (
    TRACK_IDENTITY_VERSION,
    at_shown_places,
    outlives,
    song_title_key,
    title_can_infer,
    translated_title,
    wants_details,
    work_sections,
)

MARKS_PER_STEP = 1000
TITLES_PER_STEP = 1000
# A claimed album or work comes back by itself when its worker died.
CLAIM_HOLD = timedelta(minutes=10)
FIRST_RETRY = timedelta(minutes=10)
LONGEST_RETRY = timedelta(days=7)
# A release's recordings are read again after this, when its album is looked at again.
RELEASE_FRESH_FOR = timedelta(days=90)
WORK_LINK_MISSING = "musicbrainz_work_link_missing"
# How far up a work belongs to larger works ("aria" < "scene" < "act" < "opera").
_LARGEST_DEPTH = 6
_AFFECTED_ALBUMS = 500


def retry_after(failure_count: int) -> timedelta:
    return min(FIRST_RETRY * (4 ** max(0, failure_count - 1)), LONGEST_RETRY)


def release_read_state_sql(decision: str) -> str:
    """Whether MusicBrainz was asked for the release ``decision`` (library.local_album_musicbrainz_releases) names,
    credits included: 'asked' (a release it does not have too), 'failed' (no answer so far) or 'not_asked'."""
    return f"""case when exists (select 1 from integration.musicbrainz_release_performer_reads reads
                               where reads.release_mbid = {decision}.release_mbid) then 'asked'
      else coalesce((select asked.release_read_state from library.track_identity_albums asked
                     join library.local_albums album on album.id = asked.album_id
                     where album.library_id = {decision}.library_id and album.album_key = {decision}.album_key
                       and asked.release_read_mbid = {decision}.release_mbid), 'not_asked') end"""


def _rows(connection: Any, sql: str, params: Mapping[str, object]) -> list[dict[str, object]]:
    return [_row_mapping(row) for row in connection.execute(sql, params).fetchall()]


class TrackIdentityPostgresRepository:
    def __init__(self, config, *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for track identity.")
        self._connect = connect or _connect

    # The queue.

    def fold_marks(self, *, now: datetime) -> int:
        """Turns the oldest marks into album requests; a request made while its album is worked out stays open."""
        with self._connect(self._database_url) as connection, _transaction(connection):
            row = connection.execute(_FOLD_MARKS_SQL, {"now": _aware_utc(now), "limit": MARKS_PER_STEP}).fetchone()
            return int(_row_mapping(row)["folded"] or 0)

    def tell_title_languages(self) -> bool:
        """The languages of titles kept before 0571, by their letters, a batch at a time; whether any may be left."""
        with self._connect(self._database_url) as connection, _transaction(connection):
            rows = _rows(connection, _UNTOLD_TITLES_SQL, {"limit": TITLES_PER_STEP})
            if rows:
                connection.execute(_TELL_LANGUAGES_SQL, {"titles": json.dumps([
                    {"library_id": row["library_id"], "title_key": row["title_key"],
                     "languages": sorted(possible_languages(str(row["title"])))} for row in rows])})
        return len(rows) == TITLES_PER_STEP

    def claim_album(self, *, now: datetime) -> dict[str, object] | None:
        """The next due album: new and changed ones before the one-time pass over the rest."""
        with self._connect(self._database_url) as connection, _transaction(connection):
            row = connection.execute(_CLAIM_ALBUM_SQL, {"now": _aware_utc(now), "hold": CLAIM_HOLD}).fetchone()
            return _row_mapping(row) if row is not None else None

    def complete_backfill(self, *, now: datetime) -> None:
        """Closes the one-time pass once none of its albums is left (some may have been deleted unread)."""
        with self._connect(self._database_url) as connection, _transaction(connection):
            connection.execute(_COMPLETE_BACKFILL_SQL, {"now": _aware_utc(now)})

    def backfill_progress(self) -> dict[str, object]:
        with self._connect(self._database_url) as connection:
            row = connection.execute(_active_library_cte() + """
                select backfill.total, backfill.checked, backfill.completed_at is not null as completed
                from library.track_identity_backfill backfill
                join active_library on active_library.library_id = backfill.library_id""", {}).fetchone()
        found = _row_mapping(row) if row is not None else {}
        running = bool(found) and not found["completed"]
        return {"track_identity_backfill_in_progress": running,
                "track_identity_backfill_checked": int(found["checked"]) if running else 0,
                "track_identity_backfill_total": int(found["total"]) if running else 0}

    def request_stale(self, *, now: datetime) -> int:
        """The library owner's Sync: albums last read long ago, or with a track MusicBrainz may know more about by
        now, are due again."""
        with self._connect(self._database_url) as connection, _transaction(connection):
            connection.execute(_FORGET_DOUBTED_RELEASES_SQL, {
                "reasons": _ASKED_AGAIN, "read_before": _aware_utc(now) - timedelta(days=1)})
            return max(0, connection.execute(_REQUEST_STALE_SQL, {
                "now": _aware_utc(now), "stale_before": _aware_utc(now) - RELEASE_FRESH_FOR,
                "reasons": _ASKED_AGAIN}).rowcount or 0)

    # One album.

    def load_album(self, album_id: int, *, now: datetime) -> dict[str, object]:
        """The album's compared tracks with their stored identities, its release decision, and the decided
        release's recordings when they were read recently (else None)."""
        with self._connect(self._database_url) as connection:
            tracks = _rows(connection, _TRACKS_SQL, {"album_id": album_id})
            decisions = _rows(connection, _DECISION_SQL, {"album_id": album_id})
            decision = decisions[0] if decisions else None
            recordings = None
            if decision and decision["release_mbid"]:
                fresh = _rows(connection, """
                    select 1 as fresh from integration.musicbrainz_release_recording_reads reads
                    join integration.musicbrainz_release_facts facts using (release_mbid)
                    where release_mbid = %(release)s::uuid and reads.checked_at > %(after)s
                      and facts.facts_version >= %(version)s""", {
                    "release": decision["release_mbid"], "after": _aware_utc(now) - RELEASE_FRESH_FOR,
                    "version": FACTS_VERSION})
                if fresh:
                    recordings = _rows(connection, """
                        select tracks.medium_position, tracks.track_position,
                               tracks.recording_mbid::text as recording_mbid, tracks.title, tracks.length_ms,
                               tracks.isrcs, recordings.artist_credit
                        from integration.musicbrainz_release_recordings tracks
                        left join integration.musicbrainz_recordings recordings on recordings.mbid = tracks.recording_mbid
                        where tracks.release_mbid = %(release)s::uuid""",
                                       {"release": decision["release_mbid"]})
        if decision and isinstance(decision["track_pairing"], str):
            decision["track_pairing"] = json.loads(decision["track_pairing"])
        return {"tracks": tracks, "decision": decision, "release_recordings": recordings}

    def finish_album(self, claim: Mapping[str, object], *, results: Mapping[int, Mapping[str, object]],
                     found: Iterable[Mapping[str, object]] = (), retry: bool = False, observed_at: datetime,
                     songs: Mapping[int, list[dict[str, object]]] | None = None,
                     release_read: tuple[str, str] | None = None) -> None:
        """Stores what was read, each track's result and the songs inside its files (``songs``; None: nothing new
        is known of them), then derives sections, English names and inferred works, and closes the request
        (``retry``: due again later). ``release_read``: the decided release this looked for, and "asked" or "failed"."""
        now, album_id = _aware_utc(observed_at), int(claim["album_id"])
        with self._connect(self._database_url) as connection, _transaction(connection):
            _hold_store(connection)
            for answer in found:
                _store_found(connection, answer, now)
            current = connection.execute("select request_number from library.track_identity_albums"
                                         " where album_id = %(album_id)s for update", {"album_id": album_id}).fetchone()
            if current is None or _row_mapping(current)["request_number"] != claim["request_number"]:
                # The album changed while this was worked out, and is due again (or is gone): what MusicBrainz said
                # stays, what it meant for the tracks as they were is dropped.
                return
            tracks = _rows(connection, _TRACKS_SQL, {"album_id": album_id})
            _store_identities(connection, tracks, results, now)
            if songs is not None:
                connection.execute(_REPLACE_FILE_SONGS_SQL, {"album_id": album_id, "now": now, "rows": json.dumps([
                    {**song, "track_id": track["id"], "library_id": track["library_id"]}
                    for track in tracks for song in songs.get(int(track["id"]), ())])})
            _describe_album(connection, album_id, tracks)
            keys = _rows(connection, _ALBUM_SONGS_SQL, {"album_id": album_id})
            _infer(connection, int(claim["library_id"]), keys, album_id, now)
            failures = int(claim["failure_count"] or 0) + 1 if retry else 0
            read_mbid, read_state = release_read or (None, None)
            connection.execute(_CLOSE_ALBUM_SQL, {
                "album_id": album_id, "request_number": claim["request_number"], "now": now, "failures": failures,
                "retry_at": now + retry_after(failures) if retry else None,
                "read_mbid": read_mbid, "read_state": read_state, "checked_at": now})

    def fail_album(self, claim: Mapping[str, object], *, retry: bool, observed_at: datetime) -> None:
        """The album could not be worked out at all (an error, not an answer): due again later, or closed."""
        now = _aware_utc(observed_at)
        failures = int(claim["failure_count"] or 0) + 1 if retry else 0
        with self._connect(self._database_url) as connection, _transaction(connection):
            connection.execute(_CLOSE_ALBUM_SQL, {
                "album_id": int(claim["album_id"]), "request_number": claim["request_number"], "now": now,
                "failures": failures, "retry_at": now + retry_after(failures) if retry else None,
                # Not checked: the owner's Sync takes it up again.
                "read_mbid": None, "read_state": None, "checked_at": None})

    # Works and releases, one at a time.

    def claim_work(self, *, now: datetime, asked_only: bool) -> str | None:
        return self._claim(_CLAIM_WORK_SQLS[asked_only], now=now)

    def store_work(self, *, work_mbid: str, answer: Mapping[str, object], observed_at: datetime) -> None:
        """One work's details. Its albums are described again where it brings an English name or larger works."""
        now = _aware_utc(observed_at)
        with self._connect(self._database_url) as connection, _transaction(connection):
            _hold_store(connection)
            if answer.get("classification") != "complete":
                # MusicBrainz has the work no more: what was read of it stays, and it is not asked about again.
                connection.execute("""
                    update integration.musicbrainz_works
                    set details_checked_at = %(now)s, details_requested_at = null, details_priority = 0,
                        next_attempt_at = null, failure_count = 0
                    where mbid = %(mbid)s::uuid""", {"mbid": work_mbid, "now": now})
                return
            canonical = str(answer["canonical_mbid"])
            # The answer replaces what the work says of itself and of the works related to it. Its parts stay: each
            # part names this work from its own side (a recording's answer stores that), and the answer lists only
            # the first parts of a large work, or none.
            connection.execute("""delete from integration.musicbrainz_work_relations
                                  where work_mbid = %(mbid)s::uuid
                                     or (related_mbid = %(mbid)s::uuid and relation <> 'part_of')""",
                               {"mbid": canonical})
            connection.execute("delete from integration.musicbrainz_work_credits where work_mbid = %(mbid)s::uuid",
                               {"mbid": canonical})
            _store_found(connection, answer, now, work_mbid=canonical)
            if canonical != work_mbid:
                connection.execute(_MOVE_WORK_LINKS_SQL, {"old": work_mbid, "new": canonical})
                connection.execute("delete from integration.musicbrainz_works where mbid = %(old)s::uuid",
                                   {"old": work_mbid})
            connection.execute(_WORK_READ_SQL, {
                "mbid": canonical, "english_title": answer.get("english_title"),
                "performances": answer.get("performance_count"), "now": now})
            if answer.get("english_title") or canonical != work_mbid or any(
                    row["relation"] == "part_of" and row["work_mbid"] == canonical
                    for row in answer.get("work_relations") or []):
                connection.execute(_MARK_WORK_ALBUMS_SQL, {"mbid": canonical, "limit": _AFFECTED_ALBUMS})
            # Its performances may tell which work a local recording without a link is of.
            for library in _rows(connection, _active_library_cte() + "select library_id from active_library", {}):
                _infer(connection, int(library["library_id"]), _rows(connection, _WORK_SONGS_SQL, {"mbid": canonical}),
                       None, now)

    def claim_recording_releases(self, *, now: datetime) -> str | None:
        return self._claim(_CLAIM_RELEASES_SQL, now=now)

    def store_recording_releases(self, *, recording_mbid: str, answer: Mapping[str, object],
                                 observed_at: datetime) -> None:
        releases = list(answer.get("releases") or [])
        with self._connect(self._database_url) as connection, _transaction(connection):
            connection.execute("delete from integration.musicbrainz_recording_releases"
                               " where recording_mbid = %(mbid)s::uuid", {"mbid": recording_mbid})
            connection.execute(_STORE_RELEASES_SQL, {"mbid": recording_mbid, "rows": json.dumps(releases)})
            connection.execute("""
                update integration.musicbrainz_recordings
                set releases_requested_at = null, releases_checked_at = %(now)s, release_count = %(count)s,
                    next_attempt_at = null, failure_count = 0
                where mbid = %(mbid)s::uuid""", {
                "mbid": recording_mbid, "now": _aware_utc(observed_at),
                "count": int(answer.get("release_count") or 0)})

    def rest(self, *, kind: str, mbid: str, observed_at: datetime) -> None:
        """MusicBrainz did not answer about a work or a recording's releases: asked again later."""
        table = {"work": "integration.musicbrainz_works", "recording": "integration.musicbrainz_recordings"}[kind]
        with self._connect(self._database_url) as connection, _transaction(connection):
            connection.execute(f"""
                update {table} set failure_count = failure_count + 1,
                  next_attempt_at = %(now)s + least(%(first)s * power(4, least(failure_count, 6)), %(longest)s)
                where mbid = %(mbid)s::uuid""", {"mbid": mbid, "now": _aware_utc(observed_at), "first": FIRST_RETRY,
                                                "longest": LONGEST_RETRY})

    def _claim(self, sql: str, *, now: datetime, **params: object) -> str | None:
        with self._connect(self._database_url) as connection, _transaction(connection):
            row = connection.execute(sql, {"now": _aware_utc(now), "hold": CLAIM_HOLD, **params}).fetchone()
            return str(_row_mapping(row)["mbid"]) if row is not None else None

    # The library owner's own choice.

    def assign_recording(self, *, track_id: int, answer: Mapping[str, object], observed_at: datetime) -> bool:
        """The recording the library owner names for a track; no automatic result replaces it."""
        now = _aware_utc(observed_at)
        return self._change_track(track_id, now, lambda connection, track: (
            _store_found(connection, answer, now),
            connection.execute(_ASSIGN_SQL, {
                "track_id": track_id, "library_id": track["library_id"], "recording": answer["recording_mbid"],
                "seconds": track["duration_seconds"], "version": TRACK_IDENTITY_VERSION, "now": now}),
            # Tag proposals asked for name the new recording.
            connection.execute("""insert into library.track_identity_marks (album_id)
                                  select album_id from library.track_identity_tag_requests
                                  where album_id = %(album_id)s""", {"album_id": track["album_id"]})))

    def clear_assignment(self, *, track_id: int, observed_at: datetime) -> bool:
        """Back to automatic: the owner's choice goes and the album is worked out again."""
        return self._change_track(track_id, _aware_utc(observed_at), lambda connection, track: (
            connection.execute("""delete from library.local_track_identities
                                  where track_id = %(track_id)s and decision_source = 'manual'""",
                               {"track_id": track_id}),
            connection.execute("insert into library.track_identity_marks (album_id) values (%(album_id)s)",
                               {"album_id": track["album_id"]})))

    # Tag proposals (0561).

    def request_tag_proposals(self, *, track_id: int, actor_account_id: int | None, observed_at: datetime) -> bool:
        """The owner asks for the identity tags of this track's album: worked out next, listed in the Edits Queue."""
        with self._connect(self._database_url) as connection, _transaction(connection):
            row = connection.execute(_REQUEST_TAGS_SQL, {
                "track_id": track_id, "actor": actor_account_id, "now": _aware_utc(observed_at)}).fetchone()
            return row is not None

    def has_track(self, track_id: int) -> bool:
        with self._connect(self._database_url) as connection:
            return connection.execute(_active_library_cte() + """
                select 1 from library.local_tracks tracks
                join active_library on active_library.library_id = tracks.library_id
                where tracks.id = %(track_id)s""", {"track_id": track_id}).fetchone() is not None

    def track_paths(self, track_ids: Sequence[int]) -> dict[int, str]:
        """The album's own file of each of these tracks, to read its tags from."""
        with self._connect(self._database_url) as connection:
            return {int(row["track_id"]): str(row["path"]) for row in _rows(connection, _TRACK_PATHS_SQL, {
                "track_ids": list(track_ids)})}

    def tag_proposal_tracks(self, album_id: int) -> list[dict[str, object]] | None:
        """The album's identified tracks with their files and what their tags should say; None when not asked for."""
        with self._connect(self._database_url) as connection:
            if connection.execute("select 1 from library.track_identity_tag_requests where album_id = %(album_id)s",
                                  {"album_id": album_id}).fetchone() is None:
                return None
            return _rows(connection, _TAG_TRACKS_SQL, {"album_id": album_id})

    def store_tag_proposals(self, album_id: int, rows: list[dict[str, object]], *, observed_at: datetime) -> None:
        with self._connect(self._database_url) as connection, _transaction(connection):
            connection.execute(_REPLACE_TAG_PROPOSALS_SQL, {
                "album_id": album_id, "rows": json.dumps(rows), "now": _aware_utc(observed_at)})

    def _change_track(self, track_id: int, now: datetime, change: Callable[[Any, dict[str, object]], object]) -> bool:
        with self._connect(self._database_url) as connection, _transaction(connection):
            _hold_store(connection)
            tracks = _rows(connection, _active_library_cte() + """
                select tracks.id, tracks.library_id, tracks.album_id, tracks.duration_seconds
                from library.local_tracks tracks join active_library on active_library.library_id = tracks.library_id
                where tracks.id = %(track_id)s and tracks.album_id is not null""", {"track_id": track_id})
            if not tracks:
                return False
            change(connection, tracks[0])
            album_id = int(tracks[0]["album_id"])
            _describe_album(connection, album_id, _rows(connection, _TRACKS_SQL, {"album_id": album_id}))
            _infer(connection, int(tracks[0]["library_id"]), _rows(connection, _ALBUM_SONGS_SQL, {"album_id": album_id}),
                   album_id, now)
            return True


def _hold_store(connection: Any) -> None:
    """Two lanes storing the same recordings in another order would wait for each other forever."""
    connection.execute("select pg_advisory_xact_lock(hashtextextended('track-identity-store', 0))")


def _store_found(connection: Any, answer: Mapping[str, object], now: datetime, *, work_mbid: str | None = None) -> None:
    """The recordings, works and links one answer names, each upserted by its key."""
    works = list(answer.get("works") or [])
    performed = {row["work_mbid"] for row in answer.get("recording_works") or []} if work_mbid is None else {work_mbid}
    parents = {row["related_mbid"] for row in answer.get("work_relations") or []
               if row["relation"] == "part_of" and row["work_mbid"] in performed}
    recordings = [{**row, "title_key": song_title_key(row["title"])} for row in answer.get("recordings") or []]
    params = {
        "now": now,
        "recordings": json.dumps(recordings),
        "works": json.dumps([{**row, "wanted": row["mbid"] != work_mbid and (
            row["mbid"] in parents or (row["mbid"] in performed and wants_details(row, is_parent=False)))}
            for row in works]),
        "recording_works": json.dumps(list(answer.get("recording_works") or [])),
        "relations": json.dumps(list(answer.get("work_relations") or [])),
        "credits": json.dumps(list(answer.get("work_credits") or [])),
        "recording_relations": json.dumps(list(answer.get("recording_relations") or [])),
        "read": [row["mbid"] for row in recordings if row.get("works_read")],
        "release": answer.get("release_mbid"),
        "tracks": json.dumps(list(answer.get("tracks") or [])),
    }
    connection.execute(_STORE_ENTITIES_SQL, params)
    if params["read"]:
        # A recording read whole replaces what was linked to it.
        connection.execute("delete from integration.musicbrainz_recording_works"
                           " where recording_mbid = any(%(read)s::uuid[])", params)
        connection.execute("delete from integration.musicbrainz_recording_relations"
                           " where recording_mbid = any(%(read)s::uuid[])", params)
    connection.execute(_STORE_LINKS_SQL, params)
    if params["release"]:
        connection.execute("delete from integration.musicbrainz_release_recordings"
                           " where release_mbid = %(release)s::uuid", params)
        connection.execute(_STORE_RELEASE_TRACKS_SQL, params)
        if "performers" in answer:
            store_release_performers(connection, release=params["release"], performers=answer["performers"],
                                     lineup_credits=answer["lineup_credits"], taken_roles=answer["taken_roles"],
                                     now=now)
        if "facts" in answer:
            store_release_facts(connection, release=params["release"], facts=answer["facts"], now=now)


def _store_identities(connection: Any, tracks: list[dict[str, object]], results: Mapping[int, Mapping[str, object]],
                      now: datetime) -> None:
    rows = [{"track_id": track["id"], "library_id": track["library_id"],
             "state": "matched" if result.get("recording_mbid") else "unresolved",
             "recording_mbid": result.get("recording_mbid"), "release_mbid": result.get("release_mbid"),
             "release_disc": result.get("release_disc"), "release_position": result.get("release_position"),
             "reason": result.get("reason"), "evidence": list(result.get("evidence") or []),
             "matched_seconds": float(track["duration_seconds"])
             if result.get("recording_mbid") and track["duration_seconds"] is not None else None}
            for track in tracks for result in [results.get(int(track["id"]))]
            if result is not None and not outlives(track, result, track)]
    connection.execute(_STORE_IDENTITIES_SQL, {"rows": json.dumps(rows), "version": TRACK_IDENTITY_VERSION, "now": now})


def _describe_album(connection: Any, album_id: int, tracks: list[dict[str, object]]) -> None:
    """Each track's section and English name, from the works its recording performs and the title and place it is
    shown with."""
    performed = _rows(connection, _ALBUM_WORKS_SQL, {"album_id": album_id})
    # A recording of several works stands under what they all belong to (movements run together), or under nothing.
    works = {int(row["track_id"]): [str(work) for work in row["work_mbids"]] for row in performed}
    hierarchy = _rows(connection, _LARGER_WORKS_SQL, {
        "works": sorted({work for held in works.values() for work in held}), "depth": _LARGEST_DEPTH})
    parents: dict[str, list[str]] = {}
    for row in hierarchy:
        parents.setdefault(str(row["work_mbid"]), []).append(str(row["parent_mbid"]))
    placed = at_shown_places(tracks, album_display_rows(connection, album_id=album_id)) if works else tracks
    sections = work_sections(placed, works, parents, {str(row["parent_mbid"]): str(row["title"]) for row in hierarchy})
    english = {int(row["track_id"]): row for row in performed if row["work_count"] == 1}
    connection.execute(_DESCRIBE_SQL, {"track_ids": [track["id"] for track in tracks], "rows": json.dumps([
        {"track_id": track["id"], "work_section": sections.get(int(track["id"])),
         "translated_title": translated_title(track["shown_title"], english.get(int(track["id"])))} for track in tracks])})
    wanted = []
    for row in _rows(connection, _WANT_TRANSLATIONS_SQL, {"album_id": album_id, "foreign": _FOREIGN_LETTER}):
        settled = settled_language(row["title"], row["release_language"])
        wanted.append({"title": row["title"], "settled": settled is not None,
                       "languages": [settled] if settled else sorted(possible_languages(str(row["title"])))})
    if wanted:
        connection.execute(_KEEP_TITLES_SQL, {"album_id": album_id, "titles": json.dumps(wanted)})


def _infer(connection: Any, library_id: int, songs: Iterable[Mapping[str, object]], album_id: int | None,
           now: datetime) -> None:
    """The work of each local recording MusicBrainz links to none, for these songs (artist and title): the
    one work the same artist's other recordings of that title are linked to. Two works prove neither."""
    keys = sorted({(str(song["artist_mbid"]), str(song["title_key"])) for song in songs
                   if song["artist_mbid"] and title_can_infer(str(song["title_key"]))})
    params = {"library_id": library_id, "artists": [key[0] for key in keys], "titles": [key[1] for key in keys],
              "album_id": album_id, "now": now, "reason": WORK_LINK_MISSING}
    connection.execute(_INFER_SQL, params)
    connection.execute(_FLAG_ALBUMS_SQL, params)


_REQUEST_TAGS_SQL = _active_library_cte() + """
    , asked as (
      insert into library.track_identity_tag_requests (album_id, library_id, requested_by_account_id, requested_at)
      select albums.id, albums.library_id, %(actor)s, %(now)s
      from library.local_tracks tracks
      join active_library on active_library.library_id = tracks.library_id
      join library.local_albums albums on albums.id = tracks.album_id
      where tracks.id = %(track_id)s
      on conflict (album_id) do update set requested_at = excluded.requested_at,
        requested_by_account_id = excluded.requested_by_account_id
      returning album_id
    )
    insert into library.track_identity_marks (album_id) select album_id from asked returning album_id
"""
# A track with a live file of its own (a CUE sheet's has none), and its single work: a medley's files keep their
# own credits. The disc is numbered as the album's comparison numbers it, over all of its tracks.
_TAG_TRACKS_SQL = f"""
    select tracks.id as track_id, tracks.disc_number, coalesce(tracks.track_number, 0) as track_number,
           case when identity.state = 'matched' then files.private_path end as path,
           identity.recording_mbid::text as recording_id, work.mbid::text as work_id,
           (select string_agg(credits.artist_name, '; ' order by credits.artist_name)
            from integration.musicbrainz_work_credits credits
            where credits.work_mbid = work.mbid and credits.role = 'composer') as composer,
           (select string_agg(credits.artist_name, '; ' order by credits.artist_name)
            from integration.musicbrainz_work_credits credits
            where credits.work_mbid = work.mbid and credits.role = 'lyricist') as lyricist
    from library.local_tracks tracks
    left join library.local_track_identities identity on identity.track_id = tracks.id
    left join lateral (
      select min(links.work_mbid::text)::uuid as mbid from integration.musicbrainz_recording_works links
      where links.recording_mbid = identity.recording_mbid having count(*) = 1) work on true
    -- The album's own file: a copy of the song in a loose tracks folder is never corrected, so never read for it.
    left join lateral (
      select files.private_path from library.local_track_files files
      where files.track_id = tracks.id and files.scan_cache_stale is false and not ({LOOSE_FILE_SQL})
        and not exists (select 1 from library.cue_track_segments segment where segment.track_id = tracks.id)
      order by files.id limit 1) files on true
    where tracks.album_id = %(album_id)s and {COMPARED_TRACK_SQL}
    order by tracks.disc_number nulls first, tracks.track_number, tracks.id
"""
_TRACK_PATHS_SQL = f"""
    select tracks.id as track_id, files.private_path as path
    from library.local_tracks tracks
    cross join lateral (
      select files.private_path from library.local_track_files files
      where files.track_id = tracks.id and files.scan_cache_stale is false and not ({LOOSE_FILE_SQL})
        and not exists (select 1 from library.cue_track_segments segment where segment.track_id = tracks.id)
      order by files.id limit 1) files
    where tracks.id = any(%(track_ids)s::bigint[])
"""
_REPLACE_TAG_PROPOSALS_SQL = """
    with album as (
      select library_id, album_key from library.local_albums where id = %(album_id)s
    ), wanted as (
      select album.library_id, album.album_key, rows.* from album cross join jsonb_to_recordset(%(rows)s::jsonb) as rows(
        field text, disc_number integer, track_number integer, current_value text, proposed_value text)
    ), stale as (
      delete from library.local_album_musicbrainz_proposals proposal using album
      where proposal.library_id = album.library_id and proposal.album_key = album.album_key
        and proposal.kind = 'track_identity'
        and not exists (select 1 from wanted where (wanted.field, wanted.disc_number, wanted.track_number)
                                                 = (proposal.field, proposal.disc_number, proposal.track_number))
    )
    insert into library.local_album_musicbrainz_proposals as held (
      library_id, album_key, field, disc_number, track_number, current_value, proposed_value, kind, observed_at)
    select library_id, album_key, field, disc_number, track_number, current_value, proposed_value, 'track_identity',
           %(now)s
    from wanted
    on conflict (library_id, album_key, field, disc_number, track_number) do update
    set current_value = excluded.current_value, proposed_value = excluded.proposed_value,
        observed_at = excluded.observed_at
    where (held.current_value, held.proposed_value) is distinct from (excluded.current_value, excluded.proposed_value)
"""

_FOLD_MARKS_SQL = """
    with taken as (
      delete from library.track_identity_marks
      where id in (select id from library.track_identity_marks order by id limit %(limit)s for update skip locked)
      returning album_id
    ), leaving as (
      select library_id, count(*) as albums from library.track_identity_albums
      where album_id in (select album_id from taken) and in_backfill
      group by library_id
    ), left_pass as (
      update library.track_identity_backfill backfill
      set checked = least(backfill.total, backfill.checked + leaving.albums)
      from leaving
      where backfill.library_id = leaving.library_id and backfill.completed_at is null
    ), queued as (
      insert into library.track_identity_albums as queue (album_id, library_id, due_at)
      select albums.id, albums.library_id, %(now)s
      from library.local_albums albums
      where albums.id in (select album_id from taken)
      order by albums.id
      on conflict (album_id) do update
      set due_at = excluded.due_at, request_number = queue.request_number + 1, failure_count = 0, in_backfill = false
    )
    select count(*) as folded from taken
"""

_CLAIM_ALBUM_SQL = """
    update library.track_identity_albums queue
    set due_at = %(now)s + %(hold)s
    where queue.album_id = (
      select album_id from library.track_identity_albums
      where due_at is not null and due_at <= %(now)s
      order by in_backfill, due_at, album_id
      limit 1
      for update skip locked)
    returning queue.album_id, queue.library_id, queue.request_number, queue.failure_count, queue.in_backfill
"""

_CLOSE_ALBUM_SQL = """
    with closed as (
      update library.track_identity_albums queue
      set due_at = case when queue.request_number = %(request_number)s then %(retry_at)s else queue.due_at end,
          failure_count = case when queue.request_number = %(request_number)s then %(failures)s else 0 end,
          in_backfill = false, checked_at = %(checked_at)s,
          release_read_mbid = %(read_mbid)s::uuid, release_read_state = %(read_state)s
      from (select album_id, in_backfill from library.track_identity_albums where album_id = %(album_id)s) before
      where queue.album_id = before.album_id
      returning queue.library_id, before.in_backfill
    )
    update library.track_identity_backfill backfill
    set checked = least(backfill.total, backfill.checked + 1)
    from closed
    where closed.in_backfill and backfill.library_id = closed.library_id and backfill.completed_at is null
"""

_COMPLETE_BACKFILL_SQL = """
    update library.track_identity_backfill backfill
    set completed_at = %(now)s, checked = backfill.total
    where backfill.completed_at is null
      and not exists (select 1 from library.track_identity_albums queue
                      where queue.in_backfill and queue.due_at is not null and queue.library_id = backfill.library_id)
"""

_REQUEST_STALE_SQL = _active_library_cte() + """
    update library.track_identity_albums queue
    set due_at = %(now)s, request_number = queue.request_number + 1, failure_count = 0
    from active_library
    where queue.library_id = active_library.library_id
      and queue.due_at is null
      -- Never checked and not due: closed after failing in every attempt.
      and (queue.checked_at is null or queue.checked_at < %(stale_before)s
           or queue.album_id in (select tracks.album_id from library.local_track_identities identity
                                 join library.local_tracks tracks on tracks.id = identity.track_id
                                 where identity.library_id = active_library.library_id
                                   and identity.state = 'unresolved' and identity.reason = any(%(reasons)s)))
"""
# What asking MusicBrainz again can change. The other reasons follow the album's release decision and its files, and
# a change of either makes the album due by itself.
_ASKED_AGAIN = ["provider_unavailable", "mirror_catching_up", "provider_exhausted", "release_missing",
                "recording_missing", "edition_undecided", "title_conflict", "length_conflict", "credit_conflict"]
# Their releases are read again for it: the stored copy would only say the same. One read within the last day is
# not, so a Sync pressed again costs nothing.
_FORGET_DOUBTED_RELEASES_SQL = _active_library_cte() + """
    delete from integration.musicbrainz_release_recording_reads reads
    using active_library
    where reads.checked_at < %(read_before)s
      and reads.release_mbid in (select identity.release_mbid from library.local_track_identities identity
                                 where identity.library_id = active_library.library_id
                                   and identity.state = 'unresolved' and identity.reason = any(%(reasons)s)
                                   and identity.release_mbid is not null)
"""

# The title, disc and number are the file's own: the release decision's pairing names tracks by their tags.
# ``shown_title`` is the title as corrected, from the moment the correction is in the Edits Queue.
# ``corrected_elsewhere``: the album's corrections come from another source than the release it is decided to now, so
# they may prove a recording on it.
_TRACKS_SQL = f"""
    select tracks.id, tracks.library_id, tracks.track_key, tracks.title,
           coalesce(tracks.corrected_title, tracks.title) as shown_title, tracks.disc_number, tracks.track_number,
           tracks.duration_seconds, tracks.metadata ->> 'artist' as artist,
           coalesce(corrections.source <> 'musicbrainz' or corrections.release_mbid <> decision.release_mbid, false)
             as corrected_elsewhere,
           identity.evidence, identity.state, identity.reason, identity.recording_mbid::text as recording_mbid,
           identity.release_mbid::text as release_mbid,
           identity.decision_source, identity.matched_seconds
    from library.local_tracks tracks
    join library.local_albums albums on albums.id = tracks.album_id
    left join library.local_track_identities identity on identity.track_id = tracks.id
    left join library.local_album_musicbrainz_corrections corrections
      on corrections.library_id = albums.library_id and corrections.album_key = albums.album_key
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
    where tracks.album_id = %(album_id)s and {COMPARED_TRACK_SQL}
    order by tracks.disc_number nulls first, tracks.track_number, tracks.id
"""

_DECISION_SQL = """
    select decision.state, decision.release_mbid::text as release_mbid,
           decision.release_group_mbid::text as release_group_mbid, decision.disc_position, decision.match_quality,
           decision.track_pairing, decision.signals
    from library.local_albums albums
    join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
    where albums.id = %(album_id)s
"""

_STORE_ENTITIES_SQL = """
    with recordings as (
      insert into integration.musicbrainz_recordings as stored (
        mbid, title, title_key, length_ms, disambiguation, first_release_date, artist_credit, artist_mbid,
        works_checked_at, refreshed_at)
      select mbid, title, title_key, length_ms, disambiguation, first_release_date, coalesce(artist_credit, ''),
             artist_mbid, case when works_read then %(now)s::timestamptz end, %(now)s
      from jsonb_to_recordset(%(recordings)s::jsonb) as rows(
        mbid uuid, title text, title_key text, length_ms integer, disambiguation text, first_release_date text,
        artist_credit text, artist_mbid uuid, works_read boolean)
      on conflict (mbid) do update
      -- A recording named only by a track list (its works unread) never replaces what its own answer said of it.
      set title = case when excluded.works_checked_at is null and stored.works_checked_at is not null then stored.title else excluded.title end,
          title_key = case when excluded.works_checked_at is null and stored.works_checked_at is not null then stored.title_key else excluded.title_key end,
          length_ms = coalesce(excluded.length_ms, stored.length_ms),
          disambiguation = case when excluded.works_checked_at is null and stored.works_checked_at is not null then stored.disambiguation else excluded.disambiguation end,
          first_release_date = coalesce(excluded.first_release_date, stored.first_release_date),
          artist_credit = coalesce(nullif(excluded.artist_credit, ''), stored.artist_credit),
          artist_mbid = coalesce(excluded.artist_mbid, stored.artist_mbid),
          works_checked_at = coalesce(excluded.works_checked_at, stored.works_checked_at),
          refreshed_at = excluded.refreshed_at
    )
    insert into integration.musicbrainz_works as stored (
      mbid, title, work_type, languages, disambiguation, details_requested_at, refreshed_at)
    select mbid, title, type, coalesce(languages, '{}'::text[]), disambiguation,
           case when wanted then %(now)s::timestamptz end, %(now)s
    from jsonb_to_recordset(%(works)s::jsonb) as rows(
      mbid uuid, title text, type text, languages text[], disambiguation text, wanted boolean)
    on conflict (mbid) do update
    set title = excluded.title, work_type = coalesce(excluded.work_type, stored.work_type),
        languages = case when excluded.languages = '{}'::text[] then stored.languages else excluded.languages end,
        disambiguation = excluded.disambiguation, refreshed_at = excluded.refreshed_at,
        details_requested_at = case when stored.details_checked_at is null
          then coalesce(stored.details_requested_at, excluded.details_requested_at) else stored.details_requested_at end
"""

_STORE_LINKS_SQL = """
    with performed as (
      insert into integration.musicbrainz_recording_works (recording_mbid, work_mbid, attributes, begin_date, end_date)
      select recording_mbid, work_mbid, attributes, begin_date, end_date
      from jsonb_to_recordset(%(recording_works)s::jsonb) as rows(
        recording_mbid uuid, work_mbid uuid, attributes text[], begin_date text, end_date text)
      on conflict (recording_mbid, work_mbid) do update
      set attributes = excluded.attributes, begin_date = excluded.begin_date, end_date = excluded.end_date
    ), related as (
      insert into integration.musicbrainz_work_relations (work_mbid, related_mbid, relation, position)
      select work_mbid, related_mbid, relation, position
      from jsonb_to_recordset(%(relations)s::jsonb) as rows(
        work_mbid uuid, related_mbid uuid, relation text, position integer)
      on conflict (work_mbid, related_mbid, relation) do update
      set position = coalesce(excluded.position, integration.musicbrainz_work_relations.position)
    ), credited as (
      insert into integration.musicbrainz_work_credits (work_mbid, artist_mbid, role, artist_name)
      select work_mbid, artist_mbid, role, name
      from jsonb_to_recordset(%(credits)s::jsonb) as rows(work_mbid uuid, artist_mbid uuid, role text, name text)
      on conflict (work_mbid, artist_mbid, role) do update set artist_name = excluded.artist_name
    )
    insert into integration.musicbrainz_recording_relations (
      recording_mbid, related_mbid, relation, direction, title, artist_credit, first_release_date, video)
    select recording_mbid, related_mbid, relation, direction, title, artist_credit, first_release_date, video
    from jsonb_to_recordset(%(recording_relations)s::jsonb) as rows(
      recording_mbid uuid, related_mbid uuid, relation text, direction text, title text, artist_credit text,
      first_release_date text, video boolean)
    on conflict (recording_mbid, relation, direction, related_mbid) do update
    set title = excluded.title, artist_credit = excluded.artist_credit,
        first_release_date = excluded.first_release_date, video = excluded.video
"""

_STORE_RELEASE_TRACKS_SQL = """
    with tracks as (
      insert into integration.musicbrainz_release_recordings (
        release_mbid, medium_position, track_position, recording_mbid, title, length_ms, isrcs)
      select %(release)s::uuid, medium_position, track_position, recording_mbid, title, length_ms,
             array(select jsonb_array_elements_text(coalesce(rows.isrcs, '[]'::jsonb)))
      from jsonb_to_recordset(%(tracks)s::jsonb) as rows(
        medium_position integer, track_position integer, recording_mbid uuid, title text, length_ms integer,
        isrcs jsonb)
    )
    insert into integration.musicbrainz_release_recording_reads (release_mbid, checked_at)
    values (%(release)s::uuid, %(now)s)
    on conflict (release_mbid) do update set checked_at = excluded.checked_at
"""

_STORE_IDENTITIES_SQL = """
    insert into library.local_track_identities as stored (
      track_id, library_id, state, recording_mbid, release_mbid, release_disc, release_position, reason, evidence,
      matched_seconds, matcher_version, observed_at)
    select track_id, library_id, state, recording_mbid, release_mbid, release_disc, release_position, reason,
           evidence, matched_seconds, %(version)s, %(now)s
    from jsonb_to_recordset(%(rows)s::jsonb) as rows(
      track_id bigint, library_id bigint, state text, recording_mbid uuid, release_mbid uuid, release_disc integer,
      release_position integer, reason text, evidence text[], matched_seconds numeric)
    where exists (select 1 from library.local_tracks tracks where tracks.id = rows.track_id)
    on conflict (track_id) do update
    set state = excluded.state, recording_mbid = excluded.recording_mbid, release_mbid = excluded.release_mbid,
        release_disc = excluded.release_disc, release_position = excluded.release_position, reason = excluded.reason,
        evidence = excluded.evidence, matched_seconds = excluded.matched_seconds,
        matcher_version = excluded.matcher_version, observed_at = excluded.observed_at, updated_at = excluded.observed_at
    where stored.decision_source <> 'manual'
"""

_ASSIGN_SQL = """
    insert into library.local_track_identities (
      track_id, library_id, state, recording_mbid, evidence, decision_source, matched_seconds, matcher_version,
      observed_at)
    values (%(track_id)s, %(library_id)s, 'matched', %(recording)s::uuid, '{owner}', 'manual', %(seconds)s,
            %(version)s, %(now)s)
    on conflict (track_id) do update
    set state = 'matched', recording_mbid = excluded.recording_mbid, release_mbid = null, release_disc = null,
        release_position = null, reason = null, evidence = excluded.evidence, decision_source = 'manual',
        matched_seconds = excluded.matched_seconds, observed_at = excluded.observed_at, updated_at = excluded.observed_at
"""

# The album's songs inside its files (0563), replaced whole: a file that is no longer one of several songs keeps none.
_REPLACE_FILE_SONGS_SQL = """
    with wanted as (
      select * from jsonb_to_recordset(%(rows)s::jsonb) as rows(
        track_id bigint, ordinal integer, library_id bigint, release_mbid uuid, release_disc integer,
        release_position integer, title text, start_seconds numeric, seconds numeric, recording_mbid uuid)
    ), gone as (
      delete from library.local_track_file_songs held
      using library.local_tracks tracks
      where tracks.id = held.track_id and tracks.album_id = %(album_id)s
        and not exists (select 1 from wanted where wanted.track_id = held.track_id and wanted.ordinal = held.ordinal)
    )
    insert into library.local_track_file_songs as held (
      track_id, ordinal, library_id, release_mbid, release_disc, release_position, title, start_seconds, seconds,
      recording_mbid, observed_at)
    select track_id, ordinal, library_id, release_mbid, release_disc, release_position, title, start_seconds, seconds,
           recording_mbid, %(now)s
    from wanted
    on conflict (track_id, ordinal) do update
    set release_mbid = excluded.release_mbid, release_disc = excluded.release_disc,
        release_position = excluded.release_position, title = excluded.title, start_seconds = excluded.start_seconds,
        seconds = excluded.seconds, recording_mbid = excluded.recording_mbid, observed_at = excluded.observed_at
    where (held.release_mbid, held.release_disc, held.release_position, held.title, held.start_seconds, held.seconds,
           held.recording_mbid)
          is distinct from (excluded.release_mbid, excluded.release_disc, excluded.release_position, excluded.title,
                            excluded.start_seconds, excluded.seconds, excluded.recording_mbid)
"""

# ``library.local_recordings`` (0563): a track that is a recording, or a song inside a file. It is asked per recording
# or track, by key (offset 0): joined as a whole, the planner reads the identity of every track in the library.
_ALBUM_SONGS_SQL = """
    select distinct recordings.artist_mbid::text as artist_mbid, recordings.title_key
    from library.local_tracks tracks
    cross join lateral (select recording_mbid from library.local_recordings
                        where track_id = tracks.id offset 0) identity
    join integration.musicbrainz_recordings recordings on recordings.mbid = identity.recording_mbid
    where tracks.album_id = %(album_id)s
"""

_WORK_SONGS_SQL = """
    select distinct recordings.artist_mbid::text as artist_mbid, recordings.title_key
    from integration.musicbrainz_recording_works links
    join integration.musicbrainz_recordings recordings on recordings.mbid = links.recording_mbid
    where links.work_mbid = %(mbid)s::uuid
"""

_ALBUM_WORKS_SQL = """
    select tracks.id as track_id, array_agg(links.work_mbid::text order by links.work_mbid::text) as work_mbids,
           count(*) as work_count, min(works.english_title) as english_title
    from library.local_tracks tracks
    join library.local_track_identities identity on identity.track_id = tracks.id
    join integration.musicbrainz_recording_works links on links.recording_mbid = identity.recording_mbid
    join integration.musicbrainz_works works on works.mbid = links.work_mbid
    where tracks.album_id = %(album_id)s
    group by tracks.id
"""

_LARGER_WORKS_SQL = """
    with recursive larger as (
      select relations.work_mbid, relations.related_mbid as parent_mbid, 1 as depth
      from integration.musicbrainz_work_relations relations
      where relations.work_mbid = any(%(works)s::uuid[]) and relations.relation = 'part_of'
      union
      select relations.work_mbid, relations.related_mbid, larger.depth + 1
      from larger
      join integration.musicbrainz_work_relations relations
        on relations.work_mbid = larger.parent_mbid and relations.relation = 'part_of'
      where larger.depth < %(depth)s
    )
    select distinct larger.work_mbid::text as work_mbid, larger.parent_mbid::text as parent_mbid,
           coalesce(works.title, '') as title
    from larger
    -- By key (offset 0): the planner cannot see how few works the recursion finds and would read every work.
    cross join lateral (select title from integration.musicbrainz_works
                        where mbid = larger.parent_mbid offset 0) works
    order by 1, 2
"""

# A letter outside English: any character beyond ASCII that is not punctuation, a symbol or a space.
# The characters themselves, not escapes for the database to read.
_FOREIGN_LETTER = "[^\u0001-\u007f\u00a0-\u00bf\u00d7\u00f7\u2000-\u2bff\u3000-\u303f\ufe00-\ufe0f]"
# Migration 0566: the album's title and those of its tracks that MusicBrainz names no English title for wait for a
# machine translation (``title_translations``). A title known already stays as it is.
_WANT_TRANSLATIONS_SQL = """
    select wanted.title, release.language as release_language
    from library.local_albums albums
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key and decision.state = 'release'
    left join integration.musicbrainz_release_transliterations release on release.release_mbid = decision.release_mbid
    cross join lateral (
      select btrim(coalesce(albums.corrected_title, albums.title)) as title
      union
      select btrim(coalesce(tracks.corrected_title, tracks.title))
      from library.local_tracks tracks
      left join library.local_track_identities identity on identity.track_id = tracks.id
      where tracks.album_id = albums.id and identity.translated_title is null) wanted
    where albums.id = %(album_id)s and char_length(wanted.title) between 1 and 300 and wanted.title ~ %(foreign)s
"""
# With the languages each can be in (migration 0571): a language a release settled is changed only by another one's.
_KEEP_TITLES_SQL = """
    insert into library.title_translations as kept (library_id, title_key, title, languages, language_settled)
    select albums.library_id, md5(wanted.title), wanted.title, wanted.languages, wanted.settled
    from library.local_albums albums, jsonb_to_recordset(%(titles)s::jsonb) as wanted(title text, languages text[], settled boolean)
    where albums.id = %(album_id)s
    on conflict (library_id, title_key) do update
    set languages = excluded.languages, language_settled = excluded.language_settled
    where (kept.languages, kept.language_settled) is distinct from (excluded.languages, excluded.language_settled)
      and (excluded.language_settled or not kept.language_settled)
"""
_UNTOLD_TITLES_SQL = """
    select library_id, title_key, title from library.title_translations where languages is null
    order by library_id, title_key limit %(limit)s for update skip locked
"""
_TELL_LANGUAGES_SQL = """
    update library.title_translations titles set languages = told.languages
    from jsonb_to_recordset(%(titles)s::jsonb) as told(library_id bigint, title_key text, languages text[])
    where titles.library_id = told.library_id and titles.title_key = told.title_key and titles.languages is null
"""

_DESCRIBE_SQL = """
    update library.local_track_identities identity
    set work_section = rows.work_section, translated_title = rows.translated_title
    from jsonb_to_recordset(%(rows)s::jsonb) as rows(track_id bigint, work_section text, translated_title text)
    where identity.track_id = rows.track_id
      -- How many tracks there are, which the planner cannot see in the JSON.
      and identity.track_id = any(%(track_ids)s::bigint[])
      and (identity.work_section, identity.translated_title) is distinct from (rows.work_section, rows.translated_title)
"""

# Local recordings of the asked songs, and what the same artist's recordings of the same title are linked to.
_INFER_SQL = """
    with songs as (
      select artist_mbid, title_key from unnest(%(artists)s::uuid[], %(titles)s::text[]) as asked(artist_mbid, title_key)
    ), local_recordings as (
      select recordings.mbid, recordings.artist_mbid, recordings.title_key, recordings.length_ms,
             recordings.works_checked_at is not null and coalesce((
               select false from integration.musicbrainz_recording_works links
               where links.recording_mbid = recordings.mbid limit 1), true) as unlinked
      from songs
      join integration.musicbrainz_recordings recordings
        on recordings.artist_mbid = songs.artist_mbid and recordings.title_key = songs.title_key
      where exists (select 1 from library.local_recordings identity
                    where identity.recording_mbid = recordings.mbid and identity.library_id = %(library_id)s
                    offset 0)
    ), evidence as (
      select local_recordings.mbid, min(links.work_mbid::text)::uuid as work_mbid,
             count(distinct linked.mbid) as evidence_count,
             (array_agg(linked.mbid order by abs(linked.length_ms - local_recordings.length_ms) nulls last,
                        linked.mbid))[1] as evidence_mbid,
             coalesce(bool_or(abs(linked.length_ms - local_recordings.length_ms) <= 3000), false) as length_agrees
      from local_recordings
      join integration.musicbrainz_recordings linked
        on linked.artist_mbid = local_recordings.artist_mbid and linked.title_key = local_recordings.title_key
      join integration.musicbrainz_recording_works links
        on links.recording_mbid = linked.mbid and not links.attributes && array['partial', 'medley']
      where local_recordings.unlinked
      group by local_recordings.mbid
      having count(distinct links.work_mbid) = 1
    ), gone as (
      delete from library.inferred_recording_works inferred
      using local_recordings
      where inferred.library_id = %(library_id)s and inferred.recording_mbid = local_recordings.mbid
        and not exists (select 1 from evidence where evidence.mbid = local_recordings.mbid)
    )
    insert into library.inferred_recording_works (
      library_id, recording_mbid, work_mbid, basis, evidence_recording_mbid, evidence_count, inferred_at)
    select %(library_id)s, mbid, work_mbid,
           array['same_artist', 'same_title'] || case when length_agrees then array['length_agrees'] else '{}' end,
           evidence_mbid, evidence_count, %(now)s
    from evidence
    on conflict (library_id, recording_mbid) do update
    set work_mbid = excluded.work_mbid, basis = excluded.basis,
        evidence_recording_mbid = excluded.evidence_recording_mbid, evidence_count = excluded.evidence_count
"""

# The albums those songs are on, and the album just worked out: one with an inferred work link is flagged, any other
# loses the flag. One statement, so the albums are read once; no album is in both parts.
_FLAG_ALBUMS_SQL = """
    with albums as (
      select distinct local_albums.id, local_albums.library_id, local_albums.album_key
      from (
        select tracks.album_id
        from unnest(%(artists)s::uuid[], %(titles)s::text[]) as songs(artist_mbid, title_key)
        join integration.musicbrainz_recordings recordings
          on recordings.artist_mbid = songs.artist_mbid and recordings.title_key = songs.title_key
        cross join lateral (select track_id from library.local_recordings
                            where recording_mbid = recordings.mbid and library_id = %(library_id)s offset 0) identity
        join library.local_tracks tracks on tracks.id = identity.track_id
        union
        select %(album_id)s::bigint
      ) touched
      join library.local_albums on local_albums.id = touched.album_id
    ), inferred_albums as (
      select albums.id from albums
      where exists (
        select 1 from library.local_tracks tracks
        cross join lateral (select library_id, recording_mbid from library.local_recordings
                            where track_id = tracks.id offset 0) identity
        join library.inferred_recording_works inferred
          on inferred.library_id = identity.library_id and inferred.recording_mbid = identity.recording_mbid
        where tracks.album_id = albums.id
        offset 0)
    ), unflagged as (
      delete from library.musicbrainz_contribution_flags flags
      using albums
      where flags.library_id = albums.library_id and flags.album_key = albums.album_key
        and flags.target_kind = 'album' and flags.source = 'automatic' and flags.reason = %(reason)s
        and not exists (select 1 from inferred_albums where inferred_albums.id = albums.id)
    )
    insert into library.musicbrainz_contribution_flags (
      library_id, target_kind, album_key, source, reason, created_at, updated_at)
    select albums.library_id, 'album', albums.album_key, 'automatic', %(reason)s, %(now)s, %(now)s
    from albums join inferred_albums on inferred_albums.id = albums.id
    on conflict (library_id, album_key, source, reason) where target_kind = 'album' do nothing
"""

# Two statements, so that the one a song page waits for reads only the works it asked for.
_CLAIM_WORK_SQLS = {asked_only: """
    update integration.musicbrainz_works works
    set next_attempt_at = %(now)s + %(hold)s
    where works.mbid = (
      select mbid from integration.musicbrainz_works
      where details_requested_at is not null and (next_attempt_at is null or next_attempt_at <= %(now)s)
        {asked}
      order by details_priority desc, details_requested_at, mbid
      limit 1
      for update skip locked)
    returning works.mbid::text as mbid
""".replace("{asked}", "and details_priority > 0" if asked_only else "") for asked_only in (True, False)}

_WORK_READ_SQL = """
    update integration.musicbrainz_works
    set english_title = %(english_title)s, performance_count = %(performances)s, details_checked_at = %(now)s,
        details_requested_at = null, details_priority = 0, next_attempt_at = null, failure_count = 0
    where mbid = %(mbid)s::uuid
"""

_MOVE_WORK_LINKS_SQL = """
    insert into integration.musicbrainz_recording_works (recording_mbid, work_mbid, attributes, begin_date, end_date)
    select recording_mbid, %(new)s::uuid, attributes, begin_date, end_date
    from integration.musicbrainz_recording_works where work_mbid = %(old)s::uuid
    on conflict (recording_mbid, work_mbid) do nothing
"""

# The albums holding the work or a part of it.
_MARK_WORK_ALBUMS_SQL = f"""
    with recursive parts as (
      select %(mbid)s::uuid as mbid, 0 as depth
      union
      select relations.work_mbid, parts.depth + 1
      from parts join integration.musicbrainz_work_relations relations
        on relations.related_mbid = parts.mbid and relations.relation = 'part_of'
      where parts.depth < {_LARGEST_DEPTH}
    )
    insert into library.track_identity_marks (album_id)
    select distinct tracks.album_id
    from parts
    join integration.musicbrainz_recording_works links on links.work_mbid = parts.mbid
    join library.local_track_identities identity on identity.recording_mbid = links.recording_mbid
    join library.local_tracks tracks on tracks.id = identity.track_id
    where tracks.album_id is not null
    limit %(limit)s
"""

_CLAIM_RELEASES_SQL = """
    update integration.musicbrainz_recordings recordings
    set next_attempt_at = %(now)s + %(hold)s
    where recordings.mbid = (
      select mbid from integration.musicbrainz_recordings
      where releases_requested_at is not null and (next_attempt_at is null or next_attempt_at <= %(now)s)
      order by releases_requested_at, mbid
      limit 1
      for update skip locked)
    returning recordings.mbid::text as mbid
"""

_STORE_RELEASES_SQL = """
    insert into integration.musicbrainz_recording_releases (
      recording_mbid, release_mbid, release_group_mbid, title, artist_credit, release_date, country, primary_type,
      secondary_types)
    select %(mbid)s::uuid, release_mbid, release_group_mbid, title, artist_credit, release_date, country, primary_type,
           secondary_types
    from jsonb_to_recordset(%(rows)s::jsonb) as rows(
      release_mbid uuid, release_group_mbid uuid, title text, artist_credit text, release_date text, country text,
      primary_type text, secondary_types text[])
    on conflict (recording_mbid, release_mbid) do nothing
"""
