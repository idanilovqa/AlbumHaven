"""PostgreSQL authority for an album's lookups on Discogs (Delivery 2, 0272, 0400, 0405).

Every statement names one artist or one album: nothing here reads the whole library.
"""
from __future__ import annotations

import json
from datetime import datetime

from music_app.services.album_one_copy_postgres import keep_one_copy
from music_app.services.discogs_album_search import MAX_EDITIONS
from music_app.services.discogs_artist_genres_postgres import refresh_artist_discogs_genres
from music_app.services.musicbrainz_discogs_fallback_postgres import RELEASE_DETAILS_VERSION, upsert_discogs_release
from music_app.services.musicbrainz_enrichment_postgres import (
    _active_library_cte,
    _aware_utc,
    _bounded_text,
    _positive_id,
    _row_mapping,
    _transaction,
)
from music_app.services.musicbrainz_release_identity_postgres import (
    COMPARED_TRACK_SQL,
    EnrichmentJobQueue,
    _job_albums_sql,
)
from music_app.services.musicbrainz_waiting_albums import asked_again_sql
from music_app.services.release_versions import PART_IN_TITLE

JOB_KIND = "album_discogs_lookup"
# A matched band has no release of this title. An album MusicBrainz's next job asks again (budget_exhausted, until it
# had its turn) and a copy of another local album's tracks (duplicate) are never asked.
LOOKUP_DIAGNOSTICS = ("no_title_match", "musicbrainz_tracklist_malformed")
# An artist MusicBrainz is unsure of: its automatic match is ambiguous, in conflict, waiting for
# review or not made.
_UNSURE_ARTIST = """coalesce(matches.decision_source = 'automatic'
          and matches.state in ('ambiguous', 'conflict', 'manual_review'), true)"""
_ASK_AGAIN_AFTER = "30 days"

# How a lookup searches; a not-found answer of an earlier search is asked again once (0438). 2: a free-text
# search after the fielded ones (matcher 12). 3: a title search, then title and artist, by track count and lengths (G8).
# 4: headings, karaoke copies, a master's editions, a song's title and the artist's discography (discogs_album_search).
# 5: a release naming no part is a numbered album's where songs and lengths agree: only the answers for a title naming a
# part are asked again.
# 6: the whole discography, lengths off one way, the likeliest editions first, "-Karaoke-": only the answers for an
# album of three songs or more whose artist is known, one that read as many editions as a master may cost, and one with
# such a copy are asked again.
SEARCH_VERSION = 6
_ALL_ASKED_AGAIN_BEFORE = 4


# A copy named between dashes, which the searches before 6 counted as a song.
_DASHED_KARAOKE = "[-–—] *(karaoke|instrumental|off[ -]?vocal)[^-–—]*[-–—] *$"


def _asked_again_sql(lookup: str, album: str) -> str:
    """True for a not-found answer of an earlier search that the searches since can change."""
    songs = f"from library.local_tracks songs where songs.library_id = {album}.library_id and songs.album_id = {album}.id"
    return (f"({lookup}.search_version < {_ALL_ASKED_AGAIN_BEFORE}"
            f" or ({lookup}.search_version < 5 and {album}.title ~ '{PART_IN_TITLE}')"
            f" or ({lookup}.search_version < 6 and ({lookup}.request_count >= {MAX_EDITIONS}"
            f" or ({lookup}.reason <> 'no_artist_found' and (select count(*) {songs}) >= 3)"
            f" or exists (select 1 {songs} and songs.title ~* '{_DASHED_KARAOKE}'))))")


