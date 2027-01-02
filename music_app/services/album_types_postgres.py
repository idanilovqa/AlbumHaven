"""The one album type of each local album (MusicBrainz Delivery 6), as stored by migration 0600.

The database decides types; nothing here classifies. A view's albums get theirs by key:

* ``type_key``: "studio", "ep", "live" ... "boxset", or "unknown" for an album whose lookup finished without
  a type. An album still waiting for its lookup has none.
* ``release_key``: the release it is (its release group, else its Discogs master or release, else itself), by
  which an artist's custom subsections hold it.
* ``type_chosen``: true when the user chose the type.

A selected artist's view also gets ``artist_sections``: the custom subsections (0601) of that artist and of each
artist listed with it, every one naming its ``artist``. The page opens a listed artist from what it already has, so
it looks its layout up by that name.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, MutableMapping
from typing import Any

from music_app.services.artist_subsections_postgres import read_layouts
from music_app.services.library_inventory_postgres import local_inventory_identity_key
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte, _row_mapping, _transaction
from music_app.services.postgres_connections import pooled_connection

_LOGGER = logging.getLogger(__name__)

# The types a user may choose, as 0600's checks list them.
ALBUM_TYPES = frozenset({
    "studio", "ep", "live", "compilation", "boxset", "split", "demo", "single", "soundtrack", "remix", "dj_mix",
    "mixtape_street", "spokenword", "interview", "audiobook", "broadcast", "other",
})

_TYPES_SQL = _active_library_cte() + """
    select albums.album_key, types.album_type, types.release_key, types.source
    from active_library
    join library.local_albums albums on albums.library_id = active_library.library_id
     and albums.album_key = any(%(album_keys)s::text[])
    join library.local_album_types types on types.album_id = albums.id;
"""
# The same row as a column of Album Details' one statement (``_album_musicbrainz_detail``), beside its ``album``.
ALBUM_TYPE_COLUMN = """(
      select jsonb_build_object('album_type', types.album_type, 'release_key', types.release_key, 'source', types.source)
      from library.local_album_types types where types.album_id = album.id)"""


def _database_url(config: Mapping[str, object]) -> str:
    return str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()


def type_fields(row: Mapping[str, object]) -> dict[str, object]:
    """What a payload says of an album's stored type (``album_type``, ``release_key``, ``source``)."""
    fields = {"type_key": row["album_type"], "release_key": row["release_key"]}
    return {**fields, "type_chosen": True} if row["source"] == "user" else fields


def _view_albums(payload: object) -> list[MutableMapping[str, object]]:
    """Every album of a view payload, in any of its groups."""
    albums, pending = [], [payload]
    while pending:
        value = pending.pop()
        if isinstance(value, MutableMapping):
            if value.get("key") and "name" in value and "album_artist" in value:
                albums.append(value)
            else:
                pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return albums


def _view_artists(payload: Mapping[str, object]) -> list[str]:
    """The selected artist and every artist whose albums the view lists."""
    names = [payload.get("selected_artist")]
    for field in ("primary_artist_groups", "family_artist_groups", "artist_groups"):
        groups = payload.get(field)
        if isinstance(groups, list):
            names.extend(group.get("artist") for group in groups if isinstance(group, Mapping))
    return list(dict.fromkeys(name for name in (str(name or "").strip() for name in names) if name))


def project_album_types(config: Mapping[str, object], payload: object, *,
                        connect: Callable[[str], Any] | None = None) -> object:
    """Add each album's stored type and the selected artist's subsections to a view payload, with one keyed read
    for the albums and one for the layouts. A failure leaves the view without types: it still opens. A selected
    artist's view always has the field: a page keeps the fields a later view leaves out."""
    albums = _view_albums(payload)
    artist = str(payload.get("selected_artist") or "").strip() if isinstance(payload, MutableMapping) else ""
    if artist:
        payload["artist_sections"] = []
    database_url = _database_url(config)
    if not (albums or artist) or not database_url:
        return payload
    try:
        with (connect or pooled_connection)(database_url) as connection:
            types = {}
            if albums:
                types = {str(row["album_key"]): type_fields(row) for row in map(_row_mapping, connection.execute(
                    _TYPES_SQL, {"album_keys": sorted({str(album["key"]) for album in albums})}).fetchall())}
            keys = {name: local_inventory_identity_key(name) for name in _view_artists(payload)} if artist else {}
            layouts = read_layouts(connection, sorted(set(keys.values()))) if keys else {}
    except Exception as error:
        # The name only: a traceback reads source files, on every view while the database is away.
        _LOGGER.warning("A view was sent without its album types (%s).", type(error).__name__)
        return payload
    for album in albums:
        album.update(types.get(str(album["key"]), {}))
    if artist:
        payload["artist_sections"] = [{"artist": name, **layouts[key]} for name, key in keys.items() if key in layouts]
    return payload


