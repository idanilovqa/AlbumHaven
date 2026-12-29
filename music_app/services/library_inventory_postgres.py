from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any, TypeVar

from music_app.services.album_local_membership import physical_album_folder_display_sql, physical_album_folder_sql
from music_app.services.postgres_connections import leased_connection as _leased_connection


try:  # pragma: no cover - exercised only when the optional runtime driver exists.
    import psycopg
except ImportError:  # pragma: no cover - keeps the module importable without psycopg.
    psycopg = None


_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
DEFAULT_NON_ALBUM_CANDIDATE_LIMIT = 1000
MAX_NON_ALBUM_CANDIDATE_LIMIT = 5000
_Read = TypeVar("_Read")


def local_inventory_identity_key(value: object) -> str:
    """Return the durable Phase 6 identity key without rewriting display text."""
    return " ".join(str(value or "").strip().casefold().split())


def is_library_inventory_postgres_available(config: dict[str, object] | None) -> bool:
    if not isinstance(config, dict):
        return False
    database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
    return bool(database_url) and psycopg is not None and callable(getattr(psycopg, "connect", None))


class PostgresLibraryInventoryRepository:
    def __init__(
        self,
        config: dict[str, object],
        *,
        connect: Callable[[str], Any] | None = None,
    ) -> None:
        self._database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
        self._connect = connect or _connect

    def load_support_state(self, *, connection: Any | None = None) -> dict[str, object]:
        """Load version support state in one snapshot-safe, non-multiplying query."""
        if connection is None:
            with self._connect_to_database() as owned_connection:
                cursor = owned_connection.execute(_support_state_sql(), {})
                row = cursor.fetchone()
        else:
            cursor = connection.execute(_support_state_sql(), {})
            row = cursor.fetchone()
        payload = _row_mapping(
            row,
            ("ignored_version_keys", "manual_version_links"),
        )
        ignored_version_keys = sorted(
            str(value)
            for value in (payload.get("ignored_version_keys") or [])
            if str(value or "").strip()
        )
        manual_version_links = payload.get("manual_version_links")
        if not isinstance(manual_version_links, Mapping):
            manual_version_links = {}
        return {
            "ignored_version_keys": ignored_version_keys,
            "manual_version_links": {
                str(child_key): str(manual_version_links[child_key])
                for child_key in sorted(manual_version_links, key=lambda value: str(value))
            },
        }

    def load_non_album_candidates(
        self,
        *,
        track_ids: Iterable[object] | None = None,
        private_paths: Iterable[object] | None = None,
        artist_names: Iterable[object] | None = None,
        query_terms: Iterable[object] | None = None,
        limit: object = DEFAULT_NON_ALBUM_CANDIDATE_LIMIT,
        connection: Any | None = None,
        unassigned_only: bool = False,
        membership_problems_only: bool = False,
        membership_group_ids: Iterable[object] | None = None,
        all_roots: bool = False,
        unlimited: bool = False,
        membership_folders: Iterable[tuple[int, str]] | None = None,
    ) -> list[dict[str, object]]:
        """Load bounded raw inventory candidates without shaping browse payloads.

        ``all_roots`` and ``unlimited`` are for the Loose Tracks store only: it keeps every root's candidates,
        uncapped, and applies root activity and the cap when it is read (case 64). ``membership_folders``
        names loose groups by (root id, physical parent folder), the columns of 0294's index (case 55)."""
        normalized_track_ids = sorted(
            {
                int(track_id)
                for track_id in (track_ids or ())
                if str(track_id or "").strip() and int(track_id) > 0
            }
        )
        normalized_private_paths = sorted(
            {
                str(private_path).strip()
                for private_path in (private_paths or ())
                if str(private_path or "").strip()
            }
        )
        normalized_artist_names = sorted(
            {
                str(artist_name).strip().lower()
                for artist_name in (artist_names or ())
                if str(artist_name or "").strip()
            }
        )
        normalized_query_terms = sorted(
            {
                str(term).strip().lower()
                for term in (query_terms or ())
                if str(term or "").strip()
            }
        )
        normalized_membership_group_ids = sorted({
            str(group_id or "")
            for group_id in (membership_group_ids or ())
            if str(group_id or "")
        })
        folders = sorted({(int(root_id), str(folder)) for root_id, folder in (membership_folders or ()) if folder})
        bounded_limit = max(1, min(int(limit), MAX_NON_ALBUM_CANDIDATE_LIMIT))
        params = {
            "track_ids": normalized_track_ids,
            "track_id_count": len(normalized_track_ids),
            "private_paths": normalized_private_paths,
            "private_path_count": len(normalized_private_paths),
            "membership_group_ids": normalized_membership_group_ids,
            "limit": bounded_limit,
        }
        if normalized_artist_names:
            params.update({
                "artist_names": normalized_artist_names,
                "artist_path_patterns": [f"%{name}%" for name in normalized_artist_names],
            })
        if normalized_query_terms:
            params["query_patterns"] = [f"%{term}%" for term in normalized_query_terms]
        if folders:
            params.update(membership_folder_roots=[root_id for root_id, _folder in folders],
                          membership_folder_parents=[folder for _root_id, folder in folders])
        # Membership-problem and group loads keep their own scoped branches.
        keyed_tracks = bool(normalized_track_ids) and not (
            membership_problems_only or normalized_membership_group_ids or folders)
        sql = _non_album_candidates_sql(
            unassigned_only=unassigned_only,
            membership_problems_only=membership_problems_only,
            membership_groups=bool(normalized_membership_group_ids),
            filter_artists=bool(normalized_artist_names),
            filter_query=bool(normalized_query_terms),
            all_roots=all_roots,
            unlimited=unlimited,
            membership_folders=bool(folders),
            keyed_tracks=keyed_tracks,
        )

        def fetch(active_connection: Any) -> list[dict[str, object]]:
            if not keyed_tracks:
                return [dict(_row_mapping(row)) for row in active_connection.execute(sql, params).fetchall()]
            # A keyed batch reaches each library table by primary key from its own rows. With a small table's
            # statistics the planner scanned the whole table once per batch row instead (a read that grows with
            # the library), so sequential scans are off for this one statement, as for the keyed problematic reads.
            return read_without_sequential_scans(active_connection, lambda: [
                dict(_row_mapping(row)) for row in active_connection.execute(sql, params).fetchall()
            ])

        if connection is None:
            with self._connect_to_database() as owned_connection:
                return fetch(owned_connection)
        return fetch(connection)

    def load_non_album_candidate_track_ids(self, *, connection: Any, after: int, limit: int) -> list[int]:
        """Case 64's one-time build: the next ``limit`` candidate track ids after ``after``, in id order."""
        rows = connection.execute(
            _non_album_candidate_track_ids_sql(count=False),
            {"after": int(after), "limit": int(limit), "track_id_count": 0, "track_ids": []},
        ).fetchall()
        return [int(_row_mapping(row, ("track_id",))["track_id"]) for row in rows]

    def count_non_album_candidate_tracks(self, *, connection: Any) -> int:
        """Case 64's one-time build: how many tracks it reads, for the page's percent."""
        row = connection.execute(
            _non_album_candidate_track_ids_sql(count=True), {"track_id_count": 0, "track_ids": []},
        ).fetchone()
        return int(_row_mapping(row, ("candidate_tracks",))["candidate_tracks"])

    def load_membership_problem_group_headers(
        self,
        *,
        limit: int | None,
        connection: Any,
        private_paths: Iterable[object] | None = None,
        after: tuple[str, str, str, str] | None = None,
    ) -> list[dict[str, object]]:
        normalized_private_paths = sorted({
            str(path or "").strip()
            for path in (private_paths or ())
            if str(path or "").strip()
        })
        cursor = connection.execute(
            _membership_problem_group_headers_sql(
                bounded=limit is not None,
                targeted=bool(normalized_private_paths),
                after=after is not None,
            ),
            {
                **(
                    {"limit": max(1, min(int(limit), MAX_NON_ALBUM_CANDIDATE_LIMIT))}
                    if limit is not None
                    else {}
                ),
                "private_paths": normalized_private_paths,
                "after_name": (after or ("", "", "", ""))[0],
                "after_artist": (after or ("", "", "", ""))[1],
            },
        )
        return [dict(_row_mapping(row)) for row in cursor.fetchall()]

    def _connect_to_database(self) -> Any:
        if not self._database_url:
            raise RuntimeError(
                "ALBUM_HAVEN_APP_DATABASE_URL is required for Postgres library inventory."
            )
        return self._connect(self._database_url)


