"""PostgreSQL authority for every album's best Discogs edition (Delivery 4, 0530).

Every statement names one artist or one album: nothing here reads the whole library. The rows are read by
the album and artist information surfaces and by the artist's Discogs identity; nothing proposes a tag from
them."""
from __future__ import annotations

import json
from collections.abc import Callable, Collection, Iterator, Mapping
from datetime import datetime
from hashlib import md5
from types import SimpleNamespace
from typing import Any

from music_app.services.album_one_copy_postgres import read_one_copy
from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql
from music_app.services.discogs_correction_source import discogs_remote
from music_app.services.discogs_edition_scoring import SCORER_VERSION
from music_app.services.musicbrainz_discogs_fallback_postgres import upsert_discogs_release
from music_app.services.musicbrainz_enrichment_postgres import (
    _active_library_cte,
    _aware_utc,
    _bounded_text,
    _positive_id,
    _row_mapping,
    _transaction,
)
from music_app.services.musicbrainz_one_file import WHOLE_RELEASE_SIGNAL, release_tracks
from music_app.services.musicbrainz_release_identity_postgres import (
    EnrichmentJobQueue,
    _job_albums_sql,
)

JOB_KIND = "discogs_album_editions"
# Discogs gains editions over time: an answer this old is made again when the artist's albums are next decided.
_ASK_AGAIN_AFTER = "180 days"

# The matcher's signals on an album that is its whole release in one file, or in a few files of several songs each.
_RELEASE_IN_FILES = (WHOLE_RELEASE_SIGNAL, "release_in_several_files")
_IN_FILES_SQL = "array[" + ", ".join(f"'{signal}'" for signal in _RELEASE_IN_FILES) + "]"
# The albums whose songs are read by one statement.
_ALBUMS_READ = 50

# The scope's albums, each with its stored answer and what its songs are compared with. What a correction shows counts
# from that moment, before it is approved or written (``_with_copy``). ``known`` is what its MusicBrainz release says of
# its edition; ``year``, the one in the files' tags, is no evidence and only orders what is read.
# ``known_release_ids``: the certain releases other jobs found. ``release_media`` and ``matched_tracks``: the songs of the release an album's one file or few files
# hold, MusicBrainz's or, where it has none, Discogs'. ``year_master_id``: the master of its certain Discogs release,
# whose year is not read yet, where MusicBrainz has nothing for the album: it makes the album due for that year alone
# (``year_only``). ``asks``: due whatever its songs are.
_ALBUMS = f"""
    select albums.library_id, albums.id, albums.title, albums.release_year as year, named.local_name,
           albums.corrected_title, albums.corrected_album_artist, remote.canonical_name,
           decision.release_mbid::text as release_mbid, decision.signals as release_signals,
           case when decision.signals && {_IN_FILES_SQL} then released.media end as release_media,
           in_files.tracks as matched_tracks,
           case when released.mbid is not null then jsonb_build_object(
             'barcode', released.barcode, 'country', released.country, 'year', left(released.release_date, 4),
             'formats', (select coalesce(jsonb_agg(medium ->> 'format'), '[]'::jsonb)
                         from jsonb_array_elements(released.media) media(medium)
                         where medium ->> 'format' is not null)) end as known,
           array_remove(array[kept.discogs_release_id, lookup.discogs_release_id], null) as known_release_ids,
           coalesce(discogs.discogs_artist_id, remote.discogs_artist_id) as discogs_artist_id,
           stored.searched_signature, stored.scorer_version, stored.search_left, stored.bonus,
           stored.discogs_lacks is not null and not stored.search_outdated as labelled,
           coalesce(stored.state = 'matched', false) as matched,
           untold.master_id as year_master_id,
           stored.album_key is null or stored.scorer_version < %(scorer_version)s
             or stored.search_left is not null or stored.observed_at < %(observed_at)s - interval '{_ASK_AGAIN_AFTER}' as asks
    from scope
    join library.local_albums albums on albums.library_id = scope.library_id and {_job_albums_sql("scope")}
    left join library.local_artists artists
      on artists.library_id = albums.library_id and artists.id = albums.artist_id
    cross join lateral (select coalesce(artists.name, albums.metadata->>'album_artist') as local_name) named
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
     and decision.state = 'release'
    left join integration.musicbrainz_releases released on released.mbid = decision.release_mbid
    left join library.local_artist_musicbrainz_matches matches
      on matches.library_id = artists.library_id and matches.local_artist_id = artists.id and matches.state = 'matched'
    left join integration.musicbrainz_artists remote on remote.mbid = matches.artist_mbid
    left join library.local_artist_discogs_identities discogs
      on discogs.library_id = artists.library_id and discogs.local_artist_id = artists.id and discogs.state = 'found'
    left join library.local_album_discogs_releases kept
      on kept.library_id = albums.library_id and kept.album_key = albums.album_key
    left join library.local_album_discogs_lookups lookup
      on lookup.library_id = albums.library_id and lookup.album_key = albums.album_key and lookup.state = 'found'
    left join integration.discogs_releases in_files
      on decision.release_mbid is null
     and in_files.id = case when kept.signals && {_IN_FILES_SQL} then kept.discogs_release_id
                            when lookup.signals && {_IN_FILES_SQL} then lookup.discogs_release_id end
    left join library.local_album_discogs_editions stored
      on stored.library_id = albums.library_id and stored.album_key = albums.album_key
    left join lateral (
      select certain.master_id from integration.discogs_releases certain
      where certain.id = {discogs_release_id_sql("albums")} and certain.master_id is not null
        and not exists (select 1 from integration.discogs_master_years masters where masters.id = certain.master_id)
        and not exists (select 1 from library.local_album_musicbrainz_releases decided
                        where decided.library_id = albums.library_id and decided.album_key = albums.album_key
                          and decided.state in ('release', 'release_group'))) untold on true
    where named.local_name is not null
    order by albums.id
"""

