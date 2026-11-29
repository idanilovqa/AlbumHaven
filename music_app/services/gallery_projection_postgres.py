"""Derived root membership; source data and the browse selector stay authoritative."""
from __future__ import annotations

from concurrent.futures import Future, TimeoutError as FutureTimeoutError
import hashlib
from collections import defaultdict
import json
import logging
from threading import Lock

from psycopg.types.json import Jsonb

from music_app.services.library_roots import library_category_slugs

BUILDER_VERSION = "root-gallery-v5"
_LOGGER = logging.getLogger(__name__)
_PENDING = {}
_PENDING_LOCK = Lock()
_PREPARATIONS: dict[str | tuple[str, str], Future] = {}
_PREPARATIONS_LOCK = Lock()
_OCCURRENCE_FIELDS = frozenset({
    "artist_id", "artist_name", "artist_sort_name", "album_id", "album_key",
    "album_title", "album_release_year", "featured_kind", "missing_album_key",
})


def gallery_projection_scope_key(view_state):
    scope = {
        "builder_version": BUILDER_VERSION,
        **{key: view_state.get(key) for key in ("gallery_scope", "visible_library_categories")},
    }
    selected_categories = set(scope.get("visible_library_categories") or ())
    scope["visible_library_categories"] = [
        category for category in library_category_slugs()
        if category in selected_categories
    ]
    return hashlib.sha256(json.dumps(scope, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def projection_occurrences(snapshot):
    result = []
    for source in snapshot["ordered"]:
        row = {key: value for key, value in source.items() if key in _OCCURRENCE_FIELDS}
        if source.get("missing_album") is not None:
            row["missing_album_key"] = source["album_key"]
        result.append(row)
    return result


def membership_rows(snapshot):
    from music_app.services.library_browse_postgres import _artist_tree_display_value
    from music_app.services.utils import artist_collation_key

    return [{
        "artist_id": row["artist_id"], "album_key": row["album_key"],
        "artist_sort": [*artist_collation_key(row["artist_sort_name"]),
                        *artist_collation_key(row["artist_name"])],
        "artist_display": _artist_tree_display_value(row["artist_name"]),
        "album_year": int(row.get("album_release_year") or 9999),
        "album_sort": str(row.get("album_title") or "").casefold(),
        "payload": row,
    } for row in projection_occurrences(snapshot)]


def _membership_installed(connection):
    row = _first(connection.execute(
        "select to_regclass('library.gallery_membership_headers') is not null as installed"))
    return isinstance(row, dict) and row.get("installed") is True


def _membership_header(connection, context, view_state, *, allow_stale=False, include_sidebar=True):
    generation = "" if allow_stale else "and source_generation = %(generation)s"
    params = {**context, "scope_key": gallery_projection_scope_key(view_state),
              "builder_version": BUILDER_VERSION}
    # The sidebar aggregates every artist of the scope: only a request that shows it reads it.
    sidebar = "null::jsonb"
    if include_sidebar:
        sidebar = """coalesce((select jsonb_agg(jsonb_build_object(
            'artist',artist_name,'artist_display',artist_display,'count',artist.occurrence_count)
            order by artist_sort, artist_id collate "C")
            from library.gallery_membership_artists artist
            where artist.library_id = header.library_id and artist.scope_key = header.scope_key), '[]'::jsonb)"""
    header = _first(connection.execute(f"""
        select source_generation, revision, album_count, occurrence_count, {sidebar} as sidebar
        from library.gallery_membership_headers header
        where library_id = %(library_id)s and scope_key = %(scope_key)s
          and builder_version = %(builder_version)s {generation}
    """, params))
    if not header:
        return None
    return {**header, "incremental_membership": True}


def _membership_headers(connection, params):
    return connection.execute("""
        select scope_key, view_state, revision, source_generation
        from library.gallery_membership_headers
        where library_id = %(library_id)s
          and builder_version = %(builder_version)s
    """, params).fetchall()


def gallery_membership_headers_behind(connection, journal_floor_generation):
    """Whether any header is behind the journal's earliest generation: a gap only a realignment fills."""
    if journal_floor_generation is None or not _membership_installed(connection):
        return False
    context = gallery_projection_context(connection)
    if not context:
        return False
    headers = _membership_headers(connection, {**context, "builder_version": BUILDER_VERSION})
    return not headers or any(header["source_generation"] < journal_floor_generation for header in headers)


def gallery_membership_baseline_ready(connection, expected_generation):
    """Whether journaled changes from ``expected_generation`` can be patched into membership.

    False when membership was never built or was built at another generation (a
    restored database, an interrupted startup): only a full preparation rebuilds it.
    """
    if expected_generation is None or not _membership_installed(connection):
        return True
    context = gallery_projection_context(connection)
    if not context:
        return True
    headers = _membership_headers(connection, {**context, "builder_version": BUILDER_VERSION})
    return bool(headers) and all(header["source_generation"] == expected_generation for header in headers)


def patch_gallery_membership_in_transaction(
    connection, config, *, affected_album_ids, affected_album_keys,
    alias_to_canonical, expected_generation, expected_target_generation=None,
):
    """Publish changed memberships against an exact, previously ready baseline."""
    if expected_generation is None or not _membership_installed(connection):
        return 0
    context = gallery_projection_context(connection)
    if not context:
        return 0
    if expected_target_generation is not None and context['generation'] != expected_target_generation:
        raise RuntimeError('Library sources changed before gallery publication; retry reconciliation.')
    keys = sorted({str(key) for key in affected_album_keys if str(key)})
    headers = _membership_headers(connection, {**context, "builder_version": BUILDER_VERSION})
    if not headers or any(header["source_generation"] != expected_generation for header in headers):
        raise RuntimeError("Gallery membership baseline is unavailable; initialize or reconcile it before editing.")
    publish_all = _header_membership_publisher(connection, config, context, keys, affected_album_ids, alias_to_canonical)
    if publish_all([(header, expected_generation) for header in headers]):
        raise RuntimeError("Gallery membership baseline changed during inventory publication.")
    return len(headers)


def _header_membership_publisher(connection, config, context, keys, affected_album_ids, alias_to_canonical):
    """Patches the affected albums into many headers at once, each from its own expected generation to the
    current one. Five statements at any header count (6.5, 11-23): the missing-album rows and the candidate
    rows once, every header's visibility in one statement, the aliases once, every header's patch in one
    statement. Returns ``publish_all(targets)``, which takes ``(header, expected_generation)`` pairs and
    returns the scope keys whose patch the database refused (a changed generation or baseline)."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services.scoped_relation_projection import _published_aliases

    repository = browse.PostgresLibraryBrowseRepository(config)
    aliases = browse._root_browse_alias_to_canonical(alias_to_canonical)
    album_ids = sorted(set(affected_album_ids))
    # The affected albums' missing-album rows are the same for every header: loaded once per publication.
    missing_rows = repository._read_missing_album_rows(connection, album_keys=keys) if keys else []

    def publish_all(targets):
        targets = [(header, expected, dict(header["view_state"])) for header, expected in targets]
        if not targets:
            return []
        # Every candidate row once, unfiltered by category; each header's visible albums then come from the
        # same visibility predicate the membership query applies, with that header's category set.
        rows = connection.execute(
            browse._root_gallery_membership_sql(candidate_albums_only=True),
            {**browse._root_sidebar_params({}), "gallery_album_ids": album_ids},
        ).fetchall() if keys else []
        visible = defaultdict(set)
        row_album_ids = sorted({int(row["album_id"]) for row in rows})
        if row_album_ids:
            for row in connection.execute(browse._headers_visible_albums_sql(), {
                "headers": Jsonb([{"scope_key": header["scope_key"], **browse._root_sidebar_params(state)}
                                  for header, _expected, state in targets]),
                "gallery_album_ids": row_album_ids,
            }).fetchall():
                visible[row["scope_key"]].add(int(row["album_id"]))
        shown = {
            header["scope_key"]: (
                [row for row in rows if int(row["album_id"]) in visible[header["scope_key"]]],
                browse._missing_album_projection_payloads(missing_rows, view_state=state),
            )
            for header, _expected, state in targets
        }
        row_aliases = _published_aliases(connection, context['library_id'], {
            *(str(row.get('artist_name') or '').strip() for header_rows, _missing in shown.values()
              for row in header_rows),
            *(str(album.get('album_artist') or 'Unknown Artist').strip() for _rows, missing in shown.values()
              for album in missing),
        } - {''})
        row_aliases.update(aliases)
        patches = []
        for header, expected, state in targets:
            header_rows, missing_payloads = shown[header["scope_key"]]
            snapshot = browse._prepare_root_gallery_snapshot(header_rows, missing_payloads, row_aliases, state)
            patches.append({
                "scope_key": header["scope_key"], "expected_generation": expected, "view_state": state,
                "revision": hashlib.sha256(f'{header["revision"]}:{snapshot["revision"]}'.encode()).hexdigest(),
                "rows": membership_rows(snapshot),
            })
        # One statement patches every header; a refusal is that header's false, never an abort of the others.
        published = connection.execute("""
            select patches.scope_key, library.patch_gallery_membership(
                %(library_id)s, patches.scope_key, patches.expected_generation, %(generation)s,
                %(builder_version)s, patches.revision, patches.view_state, %(affected_album_keys)s,
                patches.rows
            ) as published
            from jsonb_to_recordset(%(patches)s) as patches(
              scope_key text, expected_generation bigint, revision text, view_state jsonb, rows jsonb)
        """, {**context, "builder_version": BUILDER_VERSION, "affected_album_keys": keys,
              "patches": Jsonb(patches)}).fetchall()
        accepted = {row["scope_key"] for row in published if row.get("published") is True}
        return [header["scope_key"] for header, _expected, _state in targets if header["scope_key"] not in accepted]

    return publish_all


def patch_membership_per_header_in_transaction(
    connection, config, *, affected_album_ids, affected_album_keys,
    alias_to_canonical, journal_floor_generation, expected_target_generation=None,
):
    """Edits always save (R3/R4): each header is patched from its own generation.

    The journal holds every album changed since ``journal_floor_generation`` (its earliest row), so a
    header at or after that floor reaches the current generation by these albums alone. A header behind
    the floor has a gap the journal can't fill: it is left as it is and returned, and the journal owner's
    drain realigns it (``realign_headers_behind_journal``). Returns the scope keys of those headers.
    """
    if journal_floor_generation is None or not _membership_installed(connection):
        return []
    context = gallery_projection_context(connection)
    if not context:
        return []
    if expected_target_generation is not None and context['generation'] != expected_target_generation:
        raise RuntimeError('Library sources changed before gallery publication; retry reconciliation.')
    keys = sorted({str(key) for key in affected_album_keys if str(key)})
    headers = _membership_headers(connection, {**context, "builder_version": BUILDER_VERSION})
    publish_all = _header_membership_publisher(connection, config, context, keys, affected_album_ids, alias_to_canonical)
    covered = [header for header in headers if header["source_generation"] >= journal_floor_generation]
    lagging = [header["scope_key"] for header in headers if header["source_generation"] < journal_floor_generation]
    # A header whose patch the database refuses is left to the journal owner, like one behind the floor;
    # the other headers and the save's committed edit are unaffected (6.5, 11-23).
    return lagging + publish_all([(header, header["source_generation"]) for header in covered])


def realign_headers_behind_journal(connection, config, scope_keys):
    """The journal owner's drain only: realign headers behind the journal's floor (a restored database, an
    interrupted startup). The journal cannot name what such a header missed, so that header alone is
    republished from a complete snapshot of the current sources, from its own generation to the current one,
    in the drain's transaction. A failure raises, so the drain rolls back and the journal stays."""
    from music_app.services import library_browse_postgres as browse

    context = gallery_projection_context(connection)
    if not context or not scope_keys:
        return 0
    repository = browse.PostgresLibraryBrowseRepository(config)
    alias_maps = repository._load_relation_alias_maps(connection=connection)
    if not browse._relation_aliases_servable(alias_maps):
        raise RuntimeError("Relations are not servable; headers behind the journal stay for the next drain.")
    aliases = browse._root_browse_alias_to_canonical(alias_maps["alias_to_canonical"])
    headers = connection.execute("""select scope_key, view_state, source_generation
        from library.gallery_membership_headers
        where library_id = %s and builder_version = %s and scope_key = any(%s::text[])""",
        (context["library_id"], BUILDER_VERSION, sorted(scope_keys))).fetchall()
    _republish_headers_from_snapshot(connection, context, repository, headers, aliases,
                                     "Gallery changed while realigning a header behind the journal.")
    _LOGGER.warning("Realigned %s gallery header(s) behind the relation journal from a full snapshot.", len(headers))
    return len(headers)


def _republish_headers_from_snapshot(connection, context, repository, headers, aliases, conflict_message):
    """Republish each header from a complete snapshot of the current sources in this transaction: its new
    memberships and the ones it removes, compare-and-swapped from the header's own source generation so a
    concurrent writer's newer generation is never acknowledged. A refusal raises ``conflict_message``."""
    from music_app.services import library_browse_postgres as browse

    missing_rows = repository._load_missing_album_rows(connection=connection)
    for header in headers:
        state = dict(header["view_state"])
        rows = connection.execute(browse._root_gallery_membership_sql(), browse._root_sidebar_params(state)).fetchall()
        missing = browse._missing_album_projection_payloads(missing_rows, view_state=state)
        snapshot = browse._prepare_root_gallery_snapshot(rows, missing, aliases, state)
        keys = {row["album_key"] for row in snapshot["ordered"]}
        keys.update(row["album_key"] for row in connection.execute("""select distinct album_key
            from library.gallery_membership_entries where library_id = %s and scope_key = %s""",
            (context["library_id"], header["scope_key"])).fetchall())
        published = _first(connection.execute("""select library.patch_gallery_membership(
            %(library_id)s,%(scope_key)s,%(expected)s,%(generation)s,%(builder)s,
            %(revision)s,%(view_state)s,%(keys)s,%(rows)s) as published""", {
            **context, "scope_key": header["scope_key"], "expected": header["source_generation"],
            "builder": BUILDER_VERSION, "revision": snapshot["revision"], "view_state": Jsonb(state),
            "keys": sorted(keys), "rows": Jsonb(membership_rows(snapshot)),
        }))
        if not published or not published.get("published"):
            raise RuntimeError(conflict_message)


def _first(cursor):
    if callable(getattr(cursor, "fetchone", None)):
        return cursor.fetchone()
    rows = cursor.fetchall()
    return rows[0] if rows else None


def gallery_projection_context(connection):
    """Absent migration means compatibility fallback, not a failed transaction."""
    installed = _first(connection.execute(
        "select to_regclass('library.gallery_projection_state') is not null as installed"))
    if not isinstance(installed, dict) or installed.get("installed") is not True:
        return None
    compatible = _first(connection.execute("""
        select exists (
            select 1 from information_schema.columns
            where table_schema = 'library'
              and table_name = 'gallery_projection_occurrences'
              and column_name = 'revision'
        ) as compatible
    """))
    if not isinstance(compatible, dict) or compatible.get("compatible") is not True:
        return None
    return _first(connection.execute("""
        select state.library_id, state.generation,
          to_regclass('library.gallery_membership_headers') is not null as incremental_membership
        from app.bootstrap_owners owner
        join library.libraries library on library.owner_account_id = owner.account_id
          and library.name = 'Local Library' and library.library_kind = 'local'
        join library.gallery_projection_state state on state.library_id = library.id
        where owner.owner_key = 'local-bootstrap-owner'
    """))


def _ready_header(connection, context, view_state, *, include_sidebar=True):
    if context.get("incremental_membership"):
        return _membership_header(connection, context, view_state, include_sidebar=include_sidebar)
    return _first(connection.execute("""
        select revision, sidebar, album_count, occurrence_count
        from library.gallery_projection_snapshots
        where library_id = %(library_id)s and scope_key = %(scope_key)s
          and source_generation = %(generation)s and builder_version = %(builder_version)s
    """, {**context, "scope_key": gallery_projection_scope_key(view_state), "builder_version": BUILDER_VERSION}))


def _latest_compatible_header(connection, context, view_state, *, include_sidebar=True):
    if context.get("incremental_membership"):
        return _membership_header(connection, context, view_state, allow_stale=True, include_sidebar=include_sidebar)
    return _first(connection.execute("""
        select source_generation, revision, sidebar, album_count, occurrence_count
        from library.gallery_projection_snapshots
        where library_id = %(library_id)s and scope_key = %(scope_key)s
          and builder_version = %(builder_version)s
        order by source_generation desc
        limit 1
    """, {**context, "scope_key": gallery_projection_scope_key(view_state), "builder_version": BUILDER_VERSION}))


def load_gallery_projection_sidebar(connection, view_state, *, context=None):
    context = context if context is not None else gallery_projection_context(connection)
    if not context:
        return None
    header = _ready_header(connection, context, view_state)
    if not header:
        return None
    return (
        [dict(item) for item in list(header.get("sidebar") or [])],
        int(header["album_count"]),
    )


def _load_membership_page(connection, context, view_state, params, header, *, stale=False):
    from music_app.services.library_browse_postgres import GalleryProjectionPending

    try:
        return _read_membership_page(connection, context, view_state, params, header, stale=stale)
    except ValueError:
        # A writer may commit between the header, boundaries and page queries.
        # Use the existing retryable response instead of blaming the client's
        # cursor or anchor for a mixed READ COMMITTED snapshot.
        current = _first(connection.execute("""
            select revision from library.gallery_membership_headers
            where library_id = %(library_id)s and scope_key = %(scope_key)s
        """, {"library_id": context["library_id"],
                "scope_key": gallery_projection_scope_key(view_state)}))
        if not current or current.get("revision") != header["revision"]:
            raise GalleryProjectionPending("Gallery is being updated.") from None
        raise


_MEMBERSHIP_ORDER = 'artist_sort, artist_id collate "C", album_year, album_sort, album_key collate "C"'


def _membership_entries_from(connection, base, key, *, limit):
    """Up to ``limit`` entries in gallery order from ``key`` on: an entry (artist id, album key), an artist's
    first entry (artist id, None), or with no key the first entry. A keyset read of gallery_membership_order_idx,
    never an OFFSET: the key's columns are InitPlans, so the scan starts at the key and stops at the limit."""
    target = start = ""
    if key is not None and key[1] is None:
        target = """with target as materialized (
            select artist_sort, artist_id from library.gallery_membership_artists
            where library_id = %(library_id)s and scope_key = %(scope_key)s and artist_id = %(artist_id)s)"""
        start = """and (artist_sort, artist_id collate "C") >=
            ((select artist_sort from target), (select artist_id from target) collate "C")"""
    elif key is not None:
        target = """with target as materialized (
            select artist_sort, artist_id, album_year, album_sort, album_key from library.gallery_membership_entries
            where library_id = %(library_id)s and scope_key = %(scope_key)s
              and artist_id = %(artist_id)s and album_key = %(album_key)s)"""
        start = f"""and ({_MEMBERSHIP_ORDER}) >= (
            (select artist_sort from target), (select artist_id from target) collate "C",
            (select album_year from target), (select album_sort from target),
            (select album_key from target) collate "C")"""
    return [dict(row) for row in connection.execute(f"""
        {target}
        select artist_id, album_key, payload from library.gallery_membership_entries
        where library_id = %(library_id)s and scope_key = %(scope_key)s
          {start}
        order by {_MEMBERSHIP_ORDER}
        limit %(limit)s
    """, {**base, "artist_id": key and key[0], "album_key": key and key[1], "limit": limit}).fetchall()]


def _membership_artists_from(connection, base, artist_id, *, before, limit):
    """Up to ``limit`` artists (id, entry count) in gallery order: ``artist_id`` and those after it, or with
    ``before`` those before it, nearest first; with no ``artist_id`` from the first. Read from the per-artist
    counts (gallery_membership_artist_order_idx), never the entries."""
    start = ""
    if artist_id is not None:
        start = f"""and (artist_sort, artist_id collate "C") {"<" if before else ">="} (
            (select artist_sort from target), (select artist_id from target) collate "C")"""
    direction = " desc" if before else ""
    return [dict(row) for row in connection.execute(f"""
        with target as materialized (
          select artist_sort, artist_id from library.gallery_membership_artists
          where library_id = %(library_id)s and scope_key = %(scope_key)s and artist_id = %(artist_id)s)
        select artist_id, occurrence_count from library.gallery_membership_artists
        where library_id = %(library_id)s and scope_key = %(scope_key)s
          {start}
        order by artist_sort{direction}, artist_id collate "C"{direction}
        limit %(limit)s
    """, {**base, "artist_id": artist_id, "limit": limit}).fetchall()]


def _membership_entries_before_in_artist(connection, base, key):
    """How many of the entry ``key``'s artist's entries precede it (one artist's albums at most)."""
    row = _first(connection.execute("""
        with target as materialized (
          select artist_id, album_year, album_sort, album_key from library.gallery_membership_entries
          where library_id = %(library_id)s and scope_key = %(scope_key)s
            and artist_id = %(artist_id)s and album_key = %(album_key)s)
        select count(entry.album_key) as preceding, count(distinct target.artist_id) > 0 as found
        from target left join library.gallery_membership_entries entry
          on entry.library_id = %(library_id)s and entry.scope_key = %(scope_key)s
         and entry.artist_id = target.artist_id
         and (entry.album_year, entry.album_sort, entry.album_key collate "C")
           < (target.album_year, target.album_sort, target.album_key collate "C")
    """, {**base, "artist_id": key[0], "album_key": key[1]}))
    if not row or not row.get("found"):
        raise ValueError("Gallery membership page is incomplete.")
    return int(row["preceding"])


def _read_membership_page(connection, context, view_state, params, header, *, stale=False):
    from music_app.services import library_browse_postgres as browse
    from music_app.services.library_inventory_postgres import local_inventory_identity_key

    base = {"library_id": context["library_id"], "scope_key": gallery_projection_scope_key(view_state),
            "revision": header["revision"]}
    count = int(header["occurrence_count"])
    requested = str(params.get("gallery_anchor_artist") or "").strip()
    anchor = requested
    if anchor and not params.get("gallery_cursor") and not stale:
        alias = _first(connection.execute("""
            select canonical_artist_name from library.local_artist_search_projection_current
            where library_id = %(library_id)s and normalized_artist_key = %(artist_key)s
        """, {**base, "artist_key": local_inventory_identity_key(anchor)}))
        if alias:
            aliases = browse._root_browse_alias_to_canonical({anchor: alias["canonical_artist_name"]})
            anchor = browse._canonical_artist_name(anchor, aliases)

    def anchor_start(artist_name):
        """The anchor artist's first ordinal and id, summed from the per-artist counts before it."""
        # Defensive: evaluate the target once, whatever the statistics say.
        row = _first(connection.execute("""
            with target as materialized (
              select artist_id, artist_sort from library.gallery_membership_artists
              where library_id = %(library_id)s and scope_key = %(scope_key)s and artist_name = %(artist_name)s)
            select target.artist_id, coalesce(sum(artist.occurrence_count) filter (
                where (artist.artist_sort, artist.artist_id collate "C") <
                      (target.artist_sort, target.artist_id collate "C")), 0) as first_ordinal,
                max(artist.occurrence_count) filter (where artist.artist_id = target.artist_id) as group_count
            from target join library.gallery_membership_artists artist
              on artist.library_id = %(library_id)s and artist.scope_key = %(scope_key)s
             and (artist.artist_sort, artist.artist_id collate "C") <=
                 (target.artist_sort, target.artist_id collate "C")
            group by target.artist_sort, target.artist_id
        """, {**base, "artist_name": artist_name}))
        if not row or row.get("group_count") is None:
            raise ValueError("Gallery artist anchor is unavailable.")
        return int(row["first_ordinal"]), row["artist_id"]

    def group_start(artist_id, ordinal, nominal):
        """The first ordinal and id of the artist holding ``nominal``, found by walking back from ``artist_id``,
        whose first entry is at ``ordinal``, over the artists' counts (each holds at least one entry)."""
        if ordinal <= nominal:
            return ordinal, artist_id
        for artist in _membership_artists_from(connection, base, artist_id, before=True, limit=ordinal - nominal):
            ordinal, artist_id = ordinal - int(artist["occurrence_count"]), artist["artist_id"]
            if ordinal <= nominal:
                return ordinal, artist_id
        raise ValueError("Gallery artist boundary is unavailable.")

    anchor_offset, anchor_artist_id = (
        anchor_start(anchor) if anchor and not params.get("gallery_cursor") else (None, None)
    )
    size, offset = browse._root_gallery_page_bounds(
        params, header["revision"], count, anchor_offset=anchor_offset,
    )
    group_bounded = bool(anchor or params.get("gallery_page_direction") == "previous")
    start_key = browse._root_gallery_cursor_key(params)
    if params.get("gallery_cursor"):
        if start_key is None and offset > 0:
            # A cursor without its entry's key (the computed snapshot's) cannot be resumed without counting.
            raise ValueError("Gallery changed; restart required.")
        if group_bounded and start_key is not None and start_key[1] is not None:
            # A group-bounded page starts at its artist's first entry: count back within that one artist.
            offset -= _membership_entries_before_in_artist(connection, base, start_key)
            start_key = (start_key[0], None)
    elif anchor_offset is not None:
        offset, artist_id = group_start(anchor_artist_id, anchor_offset, offset)
        start_key = (artist_id, None)
    end = min(count, offset + size)
    if group_bounded and end > offset:
        # The page ends with the last artist it reaches, and reaches the anchor, by the artists' counts.
        required = min(count, max(end, (anchor_offset + 1) if anchor_offset is not None else 0))
        end = offset
        for artist in _membership_artists_from(
            connection, base, start_key and start_key[0], before=False, limit=required - offset,
        ):
            end += int(artist["occurrence_count"])
            if end >= required:
                break
        if end < required:
            raise ValueError("Gallery artist boundary is unavailable.")
    # One more entry than the page holds: the next page's key.
    rows = _membership_entries_from(connection, base, start_key, limit=end - offset + 1) if end > offset else []
    if len(rows) < end - offset or (end < count and len(rows) == end - offset):
        raise ValueError("Gallery membership page is incomplete.")
    page = [dict(row["payload"]) for row in rows[:end - offset]]
    # A group-bounded page ends with its last artist, so the next page starts at an artist's first entry.
    following = rows[end - offset] if end < count else None
    next_key = None if following is None else (
        following["artist_id"], None if group_bounded else following["album_key"])
    metadata = browse._root_gallery_page_metadata(
        header["revision"], count, size, offset, len(page), next_key=next_key,
    )
    if group_bounded:
        previous_cursor = None
        if offset > 0:
            previous_offset, previous_artist = group_start(start_key[0], offset, max(0, offset - size))
            previous_cursor = browse._root_gallery_cursor(header["revision"], previous_offset, (previous_artist, None))
        metadata.update(previous_cursor=previous_cursor, has_previous=previous_cursor is not None)
    metadata.update(browse._root_gallery_anchor_metadata(page, anchor, anchor_offset, requested_artist=requested))
    if stale:
        metadata.update(projection_stale=True, source_generation=int(header["source_generation"]))
    current = _first(connection.execute("""
        select revision from library.gallery_membership_headers
        where library_id = %(library_id)s and scope_key = %(scope_key)s
    """, base))
    if not current or current.get("revision") != header["revision"]:
        raise ValueError("Gallery projection changed while loading page.")
    return page, header["sidebar"], int(header["album_count"]), metadata


# Statistics predate a just-published revision, so the planner expects 1 row for it. The scalar
# subquery runs once as an InitPlan, so the artist range stays one index scan instead of a
# nested loop that repeats the target lookup for every occurrence in the revision.
_ARTIST_BOUNDS_SQL = """
    select min(ordinal) as first_ordinal, max(ordinal) + 1 as end_ordinal
    from library.gallery_projection_occurrences
    where library_id = %(library_id)s and scope_key = %(scope_key)s
      and revision = %(revision)s
      and payload->>'artist_id' = (
        select payload->>'artist_id'
        from library.gallery_projection_occurrences
        where library_id = %(library_id)s and scope_key = %(scope_key)s
          and revision = %(revision)s and ordinal = %(ordinal)s
      )
"""


def load_gallery_projection_page(connection, view_state, params, *, context=None, allow_stale=False,
                                 include_sidebar=True):
    """One page of the root gallery. Without ``include_sidebar`` the incremental membership's sidebar is not
    read (the page's sidebar is None): the stored snapshot holds its sidebar, so it is returned either way."""
    from music_app.services.library_browse_postgres import (
        _root_gallery_anchor_metadata, _root_gallery_cursor, _root_gallery_page_bounds,
        _root_gallery_page_metadata,
        _relation_alias_maps_sql, _root_browse_alias_to_canonical, _canonical_artist_name,
    )
    context = context if context is not None else gallery_projection_context(connection)
    if not context:
        return None
    header = _ready_header(connection, context, view_state, include_sidebar=include_sidebar)
    stale = False
    if not header and allow_stale:
        header = _latest_compatible_header(connection, context, view_state, include_sidebar=include_sidebar)
        stale = header is not None
    if not header:
        return None
    if header.get("incremental_membership"):
        return _load_membership_page(connection, context, view_state, params, header, stale=stale)
    count = int(header["occurrence_count"])
    anchor_artist = str(params.get("gallery_anchor_artist") or "").strip()
    requested_artist = anchor_artist
    if anchor_artist and not params.get("gallery_cursor") and not stale:
        alias_row = _first(connection.execute(_relation_alias_maps_sql())) or {}
        aliases = _root_browse_alias_to_canonical(alias_row.get("alias_to_canonical") or {})
        anchor_artist = _canonical_artist_name(anchor_artist, aliases)
    anchor_offset = None
    if anchor_artist and not params.get("gallery_cursor"):
        anchor_row = _first(connection.execute("""
            select min(ordinal) as ordinal
            from library.gallery_projection_occurrences
            where library_id = %(library_id)s and scope_key = %(scope_key)s
              and revision = %(revision)s
              and payload->>'artist_name' = %(anchor_artist)s
        """, {
            "library_id": context["library_id"],
            "scope_key": gallery_projection_scope_key(view_state),
            "revision": header["revision"],
            "anchor_artist": anchor_artist,
        }))
        if anchor_row and anchor_row.get("ordinal") is not None:
            anchor_offset = int(anchor_row["ordinal"])
        else:
            raise ValueError("Gallery artist anchor is unavailable.")
    size, nominal_offset = _root_gallery_page_bounds(
        params,
        header["revision"],
        count,
        anchor_offset=anchor_offset,
    )
    scope_key = gallery_projection_scope_key(view_state)

    def artist_bounds(ordinal):
        if not count:
            return 0, 0
        boundary = _first(connection.execute(_ARTIST_BOUNDS_SQL, {
            "library_id": context["library_id"],
            "scope_key": scope_key,
            "revision": header["revision"],
            "ordinal": min(max(0, int(ordinal)), count - 1),
        }))
        if not boundary or boundary.get("first_ordinal") is None or boundary.get("end_ordinal") is None:
            raise ValueError("Gallery artist boundary is unavailable.")
        return int(boundary["first_ordinal"]), int(boundary["end_ordinal"])

    group_bounded = bool(anchor_artist or params.get("gallery_page_direction") == "previous")
    if count and group_bounded:
        offset, _ = artist_bounds(nominal_offset)
        required_end = max(offset + size, (anchor_offset + 1) if anchor_offset is not None else 0)
        _, end = artist_bounds(min(count - 1, required_end - 1))
    elif count:
        offset = nominal_offset
        end = min(count, offset + size)
    else:
        offset = end = 0
    rows = connection.execute("""
        select payload from library.gallery_projection_occurrences
        where library_id = %(library_id)s and scope_key = %(scope_key)s
          and revision = %(revision)s
          and ordinal >= %(offset)s and ordinal < %(end)s
        order by ordinal
    """, {"library_id": context["library_id"], "scope_key": gallery_projection_scope_key(view_state),
            "revision": header["revision"], "offset": offset, "end": end}).fetchall()
    page = [dict(row["payload"]) for row in rows]
    if len(page) != end - offset:
        return None
    metadata = _root_gallery_page_metadata(header["revision"], count, size, offset, len(page))
    if group_bounded:
        previous_cursor = None
        if offset > 0:
            previous_offset, _ = artist_bounds(max(0, offset - size))
            if previous_offset < offset:
                previous_cursor = _root_gallery_cursor(header["revision"], previous_offset)
        metadata.update({"previous_cursor": previous_cursor, "has_previous": previous_cursor is not None})
    metadata.update(_root_gallery_anchor_metadata(page, anchor_artist, anchor_offset, requested_artist=requested_artist))
    if stale:
        metadata.update({
            "projection_stale": True,
            "source_generation": int(header["source_generation"]),
        })
    return page, header["sidebar"], int(header["album_count"]), metadata


def _publish_gallery_projection_on_connection(
    connection, context, view_state, snapshot,
):
    if context.get("incremental_membership"):
        state = {key: view_state.get(key) for key in ("gallery_scope", "visible_library_categories")}
        row = _first(connection.execute("""
            select library.patch_gallery_membership(
                %(library_id)s, %(scope_key)s, %(generation)s, %(generation)s,
                %(builder_version)s, %(revision)s, %(view_state)s, null, %(rows)s
            ) as published
        """, {**context, "scope_key": gallery_projection_scope_key(view_state),
                "builder_version": BUILDER_VERSION, "revision": snapshot["revision"],
                "view_state": Jsonb(state), "rows": Jsonb(membership_rows(snapshot))}))
        return bool(row and row.get("published"))
    row = _first(connection.execute("""
        select library.replace_gallery_projection(
            %(library_id)s, %(scope_key)s, %(generation)s, %(builder_version)s,
            %(revision)s, %(sidebar)s, %(album_count)s, %(occurrences)s
        ) as published
    """, {**context, "scope_key": gallery_projection_scope_key(view_state),
          "builder_version": BUILDER_VERSION, "revision": snapshot["revision"],
          "sidebar": Jsonb(snapshot["sidebar"]), "album_count": snapshot["album_count"],
          "occurrences": Jsonb(projection_occurrences(snapshot))}))
    return bool(row and row.get("published"))


def publish_gallery_projection(config, context, view_state, snapshot, *, connect=None, allow_shared_seed=False):
    from music_app.services.library_browse_postgres import _connect
    if (config.get("SHARED_LIBRARY_BROWSE_ONLY") and not allow_shared_seed) or not context:
        return False
    connector = connect or _connect
    with connector(config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
        return _publish_gallery_projection_on_connection(
            connection, context, view_state, snapshot,
        )


def _queue(config, key, action, *, trailing=False, generation=None, allow_shared=False):
    if (config.get("SHARED_LIBRARY_BROWSE_ONLY") and not allow_shared) or not config.get("ALBUM_HAVEN_APP_DATABASE_URL"):
        return None
    from music_app.services.cache import _CACHE_WRITE_EXECUTOR
    identity = (config["ALBUM_HAVEN_APP_DATABASE_URL"], key)
    with _PENDING_LOCK:
        if identity in _PENDING:
            _, pending_generation = _PENDING[identity]
            if trailing and (generation is None or generation >= pending_generation):
                _PENDING[identity] = (action, generation)
            return None
        _PENDING[identity] = (None, generation)
    try:
        future = _CACHE_WRITE_EXECUTOR.submit(action)
    except Exception:
        with _PENDING_LOCK:
            _PENDING.pop(identity, None)
        _LOGGER.exception("Gallery projection could not be queued; a later request may retry")
        return None

    def finished(completed):
        with _PENDING_LOCK:
            following, following_generation = _PENDING.pop(identity)
        try:
            completed.result()
        except Exception:
            _LOGGER.exception("Gallery projection publication failed; a later request may retry")
        # A follow-up was queued by a later write, not by this run: it runs whether or not this one failed.
        if following is not None:
            _queue(config, key, following, trailing=trailing, generation=following_generation, allow_shared=allow_shared)
    future.add_done_callback(finished)
    return future


def queue_gallery_projection_snapshot(config, context, view_state, snapshot, *, connect=None):
    if not context:
        return None
    key = (context["library_id"], gallery_projection_scope_key(view_state))
    return _queue(config, key, lambda: publish_gallery_projection(
        config, context, view_state, snapshot, connect=connect), trailing=True, generation=context["generation"])


def is_common_gallery_scope(view_state) -> bool:
    """The two root scopes that startup builds and scans, the watcher and tag saves refresh."""
    from music_app.services.library_browse_postgres import _root_sidebar_view_state

    return gallery_projection_scope_key(view_state) in {
        gallery_projection_scope_key(_root_sidebar_view_state(params))
        for params in ({}, {"gallery_scope": "new_arrivals"})
    }


# (database URL, scope key) -> source generation at which a custom scope's first build failed.
_FAILED_FIRST_BUILDS: dict[tuple[str, str], int] = {}
# (database URL, scope key) -> source generation at which a first build waited for journaled relation changes.
_DEFERRED_FIRST_BUILDS: dict[tuple[str, str], int] = {}


def queue_gallery_scope_first_build(config, *, connect=None, view_state, generation, incremental_membership=False):
    """A paged request's only build (6.5, option 1): the first build of a never-built custom scope, for that
    scope alone and single-flight. After a failure, or while it waits for journaled relation changes, it is not
    queued again until the source generation moves (or an owner drain ends the wait); once the scope has a
    header, only its owners refresh it."""
    if is_common_gallery_scope(view_state):
        return None
    key = (str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""), gallery_projection_scope_key(view_state))
    with _PENDING_LOCK:
        if generation in (_FAILED_FIRST_BUILDS.get(key), _DEFERRED_FIRST_BUILDS.get(key)):
            return None
    # Single-flight without a trailing rebuild: _queue decides under its own lock.
    return _schedule_gallery_projection_refresh(
        config, connect=connect, view_state=view_state, incremental_membership=incremental_membership,
        first_build_generation=generation,
    )


def _first_build_ready(config, connect=None) -> bool:
    """Whether a custom scope's first build may run now: read-only, with no advisory lock. False while any
    relation change is journaled, including the album -1 / 0 rows that ask for a full rebuild (all belong to
    their owners). Raises before startup initializes relations at the current builder version, so the failure
    is recorded at its generation."""
    from music_app.services.library_browse_postgres import _connect
    from music_app.services.relation_projection_postgres import RELATION_PROJECTION_BUILDER_VERSION
    from music_app.services.scoped_relation_projection import _CONTEXT

    with (connect or _connect)(config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
        context = _first(connection.execute(_CONTEXT))
        if context is None or context.get("normalized_builder_version") != RELATION_PROJECTION_BUILDER_VERSION:
            raise RuntimeError("Incremental gallery membership requires startup initialization.")
        journaled = _first(connection.execute(
            "select 1 as present from library.local_relation_dirty_albums where library_id = %s limit 1",
            (context["library_id"],),
        ))
        return journaled is None


def queue_journaled_relation_drain(config, *, connect=None):
    """The owner of a committed write's journaled albums (library.local_relation_dirty_albums) outside a scan,
    the watcher and startup: the keyed incremental drain, queued off the response path. It also retries the
    catch-up of any verified save whose back-off has run out (owner's rule, 2026-11-23)."""
    from music_app.services.tag_edit_catch_up import retry_waiting_catch_ups

    retry_waiting_catch_ups()
    # A writer on its own connection factory (the structural save) passes it; the others use the default.
    options = {} if connect is None else {"connect": connect}
    return _schedule_gallery_projection_refresh(config, incremental_membership=True, **options)


def schedule_full_gallery_projection_refresh(config, *, connect=None):
    """The whole-library form: prepares every common scope from the published relations, after a snapshot
    save or a targeted inventory mutation. A scoped save queues `queue_journaled_relation_drain` instead;
    the freeze guard forbids this form on those saves by this name (backlog case 31)."""
    return _schedule_gallery_projection_refresh(config, connect=connect)


def _schedule_gallery_projection_refresh(
    config, *, connect=None, view_state=None, incremental_membership=False, first_build_generation=None,
):
    """``first_build_generation``: a request's first build of a custom scope (queue_gallery_scope_first_build)."""
    first_build = first_build_generation is not None
    # The journal drain and the full refresh are separate single-flight slots: a trailing one never replaces
    # the other's queued run.
    key = "drain" if incremental_membership else "refresh"
    options = {"connect": connect}
    if view_state is not None:
        scope = {**view_state, "visible_library_categories": list(view_state.get("visible_library_categories") or [])}
        scope_key = gallery_projection_scope_key(scope)
        if not is_common_gallery_scope(scope):
            key = ("refresh", scope_key)
            options["view_state"] = scope

    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")

    def refresh():
        if not first_build:
            return build()
        first_build_key = (database_url, scope_key)
        try:
            result = build()
        except Exception:
            # Recorded before _queue releases the single-flight slot, so no request slips in between.
            with _PENDING_LOCK:
                _FAILED_FIRST_BUILDS[first_build_key] = first_build_generation
            raise
        with _PENDING_LOCK:
            _FAILED_FIRST_BUILDS.pop(first_build_key, None)
            if result.get("deferred"):
                # The journaled changes and any full rebuild belong to their owners; the scope is built by a
                # request after they move the generation or drain the journal. Nothing failed here.
                _DEFERRED_FIRST_BUILDS[first_build_key] = first_build_generation
            else:
                _DEFERRED_FIRST_BUILDS.pop(first_build_key, None)
        return result

    def build_missing_custom_scope():
        """The custom scope's membership, unless a header already exists; None when it does."""
        from music_app.services.library_browse_postgres import _connect

        with (connect or _connect)(config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
            context = gallery_projection_context(connection)
            header = _first(connection.execute("""
                select 1 as present from library.gallery_membership_headers
                where library_id = %(library_id)s and scope_key = %(scope_key)s
                  and builder_version = %(builder_version)s
            """, {"library_id": context["library_id"], "scope_key": scope_key,
                    "builder_version": BUILDER_VERSION})) if context else None
        if context and not header:
            return _ensure_gallery_projection_ready(config, **options, allow_shared_seed=True)
        return None

    def build():
        from music_app.services.relation_projection_postgres import RelationReconciliationRequired
        from music_app.services.relation_reconciliation import request_relation_reconciliation
        from music_app.services.scoped_relation_projection import ensure_pending_relation_projection_ready

        if first_build:
            if not incremental_membership:
                return ensure_gallery_projection_ready(config, **options)  # options carry the one scope
            # Read-only and lock-free (fix 3): a request never drains the journal or publishes relations.
            if not _first_build_ready(config, connect):
                return {"built": 0, "deferred": "relation_changes_pending"}
            return build_missing_custom_scope() or {"built": 0}
        if not incremental_membership:
            return ensure_gallery_projection_ready(config, **options)
        try:
            # By key only: proving the legacy contract is the reconciliation owner's one-time, parkable backfill.
            result = ensure_pending_relation_projection_ready(config, connect=connect, keyed_only=True)
        except RelationReconciliationRequired as refusal:
            _LOGGER.warning("Journaled relation changes handed to the reconciliation owner: %s", refusal)
            request_relation_reconciliation(config)
            return {"initialized": True, "updated": False, "reconciliation_requested": True}
        if not result.get("initialized"):
            # Startup owns initialization; a write's owner has nothing to drain until then.
            return result
        if result.get("updated"):
            # Published: a first build waiting on these changes may run, whether or not the generation moved.
            with _PENDING_LOCK:
                for waiting in [entry for entry in _DEFERRED_FIRST_BUILDS if entry[0] == database_url]:
                    del _DEFERRED_FIRST_BUILDS[waiting]
        if result.get("gallery_rebuild_required"):
            # The relations are published; membership is rebuilt from them in full.
            return ensure_gallery_projection_ready(config, connect=connect)
        if "view_state" in options:
            return build_missing_custom_scope() or result
        return result

    return _queue(config, key, refresh, trailing=not first_build, allow_shared=incremental_membership)


def ensure_gallery_projection_ready(config, *, connect=None, cancel_requested=None, view_state=None):
    """Share one background preparation across startup and queued refreshes."""
    from music_app.services.relation_projection_postgres import _raise_if_projection_cancelled

    if config.get("SHARED_LIBRARY_BROWSE_ONLY"):
        return {"built": 0}
    _raise_if_projection_cancelled(cancel_requested)
    identity = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if view_state is not None:
        identity = (identity, gallery_projection_scope_key(view_state))
    with _PREPARATIONS_LOCK:
        future = _PREPARATIONS.get(identity)
        owns_preparation = future is None
        if owns_preparation:
            future = Future()
            _PREPARATIONS[identity] = future
    if not owns_preparation:
        while True:
            _raise_if_projection_cancelled(cancel_requested)
            try:
                return future.result(timeout=0.1)
            except FutureTimeoutError:
                if future.done():
                    raise
    try:
        result = _ensure_gallery_projection_ready(
            config, connect=connect, cancel_requested=cancel_requested, view_state=view_state,
        )
        future.set_result(result)
        return result
    except BaseException as error:
        future.set_exception(error)
        raise
    finally:
        with _PREPARATIONS_LOCK:
            _PREPARATIONS.pop(identity, None)


def _refresh_all_stray_duplicate_ownership(connection):
    from music_app.services.scoped_relation_projection import _refresh_stray_duplicate_ownership

    context = gallery_projection_context(connection)
    if not context:
        return
    album_ids = connection.execute(
        "select id from library.local_albums where library_id=%s", (context["library_id"],)
    ).fetchall()
    _refresh_stray_duplicate_ownership(
        connection, context["library_id"], (row["id"] for row in album_ids)
    )


def initialize_gallery_membership(config, *, connect=None):
    """Seed migrated membership once before a writer starts serving requests."""
    from music_app.services.library_browse_postgres import _connect, _root_sidebar_view_state

    connector = connect or _connect
    with connector(config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
        if not _membership_installed(connection):
            raise RuntimeError("Incremental gallery membership migration is not installed.")
        if not config.get("SHARED_LIBRARY_BROWSE_ONLY"):
            _refresh_all_stray_duplicate_ownership(connection)
    result = _ensure_gallery_projection_ready(config, connect=connect, allow_shared_seed=True)
    with connector(config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
        context = gallery_projection_context(connection)
        if not context or any(
            not _ready_header(connection, context, _root_sidebar_view_state(params))
            for params in ({}, {"gallery_scope": "new_arrivals"})
        ):
            raise RuntimeError("Gallery membership changed during initial publication; startup is not ready.")
    return result


def finish_full_relation_publication(connection, config, relation_views):
    """Refresh existing gallery scopes before clearing a full writer's journal."""
    from music_app.services import library_browse_postgres as browse

    context = gallery_projection_context(connection)
    if not context or not _membership_installed(connection):
        return
    _refresh_all_stray_duplicate_ownership(connection)
    headers = connection.execute("""select scope_key,view_state,source_generation
        from library.gallery_membership_headers where library_id=%s""",
        (context['library_id'],)).fetchall()
    repository = browse.PostgresLibraryBrowseRepository(config)
    aliases = browse._root_browse_alias_to_canonical(relation_views['alias_to_canonical'])
    # This transaction already owns a complete relation snapshot. A gallery
    # failure rolls back both the replacement and this journal acknowledgement.
    connection.execute('delete from library.local_relation_dirty_albums where library_id=%s',
                       (context['library_id'],))
    _republish_headers_from_snapshot(connection, context, repository, headers, aliases,
                                     'Gallery changed during full relation publication.')


def _ensure_gallery_projection_ready(config, *, connect=None, cancel_requested=None, view_state=None, allow_shared_seed=False):
    """Publish each common scope from its own coherent source snapshot.

    When every scope is already published from current relations, this returns
    before it loads the library's alias maps.

    While a relation rebuild is pending, the scopes first publish with the last
    published families, so watcher-found artists show at once (ungrouped until
    their relations exist); the rebuilt relations then change the source
    generation and the scopes publish again.
    """
    from music_app.services import library_browse_postgres as browse
    from music_app.services.relation_projection_postgres import (
        _raise_if_projection_cancelled, relation_projection_metadata_stale_reason,
    )
    repository = browse.PostgresLibraryBrowseRepository(config, connect=connect)
    scopes = ([view_state] if view_state is not None else
              [browse._root_sidebar_view_state(params) for params in ({}, {"gallery_scope": "new_arrivals"})])

    def published_and_current():
        with repository._connect_to_database() as connection:
            context = gallery_projection_context(connection)
            if not context or not all(_ready_header(connection, context, state) for state in scopes):
                return False
            # A ready header implies a complete relation structure, so the small
            # metadata object alone says whether a relation rebuild is still due.
            row = _first(connection.execute("""
                select metadata #> '{scan_cache,relation_projection}' as relation_projection
                from library.libraries where id = %(library_id)s
            """, {"library_id": context["library_id"]})) or {}
            return not relation_projection_metadata_stale_reason(row.get("relation_projection"))

    def publish_scopes():
        built = 0
        for state in scopes:
            _raise_if_projection_cancelled(cancel_requested)
            with repository._connect_to_database() as connection:
                connection.execute("set transaction isolation level repeatable read, read only")
                context = gallery_projection_context(connection)
                if not context:
                    return built
                if _ready_header(connection, context, state):
                    continue
                aliases = repository._load_relation_alias_maps(connection=connection)
                if not browse._relation_aliases_servable(aliases):
                    return built
                root_aliases = browse._root_browse_alias_to_canonical(aliases["alias_to_canonical"])
                missing_rows = repository._load_missing_album_rows(connection=connection)
                rows = connection.execute(browse._root_gallery_membership_sql(), browse._root_sidebar_params(state)).fetchall()
                missing = browse._missing_album_projection_payloads(missing_rows, view_state=state)
                snapshot = browse._prepare_root_gallery_snapshot(rows, missing, root_aliases, state)
            _raise_if_projection_cancelled(cancel_requested)
            options = {"allow_shared_seed": True} if allow_shared_seed else {}
            built += int(publish_gallery_projection(config, context, state, snapshot, connect=connect, **options))
        return built

    _raise_if_projection_cancelled(cancel_requested)
    if published_and_current():
        return {"built": 0}
    built = 0
    if repository._load_relation_alias_maps().get("projection_stale_reason"):
        from music_app.services.relation_projection_postgres import ensure_relation_projection_ready

        built = publish_scopes()
        ensure_relation_projection_ready(config, connect=connect, cancel_requested=cancel_requested)
    return {"built": built + publish_scopes()}
