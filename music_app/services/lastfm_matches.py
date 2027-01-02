"""The Last.fm matches screens: names the matcher has no sure song for, the songs each may be, the listener's choices, and
played albums the library lacks. The matching run stores the lists (store_unmatched); the screens read them by page.
The library's songs without a public count, whoever looks, are read from the stored counts."""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

from music_app.services.lastfm_catalogue_store import NO_ARTIST
from music_app.services.lastfm_song_search import NO_TITLE
from music_app.services.lastfm_unmatched import MissingAlbum, Unmatched, can_be
from music_app.services.song_identity import LITTLE_WORDS, NO_ONE, recording_marks, same_artist

MATCH_JOB_KIND = "lastfm.match"
PAGE_ROWS = 50
SECTIONS = ("need", "version", "split", "none")
# Why a song has no public count, the first that holds.
NO_COUNT_SECTIONS = ("unknown", "various", "untitled", "unheard", "missing")
FOUND_SHOWN = 8
# A search that finds no song to choose counts no more others than so many.
OTHERS_READ = 100
# Lengths that differ by more than this are said to differ.
LENGTH_SECONDS = 10
_EDIT = re.compile(r"\b(?:radio\s+edit|edit|video\s+single|single\s+version|extended)\b", re.I)

_SONGS_SQL = """
    select t.id, coalesce(t.title, '') as title, coalesce(ta.name, aa.name, '') as artist,
           coalesce(a.title, '') as album, a.release_year as year, t.duration_seconds::float as length,
           a.cover_path, a.metadata ->> 'cover_revision' as cover_revision,
           a.metadata ->> 'remote_cover_url' as remote_cover_url,
           case when t.album_id is null then (
             select substring(files.private_path from '([^/\\\\]+)[/\\\\][^/\\\\]*$')
             from library.local_track_files files where files.track_id = t.id order by files.id limit 1) end as folder,
           -- Only where the album has the title twice does its disc tell the songs apart.
           case when exists (select 1 from library.local_tracks twin where twin.album_id = t.album_id
             and twin.id <> t.id and library.title_fold(twin.title) = library.title_fold(t.title)) then t.disc_number end as disc
    from library.local_tracks t
    left join library.local_albums a on a.id = t.album_id
    left join library.local_artists ta on ta.id = t.artist_id
    left join library.local_artists aa on aa.id = a.artist_id
    where t.library_id = %s and t.id = any(%s)"""


class MatchRefused(Exception):
    """A choice that cannot be made; its text is shown to the person."""


# What the matching run reads and writes.

def read_choices(connection: Any, account_id: int) -> dict[tuple[str, str, str], int | None]:
    """The account's choices by artist, title and album as Last.fm sends them; None: not in the library."""
    return {(row["artist"], row["title"], row["album"]): row["track_id"] for row in connection.execute(
        """select names.artist, names.title, names.album, choices.track_id
           from integration.lastfm_match_choices choices
           join integration.lastfm_play_names names on names.id = choices.name_id
           where choices.account_id = %s""", (account_id,)).fetchall()}


def linked_library_artists(connection: Any, account_id: int, artist_keys: Iterable[str]) -> dict[str, set[int]]:
    linked: dict[str, set[int]] = {}
    for row in connection.execute(
            """select artist_key, artist_id from integration.lastfm_artist_links
               where account_id = %s and artist_key = any(%s)""", (account_id, sorted(set(artist_keys)))).fetchall():
        linked.setdefault(row["artist_key"], set()).add(row["artist_id"])
    return linked