# The artist's albums that are due, each with why it is asked and the signature of what would be
# searched, and what its MusicBrainz release says of its edition: a matched band's album MusicBrainz lacks;
# any other album MusicBrainz left unresolved
# or decided only to a release group, of a matched artist, one it is unsure of, a split name's (per_album) or a
# collaboration's whose credit names no MusicBrainz artist
# (``musicbrainz_unresolved``); a decided release
# credited to another artist (``credit_disagrees``); a release decided for an artist MusicBrainz is
# unsure of (``artist_unsure``). An album without a local artist (0403) is asked only when
# MusicBrainz left it without a release, and only under its album artist tag. An artist MusicBrainz did not find stays with the artist
# fallback, and a library owner's choice, of the album's release or the artist's match, is never asked.
# A found release kept before it was stored whole, or without its pairing, is due again and is
# fetched by its id (``known_release_id``). A decided release whose files follow no MusicBrainz
# edition's order (``order_differs``) is asked once for a Discogs version in their order; one missing some of the
# files' tracks, or listing tracks they lack, is asked for an edition that has them (``musicbrainz_tracks_missing``,
# G8). An artist
# MusicBrainz did not find but the artist fallback identified on Discogs has each album the fallback
# kept no release for asked (``discogs_artist_only``), unless the library owner chose the album's release; one
# Discogs did not find either has each album searched alone, once until it changes (``no_artist_found``, G8).
_DUE_ALBUMS = f"""
    select albums.id, albums.album_key, albums.title, albums.release_year as year, named.local_name,
           remote.canonical_name, asked.reason, asked.order_differs, asked.tracks_over_or_missing, searched.signature, searched.tracks,
           decision.state as mb_state, released.country as mb_country,
           (select json_agg(medium ->> 'format') from jsonb_array_elements(released.media) media(medium)
            where medium ->> 'format' is not null) as mb_formats,
           case when stored.state = 'found' and stored.searched_signature = searched.signature
                then stored.discogs_release_id end as known_release_id
    from scope
    join library.local_albums albums on albums.library_id = scope.library_id and {_job_albums_sql("scope")}
    left join library.local_artists artists
      on artists.library_id = albums.library_id and artists.id = albums.artist_id
    cross join lateral (select coalesce(artists.name, albums.metadata->>'album_artist') as local_name) named
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
    left join integration.musicbrainz_releases released on released.mbid = decision.release_mbid
    left join library.local_album_artist_identities identities
      on identities.library_id = albums.library_id and identities.album_key = albums.album_key
    left join library.local_artist_musicbrainz_matches matches
      on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
    left join integration.musicbrainz_artists remote on remote.mbid = coalesce(
      identities.artist_mbid, case when matches.state = 'matched' then matches.artist_mbid end)
    left join library.local_artist_discogs_identities fallback
      on fallback.library_id = artists.library_id and fallback.local_artist_id = artists.id
    join lateral (
      select md5(concat_ws(E'\\x1f', albums.title, named.local_name, remote.canonical_name,
                           string_agg(concat_ws(E'\\x1e', tracks.disc_number, tracks.track_number, tracks.title,
                                                tracks.duration_seconds), E'\\x1d'
                                      order by tracks.disc_number, tracks.track_number, tracks.id))) as signature,
             json_agg(json_build_object(
               'id', tracks.id, 'title', tracks.title, 'duration_seconds', tracks.duration_seconds,
               'disc_number', coalesce(nullif(tracks.disc_number, 0), 1), 'track_number', tracks.track_number)
               order by coalesce(nullif(tracks.disc_number, 0), 1), tracks.track_number, tracks.title) as tracks,
             count(*) as track_count
      from library.local_tracks tracks
      where tracks.library_id = albums.library_id and tracks.album_id = albums.id
        and {COMPARED_TRACK_SQL}
      having count(*) > 0
    ) searched on true
    cross join lateral (
      select case
        when decision.decision_source = 'manual' then null
        when matches.state = 'not_found' then
          case when exists (select 1 from library.local_album_discogs_releases kept
                            where kept.library_id = albums.library_id and kept.album_key = albums.album_key)
                 then null
               when fallback.state = 'found' then 'discogs_artist_only'
               when fallback.state = 'not_found' then 'no_artist_found' end
        when decision.album_key is null or decision.decision_source <> 'automatic' then null
        when decision.state in ('unresolved', 'release_group') then
          case when decision.diagnostic = 'duplicate' or {asked_again_sql("decision")} then null
               when remote.mbid is not null and decision.diagnostic = any(%(diagnostics)s::text[])
                 then decision.diagnostic
               when remote.mbid is not null or {_UNSURE_ARTIST} or matches.state in ('per_album', 'collaboration')
                 then 'musicbrainz_unresolved' end
        when artists.id is null then null
        when 'artist_differs' = any(decision.signals) then 'credit_disagrees'
        when remote.mbid is null and {_UNSURE_ARTIST} then 'artist_unsure'
        when decision.state = 'release' and (decision.no_matching_edition
               or jsonb_array_length(decision.unpaired_release_positions) > 0
               or case when jsonb_typeof(decision.track_pairing) = 'array'
                       then jsonb_array_length(decision.track_pairing) end between 1 and searched.track_count - 1)
          then 'musicbrainz_tracks_missing'
        when decision.state = 'release' and decision.match_quality = 'reordered' then 'order_differs'
        -- Any other automatic match that falls short of certain.
        when decision.state = 'release' and cardinality(decision.uncertain_evidence) > 0 then 'musicbrainz_tracks_missing'
      end as reason,
      coalesce(decision.state = 'release' and (decision.no_matching_edition
        or jsonb_array_length(decision.unpaired_release_positions) > 0
        or 'bonus_extras' = any(decision.uncertain_evidence)
        or case when jsonb_typeof(decision.track_pairing) = 'array'
                then jsonb_array_length(decision.track_pairing) end between 1 and searched.track_count - 1), false)
        as tracks_over_or_missing,
      decision.decision_source = 'automatic' and artists.id is not null and decision.state = 'release'
        and decision.match_quality = 'reordered' as order_differs
    ) asked
    left join library.local_album_discogs_lookups stored
      on stored.library_id = albums.library_id and stored.album_key = albums.album_key
    left join integration.discogs_releases stored_release on stored_release.id = stored.discogs_release_id
    where asked.reason is not null and named.local_name is not null
      and (stored.album_key is null
           or stored.searched_signature <> searched.signature
           -- An unfound artist's album keeps its answer until the album or the search changes (G8).
           or (stored.observed_at < %(observed_at)s - interval '{_ASK_AGAIN_AFTER}'
               and asked.reason <> 'no_artist_found')
           or (stored.state = 'not_found' and {_asked_again_sql("stored", "albums")})
           or (stored.state = 'found'
               and (stored.match_quality is null or stored_release.details_version < %(details_version)s))
           or (asked.order_differs and not stored.order_checked))
"""


