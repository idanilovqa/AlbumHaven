"""An account's playlists and Album Tops, in Postgres (migration 0790).

A playlist's entry is a song; an Album Top's entry is one song of an album, and the album is the one that song is on
now. Every write notes itself on the live change feed in the same transaction. The caller commits.

An Album Top also has an order (migration 0793). `position` is the order albums were added in; `place` is where an
entry stands in the order shown, stored so that opening a top reads one page by key and sorts nothing.
"""
from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

PLAYLIST, ALBUM_TOP = "playlist", "album_top"
KINDS = (PLAYLIST, ALBUM_TOP)
MAX_TITLE = 100
ORIGINAL, YEAR, ARTIST, CUSTOM = "original", "year", "artist", "custom"
# The orders an owner can pick; CUSTOM comes only from moving albums by hand.
ALBUM_ORDERS = (ORIGINAL, YEAR, ARTIST)
# These follow the albums' tags; the others change only by the owner's hand.
_SORTED_ORDERS = (YEAR, ARTIST)
PAGE_SIZE = 200
# A read file waits this long for its owner's answer.
_IMPORT_KEPT = "1 day"
_FOUND_LIMIT = 40

# A song that can play: its first working file.
_WORKING_FILE = """
  join lateral (
    select files.private_path from library.local_track_files files
    where files.track_id = tracks.id and files.scan_cache_stale is false
    order by files.id limit 1
  ) file on true"""


# The albums of the given songs, by name: a scan may give an album a new row, never its owner's choice about it.
_NAMES_OF_ALBUMS = """select distinct lower(coalesce(artists.name, '')) as artist, lower(albums.title) as album
  from library.local_albums albums left join library.local_artists artists on artists.id = albums.artist_id
  where albums.id in (select album_id from library.local_tracks where id = any(%(songs)s))"""

_YEAR_SORT = "albums.release_year nulls last, nullif(albums.metadata ->> 'release_date', '') nulls last"
# The gallery's artist order: letter case and leading punctuation do not count.
_ARTIST_SORT = ("regexp_replace(lower(coalesce(nullif(artists.sort_name, ''), artists.name, '')), "
                "'^[[:punct:][:space:]]+', '')")
_PLACE_SORTS = {ORIGINAL: "items.position", YEAR: f"{_YEAR_SORT}, {_ARTIST_SORT}, lower(albums.title), items.position",
                ARTIST: f"{_ARTIST_SORT}, {_YEAR_SORT}, lower(albums.title), items.position"}
# What the page sorts a top being edited by, before it is saved.
_SORT_KEYS = f"{_ARTIST_SORT} as artist_sort, coalesce(albums.metadata ->> 'release_date', '') as released"


class SavedListError(ValueError):
    """The request cannot be done; the message is for the page."""


def clean_title(value: object) -> str:
    return " ".join(str(value or "").split())[:MAX_TITLE].strip()


def _title(value: object) -> str:
    title = clean_title(value)
    if not title:
        raise SavedListError("Enter a name.")
    return title


def read_lists(connection: Any, account_id: int, library_id: int, kind: str) -> list[dict[str, object]]:
    """The account's lists by name. `changed` is new whenever a list's entries are, and not when it is renamed."""
    return [dict(row) for row in connection.execute(
        """select ref::text, title, entry_count as count, updated_at::text as changed from app.saved_lists
           where account_id = %s and library_id = %s and kind = %s order by lower(title), id""",
        (account_id, library_id, kind))]


def find_list(connection: Any, account_id: int, library_id: int, kind: str, ref: object, *,
              lock: bool = False) -> dict[str, Any] | None:
    """The account's own list, or None: another account's list does not exist for this one."""
    try:
        key = uuid.UUID(str(ref))
    except ValueError:
        return None
    return connection.execute(
        f"""select id, ref::text, title, entry_count as count,
                   playing_seconds::float8 as playing_seconds, account_id, library_id, kind,
                   album_order, show_positions, load_new_albums from app.saved_lists
            where ref = %s and account_id = %s and library_id = %s and kind = %s {"for update" if lock else ""}""",
        (key, account_id, library_id, kind)).fetchone()


def create_list(connection: Any, account_id: int, library_id: int, kind: str, title: object,
                settings: Mapping[str, object] | None = None) -> dict[str, Any]:
    row = connection.execute(
        """insert into app.saved_lists (account_id, library_id, kind, title) values (%s, %s, %s, %s)
           returning id, ref::text, title, entry_count as count, account_id, library_id, kind, album_order""",
        (account_id, library_id, kind, _title(title))).fetchone()
    if settings and kind == ALBUM_TOP:
        return change_top(connection, row, settings)
    _note(connection, row, "updated")
    return row


