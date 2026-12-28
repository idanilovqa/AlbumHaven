"""The Edits Queue's search: what is stored for a change, and what a typed query asks of it.

A change is found by its album's artist and title, its song's title and its values before and after. Each is stored in
the search key ``view_search`` compares by (case, Latin accents, punctuation and spacing ignored), one name per line, so
a query is compared by the stored text's trigram index alone and finds what ``search_terms_match_fields`` finds.
"""
from __future__ import annotations

import json
import re
from typing import Callable, Iterable, NamedTuple

from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL

QUERY_MAX_LENGTH = 200
QUERY_MAX_WORDS = 8
# A search for parts of names needs one word this long: a trigram index answers nothing shorter, so shorter words alone
# would read every change. Beside a longer word they narrow what it found; alone, they are one whole name together.
QUERY_WORD_MIN = 3
# The shortest whole name a search finds ("k9"), its letters and digits counted.
QUERY_NAME_MIN = 2
# The changes a search reads at most, of the queue and of the finished file changes each; with more, the page says
# the search found more than it shows. A search lists everything it read at once.
SEARCH_ROW_LIMIT = 200


def _key(value: object) -> str:
    # Imported here: view_search's own imports reach the corrections service, which reads this module.
    from music_app.services.view_search import compact_search_key, fold_search_accents

    return compact_search_key(fold_search_accents(str(value or "")))


def _indexed(key: str) -> str:
    """A key as the stored text holds it: every character outside ASCII as "x" and its code in six hex digits.

    The text's trigram index is of the letters and digits the database's locale knows, and under the "C" locale
    those are ASCII alone: a Cyrillic word would then be searched by reading every change. Written so, a name in any
    script is found by the index in every database, and a part of a name is still a part of its text."""
    return "".join(char if char.isascii() else f"x{ord(char):06x}" for char in key)


def search_text(names: Iterable[object]) -> str:
    """The stored search text of a change: each name's key once, a line each."""
    keys: list[str] = []
    for name in names:
        key = _indexed(_key(name))
        if key and key not in keys:
            keys.append(key)
    return "\n".join(keys)


ARTIST_FIELDS = ("album_artist", "artist")
# An album's title and its edition, one change where both change: they are decided together.
TITLE_FIELDS = ("album", "edition")


def artists_joined_kind(rows: Iterable[dict], tracks: int) -> str | None:
    """The kind of an album's album artist change when each of its ``tracks`` changes its artist alike, from the same
    name to the same other name and in the same mode: they are one change of the Edits Queue. Else None."""
    named = [row for row in rows if row["field"] in ARTIST_FIELDS]
    albums = [row for row in named if row["field"] == "album_artist"]
    alike = len({(row["current_value"], row["proposed_value"], row["mode"]) for row in named}) == 1
    return str(albums[0]["kind"]) if tracks and alike and len(albums) == 1 and len(named) == 1 + tracks else None


def _titles(rows: Iterable[dict]) -> list[dict]:
    """The album's title row and its edition row where both change, else none."""
    named = {row["field"]: row for row in rows if row["field"] in TITLE_FIELDS}
    return [named[field] for field in TITLE_FIELDS] if len(named) == len(TITLE_FIELDS) else []


def joined_kinds(rows: list[dict], tracks: int) -> dict[str, str]:
    """By field, the kind under which an album's changes that are one change of the Edits Queue are listed: its artists'
    (:func:`artists_joined_kind`), and its title's for the edition changing with it. A pair of one kind needs none."""
    artist, titles = artists_joined_kind(rows, tracks), _titles(rows)
    apart = len({row["kind"] for row in titles}) > 1 and len({row["mode"] for row in titles}) == 1
    return {**(dict.fromkeys(ARTIST_FIELDS, artist) if artist else {}),
            **(dict.fromkeys(TITLE_FIELDS, str(titles[0]["kind"])) if apart else {})}


def shared_values(rows: Iterable[dict]) -> list[object]:
    """What a search finds a title and its edition by alike, where they are one change: each other's values."""
    return [row[value] for row in _titles(rows) for value in ("current_value", "proposed_value")]


