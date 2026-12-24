"""Postgres rows of the Last.fm history import: plays, the names they were sent under, each song's plays and loves.

Every function runs on the caller's connection and leaves the commit to it."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from music_app.services.lastfm import LastfmScrobble
from music_app.services.lastfm_play_matching import LocalSong, Play, SongPlays, artist_key
from music_app.services.name_repair import repaired_names

_NAME_IDENTITY = "md5({0}artist || chr(31) || {0}title || chr(31) || {0}album || chr(31) || {0}mbid)"
_SONGS_SQL = """
    select t.id, t.album_id, t.artist_id, a.artist_id as album_artist_id, ta.name as artist, aa.name as album_artist,
           t.title, coalesce(a.title, '') as album, t.disc_number, t.track_number,
           t.duration_seconds::float as duration, coalesce(t.mbid::text, '') as mbid, a.release_year
    from library.local_tracks t
    left join library.local_albums a on a.id = t.album_id
    left join library.local_artists ta on ta.id = t.artist_id
    left join library.local_artists aa on aa.id = a.artist_id
    where t.library_id = %s"""


def sent_artist_key(artist: str) -> str:
    """The key one artist's names share, with a garbled name read as its likeliest spelling."""
    return artist_key(next(iter(repaired_names(artist)), artist))


def load_state(connection: Any, account_id: int) -> dict[str, Any] | None:
    return connection.execute(
        "select * from integration.lastfm_import_state where account_id = %s", (account_id,)).fetchone()


def start_import(connection: Any, account_id: int, library_id: int, username: str) -> None:
    """Begins an account's import. Another Last.fm user's history, or another library's matches, replace the
    stored ones."""
    connection.execute(
        """delete from integration.lastfm_import_state
           where account_id = %s and (provider_username <> %s or library_id <> %s)""",
        (account_id, username, library_id))
    if connection.execute(
            """insert into integration.lastfm_import_state (account_id, library_id, provider_username)
               values (%s, %s, %s) on conflict (account_id) do nothing returning account_id""",
            (account_id, library_id, username)).fetchone():
        for table in ("lastfm_play_names", "lastfm_track_plays", "lastfm_artist_links", "lastfm_loves",
                      "lastfm_love_changes"):
            connection.execute(f"delete from integration.{table} where account_id = %s", (account_id,))


def save_state(connection: Any, account_id: int, **fields: object) -> None:
    assignments = ", ".join(f"{name} = %s" for name in fields)
    connection.execute(
        f"update integration.lastfm_import_state set {assignments}, updated_at = now() where account_id = %s",
        (*fields.values(), account_id))


def add_plays(connection: Any, account_id: int, scrobbles: Sequence[LastfmScrobble]) -> int:
    """Stores a page of plays, each name once, counts the new ones on the state row and says how many they were."""
    if not scrobbles:
        return 0
    columns = [[getattr(scrobble, field) for scrobble in scrobbles] for field in ("artist", "track", "album", "mbid")]
    keys = [sent_artist_key(scrobble.artist) for scrobble in scrobbles]
    connection.execute(
        f"""insert into integration.lastfm_play_names (account_id, artist, title, album, mbid, artist_key)
            select distinct on (artist, title, album, mbid) %s, artist, title, album, mbid, artist_key
            from unnest(%s::text[], %s::text[], %s::text[], %s::text[], %s::text[])
              as sent(artist, title, album, mbid, artist_key)
            on conflict (account_id, {_NAME_IDENTITY.format('')}) do nothing""",
        (account_id, *columns, keys))
    added = connection.execute(
        f"""insert into integration.lastfm_plays (account_id, played_at, name_id)
            select %s, sent.played_at, names.id
            from unnest(%s::bigint[], %s::text[], %s::text[], %s::text[], %s::text[])
              as sent(played_at, artist, title, album, mbid)
            join integration.lastfm_play_names names
              on names.account_id = %s
             and {_NAME_IDENTITY.format('names.')} = {_NAME_IDENTITY.format('sent.')}
            on conflict do nothing""",
        (account_id, [scrobble.timestamp for scrobble in scrobbles], *columns, account_id)).rowcount
    connection.execute(
        "update integration.lastfm_import_state set plays_stored = plays_stored + %s where account_id = %s",
        (added, account_id))
    return added


