"""Postgres rows of the Last.fm history import: plays, the names they were sent under, each song's plays and loves.

Every function runs on the caller's connection and leaves the commit to it."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any

from music_app.services.audio_fingerprint import FINGERPRINT_VERSION
from music_app.services.lastfm import LastfmScrobble
from music_app.services.scrobble_matching import LocalSong, Play, SongPlays
from music_app.services.song_identity import same_album, same_artist
from music_app.services.song_names import GUEST_WORDS, artist_key, main_artist_key, without_guest
from music_app.services.name_repair import repaired_names
from music_app.services.lastfm_track_numbers import track_numbers_sql

_NAME_IDENTITY = "md5({0}artist || chr(31) || {0}title || chr(31) || {0}album || chr(31) || {0}mbid)"
_SONGS_SQL = """
    select t.id, t.album_id, t.artist_id, a.artist_id as album_artist_id, ta.name as artist, aa.name as album_artist,
           t.title, coalesce(a.title, '') as album, t.disc_number, t.track_number,
           t.duration_seconds::float as duration, coalesce(t.mbid::text, '') as mbid, a.release_year,
           case when t.album_id is null then (select files.scan_file_album from library.local_track_files files
             where files.track_id = t.id order by files.id limit 1) end as tag_album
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


# Raise it when the matching rules change: every account's plays are then matched again once, by the app itself.
MATCHING_RULES = 1


def accounts_to_match(connection: Any) -> list[int]:
    """Accounts whose complete history waits for a full match, or was matched by older rules (one row an account)."""
    return [row["account_id"] for row in connection.execute(
        "select account_id from integration.lastfm_import_state where history_complete "
        "and (matched_at is null or matched_rules < %s)", (MATCHING_RULES,)).fetchall()]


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
    # Counted over whole albums: with some artists' songs only, their album would not look shared.
    collections = {row["album_id"] for row in connection.execute(
        """select album_id from library.local_tracks where library_id = %s and album_id = any(%s)
           group by album_id having count(distinct artist_id) > 2""",
        (library_id, list({row["album_id"] for row in rows if row["album_id"]}))).fetchall()}
    fingerprints = read_fingerprints(
        connection, library_id, None if artist_ids is None else [row["id"] for row in rows])
    digests = _read_digests(connection, library_id, None if artist_ids is None else [row["id"] for row in rows])
    folders = _read_folders(connection, library_id, None if artist_ids is None else [row["id"] for row in rows])
    earlier = _read_earlier_names(connection, None if artist_ids is None else [row["id"] for row in rows])
    songs = [LocalSong(
        id=row["id"], album_id=row["album_id"],
        artists=tuple(dict.fromkeys(name for name in (
            row["artist"], row["album_artist"], *(artist for _title, artist in earlier.get(row["id"], ()))) if name)),
        title=row["title"], album=row["album"],
        tag_title=next((title for title, _artist in earlier.get(row["id"], ()) if title != row["title"]), ""), disc=row["disc_number"], number=row["track_number"],
        duration=row["duration"], mbid=row["mbid"], year=row["release_year"],
        tag_album=row["tag_album"] or "",
        collection=row["album_id"] in collections, folder=folders.get(row["id"], ""),
        fingerprint=fingerprints.get(row["id"], b""), sound_hash=digests.get(row["id"], b"")) for row in rows]
    # The song's own artist; its album's only when it has none. Names are tied to this one artist, so a
    # compilation never ties its artists to each other.
    artists = {row["id"]: row["artist_id"] or row["album_artist_id"] for row in rows}
    return songs, artists


def _read_earlier_names(connection: Any, track_ids: Sequence[int] | None) -> dict[int, list[tuple[str, str]]]:
    """The titles and artists these songs, or all songs, had before an edit while they had plays or a public count
    (written by the edit itself), oldest first: the names their numbers were found under."""
    rows = connection.execute(
        "select track_id, title, artist from integration.lastfm_earlier_song_names "
        + ("" if track_ids is None else "where track_id = any(%s) ") + "order by track_id, noted_at",
        () if track_ids is None else (list(track_ids),)).fetchall()
    names: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for row in rows:
        names[row["track_id"]].append((row["title"], row["artist"]))
    return names