class AlbumDiscogsLookupPostgresRepository(EnrichmentJobQueue):
    job_kind = JOB_KIND

    def enqueue(self, *, reason: str, observed_at: datetime, local_artist_id: int | None = None,
                local_album_id: int | None = None) -> int:
        """Queue one artist, or one album without a local artist, when it has a due album. A
        target whose lookups used up their retries rests a week, as in the artist fallback."""
        if (local_artist_id is None) == (local_album_id is None):
            raise ValueError("an artist or an album")
        params = {"local_artist_id": None if local_artist_id is None else _positive_id(local_artist_id),
                  "local_album_id": None if local_album_id is None else _positive_id(local_album_id),
                  "job_kind": JOB_KIND, "reason": _bounded_text(reason, 128, required=True),
                  "observed_at": _aware_utc(observed_at), "diagnostics": list(LOOKUP_DIAGNOSTICS),
                  "details_version": RELEASE_DETAILS_VERSION, "search_version": SEARCH_VERSION}
        sql = _active_library_cte() + f"""
            , scope as (
              select library_id, %(local_artist_id)s::bigint as local_artist_id,
                     %(local_album_id)s::bigint as local_album_id
              from active_library
            ), inserted as (
              insert into ops.metadata_enrichment_jobs (
                library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
                created_at, updated_at)
              select scope.library_id, scope.local_artist_id, scope.local_album_id,
                     case when scope.local_album_id is null then 'artist' else 'album' end, %(job_kind)s,
                     %(reason)s, 'queued', %(observed_at)s, %(observed_at)s, %(observed_at)s
              from scope
              where exists ({_DUE_ALBUMS})
                and not exists (
                  select 1 from ops.metadata_enrichment_jobs recent
                  where recent.library_id = scope.library_id
                    and (recent.local_artist_id = scope.local_artist_id or recent.local_album_id = scope.local_album_id)
                    and recent.job_kind = %(job_kind)s and recent.state = 'exhausted'
                    and recent.updated_at > %(observed_at)s - interval '7 days')
              -- The artist's or the album's active job (0171, 0403).
              on conflict do nothing
              returning 1
            )
            select count(*)::integer as enqueued from inserted;
        """
        return int(self._one(sql, params).get("enqueued") or 0)

    def outdated_targets(self, *, after: tuple[int, str], limit: int
                         ) -> tuple[list[dict[str, int]], tuple[int, str] | None]:
        """The artists (or albums without one) of the next ``limit`` albums an earlier search did not find, and where
        the next call goes on from (its search version and album key); None at the end."""
        with self._connect(self._database_url) as connection:
            rows = [_row_mapping(row) for row in connection.execute(_OUTDATED, {
                "search_version": SEARCH_VERSION, "after_version": after[0], "after_key": after[1],
                "limit": max(1, int(limit))}).fetchall()]
        targets = {(row["artist_id"], None if row["artist_id"] else row["album_id"]) for row in rows if row["album_id"]}
        return ([{"local_artist_id": int(artist)} if artist else {"local_album_id": int(album)}
                 for artist, album in sorted(targets, key=str)],
                (int(rows[-1]["search_version"]), rows[-1]["album_key"]) if len(rows) == limit else None)

    def load_albums(self, *, job_id: int, worker_id: str, limit: int,
                    observed_at: datetime) -> list[dict[str, object]]:
        params = {**self._job_params(job_id, worker_id), "limit": max(1, int(limit)),
                  "observed_at": _aware_utc(observed_at), "diagnostics": list(LOOKUP_DIAGNOSTICS),
                  "details_version": RELEASE_DETAILS_VERSION, "search_version": SEARCH_VERSION}
        sql = _active_library_cte() + f"""
            , scope as ({_LEASED_JOB})
            {_DUE_ALBUMS}
            order by albums.id limit %(limit)s;
        """
        with self._connect(self._database_url) as connection:
            albums = [_row_mapping(row) for row in connection.execute(sql, params).fetchall()]
            for album in albums:
                if isinstance(album.get("tracks"), str):
                    album["tracks"] = json.loads(album["tracks"])
            keep_one_copy(connection, params["job_id"], albums, self._config)
        return albums

    def record(self, *, job_id: int, worker_id: str, album: dict[str, object], found: dict[str, object] | None,
               observed_at: datetime, mb_needs_update: str | None = None, search_step: str | None = None,
               request_count: int | None = None) -> None:
        """One album's answer, with why it was asked, the signature of what was searched, what MusicBrainz lacks
        (``mb_needs_update``, 0452), the step of the search that found it and the requests the lookup sent (0487; unknown
        for an answer recorded before) and, when found, how the local tracks pair with the release and the Discogs
        release whose track order the files follow (``order_release_id``), which drops the album's reorder
        proposals."""
        observed = _aware_utc(observed_at)
        found = found or {}
        params = {**self._job_params(job_id, worker_id), "album_id": _positive_id(album["id"]),
                  "signature": _bounded_text(album["signature"], 64, required=True), "observed_at": observed,
                  "state": "found" if found else "not_found", "reason": _bounded_text(album["reason"], 32, required=True),
                  "discogs_release_id": int(found["discogs_release_id"]) if found else None,
                  "disc_position": found.get("disc_position"), "signals": list(found.get("signals") or []),
                  "match_quality": found.get("match_quality"),
                  "track_pairing": json.dumps(found.get("track_pairing") or []),
                  "file_runs": json.dumps(found.get("file_runs") or []),
                  "order_release_id": found.get("order_release_id"), "order_checked": bool(album.get("order_differs")),
                  "search_version": SEARCH_VERSION, "mb_needs_update": mb_needs_update,
                  "search_step": (_bounded_text(search_step, 32) or None) if found else None, "request_count": request_count}
        sql = _active_library_cte() + f"""
            , scope as ({_LEASED_JOB})
            insert into library.local_album_discogs_lookups (
              library_id, album_key, state, discogs_release_id, reason, searched_signature, observed_at,
              disc_position, signals, match_quality, track_pairing, file_runs, order_release_id, order_checked, search_version,
              mb_needs_update, search_step, request_count)
            select albums.library_id, albums.album_key, %(state)s, %(discogs_release_id)s, %(reason)s, %(signature)s,
                   %(observed_at)s, %(disc_position)s, %(signals)s::text[], %(match_quality)s, %(track_pairing)s::jsonb,
                   %(file_runs)s::jsonb, %(order_release_id)s, %(order_checked)s, %(search_version)s, %(mb_needs_update)s,
                   %(search_step)s, %(request_count)s
            from scope
            join library.local_albums albums
              on albums.library_id = scope.library_id and {_job_albums_sql("scope")} and albums.id = %(album_id)s
            on conflict (library_id, album_key) do update
            set state = excluded.state, discogs_release_id = excluded.discogs_release_id, reason = excluded.reason,
                searched_signature = excluded.searched_signature, observed_at = excluded.observed_at,
                disc_position = excluded.disc_position, signals = excluded.signals,
                match_quality = excluded.match_quality, track_pairing = excluded.track_pairing,
                file_runs = excluded.file_runs, order_release_id = excluded.order_release_id, order_checked = excluded.order_checked,
                search_version = excluded.search_version, mb_needs_update = excluded.mb_needs_update,
                search_step = excluded.search_step, request_count = excluded.request_count;
        """
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                if found:
                    upsert_discogs_release(connection, found, observed)
                connection.execute(sql, params)
                if found:
                    refresh_artist_discogs_genres(connection, job_id=params["job_id"])
                if params["order_release_id"]:
                    # The files follow a Discogs version's order: no reorder is proposed.
                    connection.execute(_DROP_REORDER_PROPOSALS, {"album_id": params["album_id"]})

    def unplaced_editions(self, *, limit: int) -> dict[str, object]:
        """The next ``limit`` matches of an album whose edition waits to be placed (0777): ``matches``, each with its release, how the
        files pair with it and its MusicBrainz release group's stored releases, and ``masters``, the main releases
        already stored of their masters (None for one Discogs no longer has)."""
        with self._connect(self._database_url) as connection:
            matches = [_row_mapping(row) for row in connection.execute(
                _UNPLACED_EDITIONS, {"limit": max(1, int(limit))}).fetchall()]
        for match in matches:
            for key in ("tracks", "track_pairing", "group_releases", "main_tracks"):
                if isinstance(match.get(key), str):
                    match[key] = json.loads(match[key])
        return {"matches": matches, "masters": {
            int(match["master_id"]): {"tracks": match["main_tracks"]} if match["main_tracks"] else None
            for match in matches if match["master_asked"]}}

    def store_edition_placements(self, placed: list[dict[str, object]], *, masters: dict[int, dict | None],
                                 observed_at: datetime) -> int:
        """Stores each placement, only on the match it was made for, and the main releases asked for, in one
        transaction. Returns how many matches are left to place."""
        observed = _aware_utc(observed_at)
        rows = [{key: match[key] for key in ("source", "album_key", "discogs_release_id", "pairing_signature",
                                             "placement", "own_tracks")} for match in placed]
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                for master_id, release in sorted(masters.items()):
                    if release:
                        upsert_discogs_release(connection, {
                            **release, "discogs_release_id": release["id"], "discogs_master_id": release["master_id"],
                            "discogs_title": release["title"], "discogs_year": release["year"]}, observed)
                    connection.execute(_STORE_MASTER, {"id": master_id, "main_release_id": release and release["id"],
                                                       "observed_at": observed})
                params = {"rows": json.dumps(rows)}
                for table, source in (("local_album_discogs_lookups", "lookup"),
                                      ("local_album_discogs_releases", "fallback")):
                    connection.execute(_STORE_EDITIONS.format(table=table), {**params, "source": source})
                return int(_row_mapping(connection.execute(_EDITIONS_LEFT).fetchone())["matches"])

    def _job_params(self, job_id: int, worker_id: str) -> dict[str, object]:
        return {"job_id": _positive_id(job_id), "job_kind": JOB_KIND,
                "worker_id": _bounded_text(worker_id, 128, required=True)}


