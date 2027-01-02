"""An account's playlists and Album Tops, in Postgres (migration 0752).

A playlist's entry is a song; an Album Top's entry is one song of an album, and the album is the one that song is on
now. Every write notes itself on the live change feed in the same transaction. The caller commits.

An Album Top also has an order (migration 0755). `position` is the order albums were added in; `place` is where an
entry stands in the order shown, stored so that opening a top reads one page by key and sorts nothing.
"""
from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from music_app.services import foobar_track_numbers, lastfm_track_numbers

PLAYLIST, ALBUM_TOP = "playlist", "album_top"
KINDS = (PLAYLIST, ALBUM_TOP)
MAX_TITLE = 100
ORIGINAL, YEAR, ARTIST, CUSTOM = "original", "year", "artist", "custom"
# CUSTOM can be picked once the albums were moved by hand (`arranged`): it is the order they were last moved into.
ALBUM_ORDERS = (ORIGINAL, YEAR, ARTIST, CUSTOM)
# These follow the albums' tags; the others change only by the owner's hand.
_SORTED_ORDERS = (YEAR, ARTIST)
PAGE_SIZE = 200
# What an Album Top's owner turns on and off; `group_artists` counts while it is sorted by artist.
SWITCHES = ("show_positions", "positions_on_cover", "shade_positions", "group_artists", "load_new_albums")
# The longest page read to reach a song further down.
REACH_LIMIT = 5000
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
# A song that a cue sheet cuts from a longer file has no file of its own: it plays by its own key.
_FILE_OR_CUE = f"""
  left {_WORKING_FILE.strip()}
  left join lateral (
    select tracks.track_key as ref from library.cue_track_segments segments
    join library.cue_programs programs on programs.id = segments.program_id
    where segments.track_id = tracks.id and programs.is_active and programs.is_valid
  ) cue on true"""

# Whether the album `albums` has a song that can play.
PLAYABLE_ALBUM = f"""exists (select 1 from library.local_tracks tracks {_FILE_OR_CUE}
  where tracks.album_id = albums.id and (file.private_path is not null or cue.ref is not null))"""

# The albums of the given songs, by name: a scan may give an album a new row, never its owner's choice about it.
_NAMES_OF_ALBUMS = """select distinct lower(coalesce(artists.name, '')) as artist, lower(albums.title) as album
  from library.local_albums albums left join library.local_artists artists on artists.id = albums.artist_id
  where albums.id in (select album_id from library.local_tracks where id = any(%(songs)s))"""

_YEAR_SORT = "albums.release_year nulls last, nullif(albums.metadata ->> 'release_date', '') nulls last"
# The gallery's artist order: letter case and leading punctuation do not count.
_ARTIST_SORT = ("regexp_replace(lower(coalesce(nullif(artists.sort_name, ''), artists.name, '')), "
                "'^[[:punct:][:space:]]+', '')")
_PLACE_SORTS = {ORIGINAL: "items.position", YEAR: f"{_YEAR_SORT}, {_ARTIST_SORT}, lower(albums.title), items.position",
                ARTIST: f"{_ARTIST_SORT}, {_YEAR_SORT}, lower(albums.title), items.position",
                CUSTOM: "items.own_place nulls last, items.position"}
# What the page sorts a top being edited by, before it is saved.
SORT_KEYS = f"{_ARTIST_SORT} as artist_sort, coalesce(albums.metadata ->> 'release_date', '') as released"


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
    """The account's lists by name. `changed` is new whenever a list's entries are, and not when it is renamed. An Album
    Top has its `covers`, chosen here for the tops whose entries, order or plays changed since."""
    if kind == PLAYLIST:
        return [dict(row) for row in connection.execute(
            """select ref::text, title, entry_count as count, updated_at::text as changed from app.saved_lists
               where account_id = %s and library_id = %s and kind = %s order by lower(title), id""",
            (account_id, library_id, kind))]
    for row in connection.execute(
            """select id from app.saved_lists where account_id = %s and library_id = %s and kind = %s
               and (cover_track_ids is null or exists (
                 select 1 from unnest(cover_track_ids) as chosen(track_id)
                 where not exists (select 1 from library.local_tracks tracks where tracks.id = chosen.track_id)))
               order by id""", (account_id, library_id, kind)).fetchall():
        _choose_covers(connection, row["id"])
    return [dict(row) for row in connection.execute(
        """select ref::text, title, entry_count as count, updated_at::text as changed, covers.covers
           from app.saved_lists lists cross join lateral (
             select coalesce(jsonb_agg(jsonb_build_object('cover_path', albums.cover_path) order by chosen.number), '[]')
                      as covers
             from unnest(lists.cover_track_ids) with ordinality chosen(track_id, number)
             join library.local_tracks tracks on tracks.id = chosen.track_id
             join library.local_albums albums on albums.id = tracks.album_id) covers
           where account_id = %s and library_id = %s and kind = %s order by lower(title), id""",
        (account_id, library_id, kind))]