def read_songs(connection: Any, library_id: int, artist_ids: Sequence[int] | None = None,
               ) -> tuple[list[LocalSong], dict[int, int | None]]:
    """The library's songs, or those of some artists, and each song's artist id."""
    if artist_ids is None:
        rows = connection.execute(_SONGS_SQL, (library_id,)).fetchall()
    else:
        rows = connection.execute(
            _SONGS_SQL + " and (t.artist_id = any(%s) or a.artist_id = any(%s))",
            (library_id, list(artist_ids), list(artist_ids))).fetchall()
    songs = [LocalSong(
        id=row["id"], album_id=row["album_id"],
        artists=tuple(dict.fromkeys(name for name in (row["artist"], row["album_artist"]) if name)),
        title=row["title"], album=row["album"], disc=row["disc_number"], number=row["track_number"],
        duration=row["duration"], mbid=row["mbid"], year=row["release_year"]) for row in rows]
    # The song's own artist; its album's only when it has none. Names are tied to this one artist, so a
    # compilation never ties its artists to each other.
    artists = {row["id"]: row["artist_id"] or row["album_artist_id"] for row in rows}
    return songs, artists


def read_plays(connection: Any, account_id: int, artist_keys: Sequence[str] | None = None,
               ) -> list[tuple[int, Play]]:
    """Plays in the order they were heard, each with its name row's id: all of them, or some artists'."""
    only = "" if artist_keys is None else "and names.artist_key = any(%s)"
    rows = connection.execute(
        f"""select plays.played_at, plays.name_id, names.artist, names.title, names.album, names.mbid
            from integration.lastfm_play_names names
            join integration.lastfm_plays plays on plays.name_id = names.id
            where names.account_id = %s {only}
            order by plays.played_at, plays.name_id""",
        (account_id,) if artist_keys is None else (account_id, list(artist_keys))).fetchall()
    return [(row["name_id"], Play(row["played_at"], row["artist"], row["title"], row["album"], row["mbid"]))
            for row in rows]


def unmatched_artist_keys(connection: Any, account_id: int) -> list[str]:
    """The artists of plays that were stored and not matched yet."""
    rows = connection.execute(
        """select distinct names.artist_key
           from integration.lastfm_plays plays
           join integration.lastfm_play_names names on names.id = plays.name_id
           where plays.account_id = %s and plays.evidence is null""", (account_id,)).fetchall()
    return [row["artist_key"] for row in rows]


def write_matches(connection: Any, account_id: int,
                  matches: Iterable[tuple[int, int, int | None, str]]) -> None:
    """Sets each play's song and evidence. A match is (played_at, name_id, track_id, evidence)."""
    columns = list(zip(*matches)) or [[], [], [], []]
    connection.execute(
        """update integration.lastfm_plays plays
           set track_id = sent.track_id, evidence = sent.evidence
           from unnest(%s::bigint[], %s::bigint[], %s::bigint[], %s::text[])
             as sent(played_at, name_id, track_id, evidence)
           where plays.account_id = %s and plays.played_at = sent.played_at and plays.name_id = sent.name_id
             and (plays.track_id, plays.evidence) is distinct from (sent.track_id, sent.evidence)""",
        (*(list(column) for column in columns), account_id))


def replace_track_plays(connection: Any, account_id: int, counts: Mapping[int, SongPlays],
                        track_ids: Sequence[int] | None = None) -> None:
    """Stores the songs' plays in place of what those songs had (or, without `track_ids`, of every song's)."""
    if track_ids is None:
        connection.execute("delete from integration.lastfm_track_plays where account_id = %s", (account_id,))
    else:
        connection.execute(
            "delete from integration.lastfm_track_plays where account_id = %s and track_id = any(%s)",
            (account_id, list(track_ids)))
    connection.execute(
        """insert into integration.lastfm_track_plays (account_id, track_id, plays, estimated)
           select %s, * from unnest(%s::bigint[], %s::int[], %s::int[])""",
        (account_id, list(counts), [count.exact for count in counts.values()],
         [count.estimated for count in counts.values()]))