# Read by local_album_discogs_lookups_outdated_idx (0480).
_OUTDATED = _active_library_cte() + """
    select batch.search_version, batch.album_key, albums.id as album_id, albums.artist_id
    from (select lookups.library_id, lookups.search_version, lookups.album_key, lookups.reason, lookups.request_count
          from library.local_album_discogs_lookups lookups
          join active_library on active_library.library_id = lookups.library_id
          where lookups.state = 'not_found' and lookups.search_version < %(search_version)s
            and (lookups.search_version, lookups.album_key) > (%(after_version)s, %(after_key)s)
          order by lookups.search_version, lookups.album_key
          limit %(limit)s) batch
    left join library.local_albums albums
      on albums.library_id = batch.library_id and albums.album_key = batch.album_key
     and """ + _asked_again_sql("batch", "albums") + """
    order by batch.search_version, batch.album_key
"""

# Read by the partial indexes on the matches still to place (0777), which hold only those of an album that shows an
# edition and has no MusicBrainz release (musicbrainz_corrections_postgres._SYNC_SQL).
_UNPLACED_EDITIONS = _active_library_cte() + """
    , batch as (
      (select 'lookup' as source, lookups.library_id, lookups.album_key, lookups.discogs_release_id,
              lookups.disc_position, lookups.match_quality, lookups.track_pairing
       from library.local_album_discogs_lookups lookups
       join active_library on active_library.library_id = lookups.library_id
       where lookups.edition_read_due and lookups.state = 'found'
       order by lookups.library_id, lookups.album_key limit %(limit)s)
      union all
      (select 'fallback', stored.library_id, stored.album_key, stored.discogs_release_id,
              stored.disc_position, stored.match_quality, stored.track_pairing
       from library.local_album_discogs_releases stored
       join active_library on active_library.library_id = stored.library_id
       where stored.edition_read_due
       order by stored.library_id, stored.album_key limit %(limit)s)
      limit %(limit)s
    )
    select batch.source, batch.album_key, batch.discogs_release_id, batch.disc_position, batch.match_quality,
           batch.track_pairing, md5(batch.track_pairing::text) as pairing_signature,
           releases.tracks, releases.master_id, masters.id is not null as master_asked, main.tracks as main_tracks,
           editions.releases as group_releases
    from batch
    join integration.discogs_releases releases on releases.id = batch.discogs_release_id
    left join integration.discogs_masters masters on masters.id = releases.master_id
    left join integration.discogs_releases main on main.id = masters.main_release_id
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = batch.library_id and decision.album_key = batch.album_key
    left join integration.musicbrainz_release_group_editions editions
      on editions.release_group_mbid = decision.release_group_mbid
    order by batch.source, batch.album_key;
"""