def change_top(connection: Any, saved: Mapping[str, Any], settings: Mapping[str, object]) -> dict[str, Any]:
    """Changes what is given of an Album Top's settings: `order` (one of ALBUM_ORDERS), `album_ids` (the owner's own
    arrangement; albums it leaves out follow in the order they had), `show_positions` and `load_new_albums`.
    The caller holds the list's row lock."""
    order, album_ids = settings.get("order"), settings.get("album_ids")
    if order is not None and order not in ALBUM_ORDERS:
        raise SavedListError("Choose Original order, Year or Artist.")
    if album_ids is not None:
        order = CUSTOM
    # Loading starts at the moment it is turned on: albums the library already had are the owner's to add.
    connection.execute(
        """update app.saved_lists set updated_at = now(), album_order = coalesce(%(order)s, album_order),
             show_positions = coalesce(%(numbers)s, show_positions),
             loads_since = case when %(loads)s and not load_new_albums then clock_timestamp() else loads_since end,
             load_new_albums = coalesce(%(loads)s, load_new_albums)
           where id = %(list)s""",
        {"list": saved["id"], "order": order, "numbers": _switch(settings.get("show_positions")),
         "loads": _switch(settings.get("load_new_albums"))})
    if album_ids is not None:
        connection.execute(
            """update app.saved_list_items items set place = placed.number
               from (select listed.id, row_number() over (order by sent.number nulls last, listed.place) as number
                     from app.saved_list_items listed left join library.local_tracks tracks on tracks.id = listed.track_id
                     left join unnest(%s::bigint[]) with ordinality as sent(album_id, number)
                       on sent.album_id = tracks.album_id
                     where listed.list_id = %s) placed
               where items.id = placed.id and items.place is distinct from placed.number""",
            (list(dict.fromkeys(album_ids)), saved["id"]))
    elif order is not None:
        place_albums(connection, saved["id"], order)
    _note(connection, saved, "updated")
    return {**saved, "album_order": order or saved["album_order"]}