def row_search_text(album: dict, row: dict, shared: Iterable[object] = ()) -> str:
    """A compared album's row: the album's artist and title, the row's song and its two values; a title's or an
    edition's also the ``shared`` ones."""
    song = ""
    if int(row.get("track_number") or 0) > 0:
        disc = int(row.get("disc_number") or 0)
        song = next((track.get("title") or "" for track in album.get("tracks") or ()
                     if int(track.get("track_number") or 0) == int(row["track_number"])
                     and int(track.get("disc_number") or 0) in (disc, 0 if disc == 1 else disc)), "")
    return search_text((album.get("artist_name"), album.get("title"), song, row.get("current_value"),
                        row.get("proposed_value"), *(shared if row["field"] in TITLE_FIELDS else ())))


def contains_pattern(text: str) -> str:
    """The LIKE pattern of a text that holds ``text`` as it stands."""
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def contains_patterns(text: str) -> list[str]:
    """The LIKE patterns by which a name lowered by the database holds ``text`` in any case. A database of the "C"
    locale lowers ASCII letters alone: another letter is asked for in the cases a name is written in."""
    def ascii_lower(value: str) -> str:
        return "".join(char.lower() if char.isascii() else char for char in value)

    spellings = [text.lower()] if text.isascii() else [text.lower(), text.upper(), text.title(), text.capitalize()]
    return list(dict.fromkeys(contains_pattern(ascii_lower(spelling)) for spelling in spellings))


def contains_indexed(text: str) -> bool:
    """Whether a trigram index of names answers ``text`` in every locale: it has three ASCII letters or digits in a
    row, and is no year (which stands in no name's index)."""
    return bool(re.search(r"[A-Za-z0-9]{3}", text)) and not re.fullmatch(r"[0-9]{1,4}", text)


class SearchPatterns(NamedTuple):
    """What a change's text must match, every one, by ``operator``."""

    patterns: list[str]
    operator: str = "like"


def search_patterns(query: object) -> SearchPatterns:
    """The patterns of a typed query, none for an empty one: one per word, held anywhere in the text. With no word of
    QUERY_WORD_MIN characters, the query is one whole name: a line of the text, which the same trigram index answers.
    Raises ValueError for a query longer than the box allows, or for a name shorter than QUERY_NAME_MIN."""
    text = str(query or "")
    if len(text) > QUERY_MAX_LENGTH:
        raise ValueError("The search is too long.")
    words: list[str] = []
    for word in text.split():
        key = _key(word)
        if key and key not in words:
            words.append(key)
    if len(words) > QUERY_MAX_WORDS:
        raise ValueError("The search has too many words.")
    if words and max(map(len, words)) < QUERY_WORD_MIN:
        name = _key(text)
        if len(name) < QUERY_NAME_MIN:
            raise ValueError("The search needs a longer word.")
        return SearchPatterns([rf"(^|\n){re.escape(_indexed(name))}(\n|$)"], "~")
    return SearchPatterns([contains_pattern(_indexed(key)) for key in words])


# The one-time fill of the changes stored before they kept a search text (0774). It reads only what is stored: a
# change's own two values, its album's artist and title and its song's title, by their keys. Nothing is compared
# again and nothing is asked of a remote service. A library's run row (0456) is its progress, its place and its
# completion marker: the fill walks the library's albums in the queue by the rows' own album index, FILL_ALBUMS a
# batch, after the album key the run row keeps (0774's cursor). No index is built for it.
FILL_REASON = "search-text"
FILL_ALBUMS = 25
FILL_FILE_CHANGES = 200
# A change's song as the album's tracks name it, by the change's disc and track.
_NUMBERED_SONG_SQL = """(select tracks.title from library.local_tracks tracks
       where {row}.track_number > 0 and tracks.album_id = local.id and tracks.track_number = {row}.track_number
         and coalesce(tracks.disc_number, 0) in ({row}.disc_number, case when {row}.disc_number = 1 then 0 end)
       order by tracks.id limit 1)"""
_SONG_SQL = ("coalesce((select tracks.title from library.local_tracks tracks where tracks.id = correction.local_track_id), "
             + _NUMBERED_SONG_SQL.format(row="correction") + ", '')")