def _choose_covers(connection: Any, list_id: int) -> None:
    """Takes the four albums of a top its owner has played most, as its songs' rows count plays, then the first ones
    in its order; those without a cover come last. Only albums that are new or were played since are counted, so an
    album whose songs were split or merged keeps its number until then."""
    # Whoever changes a top locks it before its entries. One that is being changed is left for the next listing: a
    # read never waits for an import.
    if connection.execute(
            "select 1 from app.saved_lists where id = %s for update skip locked", (list_id,)).fetchone() is None:
        return
    connection.execute(
        """update app.saved_list_items items set plays = coalesce(counted.plays, 0)
           from (
             select items.id, played.plays
             from app.saved_lists list join app.saved_list_items items on items.list_id = list.id
             join library.local_tracks entry on entry.id = items.track_id
             left join integration.lastfm_import_state lastfm on lastfm.account_id = list.account_id
             left join integration.foobar_sources foobar_source on foobar_source.account_id = list.account_id
             cross join lateral (
               select sum(coalesce(scrobbled.plays + scrobbled.estimated, 0) + coalesce(foobar.only_foobar, 0)
                          + heard.plays) as plays
               from library.local_tracks songs
               left join integration.lastfm_track_plays scrobbled on lastfm.plays_counted_at is not null
                 and scrobbled.account_id = list.account_id and scrobbled.track_id = songs.id
               left join integration.foobar_track_plays foobar on foobar_source.imported_at is not null
                 and foobar.account_id = list.account_id and foobar.track_id = songs.id
               cross join lateral (
                 select count(*) as plays from integration.listen_history listens
                 where listens.track_id = songs.id and listens.account_id = list.account_id
                   and listens.scrobble_status = 'scrobbled'
                   and (lastfm.plays_counted_at is null or listens.played_at > lastfm.plays_counted_at)) heard
               where songs.album_id = entry.album_id) played
             where list.id = %s and items.plays is null) counted
           where items.id = counted.id""", (list_id,))
    connection.execute(
        """update app.saved_lists lists set cover_track_ids = chosen.track_ids
           from (select coalesce(array_agg(track_id order by number), '{}') as track_ids from (
             select items.track_id,
                    row_number() over (order by albums.cover_path is null, items.plays desc, items.place) as number
             from app.saved_list_items items join library.local_tracks entry on entry.id = items.track_id
             join library.local_albums albums on albums.id = entry.album_id
             where items.list_id = %(list)s) ranked where number <= 4) chosen
           where lists.id = %(list)s""", {"list": list_id})


# Follows a `with ... played as (...)` that names songs (track_id, account_id): the tops holding their albums count
# those albums' plays anew, and choose their covers again. The tops are locked first and in order, as everywhere.
FORGET_COVERS_OF_PLAYED = """, holding as materialized (
    select items.id, items.list_id
    from played join library.local_tracks songs on songs.id = played.track_id
    join library.local_tracks entries on entries.album_id = songs.album_id
    join app.saved_lists lists on lists.account_id = played.account_id and lists.kind = 'album_top'
    join app.saved_list_items items on items.list_id = lists.id and items.track_id = entries.id
  ), held as materialized (
    select id from app.saved_lists where id in (select list_id from holding) order by id for update
  ), forgotten as (
    update app.saved_lists set cover_track_ids = null where id in (select id from held) returning id)
  update app.saved_list_items items set plays = null
  from holding join forgotten on forgotten.id = holding.list_id where items.id = holding.id"""


