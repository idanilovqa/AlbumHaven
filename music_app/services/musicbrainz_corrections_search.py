"""The Edits Queue's search: what is stored for a change, and what a typed query asks of it.

A change is found by its album's artist and title, its song's title and its values before and after. Each is stored in
the search key ``view_search`` compares by (case, Latin accents, punctuation and spacing ignored), one name per line, so
a query is compared by the stored text's trigram index alone and finds what ``search_terms_match_fields`` finds.
"""
from __future__ import annotations

from typing import Iterable

QUERY_MAX_LENGTH = 200
QUERY_MAX_WORDS = 8
# A search needs one word this long: a trigram index answers nothing shorter, so shorter words alone would read every
# change. Beside a longer word they narrow what it found.
QUERY_WORD_MIN = 3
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


def row_search_text(album: dict, row: dict) -> str:
    """A compared album's row: the album's artist and title, the row's song and its two values."""
    song = ""
    if int(row.get("track_number") or 0) > 0:
        disc = int(row.get("disc_number") or 0)
        song = next((track.get("title") or "" for track in album.get("tracks") or ()
                     if int(track.get("track_number") or 0) == int(row["track_number"])
                     and int(track.get("disc_number") or 0) in (disc, 0 if disc == 1 else disc)), "")
    return search_text((album.get("artist_name"), album.get("title"), song, row.get("current_value"),
                        row.get("proposed_value")))


def search_patterns(query: object) -> list[str]:
    """The LIKE patterns of a typed query, one per word, every one of which a change's text must hold; none for an
    empty query. Raises ValueError for a query longer than the box allows, or with no word of QUERY_WORD_MIN
    characters."""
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
        raise ValueError("The search needs a longer word.")
    return ["%" + _indexed(key).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for key in words]


# The one-time fill of the changes stored before they kept a search text (0774). It reads only what is stored: a
# change's own two values, its album's artist and title and its song's title, by their keys. Nothing is compared
# again and nothing is asked of a remote service. A batch is FILL_ALBUMS albums of the queue, found by 0774's index of
# the rows without a text, which empties as the fill goes; a library's run row (0456) says how far it is and, once
# completed, that it is done.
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
_OPEN_FILL_SQL = f"""
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason, total_albums, completed_at)
    select libraries.id, '{FILL_REASON}', waiting.albums, case when waiting.albums = 0 then now() end
    from library.libraries
    cross join lateral (
      select count(*) as albums from (
        select distinct correction.album_key from library.local_album_musicbrainz_correction_rows correction
        where correction.library_id = libraries.id and correction.search_text is null) album) waiting
    where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                      where earlier.library_id = libraries.id and earlier.reason = '{FILL_REASON}');
"""
_UNFILLED_ROWS_SQL = f"""
    with albums as (
      select distinct correction.library_id, correction.album_key
      from library.local_album_musicbrainz_correction_rows correction
      where correction.search_text is null
      order by correction.library_id, correction.album_key limit %(albums)s
    )
    select correction.id, correction.library_id, correction.album_key, correction.current_value,
           correction.proposed_value, local.title as album_title, artists.name as artist_name,
           {_SONG_SQL} as song
    from albums
    join library.local_album_musicbrainz_correction_rows correction
      on correction.library_id = albums.library_id and correction.album_key = albums.album_key
     and correction.search_text is null
    join library.local_albums local
      on local.library_id = correction.library_id and local.album_key = correction.album_key
    left join library.local_artists artists on artists.id = local.artist_id;
"""
_FILL_ROWS_SQL = """
    update library.local_album_musicbrainz_correction_rows correction
    set search_text = filled.search_text
    from jsonb_to_recordset(%(rows)s::jsonb) as filled(id bigint, search_text text)
    where correction.id = filled.id and correction.search_text is null;
"""
_COUNT_FILL_SQL = f"""
    update library.musicbrainz_correction_refresh_runs run
    set checked_albums = least(run.total_albums, run.checked_albums + counted.albums)
    from jsonb_to_recordset(%(counted)s::jsonb) as counted(library_id bigint, albums bigint)
    where run.library_id = counted.library_id and run.reason = '{FILL_REASON}' and run.completed_at is null;
"""
_COMPLETE_FILL_SQL = f"""
    update library.musicbrainz_correction_refresh_runs run
    set checked_albums = run.total_albums, completed_at = now()
    where run.reason = '{FILL_REASON}' and run.completed_at is null;
"""
# A finished split or conversion: its own values and its album's names; one whose album is gone is listed nowhere
# and takes an empty text.
_UNFILLED_FILE_CHANGES_SQL = f"""
    select change.id, change.current_value, change.proposed_value, local.title as album_title,
           artists.name as artist_name,
           coalesce({_NUMBERED_SONG_SQL.format(row="change")}, '') as song
    from library.replaced_file_changes change
    left join library.local_albums local
      on local.library_id = change.library_id and local.album_key = change.album_key
    left join library.local_artists artists on artists.id = local.artist_id
    where change.search_text is null
    order by change.id limit %(limit)s;
"""
_FILL_FILE_CHANGES_SQL = """
    update library.replaced_file_changes change
    set search_text = filled.search_text
    from jsonb_to_recordset(%(rows)s::jsonb) as filled(id bigint, search_text text)
    where change.id = filled.id and change.search_text is null;
"""


def _stored_text(row: dict) -> str:
    return search_text((row.get("artist_name"), row.get("album_title"), row.get("song"), row.get("current_value"),
                        row.get("proposed_value")))


def fill_search_texts(connection: object) -> bool:
    """One batch of the one-time fill, in the caller's transaction; whether another batch is left.

    The finished file changes go first, so a completed run means both tables are filled."""
    import json

    changes = [dict(row) for row in connection.execute(
        _UNFILLED_FILE_CHANGES_SQL, {"limit": FILL_FILE_CHANGES}).fetchall()]
    if changes:
        connection.execute(_FILL_FILE_CHANGES_SQL, {"rows": json.dumps(
            [{"id": row["id"], "search_text": _stored_text(row)} for row in changes])})
        return True
    connection.execute(_OPEN_FILL_SQL)
    rows = [dict(row) for row in connection.execute(_UNFILLED_ROWS_SQL, {"albums": FILL_ALBUMS}).fetchall()]
    if rows:
        connection.execute(_FILL_ROWS_SQL, {"rows": json.dumps(
            [{"id": row["id"], "search_text": _stored_text(row)} for row in rows])})
        albums: dict[int, set[str]] = {}
        for row in rows:
            albums.setdefault(int(row["library_id"]), set()).add(str(row["album_key"]))
        connection.execute(_COUNT_FILL_SQL, {"counted": json.dumps(
            [{"library_id": library, "albums": len(keys)} for library, keys in sorted(albums.items())])})
        if sum(map(len, albums.values())) >= FILL_ALBUMS:
            return True
    connection.execute(_COMPLETE_FILL_SQL)
    return False