def _switch(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def place_albums(connection: Any, list_id: int, order: str) -> bool:
    """Puts a top's entries in one of ALBUM_ORDERS; whether any moved. An entry whose song is gone goes last."""
    return connection.execute(
        f"""update app.saved_list_items moved set place = placed.number
            from (select items.id, row_number() over (order by {_PLACE_SORTS[order]}) as number
                  from app.saved_list_items items left join library.local_tracks tracks on tracks.id = items.track_id
                  left join library.local_albums albums on albums.id = tracks.album_id
                  left join library.local_artists artists on artists.id = albums.artist_id
                  where items.list_id = %s) placed
            where moved.id = placed.id and moved.place is distinct from placed.number""", (list_id,)).rowcount > 0


def rename_list(connection: Any, saved: Mapping[str, Any], title: object) -> None:
    connection.execute("update app.saved_lists set title = %s where id = %s", (_title(title), saved["id"]))
    _note(connection, saved, "updated")


def delete_list(connection: Any, saved: Mapping[str, Any]) -> None:
    connection.execute("delete from app.saved_lists where id = %s", (saved["id"],))
    _note(connection, saved, "removed")


def add_songs(connection: Any, saved: Mapping[str, Any], track_ids: Sequence[int]) -> int:
    """Adds songs at the end in the order given, each once; an Album Top takes the albums they are on. Says how many
    entries were added. The caller holds the list's row lock, so what the list already holds is read once ("not in"):
    a check per song scanned the list again for each one while it grew."""
    if saved["kind"] == ALBUM_TOP:
        added = """insert into app.saved_list_items as items (list_id, position, place, track_id, artist, album)
               select %(list)s, last.position + row_number() over (order by listed.first),
                      last.place + row_number() over (order by listed.first), listed.track_id,
                      coalesce(artists.name, ''), albums.title
               from (select distinct on (tracks.album_id) tracks.album_id, tracks.id as track_id, sent.number as first
                     from unnest(%(songs)s::bigint[]) with ordinality as sent(track_id, number)
                     join library.local_tracks tracks on tracks.id = sent.track_id
                     where tracks.library_id = %(library)s and tracks.album_id is not null
                     order by tracks.album_id, sent.number) listed
               join library.local_albums albums on albums.id = listed.album_id
               left join library.local_artists artists on artists.id = albums.artist_id
               cross join (select
                 (select coalesce(max(position), 0) from app.saved_list_items where list_id = %(list)s) as position,
                 (select coalesce(max(place), 0) from app.saved_list_items
                  where list_id = %(list)s and place is not null) as place) last
               where listed.album_id not in (
                 select held.album_id from app.saved_list_items items
                 join library.local_tracks held on held.id = items.track_id
                 where items.list_id = %(list)s and held.album_id is not null)"""
    else:
        added = """insert into app.saved_list_items as items (list_id, position, track_id, artist, album, title)
               select %(list)s, last.position + sent.number, tracks.id,
                      coalesce(tracks.metadata ->> 'artist', artists.name, ''), coalesce(albums.title, ''), tracks.title
               from unnest(%(songs)s::bigint[]) with ordinality as sent(track_id, number)
               join library.local_tracks tracks on tracks.id = sent.track_id and tracks.library_id = %(library)s
               left join library.local_albums albums on albums.id = tracks.album_id
               left join library.local_artists artists on artists.id = tracks.artist_id
               cross join (select coalesce(max(position), 0) as position
                           from app.saved_list_items where list_id = %(list)s) last
               where tracks.id not in (select held.track_id from app.saved_list_items held
                                       where held.list_id = %(list)s and held.track_id = any(%(songs)s))"""
    # Each song once here, not in the query: the planner then knows how many songs a whole library's list has.
    track_ids = list(dict.fromkeys(track_ids))
    changed = _change_items(connection, saved, added, "+", track_ids)
    if changed and saved["kind"] == ALBUM_TOP:
        # An album put back is no longer one its owner left out.
        connection.execute(
            f"""delete from app.saved_list_left_out left_out using ({_NAMES_OF_ALBUMS}) named
                where left_out.list_id = %(list)s and left_out.artist = named.artist and left_out.album = named.album""",
            {"list": saved["id"], "songs": track_ids})
        if saved["album_order"] in _SORTED_ORDERS:
            place_albums(connection, saved["id"], saved["album_order"])
    return changed


def remove_songs(connection: Any, saved: Mapping[str, Any], track_ids: Sequence[int]) -> int:
    """Removes songs, or from an Album Top the albums they are on."""
    removed = "delete from app.saved_list_items items where list_id = %(list)s and track_id = any(%(songs)s)"
    if saved["kind"] == ALBUM_TOP:
        removed = """delete from app.saved_list_items items using library.local_tracks tracks
            where items.list_id = %(list)s and tracks.id = items.track_id and tracks.album_id in (
              select album_id from library.local_tracks where id = any(%(songs)s))"""
        connection.execute(
            f"""insert into app.saved_list_left_out (list_id, artist, album)
                select %(list)s, artist, album from ({_NAMES_OF_ALBUMS}) named on conflict do nothing""",
            {"list": saved["id"], "songs": list(track_ids)})
    return _change_items(connection, saved, removed, "-", track_ids)


def songs_of_files(connection: Any, library_id: int, paths: Sequence[str]) -> dict[str, int]:
    """The library's songs by their files' paths."""
    if not paths:
        return {}
    return {row["private_path"]: row["track_id"] for row in connection.execute(
        """select files.private_path, files.track_id from library.local_track_files files
           join library.local_tracks tracks on tracks.id = files.track_id
           where files.private_path = any(%s::text[]) and tracks.library_id = %s""",
        (list(paths), library_id))}


def songs_of_albums(connection: Any, library_id: int, album_ids: Sequence[int]) -> list[int]:
    """The albums' songs in the order given, each album in its own order."""
    return [row["id"] for row in connection.execute(
        """select tracks.id from unnest(%s::bigint[]) with ordinality as sent(album_id, number)
           join library.local_tracks tracks on tracks.album_id = sent.album_id and tracks.library_id = %s
           order by sent.number, tracks.disc_number nulls first, tracks.track_number nulls last, tracks.id""",
        (list(album_ids), library_id))]


def read_songs(connection: Any, saved: Mapping[str, Any], *, after: int = 0,
               limit: int = PAGE_SIZE) -> tuple[list[dict[str, object]], int | None]:
    """One page of a playlist's songs in its order, and where the next page starts (None at the end)."""
    rows = connection.execute(
        """select id, position, track_id from app.saved_list_items
           where list_id = %s and position > %s order by position limit %s""",
        (saved["id"], after, limit + 1)).fetchall()
    more, rows = len(rows) > limit, rows[:limit]
    # The page's rows are read by key: the planner would rather read a smaller table, like the artists, whole.
    connection.execute("set local enable_seqscan = off")
    songs = {row["track_id"]: dict(row) for row in connection.execute(
        f"""select tracks.id as track_id, file.private_path as path, tracks.title, tracks.track_number,
                   tracks.disc_number, tracks.duration_seconds::float8 as duration_seconds,
                   coalesce(tracks.metadata ->> 'artist', artists.name, '') as artist,
                   coalesce(owners.name, '') as album_artist, coalesce(albums.title, '') as album,
                   albums.release_year as year, albums.cover_path
            from unnest(%s::bigint[]) as listed(track_id)
            join library.local_tracks tracks on tracks.id = listed.track_id {_WORKING_FILE}
            left join library.local_albums albums on albums.id = tracks.album_id
            left join library.local_artists artists on artists.id = tracks.artist_id
            left join library.local_artists owners on owners.id = albums.artist_id""",
        ([row["track_id"] for row in rows if row["track_id"]],))}
    page = [songs[row["track_id"]] for row in rows if row["track_id"] in songs]
    return page, rows[-1]["position"] if more else None


def read_albums(connection: Any, saved: Mapping[str, Any]) -> list[dict[str, object]]:
    """Every album of a top in the order shown, by name: what arranging it by hand needs, without the gallery's cards."""
    return [dict(row) for row in connection.execute(
        f"""select albums.id, albums.title, coalesce(artists.name, '') as artist, albums.release_year as year,
                  albums.cover_path, items.position, {_SORT_KEYS}
           from app.saved_list_items items join library.local_tracks tracks on tracks.id = items.track_id
           join library.local_albums albums on albums.id = tracks.album_id
           left join library.local_artists artists on artists.id = albums.artist_id
           where items.list_id = %s order by items.place""", (saved["id"],))]


def lost_items(connection: Any, list_id: int) -> list[dict[str, Any]]:
    return connection.execute(
        "select id, artist, album, title from app.saved_list_items where list_id = %s and track_id is null",
        (list_id,)).fetchall()


def link_items(connection: Any, list_id: int, songs: Mapping[int, int]) -> None:
    """Gives entries their songs back; one whose song the list already holds stays as it is."""
    connection.execute(
        """update app.saved_list_items items set track_id = sent.track_id
           from (select distinct on (track_id) id, track_id
                 from unnest(%s::bigint[], %s::bigint[]) as found(id, track_id) order by track_id, id) sent
           where items.id = sent.id and items.list_id = %s
             and not exists (select 1 from app.saved_list_items held
                             where held.list_id = %s and held.track_id = sent.track_id)""",
        (list(songs), list(songs.values()), list_id, list_id))


def keep_import(connection: Any, account_id: int, library_id: int, title: str, counts: Mapping[str, object],
                track_ids: Sequence[int]) -> str:
    """Keeps a read file's songs until its owner answers; drops the account's unanswered older ones."""
    from psycopg.types.json import Jsonb

    connection.execute(
        "delete from app.playlist_imports where account_id = %s and created_at < now() - %s::interval",
        (account_id, _IMPORT_KEPT))
    return connection.execute(
        """insert into app.playlist_imports (account_id, library_id, title, counts, track_ids)
           values (%s, %s, %s, %s, %s) returning ref::text""",
        (account_id, library_id, title, Jsonb(dict(counts)), list(track_ids))).fetchone()["ref"]


def finish_import(connection: Any, account_id: int, library_id: int, ref: object, kind: str, title: object,
                  settings: Mapping[str, object] | None = None) -> dict[str, Any]:
    """Makes the list of a read file. The file is answered once: a repeated request finds nothing."""
    try:
        key = uuid.UUID(str(ref))
    except ValueError:
        key = None
    waiting = connection.execute(
        """select id, title, track_ids from app.playlist_imports
           where ref = %s and account_id = %s and library_id = %s for update""",
        (key, account_id, library_id)).fetchone()
    if waiting is None:
        raise SavedListError("This import is no longer waiting. Choose the file again.")
    saved = create_list(connection, account_id, library_id, kind, title or waiting["title"], settings)
    added = add_songs(connection, saved, waiting["track_ids"])
    if not added:
        raise SavedListError("None of these songs is on an album.")
    connection.execute("delete from app.playlist_imports where id = %s", (waiting["id"],))
    return {**saved, "count": added}


def search_library(connection: Any, library_id: int, query: object, kind: str) -> list[dict[str, object]]:
    """Library albums, or songs, whose title or artist holds the words, for adding to a list. An album is also found
    by the songs on it and their artists; it then comes after the others, with the first such song."""
    words = " ".join(str(query or "").lower().split())
    if len(words) < 2:
        return []
    pattern = "%" + words.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    parameters = {"pattern": pattern, "library": library_id, "limit": _FOUND_LIMIT, "words": words}
    # Each index names its rows first; the names are joined to those rows only.
    if kind == ALBUM_TOP:
        rows = connection.execute(
            f"""with found as (
                 (select id, null::bigint as track_id from library.local_albums
                  where lower(btrim(coalesce(title, ''))) like %(pattern)s and library_id = %(library)s limit 400)
                 union
                 (select albums.id, null from library.local_artists artists
                  join library.local_albums albums on albums.artist_id = artists.id
                  where lower(btrim(coalesce(artists.name, ''))) like %(pattern)s
                    and artists.library_id = %(library)s limit 400)
                 union
                 (select album_id, id from library.local_tracks
                  where lower(btrim(coalesce(title, ''))) like %(pattern)s and library_id = %(library)s
                    and album_id is not null
                  order by lower(btrim(coalesce(title, ''))) <> %(words)s limit 400)
                 union
                 (select tracks.album_id, tracks.id from library.local_artists artists
                  join library.local_tracks tracks on tracks.artist_id = artists.id
                  where lower(btrim(coalesce(artists.name, ''))) like %(pattern)s
                    and artists.library_id = %(library)s and tracks.album_id is not null limit 400)),
               albums_found as (
                 select id, case when bool_or(track_id is null) then null else min(track_id) end as track_id
                 from found group by id)
               select albums.id, albums.title, coalesce(artists.name, '') as artist, albums.release_year as year,
                      albums.cover_path, songs.title as song, {_SORT_KEYS}
               from albums_found found join library.local_albums albums on albums.id = found.id
               left join library.local_artists artists on artists.id = albums.artist_id
               left join library.local_tracks songs on songs.id = found.track_id
               where exists (select 1 from library.local_tracks tracks where tracks.album_id = albums.id)
               order by songs.id is not null, lower(coalesce(songs.title, '')) <> %(words)s,
                        lower(albums.title) <> %(words)s, lower(coalesce(artists.name, '')) <> %(words)s,
                        lower(coalesce(artists.name, '')), albums.release_year nulls last, albums.id
               limit %(limit)s""", parameters)
    else:
        rows = connection.execute(
            """with found as (
                 (select id from library.local_tracks
                  where lower(btrim(coalesce(title, ''))) like %(pattern)s and library_id = %(library)s limit 400)
                 union
                 (select tracks.id from library.local_artists artists
                  join library.local_tracks tracks on tracks.artist_id = artists.id
                  where lower(btrim(coalesce(artists.name, ''))) like %(pattern)s
                    and artists.library_id = %(library)s limit 400))
               select tracks.id, tracks.title, coalesce(tracks.metadata ->> 'artist', artists.name, '') as artist,
                      coalesce(albums.title, '') as album, albums.cover_path
               from found join library.local_tracks tracks on tracks.id = found.id
               left join library.local_artists artists on artists.id = tracks.artist_id
               left join library.local_albums albums on albums.id = tracks.album_id
               where exists (select 1 from library.local_track_files files
                             where files.track_id = tracks.id and files.scan_cache_stale is false)
               order by lower(tracks.title) <> %(words)s, lower(tracks.title), 3, tracks.id
               limit %(limit)s""", parameters)
    return [dict(row) for row in rows]


def note_reordered(connection: Any, saved: Mapping[str, Any]) -> None:
    connection.execute("update app.saved_lists set updated_at = now() where id = %s", (saved["id"],))
    _note(connection, saved, "updated")


def _change_items(connection: Any, saved: Mapping[str, Any], change: str, sign: str, track_ids: Sequence[int]) -> int:
    """Adds or removes entries, and with them the list's own count and length: neither is ever counted anew. An
    Album Top is as long as its whole albums."""
    seconds = "tracks.duration_seconds" if saved["kind"] == PLAYLIST else """(select sum(songs.duration_seconds)
                             from library.local_tracks songs where songs.album_id = tracks.album_id)"""
    changed = connection.execute(
        f"""with changed as ({change} returning items.track_id),
                 total as (select count(*) as entries, coalesce(sum({seconds}), 0) as seconds
                           from changed join library.local_tracks tracks on tracks.id = changed.track_id)
            update app.saved_lists lists set updated_at = now(), entry_count = entry_count {sign} total.entries,
              playing_seconds = greatest(playing_seconds {sign} total.seconds, 0)
            from total where lists.id = %(list)s returning total.entries""",
        {"list": saved["id"], "library": saved["library_id"], "songs": list(track_ids)}).fetchone()["entries"]
    _note(connection, saved, "updated")
    return changed


def _note(connection: Any, saved: Mapping[str, Any], what: str) -> None:
    connection.execute("select library.note_change(%s, %s, %s, 'saved_lists', array[%s])", (
        saved["library_id"], saved["account_id"], f"{saved['kind']}.{what}", saved["ref"]))