def forget_covers(connection: Any, account_id: int, track_ids: Sequence[int] | None) -> None:
    """The plays of these songs changed (None: any may have): the tops holding their albums choose their covers anew
    when they are next listed."""
    if track_ids is None:
        connection.execute(
            """with held as materialized (select id from app.saved_lists where account_id = %s and kind = 'album_top'
                                          order by id for update),
                    tops as (update app.saved_lists set cover_track_ids = null
                             where id in (select id from held) returning id)
               update app.saved_list_items set plays = null where list_id in (select id from tops)""", (account_id,))
    else:
        connection.execute(
            f"""with played as (select unnest(%s::bigint[]) as track_id, %s::bigint as account_id)
                {FORGET_COVERS_OF_PLAYED}""", (list(track_ids), account_id))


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
                   album_order, arranged, {", ".join(SWITCHES)} from app.saved_lists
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
    arrangement; albums it leaves out follow in the order they had), and SWITCHES.
    The caller holds the list's row lock."""
    order, album_ids = settings.get("order"), settings.get("album_ids")
    if album_ids is not None:
        order = CUSTOM
    elif order is not None and (order not in ALBUM_ORDERS or order == CUSTOM and not saved.get("arranged")):
        raise SavedListError("Choose Original order, Year or Artist.")
    # Loading starts at the moment it is turned on: albums the library already had are the owner's to add.
    connection.execute(
        f"""update app.saved_lists set updated_at = now(), album_order = coalesce(%(order)s, album_order),
             arranged = arranged or %(by_hand)s,
             cover_track_ids = case when %(order)s::text is null then cover_track_ids end,
             loads_since = case when %(load_new_albums)s and not load_new_albums then clock_timestamp()
                                else loads_since end,
             {", ".join(f"{name} = coalesce(%({name})s, {name})" for name in SWITCHES)}
           where id = %(list)s""",
        {"list": saved["id"], "order": order, "by_hand": album_ids is not None,
         **{name: _switch(settings.get(name)) for name in SWITCHES}})
    if album_ids is not None:
        connection.execute(
            """update app.saved_list_items items set place = placed.number, own_place = placed.number
               from (select listed.id, row_number() over (order by sent.number nulls last, listed.place) as number
                     from app.saved_list_items listed left join library.local_tracks tracks on tracks.id = listed.track_id
                     left join unnest(%s::bigint[]) with ordinality as sent(album_id, number)
                       on sent.album_id = tracks.album_id
                     where listed.list_id = %s) placed
               where items.id = placed.id
                 and (items.place, items.own_place) is distinct from (placed.number, placed.number)""",
            (list(dict.fromkeys(album_ids)), saved["id"]))
    elif order is not None:
        place_albums(connection, saved["id"], order)
    _note(connection, saved, "updated")
    return {**saved, "album_order": order or saved["album_order"], "arranged": album_ids is not None or saved.get("arranged", False)}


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
               -- As a value of its own it is read once; as a joined row it could be read again for every song.
               cross join (select (select coalesce(max(position), 0)
                                   from app.saved_list_items where list_id = %(list)s) as position) last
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


def move_song(connection: Any, saved: Mapping[str, Any], track_id: int, after_id: int | None) -> None:
    """Puts one song of a playlist right after another, or first. Only the songs it passes change their position, and
    they keep to the positions they had between them, so a page being read goes on where it was. The caller holds the
    list's row lock."""
    ends = {row["track_id"]: row["position"] for row in connection.execute(
        "select track_id, position from app.saved_list_items where list_id = %s and track_id = any(%s::bigint[])",
        (saved["id"], [track_id, after_id or track_id]))}
    if track_id not in ends or (after_id and after_id not in ends):
        raise SavedListError("This song is no longer in the playlist.")
    own, goal = ends[track_id], ends[after_id] if after_id else 0
    # A position is taken only once: the new ones are written below zero first.
    moved = connection.execute(
        """update app.saved_list_items items set position = -slots.position
           from (select id, row_number() over (order by case when track_id = %(song)s then %(end)s else 0 end, position)
                        as number
                 from app.saved_list_items
                 where list_id = %(list)s and position > %(above)s and position <= %(last)s) placed
           join (select position, row_number() over (order by position) as number from app.saved_list_items
                 where list_id = %(list)s and position > %(above)s and position <= %(last)s) slots using (number)
           where items.id = placed.id""",
        {"list": saved["id"], "song": track_id, "end": 1 if own < goal else -1,
         "above": min(own - 1, goal), "last": max(own, goal)}).rowcount
    connection.execute("update app.saved_list_items set position = -position where list_id = %s and position < 0",
                       (saved["id"],))
    # Alone between the two, the song stands there already.
    if moved > 1:
        note_reordered(connection, saved)


