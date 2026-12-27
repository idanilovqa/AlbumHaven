"""Each local artist's, album's and track's plays on Last.fm and a score from 0 to 100, stored ready to read by key.

All pages of one artist are added up. A song's plays go to every local copy of the same recording; plays of a title
that fits several different local recordings are divided by estimate. An album has its own Last.fm count, or the sum
of its songs when Last.fm lists none. Refreshing one page recalculates only the local items linked to it."""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from music_app.services import lastfm_history_store as history_store
from music_app.services.scrobble_matching import (
    LocalSong, PlayMatcher, _song_title_key, _whole_shares, without_bonus_discs)
from music_app.services.song_names import album_key, title_key

# The plays that score 100, per kind. Fixed and versioned, so a new count never rescales the library.
SCORE_VERSION = 1
SCORE_REFERENCE = {"artist": 500_000_000, "album": 50_000_000, "track": 50_000_000}


def score(kind: str, plays: int) -> int:
    return min(100, round(100 * math.log1p(max(0, plays)) / math.log1p(SCORE_REFERENCE[kind])))


@dataclass(frozen=True)
class Plays:
    plays: int
    listeners: int | None = None
    estimated: bool = False


def track_plays(songs: Sequence[LocalSong], track_items: Mapping[str, tuple[int, int | None]],
                album_items: Mapping[str, int], own_plays: Mapping[int, int],
                matcher: PlayMatcher | None = None) -> dict[int, Plays]:
    """The songs' plays from the artist's track items (title key to plays and listeners, all pages added up).

    `album_items` (album key to plays) and `own_plays` (the listeners' own plays per song) decide how a title that
    several different recordings share is divided: by the own plays, else by the albums' plays, and equally only
    when neither is known."""
    matcher = matcher or PlayMatcher(songs)
    by_title: dict[str, dict[int, LocalSong]] = defaultdict(dict)
    for song in songs:
        for key in dict.fromkeys((_song_title_key(song), title_key(song.tag_title or song.title))):
            by_title[key][song.id] = song
    found: dict[int, Plays] = {}
    for key, (plays, listeners) in track_items.items():
        copies: dict[int, list[LocalSong]] = defaultdict(list)
        for song in without_bonus_discs(by_title.get(key, {}).values()):
            copies[matcher.recording(song.id)].append(song)
        if not copies:
            continue
        if len(copies) == 1:
            shares, estimated = {recording: plays for recording in copies}, False
        else:
            weights = {recording: sum(own_plays.get(song.id, 0) for song in group) for recording, group in copies.items()}
            if not any(weights.values()):
                weights = {recording: max(album_items.get(album_key(song.album), 0) for song in group)
                           for recording, group in copies.items()}
            shares, estimated = _whole_shares(plays, weights), True
        for recording, group in copies.items():
            for song in group:
                earlier = found.get(song.id)
                found[song.id] = Plays(
                    shares[recording] + (earlier.plays if earlier else 0),
                    max(filter(None, (listeners, earlier.listeners if earlier else None)), default=None),
                    estimated or bool(earlier and earlier.estimated))
    return found


def recalculate_page(connection: Any, page_id: int) -> None:
    """Recalculates the local artists a page belongs to (none for a remote-only page)."""
    from music_app.services import lastfm_catalogue_store as store

    for artist_id in store.linked_artists(connection, page_id):
        recalculate_artist(connection, artist_id)