def family_songs(connection: Any, library_id: int,
                 wanted: Iterable[tuple[str, str, int]]) -> dict[tuple[str, str], list[int]]:
    """Songs of exactly the played title by an artist of the played one's family. `wanted` is (artist key, title,
    library artist)."""
    wanted = sorted(set(wanted))
    if not wanted:
        return {}
    keys, titles, artist_ids = (list(column) for column in zip(*wanted))
    found: dict[tuple[str, str], list[int]] = {}
    for row in connection.execute(
            """with sent as (
                 select * from unnest(%(keys)s::text[], %(titles)s::text[], %(artists)s::bigint[])
                   as sent(artist_key, title, artist_id)),
               links as (
                 select artist_id, related_artist_id from library.local_artist_family_links_current
                 where library_id = %(library)s
                 union select artist_id, related_artist_id from library.local_artist_family_links
                 where library_id = %(library)s),
               family as (
                 select artist_id, related_artist_id from links
                 union select related_artist_id, artist_id from links)
               select distinct sent.artist_key, sent.title, tracks.id
               from sent join family on family.artist_id = sent.artist_id
               join library.local_tracks tracks on tracks.artist_id = family.related_artist_id
                and md5(library.title_fold(tracks.title)) = md5(library.title_fold(sent.title))
               where tracks.library_id = %(library)s
               order by tracks.id""",
            {"keys": keys, "titles": titles, "artists": artist_ids, "library": library_id}).fetchall():
        found.setdefault((row["artist_key"], row["title"]), []).append(row["id"])
    return found


def store_unmatched(connection: Any, account_id: int, artist_keys: Sequence[str] | None, names: Sequence[Unmatched],
                    albums: Sequence[MissingAlbum]) -> None:
    """Stores the lists of these artists in place of what they had (None: of every artist). A name that stays keeps
    its row, and with it the length Last.fm gave."""
    for table, kept, column in (("lastfm_unmatched_names", [row.name_id for row in names], "name_id"),
                                ("lastfm_missing_albums", [f"{row.artist_key}\x1f{row.album_key}" for row in albums],
                                 "artist_key || chr(31) || album_key")):
        connection.execute(
            f"""delete from integration.{table} where account_id = %s and (%s::text[] is null or artist_key = any(%s))
                and not {column} = any(%s::{'bigint' if column == 'name_id' else 'text'}[])""",
            (account_id, artist_keys and list(artist_keys), artist_keys and list(artist_keys), kept))
    with connection.cursor() as cursor:
        cursor.executemany(
            """insert into integration.lastfm_unmatched_names as held
                 (name_id, account_id, artist_key, section, reason, plays, track_id, candidates)
               values (%s, %s, %s, %s, %s, %s, %s, %s)
               on conflict (name_id) do update set artist_key = excluded.artist_key, section = excluded.section,
                 reason = excluded.reason, plays = excluded.plays, track_id = excluded.track_id,
                 candidates = excluded.candidates
               where (held.artist_key, held.section, held.reason, held.plays, held.track_id, held.candidates)
                 is distinct from (excluded.artist_key, excluded.section, excluded.reason, excluded.plays,
                                   excluded.track_id, excluded.candidates)""",
            [(row.name_id, account_id, row.artist_key, row.section, row.reason, row.plays, row.track_id,
              row.candidates) for row in names])
        cursor.executemany(
            """insert into integration.lastfm_missing_albums as held
                 (account_id, artist_key, album_key, artist, album, songs, plays, counted)
               values (%s, %s, %s, %s, %s, %s, %s, %s)
               on conflict (account_id, md5(artist_key || chr(31) || album_key)) do update
                 set songs = excluded.songs, plays = excluded.plays, counted = excluded.counted
               where (held.songs, held.plays, held.counted) is distinct from
                 (excluded.songs, excluded.plays, excluded.counted)""",
            [(account_id, row.artist_key, row.album_key, row.artist, row.album, row.songs, row.plays, row.counted)
             for row in albums])


def forget_answer(connection: Any, name_id: int) -> None:
    """Leaves the plays of a name without evidence: those are what the next run matches."""
    connection.execute(
        """update integration.lastfm_plays plays set evidence = null
           from integration.lastfm_play_names chosen
           join integration.lastfm_play_names variant on variant.account_id = chosen.account_id
            and variant.artist_key = chosen.artist_key
            and (variant.artist, variant.title, variant.album) = (chosen.artist, chosen.title, chosen.album)
           where chosen.id = %s and plays.account_id = chosen.account_id and plays.name_id = variant.id""", (name_id,))