def songs_of_files(connection: Any, library_id: int, refs: Sequence[str]) -> dict[str, int]:
    """The library's songs by their files' paths, or by the key of a song that a cue sheet cuts from a longer file."""
    if not refs:
        return {}
    return {row["ref"]: row["track_id"] for row in connection.execute(
        """select files.private_path as ref, files.track_id from library.local_track_files files
           join library.local_tracks tracks on tracks.id = files.track_id
           where files.private_path = any(%(refs)s::text[]) and tracks.library_id = %(library)s
           union all
           select tracks.track_key, tracks.id from library.local_tracks tracks
           join library.cue_track_segments segments on segments.track_id = tracks.id
           where tracks.track_key = any(%(refs)s::text[]) and tracks.library_id = %(library)s""",
        {"refs": list(refs), "library": library_id})}


def songs_of_albums(connection: Any, library_id: int, album_ids: Sequence[int]) -> list[int]:
    """The albums' songs in the order given, each album in its own order."""
    return [row["id"] for row in connection.execute(
        """select tracks.id from unnest(%s::bigint[]) with ordinality as sent(album_id, number)
           join library.local_tracks tracks on tracks.album_id = sent.album_id and tracks.library_id = %s
           order by sent.number, tracks.disc_number nulls first, tracks.track_number nulls last, tracks.id""",
        (list(album_ids), library_id))]