def recalculate_artist(connection: Any, artist_id: int) -> None:
    """The artist's own numbers, its songs' and its albums', from the pages linked to it (reads by the artist)."""
    from music_app.services import lastfm_catalogue_store as store

    artist = connection.execute(
        "select id, library_id from library.local_artists where id = %s", (artist_id,)).fetchone()
    if artist is None:
        return
    items = connection.execute(
        """select item.kind, item.name_key, sum(item.plays)::bigint as plays, max(item.listeners) as listeners
           from integration.lastfm_artist_page_links link
           join integration.lastfm_page_items item on item.page_id = link.page_id
           where link.artist_id = %s group by item.kind, item.name_key""", (artist_id,)).fetchall()
    track_items = {row["name_key"]: (row["plays"], row["listeners"]) for row in items if row["kind"] == "track"}
    album_items = {row["name_key"]: row["plays"] for row in items if row["kind"] == "album"}
    songs, song_artists = history_store.read_songs(connection, artist["library_id"], [artist_id])
    mine = [song for song in songs if song_artists[song.id] == artist_id]
    own = Counter()
    for row in connection.execute(
            """select track_id, sum(plays + estimated) as plays from integration.lastfm_track_plays
               where track_id = any(%s) group by track_id""", ([song.id for song in mine],)).fetchall():
        own[row["track_id"]] = int(row["plays"])
    matcher = PlayMatcher(mine)
    history_store.want_fingerprints(connection, matcher.songs_to_compare())
    _store(connection, "track", [song.id for song in mine],
           track_plays(mine, track_items, album_items, own, matcher))

    albums = {row["id"]: row for row in connection.execute(
        """select id, title, artist_id from library.local_albums
           where artist_id = %s or id = any(%s)
              or id = any(array(select album_id from integration.lastfm_play_transfers where to_artist_id = %s))
              or id = any(array(
                -- Filed under another artist, but this one's on MusicBrainz's word.
                select album.id from library.local_artist_musicbrainz_matches match
                join library.local_album_artist_identities identity
                  on identity.artist_mbid = match.artist_mbid and identity.library_id = match.library_id
                join library.local_albums album
                  on album.library_id = identity.library_id and album.album_key = identity.album_key
                where match.local_artist_id = %s and match.library_id = %s and match.state = 'matched'))""",
        (artist_id, sorted({song.album_id for song in mine if song.album_id is not None}), artist_id,
         artist_id, artist["library_id"])).fetchall()}
    owners = {**{album_id: album["artist_id"] for album_id, album in albums.items()},
              **store.musicbrainz_owners(connection, list(albums))}
    moved = moved_albums(artist_id, {album_id: album_key(album["title"]) for album_id, album in albums.items()},
                         owners, album_items)
    before = connection.execute(
        "delete from integration.lastfm_play_transfers where from_artist_id = %s returning album_id, to_artist_id",
        (artist_id,)).fetchall()
    connection.execute(
        """insert into integration.lastfm_play_transfers (from_artist_id, album_id, to_artist_id, plays, counted)
           select %s, album_id, to_artist_id, plays, counted
           from unnest(%s::bigint[], %s::bigint[], %s::bigint[], %s::boolean[])
             as sent(album_id, to_artist_id, plays, counted)""",
        (artist_id, list(moved), [move.to_id for move in moved.values()], [move.plays for move in moved.values()],
         [move.counted for move in moved.values()]))
    changed = sorted({*albums, *(row["album_id"] for row in before)})
    owners = store.musicbrainz_owners(connection, changed)
    for album_id in changed:
        _recalculate_album(connection, album_id, owners.get(album_id))
    for other_id in sorted({artist_id, *(move.to_id for move in moved.values()),
                            *(row["to_artist_id"] for row in before)}):
        _recalculate_artist_total(connection, other_id)


@dataclass(frozen=True)
class Move:
    to_id: int
    plays: int
    counted: bool


def moved_albums(artist_id: int, titles: Mapping[int, str], owners: Mapping[int, int | None],
                 album_items: Mapping[str, int]) -> dict[int, Move]:
    """The albums Last.fm lists on this artist's pages that belong to another artist: their plays move there.

    `titles` are the albums' keys and `owners` whose they are: MusicBrainz's word, else the library's. A title moves
    only when it has one owner and that is not this artist; when this artist has an album of the title too, or two
    others do, nothing moves. Copies of one album each show the plays, and only the first counts for the artists."""
    by_title: dict[str, list[int]] = defaultdict(list)
    for album_id, key in titles.items():
        if key in album_items and owners.get(album_id) is not None:
            by_title[key].append(album_id)
    moved: dict[int, Move] = {}
    for key, album_ids in by_title.items():
        to_ids = {owners[album_id] for album_id in album_ids}
        if len(to_ids) == 1 and artist_id not in to_ids:
            for album_id in album_ids:
                moved[album_id] = Move(*to_ids, album_items[key], counted=album_id == min(album_ids))
    return moved