def names_without_length(connection: Any, account_id: int, limit: int) -> list[dict[str, Any]]:
    """The names to ask Last.fm's length of: only those a length helps to decide, the most played first."""
    return connection.execute(
        """select unmatched.name_id, unmatched.section, names.artist, names.title
           from integration.lastfm_unmatched_names unmatched
           join integration.lastfm_play_names names on names.id = unmatched.name_id
           where unmatched.account_id = %s and unmatched.section in ('need', 'version', 'split')
             and unmatched.length_seconds is null
           order by unmatched.plays desc, unmatched.name_id limit %s""", (account_id, limit)).fetchall()


def read_lengths(connection: Any, account_id: int, artist_keys: Sequence[str] | None) -> dict[int, int]:
    """What Last.fm says the songs of these artists' listed names last (None: of every artist), by name."""
    return {row["name_id"]: row["length_seconds"] for row in connection.execute(
        """select name_id, length_seconds from integration.lastfm_unmatched_names
           where account_id = %s and (%s::text[] is null or artist_key = any(%s)) and length_seconds > 0""",
        (account_id, artist_keys and list(artist_keys), artist_keys and list(artist_keys))).fetchall()}


def save_length(connection: Any, name_id: int, seconds: int) -> None:
    connection.execute("update integration.lastfm_unmatched_names set length_seconds = %s where name_id = %s",
                       (seconds, name_id))


# What the screens read.

def _connection(config: Any):
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url

    return leased_connection(database_url(config))


def summary(config: Any, account_id: int) -> dict[str, Any]:
    with _connection(config) as connection:
        return _summary(connection, account_id)


def _summary(connection: Any, account_id: int) -> dict[str, Any]:
    """The numbers above the lists. A name with a choice counts under the choices only."""
    row = connection.execute(
        """select state.history_complete, state.matched_at is not null as matched, state.plays_stored,
                  lists.*, (select count(*) from integration.lastfm_match_choices where account_id = %(account)s) as yours,
                  (select count(*) from integration.lastfm_missing_albums where account_id = %(account)s) as missing
           from integration.lastfm_import_state state cross join lateral (
             select count(*) as names, count(*) filter (where section = 'need' and choices.name_id is null) as need,
                    count(*) filter (where section = 'version' and choices.name_id is null) as version,
                    count(*) filter (where section = 'split' and choices.name_id is null) as split,
                    count(*) filter (where section = 'none' and choices.name_id is null) as none,
                    coalesce(sum(plays) filter (where choices.track_id is null
                      and (section not in ('version', 'length') or choices.name_id is not null)), 0)::int as unplaced
             from integration.lastfm_unmatched_names unmatched
             left join integration.lastfm_match_choices choices using (name_id)
             where unmatched.account_id = %(account)s) lists
           where state.account_id = %(account)s""", {"account": account_id}).fetchone()
    if row is None:
        return {"available": False, "plays": 0, "placed": 0, "sections": dict.fromkeys((*SECTIONS, "yours"), 0),
                "missing_albums": 0}
    return {"available": bool(row["history_complete"] and (row["matched"] or row["names"])),
            "plays": row["plays_stored"], "placed": max(0, row["plays_stored"] - row["unplaced"]),
            "sections": {name: row[name] for name in (*SECTIONS, "yours")}, "missing_albums": row["missing"]}