def _read_folders(connection: Any, library_id: int, track_ids: Sequence[int] | None) -> dict[int, str]:
    """The name of the folder each of these songs is in, or of every song."""
    only = "" if track_ids is None else "and files.track_id = any(%s)"
    rows = connection.execute(
        f"""select files.track_id, substring(files.private_path from '([^/\\\\]+)[/\\\\][^/\\\\]*$') as folder
            from library.local_track_files files join library.local_tracks tracks on tracks.id = files.track_id
            where tracks.library_id = %s {only} order by files.id desc""",
        (library_id,) if track_ids is None else (library_id, list(track_ids))).fetchall()
    return {row["track_id"]: row["folder"] or "" for row in rows}


def _read_digests(connection: Any, library_id: int, track_ids: Sequence[int] | None) -> dict[int, bytes]:
    """The digests of these songs' audio data, or of every song that has one. A changed file has none until it is
    read again."""
    only = "" if track_ids is None else "and files.track_id = any(%s)"
    rows = connection.execute(
        f"""select files.track_id, sound.sound_hash
            from integration.lastfm_track_fingerprints sound
            join library.local_track_files files on files.id = sound.track_file_id
            join library.local_tracks tracks on tracks.id = files.track_id
            where tracks.library_id = %s and sound.sound_hash <> '' {only} order by files.id desc""",
        (library_id,) if track_ids is None else (library_id, list(track_ids))).fetchall()
    return {row["track_id"]: bytes(row["sound_hash"]) for row in rows}


def read_fingerprints(connection: Any, library_id: int, track_ids: Sequence[int] | None = None) -> dict[int, bytes]:
    """The stored fingerprints of these songs, or of every song that has one (few do: see want_fingerprints). One of
    a file that changed since is left out."""
    only = "" if track_ids is None else "and files.track_id = any(%s)"
    rows = connection.execute(
        f"""select files.track_id, sound.fingerprint
            from integration.lastfm_track_fingerprints sound
            join library.local_track_files files on files.id = sound.track_file_id
            join library.local_tracks tracks on tracks.id = files.track_id
            where tracks.library_id = %s and sound.fingerprint is not null and sound.version = %s {only}
              and (sound.file_size_bytes, sound.modified_at)
                is not distinct from (files.file_size_bytes, files.modified_at)
            order by files.id desc""",
        (library_id, FINGERPRINT_VERSION) if track_ids is None
        else (library_id, FINGERPRINT_VERSION, list(track_ids))).fetchall()
    # A song with two files is its first one.
    return {row["track_id"]: bytes(row["fingerprint"]) for row in rows}


def want_fingerprints(connection: Any, track_ids: Sequence[int]) -> None:
    """Asks for these songs' fingerprints (one keyed upsert); one that is there, or asked for already, stays. The
    background job makes them (lastfm_fingerprints)."""
    if track_ids:
        connection.execute(
            """insert into integration.lastfm_track_fingerprints as sound (track_file_id, version)
               select files.id, %s from library.local_track_files files
               left join integration.lastfm_track_fingerprints held on held.track_file_id = files.id
               -- Only those to change: a conflicting row is locked though it stays as it is.
               where files.track_id = any(%s) and held.version is distinct from %s order by files.id
               on conflict (track_file_id) do update
                 set version = excluded.version, fingerprint = null, attempts = 0, last_error = null, due_at = now()
                 where sound.version <> excluded.version""", (FINGERPRINT_VERSION, list(track_ids), FINGERPRINT_VERSION))


def read_plays(connection: Any, account_id: int, artist_keys: Sequence[str] | None = None,
               ) -> list[tuple[int | None, Play]]:
    """Plays in the order they were heard, each with its name row's id: all of them, or some artists'. Between some
    artists' plays stands each other play right before or after one, without id and names: how long a song was
    heard, and which songs were played one after another, show only with those."""
    only = "" if artist_keys is None else "and names.artist_key = any(%s)"
    rows = connection.execute(
        f"""select plays.played_at, plays.name_id, names.artist, names.title, names.album, names.mbid
            from integration.lastfm_play_names names
            join integration.lastfm_plays plays on plays.name_id = names.id
            where names.account_id = %s {only}
            order by plays.played_at, plays.name_id""",
        (account_id,) if artist_keys is None else (account_id, list(artist_keys))).fetchall()
    plays = {(row["played_at"], row["name_id"]):
             (row["name_id"], Play(row["played_at"], row["artist"], row["title"], row["album"], row["mbid"]))
             for row in rows}
    if artist_keys is None:
        return list(plays.values())
    beside = connection.execute(
        """select distinct beside.played_at, beside.name_id
           from unnest(%(times)s::bigint[], %(names)s::bigint[]) as own(played_at, name_id)
           cross join lateral (
             (select played_at, name_id from integration.lastfm_plays
              where account_id = %(account)s and (played_at, name_id) > (own.played_at, own.name_id)
              order by played_at, name_id limit 1)
             union all
             (select played_at, name_id from integration.lastfm_plays
              where account_id = %(account)s and (played_at, name_id) < (own.played_at, own.name_id)
              order by played_at desc, name_id desc limit 1)) beside""",
        {"account": account_id, "times": [played_at for played_at, _name_id in plays],
         "names": [name_id for _played_at, name_id in plays]}).fetchall()
    for row in beside:
        plays.setdefault((row["played_at"], row["name_id"]), (None, Play(row["played_at"], "", "")))
    return [plays[place] for place in sorted(plays)]