# ``corrected``: the given albums, each read once, and none where nothing can follow: only an album with a stored answer,
# or any while a job of this kind is active.
# ``told``: a job already active for one of the albums. One that runs may have read the values from before the change, so
# it is followed by another (``corrected_meanwhile``). Its row stays locked until the change is saved, so it neither
# starts nor ends in between.
# Then one job for each artist of the albums (an album without one has its own) that has a stored answer: an album never
# compared is asked for when its artist's releases are decided. The insert waits for ``told`` by counting it, and does
# not see its changes; the unique indexes of active jobs, which it asks, hold every row as it is now. So a job that
# ended while ``told`` waited for its row gets its successor, and an active one no second beside it.
_CORRECTED_MEANWHILE = "album_corrected_meanwhile"
_FOLLOW_CORRECTIONS = _active_library_cte() + f"""
    , asked as materialized (
      select active_library.library_id, keys.album_key,
             exists (select 1 from library.local_album_discogs_editions stored
                     where stored.library_id = active_library.library_id and stored.album_key = keys.album_key) as answered,
             exists (select 1 from ops.metadata_enrichment_jobs active
                     where active.library_id = active_library.library_id and active.job_kind = %(job_kind)s
                       and active.state in ('queued', 'leased', 'retry_wait')) as job_active
      from active_library
      cross join unnest(%(album_keys)s::text[]) as keys(album_key)
    ), followed as materialized (
      select library_id, album_key, answered from asked where answered or job_active
    ), corrected as materialized (
      select albums.*, followed.library_id, followed.answered
      from followed
      cross join lateral (
        select id, artist_id from library.local_albums
        where library_id = followed.library_id and album_key = followed.album_key offset 0
      ) albums
    ), told as (
      update ops.metadata_enrichment_jobs jobs
      set reason = case when jobs.state = 'leased' then '{_CORRECTED_MEANWHILE}' else jobs.reason end
      from corrected albums
      where jobs.library_id = albums.library_id and jobs.job_kind = %(job_kind)s
        and jobs.state in ('queued', 'leased', 'retry_wait')
        and (jobs.local_artist_id = albums.artist_id or jobs.local_album_id = albums.id)
      returning jobs.id
    )
    insert into ops.metadata_enrichment_jobs (
      library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
      created_at, updated_at)
    select distinct albums.library_id, albums.artist_id, case when albums.artist_id is null then albums.id end,
           case when albums.artist_id is null then 'album' else 'artist' end, %(job_kind)s, 'album_corrected',
           'queued', now(), now(), now()
    from corrected albums
    where albums.answered and (select count(*) from told) >= 0
    on conflict do nothing;
"""