def read_songs(connection: Any, saved: Mapping[str, Any], *, after: int = 0,
               limit: int = PAGE_SIZE, through: int | None = None) -> tuple[list[dict[str, object]], int | None]:
    """One page of a playlist's songs in its order, and where the next page starts (None at the end). The page goes
    on to the song `through`, in whole pages of `limit` and never past REACH_LIMIT. Each song carries its owner's
    imported Last.fm and foobar2000 numbers."""
    if through:
        reach = connection.execute(
            """select count(*) as reach from (
                 select 1 from app.saved_list_items items
                 where items.list_id = %(list)s and items.position > %(after)s and items.position <=
                   (select position from app.saved_list_items where list_id = %(list)s and track_id = %(song)s)
                 limit %(most)s) reached""",
            {"list": saved["id"], "after": after, "song": through, "most": REACH_LIMIT}).fetchone()["reach"]
        limit = max(limit, min(REACH_LIMIT, -(-reach // limit) * limit))
    rows = connection.execute(
        """select id, position, track_id from app.saved_list_items
           where list_id = %s and position > %s order by position limit %s""",
        (saved["id"], after, limit + 1)).fetchall()
    more, rows = len(rows) > limit, rows[:limit]
    # The page's rows are read by key: the planner would rather read a smaller table, like the artists, whole.
    connection.execute("set local enable_seqscan = off")
    songs = {row["track_id"]: dict(row) for row in connection.execute(
        f"""select tracks.id as track_id, case when cue.ref is null then file.private_path end as path,
                   cue.ref as cue_segment_ref, tracks.title, tracks.track_number,
                   tracks.disc_number, tracks.duration_seconds::float8 as duration_seconds,
                   coalesce(tracks.metadata ->> 'artist', artists.name, '') as artist,
                   coalesce(owners.name, '') as album_artist, coalesce(albums.title, '') as album,
                   albums.release_year as year, albums.cover_path,
                   {lastfm_track_numbers.track_numbers_sql("tracks.id", "%s::bigint")} as reader_lastfm,
                   {foobar_track_numbers.track_numbers_sql(
                       "tracks.id", "%s::bigint", "coalesce(cue.ref, file.private_path)")} as reader_foobar
            from unnest(%s::bigint[]) as listed(track_id)
            join library.local_tracks tracks on tracks.id = listed.track_id {_FILE_OR_CUE}
            left join library.local_albums albums on albums.id = tracks.album_id
            left join library.local_artists artists on artists.id = tracks.artist_id
            left join library.local_artists owners on owners.id = albums.artist_id
            where file.private_path is not null or cue.ref is not null""",
        (saved["account_id"], saved["account_id"], [row["track_id"] for row in rows if row["track_id"]]))}
    page = [songs[row["track_id"]] for row in rows if row["track_id"] in songs]
    return page, rows[-1]["position"] if more else None


def read_albums(connection: Any, saved: Mapping[str, Any]) -> list[dict[str, object]]:
    """Every album of a top in the order shown, by name: what arranging it by hand needs, without the gallery's cards."""
    return [dict(row) for row in connection.execute(
        f"""select albums.id, albums.title, coalesce(artists.name, '') as artist, albums.release_year as year,
                  albums.cover_path, items.position, items.own_place, {SORT_KEYS}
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


def kept_import(connection: Any, account_id: int, library_id: int, ref: object, *, lock: bool = False) -> dict[str, Any]:
    """A read file that waits for its owner's answer."""
    try:
        key = uuid.UUID(str(ref))
    except ValueError:
        key = None
    waiting = connection.execute(
        f"""select id, title, track_ids from app.playlist_imports
           where ref = %s and account_id = %s and library_id = %s {"for update" if lock else ""}""",
        (key, account_id, library_id)).fetchone()
    if waiting is None:
        raise SavedListError("This import is no longer waiting. Choose the file again.")
    return waiting


def finish_import(connection: Any, account_id: int, library_id: int, ref: object, kind: str, title: object,
                  settings: Mapping[str, object] | None = None, *, added: Sequence[int] = (),
                  dropped: Sequence[int] = ()) -> dict[str, Any]:
    """Makes the list of a read file, with the songs its owner added and without those dropped (of an Album Top: with
    or without their albums). The file is answered once: a repeated request finds nothing."""
    waiting = kept_import(connection, account_id, library_id, ref, lock=True)
    settings = dict(settings or {})
    arranged = settings.pop("album_ids", None)
    saved = create_list(connection, account_id, library_id, kind, title or waiting["title"], settings)
    count = add_songs(connection, saved, waiting["track_ids"])
    if dropped:
        count -= remove_songs(connection, saved, dropped)
    if added:
        count += add_songs(connection, saved, added)
    if not count:
        raise SavedListError("Nothing is left to import." if dropped else "None of these songs is on an album.")
    if arranged and kind == ALBUM_TOP:
        saved = change_top(connection, saved, {"album_ids": arranged})
    connection.execute("delete from app.playlist_imports where id = %s", (waiting["id"],))
    return {**saved, "count": count}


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
                      albums.cover_path, songs.title as song, {SORT_KEYS}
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
                  or exists (select 1 from library.cue_track_segments segments
                             join library.cue_programs programs on programs.id = segments.program_id
                             where segments.track_id = tracks.id and programs.is_active and programs.is_valid)
               order by lower(tracks.title) <> %(words)s, lower(tracks.title), 3, tracks.id
               limit %(limit)s""", parameters)
    return [dict(row) for row in rows]


def note_reordered(connection: Any, saved: Mapping[str, Any]) -> None:
    connection.execute("update app.saved_lists set updated_at = now(), cover_track_ids = null where id = %s", (saved["id"],))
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
              playing_seconds = greatest(playing_seconds {sign} total.seconds, 0), cover_track_ids = null
            from total where lists.id = %(list)s returning total.entries""",
        {"list": saved["id"], "library": saved["library_id"], "songs": list(track_ids)}).fetchone()["entries"]
    _note(connection, saved, "updated")
    return changed


def _note(connection: Any, saved: Mapping[str, Any], what: str) -> None:
    connection.execute("select library.note_change(%s, %s, %s, 'saved_lists', array[%s])", (
        saved["library_id"], saved["account_id"], f"{saved['kind']}.{what}", saved["ref"]))
