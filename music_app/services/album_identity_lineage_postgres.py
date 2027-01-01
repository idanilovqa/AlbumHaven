from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from music_app.services.postgres_connections import pooled_connection as _pooled_connection
from music_app.services.postgres_connections import leased_connection as _leased_connection


_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
_UNKNOWN_IDENTITY_VALUES = {
    "",
    "unknown",
    "unknown artist",
    "unknown album",
    "none",
    "null",
}
_FIELDS = (
    "album_id",
    "album_key",
    "title",
    "album_artist",
    "release_year",
    "depth",
    "cycle_detected",
    "matched_path_count",
    "requested_path_count",
    "track_count",
    "matched_by_id",
    "matched_by_key",
    "path_set_complete",
)


class AlbumIdentityLineageRepository:
    """Resolve historical local-album identities within the active library."""

    def __init__(
        self,
        config: Mapping[str, object],
        *,
        connect: Callable[[str], Any] | None = None,
    ) -> None:
        self._database_url = str(
            config.get(_APP_DATABASE_URL_KEY) or config.get("APP_DATABASE_URL") or ""
        ).strip()
        self._use_shared_connection_pool = connect is None
        self._connect = connect or _connect

    def resolve(
        self,
        *,
        album_id: int | None = None,
        album_key: str | None = None,
        track_paths: set[str] | None = None,
    ) -> dict[str, object]:
        normalized_key = str(album_key or "").strip() or None
        normalized_paths = sorted(
            {str(path or "").strip() for path in track_paths or set() if str(path or "").strip()}
        )
        if album_id is None and normalized_key is None:
            return _result("unresolved")

        with self._connect_to_database() as connection:
            rows = connection.execute(
                _resolution_sql(),
                {
                    "album_id": album_id,
                    "album_key": normalized_key,
                    "track_paths": normalized_paths,
                },
            ).fetchall()

        candidates = [_row_mapping(row) for row in rows]
        # A merge back into the album a split kept records a transition back to it, so the lineage of every
        # later card on that album loops. The card's tracks still decide a split (below); only the lineage is void.
        lineage_loops = any(bool(candidate.get("cycle_detected")) for candidate in candidates)

        live = [
            candidate
            for candidate in candidates
            if candidate.get("album_id") is not None
            and not _is_synthetic_unknown_album(candidate)
        ]
        if not live:
            return _result("invalid" if lineage_loops else "unresolved")

        identity_matches = [
            candidate for candidate in live
            if candidate.get("matched_by_id") or candidate.get("matched_by_key")
        ]
        path_owners = [
            candidate for candidate in live
            if candidate.get("path_set_complete")
            and int(candidate.get("matched_path_count") or 0) > 0
        ]
        # Owner (BUGFIX-05, 2026-11-18): the card's tracks decide a split, not its saved id. A split may keep
        # the original album row for the half that keeps the name; matching that id first opened that half's
        # lookup instead of the chooser. Two or more albums holding only the card's tracks, and together all of
        # them, are its split releases. A chosen release's card carries only that release's tracks.
        requested_path_count = len(normalized_paths)
        if (
            requested_path_count
            and len(path_owners) >= 2
            and sum(int(candidate.get("matched_path_count") or 0) for candidate in path_owners)
            == requested_path_count
        ):
            choices = sorted((_album(candidate) for candidate in path_owners), key=lambda item: item["album_id"])
            return {"status": "split", "album": None, "choices": choices}
        if lineage_loops:
            # The album the card names, by every identity it gives, needs no lineage while it holds every song of the
            # card: songs moved to another album and back (an undone join) loop its lineage, not its card. Without
            # the card's songs nothing proves the album, and the loop stays invalid.
            for candidate in live:
                if (
                    requested_path_count
                    and (album_id is None or int(candidate["album_id"]) == int(album_id))
                    and (normalized_key is None or candidate.get("album_key") == normalized_key)
                    and int(candidate.get("matched_path_count") or 0) == requested_path_count
                ):
                    return {"status": "current", "album": _album(candidate), "choices": []}
            return _result("invalid")
        if not identity_matches:
            live = path_owners

        complete_path_matches = [
            candidate
            for candidate in live
            if int(candidate.get("requested_path_count") or 0) > 0
            and int(candidate.get("matched_path_count") or 0)
            == int(candidate.get("requested_path_count") or 0)
        ]

        if album_id is not None and normalized_key is not None and identity_matches:
            agreed = [
                candidate
                for candidate in live
                if bool(candidate.get("matched_by_id"))
                and bool(candidate.get("matched_by_key"))
            ]
            if agreed:
                live = agreed
            elif path_owners:
                live = path_owners
            else:
                id_matches = [candidate for candidate in live if candidate.get("matched_by_id")]
                key_matches = [candidate for candidate in live if candidate.get("matched_by_key")]
                if id_matches and key_matches:
                    if len(complete_path_matches) != 1:
                        return _result("unresolved")
                    live = complete_path_matches
                else:
                    live = id_matches or key_matches

        elif identity_matches:
            live = identity_matches

        if not live:
            return _result("unresolved")

        complete_path_matches = [
            candidate for candidate in complete_path_matches if candidate in live
        ]
        if len(complete_path_matches) == 1:
            live = complete_path_matches

        albums = sorted((_album(candidate) for candidate in live), key=lambda item: item["album_id"])
        if len(albums) > 1:
            return {"status": "split", "album": None, "choices": albums}

        status = "current" if int(live[0].get("depth") or 0) == 0 and (
            live[0].get("matched_by_id") or live[0].get("matched_by_key")
        ) else "resolved"
        return {"status": status, "album": albums[0], "choices": []}

    def _connect_to_database(self) -> Any:
        if not self._database_url:
            raise RuntimeError(
                "ALBUM_HAVEN_APP_DATABASE_URL is required for album identity lineage."
            )
        if self._use_shared_connection_pool:
            return _pooled_connection(self._database_url, workload="default")
        return self._connect(self._database_url)