def read_track_plays(connection: Any, account_id: int, library_id: int,
                     track_refs: Sequence[str]) -> dict[str, tuple[int, bool, Any]]:
    """These songs' plays for an account whose history is imported, by file path: the plays Last.fm had at the
    last import plus the plays Album Haven sent since, each with whether part of it is an estimate and,
    for a song whose love Last.fm no longer lists, the day that was found. Empty for an
    account without a counted import; its songs keep Album Haven's own count."""
    return {path: (row["plays"], row["estimated"], row["love_removed_on"])
            for path, row in read_track_numbers(connection, account_id, library_id, track_refs).items()
            if row["counted"]}


def read_track_numbers(connection: Any, account_id: int, library_id: int,
                       track_refs: Sequence[str]) -> dict[str, dict[str, Any]]:
    """What a track list shows of these songs from Last.fm, by file path, in one read by the songs' keys: the
    account's plays (see read_track_plays; `counted` says its history is imported) and everyone's plays, `listens`,
    with whether that number is an estimate. `listens` is null for a song without a stored number: unknown, never
    zero. A song with neither is left out."""
    return {row["private_path"]: row for row in connection.execute(
        """select f.private_path, s.account_id is not null as counted, coalesce(p.estimated, 0) > 0 as estimated,
                  (select case when bool_and(loves.removed_at is not null and loves.listed_at is not null)
                               then max(loves.removed_at)::date end
                   from integration.lastfm_love_tracks ties
                   join integration.lastfm_loves loves on loves.id = ties.love_id
                   where ties.track_id = t.id and ties.removed_here_at is null
                     and loves.account_id = s.account_id) as love_removed_on,
                  coalesce(p.plays, 0) + coalesce(p.estimated, 0) + (
                    select count(*) from integration.listen_history h
                    where h.track_id = t.id and h.account_id = s.account_id
                      and h.scrobble_status = 'scrobbled' and h.played_at > s.plays_counted_at)::int as plays,
                  everyone.plays as listens, coalesce(everyone.estimated, false) as listens_estimated
           from library.local_track_files f
           join library.local_tracks t on t.id = f.track_id and t.library_id = %s
           left join integration.lastfm_import_state s on s.account_id = %s and s.plays_counted_at is not null
           left join integration.lastfm_track_plays p on p.account_id = s.account_id and p.track_id = t.id
           left join integration.lastfm_popularity everyone on everyone.kind = 'track' and everyone.local_id = t.id
           where f.private_path = any(%s) and (s.account_id is not null or everyone.local_id is not null)""",
        (library_id, account_id, list(track_refs)))}


def add_artist_links(connection: Any, account_id: int, links: Iterable[tuple[str, int]]) -> None:
    keys, artist_ids = zip(*links) if links else ((), ())
    connection.execute(
        """insert into integration.lastfm_artist_links (account_id, artist_key, artist_id)
           select %s, * from unnest(%s::text[], %s::bigint[]) on conflict do nothing""",
        (account_id, list(keys), list(artist_ids)))


def linked_artists(connection: Any, account_id: int, artist_keys: Sequence[str] = (),
                   artist_ids: Sequence[int] = ()) -> tuple[list[str], list[int]]:
    """Every name and library artist tied to the given ones: an artist's other names, and the artists they name."""
    keys, artists = set(artist_keys), set(artist_ids)
    while True:
        rows = connection.execute(
            """select artist_key, artist_id from integration.lastfm_artist_links
               where account_id = %s and (artist_key = any(%s) or artist_id = any(%s))""",
            (account_id, list(keys), list(artists))).fetchall()
        found_keys = keys | {row["artist_key"] for row in rows}
        found_artists = artists | {row["artist_id"] for row in rows}
        if (found_keys, found_artists) == (keys, artists):
            return sorted(keys), sorted(artists)
        keys, artists = found_keys, found_artists


