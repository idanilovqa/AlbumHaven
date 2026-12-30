"""The dimmed text beside an artist's name, sent with the rows that name the artist.

``artist_labels`` of a response: ``names`` (an original-script name's Latin form), ``languages`` (that form's
language, for Settings "Exclude languages") and ``split_artists`` (the qualifier of a same-name artist's group,
{"Twin Name (Poland)": "Poland"}). The response's own names are looked up by artist key and nothing else is read; a
response with no original-script name and no name ending in a qualifier reads nothing. A name shown in place of an
album's tag that no artist of the library has gets its Latin form from the album's own MusicBrainz artist: the tag where
MusicBrainz knows the artist by it, else as above. A name that was looked up and
has no label answers "", so the page drops a label it showed before.
"""
from __future__ import annotations

import json
import logging
from collections import Counter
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
# Album Details' rows, there twice (its list block): of a row's many values, only its credit line names artists.
_TRACK_ROWS = "track_rows"
# Values of a response that hold no rows.
_PLAIN_VALUES = frozenset({str, int, float, bool, type(None)})

_REMOTE_NAMES = """remote.canonical_name, remote.sort_name,
           coalesce((
             select jsonb_agg(jsonb_build_object(
                      'name', aliases.alias_name, 'locale', aliases.locale,
                      'primary', aliases.is_primary_for_locale, 'kind', aliases.alias_kind))
             from integration.musicbrainz_artist_aliases aliases
             where aliases.artist_mbid = remote.mbid
           ), '[]'::jsonb) as aliases,
           (select string_agg(country.country_code, ' ' order by country.country_code)
            from integration.musicbrainz_artist_countries country
            where country.artist_mbid = remote.mbid) as countries"""
_ROMANIZED_SQL = _active_library_cte() + f"""
    select artists.artist_key, {_REMOTE_NAMES}
    from active_library
    join library.local_artists artists
      on artists.library_id = active_library.library_id and artists.artist_key = any(%(artist_keys)s::text[])
    join library.local_artist_musicbrainz_matches matches
      on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
     and matches.state = 'matched'
    join integration.musicbrainz_artists remote on remote.mbid = matches.artist_mbid
"""
_SHOWN_ARTISTS_SQL = f"""
    select remote.mbid::text as artist_mbid, {_REMOTE_NAMES}
    from integration.musicbrainz_artists remote
    where remote.mbid = any(%(artist_mbids)s::uuid[])
"""


def attach_artist_labels(config: Mapping[str, object], payload: object, *,
                         connect: Callable[[str], Any] | None = None) -> object:
    """``payload`` with ``artist_labels`` for the artists it names; a failed read leaves it as it was."""
    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if not database_url or not isinstance(payload, MutableMapping):
        return payload
    names, shown_for = _artist_names(payload)
    split_labels = {name for name in names if name.endswith(")") and " (" in name}
    # "星門 (Japan)" shows the Latin form of "星門" before its qualifier.
    originals = {name for name in names | set(_split_names(split_labels)) if needs_romanized_name(name)}
    if not originals and not split_labels:
        return payload
    labels: dict[str, dict[str, str]] = {}
    try:
        with (connect or gallery_addition_connection)(database_url) as connection:
            if originals:
                labels.update(_romanized_labels(connection, originals, shown_for))
            if split_labels:
                labels["split_artists"] = _split_qualifiers(connection, split_labels)
    except Exception as error:
        logging.getLogger(__name__).warning("Artist labels were unavailable: %s.", type(error).__name__)
        return payload
    payload["artist_labels"] = labels
    return payload


