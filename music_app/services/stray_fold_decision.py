"""Which cards a save folds, decided from its proposed tag values before anything is written.

The rule is publication's own (``STRAY_RULE_CTES``) and a track's destination album is the save's own
(``_structural_destination_album_projection``, ``_same_release_sql``); this module only lays the
proposed tracks and albums over the stored ones. Read-only, and bounded by the edited albums and
those sharing their folded titles.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from time import perf_counter
from typing import Any

from psycopg.types.json import Jsonb

from music_app.services import scan_cache_persistence as saves
from music_app.services.edit_tag_timings import persistence_lap, record_persistence_stage
from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
from music_app.services.library import build_albums_from_file_cache
from music_app.services.metadata import normalize_exception_value
from music_app.services.postgres_connections import leased_connection
from music_app.services.scoped_relation_projection import STRAY_NAMED_ALBUM_SQL, STRAY_RULE_CTES
from music_app.services.utils import safe_int

# The page asks when the confirmation opens. Past this it says the fold couldn't be checked.
DECISION_TIMEOUT_MS = 3000
_NUMBER_FIELDS = frozenset({"year", "track_number", "disc_number"})
_DECIDING_FIELDS = frozenset({"album", "album_artist", "artist", "edition", "title"}) | _NUMBER_FIELDS

_EDITED_SQL = """
    select files.private_path, tracks.library_id, tracks.id as track_id, tracks.album_id, tracks.title,
      tracks.disc_number, tracks.track_number, tracks.duration_seconds,
      albums.album_key, albums.artist_id, albums.release_year,
      (select count(*) from library.local_track_files copies
        where copies.track_id = tracks.id and copies.scan_cache_stale is false) as copies
    from library.local_track_files files
    join library.local_tracks tracks on tracks.id = files.track_id
    join library.local_albums albums on albums.id = tracks.album_id
    join library.libraries libraries on libraries.id = tracks.library_id
    join app.bootstrap_owners owners on owners.account_id = libraries.owner_account_id
    where owners.owner_key = 'local-bootstrap-owner' and libraries.name = 'Local Library'
      and libraries.library_kind = 'local'
      and files.private_path = any(%(paths)s::text[]) and files.scan_cache_stale is false
"""

_SOURCE_FILES_SQL = """
    select count(*) as files
    from library.local_tracks tracks
    join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
    where tracks.library_id = %(library_id)s and tracks.album_id = %(album_id)s
"""

# The OFFSET 0 subqueries keep both halves on their indexes (album key; folded title, 0269).
_DESTINATION_SQL = """
    select candidates.id from (
      (select albums.id, albums.album_key from library.local_albums albums
        where albums.library_id = %(library_id)s and albums.album_key = %(destination_album_key)s
        offset 0)
      union
      (select albums.id, albums.album_key from library.local_albums albums
        where albums.library_id = %(library_id)s
          and library.duplicate_identity_text(albums.title)
            = library.duplicate_identity_text(%(destination_album_title)s)
          and """ + saves._same_release_sql(
    "albums",
    "(select artists.id from library.local_artists artists"
    " where artists.library_id = %(library_id)s and artists.artist_key = %(destination_artist_key)s)",
    "%(source_year)s",
) + """
        offset 0)
    ) candidates
    where candidates.id <> %(source_album_id)s
    order by candidates.album_key <> %(destination_album_key)s, candidates.id
    limit 1