_STORE_MASTER = """
    insert into integration.discogs_masters (id, main_release_id, refreshed_at)
    values (%(id)s, %(main_release_id)s, %(observed_at)s)
    on conflict (id) do update set main_release_id = excluded.main_release_id, refreshed_at = excluded.refreshed_at;
"""

# A match written again meanwhile, with another release or pairing, stays to be placed.
_STORE_EDITIONS = _active_library_cte() + """
    update library.{table} stored
    set edition_read_due = false, edition_checked = true, edition_placement = rows.placement, edition_own_tracks = rows.own_tracks
    from active_library
    cross join jsonb_to_recordset(%(rows)s::jsonb) as rows(
      source text, album_key text, discogs_release_id bigint, pairing_signature text, placement text, own_tracks jsonb)
    where rows.source = %(source)s and stored.library_id = active_library.library_id
      and stored.album_key = rows.album_key and stored.discogs_release_id = rows.discogs_release_id
      and md5(stored.track_pairing::text) = rows.pairing_signature;
"""

_EDITIONS_LEFT = _active_library_cte() + """
    select (select count(*) from library.local_album_discogs_lookups lookups
            where lookups.library_id = active_library.library_id and lookups.edition_read_due
              and lookups.state = 'found')
         + (select count(*) from library.local_album_discogs_releases stored
            where stored.library_id = active_library.library_id and stored.edition_read_due) as matches
    from active_library;
"""

_DROP_REORDER_PROPOSALS = """
    delete from library.local_album_musicbrainz_proposals proposals
    using library.local_albums albums
    where albums.id = %(album_id)s and proposals.library_id = albums.library_id
      and proposals.album_key = albums.album_key and proposals.kind = 'track_order'
"""

_LEASED_JOB = """
    select jobs.library_id, jobs.local_artist_id, jobs.local_album_id
    from ops.metadata_enrichment_jobs jobs
    join active_library on active_library.library_id = jobs.library_id
    where jobs.id = %(job_id)s and jobs.job_kind = %(job_kind)s and jobs.state = 'leased'
      and jobs.lease_owner = %(worker_id)s
"""