def unmatched_artist_keys(connection: Any, account_id: int) -> list[str]:
    """The artists of plays that were stored and not matched yet."""
    rows = connection.execute(
        """select distinct names.artist_key
           from integration.lastfm_plays plays
           join integration.lastfm_play_names names on names.id = plays.name_id
           where plays.account_id = %s and plays.evidence is null""", (account_id,)).fetchall()
    return [row["artist_key"] for row in rows]


def credited_elsewhere(connection: Any, account_id: int, library_id: int,
                       added_artist_ids: Sequence[int]) -> tuple[list[str], list[int]]:
    """Names and library artists to match beside the ones a new play or song names, because Last.fm credits the
    song to someone else: the artists whose songs new plays can be, and the names whose plays new songs can be."""
    sent = connection.execute(
        """select distinct names.artist, names.artist_key, names.title, names.album
           from integration.lastfm_plays plays join integration.lastfm_play_names names on names.id = plays.name_id
           where plays.account_id = %s and plays.evidence is null""", (account_id,)).fetchall()
    # "Band feat. Guest" is looked for among the band's songs too, and a title also without its guest.
    guest_names = {main for row in sent if (main := main_artist_key(row["artist_key"]))}
    titles = {row["title"]: without_guest(row["title"]) for row in sent}
    of_new_plays = connection.execute(
        """select distinct sent.title, artists.id, artists.name, albums.title as album
           from unnest(%s::text[]) as sent(title)
           join library.local_tracks tracks
             on md5(library.title_fold(tracks.title)) = md5(library.title_fold(sent.title)) and tracks.library_id = %s
           left join library.local_albums albums on albums.id = tracks.album_id
           join library.local_artists artists on artists.id = coalesce(tracks.artist_id, albums.artist_id)""",
        (sorted({*titles, *titles.values()}), library_id)).fetchall() if sent else []
    held: dict[str, list[dict[str, Any]]] = {}
    for row in of_new_plays:
        held.setdefault(row["title"], []).append(row)
    of_new_songs = connection.execute(
        """select distinct names.artist, names.artist_key, names.album as sent_album, artists.name, albums.title as album
           from library.local_tracks tracks
           left join library.local_albums albums on albums.id = tracks.album_id
           join library.local_artists artists on artists.id = coalesce(tracks.artist_id, albums.artist_id)
           join integration.lastfm_play_names names
             on names.account_id = %s and md5(library.title_fold(names.title)) = md5(library.title_fold(tracks.title))
           where tracks.library_id = %s and (tracks.artist_id = any(%s) or albums.artist_id = any(%s))""",
        (account_id, library_id, list(added_artist_ids), list(added_artist_ids))).fetchall() if added_artist_ids else []
    if added_artist_ids:
        added = connection.execute(
            "select name from library.local_artists where id = any(%s)", (list(added_artist_ids),)).fetchall()
        guest_names.update(row["artist_key"] for row in connection.execute(
            """select distinct names.artist_key from unnest(%s::text[]) as named(beginning)
               join integration.lastfm_play_names names on names.account_id = %s
                 and names.artist_key > named.beginning and names.artist_key < named.beginning || chr(1114111)""",
            ([f"{artist_key(row['name'])} {word} " for row in added for word in GUEST_WORDS], account_id)).fetchall())
    return (sorted({row["artist_key"] for row in of_new_songs
                    if _can_be(row["artist"], row["sent_album"], row["name"], row["album"])} | guest_names),
            sorted({song["id"] for row in sent for title in {row["title"], titles[row["title"]]}
                    for song in held.get(title, ())
                    if _can_be(row["artist"], row["album"], song["name"], song["album"])}))


