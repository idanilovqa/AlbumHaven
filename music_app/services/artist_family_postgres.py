from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from typing import Any, Callable

from music_app.services.artist_family_cards import load_artist_family
from music_app.services.artist_family_links import DERIVED_SOURCES
from music_app.services.library_inventory_postgres import local_inventory_identity_key
from music_app.services.selected_artist_membership import collaboration_alias_of
from music_app.services.postgres_connections import tcp_keepalives

try:  # pragma: no cover - exercised when psycopg is installed locally.
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - keeps the module importable without psycopg.
    psycopg = None
    dict_row = None


_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
_BOOTSTRAP_OWNER_KEY = "local-bootstrap-owner"
_BOOTSTRAP_LIBRARY_NAME = "Local Library"


def is_artist_family_postgres_available(config: Mapping[str, object] | None) -> bool:
    if not isinstance(config, Mapping):
        return False
    database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
    return bool(database_url) and psycopg is not None and callable(getattr(psycopg, "connect", None))


def load_selected_artist_family_projection(
    config: Mapping[str, object],
    selected_artist: str,
    *,
    connect: Callable[[str], Any] | None = None,
    connection: Any | None = None,
    include_alias_maps: bool = True,
    alias_names: Sequence[str] = (),
) -> dict[str, object]:
    artist_name = str(selected_artist or "").strip()
    if not artist_name:
        return _empty_selected_artist_family_projection()
    database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
    if not database_url or psycopg is None:
        return _empty_selected_artist_family_projection()
    connector = connect or _connect
    try:
        connection_context = (
            nullcontext(connection)
            if connection is not None
            else connector(database_url)
        )
        with connection_context as active_connection:
            rows = list(
                active_connection.execute(
                    _load_selected_artist_family_projection_sql(),
                    {
                        "artist_key": _artist_key(artist_name),
                        "artist_name": artist_name,
                        "not_by_hand": list(DERIVED_SOURCES.values()),
                    },
                ).fetchall()
            )
            family_artists: list[str] = []
            seen_family_artist_keys: set[str] = set()
            artist_keys: set[str] = set()
            preferred_name_by_artist_key: dict[str, str] = {}
            family = load_artist_family(
                active_connection, artist_name, aliases=alias_names,
                manual_names=[str(row["family_artist_name"]) for row in map(_row_mapping, rows)
                              if row.get("family_artist_name")],
            )
            rows = _family_rows(rows, family["cards"])
            for row in rows:
                row_mapping = _row_mapping(row)
                selected_artist_key = str(row_mapping.get("selected_artist_key") or "").strip()
                selected_artist_name = str(row_mapping.get("selected_artist_name") or "").strip()
                if selected_artist_key:
                    artist_keys.add(selected_artist_key)
                    if selected_artist_name:
                        preferred_name_by_artist_key[selected_artist_key] = selected_artist_name
                family_artist_name = str(row_mapping.get("family_artist_name") or "").strip()
                family_artist_key = str(row_mapping.get("family_artist_key") or "").strip()
                family_identity = family_artist_key or _artist_key(family_artist_name)
                if family_artist_name and family_identity not in seen_family_artist_keys:
                    family_artists.append(family_artist_name)
                    seen_family_artist_keys.add(family_identity)
                if family_artist_key:
                    artist_keys.add(family_artist_key)
                    preferred_name_by_artist_key[family_artist_key] = family_artist_name
            alias_to_canonical: dict[str, str] = {}
            canonical_to_aliases: dict[str, list[str]] = {}
            if include_alias_maps and artist_keys:
                alias_rows = list(
                    active_connection.execute(
                        _load_artist_alias_rows_sql(),
                        {"artist_keys": list(artist_keys)},
                    ).fetchall()
                )
                alias_to_canonical, canonical_to_aliases = _alias_maps_from_artist_rows(
                    alias_rows,
                    preferred_name_by_artist_key=preferred_name_by_artist_key,
                )
            if include_alias_maps and not list(canonical_to_aliases.get(artist_name) or [])[1:]:
                collaboration_alias_rows = list(
                    active_connection.execute(
                        _load_collaboration_alias_candidates_sql(),
                        {"artist_name": artist_name},
                    ).fetchall()
                )
                _merge_collaboration_aliases(
                    alias_to_canonical,
                    canonical_to_aliases,
                    selected_artist=artist_name,
                    rows=collaboration_alias_rows,
                )
    except Exception:
        if connection is not None:
            raise
        return _empty_selected_artist_family_projection()
    return {
        "family_artists": family_artists,
        "loaded": True,
        "alias_to_canonical": alias_to_canonical,
        "canonical_to_aliases": canonical_to_aliases,
        # Why each artist is family, in the library or not (0620).
        "family": family,
    }


