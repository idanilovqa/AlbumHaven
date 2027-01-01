"""MusicBrainz data corrections, shown in place of tag values (Delivery 2, S4): every applied change, and
every waiting one on a certain match, the album's own title, edition, artist and year too. Every value on a match that is
not certain stays the tag until approved (musicbrainz_corrections_postgres._SHOWN_SQL).

Where a shown correction reaches a payload: album details and its track table, and gallery
cards, get ``display_title`` and ``display_artist`` beside the unchanged tag fields, only where
they differ, and an album's original year as its shown ``display_year`` (``year`` stays the tag).
Beside the original year, a remix's own year is ``display_edition_year``, shown in
parentheses after it: "1976 (2001)". It is never written.
Album keys, sorting and the tag editor keep the real tags; search matches both
(the corrected values are stored and indexed beside the tags, 0198).

An album also keeps the name its release credits it to, shown as ``display_artist`` unless a
correction is applied, or waits or was undone: the credited name, never the artist's main one.

A listen (Last.fm now-playing and scrobbles, and each new listen history row, which the retry
queue sends as stored) names its track as the player shows it: ``with_corrected_listen_names``.

The same read gives gallery cards ``title_latin``, the stored Latin form of an album title in
another script (0256), which phone album rows show under the title (approved b3-1d3); never
beside a corrected title, which it was not made from.
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping, MutableMapping
from typing import Any

from music_app.services.artist_credit_parts import collapsed_credit, credit_artists_sql
from music_app.services.discogs_album_matches_postgres import discogs_edition_sql
from music_app.services.musicbrainz_correction_kinds import credited_album_artist, in_own_letters
from music_app.services.musicbrainz_corrections_postgres import album_display_rows, artist_not_shown_sql
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte, _connect, _row_mapping
from music_app.services.postgres_connections import gallery_addition_connection
from music_app.services.tracklist_sections import local_disc_number, untagged_disc
from music_app.services.track_transliteration import latin_form_language

_TRACK_FIELDS = {"title": "display_title", "artist": "display_artist"}
# A track's place in the edition's order (or a renumbered extra), shown at once; its tags change when written.
_TRACK_PLACES = {"track_number": "display_track_number", "disc_number": "display_disc_number"}


def _number(value: object, default: int = 0) -> int:
    try:
        return int(value or default)
    except (TypeError, ValueError):
        return default


def credited_artist_name(credit: object) -> str | None:
    """The name to show for a release: its own credit, joined as credited ("A & B’s Band"), or one
    artist's credited name where it is not their main one. None for the main name itself, which
    leaves the album as it is. Display only: the album artist tag keeps its general name."""
    if isinstance(credit, str):
        credit = json.loads(credit)
    if not isinstance(credit, list) or not (credit := collapsed_credit(credit)):
        return None
    if len(credit) > 1:
        return credited_album_artist(credit) or None
    name, main = (str(credit[0].get(key) or "").strip() for key in ("name", "artist_name"))
    return credited_album_artist(credit) if name and main and name != main else None


def credit_links(credit: object, artists: object) -> list[dict[str, object]] | None:
    """A credit of several artists: each credited name with the join phrase after it, and
    the library artist whose gallery it opens (None when the artist is not in the library)."""
    if isinstance(credit, str):
        credit = json.loads(credit)
    if isinstance(artists, str):
        artists = json.loads(artists)
    parts = collapsed_credit(credit if isinstance(credit, list) else [])
    if len(parts) < 2:
        return None
    linked = artists if isinstance(artists, Mapping) else {}
    return [{"name": str(part.get("name") or part.get("artist_name") or ""), "join": str(part.get("join_phrase") or ""),
             "artist": linked.get(str(part.get("artist_mbid") or "")) or None} for part in parts]


def _apply_edition_year(album: MutableMapping[str, object], original: object, edition: object) -> None:
    """A remix's own year, only beside the original year it follows: not beside a tag year
    shown because the year correction was undone."""
    shown = str(album.get("display_year") or album.get("year") or "")
    if edition and original and shown == str(original):
        album["display_edition_year"] = str(edition)


def _apply_credited_artist(album: MutableMapping[str, object]) -> None:
    shown = (album.get("musicbrainz_release") or {}).get("credited_artist")
    artist = album.get("musicbrainz_artist") or {}
    # A split name's label ("Twin Name (Poland)") gives way only to a really different credit.
    if shown and not (artist.get("group_label") and shown == artist.get("canonical_name")):
        album["display_artist"] = in_own_letters(album.get("album_artist"), shown)


def apply_correction_display(connection: Any, album: MutableMapping[str, object], *, album_id: object,
                             shown: list[Mapping[str, object]] | None = None) -> None:
    """Add the credited name and the shown corrections of the album (by its row id) to its
    details payload. The credited name is added even when it equals the tag: details would
    otherwise show the main name of a tag that differs from it. ``shown`` are the rows when the
    caller read them already (album details' one MusicBrainz statement)."""
    if not album_id:
        return
    _apply_credited_artist(album)
    release = album.get("musicbrainz_release") or {}
    _apply_shown_rows(album, album_display_rows(connection, album_id=album_id) if shown is None else shown)
    _apply_edition_year(album, release.get("original_year"), release.get("edition_year"))
    # The credit's links, while the album shows that credit (an applied correction shows another name).
    if release.get("credit_links") and album.get("display_artist") == release.get("credited_artist"):
        album["artist_credit_links"] = release["credit_links"]


def _apply_shown_rows(album: MutableMapping[str, object], shown: list[Mapping[str, object]]) -> None:
    if not shown:
        return
    album_fields = {"album": ("name", "display_title"), "album_artist": ("album_artist", "display_artist"),
                    "year": ("display_year", "display_year"), "edition": ("edition", "display_edition")}
    listed = [track for track in album.get("tracks") or [] if isinstance(track, MutableMapping)]
    untagged = untagged_disc(track.get("disc_number") for track in listed)
    tracks = {(local_disc_number(track.get("disc_number"), untagged), _number(track.get("track_number"))): track
              for track in listed}
    # A row naming its track (two songs at one place) shows on that track alone.
    named = {str(track["key"]): track for track in listed if track.get("key")}
    # A change that names its track goes last: it shows there over one that names only the track's place.
    for correction in sorted(shown, key=lambda row: bool(row.get("track_key"))):
        field, proposed = correction["field"], correction["proposed_value"]
        if correction.get("shown") is False:  # The album artist alone: the tag's, over the credit and the main name.
            album["display_artist"] = album.get("album_artist")
            continue
        if field in album_fields:
            tag_field, display_field = album_fields[field]
            if str(album.get(tag_field) or "") != proposed:
                album[display_field] = proposed
                if field == "album_artist":
                    album["artist_corrected"] = True
            continue
        track = (named.get(str(correction["track_key"])) if correction.get("track_key")
                 else tracks.get((_number(correction["disc_number"]), _number(correction["track_number"]))))
        if track is None:
            continue
        if field == "file":  # A broken file proposed for deletion: listed apart until it is removed.
            track["display_local_only"] = True
        elif field in _TRACK_PLACES:
            if _number(proposed) and _number(track.get(field)) != _number(proposed):
                track[_TRACK_PLACES[field]] = _number(proposed)
        elif field in _TRACK_FIELDS and track.get(field) != proposed:
            track[_TRACK_FIELDS[field]] = proposed


# By the index on (library_id, album_key): named without its library, an album costs a read of every album (PG 17).
_PAYLOAD_SQL = _active_library_cte() + """
    select albums.album_key, albums.corrected_title, albums.corrected_album_artist, albums.corrected_release_year,
           albums.corrected_edition, placed.edition_placement,
           case when albums.other_local_edition
                then coalesce(albums.corrected_edition, nullif(btrim(albums.metadata ->> 'edition'), '')) end as card_edition,
           latin.latin as title_latin, latin.reading_evidence as title_latin_evidence,
           case when not """ + artist_not_shown_sql("albums") + """ then releases.artist_credit end as artist_credit,
           decision.original_year, decision.edition_year, decision.release_group_mbid is not null as has_release_group,
           """ + credit_artists_sql("releases.artist_credit", "albums.library_id") + """ as credit_artists,
           coalesce(identity.artist_mbid, artist_match.artist_mbid)::text as artist_mbid
    from library.local_albums albums
    left join library.local_album_artist_identities identity
      on identity.library_id = albums.library_id and identity.album_key = albums.album_key
    left join library.local_artist_musicbrainz_matches artist_match
      on artist_match.library_id = albums.library_id and artist_match.local_artist_id = albums.artist_id
     and artist_match.state = 'matched'
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
     and decision.state <> 'unresolved'
    left join integration.musicbrainz_releases releases
      on releases.mbid = decision.release_mbid and decision.state = 'release'
     and (jsonb_array_length(releases.artist_credit) > 1
          or releases.artist_credit -> 0 ->> 'name' is distinct from releases.artist_credit -> 0 ->> 'artist_name')
    left join library.local_album_latin_titles latin
      on latin.album_id = albums.id and latin.source_title = coalesce(albums.corrected_title, albums.title)
     and latin.latin is not null
    cross join lateral (select case when decision.state = 'release' then decision.edition_placement
                                    else """ + discogs_edition_sql("albums", "edition_placement") + """ end
                                 as edition_placement) placed
    where albums.library_id = (select library_id from active_library)
      and albums.album_key = any(%(album_keys)s::text[])
      and (albums.corrected_title is not null or albums.corrected_album_artist is not null
           or albums.corrected_release_year is not null or albums.corrected_edition is not null
           or latin.album_id is not null or releases.mbid is not null or decision.edition_year is not null
           or albums.other_local_edition or placed.edition_placement = 'after'
           or identity.artist_mbid is not null or artist_match.artist_mbid is not null
           or decision.release_group_mbid is not null);
"""


_CORRECTED_NAMES_SQL = """
    select id, corrected_title as display_title, corrected_album_artist as display_artist, corrected_release_year::text as display_year
    from library.local_albums
    where id = any(%(album_ids)s::bigint[])
      and (corrected_title is not null or corrected_album_artist is not null or corrected_release_year is not null)
"""


def corrected_names(config: Mapping[str, object] | None, album_ids: Iterable[object], *, connect=None) -> dict[int, dict[str, object]] | None:
    """What is corrected of these albums' titles, artists and years, as display fields, by album id: one keyed read.
    An album nothing is corrected of is left out. None when it cannot be read."""
    database_url = str((config or {}).get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    wanted = sorted({album_id for value in album_ids if (album_id := _number(value)) > 0})
    if not database_url or not wanted:
        return None
    try:
        with (connect or _connect)(database_url) as connection:
            rows = [_row_mapping(row) for row in connection.execute(_CORRECTED_NAMES_SQL, {"album_ids": wanted}).fetchall()]
    except Exception:
        return None
    return {int(row["id"]): {**{field: row[field] for field in ("display_title", "display_artist", "display_year") if row.get(field)},
                             **({"artist_corrected": True} if row.get("display_artist") else {})} for row in rows}


def with_corrected_names(album: Mapping[str, object], corrected: Mapping[int, Mapping[str, object]] | None) -> dict[str, object]:
    """A kept copy of an album with its names as corrected now: an undone correction goes, a credited name stays."""
    if corrected is None:
        return dict(album)
    stale = {"display_title", "display_year", "artist_corrected"} | ({"display_artist"} if album.get("artist_corrected") else set())
    return {**{field: value for field, value in album.items() if field not in stale},
            **corrected.get(_number(album.get("album_id") or album.get("id")), {})}


def names_to_search_by(album: Mapping[str, object]) -> tuple[str, str, int | None]:
    """Artist, title and year for a search: the corrected value, else the tag. Never the credited name, no correction."""
    artist = album.get("display_artist") if album.get("artist_corrected") else None
    year = _number(album.get("display_year")) or album.get("year")
    return (str(artist or album.get("album_artist") or ""), str(album.get("display_title") or album.get("name") or album.get("album") or ""),
            year if isinstance(year, int) else None)


# The long lists of a gallery response that hold songs or tree rows, never album cards.
_LISTS_WITHOUT_CARDS = frozenset({"artists_sidebar", "library_non_album_tracks", "non_album_tracks", "tracks"})


def _album_cards(value: object) -> Iterator[MutableMapping[str, object]]:
    """The album cards of a view payload. A card's own fields are not read: it holds no other card."""
    if isinstance(value, MutableMapping):
        if value.get("key") and "name" in value and "album_artist" in value:
            yield value
            return
        for field, nested in value.items():
            if field not in _LISTS_WITHOUT_CARDS and isinstance(nested, (MutableMapping, list)):
                yield from _album_cards(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _album_cards(nested)


def project_correction_display(config: Mapping[str, object], payload: object, *, connect=None) -> object:
    """Gallery cards: each album in a view payload gets ``display_title``, ``display_artist`` and
    ``display_year`` from its stored corrected values, only when they differ from what it shows
    (album keys, sorting and the tag fields are unchanged), ``display_edition_year`` beside the
    original year, ``artist_corrected`` where the shown artist is a correction,
    ``title_latin`` (with ``title_latin_language``) when the title it shows, the
    corrected one or the tag's, has a stored Latin form, ``display_edition``, the edition its title loses,
    ``card_edition``, the edition a card names (only
    while the library holds another edition of the album), ``edition_on_tracks`` where Album Details heads the edition's own
    songs with its name, and ``album_artist_mbid``, the MusicBrainz artist the album resolves to
    (its own identity, else its artist's match), by which a gallery header joins only one artist's spellings, and
    ``has_musicbrainz_id`` where the album is matched, by which its menu words MusicBrainz Info.
    One indexed read per response, on the connections requests use, so background work never delays it; a
    failure changes nothing."""
    albums = list(_album_cards(payload))
    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if not albums or not database_url:
        return payload
    try:
        with (connect or gallery_addition_connection)(database_url) as connection:
            rows = {str(row["album_key"]): row for row in map(_row_mapping, connection.execute(
                _PAYLOAD_SQL, {"album_keys": sorted({str(album["key"]) for album in albums})}).fetchall())}
    except Exception:
        return payload
    for album in albums:
        row = rows.get(str(album["key"]))
        if not row:
            continue
        if row.get("artist_mbid"):
            album["album_artist_mbid"] = row["artist_mbid"]
        if row.get("has_release_group"):
            album["has_musicbrainz_id"] = True
        if row.get("corrected_title") and row["corrected_title"] != album.get("name"):
            album["display_title"] = row["corrected_title"]
        if row.get("title_latin"):
            album["title_latin"] = row["title_latin"]
            # D2 row 21: the language Settings "Exclude languages" hides it by.
            album["title_latin_language"] = latin_form_language(row.get("corrected_title") or album.get("name"),
                                                                evidence=row.get("title_latin_evidence") or "")
        credited = credited_artist_name(row.get("artist_credit"))
        shown = row.get("corrected_album_artist") or in_own_letters(album.get("album_artist"), credited or "")
        if shown and shown != album.get("album_artist"):
            album["display_artist"] = shown
            if row.get("corrected_album_artist"):
                album["artist_corrected"] = True
        if credited and shown == credited and (links := credit_links(row.get("artist_credit"), row.get("credit_artists"))):
            album["artist_credit_links"] = links
        year = row.get("corrected_release_year")
        if year and str(year) != str(album.get("display_year") or album.get("year") or ""):
            album["display_year"] = str(year)
        if row.get("corrected_edition") and row["corrected_edition"] != album.get("edition"):
            album["display_edition"] = row["corrected_edition"]
        if row.get("card_edition"):
            album["card_edition"] = row["card_edition"]
        if row.get("edition_placement") == "after":
            album["edition_on_tracks"] = True  # The opened album says for certain.
        _apply_edition_year(album, row.get("original_year"), row.get("edition_year"))
    return payload


_LISTEN_SQL = """
    select tracks.corrected_title as title, tracks.corrected_artist as artist,
           -- A song a bonus-only join put on this album (album_bonus_joins, applied) is listened to on this album: its
           -- own album tag names only the extra disc.
           coalesce(albums.corrected_title, case when exists (
             select 1 from library.album_bonus_joins joins
             where joins.library_id = albums.library_id and joins.main_album_key = albums.album_key
               and joins.state = 'joined' and joins.applied_at is not null and tracks.id = any(joins.bonus_track_ids)
           ) then albums.title end) as album,
           tracks.corrected_track_number as track_number,
           albums.corrected_album_artist as album_artist,
           -- The album artist's tag, by which a track by the album artist is told from a guest's; read only where
           -- another name is shown for it.
           case when albums.corrected_album_artist is not null or releases.mbid is not null then (
             select artists.name from library.local_artists artists where artists.id = albums.artist_id
           ) end as tag_album_artist,
           -- Without a credit of the release there is none to hold back, so the changes are not read.
           case when releases.mbid is null then null
                when not """ + artist_not_shown_sql("albums") + """ then releases.artist_credit end as artist_credit
    from library.local_tracks tracks
    join library.local_albums albums on albums.id = tracks.album_id and albums.library_id = %(library_id)s
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key and decision.state = 'release'
    left join integration.musicbrainz_releases releases
      on releases.mbid = decision.release_mbid
     -- A credit the app shows (credited_artist_name): of several artists, or of one under another than its main name.
     and (jsonb_array_length(releases.artist_credit) > 1
          or btrim(releases.artist_credit -> 0 ->> 'artist_name') <> ''
             and releases.artist_credit -> 0 ->> 'name' <> releases.artist_credit -> 0 ->> 'artist_name')
    where tracks.id = coalesce(%(track_id)s::bigint, (
      select files.track_id from library.local_track_files files where files.private_path = %(path)s));
"""


def with_corrected_listen_names(config: Mapping[str, object], payload: dict, *, library_id: object,
                                connect=None) -> dict:
    """A listen write's payload with its track named as the player shows it: the shown
    corrections of the track (title, artist, track number) and its album, written to files or not, and the album's
    credited name; the track artist follows the shown album artist only where it is the album artist's
    tag in the library, as in the player (albumTrackShownArtist): a guest keeps its name, whatever album artist the
    payload names. A song of a joined extra disc names the album it is shown on, not the disc its album tag names.
    A field nothing corrects, and an undone change, keep the tags the payload sent. The track
    is the resolved ``path`` or CUE ``canonical_match``, read by key in ``library_id`` with one
    indexed statement; a failure changes nothing."""
    match = payload.get("canonical_match") if isinstance(payload.get("canonical_match"), Mapping) else {}
    track_id = str(match.get("library_track_id") or "").strip()
    path = str(payload.get("path") or "").strip()
    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if not (track_id.isdigit() or path) or not database_url or not library_id:
        return payload
    try:
        with (connect or _connect)(database_url) as connection:
            row = connection.execute(_LISTEN_SQL, {"library_id": library_id, "path": path or None,
                                                   "track_id": int(track_id) if track_id.isdigit() else None}
                                     ).fetchone()
    except Exception:
        return payload
    if not row:
        return payload
    row = _row_mapping(row)
    album_artist = row.get("album_artist") or credited_artist_name(row.get("artist_credit"))
    names = {key: row[key] for key in ("title", "album") if row.get(key)}
    if row.get("track_number"):
        names["track_number"] = str(row["track_number"])
    if album_artist:
        names["album_artist"] = album_artist
    if row.get("artist"):
        names["artist"] = row["artist"]
    elif album_artist and str(payload.get("artist") or "").strip() == str(row.get("tag_album_artist") or "").strip():
        names["artist"] = album_artist
    return {**payload, **names} if names else payload
