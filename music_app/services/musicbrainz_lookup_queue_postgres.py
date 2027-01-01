"""PostgreSQL authority for the library owner's manual MusicBrainz lookups (Delivery 2, S5).

A lookup names one local artist or one local album and starts at once, in a batch of its own. It runs as a
job in the shared enrichment queue (``ops.metadata_enrichment_jobs``) at manual priority, so started lookups
run one after another before the sync backlog: an artist lookup is the artist's own enrichment job, an album
lookup re-resolves its artist's albums, and one of loose tracks alone then asks about each song. Each batch
is one notification card, and every request keeps its result: the MBID found, or the Problematic Files label
saying why not.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from music_app.services.musicbrainz_enrichment_postgres import (
    _JOB_KIND as ARTIST_JOB_KIND,
    _active_library_cte,
    _aware_utc,
    _connect,
    _positive_id,
    _problem_label_sql,
    _row_mapping,
    _transaction,
)
from music_app.services.musicbrainz_loose_tracks import JOB_KIND as LOOSE_TRACK_JOB_KIND
from music_app.services.musicbrainz_loose_tracks_postgres import ORIGINALS_SQL
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL, JOB_KIND as ALBUM_JOB_KIND

# Above every automatic job (priority 0): the claim order is priority first.
MANUAL_LOOKUP_PRIORITY = 100
TARGET_KINDS = frozenset({"artist", "album"})
# Problematic Files wording for an album without a release (G1 mockup).
RELEASE_NOT_FOUND_LABEL = "Release not found on MusicBrainz"
LOOKUP_INCOMPLETE_LABEL = "MusicBrainz lookup incomplete"
PROVIDER_UNAVAILABLE_LABEL = "MusicBrainz: Provider unavailable"
ARTIST_NOT_FOUND_LABEL = "MBID: Not found"
# An album the matcher never compares, whatever MusicBrainz holds: none of its files is there.
NO_FILES_LABEL = "Not compared: no files found"
_RECENT_BATCHES = 20

_JOB_KIND_SQL = f"case %s when 'artist' then '{ARTIST_JOB_KIND}' else '{ALBUM_JOB_KIND}' end"


class MusicBrainzLookupQueuePostgresRepository:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for MusicBrainz lookups.")
        self._connect = connect or _connect

    def request(self, *, target_kind: str, actor_account_id: int | None, observed_at: datetime,
                local_artist_id: int | None = None, album_key: str | None = None) -> dict[str, object] | None:
        """Start one lookup. An artist is named by its id or by one of its albums; an album by its key.
        Asking again for a running lookup returns it. None: no such artist or album."""
        if target_kind not in TARGET_KINDS:
            raise ValueError("MusicBrainz lookup request is invalid.")
        if (local_artist_id is None) == (album_key is None) or (target_kind == "album" and album_key is None):
            raise ValueError("Name exactly one artist or album.")
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                return _request(connection, {
                    "target_kind": target_kind, "observed_at": _aware_utc(observed_at), "account_id": actor_account_id,
                    "local_artist_id": _positive_id(local_artist_id) if local_artist_id is not None else None,
                    "album_key": str(album_key) if album_key is not None else None})

    def advance(self, *, observed_at: datetime) -> None:
        """One worker step: start what an earlier version left waiting, give a job to each lookup that waited
        for its artist's running one, ask about the songs of an album of loose tracks, then settle finished
        lookups."""
        params = {"now": _aware_utc(observed_at), "priority": MANUAL_LOOKUP_PRIORITY}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                for sql in (_START_LEFT_WAITING_SQL, _GIVE_JOBS_SQL):
                    connection.execute(sql, params)
                if _row_mapping(connection.execute(_ANY_ENDED_SQL).fetchone()).get("ended"):
                    connection.execute(_ASK_SONGS_SQL, params)
                    connection.execute(_SETTLE_SQL, params)
                connection.execute(_FINISH_BATCHES_SQL, params)

    def list_lookups(self) -> dict[str, object]:
        """The recent batches still shown as notification cards."""
        with self._connect(self._database_url) as connection:
            return {"batches": [_row_mapping(row) for row in connection.execute(
                _RECENT_BATCHES_SQL, {"limit": _RECENT_BATCHES}).fetchall()]}

    def get_batch(self, *, batch_id: int) -> dict[str, object] | None:
        params = {"batch_id": _positive_id(batch_id)}
        with self._connect(self._database_url) as connection:
            batch = _row_mapping(connection.execute(_ONE_BATCH_SQL, params).fetchone())
            if not batch:
                return None
            items = [_row_mapping(row) for row in connection.execute(_BATCH_ITEMS_SQL, params).fetchall()]
        return {**batch, "items": items}

    def target_status(self, *, album_key: str) -> dict[str, object] | None:
        """Whether an album and its artist already have an MBID (the album menu's MusicBrainz Info item)."""
        with self._connect(self._database_url) as connection:
            return _row_mapping(connection.execute(_TARGET_SQL, {"album_key": str(album_key)}).fetchone()) or None

    def dismiss_batch(self, *, batch_id: int, observed_at: datetime) -> bool:
        params = {"batch_id": _positive_id(batch_id), "now": _aware_utc(observed_at)}
        with self._connect(self._database_url) as connection:
            return bool(_row_mapping(connection.execute(_DISMISS_SQL, params).fetchone()).get("dismissed"))


def start_album_lookup(connection: Any, *, album_key: str, actor_account_id: int | None,
                       observed_at: datetime) -> None:
    """Start one album's lookup in the caller's transaction, which changed what a lookup reads: one running
    for the album is kept, but looks again when its job had already read the album."""
    _request(connection, {"target_kind": "album", "observed_at": _aware_utc(observed_at),
                          "account_id": actor_account_id, "local_artist_id": None, "album_key": str(album_key)},
             look_again=True)


def start_artist_lookup(connection: Any, *, local_artist_id: int, actor_account_id: int | None,
                        observed_at: datetime) -> None:
    """``start_album_lookup`` for an artist."""
    _request(connection, {"target_kind": "artist", "observed_at": _aware_utc(observed_at),
                          "account_id": actor_account_id, "local_artist_id": _positive_id(local_artist_id),
                          "album_key": None},
             look_again=True)


def _request(connection: Any, params: dict[str, object], *, look_again: bool = False) -> dict[str, object] | None:
    # The same lookup asked for at the same moment: the one that waited for the other's commit
    # sees its row only in a statement of its own.
    row = _row_mapping(connection.execute(_REQUEST_SQL, params).fetchone()) \
        or _row_mapping(connection.execute(_REQUEST_SQL, params).fetchone())
    if not row:
        return None
    start = {"request_id": row["id"], "now": params["observed_at"], "priority": MANUAL_LOOKUP_PRIORITY}
    if row["state"] == "queued":
        row = {**row, **_row_mapping(connection.execute(_START_ONE_SQL, start).fetchone()), "state": "running"}
        connection.execute(_GIVE_ONE_JOB_SQL, start)
    elif look_again:
        connection.execute(_LOOK_AGAIN_SQL, start)
        connection.execute(_GIVE_ONE_JOB_SQL, start)
    return {"request_id": int(row["id"]), "state": str(row["state"]), "batch_id": int(row["batch_id"])}


# The target in the active library; an album names its own artist.
_REQUEST_SQL = _active_library_cte() + """
    , target as (
      select active_library.library_id, artists.id as local_artist_id,
             case when %(target_kind)s = 'album' then named_album.album_key end as album_key
      from active_library
      left join library.local_albums named_album
        on named_album.library_id = active_library.library_id and named_album.album_key = %(album_key)s
      join library.local_artists artists
        on artists.library_id = active_library.library_id
       and artists.id = coalesce(%(local_artist_id)s::bigint, named_album.artist_id)
    ), inserted as (
      insert into ops.musicbrainz_lookup_requests (
        library_id, target_kind, local_artist_id, album_key, mode, state, requested_by_account_id, requested_at)
      select library_id, %(target_kind)s, local_artist_id, album_key, 'search', 'queued', %(account_id)s,
             %(observed_at)s
      from target
      on conflict (library_id, target_kind, local_artist_id, (coalesce(album_key, '')))
        where state in ('queued', 'running')
      do nothing
      returning id, state, batch_id
    )
    select id, state, batch_id from inserted
    union all
    select requests.id, requests.state, requests.batch_id
    from target
    join ops.musicbrainz_lookup_requests requests
      on requests.library_id = target.library_id and requests.target_kind = %(target_kind)s
     and requests.local_artist_id = target.local_artist_id
     and coalesce(requests.album_key, '') = coalesce(target.album_key, '')
     and requests.state in ('queued', 'running')
    where not exists (select 1 from inserted)
    limit 1;
"""

# Which requests are taken: how the statement opens, and their predicate. It is one or the other, never a nullable
# bind: its generic plan would read every open request to start one. One request is named by the id that the same
# transaction just read in the active library, so that library is not read again.
_ONE = ("with picked as (", "where requests.id = %(request_id)s")
_ALL = (_active_library_cte() + ", picked as (",
        "join active_library on active_library.library_id = requests.library_id where true")


def _start_sql(which: tuple[str, str]) -> str:
    """Puts requests in one batch (one notification card)."""
    opening, chosen = which
    return opening + """
      select requests.id, requests.library_id from ops.musicbrainz_lookup_requests requests
      """ + chosen + """ and requests.state = 'queued'
      for update of requests skip locked
    ), batch as (
      insert into ops.musicbrainz_lookup_batches (library_id, started_at)
      select distinct library_id, %(now)s from picked
      returning id, library_id
    ), started as (
      update ops.musicbrainz_lookup_requests requests
      set state = 'running', batch_id = batch.id, started_at = %(now)s
      from picked
      join batch on batch.library_id = picked.library_id
      where requests.id = picked.id
      returning requests.batch_id
    )
    select min(batch_id) as batch_id from started;
"""


def _give_jobs_sql(which: tuple[str, str]) -> str:
    """Each distinct artist job of the started requests without one is queued at manual priority, or an active
    one is raised to it and, if still waiting, moved forward. A job already retrying keeps its backoff. A job
    already running read the artist and its albums before the request: the request waits for it to end and
    then gets a job of its own."""
    opening, chosen = which
    return opening + """
      select requests.id, requests.library_id, requests.local_artist_id,
             """ + _JOB_KIND_SQL % "requests.target_kind" + """ as job_kind
      from ops.musicbrainz_lookup_requests requests
      """ + chosen + """ and requests.state = 'running' and requests.job_id is null
      for update of requests skip locked
    ), jobs as (
      insert into ops.metadata_enrichment_jobs (
        library_id, local_artist_id, target_kind, job_kind, reason, state, priority, next_attempt_at,
        created_at, updated_at)
      select distinct library_id, local_artist_id, 'artist', job_kind, 'manual_lookup', 'queued',
             %(priority)s, %(now)s, %(now)s, %(now)s
      from picked
      on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
      do update set
        priority = greatest(ops.metadata_enrichment_jobs.priority, excluded.priority),
        next_attempt_at = case when ops.metadata_enrichment_jobs.state = 'queued'
          then least(ops.metadata_enrichment_jobs.next_attempt_at, excluded.next_attempt_at)
          else ops.metadata_enrichment_jobs.next_attempt_at end,
        updated_at = excluded.updated_at
      where ops.metadata_enrichment_jobs.state <> 'leased'
         or ops.metadata_enrichment_jobs.priority < excluded.priority
      returning id, local_artist_id, job_kind, state
    )
    update ops.musicbrainz_lookup_requests requests
    set job_id = jobs.id
    from picked
    join jobs on jobs.local_artist_id = picked.local_artist_id and jobs.job_kind = picked.job_kind
             and jobs.state <> 'leased'
    where requests.id = picked.id;
"""


_START_ONE_SQL, _GIVE_ONE_JOB_SQL = _start_sql(_ONE), _give_jobs_sql(_ONE)
# A lookup is started in the transaction that asks for it, so one still waiting is from the version that
# started them an hour later: all of those run once, as one batch.
_START_LEFT_WAITING_SQL, _GIVE_JOBS_SQL = _start_sql(_ALL), _give_jobs_sql(_ALL)
# Takes a running request from its job: the next one it is given is that job again only while it has not begun.
_LOOK_AGAIN_SQL = """
    update ops.musicbrainz_lookup_requests set job_id = null, started_at = %(now)s
    where id = %(request_id)s and state = 'running';
"""

# Whether a running lookup's job ended: only then is there anything to ask or settle. The running lookups have an index
# of their own (0194), empty while none runs.
_ANY_ENDED_SQL = """
    select exists (select 1 from ops.musicbrainz_lookup_requests requests
                   join ops.metadata_enrichment_jobs jobs on jobs.id = requests.job_id
                   where requests.state = 'running' and jobs.state in ('succeeded', 'needs_review', 'exhausted')) as ended;
"""
# An album (``albums``) of loose tracks alone: it has live files, and no track the matcher compares.
_LIVE_SONGS = """library.local_tracks tracks
                       cross join lateral (
                         select files.id from library.local_track_files files
                         where files.track_id = tracks.id and files.scan_cache_stale is false
                         order by files.id limit 1) file
                       where tracks.library_id = albums.library_id and tracks.album_id = albums.id"""
_ONLY_LOOSE_SQL = f"""(exists (select 1 from {_LIVE_SONGS})
                  and not exists (select 1 from library.local_tracks tracks
                                  where tracks.library_id = albums.library_id and tracks.album_id = albums.id
                                    and {COMPARED_TRACK_SQL}))"""
# Whether a song's file was asked about since the lookup (``requests``) started.
_SONG_ASKED_SQL = f"""exists (select 1 from ops.metadata_enrichment_jobs asked
                               where asked.local_track_file_id = file.id and asked.job_kind = '{LOOSE_TRACK_JOB_KIND}'
                                 and asked.state in ('succeeded', 'needs_review', 'exhausted')
                                 and asked.completed_at >= requests.started_at)"""
# A looked up album of loose tracks has no release of its own: once its artist's albums are decided (a copy takes its
# original's match), each song gets a job at manual priority. One already running is waited for.
_ASK_SONGS_SQL = _active_library_cte() + f"""
    insert into ops.metadata_enrichment_jobs as waiting (
      library_id, local_track_file_id, target_kind, job_kind, reason, state, priority, next_attempt_at,
      created_at, updated_at)
    select distinct songs.library_id, songs.file_id, 'track_file', '{LOOSE_TRACK_JOB_KIND}', 'manual_lookup', 'queued',
           %(priority)s::integer, %(now)s::timestamptz, %(now)s::timestamptz, %(now)s::timestamptz
    from ops.musicbrainz_lookup_requests requests
    join active_library on active_library.library_id = requests.library_id
    join ops.metadata_enrichment_jobs jobs
      on jobs.id = requests.job_id and jobs.state in ('succeeded', 'needs_review', 'exhausted')
    join library.local_albums albums
      on albums.library_id = requests.library_id and albums.album_key = requests.album_key
    cross join lateral (select tracks.library_id, file.id as file_id from {_LIVE_SONGS}
                          and not {_SONG_ASKED_SQL}) songs
    where requests.state = 'running' and requests.target_kind = 'album' and {_ONLY_LOOSE_SQL}
    on conflict (library_id, local_track_file_id, job_kind)
      where state in ('queued', 'leased', 'retry_wait') and local_track_file_id is not null
    do update set reason = excluded.reason, priority = excluded.priority, updated_at = excluded.updated_at,
                  next_attempt_at = case when waiting.state = 'queued'
                    then least(waiting.next_attempt_at, excluded.next_attempt_at) else waiting.next_attempt_at end
    where waiting.state <> 'leased' and waiting.priority < excluded.priority;
"""

# A running lookup is done once its job ended, and for an album of loose tracks once each song was asked about: it is
# matched where a song was found, with the release all its songs are copies of, if any. An artist is matched with its
# accepted MBID, or per album when its albums carry their own; an album with its release
# (or release group). Otherwise the label is the one Problematic Files shows.
_SETTLE_SQL = _active_library_cte() + """
    , done as (
      select requests.id, requests.target_kind, requests.library_id, requests.local_artist_id,
             requests.album_key, requests.started_at, jobs.state as job_state,
             coalesce(""" + _ONLY_LOOSE_SQL + """, false) as only_loose
      from ops.musicbrainz_lookup_requests requests
      join active_library on active_library.library_id = requests.library_id
      join ops.metadata_enrichment_jobs jobs on jobs.id = requests.job_id
      left join library.local_albums albums on requests.target_kind = 'album'
        and albums.library_id = requests.library_id and albums.album_key = requests.album_key
      where requests.state = 'running'
        and jobs.state in ('succeeded', 'needs_review', 'exhausted')
        and not (albums.id is not null and """ + _ONLY_LOOSE_SQL + """
                 and exists (select 1 from """ + _LIVE_SONGS + """ and not """ + _SONG_ASKED_SQL + """))
      for update of requests skip locked
    ), judged as (
      select done.id,
             case when done.target_kind = 'artist'
               then (matches.state = 'matched' and matches.artist_mbid is not null) or exists (
                 select 1 from library.local_albums albums
                 join library.local_album_artist_identities identities
                   on identities.library_id = albums.library_id and identities.album_key = albums.album_key
                 where albums.library_id = done.library_id and albums.artist_id = done.local_artist_id
                   and identities.artist_mbid is not null)
               when done.only_loose and releases.decision_source is distinct from 'manual'
                 then coalesce(songs.found, false)
               else releases.release_group_mbid is not null
             end as matched,
             case when done.target_kind = 'artist'
               then case when matches.state = 'matched' then matches.artist_mbid end
               when done.only_loose and releases.decision_source is distinct from 'manual' then copied.release_mbid
               else coalesce(releases.release_mbid, releases.release_group_mbid)
             end as mbid,
             case
               when done.job_state = 'exhausted' then '""" + PROVIDER_UNAVAILABLE_LABEL + """'
               when done.target_kind = 'artist' then coalesce(problem.label, '""" + ARTIST_NOT_FOUND_LABEL + """')
               when done.only_loose and songs.unanswered then '""" + PROVIDER_UNAVAILABLE_LABEL + """'
               when done.only_loose then coalesce(problem.label, '""" + RELEASE_NOT_FOUND_LABEL + """')
               when compared.found is false then '""" + NO_FILES_LABEL + """'
               when releases.diagnostic = 'budget_exhausted' then '""" + LOOKUP_INCOMPLETE_LABEL + """'
               -- Not compared again (its artist has no MusicBrainz identity): the artist's label.
               when releases.album_key is null or releases.observed_at < done.started_at
                 then coalesce(problem.label, '""" + RELEASE_NOT_FOUND_LABEL + """')
               else '""" + RELEASE_NOT_FOUND_LABEL + """'
             end as label
      from done
      left join library.local_artist_musicbrainz_matches matches
        on matches.library_id = done.library_id and matches.local_artist_id = done.local_artist_id
      left join library.local_album_musicbrainz_releases releases
        on releases.library_id = done.library_id and releases.album_key = done.album_key
      left join lateral (
        select """ + _problem_label_sql() + """ as label
        from library.metadata_enrichment_problems problem
        where problem.library_id = done.library_id and problem.local_artist_id = done.local_artist_id
          and problem.target_kind = 'artist' and problem.lifecycle_state = 'active'
        order by problem.observed_at desc, problem.id desc
        limit 1
      ) problem on true
      left join library.local_albums albums on done.target_kind = 'album'
        and albums.library_id = done.library_id and albums.album_key = done.album_key
      left join lateral (
        select exists (select 1 from library.local_tracks tracks
                       where tracks.library_id = albums.library_id and tracks.album_id = albums.id
                         and """ + COMPARED_TRACK_SQL + """) as found
      ) compared on albums.id is not null
      left join lateral (
        select bool_or(matches.state <> 'none') as found,
               bool_or((select asked.state from ops.metadata_enrichment_jobs asked
                        where asked.local_track_file_id = file.id and asked.job_kind = '""" + LOOSE_TRACK_JOB_KIND + """'
                        order by asked.completed_at desc nulls last, asked.id desc limit 1) = 'exhausted') as unanswered
        from (select tracks.library_id, tracks.id as track_id, file.id from """ + _LIVE_SONGS + """) file
        left join library.local_track_musicbrainz_matches matches
          on matches.library_id = file.library_id and matches.track_id = file.track_id
      ) songs on done.only_loose
      left join lateral (
        select (original ->> 'release')::uuid as release_mbid
        from (select copies.*, count(*) over () as song_count
              from (select tracks.id, """ + ORIGINALS_SQL + """ as originals from """ + _LIVE_SONGS + """) copies) copies
        cross join lateral jsonb_array_elements(copies.originals) listed(original)
        group by original ->> 'release', copies.song_count
        having count(distinct copies.id) = copies.song_count
        order by bool_or(lower(original ->> 'local_album') = lower(albums.title)) desc, original ->> 'release'
        limit 1
      ) copied on done.only_loose
    )
    update ops.musicbrainz_lookup_requests requests
    set state = 'finished', finished_at = %(now)s,
        outcome = case when judged.matched then 'matched' else 'not_matched' end,
        result_mbid = case when judged.matched then judged.mbid end,
        problem_label = case when judged.matched then null else judged.label end
    from judged
    where requests.id = judged.id;
"""

_FINISH_BATCHES_SQL = _active_library_cte() + """
    update ops.musicbrainz_lookup_batches batches
    set finished_at = %(now)s
    from active_library
    where batches.library_id = active_library.library_id and batches.finished_at is null
      and not exists (select 1 from ops.musicbrainz_lookup_requests requests
                      where requests.batch_id = batches.id and requests.state <> 'finished');
"""

# Batches with their counts: the recent ones still shown as cards, or one by its id (dismissed or not). The
# batches are picked first, so only theirs are counted.
def _batches_sql(picked: str) -> str:
    return _active_library_cte() + """
    , batches as materialized (
      select batches.id, batches.started_at, batches.finished_at
      from ops.musicbrainz_lookup_batches batches
      where batches.library_id = (select library_id from active_library) and """ + picked + """
    )
    select batches.id as batch_id, batches.started_at, batches.finished_at,
           counts.total, counts.matched, counts.not_matched, counts.artists, counts.albums,
           single.title as single_title, single.artist_name as single_artist_name,
           single.target_kind as single_target_kind, single.outcome as single_outcome,
           single.problem_label as single_problem_label
    from batches
    join lateral (
      select count(*)::integer as total,
             count(*) filter (where outcome = 'matched')::integer as matched,
             count(*) filter (where outcome = 'not_matched')::integer as not_matched,
             count(*) filter (where target_kind = 'artist')::integer as artists,
             count(*) filter (where target_kind = 'album')::integer as albums
      from ops.musicbrainz_lookup_requests requests where requests.batch_id = batches.id
    ) counts on true
    left join lateral (
      select coalesce(albums.title, artists.name) as title, artists.name as artist_name,
             requests.target_kind, requests.outcome, requests.problem_label
      from ops.musicbrainz_lookup_requests requests
      join library.local_artists artists
        on artists.library_id = requests.library_id and artists.id = requests.local_artist_id
      left join library.local_albums albums
        on albums.library_id = requests.library_id and albums.album_key = requests.album_key
      where requests.batch_id = batches.id and counts.total = 1
    ) single on true
    order by batches.started_at desc, batches.id desc;
"""


_RECENT_BATCHES_SQL = _batches_sql("""batches.dismissed_at is null
      order by batches.started_at desc, batches.id desc
      limit %(limit)s""")
_ONE_BATCH_SQL = _batches_sql("batches.id = %(batch_id)s")

_BATCH_ITEMS_SQL = _active_library_cte() + """
    select requests.id as request_id, requests.target_kind, requests.local_artist_id,
           artists.name as artist_name, requests.album_key, albums.title as album_title,
           albums.release_year as year, requests.state, requests.outcome, requests.result_mbid::text,
           -- Which MusicBrainz page the MBID opens.
           case when requests.result_mbid is null then null
                when requests.target_kind = 'artist' then 'artist'
                when exists (select 1 from integration.musicbrainz_releases releases
                             where releases.mbid = requests.result_mbid) then 'release'
                else 'release-group' end as result_entity,
           requests.problem_label,
           (select problem.id from library.metadata_enrichment_problems problem
            where problem.library_id = requests.library_id and problem.local_artist_id = requests.local_artist_id
              and problem.target_kind = 'artist' and problem.lifecycle_state = 'active'
            order by problem.observed_at desc, problem.id desc limit 1) as problem_occurrence_id
    from ops.musicbrainz_lookup_requests requests
    join active_library on active_library.library_id = requests.library_id
    join library.local_artists artists
      on artists.library_id = requests.library_id and artists.id = requests.local_artist_id
    left join library.local_albums albums
      on albums.library_id = requests.library_id and albums.album_key = requests.album_key
    where requests.batch_id = %(batch_id)s
    order by requests.outcome = 'matched' desc, coalesce(albums.title, artists.name), requests.id;
"""

_TARGET_SQL = _active_library_cte() + """
    select albums.album_key, artists.id as local_artist_id, artists.name as artist_name,
           coalesce(identities.artist_mbid is not null
                    or (matches.state = 'matched' and matches.artist_mbid is not null), false) as artist_has_mbid,
           coalesce(releases.release_group_mbid is not null, false) as album_has_mbid
    from active_library
    join library.local_albums albums
      on albums.library_id = active_library.library_id and albums.album_key = %(album_key)s
    join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id
    left join library.local_album_artist_identities identities
      on identities.library_id = albums.library_id and identities.album_key = albums.album_key
    left join library.local_artist_musicbrainz_matches matches
      on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
    left join library.local_album_musicbrainz_releases releases
      on releases.library_id = albums.library_id and releases.album_key = albums.album_key;
"""

# Only a finished batch's card can be deleted; a running one stays until it ends.
_DISMISS_SQL = _active_library_cte() + """
    , dismissed as (
      update ops.musicbrainz_lookup_batches batches
      set dismissed_at = %(now)s
      from active_library
      where batches.library_id = active_library.library_id and batches.id = %(batch_id)s
        and batches.finished_at is not null and batches.dismissed_at is null
      returning 1
    )
    select exists (select 1 from dismissed) as dismissed;
"""