def _family_rows(rows: list[object], cards: list[Mapping[str, object]]) -> list[dict[str, object]]:
    """The rows of a family made of cards: the selected artist, then each card's local artists."""
    selected = {key: value for key, value in (_row_mapping(rows[0]) if rows else {}).items()
                if key.startswith("selected_artist_")}
    return [{**selected, "family_artist_name": name, "family_artist_key": _artist_key(name)}
            for card in cards for name in card["local_names"]] or [selected]


def _connect(database_url: str) -> Any:
    if psycopg is None:
        raise RuntimeError("psycopg is required for Postgres artist-family projection.")
    return psycopg.connect(database_url, row_factory=dict_row, **tcp_keepalives(database_url))


def _artist_key(value: object) -> str:
    return local_inventory_identity_key(value)


def _row_mapping(row: object) -> dict[str, object]:
    if isinstance(row, dict):
        return row
    if hasattr(row, "keys"):
        return {str(key): row[key] for key in row.keys()}
    return {}


def _empty_selected_artist_family_projection() -> dict[str, object]:
    return {
        "family_artists": [],
        "loaded": False,
        "alias_to_canonical": {},
        "canonical_to_aliases": {},
    }


def _alias_maps_from_artist_rows(
    rows: list[object],
    *,
    preferred_name_by_artist_key: Mapping[str, str],
) -> tuple[dict[str, str], dict[str, list[str]]]:
    alias_to_canonical: dict[str, str] = {}
    canonical_to_aliases: dict[str, list[str]] = {}
    for row in rows:
        row_mapping = _row_mapping(row)
        artist_key = str(row_mapping.get("artist_key") or "").strip()
        alias_name = str(row_mapping.get("alias_artist_name") or "").strip()
        canonical_name = str(preferred_name_by_artist_key.get(artist_key) or alias_name).strip()
        if not canonical_name or not alias_name:
            continue
        alias_to_canonical[alias_name] = canonical_name
        aliases = canonical_to_aliases.setdefault(canonical_name, [])
        if alias_name not in aliases:
            aliases.append(alias_name)
    return alias_to_canonical, canonical_to_aliases


def _merge_collaboration_aliases(
    alias_to_canonical: dict[str, str],
    canonical_to_aliases: dict[str, list[str]],
    *,
    selected_artist: str,
    rows: list[object],
) -> None:
    selected_name = str(selected_artist or "").strip()
    if not selected_name:
        return
    aliases = canonical_to_aliases.setdefault(selected_name, [selected_name])
    if selected_name not in aliases:
        aliases.insert(0, selected_name)
    alias_to_canonical[selected_name] = selected_name
    for row in rows:
        alias_name = str(_row_mapping(row).get("alias_artist_name") or "").strip()
        if not alias_name or not collaboration_alias_of(alias_name, selected_name):
            continue
        alias_to_canonical[alias_name] = selected_name
        if alias_name not in aliases:
            aliases.append(alias_name)


def _load_selected_artist_family_projection_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        target_artist as (
          select
            library.local_artists.id,
            library.local_artists.name,
            library.local_artists.artist_key
          from library.local_artists
          join bootstrap_context on bootstrap_context.library_id = library.local_artists.library_id
          where library.local_artists.artist_key = %(artist_key)s
             or lower(library.local_artists.name) = lower(%(artist_name)s)
          order by case when library.local_artists.artist_key = %(artist_key)s then 0 else 1 end
          limit 1
        )
        select target_artist.artist_key as selected_artist_key
             , target_artist.name as selected_artist_name
             , family_artist.name as family_artist_name
             , family_artist.artist_key as family_artist_key
        from target_artist
        left join (
          select * from library.local_artist_family_links_current
          union all
          select * from library.local_artist_family_links
        ) as family_links
          on family_links.artist_id = target_artist.id
         and family_links.source_family <> all(%(not_by_hand)s::text[])
         and family_links.library_id = (select library_id from bootstrap_context)
        left join bootstrap_context on bootstrap_context.library_id = family_links.library_id
        left join library.local_artists as family_artist on family_artist.id = family_links.related_artist_id
        order by lower(family_artist.name),
                 family_artist.name;
    """


def _load_artist_alias_rows_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        select
          library.local_artists.artist_key,
          library.local_artists.name as alias_artist_name
        from library.local_artists
        join bootstrap_context on bootstrap_context.library_id = library.local_artists.library_id
        where library.local_artists.artist_key = any(%(artist_keys)s)
        order by lower(library.local_artists.name), library.local_artists.name;
    """


def _load_collaboration_alias_candidates_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        select library.local_artists.name as alias_artist_name
        from library.local_artists
        join bootstrap_context on bootstrap_context.library_id = library.local_artists.library_id
        where lower(library.local_artists.name) like lower(%(artist_name)s) || '%%'
          and lower(library.local_artists.name) <> lower(%(artist_name)s)
        order by lower(library.local_artists.name), library.local_artists.name;
    """