"""

_DECISION_SQL = """
        with proposed_albums as materialized (
          select * from jsonb_to_recordset(%(albums)s::jsonb)
            as proposed(id bigint, album_key text, title text, release_year integer, album_artist text)
        ), proposed_tracks as materialized (
          select * from jsonb_to_recordset(%(tracks)s::jsonb)
            as proposed(id bigint, album_id bigint, title text, disc_number integer, track_number integer,
              duration_seconds double precision, paths text[])
        ), seed_albums as materialized (
          select albums.id, library.duplicate_identity_text(albums.title) as title_identity
          from library.local_albums albums
          where albums.library_id=%(library_id)s
            and (
              albums.id=any(%(album_ids)s::bigint[])
              or albums.metadata #>> '{stray_duplicate_of,album_id}'
                   = any(%(album_id_texts)s::text[])
            )
        ), title_identities as materialized (
          select title_identity from seed_albums
          where title_identity <> '' and not (id = any(%(proposed_album_ids)s::bigint[]))
          union
          select library.duplicate_identity_text(title) from proposed_albums
          where library.duplicate_identity_text(title) <> ''
        ), scoped_albums as materialized (
          select albums.id, albums.album_key, albums.title, albums.release_year,
            library.duplicate_identity_text(albums.title) as title_identity,
            library.duplicate_identity_text(
              coalesce(nullif(albums.metadata ->> 'album_artist', ''), artists.name)
            ) as artist_identity
          from library.local_albums albums
          left join library.local_artists artists on artists.id=albums.artist_id
          join title_identities
            on title_identities.title_identity=library.duplicate_identity_text(albums.title)
          where albums.library_id=%(library_id)s
            and """ + STRAY_NAMED_ALBUM_SQL + """
            and not (albums.id = any(%(proposed_album_ids)s::bigint[]))
          union all
          select id, album_key, title, release_year,
            library.duplicate_identity_text(title), library.duplicate_identity_text(album_artist)
          from proposed_albums
        ), tracks_after as materialized (
          select tracks.id, tracks.album_id, tracks.title, tracks.disc_number, tracks.track_number,
            tracks.duration_seconds::double precision as duration_seconds, stored.paths
          from library.local_tracks tracks
          cross join lateral (
            select array_agg(files.private_path) as paths
            from library.local_track_files files
            where files.track_id=tracks.id and files.scan_cache_stale is false
              and not (files.private_path = any(%(edited_paths)s::text[]))
          ) stored
          where tracks.album_id = any(array(select id from scoped_albums))
            and tracks.library_id=%(library_id)s
            and stored.paths is not null
          union all
          select id, album_id, title, disc_number, track_number, duration_seconds, paths
          from proposed_tracks
          where album_id = any(array(select id from scoped_albums))
        ), active_tracks as materialized (
          select id, album_id, library.duplicate_identity_text(title) as title_identity, duration_seconds,
            track_number, coalesce(nullif(disc_number, 0), 1) as disc,
            row_number() over (
              partition by album_id
              order by coalesce(disc_number, 1), coalesce(track_number, 2147483647), id
            ) as track_position
          from tracks_after
""" + STRAY_RULE_CTES + """        ), members as materialized (
          select tracks_after.album_id, array_agg(path order by path) as paths
          from tracks_after, unnest(tracks_after.paths) path
          group by tracks_after.album_id
        )
        select scoped_albums.id, scoped_albums.album_key, members.paths as track_paths, owners.paths as folds_into,
          owner_albums.album_key as folds_into_key,
          coalesce(stored.metadata ? 'stray_duplicate_of', false) as was_folded,
          stored.metadata #>> '{stray_duplicate_of,album_key}' as was_folded_into_key,
          former.paths as was_folded_into,
          scoped_albums.title, scoped_albums.release_year,
          coalesce(nullif(proposed.album_artist, ''), nullif(stored.metadata ->> 'album_artist', ''),
            artists.name) as album_artist,
          stored.cover_path, stored.metadata ->> 'cover_revision' as cover_revision
        from desired
        join scoped_albums on scoped_albums.id=desired.id
        join members on members.album_id=desired.id
        left join members owners on owners.album_id=(desired.ownership ->> 'album_id')::bigint
        left join scoped_albums owner_albums on owner_albums.id=(desired.ownership ->> 'album_id')::bigint
        left join library.local_albums stored on stored.id=desired.id
        left join proposed_albums proposed on proposed.id=desired.id
        left join library.local_artists artists on artists.id=stored.artist_id
        left join members former
          on former.album_id=(stored.metadata #>> '{stray_duplicate_of,album_id}')::bigint
"""


_COMMITTED_FILES_SQL = """
        with committed_files as materialized (
          select tracks.library_id, tracks.album_id
          from library.local_track_files files
          join library.local_tracks tracks on tracks.id = files.track_id
          join library.libraries libraries on libraries.id = tracks.library_id
          join app.bootstrap_owners owners on owners.account_id = libraries.owner_account_id
          where owners.owner_key = 'local-bootstrap-owner' and libraries.name = 'Local Library'
            and libraries.library_kind = 'local'
            and files.private_path = any(%(paths)s::text[]) and files.scan_cache_stale is false
        ), """


# The rule's reads, each keyed by how it is written: a value the saved files' scope computes is one the planner
# cannot see, and with it the plain joins read every album and artist (2,514 rows at 1,000 albums, run 51353201199).
_COMMITTED_KEYED_READS = {
    # The saved files' albums and the copies linked to them.
    """          select albums.id, library.duplicate_identity_text(albums.title) as title_identity
          from library.local_albums albums
          where albums.library_id=%(library_id)s
            and (
              albums.id=any(%(album_ids)s::bigint[])
              or albums.metadata #>> '{stray_duplicate_of,album_id}'
                   = any(%(album_id_texts)s::text[])
            )
""": """          select seeded.id, seeded.title_identity
          from (select distinct library_id, album_id from committed_files) saved
          cross join lateral (
            (select albums.id, library.duplicate_identity_text(albums.title) as title_identity
              from library.local_albums albums
              where albums.id = saved.album_id and albums.library_id = saved.library_id offset 0)
            union
            (select albums.id, library.duplicate_identity_text(albums.title)
              from library.local_albums albums
              where albums.library_id = saved.library_id
                and albums.metadata #>> '{stray_duplicate_of,album_id}' = saved.album_id::text offset 0)
          ) seeded
""",
    # The albums sharing a folded title, by the title index (0269), and their artists.
    """          from library.local_albums albums
          left join library.local_artists artists on artists.id=albums.artist_id
          join title_identities
            on title_identities.title_identity=library.duplicate_identity_text(albums.title)
          where albums.library_id=%(library_id)s
            and (albums.artist_id""": """          from title_identities
          cross join lateral (
            select albums.* from library.local_albums albums
            where albums.library_id=%(library_id)s
              and library.duplicate_identity_text(albums.title)=title_identities.title_identity
            offset 0) albums
          left join lateral (
            select artists.name from library.local_artists artists where artists.id=albums.artist_id offset 0
          ) artists on true
          where (albums.artist_id""",
    # The answered albums as stored, and their artists.
    """        left join library.local_albums stored on stored.id=desired.id
""": """        left join lateral (
          select stored.* from library.local_albums stored where stored.id=desired.id offset 0) stored on true
""",
    """        left join library.local_artists artists on artists.id=stored.artist_id
""": """        left join lateral (
          select artists.name from library.local_artists artists where artists.id=stored.artist_id offset 0
        ) artists on true
""",
}


def _committed_decision_sql() -> str:
    """The rule over the committed library, scoped by the saved files' albums as stored: nothing is proposed,
    so no stored path is replaced. One statement, answering the database's time when it began to run, beside each
    album that folds; that time alone when none does."""
    sql = _COMMITTED_FILES_SQL + _DECISION_SQL.split("with ", 1)[1]
    for read, keyed in _COMMITTED_KEYED_READS.items():
        if sql.count(read) != 1:
            raise RuntimeError(f"The decision SQL no longer reads {read.strip().splitlines()[0]!r} once.")
        sql = sql.replace(read, keyed)
    for parameter, committed in {
        "%(library_id)s": "(select library_id from committed_files limit 1)",
        "%(albums)s::jsonb": "'[]'::jsonb",
        "%(proposed_album_ids)s::bigint[]": "'{}'::bigint[]",
        "%(tracks)s::jsonb": "'[]'::jsonb",
        "%(edited_paths)s::text[]": "'{}'::text[]",
    }.items():
        if parameter not in sql:
            raise RuntimeError(f"The decision SQL no longer takes {parameter}.")
        sql = sql.replace(parameter, committed)
    return f"""
    select began.execution_began_at, folds.*
    from (select clock_timestamp() as execution_began_at) began
    left join ({sql}        where owners.paths is not null
    ) folds on true
"""


_COMMITTED_DECISION_SQL = _committed_decision_sql()


def decide_stray_folds(
    connection: Any,
    *,
    previous_entries: Mapping[str, dict[str, object]],
    updated_entries: Mapping[str, dict[str, object]],
    changed_fields: set[str],
) -> dict[str, object]:
    """Every album the save can fold or unfold, with the album it would fold into."""
    # Read first: a save committing while this decides makes the answer read as stale.
    revision = int(saves._load_inventory_mutation_revision(connection) or 0)
    planned = _planned_albums(connection, previous_entries, updated_entries, changed_fields)
    if planned is None:
        return {"inventory_mutation_revision": revision, "albums": []}
    edited, updated, library_id, album_of_path, albums = planned
    paths = sorted(edited)
    scope = {row["album_id"] for row in edited.values()} | {album for album in album_of_path.values() if album > 0}
    rows = connection.execute(_DECISION_SQL, {
        "library_id": library_id,
        "album_ids": sorted(scope),
        "album_id_texts": [str(album) for album in sorted(scope)],
        "albums": Jsonb(list(albums.values())),
        "proposed_album_ids": sorted(albums),
        "tracks": Jsonb(_proposed_tracks(edited, updated, album_of_path)),
        "edited_paths": paths,
    }).fetchall()
    # The albums edited tracks leave. One that still has tracks keeps its card.
    left = {row["album_id"] for path, row in edited.items() if album_of_path[path] != row["album_id"]}
    return {"inventory_mutation_revision": revision, "albums": [_album_answer(row, left) for row in rows]}


def _album_answer(row: Mapping[str, object], left: set[int]) -> dict[str, object]:
    return {
        "album_key": row["album_key"],
        "track_paths": row["track_paths"],
        "folds_into": row["folds_into"],
        "folds_into_key": row["folds_into_key"],
        "was_folded_into_key": row["was_folded_into_key"],
        "was_folded_into": row["was_folded_into"],
        # The page may hold no card for a folded copy, or for the album a move leaves behind (its
        # card listed one copy of each track), so both bring their own.
        "card": _card(row) if not row["folds_into"] and (row["was_folded"] or row["id"] in left) else None,
    }


def _planned_albums(connection, previous_entries, updated_entries, changed_fields):
    """The album each edited track is in after the save, by the save's own rule: (edited rows by path, updated
    entries, library id, album id by path, proposed new or re-keyed albums by id). None when no edited file is
    stored. Bounded by the edited albums."""
    previous, updated = dict(previous_entries), dict(updated_entries)
    edited = {row["private_path"]: row for row in connection.execute(
        _EDITED_SQL, {"paths": sorted(previous)},
    ).fetchall()}
    if not edited:
        return None
    library_id = next(iter(edited.values()))["library_id"]
    paths = sorted(edited)
    moves_albums = not set(changed_fields) <= saves._TARGETED_INVENTORY_EDIT_FIELDS
    # The groups only say where a moved album goes.
    groups = (
        saves._structural_tag_edit_groups(connection, paths, previous, updated, set(changed_fields))[0]
        if moves_albums else ()
    )
    separate_keys, owner_separate_keys = (
        saves._load_separate_release_key_sets(connection) if moves_albums else (set(), set())
    )

    albums: dict[int, dict[str, object]] = {}
    album_of_path = {path: edited[path]["album_id"] for path in paths}
    new_album_of_key: dict[str, int] = {}
    for group in groups:
        # A track left with a blank Album or an Exception joins no named album (the save's own blank-album
        # persistence keeps it where it is stored), so it neither folds nor takes a destination album.
        group = [path for path in group if not saves.is_on_no_album(updated[path])]
        if not group:
            continue
        source = edited[group[0]]
        destination = saves._structural_destination_album_projection(
            build_albums_from_file_cache, {path: updated[path] for path in group},
            frozenset(changed_fields), separate_keys,
        )
        album = _destination_album(
            connection, library_id, source, group, destination, changed_fields, separate_keys,
            owner_separate_keys, new_album_of_key,
        )
        for path in group:
            album_of_path[path] = album["id"]
        if "album_key" in album:
            albums[album["id"]] = album
            new_album_of_key[str(album["album_key"])] = album["id"]
    return edited, updated, library_id, album_of_path, albums


def joined_albums(
    connection: Any,
    *,
    previous_entries: Mapping[str, dict[str, object]],
    updated_entries: Mapping[str, dict[str, object]],
    changed_fields: set[str],
) -> list[dict[str, object]]:
    """The albums this save makes one: each album it leaves with no tracks, all of them going to one album, joins
    that album (one that exists, or a new one). A join lists the stored album keys it makes one, the destination
    first when it is stored, and needs two. Tracks that split off, or leave part of an album behind, join
    nothing. Read-only; one count per edited album."""
    planned = _planned_albums(connection, previous_entries, updated_entries, changed_fields)
    if planned is None:
        return []
    edited, _updated, library_id, album_of_path, albums = planned
    by_source: dict[int, list[str]] = defaultdict(list)
    for path, row in edited.items():
        by_source[int(row["album_id"])].append(path)
    key_of = {int(row["album_id"]): row["album_key"] for row in edited.values()}
    emptied: dict[int, list[int]] = defaultdict(list)
    for album_id, paths in by_source.items():
        destinations = {album_of_path[path] for path in paths}
        if len(destinations) != 1 or album_id in destinations:
            continue
        if len(paths) < connection.execute(
                _SOURCE_FILES_SQL, {"library_id": library_id, "album_id": album_id}).fetchone()["files"]:
            continue
        emptied[next(iter(destinations))].append(album_id)
    stored = {destination for destination in emptied if destination < _NEW_ALBUM_IDS and destination not in key_of}
    if stored:
        key_of.update({row["id"]: row["album_key"] for row in connection.execute(
            "select id, album_key from library.local_albums where library_id = %s and id = any(%s::bigint[])",
            (library_id, sorted(stored)))})
    joins = []
    for destination, sources in sorted(emptied.items()):
        members = ([destination] if destination < _NEW_ALBUM_IDS else []) + sorted(sources)
        if len(members) < 2:
            continue
        joins.append({
            "album_keys": [key_of[album_id] for album_id in members],
            "library_id": library_id,
            # The joined album's title when the save names it anew; otherwise the stored album's own.
            "title": str((albums.get(destination) or {}).get("title") or ""),
            "emptied_keys": [key_of[album_id] for album_id in sorted(sources)],
            "moved_paths": sorted(path for album_id in sources for path in by_source[album_id]),
            # The destination was there under its name before this save (first of ``album_keys``): not a new
            # album, and not one the save itself renames.
            "onto_stored": destination < _NEW_ALBUM_IDS and str(
                (albums.get(destination) or {}).get("album_key") or key_of[destination]) == str(key_of[destination]),
        })
    return joins


def decide_stray_folds_for_save(
    config: Mapping[str, object], updates: Mapping[str, Mapping[str, object]],
) -> dict[str, object]:
    """The decision for exactly these updates, or a readable reason there is none.

    Owner (2026-12-11): a save that commits while this decides, often the page's own previous save, makes
    the answer outdated though the edit is unchanged. It is asked once more at the revision that save
    left; a second move is the refusal.
    """
    decision = _decide_for_save(config, updates)
    if decision.get("revision_moved"):
        decision = {**_decide_for_save(config, updates), "reasked": True}
    return decision


def _decide_for_save(
    config: Mapping[str, object], updates: Mapping[str, Mapping[str, object]],
) -> dict[str, object]:
    from psycopg import errors

    with leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")) as connection:
        connection.execute(f"set local statement_timeout = {DECISION_TIMEOUT_MS}")
        made_from = saves._load_inventory_mutation_revision(connection)
        entries = save_entries(config, updates)
        if entries is None:
            return {"ok": False, "code": "outdated"}
        previous, updated, changed_fields = entries
        if not changed_fields:
            return {"ok": True, "inventory_mutation_revision": made_from, "albums": []}
        try:
            decision = decide_stray_folds(
                connection, previous_entries=previous, updated_entries=updated, changed_fields=changed_fields,
            )
        except (errors.QueryCanceled, errors.LockNotAvailable):
            connection.rollback()
            return {"ok": False, "code": "timed_out"}
        except (saves.StructuralTagEditDestinationConflict, ValueError):
            connection.rollback()
            return {"ok": False, "code": "undecidable"}
        # Another writer committed while this decided: its answer may no longer be the save's.
        if saves._load_inventory_mutation_revision(connection) != made_from:
            return {"ok": False, "code": "outdated", "revision_moved": True}
    return {"ok": True, **decision}


def save_entries(config: Mapping[str, object], updates: Mapping[str, Mapping[str, object]]):
    """(stored entries, entries as this save leaves them, the deciding fields it changes) for ``updates``, read
    by their paths; None when one of them is no longer stored."""
    previous = PostgresLibraryBrowseRepository(config).build_track_file_entries_by_paths(set(updates))
    if set(updates) - set(previous):
        return None
    updated, changed_fields = {}, set()
    for path, values in updates.items():
        entry = dict(previous[path])
        for field in _DECIDING_FIELDS & set(values):
            value, was = _tag_value(field, values[field]), _tag_value(field, entry.get(field))
            if value != was:
                entry[field] = value
                changed_fields.add(field)
        if "exception_type" in values:
            entry["exception_type"] = normalize_exception_value(values["exception_type"])
        updated[path] = entry
    return previous, updated, changed_fields


def _tag_value(field: str, value: object) -> object:
    text = str(value if value is not None else "").strip()
    return safe_int(text.split("/", 1)[0]) if field in _NUMBER_FIELDS else text


def _card(row: Mapping[str, object]) -> dict[str, object]:
    return {
        "key": row["album_key"],
        "name": row["title"],
        "album_artist": row["album_artist"],
        "year": row["release_year"],
        "cover_path": row["cover_path"],
        "cover_revision": row["cover_revision"],
        "track_count_preview": len(row["track_paths"]),
        "track_paths": row["track_paths"],
        "tracks": [],
        "preview_only": True,
        "has_duplicate_files": False,
    }


def _destination_album(
    connection, library_id, source, group, destination, changed_fields, separate_keys, owner_separate_keys,
    new_album_of_key,
) -> dict[str, object]:
    """The album a group's tracks are in after the save: only an id when it stays as stored."""
    key = str(getattr(destination, "key", "") or "").strip()
    if key in new_album_of_key:
        return {"id": new_album_of_key[key]}
    title = str(getattr(destination, "name", "") or "Unknown Album")
    edition = str(getattr(destination, "edition", None) or "").strip()
    updates_year = "year" in changed_fields
    release_key = saves.album_separate_release_key(
        str(destination.album_artist or ""), title, getattr(destination, "edition", None),
    )
    explicit = updates_year and release_key in separate_keys
    # As the writer: a whole album's year edit in a release the owner keeps separate joins no album.
    owner_separate = updates_year and release_key in owner_separate_keys
    year = safe_int(getattr(destination, "year", None))
    partial = len(group) < connection.execute(
        _SOURCE_FILES_SQL, {"library_id": library_id, "album_id": source["album_id"]},
    ).fetchone()["files"]
    existing = None if owner_separate and not partial else connection.execute(_DESTINATION_SQL, {
        "library_id": library_id,
        "source_album_id": source["album_id"],
        "destination_artist_key": saves._key(destination.album_artist),
        "source_year": source["release_year"],
        "destination_album_key": key,
        "destination_album_title": title,
        "destination_edition": edition,
        "destination_release_year": year,
        "updates_release_year": updates_year,
    }).fetchone()
    if existing:
        return {"id": existing["id"]}
    if partial and not updates_year and key == source["album_key"]:
        return {"id": source["album_id"]}
    return {
        # A new album publishes after every stored one, so it loses an equal-size tie: keep it above them.
        "id": _NEW_ALBUM_IDS + len(new_album_of_key) if partial else source["album_id"],
        "album_key": source["album_key"] if explicit and not partial else key,
        "title": title,
        "release_year": year if updates_year else source["release_year"],
        "album_artist": destination.album_artist,
    }


# Above every sequence-issued album id, below bigint's limit.
_NEW_ALBUM_IDS = 2**62


def _proposed_tracks(edited, updated, album_of_path) -> list[dict[str, object]]:
    selected = defaultdict(list)
    for path, row in edited.items():
        selected[row["track_id"]].append(path)
    tracks = []
    for track_id, paths in selected.items():
        row, entry = edited[paths[0]], updated[paths[0]]
        tracks.append({
            # Editing some copies of a track gives them a track of their own, issued after the others.
            "id": _NEW_ALBUM_IDS + track_id if len(paths) < row["copies"] else track_id,
            "album_id": album_of_path[paths[0]],
            "title": entry.get("title") or row["title"],
            "disc_number": safe_int(entry.get("disc_number", row["disc_number"])),
            "track_number": safe_int(entry.get("track_number", row["track_number"])),
            "duration_seconds": float(row["duration_seconds"]) if row["duration_seconds"] is not None else None,
            "paths": [str(updated[path].get("path") or path) for path in paths],
        })
    return tracks


def decide_committed_folds(
    config: Mapping[str, object], updates: Mapping[str, Mapping[str, object]],
) -> dict[str, object]:
    """The folds publication's rule gives the albums a just-saved edit's files are in, as they are stored.

    Owner (2026-11-29, "Fold immediately"): a save whose fold decision failed or was outdated folds its
    copy at once on completion. The library's own fold follows the duplicate index's background pass, so
    the page is answered from the save's committed rows, keyed by its files, by the same read-only rule.
    """
    from psycopg import errors

    # Only a field the rule reads can make a save fold; any other edit answers without a read.
    paths = {str(path).strip() for path, values in updates.items()
             if str(path).strip() and isinstance(values, Mapping) and _DECIDING_FIELDS & set(values)}
    if not paths:
        return {"ok": True, "albums": []}
    # The timeout, then one statement. The save's log line names each step: a check is slow now and then, and only
    # the slow one can say whether it waited for a connection, was planned or ran for that time.
    lap = persistence_lap()
    with leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")) as connection:
        lap("connection")
        first = connection.execute(
            "select set_config('statement_timeout', %(limit)s, true), clock_timestamp() as answered_at",
            {"limit": str(DECISION_TIMEOUT_MS)}).fetchone()
        lap("first_statement")
        asked = perf_counter()
        try:
            rows = connection.execute(_COMMITTED_DECISION_SQL, {"paths": sorted(paths)}).fetchall()
        except (errors.QueryCanceled, errors.LockNotAvailable):
            lap("timed_out")
            connection.rollback()
            return {"ok": False, "code": "timed_out"}
        took = (perf_counter() - asked) * 1000
    # Both times are the database's own, so its clock need not agree with this process's.
    planning = (rows[0]["execution_began_at"] - first["answered_at"]).total_seconds() * 1000
    planning = min(max(planning, 0.0), took)
    record_persistence_stage("planning", planning)
    record_persistence_stage("execution", took - planning)
    return {"ok": True, "albums": [_album_answer(row, set()) for row in rows if row["id"] is not None]}