def read_without_sequential_scans(connection: Any, read: Callable[[], _Read], *, reset: bool = True) -> _Read:
    """Run ``read`` with sequential scans off for its own statements: the planner setting is reset once it
    succeeds, so the transaction's later reads plan as usual. A failed statement aborts the transaction, whose
    rollback undoes the SET LOCAL; a reset sent into it would only replace the original error with its own.
    Without ``reset`` the setting holds to the end of the transaction, for a caller whose later reads are keyed
    and whose statement budget has no room for the reset."""
    connection.execute("SET LOCAL enable_seqscan = off")
    result = read()
    if reset:
        connection.execute("SET LOCAL enable_seqscan TO DEFAULT")
    return result


def _connect(database_url: str) -> Any:
    return _leased_connection(database_url)


def _row_mapping(
    row: object,
    columns: tuple[str, ...] = (),
) -> Mapping[str, object]:
    if isinstance(row, Mapping):
        return row
    if isinstance(row, (tuple, list)):
        return dict(zip(columns, row, strict=False))
    return {}


# 0310's partial index (local_track_files_active_scanned_loose_exception_idx) holds exactly this predicate.
_NON_ALBUM_SCANNED_EXCEPTION_PREDICATE = (
    "lower(btrim(coalesce(library.local_track_files.metadata #>> '{scan_cache,file_entry,exception_type}', '')))"
    " in ('interview', 'non-album rarity', 'non album rarity', 'custom collection')"
)


def _non_album_value_predicate_sql(value_expression: str) -> str:
    normalized_value = f"lower(btrim({value_expression}))"
    return f"""(
      {normalized_value} in (
        '', 'unknown', 'unknown artist', 'unknown album', 'none', 'null'
      )
      or {normalized_value} ~ '^[!\\-\\s\\[\\(]*non[\\s\\-_]*album(?:\\y.*)?$'
    )"""