_LEASED_JOB = """
    select jobs.library_id, jobs.local_artist_id, jobs.local_album_id
    from ops.metadata_enrichment_jobs jobs
    join active_library on active_library.library_id = jobs.library_id
    where jobs.id = %(job_id)s and jobs.job_kind = %(job_kind)s and jobs.state = 'leased'
      and jobs.lease_owner = %(worker_id)s
"""


def follow_corrected_values(connection: Any, album_keys: Collection[str]) -> None:
    """Albums whose corrected values changed (shown, written or undone) are looked at again, in the caller's
    transaction. The job compares those whose values now differ from the ones their answer is for."""
    if album_keys:
        connection.execute(_FOLLOW_CORRECTIONS, {"album_keys": list(album_keys), "job_kind": JOB_KIND})


class DiscogsAlbumEditionsPostgresRepository(EnrichmentJobQueue):
    job_kind = JOB_KIND

    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        super().__init__(config, connect=connect)
        self._config = dict(config)

    def enqueue(self, *, reason: str, observed_at: datetime, local_artist_id: int | None = None,
                local_album_id: int | None = None) -> int:
        """Queue one artist, or one album without a local artist, when it has a due album. A target whose
        checks used up their retries rests a week. An answer for tags since edited, or by an older search, is
        marked outdated either way: it no longer says what Discogs lacks (0537)."""
        if (local_artist_id is None) == (local_album_id is None):
            raise ValueError("an artist or an album")
        observed = _aware_utc(observed_at)
        params = {"local_artist_id": None if local_artist_id is None else _positive_id(local_artist_id),
                  "local_album_id": None if local_album_id is None else _positive_id(local_album_id),
                  "job_kind": JOB_KIND, "reason": _bounded_text(reason, 128, required=True),
                  "observed_at": observed, "scorer_version": SCORER_VERSION}
        scope = _active_library_cte() + """
            , scope as (
              select library_id, %(local_artist_id)s::bigint as local_artist_id,
                     %(local_album_id)s::bigint as local_album_id
              from active_library
            )"""
        with self._connect(self._database_url) as connection, _transaction(connection):
            albums = [_row_mapping(row) for row in connection.execute(scope + _ALBUMS, params).fetchall()]
            # The labelled ones are all read, then the others until one is due.
            albums.sort(key=lambda album: (not album["labelled"], not album["asks"]))
            due, outdated = False, []
            for album in self._with_songs(connection, albums, observed_at=observed):
                if due and not album["labelled"]:
                    break
                due = due or album["due"]
                if album["labelled"] and album["edited"]:
                    outdated.append(album["id"])
            self._mark_outdated(connection, outdated)
            if not due:
                return 0
            inserted = connection.execute(scope + """
              insert into ops.metadata_enrichment_jobs (
                library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
                created_at, updated_at)
              select scope.library_id, scope.local_artist_id, scope.local_album_id,
                     case when scope.local_album_id is null then 'artist' else 'album' end, %(job_kind)s,
                     %(reason)s, 'queued', %(observed_at)s, %(observed_at)s, %(observed_at)s
              from scope
              where not exists (
                select 1 from ops.metadata_enrichment_jobs recent
                where recent.library_id = scope.library_id
                  and (recent.local_artist_id = scope.local_artist_id or recent.local_album_id = scope.local_album_id)
                  and recent.job_kind = %(job_kind)s and recent.state = 'exhausted'
                  and recent.updated_at > %(observed_at)s - interval '7 days')
              on conflict do nothing
              returning 1;
            """, params).fetchall()
        return len(inserted)

    def load_albums(self, *, job_id: int, worker_id: str, limit: int, observed_at: datetime,
                    waiting_since: datetime | None = None) -> tuple[list[dict[str, object]], bool]:
        """The leased job's next due albums, each with the songs of one copy of it, and whether another waits until
        its copies are told apart. ``resume``: where the comparison of these same tags goes on. ``keeps_answer``: these
        same tags have a match or a label, which stands until the comparison made again ends."""
        observed = _aware_utc(observed_at)
        params = {**self._job_params(job_id, worker_id), "observed_at": observed, "scorer_version": SCORER_VERSION}
        found, waits, outdated = [], False, []
        with self._connect(self._database_url) as connection, _transaction(connection):
            albums = [_row_mapping(row) for row in connection.execute(
                _active_library_cte() + f", scope as ({_LEASED_JOB})" + _ALBUMS, params).fetchall()]
            # Albums never compared come first, those a step left unfinished last.
            albums.sort(key=lambda album: (album["search_left"] is not None, not album["asks"]))
            for album in self._with_songs(connection, albums, observed_at=observed, waiting_since=waiting_since):
                waits = waits or album["waits"]
                if album["waits"] or not album["due"]:
                    continue
                if album["labelled"] and album["edited"]:
                    outdated.append(album["id"])
                found.append({**album, "resume": album["search_left"] if album["current"] else None,
                              "keeps_answer": (album["labelled"] or album["matched"]) and album["current"]})
                if len(found) >= max(1, int(limit)):
                    break
            self._mark_outdated(connection, outdated)
        return found, waits

    def _with_songs(self, connection, albums: list[dict[str, object]], *, observed_at: datetime,
                    waiting_since: datetime | None = None) -> Iterator[dict[str, object]]:
        """Each album with a song, with one copy's ``tracks``, the ``names`` its label may stand in and the
        ``signature`` of all that is compared, so an edit or a new decision asks again. ``current``: its stored answer
        is of these tags. While the app has yet to tell its copies apart it ``waits``, and may be ``due``."""
        # Their labels read the enrichment services.
        from music_app.services.problematic_index import parked_backfill

        refresh_failed = parked_backfill(SimpleNamespace(_database_url=self._database_url)) is not None
        for start in range(0, len(albums), _ALBUMS_READ):
            part = albums[start:start + _ALBUMS_READ]
            ids = [int(album["id"]) for album in part]
            copies = read_one_copy(connection, int(part[0]["library_id"]), ids, now=observed_at,
                                   waiting_since=dict.fromkeys(ids, waiting_since) if waiting_since else {},
                                   refresh_failed=refresh_failed)
            for album in part:
                one = copies.get(int(album["id"])) or {"waits": False, "tracks": []}
                if one["waits"]:
                    yield {**album, "waits": True, "current": True, "edited": False, "due": True}
                elif one["tracks"]:
                    yield _with_copy(album, one["tracks"])

    @staticmethod
    def _mark_outdated(connection, album_ids: list[object]) -> None:
        if album_ids:
            connection.execute("""
                update library.local_album_discogs_editions stored set search_outdated = true
                from library.local_albums albums
                where albums.id = any(%s::bigint[]) and stored.library_id = albums.library_id
                  and stored.album_key = albums.album_key and stored.discogs_lacks is not null""", (album_ids,))

    def wait_for_copies(self, *, job_id: int, worker_id: str, observed_at: datetime, retry_at: datetime) -> None:
        """The job goes on later, once the pass asked for here has told its albums' copies apart. Nothing failed: its
        retries stay."""
        self._one("""
            update ops.metadata_enrichment_jobs
            set state = 'queued', lease_owner = null, lease_expires_at = null, attempt_count = 0,
                next_attempt_at = %(retry_at)s, updated_at = %(observed_at)s,
                copies_waiting_since = coalesce(copies_waiting_since, %(observed_at)s)
            where id = %(job_id)s and job_kind = %(job_kind)s and state = 'leased' and lease_owner = %(worker_id)s
            returning id;
        """, {**self._job_params(job_id, worker_id), "observed_at": _aware_utc(observed_at),
              "retry_at": _aware_utc(retry_at)})
        from music_app.services import problematic_index
        from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

        problematic_index.queue_maintenance(PostgresLibraryBrowseRepository(self._config))

    def record(self, *, job_id: int, worker_id: str, album: dict[str, object], answer: dict[str, object],
               observed_at: datetime) -> None:
        """One album's answer, with the release it names stored whole (credits, labels, headings, formats). An
        album that ``keeps_answer`` keeps its stored answer until the new comparison ends."""
        observed = _aware_utc(observed_at)
        if answer["left"] and album.get("keeps_answer"):
            self._one(_active_library_cte() + f"""
                , scope as ({_LEASED_JOB})
                update library.local_album_discogs_editions stored set search_left = %(search_left)s::jsonb
                from scope
                join library.local_albums albums on albums.library_id = scope.library_id and {_job_albums_sql("scope")}
                where albums.id = %(album_id)s and stored.library_id = albums.library_id
                  and stored.album_key = albums.album_key
                returning true as kept;
            """, {**self._job_params(job_id, worker_id), "album_id": _positive_id(album["id"]),
                  "search_left": json.dumps(answer["left"])})
            return
        edition = answer.get("edition")
        release = edition["release"] if edition else None
        unclear = [{"key": "unclear", "agrees": None, "text": answer["unclear"]}] if answer.get("unclear") else []
        searched, left = answer.get("searched"), answer.get("left")
        params = {**self._job_params(job_id, worker_id), "album_id": _positive_id(album["id"]),
                  "signature": _bounded_text(album["signature"], 64, required=True), "observed_at": observed,
                  "scorer_version": SCORER_VERSION, "state": answer["state"],
                  "discogs_release_id": int(release["id"]) if release else None,
                  "score": edition["score"] if edition else None, "fit": edition["fit"] if edition else None,
                  "reasons": json.dumps(edition["reasons"] if edition else unclear),
                  "disc_position": edition["disc_position"] if edition else None,
                  "others": json.dumps(answer.get("others") or []),
                  "searched": json.dumps(searched) if searched else None,
                  "search_left": json.dumps(left) if left else None, "discogs_lacks": answer.get("lacks"),
                  "bonus": json.dumps(edition["bonus"]) if edition and edition.get("bonus") else None}
        sql = _active_library_cte() + f"""
            , scope as ({_LEASED_JOB})
            insert into library.local_album_discogs_editions (
              library_id, album_key, state, discogs_release_id, score, fit, reasons, disc_position, others,
              searched_signature, scorer_version, observed_at, searched, search_left, discogs_lacks, bonus)
            select albums.library_id, albums.album_key, %(state)s, %(discogs_release_id)s, %(score)s, %(fit)s,
                   %(reasons)s::jsonb, %(disc_position)s, %(others)s::jsonb, %(signature)s, %(scorer_version)s,
                   %(observed_at)s, %(searched)s::jsonb, %(search_left)s::jsonb, %(discogs_lacks)s, %(bonus)s::jsonb
            from scope
            join library.local_albums albums
              on albums.library_id = scope.library_id and {_job_albums_sql("scope")} and albums.id = %(album_id)s
            on conflict (library_id, album_key) do update
            set state = excluded.state, discogs_release_id = excluded.discogs_release_id, score = excluded.score,
                fit = excluded.fit, reasons = excluded.reasons, disc_position = excluded.disc_position,
                others = excluded.others, searched_signature = excluded.searched_signature,
                scorer_version = excluded.scorer_version, observed_at = excluded.observed_at,
                searched = excluded.searched, search_left = excluded.search_left,
                discogs_lacks = excluded.discogs_lacks, search_outdated = false, bonus = excluded.bonus;
        """
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                if release:
                    upsert_discogs_release(connection, {
                        **release, "discogs_release_id": release["id"], "discogs_master_id": release.get("master_id"),
                        "discogs_title": release["title"], "discogs_year": release.get("year")}, observed)
                connection.execute(sql, params)

    def record_master(self, master_id: int, original_year: int | None, *, observed_at: datetime) -> None:
        """A master's year, which 0546 compares the tags of its albums with; None: Discogs names none."""
        self._one("""
            insert into integration.discogs_master_years (id, original_year, read_at)
            values (%(id)s, %(original_year)s, %(read_at)s)
            on conflict (id) do update set original_year = excluded.original_year, read_at = excluded.read_at
            returning id;
        """, {"id": _positive_id(master_id), "original_year": original_year, "read_at": _aware_utc(observed_at)})

    def corrected_meanwhile(self, job_id: int) -> bool:
        """Whether a correction of its albums was shown, written or undone while this job, now ended, ran."""
        return self._one("select reason from ops.metadata_enrichment_jobs where id = %(job_id)s", {
            "job_id": _positive_id(job_id)}).get("reason") == _CORRECTED_MEANWHILE

    def _job_params(self, job_id: int, worker_id: str) -> dict[str, object]:
        return {"job_id": _positive_id(job_id), "job_kind": JOB_KIND,
                "worker_id": _bounded_text(worker_id, 128, required=True)}


