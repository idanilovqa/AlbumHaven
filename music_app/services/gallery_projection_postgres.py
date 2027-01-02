"""Derived root membership; source data and the browse selector stay authoritative."""
from __future__ import annotations

from concurrent.futures import Future, TimeoutError as FutureTimeoutError
import hashlib
from itertools import accumulate, combinations
from collections import defaultdict
import json
import logging
from threading import Lock

from psycopg.types.json import Jsonb

from music_app.services import foreground_requests
from music_app.services.gallery_artist_tree import ARTIST_TREE_FIRST_WINDOW
from music_app.services.keyset_pages import pages_by_key
from music_app.services.library_roots import library_category_slugs

# v8 holds what two builders each held alone: v7's counted artist tree and track rollups (0374) and v6's
# same-name split labels. The tree lists, counts and ranks a split name's groups under their labels.
BUILDER_VERSION = "root-gallery-v8"
# Earlier builders whose stored occurrences and tree this code still reads. While the running builder's first
# header of a scope is prepared, theirs keeps serving (marked stale), so a builder bump never answers "Gallery is
# being prepared." when one exists. v7 differs only in artist names and order: a split name shows whole. v5 and
# v6 are left out: their payloads have no track_count or total_duration_seconds, so every card would show 0
# tracks, and their scopes have no counted tree to read a window from.
SERVABLE_PREVIOUS_BUILDER_VERSIONS = ("root-gallery-v7",)
_LOGGER = logging.getLogger(__name__)
_PENDING = {}
_PENDING_LOCK = Lock()
# The databases whose last catch-up by key was refused each time: their next relation drain repeats it.
_REFUSED_CATCH_UPS: set[str] = set()
_CATCH_UP_TRIES = 3
# Counts the queued runs that published a snapshot in this process. /status reports it, so an
# open page reloads its tree once per publication, whatever changed the gallery's sources.
_PROCESS_REVISION = 0
_PREPARATIONS: dict[str | tuple[str, str], Future] = {}
_PREPARATIONS_LOCK = Lock()
_OCCURRENCE_FIELDS = frozenset({
    "artist_id", "artist_name", "artist_sort_name", "album_id", "album_key",
    "album_title", "album_release_year", "featured_kind", "missing_album_key",
    # Each album's eligible track count and duration (v7): page cards and previews read them here.
    "track_count", "total_duration_seconds",
})


def gallery_projection_scope_key(view_state, builder_version=None):
    scope = {
        "builder_version": builder_version or BUILDER_VERSION,
        **{key: view_state.get(key) for key in ("gallery_scope", "visible_library_categories")},
    }
    selected_categories = set(scope.get("visible_library_categories") or ())
    scope["visible_library_categories"] = [
        category for category in library_category_slugs()
        if category in selected_categories
    ]
    return hashlib.sha256(json.dumps(scope, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def common_gallery_scope_params() -> tuple[dict[str, object], ...]:
    """Every root scope a gallery request can name: each Sources combination and the New Arrivals page.

    Startup builds them all; scans, the watcher and tag saves keep them current. No request builds a
    scope (owner rule: no whole-library work on a request), so a first switch to a combination reads
    a published scope like any other."""
    slugs = library_category_slugs()
    subsets = [list(subset) for size in range(1, len(slugs)) for subset in combinations(slugs, size)]
    return ({}, {"gallery_scope": "new_arrivals"}, *({"category": subset} for subset in subsets))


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
    } for row in foreground_requests.giving_way(projection_occurrences(snapshot))]


def _membership_installed(connection):
    row = _first(connection.execute(
        "select to_regclass('library.gallery_membership_headers') is not null as installed"))
    return isinstance(row, dict) and row.get("installed") is True