def project_album_type(config: Mapping[str, object], album: object, *,
                       connect: Callable[[str], Any] | None = None) -> object:
    """Add its stored type to a Problematic Files detail, with one keyed read; Album Details reads it with its other
    blocks (``ALBUM_TYPE_COLUMN``). An entry that is no album of the library, or a failed read, leaves the payload as it is."""
    key = str(album.get("key") or "") if isinstance(album, MutableMapping) else ""
    database_url = _database_url(config)
    if not key or not database_url:
        return album
    try:
        with (connect or pooled_connection)(database_url) as connection:
            rows = connection.execute(_TYPES_SQL, {"album_keys": [key]}).fetchall()
    except Exception as error:
        _LOGGER.warning("An album was sent without its type (%s).", type(error).__name__)
        return album
    for row in map(_row_mapping, rows):
        album.update(type_fields(row))
    return album


# The albums whose type may be chosen, each locked as the refresh of a source's answer locks it (0602): a save
# and an answer for one album take turns, and an album typed by a source while the save waited is not listed.
# The album itself is locked first, as a scan does it, so that a save and a removal cannot wait for each other.
_CHOOSABLE_SQL = _active_library_cte() + """, named as materialized (
      select albums.id as album_id, albums.album_key
      from active_library
      join library.local_albums albums on albums.library_id = active_library.library_id
       and albums.album_key = any(%(album_keys)s::text[])
      order by albums.id
      for update of albums
    )
    select named.album_id, named.album_key
    from library.lock_choosable_album_types(array(select album_id from named)) choosable(album_id)
    join named using (album_id);
"""
_CLEAR_SQL = "delete from library.local_album_type_choices where album_id = any(%(album_ids)s::bigint[]);"
_CHOOSE_SQL = """
    insert into library.local_album_type_choices (album_id, album_type, chosen_by)
    select chosen.album_id, chosen.album_type, %(account_id)s
    from unnest(%(album_ids)s::bigint[], %(album_types)s::text[]) chosen(album_id, album_type)
    on conflict (album_id) do update
      set album_type = excluded.album_type, chosen_by = excluded.chosen_by, chosen_at = now();
"""
_STORED_SQL = """
    select album_id, album_type, release_key, source from library.local_album_types
    where album_id = any(%(album_ids)s::bigint[]);
"""


def choose_album_types(config: Mapping[str, object], choices: Mapping[str, str | None], *, account_id: int,
                       connect: Callable[[str], Any] | None = None) -> dict[str, dict[str, object]] | None:
    """Save the user's types for albums no source gives one (null takes a choice back), all or none. Returns each
    album's new type fields by key, or None when an album is gone or a source has given it a type since."""
    params = {"album_keys": sorted(choices), "account_id": account_id}
    with (connect or pooled_connection)(_database_url(config)) as connection:
        with _transaction(connection):
            ids = {str(row["album_key"]): row["album_id"]
                   for row in map(_row_mapping, connection.execute(_CHOOSABLE_SQL, params).fetchall())}
            if set(ids) != set(choices):
                return None
            cleared = [ids[key] for key, album_type in choices.items() if album_type is None]
            chosen = [(ids[key], album_type) for key, album_type in choices.items() if album_type is not None]
            if cleared:
                connection.execute(_CLEAR_SQL, {"album_ids": cleared})
            if chosen:
                connection.execute(_CHOOSE_SQL, {**params, "album_ids": [album_id for album_id, _type in chosen],
                                                 "album_types": [album_type for _id, album_type in chosen]})
            stored = {row["album_id"]: type_fields(row) for row in map(_row_mapping, connection.execute(
                _STORED_SQL, {"album_ids": list(ids.values())}).fetchall())}
            return {key: stored[album_id] for key, album_id in ids.items() if album_id in stored}