def _recalculate_album(connection: Any, album_id: int, owner_id: int | None) -> None:
    """`owner_id`: the artist it belongs to on MusicBrainz's word, when the library files it elsewhere."""
    album = connection.execute(
        "select id, title, artist_id from library.local_albums where id = %s", (album_id,)).fetchone()
    if album is None:
        connection.execute(
            "delete from integration.lastfm_popularity where kind = 'album' and local_id = %s", (album_id,))
        return
    listed = connection.execute(
        """select sum(item.plays)::bigint as plays, max(item.listeners) as listeners
           from integration.lastfm_artist_page_links link
           join integration.lastfm_page_items item on item.page_id = link.page_id
           where link.artist_id = %s and item.kind = 'album' and item.name_key = %s""",
        (owner_id or album["artist_id"], album_key(album["title"]))).fetchone()
    moved = connection.execute(
        "select sum(plays)::bigint as plays from integration.lastfm_play_transfers where album_id = %s",
        (album_id,)).fetchone()["plays"]
    if listed["plays"] is not None or moved is not None:
        found = Plays((listed["plays"] or 0) + (moved or 0), listed["listeners"])
    else:
        # Last.fm has no page for the album: its songs' plays, counted here.
        songs = connection.execute(
            """select sum(popularity.plays)::bigint as plays from library.local_tracks track
               join integration.lastfm_popularity popularity
                 on popularity.kind = 'track' and popularity.local_id = track.id
               where track.album_id = %s""", (album_id,)).fetchone()["plays"]
        found = Plays(songs, estimated=True) if songs else None
    _store(connection, "album", [album_id], {album_id: found} if found else {})


def _recalculate_artist_total(connection: Any, artist_id: int) -> None:
    pages = connection.execute(
        """select sum(page.plays)::bigint as plays, max(page.listeners) as listeners
           from integration.lastfm_artist_page_links link
           join integration.lastfm_artist_pages page on page.id = link.page_id
           where link.artist_id = %s and page.plays is not null""", (artist_id,)).fetchone()
    moves = connection.execute(
        """select coalesce(sum(plays) filter (where to_artist_id = %s and counted), 0)::bigint as gained,
                  coalesce(sum(plays) filter (where from_artist_id = %s and counted), 0)::bigint as given
           from integration.lastfm_play_transfers where to_artist_id = %s or from_artist_id = %s""",
        (artist_id,) * 4).fetchone()
    found = None
    if pages["plays"] is not None or moves["gained"]:
        found = Plays(max(0, (pages["plays"] or 0) + moves["gained"] - moves["given"]), pages["listeners"])
    _store(connection, "artist", [artist_id], {artist_id: found} if found else {})


def _store(connection: Any, kind: str, local_ids: Sequence[int], found: Mapping[int, Plays]) -> None:
    """Stores these items' numbers; an item of `local_ids` with none loses its row (unknown, never zero)."""
    connection.execute(
        "delete from integration.lastfm_popularity where kind = %s and local_id = any(%s) and not (local_id = any(%s))",
        (kind, list(local_ids), list(found)))
    connection.execute(
        """insert into integration.lastfm_popularity (kind, local_id, plays, listeners, estimated, score, score_version)
           select %s, local_id, plays, listeners, estimated, score, %s
           from unnest(%s::bigint[], %s::bigint[], %s::bigint[], %s::boolean[], %s::smallint[])
             as sent(local_id, plays, listeners, estimated, score)
           on conflict (kind, local_id) do update
             set plays = excluded.plays, listeners = excluded.listeners, estimated = excluded.estimated,
                 score = excluded.score, score_version = excluded.score_version, updated_at = now()""",
        (kind, SCORE_VERSION, list(found), [item.plays for item in found.values()],
         [item.listeners for item in found.values()], [item.estimated for item in found.values()],
         [score(kind, item.plays) for item in found.values()]))


def read_popularity(connection: Any, kind: str, local_ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    """The listed items' stored numbers (one read by primary key); items without a row are unknown."""
    rows = connection.execute(
        """select local_id, plays, listeners, estimated, score from integration.lastfm_popularity
           where kind = %s and local_id = any(%s)""", (kind, list(local_ids))).fetchall()
    return {row["local_id"]: row for row in rows}