def _connect(database_url: str) -> Any:
    return _leased_connection(database_url)


def _result(status: str) -> dict[str, object]:
    return {"status": status, "album": None, "choices": []}


def _row_mapping(row: object) -> dict[str, object]:
    if isinstance(row, Mapping):
        return {str(key): value for key, value in row.items()}
    if isinstance(row, (tuple, list)):
        return {field: row[index] for index, field in enumerate(_FIELDS) if index < len(row)}
    if hasattr(row, "keys"):
        return {str(key): row[key] for key in row.keys()}
    return {}


def _album(candidate: Mapping[str, object]) -> dict[str, object]:
    album = {
        "album_id": int(candidate["album_id"]),
        "album_key": str(candidate.get("album_key") or ""),
        "name": str(candidate.get("title") or ""),
        "album_artist": str(candidate.get("album_artist") or ""),
        "year": candidate.get("release_year"),
    }
    if candidate.get("track_count") is not None:
        album["track_count"] = int(candidate["track_count"])
    return album


def _is_synthetic_unknown_album(candidate: Mapping[str, object]) -> bool:
    return (
        str(candidate.get("title") or "").strip().casefold() in _UNKNOWN_IDENTITY_VALUES
        and str(candidate.get("album_artist") or "").strip().casefold()
        in _UNKNOWN_IDENTITY_VALUES
    )


def album_path_ownership_sql(library_id_sql: str, paths_sql: str) -> str:
    unknown = ", ".join(repr(value) for value in sorted(_UNKNOWN_IDENTITY_VALUES))
    return f"""
        select tracks.album_id,
               count(distinct requested_path)::integer as matched_path_count
        from unnest({paths_sql}) as requested_path
        join library.local_track_files as files
          on files.private_path = requested_path
         and files.scan_cache_stale is false
        join library.local_tracks as tracks on tracks.id = files.track_id
        join library.local_albums as albums
          on albums.id = tracks.album_id and albums.library_id = tracks.library_id
        left join library.local_artists as artists on artists.id = albums.artist_id
        where tracks.library_id = {library_id_sql}
          and not (
            lower(btrim(coalesce(albums.title, ''))) in ({unknown})
            and lower(btrim(coalesce(artists.name, ''))) in ({unknown})
          )
        group by tracks.album_id
    """