def _can_be(artist: str, album: str, held_artist: str, held_album: str | None) -> bool:
    return same_artist(artist, held_artist) or bool(album and held_album) and same_album(album, held_album)


def plays_settled_by_foobar(connection: Any, account_id: int) -> dict[tuple[int, int], int]:
    """Plays the history left undecided that a foobar2000 play settled, as (played_at, name_id) -> song. The
    foobar import writes them (evidence 'foobar'); the matcher keeps them."""
    rows = connection.execute(
        """select played_at, name_id, track_id from integration.lastfm_plays
           where account_id = %s and evidence = 'foobar' and track_id is not null""", (account_id,)).fetchall()
    return {(row["played_at"], row["name_id"]): row["track_id"] for row in rows}


def lock_matching(connection: Any, account_id: int) -> None:
    """Holds off every other matching of the account's plays until the caller commits."""
    connection.execute("select pg_advisory_xact_lock(hashtextextended('lastfm.match:' || %s::text, 0))", (account_id,))


def write_matches(connection: Any, account_id: int,
                  matches: Iterable[tuple[int, int, int | None, str]]) -> None:
    """Sets each play's song and evidence, and adds to the account's listening time what the changed plays' songs
    last now, less what they lasted before. A match is (played_at, name_id, track_id, evidence)."""
    columns = list(zip(*matches)) or [[], [], [], []]
    connection.execute(
        """with changed as materialized (
             select plays.played_at, plays.name_id, plays.track_id as earlier_track_id, sent.track_id, sent.evidence
             from unnest(%s::bigint[], %s::bigint[], %s::bigint[], %s::text[])
               as sent(played_at, name_id, track_id, evidence)
             join integration.lastfm_plays plays
               on plays.account_id = %s and plays.played_at = sent.played_at and plays.name_id = sent.name_id
             where (plays.track_id, plays.evidence) is distinct from (sent.track_id, sent.evidence)),
           written as (
             update integration.lastfm_plays plays set track_id = changed.track_id, evidence = changed.evidence
             from changed
             where plays.account_id = %s and plays.played_at = changed.played_at and plays.name_id = changed.name_id)
           update integration.lastfm_import_state state
           set listened_seconds = state.listened_seconds + moved.seconds
           from (select coalesce(sum(coalesce(now_on.duration_seconds, 0) - coalesce(earlier.duration_seconds, 0)), 0)
                          as seconds
                 from changed
                 left join library.local_tracks earlier on earlier.id = changed.earlier_track_id
                 left join library.local_tracks now_on on now_on.id = changed.track_id
                 where changed.track_id is distinct from changed.earlier_track_id) moved
           where state.account_id = %s and state.listened_seconds is not null""",
        (*(list(column) for column in columns), account_id, account_id, account_id))


def unscrobbled_seconds(connection: Any, account_id: int, library_id: int) -> float:
    """How long the account listened here to plays too short to scrobble: Last.fm never heard of them. Read by the
    account's rows of the listening history, as the playback statistics beside it are."""
    return float(connection.execute(
        """select coalesce(sum(measured_listened_seconds), 0) as seconds from integration.listen_history
           where account_id = %s and library_id = %s and measurement_version = 'rendered-pcm-v1' and finalized
             and metadata->'source_payload'->>'scrobble_eligible' is distinct from 'true'""",
        (account_id, library_id)).fetchone()["seconds"])


def count_listened(connection: Any, account_id: int) -> None:
    """Adds up what the account's placed plays lasted. Once per account and at a run that matches every play;
    between those, write_matches keeps the sum."""
    connection.execute(
        """update integration.lastfm_import_state state set listened_seconds = (
             select coalesce(sum(tracks.duration_seconds), 0) from integration.lastfm_plays plays
             join library.local_tracks tracks on tracks.id = plays.track_id
             where plays.account_id = state.account_id)
           where state.account_id = %s""", (account_id,))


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
    """These songs' plays for an account whose history is imported, by file path: the plays, whether part of
    them is an estimate and, for a song whose love Last.fm no longer lists, the day that was found (see
    track_numbers_sql). Empty for an account without a counted import; its songs keep Album Haven's own count."""
    return {path: (numbers["plays"], numbers["estimated"],
                   numbers["love_removed_on"] and date.fromisoformat(numbers["love_removed_on"]))
            for path, numbers in read_track_numbers(connection, account_id, library_id, track_refs).items()
            if "plays" in numbers}