def _non_album_eligibility_branch_sqls(
    *, selected: str = "library.local_track_files.id as track_file_id", tail: str = "",
) -> list[str]:
    """The loader's unkeyed eligibility branches after its membership-problem branch: files whose stored album
    is empty or a loose value (0045's index), files scanned as an exception (0310's index), and files an
    exception override names. Each branch is served by its own index or the small override table. Each selects
    ``selected`` and ends with ``tail``, appended to its last condition."""
    stored_non_album_predicate = _non_album_value_predicate_sql(
        "coalesce(library.local_track_files.scan_file_album, '')")
    return [f"""
          select {selected}
          from library.local_tracks
          join bootstrap_context
            on bootstrap_context.library_id = library.local_tracks.library_id
          join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id
          where library.local_track_files.scan_cache_stale is false
            and (%(track_id_count)s = 0 or library.local_tracks.id = any(%(track_ids)s::bigint[]))
            and {stored_non_album_predicate}{tail}
""", f"""
          select {selected}
          from library.local_tracks
          join bootstrap_context
            on bootstrap_context.library_id = library.local_tracks.library_id
          join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id
          where library.local_track_files.scan_cache_stale is false
            and (%(track_id_count)s = 0 or library.local_tracks.id = any(%(track_ids)s::bigint[]))
            and {_NON_ALBUM_SCANNED_EXCEPTION_PREDICATE}{tail}
""", f"""
          select {selected}
          from library.exception_overrides
          join bootstrap_context
            on bootstrap_context.library_id = library.exception_overrides.library_id
          join library.local_track_files
            on library.local_track_files.private_path = library.exception_overrides.track_key
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
           and library.local_tracks.library_id = library.exception_overrides.library_id{tail}
""", f"""
          select {selected}
          from library.exception_overrides
          join bootstrap_context
            on bootstrap_context.library_id = library.exception_overrides.library_id
          join library.local_tracks
            on library.local_tracks.id = library.exception_overrides.track_id
           and library.local_tracks.library_id = library.exception_overrides.library_id
          join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id{tail}
"""]


def _non_album_eligibility_branches_sql() -> str:
    return "".join(f"\n          union\n{branch}" for branch in _non_album_eligibility_branch_sqls())


def _non_album_candidate_track_ids_sql(*, count: bool) -> str:
    """Case 64's one-time build: the tracks that hold a possible loose-track file in any root, found through
    the loader's own eligibility branches (each by its candidate index), never by reading every track. The
    loader's candidate predicate then decides, per batch, which of them are loose.

    A page is each branch's first ``%(limit)s`` distinct tracks after ``%(after)s``, read in id order from its
    own index, then the first ``%(limit)s`` of their union: a page never reads the tracks after it."""
    membership_branch = """
          select {selected}
          from library.local_track_files files
          join library.library_roots roots on roots.id = files.library_root_id
          join bootstrap_context on bootstrap_context.library_id = roots.library_id
          where files.scan_cache_stale is false
            and nullif(files.metadata #>> '{{scan_cache,file_entry,local_album_membership_problem}}', '') is not null{tail}
"""
    page = """
            and {track_id} > %(after)s
          order by {track_id}
          limit %(limit)s"""
    # Distinct per branch: a track with several files takes one of its branch's places.
    distinct = "" if count else "distinct "
    branches = [
        membership_branch.format(
            selected=f"{distinct}files.track_id", tail="" if count else page.format(track_id="files.track_id"),
        ),
        *_non_album_eligibility_branch_sqls(
            selected=f"{distinct}library.local_track_files.track_id",
            tail="" if count else page.format(track_id="library.local_track_files.track_id"),
        ),
    ]
    union = "\n          union\n".join(branches if count else (f"({branch})" for branch in branches))
    selected = "count(distinct track_id) as candidate_tracks" if count else "track_id"
    paging = "" if count else """
        order by track_id
        limit %(limit)s"""
    return f"""
        with bootstrap_context as (
          {_bootstrap_context_sql()}
        ),
        candidate_tracks(track_id) as ({union}
        )
        select {selected}
        from candidate_tracks{paging}
    """


def _bootstrap_context_sql() -> str:
    return """
        select
          library.libraries.id as library_id,
          app.bootstrap_owners.account_id as account_id
        from app.bootstrap_owners
        join library.libraries
          on library.libraries.owner_account_id = app.bootstrap_owners.account_id
         and library.libraries.name = 'Local Library'
         and library.libraries.library_kind = 'local'
        where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
        limit 1
    """


def _membership_problem_folder_sql(path_expression: str) -> str:
    return physical_album_folder_sql(path_expression)


def _membership_problem_group_identity_sql(
    root_expression: str,
    path_expression: str,
) -> str:
    folder = _membership_problem_folder_sql(path_expression)
    return f"""btrim({root_expression}::text) || chr(1) || {folder}"""


