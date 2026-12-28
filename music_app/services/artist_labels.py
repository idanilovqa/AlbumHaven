"""The dimmed text beside an artist's name, sent with the rows that name the artist.

``artist_labels`` of a response: ``names`` (an original-script name's Latin form), ``languages`` (that form's
language, for Settings "Exclude languages") and ``split_artists`` (the qualifier of a same-name artist's group,
{"Twin Name (Poland)": "Poland"}). The response's own names are looked up by artist key and nothing else is read; a
response with no original-script name and no name ending in a qualifier reads nothing. A name that was looked up and
has no label answers "", so the page drops a label it showed before.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping, MutableMapping
from typing import Any

from music_app.services.library_browse_postgres import _split_album_groups_cte_sql
from music_app.services.library_inventory_postgres import local_inventory_identity_key
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte, _row_mapping
from music_app.services.musicbrainz_matching import needs_romanized_name, romanized_name
from music_app.services.postgres_connections import gallery_addition_connection
from music_app.services.track_transliteration import latin_form_language

_NAME_FIELDS = frozenset(
    {"artist", "artist_display", "album_artist", "display_artist", "selected_artist", "group_label"})
# Rows that name track artists, which carry no label.
_UNLABELED_FIELDS = frozenset({"tracks", "non_album_tracks", "library_non_album_tracks"})
# Values of a response that hold no rows.
_PLAIN_VALUES = frozenset({str, int, float, bool, type(None)})

_ROMANIZED_SQL = _active_library_cte() + """
    select artists.artist_key, remote.canonical_name, remote.sort_name,
           coalesce((
             select jsonb_agg(jsonb_build_object(
                      'name', aliases.alias_name, 'locale', aliases.locale,
                      'primary', aliases.is_primary_for_locale, 'kind', aliases.alias_kind))
             from integration.musicbrainz_artist_aliases aliases
             where aliases.artist_mbid = remote.mbid
           ), '[]'::jsonb) as aliases,
           (select string_agg(country.country_code, ' ' order by country.country_code)
            from integration.musicbrainz_artist_countries country
            where country.artist_mbid = remote.mbid) as countries
    from active_library
    join library.local_artists artists
      on artists.library_id = active_library.library_id and artists.artist_key = any(%(artist_keys)s::text[])
    join library.local_artist_musicbrainz_matches matches
      on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
     and matches.state = 'matched'
    join integration.musicbrainz_artists remote on remote.mbid = matches.artist_mbid
"""


def attach_artist_labels(config: Mapping[str, object], payload: object, *,
                         connect: Callable[[str], Any] | None = None) -> object:
    """``payload`` with ``artist_labels`` for the artists it names; a failed read leaves it as it was."""
    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if not database_url or not isinstance(payload, MutableMapping):
        return payload
    names = _artist_names(payload)
    split_labels = {name for name in names if name.endswith(")") and " (" in name}
    # "星門 (Japan)" shows the Latin form of "星門" before its qualifier.
    originals = {name for name in names | set(_split_names(split_labels)) if needs_romanized_name(name)}
    if not originals and not split_labels:
        return payload
    labels: dict[str, dict[str, str]] = {}
    try:
        with (connect or gallery_addition_connection)(database_url) as connection:
            if originals:
                labels.update(_romanized_labels(connection, originals))
            if split_labels:
                labels["split_artists"] = _split_qualifiers(connection, split_labels)
    except Exception as error:
        logging.getLogger(__name__).warning("Artist labels were unavailable: %s.", type(error).__name__)
        return payload
    payload["artist_labels"] = labels
    return payload


def _artist_names(payload: object) -> set[str]:
    """The names a response's rows carry. One pass by exact type: a row is mostly plain values, and an answer names
    thousands of rows."""
    names: set[str] = set()
    pending = [payload]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            for field, nested in value.items():
                kind = type(nested)
                if kind is str:
                    if field in _NAME_FIELDS:
                        names.add(nested)
                elif kind not in _PLAIN_VALUES and field not in _UNLABELED_FIELDS:
                    pending.append(nested)
            # An artist shown by its MusicBrainz name instead of its tag.
            if value.get("credited_as") or value.get("tag_differs"):
                names.add(str(value.get("canonical_name") or ""))
        elif isinstance(value, (list, tuple)):
            for nested in value:
                if type(nested) not in _PLAIN_VALUES:
                    pending.append(nested)
    return {name.strip() for name in names} - {""}


def _split_names(split_labels: Iterable[str]) -> Iterable[str]:
    """Every name a label can be a group of: "A (B) (C)" is "A" or "A (B)"."""
    for label in split_labels:
        end = label.find(" (")
        while end > 0:
            yield label[:end]
            end = label.find(" (", end + 1)


def _keys(names: Iterable[str]) -> list[str]:
    return sorted({local_inventory_identity_key(name) for name in names})


def _romanized_labels(connection: Any, originals: set[str]) -> dict[str, dict[str, str]]:
    artists = {row["artist_key"]: row for row in map(_row_mapping, connection.execute(
        _ROMANIZED_SQL, {"artist_keys": _keys(originals)}).fetchall())}
    names: dict[str, str] = {}
    languages: dict[str, str] = {}
    for name in sorted(originals):
        artist = artists.get(local_inventory_identity_key(name))
        aliases = artist and artist.get("aliases")
        latin = romanized_name(name, artist and {
            **artist, "aliases": json.loads(aliases) if isinstance(aliases, str) else aliases})
        names[name] = latin or ""
        if latin:
            languages[name] = latin_form_language(name, evidence=str(artist.get("countries") or ""))
    return {"names": names, "languages": languages}


def _split_qualifiers(connection: Any, split_labels: set[str]) -> dict[str, str]:
    groups = connection.execute(
        _active_library_cte() + ", " + _split_album_groups_cte_sql(
            "select library_id from active_library",
            artist_filter_sql=" and split_match.local_artist_id in (select named.id from library.local_artists named"
                              " where named.library_id in (select library_id from active_library)"
                              " and named.artist_key = any(%(artist_keys)s::text[]))") + """
        select distinct artists.name as artist_name, split_album_groups.group_label
        from split_album_groups
        join library.local_artists artists on artists.id = split_album_groups.artist_id
        """, {"artist_keys": _keys(_split_names(split_labels))}).fetchall()
    qualifiers = dict.fromkeys(sorted(split_labels), "")
    for row in map(_row_mapping, groups):
        name, label = str(row["artist_name"]), str(row["group_label"])
        if label in qualifiers and label.startswith(f"{name} (") and label.endswith(")"):
            qualifiers[label] = label[len(name) + 2:-1]
    return qualifiers