def _membership_header(connection, context, view_state, *, allow_stale=False, include_sidebar=True,
                       builder_version=None):
    builder_version = builder_version or BUILDER_VERSION
    generation = "" if allow_stale else "and source_generation = %(generation)s"
    params = {**context, "scope_key": gallery_projection_scope_key(view_state, builder_version),
              "builder_version": builder_version}
    # Only the tree's first window, by its sort index (0374): a later window is read by rank
    # (/api/library/artist-tree), never the whole tree.
    sidebar = "null::jsonb"
    if include_sidebar:
        sidebar = f"""coalesce((select jsonb_agg(jsonb_build_object(
            'artist',artist_name,'artist_display',artist_display,'count',occurrence_count)
            order by artist_sort, artist_id collate "C")
            from (select artist_name, artist_display, occurrence_count, artist_sort, artist_id
              from library.gallery_membership_artists artist
              where artist.library_id = header.library_id and artist.scope_key = header.scope_key
              order by artist_sort, artist_id collate "C" limit {ARTIST_TREE_FIRST_WINDOW}) first_window),
            '[]'::jsonb)"""
    header = _first(connection.execute(f"""
        select source_generation, revision, album_count, occurrence_count, artist_count, {sidebar} as sidebar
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


_UNREAD = object()


class GalleryPublicationConflict(RuntimeError):
    """Another writer moved the gallery generation or a membership header during this publication. Nothing
    was published; the journal keeps the albums, and its owner's drain publishes them (owner, 2026-12-07)."""


def gallery_membership_baseline(connection, *, context=None):
    """The projection context and membership headers a publication reads once and hands to the checks and
    patches below (two statements, one when the caller passes the ``context`` it already read); None without
    a context or before membership is installed."""
    context = context if context is not None else gallery_projection_context(connection)
    if not context or not context.get("incremental_membership"):
        return None
    return {"context": context,
            "headers": _membership_headers(connection, {**context, "builder_version": BUILDER_VERSION})}


def gallery_membership_headers_behind(connection, journal_floor_generation, *, baseline=_UNREAD):
    """Whether any header is behind the journal's earliest generation: a gap only a realignment fills."""
    if journal_floor_generation is None:
        return False
    baseline = gallery_membership_baseline(connection) if baseline is _UNREAD else baseline
    if baseline is None:
        return False
    headers = baseline["headers"]
    return not headers or any(header["source_generation"] < journal_floor_generation for header in headers)


def gallery_membership_baseline_ready(connection, expected_generation, *, baseline=_UNREAD):
    """Whether journaled changes from ``expected_generation`` can be patched into membership.

    False when membership was never built or was built at another generation (a
    restored database, an interrupted startup): only a full preparation rebuilds it.
    """
    if expected_generation is None:
        return True
    baseline = gallery_membership_baseline(connection) if baseline is _UNREAD else baseline
    if baseline is None:
        return True
    headers = baseline["headers"]
    return bool(headers) and all(header["source_generation"] == expected_generation for header in headers)


def patch_gallery_membership_in_transaction(
    connection, config, *, affected_album_ids, affected_album_keys,
    alias_to_canonical, expected_generation, expected_target_generation=None, baseline=_UNREAD,
    resolved_alias_names=None, change_log=None,
):
    """Publish changed memberships against an exact, previously ready baseline."""
    if expected_generation is None:
        return 0
    baseline = gallery_membership_baseline(connection) if baseline is _UNREAD else baseline
    if baseline is None:
        return 0
    context, headers = baseline["context"], baseline["headers"]
    if expected_target_generation is not None and context['generation'] != expected_target_generation:
        raise GalleryPublicationConflict('Library sources changed before gallery publication; retry reconciliation.')
    keys = sorted({str(key) for key in affected_album_keys if str(key)})
    if not headers or any(header["source_generation"] != expected_generation for header in headers):
        raise RuntimeError("Gallery membership baseline is unavailable; initialize or reconcile it before editing.")
    publish_all = _header_membership_publisher(connection, config, context, keys, affected_album_ids, alias_to_canonical,
                                               resolved_alias_names, change_log=change_log)
    if publish_all([(header, expected_generation) for header in headers]):
        raise GalleryPublicationConflict("Gallery membership baseline changed during inventory publication.")
    return len(headers)


def _header_membership_publisher(connection, config, context, keys, affected_album_ids, alias_to_canonical,
                                 resolved_alias_names=None, change_log=None):
    """Patches the affected albums into many headers at once, each from its own expected generation to the
    current one. Five statements at any header count (6.5, 11-23): the missing-album rows and the candidate
    rows once, every header's visibility in one statement, the aliases once, every header's patch in one
    statement. The aliases are not read when the caller already holds every published alias of the shown
    names: ``resolved_alias_names`` lists the names whose aliases ``alias_to_canonical`` holds. Returns
    ``publish_all(targets)``, which takes ``(header, expected_generation)`` pairs and returns the scope keys
    whose patch the database refused (a changed generation or baseline). With ``refuse_other_keys`` it refuses
    every one itself when an affected album has a key that is not among ``keys``: a save gave it another one since
    they were read, and the database would raise.

    With ``change_log`` (a relation publication's ``change_log_params``), the patch statement also writes the
    gallery change log, and ``change_log["written"]`` says it did."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services.scoped_relation_projection import published_aliases

    repository = browse.PostgresLibraryBrowseRepository(config)
    aliases = browse._root_browse_alias_to_canonical(alias_to_canonical)
    album_ids = sorted(set(affected_album_ids))
    # The affected albums' missing-album rows are the same for every header: loaded once per publication.
    missing_rows = repository._read_missing_album_rows(connection, album_keys=keys) if keys else []

    def publish_all(targets, *, refuse_other_keys=False):
        targets = [(header, expected, dict(header["view_state"])) for header, expected in targets]
        if not targets:
            return []
        # Every candidate row once, unfiltered by category; each header's visible albums then come from the
        # same visibility predicate the membership query applies, with that header's category set.
        rows = connection.execute(
            browse._root_gallery_membership_sql(candidate_albums_only=True),
            {**browse._root_sidebar_params({}), "gallery_album_ids": album_ids},
        ).fetchall() if keys else []
        if refuse_other_keys and not {str(row["album_key"]) for row in rows} <= set(keys):
            return [header["scope_key"] for header, _expected, _state in targets]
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
        shown_names = {
            *(str(row.get('artist_name') or '').strip() for header_rows, _missing in shown.values()
              for row in header_rows),
            *(str(album.get('album_artist') or 'Unknown Artist').strip() for _rows, missing in shown.values()
              for album in missing),
        } - {''}
        if resolved_alias_names is not None and shown_names <= set(resolved_alias_names):
            row_aliases = {name: alias_to_canonical[name] for name in shown_names if name in alias_to_canonical}
        else:
            row_aliases = published_aliases(connection, context['library_id'], shown_names)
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
        # A publication's change log rides in it (gallery_membership_catch_up.CHANGE_LOG_CTES).
        from music_app.services.gallery_membership_catch_up import CHANGE_LOG_CTES

        log_sql = f"with {CHANGE_LOG_CTES}" if change_log is not None else ""
        published = connection.execute(log_sql + """
            select patches.scope_key, library.patch_gallery_membership(
                %(library_id)s, patches.scope_key, patches.expected_generation, %(generation)s,
                %(builder_version)s, patches.revision, patches.view_state, %(affected_album_keys)s,
                patches.rows
            ) as published
            from jsonb_to_recordset(%(patches)s) as patches(
              scope_key text, expected_generation bigint, revision text, view_state jsonb, rows jsonb)
        """, {**context, "builder_version": BUILDER_VERSION, "affected_album_keys": keys,
              "patches": Jsonb(patches), **{key: value for key, value in (change_log or {}).items()
                                            if key.startswith("change_log_")}}).fetchall()
        if change_log is not None:
            change_log["written"] = True
        accepted = {row["scope_key"] for row in published if row.get("published") is True}
        return [header["scope_key"] for header, _expected, _state in targets if header["scope_key"] not in accepted]

    return publish_all


def patch_membership_per_header_in_transaction(
    connection, config, *, affected_album_ids, affected_album_keys,
    alias_to_canonical, journal_floor_generation, expected_target_generation=None, baseline=_UNREAD,
    resolved_alias_names=None, change_log=None,
):
    """Edits always save (R3/R4): each header is patched from its own generation.

    The journal holds every album changed since ``journal_floor_generation`` (its earliest row), so a
    header at or after that floor reaches the current generation by these albums alone. A header behind
    the floor has a gap the journal can't fill: it is left as it is and returned, and the journal owner's
    drain catches it up (``gallery_membership_catch_up``). Returns the scope keys of those headers.
    """
    if journal_floor_generation is None:
        return []
    baseline = gallery_membership_baseline(connection) if baseline is _UNREAD else baseline
    if baseline is None:
        return []
    context, headers = baseline["context"], baseline["headers"]
    if expected_target_generation is not None and context['generation'] != expected_target_generation:
        raise GalleryPublicationConflict('Library sources changed before gallery publication; retry reconciliation.')
    keys = sorted({str(key) for key in affected_album_keys if str(key)})
    publish_all = _header_membership_publisher(connection, config, context, keys, affected_album_ids, alias_to_canonical,
                                               resolved_alias_names, change_log=change_log)
    covered = [header for header in headers if header["source_generation"] >= journal_floor_generation]
    lagging = [header["scope_key"] for header in headers if header["source_generation"] < journal_floor_generation]
    # A header whose patch the database refuses is left to the journal owner, like one behind the floor;
    # the other headers and the save's committed edit are unaffected (6.5, 11-23).
    return lagging + publish_all([(header, header["source_generation"]) for header in covered])


_MEMBERSHIP_KEY = (("artist_id", "text"), ("album_key", "text"))
_MEMBERSHIP_COLUMNS = ("artist_sort", "artist_display", "album_year", "album_sort", "payload")
_MEMBERSHIP_PAGE_ROWS = 1000


def _album_keys_that_differ(connection, library_id, scope_key, desired):
    """The albums whose stored memberships in the scope are not the ``desired`` ones. Handing every album to
    patch_gallery_membership rewrote the whole scope for one changed row: 12 to 21 s with about 39,000 memberships."""
    wanted = {(row["artist_id"], row["album_key"]): row for row in foreground_requests.giving_way(desired)}
    differing = set()
    for page in pages_by_key(connection, "library.gallery_membership_entries",
                             {"library_id": library_id, "scope_key": scope_key}, _MEMBERSHIP_KEY,
                             _MEMBERSHIP_PAGE_ROWS, _MEMBERSHIP_COLUMNS):
        for stored in foreground_requests.giving_way(page):
            row = wanted.pop((stored["artist_id"], stored["album_key"]), None)
            if row is None or any(stored[name] != row[name] for name in _MEMBERSHIP_COLUMNS):
                differing.add(stored["album_key"])
    differing.update(album_key for _artist_id, album_key in wanted)
    return differing


def _artists_counted_wrong(connection, library_id, scope_key):
    """The artists whose stored row does not count the memberships the scope holds, or is missing. One statement.
    Only logged, because patch_gallery_membership never repairs them: a row left over for an artist without any
    membership (it touches only artists of the memberships it writes or removes), and a wrong total of the scope or
    of its artist tree (it moves totals, it does not count them). For the same reason a missing row that comes back
    adds one to those totals, as it did when every album was handed over."""
    row = _first(connection.execute("""
        with held as (
          select artist_id, count(*) as memberships from library.gallery_membership_entries
          where library_id=%(library_id)s and scope_key=%(scope_key)s group by artist_id),
        artist as (
          select artist_id, occurrence_count from library.gallery_membership_artists
          where library_id=%(library_id)s and scope_key=%(scope_key)s),
        counted as (
          select coalesce(array_agg(held.artist_id) filter (
              where held.artist_id is not null and held.memberships is distinct from artist.occurrence_count),
              '{}') as wrong,
            count(*) filter (where held.artist_id is null) as leftover,
            count(artist.artist_id) as artists, coalesce(sum(held.memberships), 0) as memberships
          from held full join artist on artist.artist_id=held.artist_id)
        select counted.wrong, counted.leftover,
          counted.artists <> header.artist_count or counted.memberships <> header.occurrence_count
            or (header.artist_tree_ready and (
              counted.artists <> (select coalesce(sum(artist_count), 0) from library.gallery_artist_tree_blocks
                where library_id=%(library_id)s and scope_key=%(scope_key)s)
              or counted.artists <> (select coalesce(sum(artist_count), 0) from library.gallery_artist_tree_upper_blocks
                where library_id=%(library_id)s and scope_key=%(scope_key)s))) as totals_wrong
        from counted join library.gallery_membership_headers header
          on header.library_id=%(library_id)s and header.scope_key=%(scope_key)s
        """, {"library_id": library_id, "scope_key": scope_key})) or {}
    wrong = set(row.get("wrong") or ())
    if wrong or row.get("leftover") or row.get("totals_wrong"):
        _LOGGER.warning("Gallery scope %s: %s artists were counted wrong and are written again. Not repaired: %s artists "
                        "without a membership; its totals were %s.", scope_key[:8], len(wrong), row.get("leftover"),
                        "wrong" if row.get("totals_wrong") else "right")
    return wrong


def _republish_headers_from_snapshot(connection, context, repository, headers, alias_maps, conflict_message):
    """Republish each header from a complete snapshot of the current sources in this transaction: the memberships of
    the albums that differ from the stored ones, the removed ones included, compare-and-swapped from the header's own
    source generation so a concurrent writer's newer generation is never acknowledged. An artist whose stored row counts
    its memberships wrong is written again with them. A refusal raises ``conflict_message``."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services.relation_projection_postgres import json_by_item

    missing_rows = repository._load_missing_album_rows(connection=connection)
    differing = []
    for header in headers:
        state = dict(header["view_state"])
        rows = browse._with_alias_names(alias_maps, connection.execute(
            browse._root_gallery_membership_sql(), browse._root_sidebar_params(state)).fetchall())
        missing = browse._missing_album_projection_payloads(missing_rows, view_state=state)
        browse._include_missing_album_artists(alias_maps, missing)
        snapshot = browse._prepare_root_gallery_snapshot(rows, missing, browse._root_alias_view(alias_maps), state)
        desired = membership_rows(snapshot)
        keys = _album_keys_that_differ(connection, context["library_id"], header["scope_key"], desired)
        uncounted = _artists_counted_wrong(connection, context["library_id"], header["scope_key"])
        recounted = {row["album_key"] for row in desired if row["artist_id"] in uncounted}

        def patch(expected, album_keys, rows):
            published = _first(connection.execute("""select library.patch_gallery_membership(
                %(library_id)s,%(scope_key)s,%(expected)s,%(generation)s,%(builder)s,
                %(revision)s,%(view_state)s,%(keys)s,%(rows)s) as published""", {
                **context, "scope_key": header["scope_key"], "expected": expected,
                "builder": BUILDER_VERSION, "revision": snapshot["revision"], "view_state": Jsonb(state),
                "keys": sorted(album_keys), "rows": Jsonb(rows, dumps=json_by_item),
            }))
            if not published or not published.get("published"):
                raise RuntimeError(conflict_message)

        expected = header["source_generation"]
        if recounted:
            # The function writes nothing for albums whose memberships are right already: they go and come back.
            patch(expected, recounted, [])
            expected = context["generation"]
        handed_over = keys | recounted
        patch(expected, handed_over, [row for row in desired if row["album_key"] in handed_over])
        differing.append(len(keys))
    _LOGGER.info("Gallery scopes published again: %s; albums that differed in each: %s", len(headers), differing)


def _first(cursor):
    if callable(getattr(cursor, "fetchone", None)):
        return cursor.fetchone()
    rows = cursor.fetchall()
    return rows[0] if rows else None


def gallery_projection_context(connection):
    """The local library's gallery generation and publication count (0416), one keyed statement; None without its
    projection state row.

    The projection tables (0086; occurrence revision 0094) are part of every migrated database; only the
    incremental membership flag is still probed, inline."""
    return _first(connection.execute(GALLERY_PROJECTION_CONTEXT_SQL))


GALLERY_PROJECTION_CONTEXT_SQL = """
    select state.library_id, state.generation, state.publication_revision,
      to_regclass('library.gallery_membership_headers') is not null as incremental_membership
    from app.bootstrap_owners owner
    join library.libraries library on library.owner_account_id = owner.account_id
      and library.name = 'Local Library' and library.library_kind = 'local'
    join library.gallery_projection_state state on state.library_id = library.id
    where owner.owner_key = 'local-bootstrap-owner'
"""


def gallery_tree_revision(connection, context):
    """The revision of what the published artist trees list: the gallery generation, marked as behind while a
    header of the current builder lags it or the background catch-up still has albums to publish (its first batch
    already moves the headers). It moves when an edit is published, once when an edit leaves the published headers
    behind (the tree then serves the last published list), and once when the catch-up or the full relation
    publication brings the last of them up to date, never per catch-up batch (owner, 2026-12-08 and 2026-12-17).
    Keyed reads: the current builder's lowest header generation, which the header triggers keep (0461), and the
    library's catch-up cursor (0344)."""
    if not context.get("incremental_membership"):
        return str(context["generation"])
    row = _first(connection.execute("""
        select exists (
          select 1 from library.gallery_header_generations
          where library_id = %(library_id)s and builder_version = %(builder_version)s
            and lowest_generation < %(generation)s
        ) or exists (
          select 1 from library.gallery_membership_catch_up where library_id = %(library_id)s
        ) as behind
    """, {**context, "builder_version": BUILDER_VERSION})) or {}
    return f"{context['generation']}-behind" if row.get("behind") else str(context["generation"])


def _ready_header(connection, context, view_state, *, include_sidebar=True):
    if context.get("incremental_membership"):
        return _membership_header(connection, context, view_state, include_sidebar=include_sidebar)
    return _first(connection.execute("""
        select revision, sidebar, album_count, occurrence_count
        from library.gallery_projection_snapshots
        where library_id = %(library_id)s and scope_key = %(scope_key)s
          and source_generation = %(generation)s and builder_version = %(builder_version)s
    """, {**context, "scope_key": gallery_projection_scope_key(view_state), "builder_version": BUILDER_VERSION}))


def _latest_compatible_header(connection, context, view_state, builder_version=None, *, include_sidebar=True):
    builder_version = builder_version or BUILDER_VERSION
    if context.get("incremental_membership"):
        return _membership_header(connection, context, view_state, allow_stale=True, include_sidebar=include_sidebar,
                                  builder_version=builder_version)
    return _first(connection.execute("""
        select source_generation, revision, sidebar, album_count, occurrence_count
        from library.gallery_projection_snapshots
        where library_id = %(library_id)s and scope_key = %(scope_key)s
          and builder_version = %(builder_version)s
        order by source_generation desc
        limit 1
    """, {**context, "scope_key": gallery_projection_scope_key(view_state, builder_version),
          "builder_version": builder_version}))


def _servable_header(connection, context, view_state, *, allow_stale, include_sidebar=True):
    """The snapshot or membership header to serve, its scope key and whether it is stale: the
    current one, else (when stale is allowed) this builder's newest, else the newest of a
    servable previous builder."""
    header = _ready_header(connection, context, view_state, include_sidebar=include_sidebar)
    if header or not allow_stale:
        return header, gallery_projection_scope_key(view_state), False
    for builder_version in (BUILDER_VERSION, *SERVABLE_PREVIOUS_BUILDER_VERSIONS):
        header = _latest_compatible_header(connection, context, view_state, builder_version,
                                           include_sidebar=include_sidebar)
        if header:
            return header, gallery_projection_scope_key(view_state, builder_version), True
    return None, gallery_projection_scope_key(view_state), False


def load_gallery_projection_sidebar(connection, view_state, *, context=None, allow_stale=False):
    """The first window of the scope's published tree, its album count and its artist count: the current header's,
    else a servable previous builder's of the current library generation while the running builder's is prepared.
    With ``allow_stale`` a header an edit has moved the generation past still answers, as it does for the page
    (``load_gallery_projection_page``) until its owner republishes it. None when no such header was ever published.
    Later windows are read by rank (gallery_artist_tree)."""
    context = context if context is not None else gallery_projection_context(connection)
    if not context:
        return None
    header, _scope_key, stale = _servable_header(connection, context, view_state, allow_stale=True)
    if not header or (stale and not allow_stale and header.get("source_generation") != context.get("generation")):
        return None
    sidebar = [dict(item) for item in list(header.get("sidebar") or [])]
    return sidebar[:ARTIST_TREE_FIRST_WINDOW], int(header["album_count"]), _header_artist_count(header, sidebar)


def load_gallery_projection_preview_entries(connection, view_state, artist_names, *, per_artist, context=None):
    """Each named artist's first ``per_artist`` albums of the scope, in gallery order, from its membership entries:
    their payloads, which carry each album's eligible track count and duration (v7). Each artist is one keyed read
    of gallery_membership_order_idx; its missing albums are not among them. Empty without membership."""
    from music_app.services import library_browse_postgres as browse

    context = context if context is not None else gallery_projection_context(connection)
    identities = list(dict.fromkeys(
        identity for identity in (browse._row_artist_identity({"artist_name": name}) for name in artist_names)
        if identity))
    if not context or not context.get("incremental_membership") or not identities or per_artist <= 0:
        return []
    # The scope the tree was served from: a servable previous builder's until the running one's is published.
    for builder_version in (BUILDER_VERSION, *SERVABLE_PREVIOUS_BUILDER_VERSIONS):
        entries = _preview_entries(connection, context["library_id"], gallery_projection_scope_key(
            view_state, builder_version), identities, per_artist)
        if entries:
            return entries
    return []


def _preview_entries(connection, library_id, scope_key, identities, per_artist):
    return [dict(row["payload"]) for row in connection.execute("""
        select entry.payload
        from unnest(%(artist_ids)s::text[]) with ordinality as wanted(artist_id, position)
        cross join lateral (
          -- One artist by its key (a limit keeps it a keyed lookup, never a read of the scope's artists).
          select artist_sort from library.gallery_membership_artists
          where library_id = %(library_id)s and scope_key = %(scope_key)s and artist_id = wanted.artist_id
          limit 1
        ) artist
        cross join lateral (
          select payload, album_year, album_sort, album_key from library.gallery_membership_entries
          where library_id = %(library_id)s and scope_key = %(scope_key)s
            and artist_sort = artist.artist_sort and artist_id = wanted.artist_id collate "C"
            and not (payload ? 'missing_album_key')
          order by album_year, album_sort, album_key collate "C"
          limit %(per_artist)s
        ) entry
        order by wanted.position, entry.album_year, entry.album_sort, entry.album_key collate "C"
    """, {"library_id": library_id, "scope_key": scope_key,
          "artist_ids": identities, "per_artist": per_artist}).fetchall()]


# One page of an Album Top, as long as a playlist's.
SAVED_LIST_PAGE = 200


def load_saved_list_occurrences(connection, context, view_state, list_id, *, cursor="", rated=None):
    """One page of an Album Top in the order shown: its albums' stored occurrences, each with its number in the whole
    top, where the next page starts (None at the end), and how many albums `rated` leaves (None without it).
    None when the scope was never published. `rated` keeps the albums with a rating, or those without one."""
    if not context or not context.get("incremental_membership"):
        return None
    # The scope that is served: a previous builder's until the running one's is published.
    header, scope_key, _stale = _servable_header(connection, context, view_state, allow_stale=True, include_sidebar=False)
    if not header:
        return None
    place, _, number = str(cursor or "").partition("-")
    place, number = (int(place), int(number)) if place.isdecimal() and number.isdecimal() else (0, 0)
    parameters = {"library_id": context["library_id"], "scope_key": scope_key,
                  "list_id": list_id, "place": place, "number": number, "limit": SAVED_LIST_PAGE + 1, "rated": rated}
    shown = """
        select items.place, albums.album_key, entry.payload
        from app.saved_list_items items
        join library.local_tracks tracks on tracks.id = items.track_id
        join library.local_albums albums on albums.id = tracks.album_id
        cross join lateral (
          select payload from library.gallery_membership_entries
          where library_id = %(library_id)s and scope_key = %(scope_key)s and album_key = albums.album_key
            and not (payload ? 'missing_album_key')
          limit 1
        ) entry
        where items.list_id = %(list_id)s"""
    if rated is None:
        # The cursor carries the number reached: a later page counts nothing before it.
        rows = connection.execute(
            shown + " and items.place > %(place)s order by items.place limit %(limit)s", parameters).fetchall()
        numbered = [(number + index, row) for index, row in enumerate(rows, 1)]
    else:
        # A number is the album's in the whole top, so the top's own entries are counted, each read by key. The
        # stars on a card are the library owner's.
        rows = connection.execute(f"""
            with shown as materialized ({shown}),
            numbered as (
              select shown.*, row_number() over (order by place) as number,
                     exists (select 1 from app.album_ratings ratings
                             join library.libraries on library.libraries.id = ratings.library_id
                               and library.libraries.owner_account_id = ratings.account_id
                             where ratings.library_id = %(library_id)s and ratings.album_key = shown.album_key
                               and ratings.rating is not null) as rated
              from shown),
            kept as (select *, count(*) over () as kept from numbered where rated = %(rated)s)
            select * from kept where place > %(place)s order by place limit %(limit)s""", parameters).fetchall()
        numbered = [(row["number"], row) for row in rows]
    page = numbered[:SAVED_LIST_PAGE]
    following = f"{page[-1][1]['place']}-{page[-1][0]}" if len(rows) > SAVED_LIST_PAGE else None
    kept = None if rated is None else rows[0]["kept"] if rows else 0
    return [(number, row["payload"]) for number, row in page], following, kept


def _header_artist_count(header, sidebar):
    # A membership header counts its artists (0371); a legacy snapshot stores its whole tree.
    if header.get("incremental_membership"):
        return None if header.get("artist_count") is None else int(header["artist_count"])
    return len(sidebar)


def _page_sidebar(header):
    """A legacy snapshot's stored tree, cut to its first window as a membership header reads it."""
    sidebar = header.get("sidebar")
    return None if sidebar is None else list(sidebar)[:ARTIST_TREE_FIRST_WINDOW]


def _with_tree_count(result, header):
    """A page that read the tree's first window says how many artists the tree holds (``artist_count`` in its
    metadata): the window is not the tree."""
    if result is not None and result[1] is not None:
        result[3]["artist_count"] = _header_artist_count(header, header.get("sidebar") or [])
    return result


def load_gallery_projection_counts(connection, view_state, *, context=None):
    """The scope's artist and album counts from its last published header, read by key, without its tree; None
    when no header was ever published (audit 2026-12-09 H3, S4). The artist count is None on a header published
    before migration 0371 until the scope's next full seed counts it: never a count of its artists here."""
    context = context if context is not None else gallery_projection_context(connection)
    if not context:
        return None
    header, _scope_key, _stale = _servable_header(
        connection, context, view_state, allow_stale=True, include_sidebar=False)
    if not header:
        return None
    return _header_artist_count(header, header.get("sidebar") or []), int(header["album_count"])


def _load_membership_page(connection, context, view_state, params, header, *, stale=False, scope_key=None):
    """``scope_key`` names the header's scope: a servable previous builder's while the current one is prepared."""
    from music_app.services.library_browse_postgres import GalleryProjectionPending

    scope_key = scope_key or gallery_projection_scope_key(view_state)
    try:
        return _read_membership_page(connection, context, view_state, params, header, stale=stale, scope_key=scope_key)
    except ValueError:
        # A writer may commit between the header, boundaries and page queries.
        # Use the existing retryable response instead of blaming the client's
        # cursor or anchor for a mixed READ COMMITTED snapshot.
        current = _first(connection.execute("""
            select revision from library.gallery_membership_headers
            where library_id = %(library_id)s and scope_key = %(scope_key)s
        """, {"library_id": context["library_id"], "scope_key": scope_key}))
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


def _read_membership_page(connection, context, view_state, params, header, *, stale=False, scope_key=None):
    from music_app.services import library_browse_postgres as browse
    from music_app.services.library_inventory_postgres import local_inventory_identity_key

    base = {"library_id": context["library_id"], "scope_key": scope_key or gallery_projection_scope_key(view_state),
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
    previous_end = browse._root_gallery_previous_end(params, offset, count)
    end = min(count, offset + size)
    if previous_end is not None:
        # A previous page ends where the page that issued its cursor starts, an artist's first entry, and
        # starts at the artist holding the entry one page length above that end, so it spans at most ``size``
        # artists; any other cursor is refused.
        ends = list(accumulate((int(artist["occurrence_count"]) for artist in _membership_artists_from(
            connection, base, start_key and start_key[0], before=False, limit=size,
        )), initial=offset))
        if previous_end not in ends or not offset <= max(0, previous_end - size) < ends[1]:
            raise ValueError("Invalid gallery cursor.")
        end = previous_end
    elif group_bounded and end > offset:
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
            previous_cursor = browse._root_gallery_cursor(
                header["revision"], previous_offset, (previous_artist, None), end=offset)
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
        _root_gallery_page_metadata, _root_gallery_previous_end,
        load_keyed_alias_maps, _root_alias_view, _canonical_artist_name,
    )
    from music_app.services.search_alias_maps import include_alias_names
    context = context if context is not None else gallery_projection_context(connection)
    if not context:
        return None
    header, scope_key, stale = _servable_header(
        connection, context, view_state, allow_stale=allow_stale, include_sidebar=include_sidebar)
    if not header:
        return None
    if header.get("incremental_membership"):
        return _with_tree_count(_load_membership_page(connection, context, view_state, params, header, stale=stale,
                                                      scope_key=scope_key), header)
    count = int(header["occurrence_count"])
    anchor_artist = str(params.get("gallery_anchor_artist") or "").strip()
    requested_artist = anchor_artist
    if anchor_artist and not params.get("gallery_cursor") and not stale:
        # By key: the anchor artist's own aliases (owner, 12-04).
        alias_maps = load_keyed_alias_maps(connection)
        include_alias_names(alias_maps, [anchor_artist])
        anchor_artist = _canonical_artist_name(anchor_artist, _root_alias_view(alias_maps))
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
            "scope_key": scope_key,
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
    previous_end = _root_gallery_previous_end(params, nominal_offset, count)
    if previous_end is not None:
        # A previous page ends where the page that issued its cursor starts, an artist's first entry, and
        # starts at the artist holding the entry one page length above it; any other cursor is refused.
        if artist_bounds(max(0, previous_end - size))[0] != nominal_offset or (
                previous_end < count and artist_bounds(previous_end)[0] != previous_end):
            raise ValueError("Invalid gallery cursor.")
        offset, end = nominal_offset, previous_end
    elif count and group_bounded:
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
    """, {"library_id": context["library_id"], "scope_key": scope_key,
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
                previous_cursor = _root_gallery_cursor(header["revision"], previous_offset, end=offset)
        metadata.update({"previous_cursor": previous_cursor, "has_previous": previous_cursor is not None})
    metadata.update(_root_gallery_anchor_metadata(page, anchor_artist, anchor_offset, requested_artist=requested_artist))
    if stale:
        metadata.update({
            "projection_stale": True,
            "source_generation": int(header["source_generation"]),
        })
    return _with_tree_count((page, _page_sidebar(header), int(header["album_count"]), metadata), header)


def _servable_previous_scope_keys():
    """Each common scope's key under every servable previous builder, beside its key under the running one."""
    from music_app.services.library_browse_postgres import _root_sidebar_view_state

    states = [_root_sidebar_view_state(params) for params in common_gallery_scope_params()]
    pairs = [(gallery_projection_scope_key(state, version), gallery_projection_scope_key(state))
             for version in SERVABLE_PREVIOUS_BUILDER_VERSIONS for state in states]
    return {"previous_keys": [previous for previous, _running in pairs],
            "running_keys": [running for _previous, running in pairs]}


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
        if not (row and row.get("published")):
            return False
        # The running builder's full seed retires the headers earlier builders published, with their rows (0461): a
        # library keeps one set of headers. A servable previous builder's scope still answers until the running
        # builder publishes that scope, so they all go with the last one published.
        connection.execute("""
            select library.retire_other_gallery_builders(%(library_id)s, %(builder_version)s)
            where not exists (
              select 1 from unnest(%(previous_keys)s::text[], %(running_keys)s::text[]) scope(previous_key, running_key)
              join library.gallery_membership_headers previous
                on previous.library_id = %(library_id)s and previous.scope_key = scope.previous_key
              where not exists (
                select 1 from library.gallery_membership_headers running
                where running.library_id = %(library_id)s and running.scope_key = scope.running_key))
        """, {"library_id": context["library_id"], "builder_version": BUILDER_VERSION,
              **_servable_previous_scope_keys()})
        return True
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


def _queue(config, key, action, *, trailing=False, allow_shared=False):
    if (config.get("SHARED_LIBRARY_BROWSE_ONLY") and not allow_shared) or not config.get("ALBUM_HAVEN_APP_DATABASE_URL"):
        return None
    from music_app.services.cache import _CACHE_WRITE_EXECUTOR
    from music_app.services.runtime_shutdown import runtime_shutdown_requested
    if runtime_shutdown_requested():
        # The executor takes no work once the app stops (a cover run in flight ends by queueing its drain). No
        # slot is taken and nothing is lost: the albums stay journaled and the next start replays the journal.
        _LOGGER.info("Gallery projection %s not queued: the app is stopping; the journal keeps its albums", key)
        return None
    identity = (config["ALBUM_HAVEN_APP_DATABASE_URL"], key)
    with _PENDING_LOCK:
        if identity in _PENDING:
            if trailing:
                _PENDING[identity] = action
            return None
        _PENDING[identity] = None
    try:
        future = _CACHE_WRITE_EXECUTOR.submit(action)
    except Exception:
        with _PENDING_LOCK:
            _PENDING.pop(identity, None)
        _LOGGER.exception("Gallery projection could not be queued; a later request may retry")
        return None

    def finished(completed):
        global _PROCESS_REVISION
        with _PENDING_LOCK:
            following = _PENDING.pop(identity)
        try:
            result = completed.result()
            # A run that published advances the revision /status reports (split-name labels, 0258).
            if (result.get("built") if isinstance(result, dict) else result):
                with _PENDING_LOCK:
                    _PROCESS_REVISION += 1
        except Exception:
            _LOGGER.exception("Gallery projection publication failed; a later request may retry")
        # A follow-up was queued by a later write, not by this run: it runs whether or not this one failed.
        if following is not None:
            _queue(config, key, following, trailing=trailing, allow_shared=allow_shared)
    future.add_done_callback(finished)
    return future


def gallery_process_revision() -> int:
    """Lock-free, for /status: the queued runs that published a snapshot in this process."""
    return _PROCESS_REVISION


def refresh_gallery_projection_if_out_of_date(config, *, connect=None) -> bool:
    """Queue a refresh when the library gallery's sources changed since it was published, as a
    MusicBrainz match that labels a split name does. Three small reads when it is current."""
    from music_app.services.library_browse_postgres import _connect, _root_sidebar_view_state

    if config.get("SHARED_LIBRARY_BROWSE_ONLY") or not config.get("ALBUM_HAVEN_APP_DATABASE_URL"):
        return False
    with (connect or _connect)(config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
        context = gallery_projection_context(connection)
        if not context or _ready_header(connection, context, _root_sidebar_view_state({})):
            return False
    # Off the request path (the enrichment worker's pass). A change that journaled its albums is published by
    # the keyed drain, which catches every header up; the full refresh leaves journaled albums to that drain and
    # publishes nothing while they wait, so it alone left such a gallery out of date. The full refresh still
    # catches up a header behind a change that journaled nothing.
    queue_journaled_relation_drain(config, connect=connect)
    schedule_full_gallery_projection_refresh(config, connect=connect)
    return True


def queue_journaled_relation_drain(config, *, connect=None, replay_connect=None):
    """The owner of a committed write's journaled albums (library.local_relation_dirty_albums) outside a scan,
    the watcher and startup: the keyed incremental drain, queued off the response path. It also retries the
    catch-up of any verified save whose back-off has run out (owner's rule, 2026-11-23)."""
    from music_app.services.tag_edit_catch_up import retry_waiting_catch_ups

    retry_waiting_catch_ups()
    # A writer on its own connection factory (the structural save) passes it; the others use the default.
    options = {} if connect is None else {"connect": connect}
    if replay_connect is not None:
        options["replay_connect"] = replay_connect
    return _schedule_gallery_projection_refresh(config, incremental_membership=True, **options)


def schedule_full_gallery_projection_refresh(config, *, connect=None):
    """After a snapshot save (a full scan's publication, a hydration repair) or a targeted inventory mutation:
    builds a common scope that has no header and catches every lagging header up by key. A scoped save queues
    `queue_journaled_relation_drain` instead; the freeze guard forbids this form on those saves by this name
    (backlog case 31)."""
    return _schedule_gallery_projection_refresh(config, connect=connect)


def _schedule_gallery_projection_refresh(config, *, connect=None, incremental_membership=False, replay_connect=None):
    # The journal drain and the full refresh are separate single-flight slots: a trailing one never replaces
    # the other's queued run.
    key = "drain" if incremental_membership else "refresh"
    options = {"connect": connect}

    def build():
        if not incremental_membership:
            return ensure_gallery_projection_ready(config, **options)
        return drain_journaled_relations(config, connect=connect, replay_connect=replay_connect)

    return _queue(config, key, build, trailing=True, allow_shared=incremental_membership)


def drain_journaled_relations(config, *, connect=None, progress=None, replay_connect=None):
    """The keyed incremental drain of the journaled albums, on the caller's thread: the queued drain's body,
    and a quick scan's end, which reports the scan finished only once its albums' relations are published.
    The replay holds one connection for all its batches: `replay_connect` opens it when it is not `connect`'s."""
    from music_app.services.relation_projection_postgres import RelationReconciliationRequired
    from music_app.services.relation_reconciliation import request_relation_reconciliation
    from music_app.services.scoped_relation_projection import ensure_pending_relation_projection_ready
    from music_app.services import album_separation_drain, series_tree_projection

    # The Series tree's marked albums (0398) and the albums queued for separation (0464) go to their own
    # background passes: one queue call each.
    series_tree_projection.queue_maintenance(config)
    album_separation_drain.queue_drain(config)
    try:
        # By key only: proving the legacy contract is the reconciliation owner's one-time, parkable backfill.
        result = ensure_pending_relation_projection_ready(
            config, connect=replay_connect or connect, keyed_only=True, progress=progress)
    except RelationReconciliationRequired as refusal:
        _LOGGER.warning("Journaled relation changes handed to the reconciliation owner: %s", refusal)
        request_relation_reconciliation(config)
        return {"initialized": True, "updated": False, "reconciliation_requested": True}
    # Keyed only: the drain never rebuilds the gallery in full (startup owns initialization). A header whose gap
    # the change log does not cover catches up in the background, batch by batch (0344).
    with _PENDING_LOCK:
        refused = config.get("ALBUM_HAVEN_APP_DATABASE_URL") in _REFUSED_CATCH_UPS
    if refused or ((result or {}).get("gallery_catch_up") or {}).get("refused"):
        # Refused again, it waits for the next drain: the save that got in between queues one.
        _catch_up_headers_by_key(config, connect, queue_if_refused=False)
    else:
        start_queued_gallery_catch_up(config, connect=connect)
    return result


def refresh_gallery_after_quick_scan(config, *, connect=None):
    """A quick scan's end (owner, 12-04): its own albums were published by the keyed drain. A startup preparation
    still running read the library before the scan (FTC-OPS-016), so it is joined first; then every header behind
    the current generation catches up by key, or in the background catch-up. Never a whole-scope rebuild."""
    if config.get("SHARED_LIBRARY_BROWSE_ONLY"):
        return {"caught_up": [], "queued": [], "refused": []}
    identity = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    with _PREPARATIONS_LOCK:
        running = [future for key, future in _PREPARATIONS.items()
                   if key == identity or (isinstance(key, tuple) and key[0] == identity)]
    for future in running:
        try:
            future.result()
        except Exception:
            _LOGGER.warning("A startup gallery preparation failed while a scan ended; catching up by key.",
                            exc_info=True)
    return _catch_up_headers_by_key(config, connect)


def _catch_up_headers_by_key(config, connect, *, queue_if_refused=True):
    """Every header behind the current generation catches up with the albums the change log names; one whose gap
    the log does not cover goes to the background catch-up, batch by batch.

    A save committed meanwhile moves the generation, and the database refuses the patch: it is tried again from the
    newest state, ``_CATCH_UP_TRIES`` times in all. Refused each time, it stays with the relation drain, which
    repeats it: the albums it carries are in no journal, so no other drain would bring them."""
    from music_app.services import gallery_membership_catch_up as catch_up
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository(config, connect=connect)
    with repository._connect_to_database() as connection:
        for tried in range(_CATCH_UP_TRIES):
            result = catch_up.catch_up_lagging_headers(connection, config, read_current_keys=tried > 0)
            connection.commit()
            if not result["refused"]:
                break
    database_url = config.get("ALBUM_HAVEN_APP_DATABASE_URL")
    with _PENDING_LOCK:
        _REFUSED_CATCH_UPS.discard(database_url)
        if result["refused"]:
            _REFUSED_CATCH_UPS.add(database_url)
    if result["refused"]:
        _LOGGER.warning("The catch-up of %s gallery scope(s) was refused %s times: saves changed the gallery meanwhile."
                        " The next relation drain repeats it.", len(result["refused"]), _CATCH_UP_TRIES)
        if queue_if_refused:
            queue_journaled_relation_drain(config, connect=connect)
    start_queued_gallery_catch_up(config, connect=connect)
    return result


def start_queued_gallery_catch_up(config, *, connect=None):
    """Start (or resume) the background catch-up when its cursor row waits; one short keyed read otherwise."""
    from music_app.services import gallery_membership_catch_up as catch_up
    from music_app.services import library_browse_postgres as browse

    if config.get("SHARED_LIBRARY_BROWSE_ONLY"):
        return False
    repository = browse.PostgresLibraryBrowseRepository(config, connect=connect)
    try:
        with repository._connect_to_database() as connection:
            installed = _first(connection.execute(
                "select to_regclass('library.gallery_membership_catch_up') is not null as installed"))
            waiting = bool(installed and installed.get("installed")) and _first(connection.execute(
                "select exists (select 1 from library.gallery_membership_catch_up) as waiting")).get("waiting")
    except Exception:
        # Never fails the drain or start-up that asked: the cursor stays and the next one starts it.
        _LOGGER.warning("The gallery catch-up could not be checked; the next drain or start-up retries.", exc_info=True)
        return False
    if not waiting:
        return False
    return catch_up.start_queued_catch_up(config, repository._connect_to_database)


def ensure_gallery_projection_ready(config, *, connect=None, cancel_requested=None, view_state=None):
    """Share one background preparation across startup and queued refreshes.

    A caller that joins a preparation already running takes its result when the library is still at the source
    snapshot that preparation started from (keyed reads). When it changed meanwhile (a scan's final publication
    queues its refresh while startup is still building, FTC-OPS-016), the preparation's scopes can be a
    generation behind, or it published nothing while the relations were not servable: the joiner checks again
    and builds only the scopes still missing."""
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
            future.source_snapshot = {}
            _PREPARATIONS[identity] = future
    if not owns_preparation:
        while True:
            _raise_if_projection_cancelled(cancel_requested)
            try:
                joined = future.result(timeout=0.1)
                break
            except FutureTimeoutError:
                if future.done():
                    raise
        started_from = future.source_snapshot
        if "token" in started_from and started_from["token"] == _current_gallery_source_token(config, connect):
            return joined
        return ensure_gallery_projection_ready(
            config, connect=connect, cancel_requested=cancel_requested, view_state=view_state,
        )
    try:
        result = _ensure_gallery_projection_ready(
            config, connect=connect, cancel_requested=cancel_requested, view_state=view_state,
            source_snapshot=future.source_snapshot,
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
            for params in common_gallery_scope_params()
        ):
            raise RuntimeError("Gallery membership changed during initial publication; startup is not ready.")
    return result


def finish_full_relation_publication(connection, config, relation_views):
    """Refresh existing gallery scopes before clearing a full writer's journal."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services.album_top_updates import note_changed_albums

    context = gallery_projection_context(connection)
    if not context or not context["incremental_membership"]:
        return
    note_changed_albums(connection, context["library_id"], None)
    _refresh_all_stray_duplicate_ownership(connection)
    # The running builder's headers only: a previous builder's still-served header takes no patch.
    headers = _membership_headers(connection, {**context, "builder_version": BUILDER_VERSION})
    repository = browse.PostgresLibraryBrowseRepository(config)
    # This transaction already owns a complete relation snapshot (a full writer, never a request). A gallery
    # failure rolls back both the replacement and this journal acknowledgement.
    connection.execute('delete from library.local_relation_dirty_albums where library_id=%s',
                       (context['library_id'],))
    _republish_headers_from_snapshot(connection, context, repository, headers, relation_views,
                                     'Gallery changed during full relation publication.')


def _gallery_source_snapshot(connection):
    """The projection context and the token of the library state a preparation reads from: its source
    generation and relation metadata (keyed reads). Both are None without a context."""
    context = gallery_projection_context(connection)
    if not context:
        return None, None
    row = _first(connection.execute("""
        select metadata #> '{scan_cache,relation_projection}' as relation_projection
        from library.libraries where id = %(library_id)s
    """, {"library_id": context["library_id"]})) or {}
    return context, (context["generation"], row.get("relation_projection"))


def root_gallery_header_missing(config) -> bool:
    """Whether the root scope has no header a page could serve, stale or current: until the start-up preparation
    publishes it, the root page and its tree answer pending. Keyed reads on a pooled lease."""
    from music_app.services import library_browse_postgres as browse
    with browse.PostgresLibraryBrowseRepository(config)._browse_connection_context() as connection:
        context = gallery_projection_context(connection)
        return bool(context) and not _servable_header(
            connection, context, browse._root_sidebar_view_state(None), allow_stale=True, include_sidebar=False,
        )[0]


def _current_gallery_source_token(config, connect=None):
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository(config, connect=connect)
    with repository._connect_to_database() as connection:
        return _gallery_source_snapshot(connection)[1]


def _ensure_gallery_projection_ready(config, *, connect=None, cancel_requested=None, view_state=None,
                                     allow_shared_seed=False, source_snapshot=None):
    """Publish each common scope without a header from its own coherent source snapshot: its one-time build. A
    header behind the current generation, whoever left it there (a save, a scan's publication, an interrupted
    start-up), catches up by key instead (``_catch_up_headers_by_key``): from the change log, or batch by batch in
    the background catch-up. No preparation rebuilds a scope that has a header (owner, 12-07 and 12-09).

    ``source_snapshot["token"]`` records the library state this preparation started from, before any source
    read, so a caller that joined it can tell whether the library changed since.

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
              [browse._root_sidebar_view_state(params) for params in common_gallery_scope_params()])

    source_snapshot = {} if source_snapshot is None else source_snapshot

    def published_and_current():
        with repository._connect_to_database() as connection:
            context, source_snapshot["token"] = _gallery_source_snapshot(connection)
            if not context or not all(_ready_header(connection, context, state) for state in scopes):
                return False
            # A ready header implies a complete relation structure, so the small
            # metadata object alone says whether a relation rebuild is still due.
            return not relation_projection_metadata_stale_reason(source_snapshot["token"][1])

    def publish_scopes(states=scopes, *, recheck_refused=True):
        built = 0
        lagging = False
        refused = []
        for state in states:
            _raise_if_projection_cancelled(cancel_requested)
            with repository._connect_to_database() as connection:
                connection.execute("set transaction isolation level repeatable read, read only")
                context = gallery_projection_context(connection)
                if not context:
                    return built
                if _ready_header(connection, context, state):
                    continue
                if context.get("incremental_membership") and _membership_header(
                        connection, context, state, allow_stale=True, include_sidebar=False):
                    lagging = True
                    continue
                aliases = repository._load_relation_alias_maps(connection=connection)
                if not browse._relation_aliases_servable(aliases):
                    break
                root_aliases = browse._root_browse_alias_to_canonical(aliases["alias_to_canonical"])
                missing_rows = repository._load_missing_album_rows(connection=connection)
                rows = connection.execute(browse._root_gallery_membership_sql(), browse._root_sidebar_params(state)).fetchall()
                missing = browse._missing_album_projection_payloads(missing_rows, view_state=state)
            # After the read's connection is back in the pool: the preparation steps aside for requests.
            snapshot = browse._prepare_root_gallery_snapshot(rows, missing, root_aliases, state, cooperative=True)
            _raise_if_projection_cancelled(cancel_requested)
            options = {"allow_shared_seed": True} if allow_shared_seed else {}
            if publish_gallery_projection(config, context, state, snapshot, connect=connect, **options):
                built += 1
            else:
                refused.append(state)
        if lagging:
            built += len(_catch_up_headers_by_key(config, connect)["caught_up"])
        # A save or scan that committed between a scope's read and its publication moved the generation, and the
        # publication was refused (FTC-OPS-016): only those scopes are checked again at the new generation, once.
        # One that has a header by then catches up by key; one that still has none is built.
        if refused and recheck_refused:
            built += publish_scopes(refused, recheck_refused=False)
        return built

    _raise_if_projection_cancelled(cancel_requested)
    if published_and_current():
        return {"built": 0}
    built = 0
    # The projection's status alone (BI-18): a header that only lags never needs the whole alias map.
    with repository._connect_to_database() as connection:
        stale_reason = repository._load_keyed_alias_maps(connection=connection).get("projection_stale_reason")
    if stale_reason:
        from music_app.services.relation_projection_postgres import ensure_relation_projection_ready

        built = publish_scopes()
        ensure_relation_projection_ready(config, connect=connect, cancel_requested=cancel_requested)
    built += publish_scopes()
    # One line per preparation that found a scope to build: which scopes it published, and why relations
    # first needed a rebuild (FTC-OPS-016 diagnosis: a preparation that publishes nothing leaves requests pending).
    _LOGGER.info("Gallery scope preparation published=%s of %s relation_stale_reason=%s",
                 built, len(scopes), stale_reason or "")
    return {"built": built}