def _like(word: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", word.lower()) + "%"


def _words(text: str) -> list[str]:
    return [_like(word) for word in text.split()[:12]]


def _after(token: str) -> tuple[int, int] | None:
    """The place a page starts behind: the sort value and id of the row before it."""
    match = re.fullmatch(r"(\d{1,18})-(\d{1,18})", token or "")
    return (int(match[1]), int(match[2])) if match else None


_ITEM_SQL = """
    select names.id, names.artist, names.title, names.album, coalesce(unmatched.plays, (
             select count(*)::int from integration.lastfm_plays plays
             join integration.lastfm_play_names variant on variant.id = plays.name_id
             where variant.account_id = names.account_id and variant.artist_key = names.artist_key
               and (variant.artist, variant.title, variant.album) = (names.artist, names.title, names.album))) as plays,
           coalesce(unmatched.reason, '') as reason, unmatched.length_seconds, unmatched.track_id,
           unmatched.candidates, choices.name_id is not null as chosen, choices.track_id as chosen_track_id,
           (extract(epoch from choices.chosen_at) * 1000000)::bigint as chosen_at
    from integration.lastfm_play_names names
    left join integration.lastfm_unmatched_names unmatched on unmatched.name_id = names.id
    left join integration.lastfm_match_choices choices on choices.name_id = names.id
    where names.account_id = %(account)s"""
_NAMED = "library.title_fold(names.artist || ' ' || names.title || ' ' || names.album) like all(%(words)s::text[])"


def matches_page(config: Any, account_id: int, library_id: int, section: str, *, q: str = "",
                 after: str = "") -> dict[str, Any]:
    """One page of a section, the most played first; of the choices, the latest first. Names with a choice stand
    among the choices, not in their section."""
    if section not in (*SECTIONS, "yours"):
        raise ValueError("Unknown section.")
    yours = section == "yours"
    # A section's rows come from its own index; the choices are few and come from theirs.
    ids = ("select name_id, (extract(epoch from chosen_at) * 1000000)::bigint as place "
           "from integration.lastfm_match_choices where account_id = %(account)s") if yours else (
        "select unmatched.name_id, unmatched.plays as place from integration.lastfm_unmatched_names unmatched "
        "where unmatched.account_id = %(account)s and unmatched.section = %(section)s and not exists ("
        "select 1 from integration.lastfm_match_choices choices where choices.name_id = unmatched.name_id)")
    order = "rows.place desc, rows.name_id" + (" desc" if yours else "")
    place = _after(after)
    # The first condition is where the index starts.
    behind = "" if place is None else (
        "and rows.place <= %(place)s and (rows.place < %(place)s or rows.place = %(place)s and rows.name_id " + ("<" if yours else ">") + " %(id)s)")
    words = _words(q)
    named = f"join integration.lastfm_play_names names on names.id = rows.name_id and {_NAMED}" if words else ""
    values = {"account": account_id, "section": section, "words": words, "limit": PAGE_ROWS + 1,
              "place": place and place[0], "id": place and place[1]}
    with _connection(config) as connection:
        page = connection.execute(
            f"with rows as ({ids}) select rows.name_id, rows.place from rows {named} where true {behind} "
            f"order by {order} limit %(limit)s", values).fetchall()
        total = connection.execute(f"with rows as ({ids}) select count(*) as total from rows {named}",
                                   values).fetchone()["total"]
        shown = page[:PAGE_ROWS]
        items = _items(connection, account_id, library_id, [row["name_id"] for row in shown])
    return {"items": items, "total": total,
            "next": f"{shown[-1]['place']}-{shown[-1]['name_id']}" if len(page) > PAGE_ROWS else None}


def _items(connection: Any, account_id: int, library_id: int, name_ids: Sequence[int]) -> list[dict[str, Any]]:
    rows = {row["id"]: row for row in connection.execute(
        _ITEM_SQL + " and names.id = any(%(ids)s)", {"account": account_id, "ids": list(name_ids)}).fetchall()}
    songs = _songs(connection, library_id, [song_id for row in rows.values()
                                            for song_id in (row["track_id"], row["chosen_track_id"]) if song_id])
    items = []
    for name_id in name_ids:
        if row := rows.get(name_id):
            counted, chosen = songs.get(row["track_id"]), songs.get(row["chosen_track_id"])
            items.append({
                "id": row["id"], "artist": row["artist"], "title": row["title"], "album": row["album"],
                "length": row["length_seconds"], "plays": row["plays"], "reason": row["reason"],
                "counted": counted and _shown(row, counted),
                "choice": {"song": chosen and _shown(row, chosen)} if row["chosen"] else None})
    return items


def _songs(connection: Any, library_id: int, ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    ids = sorted(set(ids))
    return {row["id"]: row for row in connection.execute(
        _SONGS_SQL, (library_id, ids)).fetchall()} if ids else {}


def _shown(name: dict[str, Any], song: dict[str, Any]) -> dict[str, Any]:
    from music_app.services.startup_bootstrap import build_startup_cover_url

    return {"id": song["id"], "title": song["title"], "artist": song["artist"], "album": song["album"],
            "folder": song["folder"] or "", "disc": song["disc"], "year": song["year"],
            "length": round(song["length"] or 0), "cover_url": build_startup_cover_url(song),
            "labels": _labels(name, song)}


def _labels(name: dict[str, Any], song: dict[str, Any]) -> list[str]:
    """How a song differs from the played one, as far as names and two known lengths say."""
    labels = []
    # A song the matcher suggests is by the artist, or one tied to it, whatever its name.
    if song["id"] not in (name["track_id"], *(name["candidates"] or ())) and not same_artist(
            name["artist"], song["artist"]):
        labels.append("another_artist")
    if _EDIT.search(name["title"]) and not _EDIT.search(song["title"]):
        labels.append("different_edit")
    elif "live" in recording_marks(name["title"], name["album"]) - recording_marks(
            song["title"], f"{song['album']} {song['folder'] or ''}"):
        labels.append("not_live")
    if name["length_seconds"] and song["length"] and abs(name["length_seconds"] - song["length"]) > LENGTH_SECONDS:
        labels.append("different_length")
    return labels


def _name(connection: Any, account_id: int, name_id: int) -> dict[str, Any] | None:
    return connection.execute(_ITEM_SQL + " and names.id = %(id)s",
                              {"account": account_id, "id": name_id}).fetchone()


def songs_for(config: Any, account_id: int, library_id: int, name_id: int, q: str = "") -> dict[str, Any] | None:
    """The songs a name may be: the suggested ones with the chosen one, or those a search finds. Songs found that
    cannot be this one are only counted, and only when none can. None: the account has no such name."""
    with _connection(config) as connection:
        name = _name(connection, account_id, name_id)
        if name is None:
            return None
        words, others = q.split()[:12], 0
        if words:
            found = _search(connection, library_id, words, name["title"])
            fitting = [row for row in found if can_be(name["title"], row["title"])]
            others = 0 if fitting else _count_others(connection, library_id, words)
            ids = [row["id"] for row in sorted(fitting, key=lambda row: (
                not same_artist(name["artist"], row["artist"]), len(row["title"]), row["id"]))]
        else:
            ids = list(dict.fromkeys(song_id for song_id in (
                name["chosen_track_id"], name["track_id"], *(name["candidates"] or ())) if song_id))
        songs = _songs(connection, library_id, ids[:FOUND_SHOWN])
    return {"length": name["length_seconds"], "others": others, "more": max(0, len(ids) - FOUND_SHOWN),
            # Stable: of the songs in their order, those as long as Last.fm says come first.
            "songs": sorted((_shown(name, songs[song_id]) for song_id in ids[:FOUND_SHOWN] if song_id in songs),
                            key=lambda song: "different_length" in song["labels"])}


def _holds_any(words: Sequence[str], name: str) -> str:
    return " or ".join(f"{_folded(name)} like %(word{number})s" for number, word in enumerate(words)
                       if len(word) >= len("%abc%"))


def _holds_all(words: Sequence[str], name: str) -> str:
    """One condition per typed word: the text indexes answer those, but not "like all" of a list."""
    return " and ".join(f"{_folded(name)} like %(word{number})s" for number in range(len(words)))


def _folded(name: str) -> str:
    """The name as the text indexes hold it."""
    return f"lower(btrim(coalesce({name}, '')))"


def _search(connection: Any, library_id: int, typed: Sequence[str], played: str) -> list[dict[str, Any]]:
    """The songs with a title like the played one whose title, artist and album hold every typed word. Only a song
    with such a title can be chosen, so the index of title words finds them and the typed words are checked on them."""
    spoken = re.findall(r"\w+", played.lower())
    # The two longest words tell a title best; one of only short words is told by all of them together.
    telling = sorted({word for word in spoken if len(word) > 2 and word not in LITTLE_WORDS},
                     key=lambda word: (-len(word), word))[:2]
    if telling:
        alike, value = "library.title_words(tracks.title) && %(value)s::text[]", " ".join(telling)
    elif set(spoken) - LITTLE_WORDS:
        alike, value = "library.title_words(tracks.title) @> %(value)s::text[]", " ".join(spoken)
    else:
        alike, value = "md5(library.title_fold(tracks.title)) = md5(library.title_fold(%(value)s))", played
    if value is not played:
        # Split here once: inside the query Postgres would do it again for every song.
        value = connection.execute("select library.title_words(%s) as words", (value,)).fetchone()["words"]
    return connection.execute(
        f"""select tracks.id, coalesce(tracks.title, '') as title, coalesce(artists.name, '') as artist,
                   coalesce(albums.title, '') as album
            from library.local_tracks tracks
            left join library.local_albums albums on albums.id = tracks.album_id
            left join library.local_artists artists on artists.id = coalesce(tracks.artist_id, albums.artist_id)
            where tracks.library_id = %(library)s and {alike}
              and library.title_fold(concat_ws(chr(10), tracks.title, artists.name, albums.title)) like all(%(typed)s)""",
        {"library": library_id, "value": value, "typed": [_like(word) for word in typed]}).fetchall()


def _count_others(connection: Any, library_id: int, typed: Sequence[str]) -> int:
    """How many songs a search finds by their title, artist or album alone, up to OTHERS_READ. Said when none of them
    can be the played one. The text indexes need a word of three letters."""
    if max(map(len, typed)) < 3:
        return 0
    if not all(map(str.isascii, typed)):
        # Those indexes know ASCII letters alone; the one of title words knows every letter, and whole words.
        return connection.execute(
            """select count(*) as found from (select id from library.local_tracks
               where library_id = %s and library.title_words(title) @> library.title_words(%s) limit %s) others""",
            (library_id, " ".join(typed), OTHERS_READ)).fetchone()["found"]
    words = [_like(word.lower()) for word in typed]
    return connection.execute(
        f"""select count(*) as found from (
             (select tracks.id from library.local_tracks tracks
              where tracks.library_id = %(library)s and {_holds_all(words, "tracks.title")} limit %(limit)s)
             union
             (select tracks.id from library.local_artists artists
              cross join lateral (select id from library.local_tracks where artist_id = artists.id limit %(limit)s) tracks
              where artists.library_id = %(library)s and {_holds_all(words, "artists.name")} limit %(limit)s)
             union
             -- Artist and title typed together.
             (select tracks.id from (
                select id, name from library.local_artists artists
                where artists.library_id = %(library)s and ({_holds_any(words, "artists.name")}) limit %(limit)s) artists
              join library.local_tracks tracks on tracks.artist_id = artists.id
              where {_holds_all(words, "artists.name || ' ' || tracks.title")} limit %(limit)s)
             union
             (select tracks.id from library.local_albums albums
              cross join lateral (select id from library.local_tracks where album_id = albums.id limit %(limit)s) tracks
              where albums.library_id = %(library)s and {_holds_all(words, "albums.title")} limit %(limit)s)
             limit %(limit)s) others""",
        {"library": library_id, "limit": OTHERS_READ,
         **{f"word{number}": word for number, word in enumerate(words)}}).fetchone()["found"]


def missing_albums_page(config: Any, account_id: int, *, q: str = "", after: str = "") -> dict[str, Any]:
    place, words = _after(after), _words(q)
    named = "and library.title_fold(album || ' ' || artist) like all(%(words)s::text[])" if words else ""
    behind = "" if place is None else "and plays <= %(place)s and (plays < %(place)s or plays = %(place)s and id > %(id)s)"
    values = {"account": account_id, "words": words, "limit": PAGE_ROWS + 1,
              "place": place and place[0], "id": place and place[1]}
    with _connection(config) as connection:
        rows = connection.execute(
            f"""select id, album, artist, songs, plays, counted from integration.lastfm_missing_albums
                where account_id = %(account)s {named} {behind} order by plays desc, id limit %(limit)s""",
            values).fetchall()
        total = connection.execute(
            f"select count(*) as total from integration.lastfm_missing_albums where account_id = %(account)s {named}",
            values).fetchone()["total"]
    shown = rows[:PAGE_ROWS]
    return {"items": [dict(row) for row in shown], "total": total,
            "next": f"{shown[-1]['plays']}-{shown[-1]['id']}" if len(rows) > PAGE_ROWS else None}


# A song counted with no plays has its own index; one of an unknown artist is never looked up and has no count at all.
_NO_COUNT_SQL = """
    with uncounted as (
      select counts.local_id as id, counts.listeners from integration.lastfm_popularity counts
      where counts.kind = 'track' and counts.plays = 0
      union all
      select tracks.id, null from library.local_artists artists
      join library.local_tracks tracks on tracks.artist_id = artists.id
      where artists.library_id = %(library)s and artists.artist_key = any(%(no_artist)s)
        and exists (select 1 from integration.lastfm_popularity)
        and not exists (select 1 from integration.lastfm_popularity counts
                        where counts.kind = 'track' and counts.local_id = tracks.id)),
    named as (
      select tracks.id, uncounted.listeners, coalesce(tracks.title, '') as title, coalesce(albums.title, '') as album,
             coalesce(own.name, album_artists.name, '') as artist
      from uncounted join library.local_tracks tracks on tracks.id = uncounted.id
      left join library.local_albums albums on albums.id = tracks.album_id
      left join library.local_artists own on own.id = tracks.artist_id
      left join library.local_artists album_artists on album_artists.id = albums.artist_id
      where tracks.library_id = %(library)s),
    rows as (
      select named.*, case
        when lower(btrim(artist)) = any(%(no_artist)s) or btrim(artist) = '' then 'unknown'
        when btrim(regexp_replace(lower(artist), '[^[:alnum:]]+', ' ', 'g')) = any(%(no_one)s) then 'various'
        when btrim(title) ~* %(no_title)s then 'untitled'
        when listeners > 0 then 'unheard'
        else 'missing' end as section
      from named)"""


def no_count_numbers(config: Any, library_id: int) -> dict[str, int]:
    """How many songs of the library have no public count, by section."""
    with _connection(config) as connection:
        found = {row["section"]: row["songs"] for row in connection.execute(
            _NO_COUNT_SQL + " select section, count(*) as songs from rows group by section",
            _no_count_values(library_id)).fetchall()}
    return {section: found.get(section, 0) for section in NO_COUNT_SECTIONS}


def _no_count_values(library_id: int) -> dict[str, Any]:
    return {"library": library_id, "no_artist": list(NO_ARTIST), "no_one": sorted(NO_ONE), "no_title": f"^(?:{NO_TITLE})$"}


def no_count_page(config: Any, library_id: int, section: str, *, q: str = "", after: str = "") -> dict[str, Any]:
    """One page of a section's songs, by artist and album. `after`: how many rows were read before."""
    if section not in NO_COUNT_SECTIONS:
        raise ValueError("Unknown section.")
    start = int(after) if re.fullmatch(r"\d{1,9}", after) else 0
    values = {**_no_count_values(library_id), "section": section, "words": _words(q), "limit": PAGE_ROWS + 1, "start": start}
    named = "and library.title_fold(artist || ' ' || title || ' ' || album) like all(%(words)s::text[])" if values["words"] else ""
    with _connection(config) as connection:
        rows = connection.execute(
            f"""{_NO_COUNT_SQL}, listed as (select id, artist, album from rows where section = %(section)s {named})
                select listed.id, (select count(*) from listed) as total from listed
                join library.local_tracks tracks on tracks.id = listed.id
                order by lower(listed.artist), lower(listed.album), tracks.disc_number nulls first,
                         tracks.track_number nulls first, listed.id
                limit %(limit)s offset %(start)s""", values).fetchall()
        songs = _songs(connection, library_id, [row["id"] for row in rows[:PAGE_ROWS]])
    return {"items": [{key: songs[row["id"]][key] for key in ("id", "title", "artist", "album", "folder", "disc", "year")}
                      | {"length": round(songs[row["id"]]["length"] or 0)} for row in rows[:PAGE_ROWS] if row["id"] in songs],
            "total": rows[0]["total"] if rows else 0,
            "next": str(start + PAGE_ROWS) if len(rows) > PAGE_ROWS else None}


def choose(config: Any, account_id: int, library_id: int, name_id: int, song_id: int | None, *,
           undo: bool = False) -> dict[str, Any] | None:
    """Saves the listener's choice for a name (a song, or None: not in the library), or takes it back, and has its plays
    matched again in the background. None: the account has no such name."""
    from psycopg.errors import LockNotAvailable

    from music_app.services.lastfm_history_store import add_artist_links, sent_artist_key
    from music_app.worker import enqueue

    with _connection(config) as connection:
        name = _name(connection, account_id, name_id)
        # A name is chosen for by its lowest id, the one the lists hold.
        if name is None or not (name["chosen"] or name["reason"]):
            return None
        if undo:
            connection.execute("delete from integration.lastfm_match_choices where name_id = %s", (name_id,))
        else:
            if song_id is not None:
                song = connection.execute(
                    """select coalesce(tracks.title, '') as title, coalesce(tracks.artist_id, albums.artist_id) as artist_id
                       from library.local_tracks tracks left join library.local_albums albums on albums.id = tracks.album_id
                       where tracks.id = %s and tracks.library_id = %s""", (song_id, library_id)).fetchone()
                if song is None:
                    raise MatchRefused("This song is no longer in your library.")
                offered = song_id == name["track_id"] or song_id in (name["candidates"] or ())
                if not offered and not can_be(name["title"], song["title"]):
                    raise MatchRefused("This is not the song you played.")
                # The next run reads the songs of the artists a name is tied to.
                if song["artist_id"]:
                    add_artist_links(connection, account_id, [(sent_artist_key(name["artist"]), song["artist_id"])])
            connection.execute(
                """insert into integration.lastfm_match_choices (name_id, account_id, track_id) values (%s, %s, %s)
                   on conflict (name_id) do update set track_id = excluded.track_id, chosen_at = now()""",
                (name_id, account_id, song_id))
        # The job queued below matches the plays at once. Should it be lost, the next import run finds them without an
        # answer; a run that is storing answers now does not hold the person up.
        try:
            with connection.transaction():
                connection.execute("set local lock_timeout = '500ms'")
                forget_answer(connection, name_id)
        except LockNotAvailable:
            pass
        result = {"item": _items(connection, account_id, library_id, [name_id])[0],
                  "summary": _summary(connection, account_id)}
        connection.commit()
    enqueue(config, MATCH_JOB_KIND, dedupe_key=f"{account_id}:{name_id}",
            payload={"account_id": account_id, "name_id": name_id})
    return result