# Once per library, before its fill starts: how many of its albums have a change without a text. This one count reads
# the library's changes, so it runs before the corrections lock is taken; every batch after it reads by key. The
# libraries still to start are found first: joined as one query, Postgres counted before it looked whether to.
_COUNT_FILLS_SQL = f"""
    with unopened as materialized (
      select libraries.id from library.libraries
      where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                        where earlier.library_id = libraries.id and earlier.reason = '{FILL_REASON}'))
    select unopened.id as library_id, waiting.albums
    from unopened
    cross join lateral (
      select count(*) as albums from (
        select distinct correction.album_key from library.local_album_musicbrainz_correction_rows correction
        where correction.library_id = unopened.id and correction.search_text is null) album) waiting;
"""
_OPEN_FILL_SQL = f"""
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason, total_albums)
    select %(library_id)s, '{FILL_REASON}', %(albums)s
    where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                      where earlier.library_id = %(library_id)s and earlier.reason = '{FILL_REASON}');
"""
_OPEN_RUN_SQL = f"""
    select run.id, run.library_id, run.total_albums, coalesce(run.cursor_album_key, '') as cursor
    from library.musicbrainz_correction_refresh_runs run
    where run.reason = '{FILL_REASON}' and run.completed_at is null
    order by run.id limit 1;
"""
_NEXT_ALBUMS_SQL = """
    select distinct correction.album_key
    from library.local_album_musicbrainz_correction_rows correction
    where correction.library_id = %(library_id)s and correction.album_key > %(cursor)s
    order by correction.album_key limit %(albums)s;
"""
_UNFILLED_ROWS_SQL = f"""
    select correction.id, correction.album_key, correction.field, correction.kind, correction.mode, correction.current_value, correction.proposed_value,
           local.title as album_title, artists.name as artist_name, {_SONG_SQL} as song
    from library.local_album_musicbrainz_correction_rows correction
    join library.local_albums local
      on local.library_id = correction.library_id and local.album_key = correction.album_key
    left join library.local_artists artists on artists.id = local.artist_id
    where correction.library_id = %(library_id)s and correction.album_key = any(%(album_keys)s::text[])
      and correction.search_text is null;
"""
_FILL_ROWS_SQL = """
    update library.local_album_musicbrainz_correction_rows correction
    set search_text = filled.search_text, joined_kind = filled.joined_kind
    from jsonb_to_recordset(%(rows)s::jsonb) as filled(id bigint, search_text text, joined_kind text)
    where correction.id = filled.id and correction.search_text is null;
"""
_ALBUM_TRACKS_SQL = f"""
    select albums.album_key, count(*) as tracks
    from library.local_albums albums
    join library.local_tracks tracks on tracks.album_id = albums.id
    where albums.library_id = %(library_id)s and albums.album_key = any(%(album_keys)s::text[])
      and {COMPARED_TRACK_SQL}
    group by albums.album_key;
"""
_MOVE_FILL_SQL = """
    update library.musicbrainz_correction_refresh_runs run
    set cursor_album_key = %(cursor)s, checked_albums = least(run.total_albums, run.checked_albums + %(albums)s)
    where run.id = %(run_id)s;
"""
_COMPLETE_FILL_SQL = """
    update library.musicbrainz_correction_refresh_runs run
    set checked_albums = run.total_albums, completed_at = now()
    where run.id = %(run_id)s;
"""
# A finished split or conversion: its own values and its album's names; one whose album is gone is listed nowhere
# and takes an empty text. Read only while the library's fill is open; the table holds finished file changes alone.
_UNFILLED_FILE_CHANGES_SQL = f"""
    select change.id, change.current_value, change.proposed_value, local.title as album_title,
           artists.name as artist_name, coalesce({_NUMBERED_SONG_SQL.format(row="change")}, '') as song
    from library.replaced_file_changes change
    left join library.local_albums local
      on local.library_id = change.library_id and local.album_key = change.album_key
    left join library.local_artists artists on artists.id = local.artist_id
    where change.library_id = %(library_id)s and change.search_text is null
    order by change.id limit %(limit)s;
"""
_FILL_FILE_CHANGES_SQL = """
    update library.replaced_file_changes change
    set search_text = filled.search_text
    from jsonb_to_recordset(%(rows)s::jsonb) as filled(id bigint, search_text text)
    where change.id = filled.id and change.search_text is null;
"""