def artists_added_since(connection: Any, library_id: int, since: object) -> list[tuple[int, str]]:
    """The artists (id and name) of songs the library gained after `since`."""
    rows = connection.execute(
        """select distinct artists.id, artists.name
           from library.local_tracks tracks
           left join library.local_albums albums on albums.id = tracks.album_id
           join library.local_artists artists on artists.id = coalesce(tracks.artist_id, albums.artist_id)
           where tracks.first_seen_at > %s and tracks.library_id = %s""", (since, library_id)).fetchall()
    return [(row["id"], row["name"]) for row in rows]


def add_loves(connection: Any, account_id: int, loves: Sequence[LastfmScrobble]) -> None:
    """Stores loves Last.fm lists; one listed again is no longer removed."""
    connection.execute(
        """insert into integration.lastfm_loves (account_id, artist, title, artist_key, loved_at, listed_at)
           select distinct on (artist, title) %s, artist, title, artist_key, loved_at, now()
           from unnest(%s::text[], %s::text[], %s::text[], %s::bigint[]) as sent(artist, title, artist_key, loved_at)
           on conflict (account_id, md5(artist || chr(31) || title))
           do update set seen_at = now(), removed_at = null, listed_at = now()""",
        (account_id, [love.artist for love in loves], [love.track for love in loves],
         [sent_artist_key(love.artist) for love in loves], [love.timestamp for love in loves]))


def mark_loves_removed(connection: Any, account_id: int, read_started: object) -> list[int]:
    """After a complete read: loves it did not list were removed on Last.fm, unless Album Haven's own love of
    one still waits to be sent. Says which of them Last.fm had listed before."""
    return [row["id"] for row in connection.execute(
        """update integration.lastfm_loves loves set removed_at = now()
            where account_id = %s and seen_at < %s and removed_at is null
              and not exists (select 1 from integration.lastfm_love_changes changes
                              where changes.account_id = loves.account_id and changes.loved
                                and md5(changes.artist || chr(31) || changes.title)
                                  = md5(loves.artist || chr(31) || loves.title))
            returning id, listed_at""", (account_id, read_started)) if row["listed_at"] is not None]


def unlove_removed(connection: Any, account_id: int, love_ids: Sequence[int]) -> None:
    """Turns Love off for the songs these removed loves marked, for an account that chose so. Obsessed stays.
    The ties wait to be applied again, so loving the song on Last.fm again brings Love back."""
    connection.execute(
        """with ties as (
             update integration.lastfm_love_tracks set applied_at = null
             where love_id = any(%s) and removed_here_at is null returning track_id)
           update app.track_preferences preferences set love_tier = 'off', updated_at = now()
           from ties join library.local_track_files files on files.track_id = ties.track_id
           where preferences.account_id = %s and preferences.track_key = files.private_path
             and preferences.love_tier = 'loved'""", (list(love_ids), account_id))


def read_loves(connection: Any, account_id: int, artist_keys: Sequence[str] | None = None) -> list[dict[str, Any]]:
    """The account's loves on Last.fm, or some artists'. One set in Album Haven comes with the songs it marks,
    also after Last.fm stops listing it under that spelling: those songs stay the only ones it marks."""
    only = "" if artist_keys is None else "and artist_key = any(%s)"
    return connection.execute(
        f"""select loves.id, loves.artist, loves.title, loves.loved_here,
                   case when loves.loved_here then array(
                     select track_id from integration.lastfm_love_tracks where love_id = loves.id) end as track_ids
            from integration.lastfm_loves loves
            where loves.account_id = %s and (loves.removed_at is null or loves.loved_here) {only}""",
        (account_id,) if artist_keys is None else (account_id, list(artist_keys))).fetchall()


def add_love_tracks(connection: Any, pairs: Iterable[tuple[int, int]]) -> None:
    """Ties loves to the songs they mark. A tie that exists keeps what the user did with it."""
    love_ids, track_ids = zip(*pairs) if pairs else ((), ())
    connection.execute(
        """insert into integration.lastfm_love_tracks (love_id, track_id)
           select * from unnest(%s::bigint[], %s::bigint[]) on conflict do nothing""",
        (list(love_ids), list(track_ids)))