def _artist_names(payload: object) -> tuple[set[str], list[Mapping[str, object]]]:
    """The names a response's rows carry, and the albums that show another artist name than their tag. One pass by exact
    type: a row is mostly plain values, and an answer names thousands of rows."""
    names: set[str] = set()
    shown_for: list[Mapping[str, object]] = []
    pending = [payload]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            for field, nested in value.items():
                kind = type(nested)
                if kind is str:
                    if field in _NAME_FIELDS:
                        names.add(nested)
                        if field == "display_artist":
                            shown_for.append(value)
                elif field == _TRACK_ROWS:
                    names.update([part["artist"] for row in nested or () for part in row.get("secondary_credit") or ()
                                  if part.get("artist")])
                elif kind not in _PLAIN_VALUES and field not in _UNLABELED_FIELDS:
                    pending.append(nested)
            # An artist shown by its MusicBrainz name instead of its tag.
            if value.get("credited_as") or value.get("tag_differs"):
                names.add(str(value.get("canonical_name") or ""))
        elif isinstance(value, (list, tuple)):
            for nested in value:
                if type(nested) not in _PLAIN_VALUES:
                    pending.append(nested)
    return {name.strip() for name in names} - {""}, shown_for


def _split_names(split_labels: Iterable[str]) -> Iterable[str]:
    """Every name a label can be a group of: "A (B) (C)" is "A" or "A (B)"."""
    for label in split_labels:
        end = label.find(" (")
        while end > 0:
            yield label[:end]
            end = label.find(" (", end + 1)


def _keys(names: Iterable[str]) -> list[str]:
    return sorted({local_inventory_identity_key(name) for name in names})


def _shown_artists(connection: Any, albums: Iterable[Mapping[str, object]], unnamed: set[str],
                   ) -> Iterable[tuple[str, dict[str, object], list[str]]]:
    """Each name of ``unnamed`` an album shows for its MusicBrainz artist's own, with that artist and the album artist
    tags it is shown for, the commonest first. The artist is the one the album names, else its tag's. A name the artist
    does not have (a joint credit) is left out."""
    tags: dict[tuple[str, str], Counter[str]] = {}
    keys: set[str] = set()
    for album in albums:
        name = str(album.get("display_artist") or "").strip()
        artist = album.get("musicbrainz_artist")
        tag = str(album.get("album_artist") or "").strip()
        if name not in unnamed:
            continue
        of = album.get("album_artist_mbid") or isinstance(artist, Mapping) and artist.get("artist_mbid")
        if not of:
            keys.add(of := local_inventory_identity_key(tag))
        tags.setdefault((name, str(of)), Counter())[tag] += 1
    artists = _matched_artists(connection, sorted(keys)) if keys else {}
    if mbids := sorted({of for _name, of in tags} - keys):
        artists.update({row["artist_mbid"]: _with_aliases(row) for row in map(_row_mapping, connection.execute(
            _SHOWN_ARTISTS_SQL, {"artist_mbids": mbids}).fetchall())})
    for (name, of), found in sorted(tags.items()):
        artist = artists.get(of)
        if artist and name.casefold() in {str(known or "").strip().casefold() for known in (
                artist.get("canonical_name"), *(alias.get("name") for alias in artist["aliases"]))}:
            yield name, artist, sorted(found, key=lambda tag: (-found[tag], tag))


def _with_aliases(row: Mapping[str, object]) -> dict[str, object]:
    aliases = row.get("aliases")
    return {**row, "aliases": json.loads(aliases) if isinstance(aliases, str) else aliases or []}


def _matched_artists(connection: Any, artist_keys: list[str]) -> dict[str, dict[str, object]]:
    return {row["artist_key"]: _with_aliases(row) for row in map(_row_mapping, connection.execute(
        _ROMANIZED_SQL, {"artist_keys": artist_keys}).fetchall())}


def _romanized_labels(connection: Any, originals: set[str],
                      shown_for: Iterable[Mapping[str, object]]) -> dict[str, dict[str, str]]:
    artists = _matched_artists(connection, _keys(originals))
    names = dict.fromkeys(sorted(originals), "")
    languages: dict[str, str] = {}

    def label(name: str, artist: Mapping[str, object] | None, tags: Iterable[str] = ()) -> None:
        if latin := romanized_name(name, artist, tags=tags):
            names[name] = latin
            languages[name] = latin_form_language(name, evidence=str(artist.get("countries") or ""))

    for name in names:
        label(name, artists.get(local_inventory_identity_key(name)))
    for name, artist, tags in _shown_artists(connection, shown_for, {name for name in names if not names[name]}):
        if not names[name]:
            label(name, artist, tags)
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