def _membership_problem_group_headers_sql(
    *,
    bounded: bool = True,
    targeted: bool = False,
    after: bool = False,
) -> str:
    folder = _membership_problem_folder_sql("files.private_path")
    group_identity = _membership_problem_group_identity_sql(
        "roots.id",
        "files.private_path",
    )
    row_order = """
      coalesce(nullif(artists.sort_name, ''), artists.name, ''),
      tracks.title,
      files.private_path,
      files.id
    """
    targeted_scope = f"""
            and {group_identity} in (
              select distinct {_membership_problem_group_identity_sql("seed_roots.id", "seed_files.private_path")}
              from library.local_track_files seed_files
              join library.library_roots seed_roots
                on seed_roots.id = seed_files.library_root_id
               and seed_roots.is_active is true
              where seed_files.private_path = any(%(private_paths)s::text[])
                and seed_files.scan_cache_stale is false
            )
    """ if targeted else ""
    after_scope = "" if not after else """
        where (
          lower('Loose Tracks' collate "und-x-icu") collate "C",
          lower(coalesce(album_artist, '') collate "und-x-icu") collate "C"
        ) >= (
          %(after_name)s collate "C", %(after_artist)s collate "C"
        )
    """
    return f"""
        with bootstrap_context as (
          {_bootstrap_context_sql()}
        ), grouped as (
          select
            {group_identity} as group_id,
            min(roots.id::text) as root_id,
            min({folder}) as folder_path,
            (array_agg(
              coalesce(
                nullif(files.metadata #>> '{{scan_cache,file_entry,album_artist}}', ''),
                nullif(files.metadata #>> '{{scan_cache,file_entry,artist}}', ''),
                artists.name,
                'Unknown Artist'
              ) order by {row_order}
            ))[1] as album_artist,
            (array_agg(
              files.metadata #>> '{{scan_cache,file_entry,year}}'
              order by {row_order}
            ))[1] as year
          from library.local_track_files files
          join library.local_tracks tracks on tracks.id = files.track_id
          join library.library_roots roots
            on roots.id = files.library_root_id
           and roots.library_id = tracks.library_id
           and roots.is_active is true
          join bootstrap_context on bootstrap_context.library_id = tracks.library_id
          left join library.local_artists artists
            on artists.id = tracks.artist_id
           and artists.library_id = tracks.library_id
          left join lateral (
            select overrides.override_payload
            from library.exception_overrides overrides
            where overrides.library_id = tracks.library_id
              and (overrides.track_key = files.private_path or overrides.track_id = tracks.id)
            order by
              case when overrides.track_key = files.private_path then 0 else 1 end,
              overrides.updated_at desc,
              overrides.id desc
            limit 1
          ) exception_override on true
          where files.scan_cache_stale is false
            and tracks.album_id is null
            and nullif(
              files.metadata #>> '{{scan_cache,file_entry,local_album_membership_problem}}',
              ''
            ) is not null
            and lower(btrim(coalesce(
              case when exception_override.override_payload ? 'exception_type'
                then exception_override.override_payload ->> 'exception_type'
                else files.metadata #>> '{{scan_cache,file_entry,exception_type}}' end,
              ''
            ))) = ''
            {targeted_scope}
          group by {group_identity}
        )
        select group_id, root_id, folder_path, album_artist, year
        from grouped
        {after_scope}
        order by
          lower(coalesce(album_artist, '') collate "und-x-icu") collate "C",
          coalesce(year, '') collate "C"
        {"fetch first %(limit)s rows with ties" if bounded else ""};
    """


def _support_state_sql() -> str:
    return f"""
        with bootstrap_context as (
          {_bootstrap_context_sql()}
        ),
        ignored_version_state as (
          select coalesce(
            array_agg(library.ignored_versions.version_key order by library.ignored_versions.version_key),
            array[]::text[]
          ) as ignored_version_keys
          from library.ignored_versions
          join bootstrap_context
            on bootstrap_context.library_id = library.ignored_versions.library_id
        ),
        manual_version_state as (
          select coalesce(
            jsonb_object_agg(
              library.manual_versions.child_key,
              library.manual_versions.parent_key
              order by library.manual_versions.child_key
            ),
            '{{}}'::jsonb
          ) as manual_version_links
          from library.manual_versions
          join bootstrap_context
            on bootstrap_context.library_id = library.manual_versions.library_id
        )
        select
          (select ignored_version_keys from ignored_version_state) as ignored_version_keys,
          (select manual_version_links from manual_version_state) as manual_version_links;
    """