def _stored_text(row: dict, shared: Iterable[object] = ()) -> str:
    return search_text((row.get("artist_name"), row.get("album_title"), row.get("song"), row.get("current_value"),
                        row.get("proposed_value"), *shared))


def _filled_albums(albums: dict[str, list[dict]], joined: dict[str, dict[str, str]]) -> str:
    """The albums' rows with their texts and the kinds :func:`_joined` told."""
    return json.dumps([{"id": row["id"], "joined_kind": joined.get(key, {}).get(row["field"]),
                        "search_text": _stored_text(row, shared if row["field"] in TITLE_FIELDS else ())}
                       for key, rows in albums.items() for shared in [shared_values(rows)] for row in rows])


def _joined(connection: object, library_id: object, albums: dict[str, list[dict]]) -> dict[str, dict[str, str]]:
    """The batch's albums with changes that are one (0936), told as the comparison does: their kinds by key."""
    keys = sorted(key for key, rows in albums.items() if {row["field"] for row in rows} >= set(ARTIST_FIELDS))
    tracks = {row["album_key"]: row["tracks"] for row in map(dict, connection.execute(
        _ALBUM_TRACKS_SQL, {"library_id": library_id, "album_keys": keys}).fetchall())} if keys else {}
    kinds = {key: joined_kinds(rows, tracks.get(key, 0)) for key, rows in albums.items()}
    return {key: kind for key, kind in kinds.items() if kind}


def unopened_fills(connection: object) -> list[dict]:
    """The libraries whose fill has not started, each with its albums to fill. Needs no lock."""
    return [{"library_id": row["library_id"], "albums": row["albums"]}
            for row in map(dict, connection.execute(_COUNT_FILLS_SQL).fetchall())]


def fill_search_texts(connection: object, *, unopened: list[dict] | None = None,
                      regroup: Callable[[list[str]], object] = lambda _keys: None) -> bool:
    """One batch of the one-time fill, in the caller's transaction; whether another batch is left. ``unopened``: the
    :func:`unopened_fills` read before the caller took its lock. ``regroup`` is given the batch's
    albums whose stored groups may change with their texts.

    A library's finished file changes go first and its run completes last, so a completed run
    means every table is filled. With every run completed a call is two reads by key."""
    for library in unopened_fills(connection) if unopened is None else unopened:
        connection.execute(_OPEN_FILL_SQL, library)
    runs = connection.execute(_OPEN_RUN_SQL).fetchall()
    if not runs:
        return False
    run = dict(runs[0])
    changes = [dict(row) for row in connection.execute(
        _UNFILLED_FILE_CHANGES_SQL, {"library_id": run["library_id"], "limit": FILL_FILE_CHANGES}).fetchall()]
    if changes:
        connection.execute(_FILL_FILE_CHANGES_SQL, {"rows": json.dumps([
            {"id": change["id"], "search_text": _stored_text(change)} for change in changes])})
        return True
    # A library with nothing to fill (every new one) has no album to walk.
    keys = [] if not run["total_albums"] else [str(dict(row)["album_key"]) for row in connection.execute(
        _NEXT_ALBUMS_SQL, {"library_id": run["library_id"], "cursor": run["cursor"], "albums": FILL_ALBUMS}).fetchall()]
    if not keys:
        connection.execute(_COMPLETE_FILL_SQL, {"run_id": run["id"]})
        return True  # Another library's run may be open; the next call finds out.
    rows = [dict(row) for row in connection.execute(
        _UNFILLED_ROWS_SQL, {"library_id": run["library_id"], "album_keys": keys}).fetchall()]
    if rows:
        albums: dict[str, list[dict]] = {}
        for row in rows:
            albums.setdefault(row["album_key"], []).append(row)
        joined = _joined(connection, run["library_id"], albums)
        connection.execute(_FILL_ROWS_SQL, {"rows": _filled_albums(albums, joined)})
        if joined:
            regroup(sorted(joined))
    connection.execute(_MOVE_FILL_SQL, {"run_id": run["id"], "cursor": keys[-1],
                                        "albums": len({row["album_key"] for row in rows})})
    return True