def _resolution_sql() -> str:
    return f"""
        /* album_identity_lineage_resolution_v1 */
        with recursive active_library as (
          select libraries.id as library_id
          from app.bootstrap_owners as owners
          join library.libraries
            on libraries.owner_account_id = owners.account_id
           and libraries.name = 'Local Library'
           and libraries.library_kind = 'local'
          where owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        lineage as (
          select
            transitions.library_id,
            transitions.successor_album_id as album_id,
            transitions.successor_album_key as album_key,
            1 as depth,
            array[
              transitions.predecessor_album_id::text || ':' || transitions.predecessor_album_key,
              transitions.successor_album_id::text || ':' || transitions.successor_album_key
            ] as visited,
            false as cycle_detected,
            (%(album_id)s::bigint is not null
             and transitions.predecessor_album_id = %(album_id)s::bigint) as matched_by_id,
            (%(album_key)s::text is not null
             and transitions.predecessor_album_key = %(album_key)s::text) as matched_by_key
          from library.local_album_identity_transitions as transitions
          join active_library using (library_id)
          where (%(album_id)s::bigint is not null
                 and transitions.predecessor_album_id = %(album_id)s::bigint)
             or (%(album_key)s::text is not null
                 and transitions.predecessor_album_key = %(album_key)s::text)

          union all

          select
            transitions.library_id,
            transitions.successor_album_id,
            transitions.successor_album_key,
            lineage.depth + 1,
            array_append(
              lineage.visited,
              transitions.successor_album_id::text || ':' || transitions.successor_album_key
            ),
            (transitions.successor_album_id::text || ':' || transitions.successor_album_key)
              = any(lineage.visited),
            lineage.matched_by_id,
            lineage.matched_by_key
          from lineage
          join library.local_album_identity_transitions as transitions
            on transitions.library_id = lineage.library_id
           and transitions.predecessor_album_id = lineage.album_id
           and transitions.predecessor_album_key = lineage.album_key
          where lineage.depth < 16
            and lineage.cycle_detected is false
        ),
        path_matches as (
          {album_path_ownership_sql('(select library_id from active_library)', '%(track_paths)s::text[]')}
        ),
        path_identity as (
          select albums.library_id, albums.id as album_id, albums.album_key, 0 as depth,
                 false as cycle_detected, false as matched_by_id, false as matched_by_key
          from path_matches
          join library.local_albums as albums on albums.id = path_matches.album_id
          where cardinality(%(track_paths)s::text[]) > 0
            and (select sum(matched_path_count) from path_matches)
                = cardinality(%(track_paths)s::text[])
        ),
        current_identity as (
          select albums.library_id, albums.id as album_id, albums.album_key, 0 as depth,
                 false as cycle_detected,
                 (%(album_id)s::bigint is not null
                  and albums.id = %(album_id)s::bigint) as matched_by_id,
                 (%(album_key)s::text is not null
                  and albums.album_key = %(album_key)s::text) as matched_by_key
          from active_library
          join library.local_albums as albums using (library_id)
          where (%(album_id)s::bigint is not null and albums.id = %(album_id)s::bigint)
             or (%(album_key)s::text is not null and albums.album_key = %(album_key)s::text)
        ),
        live_candidates as (
          select
            albums.library_id,
            albums.id as album_id,
            albums.album_key,
            albums.title,
            coalesce(artists.name, '') as album_artist,
            albums.release_year,
            max(identities.depth) as depth,
            bool_or(identities.cycle_detected) as cycle_detected,
            active_tracks.track_count,
            bool_or(identities.matched_by_id) as matched_by_id,
            bool_or(identities.matched_by_key) as matched_by_key
          from (
            select * from current_identity
            union all
            select library_id, album_id, album_key, depth, cycle_detected,
                   matched_by_id, matched_by_key
            from lineage
            union all
            select * from path_identity
          ) as identities
          join library.local_albums as albums
            on albums.library_id = identities.library_id
           and albums.id = identities.album_id
           and albums.album_key = identities.album_key
          left join library.local_artists as artists on artists.id = albums.artist_id
          cross join lateral (
            select count(distinct tracks.id)::integer as track_count
            from library.local_tracks as tracks
            join library.local_track_files as files
              on files.track_id = tracks.id
             and files.scan_cache_stale is false
            where tracks.library_id = albums.library_id
              and tracks.album_id = albums.id
          ) as active_tracks
          where active_tracks.track_count > 0
          group by albums.library_id, albums.id, albums.album_key, albums.title,
                   artists.name, albums.release_year, active_tracks.track_count
        ),
        invalid_lineage as (
          select coalesce(bool_or(lineage.cycle_detected), false)
                 or exists (
                   select 1
                   from lineage as boundary
                   join library.local_album_identity_transitions as next_transition
                     on next_transition.library_id = boundary.library_id
                    and next_transition.predecessor_album_id = boundary.album_id
                    and next_transition.predecessor_album_key = boundary.album_key
                   where boundary.depth = 16
                     and boundary.cycle_detected is false
                 ) as invalid
          from lineage
        )
        select
          live_candidates.album_id,
          live_candidates.album_key,
          live_candidates.title,
          live_candidates.album_artist,
          live_candidates.release_year,
          live_candidates.depth,
          invalid_lineage.invalid as cycle_detected,
          coalesce(path_matches.matched_path_count, 0) as matched_path_count,
          cardinality(%(track_paths)s::text[]) as requested_path_count,
          live_candidates.track_count,
          live_candidates.matched_by_id,
          live_candidates.matched_by_key,
          (cardinality(%(track_paths)s::text[]) > 0
           and (select sum(matched_path_count) from path_matches)
               = cardinality(%(track_paths)s::text[])) as path_set_complete
        from live_candidates
        cross join invalid_lineage
        left join path_matches on path_matches.album_id = live_candidates.album_id

        union all

        select null, null, null, null, null, 16, true, 0,
               cardinality(%(track_paths)s::text[]), null, false, false, false
        from invalid_lineage
        where invalid_lineage.invalid is true;
    """