def _non_album_candidates_sql(
    *,
    unassigned_only: bool = False,
    membership_problems_only: bool = False,
    membership_groups: bool = False,
    filter_artists: bool = False,
    filter_query: bool = False,
    all_roots: bool = False,
    unlimited: bool = False,
    membership_folders: bool = False,
    keyed_tracks: bool = False,
) -> str:
    active_root = "" if all_roots else " and {table}.is_active is true"
    # The main select names its relations by these aliases; a batch reaches them by primary key (main_from).
    batch = membership_folders or keyed_tracks
    tracks, files, artists, albums, roots = (
        ("batch_tracks", "batch_track_files", "batch_artists", "batch_albums", "batch_roots") if batch
        else ("library.local_tracks", "library.local_track_files", "library.local_artists", "library.local_albums",
              "library.library_roots")
    )
    artist_scope = f"""
        and (
            lower(btrim(coalesce({artists}.name, ''))) = any(%(artist_names)s::text[])
            or lower(btrim(coalesce({tracks}.metadata ->> 'artist', ''))) = any(%(artist_names)s::text[])
            or lower(btrim(coalesce({tracks}.metadata ->> 'album_artist', ''))) = any(%(artist_names)s::text[])
            or lower(coalesce({tracks}.metadata -> 'artists', '[]'::jsonb)::text) like any(%(artist_path_patterns)s::text[])
            or lower(btrim(coalesce({files}.metadata #>> '{{scan_cache,file_entry,artist}}', ''))) = any(%(artist_names)s::text[])
            or lower(btrim(coalesce({files}.metadata #>> '{{scan_cache,file_entry,album_artist}}', ''))) = any(%(artist_names)s::text[])
            or lower(coalesce({files}.metadata #> '{{scan_cache,file_entry,artists}}', '[]'::jsonb)::text) like any(%(artist_path_patterns)s::text[])
            or lower(active_track_files.private_path) like any(%(artist_path_patterns)s::text[])
        )
    """ if filter_artists else ""
    query_scope = f"""
        and not exists (
            select 1
            from unnest(%(query_patterns)s::text[]) as query_pattern(pattern)
            where lower(concat_ws(
                ' ',
                {tracks}.title,
                {tracks}.metadata ->> 'artist',
                {tracks}.metadata -> 'artists',
                {tracks}.metadata ->> 'album_artist',
                {tracks}.metadata ->> 'album',
                {artists}.name,
                {albums}.title,
                regexp_replace(
                    coalesce({files}.relative_path, active_track_files.private_path, ''),
                    '^.*[\\\\/]',
                    ''
                ),
                {files}.metadata #> '{{scan_cache,file_entry,artists}}'
            )) not like query_pattern.pattern
        )
    """ if filter_query else ""
    candidate_scope = (
        f"""(
          nullif({files}.metadata #>>
            '{{scan_cache,file_entry,local_album_membership_problem}}', '') is not null
          and lower(btrim(coalesce(
            case when exception_override.override_payload ? 'exception_type'
              then exception_override.override_payload ->> 'exception_type'
              else {files}.metadata #>> '{{scan_cache,file_entry,exception_type}}' end,
            ''
          ))) = ''
        )"""
        if membership_problems_only
        # Case 64: the one predicate the Loose Tracks store's triggers also call (migration 0295).
        else f"""library.loose_track_qualifies(
          {files}.scan_file_album,
          {tracks}.metadata ->> 'album',
          {albums}.title,
          {files}.metadata,
          exception_override.exception_type,
          exception_override.override_payload
        )"""
    )
    membership_track_join = """
          cross join lateral (
            select keyed_tracks.id, keyed_tracks.library_id, keyed_tracks.album_id
            from library.local_tracks keyed_tracks
            where keyed_tracks.id = files.track_id
            -- Fence, not redundant: offset 0 stops subquery pull-up, so each found file reaches its track by the
            -- primary key whatever the statistics; joined freely, the planner read every track of the library
            -- per folder through an index on library_id.
            offset 0
          ) membership_tracks
    """ if membership_problems_only and unassigned_only and membership_folders else """
          join library.local_tracks membership_tracks
            on membership_tracks.id = files.track_id
           and membership_tracks.library_id = roots.library_id
    """ if membership_problems_only and unassigned_only else ""
    membership_unassigned_scope = (
        # The library check applies to the one track found, outside the fence: it can never drive the lookup.
        "and membership_tracks.library_id = roots.library_id\n            and membership_tracks.album_id is null"
        if membership_problems_only and unassigned_only and membership_folders
        else "and membership_tracks.album_id is null"
        if membership_problems_only and unassigned_only
        else ""
    )
    membership_group_scope = f"""
            and {_membership_problem_group_identity_sql("roots.id", "files.private_path")}
              = any(%(membership_group_ids)s::text[])
    """ if membership_groups else ""
    # Case 55: a drain names its groups by 0294's index columns, never the path expression. Each folder is one
    # lookup in 0294's partial index (local_track_files_loose_group_idx), whatever the statistics say: right
    # after a bulk add, with no ANALYZE, an IN over the folders was planned as a nested loop over every track
    # of the root, with the folder match as a late join filter (over 120 s for a 500-folder batch).
    # The batch's folders, materialized so the planner works from their exact count.
    membership_folder_list = """
        membership_folder_list as materialized (
          select folder.root_id, folder.parent
          from unnest(%(membership_folder_roots)s::bigint[], %(membership_folder_parents)s::text[])
            as folder(root_id, parent)
        ),""" if membership_folders else ""
    membership_files = """(
            select folder_files.id, folder_files.track_id, folder_files.library_root_id, folder_files.private_path
            from membership_folder_list folder
            cross join lateral (
              select folder_files.id, folder_files.track_id, folder_files.library_root_id, folder_files.private_path
              from library.local_track_files folder_files
              where folder_files.library_root_id = folder.root_id
                and folder_files.scan_physical_parent = folder.parent
                and folder_files.scan_cache_stale is false
                and nullif(folder_files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '')
                  is not null
              -- Fence, not redundant: offset 0 stops subquery pull-up, so this lookup stays a parameterized
              -- probe of local_track_files_loose_group_idx per folder whatever the statistics; flattened, the
              -- planner may join the whole table instead.
              offset 0
            ) folder_files
          ) files""" if membership_folders else "library.local_track_files files"
    # The folder lookup above already holds 0294's partial predicate.
    membership_file_predicate = "" if membership_folders else "files.scan_cache_stale is false\n            and "
    membership_problem_predicate = "" if membership_folders else (
        "and nullif(files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', '') is not null"
    )
    # A batch's override ranking runs once, over the batch's own files only (materialized, each file's overrides
    # looked up by its key); otherwise it was re-run per outer row of the main join.
    # A keyed load (case 64: the Loose Tracks drain; a search's cached ids) is a batch like a folder batch:
    # each of its files reaches its rows by primary key, so its reads follow the batch, never the library.
    batch_materialized = "materialized " if batch else ""
    # The keyed tracks' probe already returned these columns, so their files are not looked up a second time.
    active_track_files = """
          select
            eligible_track_file_ids.track_file_id as id,
            eligible_track_file_ids.track_id,
            eligible_track_file_ids.private_path,
            eligible_track_file_ids.library_root_id
          from eligible_track_file_ids
          where %(private_path_count)s = 0
            or eligible_track_file_ids.private_path = any(%(private_paths)s::text[])
        """ if keyed_tracks else """
          select
            batch_file.id,
            batch_file.track_id,
            batch_file.private_path,
            batch_file.library_root_id
          from eligible_track_file_ids
          cross join lateral (
            select files.id, files.track_id, files.private_path, files.library_root_id, files.scan_cache_stale
            from library.local_track_files files
            where files.id = eligible_track_file_ids.track_file_id
            -- Fence, not redundant: offset 0 stops subquery pull-up, so each batch file is one primary-key
            -- probe whatever the statistics.
            offset 0
          ) batch_file
          where batch_file.scan_cache_stale is false
            and (
              %(private_path_count)s = 0
              or batch_file.private_path = any(%(private_paths)s::text[])
            )
        """ if batch else """
          select
            library.local_track_files.id,
            library.local_track_files.track_id,
            library.local_track_files.private_path,
            library.local_track_files.library_root_id
          from library.local_track_files
          join eligible_track_file_ids
            on eligible_track_file_ids.track_file_id = library.local_track_files.id
          where library.local_track_files.scan_cache_stale is false
            and (
              %(private_path_count)s = 0
              or library.local_track_files.private_path = any(%(private_paths)s::text[])
            )
        """
    # A batch's overrides are read once per statement, inside a materialized CTE that nothing outer can re-run
    # (case 55): per folder or per file they ran once per loop.
    batch_override_ctes = """
        batch_keys as materialized (
          select distinct active_track_files.private_path, active_track_files.track_id
          from active_track_files
        ),
        -- The batch's overrides, read once per branch (6.5): each branch is one scan of exception_overrides
        -- keyed by the whole batch as an array, so it has no outer row to repeat for. A join to the keys was
        -- planned as a nested loop inside this CTE (a Seq Scan, or index probes, per key). The array is one
        -- drain batch at most (BACKFILL_BATCH keys). The keys are the rows' own track_key and track_id, which
        -- exception_candidates matches to the batch's files.
        override_hits as materialized (
          select overrides.track_key as key_path, null::bigint as key_track_id,
            overrides.id, overrides.track_key, overrides.override_payload, overrides.updated_at,
            0 as match_priority
          from library.exception_overrides overrides
          -- (library_id, track_key) together: the Index Cond of exception_overrides_library_track_key_idx.
          where overrides.library_id = (select bootstrap_context.library_id from bootstrap_context)
            and overrides.track_key = any(array(select batch_keys.private_path from batch_keys))

          union all

          select null::text as key_path, overrides.track_id as key_track_id,
            overrides.id, overrides.track_key, overrides.override_payload, overrides.updated_at,
            1 as match_priority
          from library.exception_overrides overrides
          where overrides.track_id = any(array(select batch_keys.track_id from batch_keys))
            -- The "+ 0" is deliberate, not redundant: it is what keeps library_id_idx from driving this scan.
            -- An expression on the column cannot use that index, so the library check stays a filter on the
            -- rows track_id_idx finds; without statistics library_id_idx tied with track_id_idx and read every
            -- override of the library. Do not simplify it away.
            and overrides.library_id + 0 = (select bootstrap_context.library_id from bootstrap_context)
        ),
        """ if batch else ""
    exception_candidates = """
          -- The batch's override hits (materialized above, once per statement) joined to its files: both sides
          -- are stored, so this join can be hashed and nothing here reads exception_overrides again.
          select
            active_track_files.id as track_file_id,
            override_hits.id,
            override_hits.track_key,
            override_hits.override_payload,
            override_hits.updated_at,
            override_hits.match_priority
          from override_hits
          join active_track_files
            on active_track_files.private_path = override_hits.key_path
          where override_hits.match_priority = 0

          union all

          select
            active_track_files.id as track_file_id,
            override_hits.id,
            override_hits.track_key,
            override_hits.override_payload,
            override_hits.updated_at,
            override_hits.match_priority
          from override_hits
          join active_track_files
            on active_track_files.track_id = override_hits.key_track_id
          where override_hits.match_priority = 1
        """ if batch else """
          select
            active_track_files.id as track_file_id,
            library.exception_overrides.id,
            library.exception_overrides.track_key,
            library.exception_overrides.override_payload,
            library.exception_overrides.updated_at,
            0 as match_priority
          from library.exception_overrides
          join bootstrap_context
            on bootstrap_context.library_id = library.exception_overrides.library_id
          join active_track_files
            on active_track_files.private_path = library.exception_overrides.track_key
          join library.local_tracks
            on library.local_tracks.id = active_track_files.track_id
           and library.local_tracks.library_id = library.exception_overrides.library_id

          union all

          select
            active_track_files.id as track_file_id,
            library.exception_overrides.id,
            library.exception_overrides.track_key,
            library.exception_overrides.override_payload,
            library.exception_overrides.updated_at,
            1 as match_priority
          from library.exception_overrides
          join bootstrap_context
            on bootstrap_context.library_id = library.exception_overrides.library_id
          join library.local_tracks
            on library.local_tracks.id = library.exception_overrides.track_id
           and library.local_tracks.library_id = library.exception_overrides.library_id
          join active_track_files
            on active_track_files.track_id = library.local_tracks.id
        """
    limit_clause = "" if membership_groups or membership_folders or unlimited else "limit %(limit)s"
    other_eligibility_branches = "" if membership_problems_only else _non_album_eligibility_branches_sql()
    eligible_track_file_ids = """
          -- The keyed tracks' own files, one probe of local_track_files_track_id_idx per track. The unkeyed
          -- branches reach their files through the library's indexes, so a keyed drain read every track,
          -- artist and file of the library; the main select's candidate predicate decides which are loose.
          select keyed_files.id as track_file_id, keyed_files.track_id, keyed_files.private_path,
            keyed_files.library_root_id
          from unnest(%(track_ids)s::bigint[]) as keyed(track_id)
          cross join lateral (
            select files.id, files.track_id, files.private_path, files.library_root_id
            from library.local_track_files files
            where files.track_id = keyed.track_id and files.scan_cache_stale is false
            -- Fence, not redundant: offset 0 keeps each track one index probe whatever the statistics.
            offset 0
          ) keyed_files""" if keyed_tracks else f"""          -- Scan-published membership problems, scoped like the branches below:
          -- a materialized whole-library CTE read every file's metadata (1.05 s
          -- at 162k files) even when a search passed the cached track ids.
          select files.id as track_file_id
          from {membership_files}
          join library.library_roots roots on roots.id = files.library_root_id{active_root.format(table="roots")}
          join bootstrap_context on bootstrap_context.library_id = roots.library_id
          {membership_track_join}
          where {membership_file_predicate}(%(track_id_count)s = 0 or files.track_id = any(%(track_ids)s::bigint[]))
            {membership_problem_predicate}
            {membership_unassigned_scope}
            {membership_group_scope}
            {""}
          {other_eligibility_branches}"""
    # A batch's main select (case 55) starts from its own files and reaches each relation from that row by its
    # primary key, so rows read are the batch's size times a constant. Fence, not redundant: each offset 0 stops
    # subquery pull-up, so every lookup stays a per-row probe whatever the statistics; joined freely, the
    # planner read whole tables.
    main_from = f"""        from active_track_files
        cross join bootstrap_context
        join lateral (
          select tracks.* from library.local_tracks tracks where tracks.id = active_track_files.track_id offset 0
        ) batch_tracks
          on batch_tracks.library_id = bootstrap_context.library_id
        cross join lateral (
          select files.* from library.local_track_files files where files.id = active_track_files.id offset 0
        ) batch_track_files
        left join lateral (
          select artists.* from library.local_artists artists where artists.id = batch_tracks.artist_id offset 0
        ) batch_artists
          on batch_artists.library_id = batch_tracks.library_id
        left join lateral (
          select albums.* from library.local_albums albums where albums.id = batch_tracks.album_id offset 0
        ) batch_albums
          on batch_albums.library_id = batch_tracks.library_id
        join lateral (
          select roots.* from library.library_roots roots
          where roots.id = active_track_files.library_root_id offset 0
        ) batch_roots
          on batch_roots.library_id = batch_tracks.library_id{active_root.format(table="batch_roots")}
""" if batch else f"""        from library.local_tracks
        join bootstrap_context
          on bootstrap_context.library_id = library.local_tracks.library_id
        join active_track_files
          on active_track_files.track_id = library.local_tracks.id
        join library.local_track_files
          on library.local_track_files.id = active_track_files.id
        left join library.local_artists
          on library.local_artists.id = library.local_tracks.artist_id
         and library.local_artists.library_id = library.local_tracks.library_id
        left join library.local_albums
          on library.local_albums.id = library.local_tracks.album_id
         and library.local_albums.library_id = library.local_tracks.library_id
        join library.library_roots
          on library.library_roots.id = active_track_files.library_root_id
         and library.library_roots.library_id = library.local_tracks.library_id{active_root.format(table="library.library_roots")}
"""
    sql = f"""
        with bootstrap_context as (
          {_bootstrap_context_sql()}
        ),{membership_folder_list}
        eligible_track_file_ids as (
{eligible_track_file_ids}
        ),
        active_track_files as {batch_materialized}({active_track_files}),
        {batch_override_ctes}exception_candidates as {batch_materialized}({exception_candidates}),
        ranked_exception_overrides as {batch_materialized}(
          select
            exception_candidates.*,
            row_number() over (
              partition by exception_candidates.track_file_id
              order by
                exception_candidates.match_priority,
                exception_candidates.updated_at desc,
                exception_candidates.id desc
            ) as match_rank
          from exception_candidates
        ),
        -- The listed tracks' scrobble counts and the owner's track preference (Loose Tracks pages show both),
        -- keyed by the candidate files' own tracks, so the read follows the candidates, never the library.
        active_tracks as (
          select distinct track_id from active_track_files
        ),
        active_track_keys as (
          select distinct local_tracks.id as track_id, local_tracks.track_key
          from active_tracks
          cross join lateral (
            select tracks.id, tracks.track_key from library.local_tracks tracks
            where tracks.id = active_tracks.track_id
            offset 0
          ) local_tracks
        ),
        legacy_scrobble_counts as (
          select
            active_track_keys.track_key,
            count(*)::int as scrobble_count
          from active_track_keys
          join bootstrap_context on true
          join integration.listen_history
            on integration.listen_history.library_id = bootstrap_context.library_id
           and integration.listen_history.account_id = bootstrap_context.account_id
           and integration.listen_history.track_key = active_track_keys.track_key
          where integration.listen_history.scrobble_status = 'scrobbled'
            and integration.listen_history.source_family in (
              'runtime_listen_history_adapter',
              'phase_6_json_file_backfill'
            )
          group by active_track_keys.track_key
        ),
        measured_scrobble_counts as (
          select
            active_track_keys.track_key,
            count(*)::int as scrobble_count
          from active_track_keys
          join bootstrap_context on true
          join integration.listen_history
            on integration.listen_history.library_id = bootstrap_context.library_id
           and integration.listen_history.account_id = bootstrap_context.account_id
           and integration.listen_history.track_id = active_track_keys.track_id
          where integration.listen_history.scrobble_status = 'scrobbled'
            and integration.listen_history.source_family = 'rendered_local_listen_session'
          group by active_track_keys.track_key
        ),
        track_scrobble_counts as (
          select
            source_counts.track_key,
            sum(source_counts.scrobble_count)::int as scrobble_count
          from (
            select track_key, scrobble_count from legacy_scrobble_counts
            union all
            select track_key, scrobble_count from measured_scrobble_counts
          ) source_counts
          group by source_counts.track_key
        )
        select
          {tracks}.id as track_id,
          {tracks}.track_key,
          {tracks}.title as track_title,
          {tracks}.disc_number,
          {tracks}.track_number,
          {tracks}.duration_seconds,
          {tracks}.metadata as track_metadata,
          {tracks}.metadata -> 'artist' as raw_track_artist,
          {tracks}.metadata -> 'year' as raw_track_year,
          {tracks}.metadata ->> 'album' as raw_track_album,
          {tracks}.metadata ->> 'album_artist' as raw_track_album_artist,
          {artists}.id as artist_id,
          {artists}.artist_key,
          {artists}.name as artist_name,
          {artists}.sort_name as artist_sort_name,
          {albums}.id as album_id,
          {albums}.album_key,
          {albums}.title as album_title,
          {albums}.release_year as album_release_year,
          {albums}.cover_path as album_cover_path,
          {albums}.metadata ->> 'album_artist' as raw_album_artist,
          {albums}.metadata -> 'edition' as album_edition,
          {albums}.metadata -> 'cover_revision' as album_cover_revision,
          active_track_files.id as track_file_id,
          active_track_files.private_path,
          {files}.file_volume_id || ':' || {files}.file_object_id as file_number,
          {files}.relative_path,
          {files}.file_size_bytes,
          {files}.modified_at,
          {files}.content_signature,
          {files}.metadata as track_file_metadata,
          ({files}.metadata #> '{{scan_cache,file_entry}}') || jsonb_build_object(
            -- album_local_membership.current_membership_label for a file of an album: the obsolete stored mixed-folder
            -- label is no label, so the file stays in its album. A file without an album keeps any label and stays
            -- listed (never vanishes); the payloads show the obsolete one as no reason.
            'local_album_membership_problem', case when {tracks}.album_id is not null
              then nullif(nullif({files}.metadata #>> '{{scan_cache,file_entry,local_album_membership_problem}}', ''),
                'Mixed album metadata in one folder')
              else nullif({files}.metadata #>> '{{scan_cache,file_entry,local_album_membership_problem}}', '') end
          ) as file_entry,
          {files}.metadata #>> '{{scan_cache,file_entry,album}}' as raw_file_album,
          {files}.metadata #>> '{{scan_cache,file_entry,album_artist}}' as raw_file_album_artist,
          {files}.metadata #>> '{{scan_cache,file_entry,artist}}' as raw_file_artist,
          {files}.metadata #>> '{{scan_cache,file_entry,title}}' as raw_file_title,
          {files}.metadata #>> '{{scan_cache,file_entry,library_root_category}}' as raw_file_category,
          {roots}.id as root_id,
          {_membership_problem_group_identity_sql(roots + ".id", "active_track_files.private_path")} as membership_group_id,
          -- The group is keyed by the folded folder; its card shows the folder as the path writes it.
          {physical_album_folder_display_sql("active_track_files.private_path")} as membership_group_folder,
          {roots}.root_path,
          {roots}.root_kind,
          coalesce(
            nullif({files}.metadata ->> 'library_root_category', ''),
            nullif(
              {files}.metadata #>> '{{scan_cache,file_entry,library_root_category}}',
              ''
            ),
            {roots}.root_kind
          ) as library_root_category,
          exception_override.id as exception_override_id,
          exception_override.track_key as exception_override_track_key,
          exception_override.override_payload as exception_override_payload,
          exception_override.exception_type,
            exception_override.override_payload ->> 'custom_collection_name'
                as custom_collection_name,
          coalesce(track_scrobble_counts.scrobble_count, 0) as track_scrobble_count,
          case
            when track_preference.track_key is null then null
            else jsonb_build_object(
              'rating', track_preference.rating,
              'love_tier', track_preference.love_tier
            )
          end as track_preference_overlay,
          {tracks}.metadata -> 'track_popularity' as track_popularity,
          coalesce(
            exception_override.override_payload ? 'exception_type',
            false
          ) as exception_override_present
{main_from}        left join track_scrobble_counts
          on track_scrobble_counts.track_key = {tracks}.track_key
        left join lateral (
          select preferences.track_key, preferences.rating, preferences.love_tier
          from app.track_preferences preferences
          where preferences.library_id = bootstrap_context.library_id
            and preferences.account_id = bootstrap_context.account_id
            and preferences.track_key = {tracks}.track_key
          -- Fence, not redundant: offset 0 keeps each candidate one keyed preference probe.
          offset 0
        ) track_preference on true
        left join (
          select
            ranked_exception_overrides.track_file_id,
            ranked_exception_overrides.id,
            ranked_exception_overrides.track_key,
            ranked_exception_overrides.override_payload,
            coalesce(
              nullif(btrim(ranked_exception_overrides.override_payload ->> 'exception_type'), ''),
              case
                when jsonb_typeof(ranked_exception_overrides.override_payload) = 'string'
                then nullif(btrim(ranked_exception_overrides.override_payload #>> '{{}}'), '')
              end
            ) as exception_type
          from ranked_exception_overrides
          where ranked_exception_overrides.match_rank = 1
        ) exception_override
          on exception_override.track_file_id = active_track_files.id
        where (
            %(track_id_count)s = 0
            or {tracks}.id = any(%(track_ids)s::bigint[])
        )
        {"and " + tracks + ".album_id is null" if unassigned_only else ""}
        {artist_scope}
        {query_scope}
        and ({candidate_scope})
        order by
          coalesce(nullif({artists}.sort_name, ''), {artists}.name, ''),
          {tracks}.title,
          active_track_files.private_path,
          active_track_files.id
        {limit_clause};
    """
    return sql
