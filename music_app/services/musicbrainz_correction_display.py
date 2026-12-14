"""MusicBrainz data corrections, shown in place of tag values (Delivery 2, S4): every change,
applied or waiting for approval, at once; approval decides only the write.

Where a shown correction reaches a payload: album details and its track table, and gallery
cards, get ``display_title`` and ``display_artist`` beside the unchanged tag fields, only where
they differ, and an album's original year as its shown ``display_year`` (``year`` stays the tag).
Beside the original year, a remaster or remix year is ``display_edition_year``, shown in
parentheses after it: "1976 (2001)". It is never written.
Album keys, sorting and the tag editor keep the real tags; search matches both
(the corrected values are stored and indexed beside the tags, 0198).

An album also keeps the name its release credits it to, shown as ``display_artist`` unless a
correction is applied: the credited name, never the artist's main one.

The same read gives gallery cards ``title_latin``, the stored Latin form of an album title in
another script (0256), which phone album rows show under the title (approved b3-1d3); never
beside a corrected title, which it was not made from.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, MutableMapping
from typing import Any

from music_app.services.musicbrainz_correction_kinds import credited_album_artist
from music_app.services.musicbrainz_corrections_postgres import album_display_rows
from music_app.services.musicbrainz_enrichment_postgres import _connect, _row_mapping
from music_app.services.tracklist_sections import local_disc_number, untagged_disc

_TRACK_FIELDS = {"title": "display_title", "artist": "display_artist"}


def _number(value: object, default: int = 0) -> int:
    try:
        return int(value or default)
    except (TypeError, ValueError):
        return default


def credited_artist_name(credit: object) -> str | None:
    """The name to show for a release credited to one artist under another name than their main
    one. None otherwise: a joint credit, or the main name itself, leaves the album as it is."""
    if isinstance(credit, str):
        credit = json.loads(credit)
    if not isinstance(credit, list) or len(credit) != 1:
        return None
    name, main = (str(credit[0].get(key) or "").strip() for key in ("name", "artist_name"))
    return credited_album_artist(credit) if name and main and name != main else None


def _apply_edition_year(album: MutableMapping[str, object], original: object, edition: object) -> None:
    """A remaster or remix year, only beside the original year it follows: not beside a tag year
    shown because the year correction was undone."""
    shown = str(album.get("display_year") or album.get("year") or "")
    if edition and original and shown == str(original):
        album["display_edition_year"] = str(edition)


def _apply_credited_artist(album: MutableMapping[str, object]) -> None:
    shown = (album.get("musicbrainz_release") or {}).get("credited_artist")
    artist = album.get("musicbrainz_artist") or {}
    # A split name's label ("Twin Name (Poland)") gives way only to a really different credit.
    if shown and not (artist.get("group_label") and shown == artist.get("canonical_name")):
        album["display_artist"] = shown


def apply_correction_display(connection: Any, album: MutableMapping[str, object], *, album_id: object) -> None:
    """Add the credited name and the shown corrections of the album (by its row id) to its
    details payload. The credited name is added even when it equals the tag: details would
    otherwise show the main name of a tag that differs from it."""
    if not album_id:
        return
    _apply_credited_artist(album)
    release = album.get("musicbrainz_release") or {}
    _apply_shown_rows(album, album_display_rows(connection, album_id=album_id))
    _apply_edition_year(album, release.get("original_year"), release.get("edition_year"))


def _apply_shown_rows(album: MutableMapping[str, object], shown: list[Mapping[str, object]]) -> None:
    if not shown:
        return
    album_fields = {"album": ("name", "display_title"), "album_artist": ("album_artist", "display_artist"),
                    "year": ("display_year", "display_year")}
    listed = [track for track in album.get("tracks") or [] if isinstance(track, MutableMapping)]
    untagged = untagged_disc(track.get("disc_number") for track in listed)
    tracks = {(local_disc_number(track.get("disc_number"), untagged), _number(track.get("track_number"))): track
              for track in listed}
    for correction in shown:
        field, proposed = correction["field"], correction["proposed_value"]
        if field in album_fields:
            tag_field, display_field = album_fields[field]
            if str(album.get(tag_field) or "") != proposed:
                album[display_field] = proposed
            continue
        if field not in _TRACK_FIELDS:
            continue  # disc and track numbers have no display field
        track = tracks.get((_number(correction["disc_number"]), _number(correction["track_number"])))
        if track is not None and track.get(field) != proposed:
            track[_TRACK_FIELDS[field]] = proposed


_PAYLOAD_SQL = """
    select albums.album_key, albums.corrected_title, albums.corrected_album_artist, albums.corrected_release_year,
           latin.latin as title_latin, releases.artist_credit, decision.original_year, decision.edition_year
    from library.local_albums albums
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
     and decision.state <> 'unresolved'
    left join integration.musicbrainz_releases releases
      on releases.mbid = decision.release_mbid and decision.state = 'release'
     and releases.artist_credit -> 0 ->> 'name' is distinct from releases.artist_credit -> 0 ->> 'artist_name'
    left join library.local_album_latin_titles latin
      on latin.album_id = albums.id and latin.source_title = albums.title and latin.latin is not null
    where albums.album_key = any(%(album_keys)s::text[])
      and (albums.corrected_title is not null or albums.corrected_album_artist is not null
           or albums.corrected_release_year is not null
           or latin.album_id is not null or releases.mbid is not null or decision.edition_year is not null);
"""


def project_correction_display(config: Mapping[str, object], payload: object, *, connect=None) -> object:
    """Gallery cards: each album in a view payload gets ``display_title``, ``display_artist`` and
    ``display_year`` from its stored corrected values, only when they differ from what it shows
    (album keys, sorting and the tag fields are unchanged), ``display_edition_year`` beside the
    original year, and ``title_latin`` when its tag title
    shows and has a stored Latin form. One indexed read per response; a failure changes nothing."""
    albums: list[MutableMapping[str, object]] = []

    def visit(value: object) -> None:
        if isinstance(value, MutableMapping):
            if value.get("key") and "name" in value and "album_artist" in value:
                albums.append(value)
            for nested in tuple(value.values()):
                visit(nested)
        elif isinstance(value, list):
            for nested in value:
                visit(nested)

    visit(payload)
    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if not albums or not database_url:
        return payload
    try:
        with (connect or _connect)(database_url) as connection:
            rows = {str(row["album_key"]): row for row in map(_row_mapping, connection.execute(
                _PAYLOAD_SQL, {"album_keys": sorted({str(album["key"]) for album in albums})}).fetchall())}
    except Exception:
        return payload
    for album in albums:
        row = rows.get(str(album["key"]))
        if not row:
            continue
        if row.get("corrected_title") and row["corrected_title"] != album.get("name"):
            album["display_title"] = row["corrected_title"]
        elif row.get("title_latin"):
            album["title_latin"] = row["title_latin"]
        shown = row.get("corrected_album_artist") or credited_artist_name(row.get("artist_credit"))
        if shown and shown != album.get("album_artist"):
            album["display_artist"] = shown
        year = row.get("corrected_release_year")
        if year and str(year) != str(album.get("display_year") or album.get("year") or ""):
            album["display_year"] = str(year)
        _apply_edition_year(album, row.get("original_year"), row.get("edition_year"))
    return payload