def read_track_numbers(connection: Any, account_id: int, library_id: int,
                       track_refs: Sequence[str]) -> dict[str, dict[str, Any]]:
    """These songs' Last.fm numbers by file path (track_numbers_sql), in one read by the songs' keys. A song
    with none is left out."""
    rows = connection.execute(
        f"""select f.private_path, {track_numbers_sql("t.id", "%s::bigint")} as numbers
            from library.local_track_files f
            join library.local_tracks t on t.id = f.track_id and t.library_id = %s
            where f.private_path = any(%s)""", (account_id, library_id, list(track_refs))).fetchall()
    return {row["private_path"]: row["numbers"] for row in rows if row["numbers"]}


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
    """The artists (id and name) of songs the library gained after `since`, and those whose songs, albums or
    name were edited after it (integration.lastfm_changed_artists, which the edit itself writes)."""
    rows = connection.execute(
        """select distinct artists.id, artists.name
           from library.local_tracks tracks
           left join library.local_albums albums on albums.id = tracks.album_id
           join library.local_artists artists on artists.id = coalesce(tracks.artist_id, albums.artist_id)
           where tracks.first_seen_at > %s and tracks.library_id = %s
           union
           select artists.id, artists.name
           from integration.lastfm_changed_artists changed
           join library.local_artists artists on artists.id = changed.artist_id
           where changed.library_id = %s and changed.changed_at > %s""",
        (since, library_id, library_id, since)).fetchall()
    return [(row["id"], row["name"]) for row in rows]


def add_loves(connection: Any, account_id: int, loves: Sequence[LastfmScrobble]) -> list[int]:
    """Stores loves Last.fm lists; one listed again is no longer removed. Says which came back so."""
    returned = [row["id"] for row in connection.execute(
        """select loves.id from unnest(%s::text[], %s::text[]) as sent(artist, title)
           join integration.lastfm_loves loves
             on md5(loves.artist || chr(31) || loves.title) = md5(sent.artist || chr(31) || sent.title)
           where loves.account_id = %s and loves.removed_at is not null""",
        ([love.artist for love in loves], [love.track for love in loves], account_id))]
    connection.execute(
        """insert into integration.lastfm_loves (account_id, artist, title, artist_key, loved_at, listed_at)
           select distinct on (artist, title) %s, artist, title, artist_key, loved_at, now()
           from unnest(%s::text[], %s::text[], %s::text[], %s::bigint[]) as sent(artist, title, artist_key, loved_at)
           on conflict (account_id, md5(artist || chr(31) || title))
           do update set seen_at = now(), removed_at = null, listed_at = now()""",
        (account_id, [love.artist for love in loves], [love.track for love in loves],
         [sent_artist_key(love.artist) for love in loves], [love.timestamp for love in loves]))
    return returned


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


def announce_loves(connection: Any, account_id: int, love_ids: Sequence[int]) -> None:
    """Tells the account's open pages, once this transaction commits, that the hearts of these loves' songs changed."""
    if love_ids:
        connection.execute(
            """select library.note_change(null, %s, 'track_preferences', 'track_refs', array_agg(distinct files.private_path))
               from integration.lastfm_love_tracks ties
               join library.local_track_files files on files.track_id = ties.track_id
               where ties.love_id = any(%s) having count(*) > 0""", (account_id, list(love_ids)))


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


def add_love_tracks(connection: Any, ties: Sequence[tuple[int, int, bool]]) -> None:
    """Ties loves to the songs they mark: (love, song, whether it marks several recordings). A tie that exists
    keeps what the user did with it."""
    love_ids, track_ids, shared = zip(*ties) if ties else ((), (), ())
    connection.execute(
        """insert into integration.lastfm_love_tracks as ties (love_id, track_id, shared)
           select * from unnest(%s::bigint[], %s::bigint[], %s::boolean[])
           on conflict (love_id, track_id) do update set shared = excluded.shared
             where ties.shared is distinct from excluded.shared""",
        (list(love_ids), list(track_ids), list(shared)))