def _with_copy(album: dict[str, object], songs: list[dict[str, object]]) -> dict[str, object]:
    """The album as it is searched for and compared: each corrected value, else the tag. Where MusicBrainz has no
    release for it, an album with a certain Discogs release has its corrections from that one, and they prove nothing
    about it: they are only searched with (``search_title``, ``search_artist``), and its own tags are compared."""
    # That module's own imports read this one.
    from music_app.services.musicbrainz_corrections_postgres import MALFORMED_TRACKLIST_SIGNAL

    asked = {"search_title": album["corrected_title"] or album["title"],
             "search_artist": album["corrected_album_artist"] or album["local_name"]}
    own_tags = bool(album["known_release_ids"]) and (
        not album["release_mbid"] or MALFORMED_TRACKLIST_SIGNAL in (album["release_signals"] or ()))
    if not own_tags:
        album = {**album, "title": asked["search_title"], "local_name": asked["search_artist"]}
    tracks = _songs_in_files(album, len(songs))
    for song in () if tracks else songs:
        shown = {} if own_tags else song
        tracks.append({"title": shown.get("corrected_title") or song["title"],
                       "duration_seconds": song["duration_seconds"], "disc_number": song["disc_number"] or 1,
                       "track_number": shown.get("corrected_track_number") or song["track_number"], "id": song["id"]})
    tracks.sort(key=lambda track: (track["disc_number"], track["track_number"] or 0))
    compared = [[track[key] for key in ("title", "duration_seconds", "disc_number", "track_number")]
                for track in tracks]
    signature = md5(json.dumps([album["title"], album["local_name"], album["canonical_name"], album["release_mbid"],
                                *asked.values(), compared]).encode()).hexdigest()
    # A bonus track is stored by its track's id (0539): once a scan gave the file another row, nothing shows it.
    held = {song["id"] for song in songs}
    bonus_kept = all(track.get("id") in {None, *held} for item in album.get("bonus") or [] for track in item["tracks"])
    # An older scorer's answer is compared again, and stands as shown until that replaces it; an edit takes its label back.
    edited = album["searched_signature"] != signature or not bonus_kept
    current = not edited and album["scorer_version"] == SCORER_VERSION
    # The folder the first song is in: people often name it by label or catalogue number.
    folder = str(songs[0].get("folder") or "").rpartition("/")[2]
    compares = album["asks"] or not current
    return {**album, **asked, "tracks": tracks, "signature": signature, "current": current, "edited": edited, "waits": False,
            "names": f"{album['title']} {folder}", "due": compares or bool(album.get("year_master_id")),
            "year_only": bool(album.get("year_master_id")) and not compares}


def _songs_in_files(album: Mapping[str, object], files: int) -> list[dict[str, object]]:
    """The songs of an album whose files each hold several of them, from the release the matcher decided it is whole.
    Empty once the library lists them itself, from a CUE sheet or a split.

    ONE-FILE READER (Delivery 4): the one place this comparison reads the songs inside such files. Delivery 2's
    reader of one-file albums, once it is shared, replaces this body; ``_ALBUMS`` then need not select
    ``release_media`` and ``matched_tracks``."""
    media = album["release_media"] or discogs_remote({"tracks": album["matched_tracks"]})["media"]
    songs = release_tracks(media)
    # Such a file holds two songs or more, so a list longer than that is the songs themselves.
    return [{"title": song["title"], "duration_seconds": song["length_ms"] / 1000 or None,
             "disc_number": song["disc_number"], "track_number": song["track_number"]}
            for song in songs] if 2 * files <= len(songs) else []
