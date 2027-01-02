"""Plays that Last.fm lists on one artist's page for an album another artist released: "Owen Example" for an album by "Owen
Example & The Others". They count for the album, its songs and the artist who released it, and no longer for the page's
own artist. The library, and MusicBrainz where it knows better, say whose an album is.

A title alone proves nothing: artists share titles, and a tribute has the original's songs. The page's artist must be
connected with the album's, or list the album less than the album's own artist does and under no MusicBrainz id of its
own; and the page must list the album's songs."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from psycopg.types.json import Jsonb

from music_app.services.scrobble_matching import whole_shares
from music_app.services.song_identity import same_artist, song_name, telling_words
from music_app.services.song_names import album_key, artist_key, title_key

# The part of an album's songs that a page listing the album lists too.
LISTED_PART = 0.5
LEAST_SONGS = 2
# A connected artist's page may leave out the songs (it holds the 600 most played) when the title has so many words.
SURE_TITLE_WORDS = 3
# Of the entries of one title, so many are looked at, the most played first.
ENTRIES_A_TITLE = 200
# Albums settled at once: an artist of thousands of compilations is taken in parts.
ALBUMS_AT_ONCE = 100


@dataclass(frozen=True)
class Album:
    """An album of the artist: its songs' keys, and those of them the artist plays (not a guest or another act)."""

    title: str
    key: str
    songs: frozenset[str]
    own_songs: frozenset[str]


@dataclass(frozen=True)
class Listing:
    """Another artist's page that lists an album of this title: the album's plays there, and those of its songs."""

    page_id: int
    artist: str
    plays: int
    songs: Mapping[str, int]
    mbids: frozenset[str] = frozenset()
    # The library's artist family joins the two, or the page's artist plays on an album of the title: a song on a
    # compilation says nothing of an album of that name of its own.
    related: bool = False
    # The library files this very album under the page's artist, or has that artist play most of it.
    sure: bool = False
    # Songs of these titles the page's artist has on other albums here.
    elsewhere: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class Stray:
    page_id: int
    album_key: str
    plays: int
    songs: Mapping[str, int]
    # The page's artist is connected with the album's; and what the album's artist has of it on pages of its own.
    connected: bool = False
    own_plays: int = 0
    # What the page lists of those songs in all.
    listed: Mapping[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        """What leaves the page's artist: the album's plays, or its songs' when more of those were sent without it."""
        return max(self.plays, sum(self.songs.values()))


def connected(left: str, right: str) -> bool:
    """Whether one artist's name is part of the other's ("Owen Example", "The Owen Example Band"; a joint credit)."""
    words = sorted((artist_key(left).split(), artist_key(right).split()), key=len)
    whole = len(words[0]) > 1 and f" {' '.join(words[0])} " in f" {' '.join(words[1])} "
    return whole or same_artist(left, right)


def stray(album: Album, artist: str, own_plays: int, own_mbids: Collection[str], listing: Listing) -> Stray | None:
    """The album's plays on that page when they are this artist's; None when they may be another album's."""
    near = listing.sure or listing.related or connected(artist, listing.artist)
    if not near and (listing.plays >= own_plays or listing.mbids - set(own_mbids)):
        return None
    found = {key: plays for key, plays in listing.songs.items() if key in album.songs}
    if not (listing.sure
            or len(found) >= max(1, min(LEAST_SONGS, len(album.songs)), LISTED_PART * len(album.songs))
            or near and len(telling_words(album.title)) >= SURE_TITLE_WORDS):
        return None
    # A song has no more plays on an album than the album. A title the page's artist has on another album too is
    # divided: the album's part is what one of its songs has on average. A name every album has ("Intro") tells nothing.
    each = listing.plays // max(1, len(album.songs))
    songs = {key: min(plays, each if key in listing.elsewhere else listing.plays)
             for key, plays in found.items() if key in album.own_songs and song_name(key)}
    songs = {key: plays for key, plays in songs.items() if plays}
    return Stray(listing.page_id, album.key, listing.plays, songs, connected=near, own_plays=own_plays,
                 listed={key: found[key] for key in songs})


def settle_strays(connection: Any, artist_id: int, library_id: int,
                  albums: Mapping[int, tuple[str, str]]) -> tuple[set[int], set[int]]:
    """Stores the strays of this artist's albums (id -> title and key) as the pages list them now. Returns the library's
    artists whose pages gave or got back plays, and those that had plays which are now this artist's."""
    name = connection.execute("select name from library.local_artists where id = %s", (artist_id,)).fetchone()["name"]
    # The editions of one album stay together.
    ordered = sorted(albums, key=lambda album_id: (albums[album_id][1], album_id))
    keys = list(dict.fromkeys(albums[album_id][1] for album_id in ordered))
    strays = []
    for start in range(0, len(keys), ALBUMS_AT_ONCE):
        part = set(keys[start:start + ALBUMS_AT_ONCE])
        strays += _find(connection, artist_id, library_id, name, {
            album_id: albums[album_id] for album_id in ordered if albums[album_id][1] in part})
    before = connection.execute(
        "delete from integration.lastfm_strays where to_artist_id = %s returning page_id", (artist_id,)).fetchall()
    better = "(sent.connected, sent.own_plays, -%(artist)s) > (held.connected, held.own_plays, -held.to_artist_id)"
    sent = {"artist": artist_id, "library": library_id, "strays": Jsonb([{
        "page_id": item.page_id, "album_key": item.album_key, "plays": item.plays,
        "songs": {key: (plays, item.listed[key]) for key, plays in item.songs.items()}, "connected": item.connected, "own_plays": item.own_plays} for item in strays])}
    rows = """jsonb_to_recordset(%(strays)s) as sent(page_id bigint, album_key text, plays bigint, songs jsonb, connected boolean, own_plays bigint)"""
    beaten = {row["to_artist_id"] for row in connection.execute(
        f"""delete from integration.lastfm_strays held using {rows}
            where held.page_id = sent.page_id and held.library_id = %(library)s and held.album_key = sent.album_key
              and {better} returning held.to_artist_id""", sent).fetchall()}
    connection.execute(
        f"""insert into integration.lastfm_strays
              (page_id, library_id, album_key, to_artist_id, plays, songs, connected, own_plays)
            select page_id, %(library)s, album_key, %(artist)s, plays, songs, connected, own_plays from {rows}
            on conflict do nothing""", sent)
    # The pages' own artists, and those that share a song of the page.
    return {row["artist_id"] for row in connection.execute(
        """select link.artist_id from integration.lastfm_artist_page_links link
           join library.local_artists artist on artist.id = link.artist_id and artist.library_id = %(library)s
           where link.page_id = any(%(pages)s)
           union select to_artist_id from integration.lastfm_strays
           where page_id = any(%(pages)s) and library_id = %(library)s""",
        {"library": library_id, "pages": sorted({
            *(row["page_id"] for row in before), *(item.page_id for item in strays)})}).fetchall()} - {artist_id}, beaten


def moved_plays(connection: Any, artist_id: int, library_id: int) -> tuple[list[Stray], list[Stray]]:
    """The strays this artist gets, and those its own pages give to others (reads by its pages)."""
    pages: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
    for row in connection.execute(
            """select page_id, album_key, plays, songs, to_artist_id = %(id)s as gained,
                      exists (select 1 from integration.lastfm_artist_page_links link
                              where link.page_id = strays.page_id and link.artist_id = %(id)s) as own_page
               from integration.lastfm_strays strays
               where library_id = %(library)s and page_id = any(array(
                 select page_id from integration.lastfm_artist_page_links where artist_id = %(id)s
                 union select page_id from integration.lastfm_strays
                 where to_artist_id = %(id)s and library_id = %(library)s))
               order by page_id, album_key""", {"id": artist_id, "library": library_id}).fetchall():
        pages[row["page_id"]].append(row)
    gained, given = [], []
    for rows in pages.values():
        for row, songs in zip(rows, divided([row["songs"] for row in rows])):
            if row["gained"] or row["own_page"]:
                (gained if row["gained"] else given).append(Stray(row["page_id"], row["album_key"], row["plays"], songs))
    return gained, given


def divided(albums: Sequence[Mapping[str, Sequence[int]]]) -> list[dict[str, int]]:
    """The songs' plays of each album of one page (key -> what may be the album's, what the page lists): where several
    albums have a song, they get no more of it together than the page lists."""
    parts: list[dict[str, int]] = [{} for _album in albums]
    for key in sorted({key for album in albums for key in album}):
        claims = {number: album[key][0] for number, album in enumerate(albums) if key in album}
        listed = max(album[key][1] for album in albums if key in album)
        for number, plays in (claims if sum(claims.values()) <= listed else whole_shares(listed, claims)).items():
            parts[number][key] = plays
    return parts


def apply_strays(strays: tuple[Sequence[Stray], Sequence[Stray]], tracks: dict[str, tuple[int, int | None]],
                 albums: dict[str, int]) -> None:
    """Adds what the artist gets to its track and album counts, and takes the songs of others' albums out of what its
    pages list. A song left with none keeps its entry, and is looked up by itself."""
    gained, given = strays
    for item in gained:
        albums[item.album_key] = albums.get(item.album_key, 0) + item.plays
        for key, plays in item.songs.items():
            count, listeners = tracks.get(key, (0, None))
            tracks[key] = (count + plays, listeners)
    for item in given:
        for key, plays in item.songs.items():
            if key in tracks:
                count, listeners = tracks[key]
                tracks[key] = (max(0, count - plays), listeners)


def _find(connection: Any, artist_id: int, library_id: int, name: str,
          titles: Mapping[int, tuple[str, str]]) -> list[Stray]:
    ids = {"artist": artist_id, "albums": list(titles)}
    songs: dict[int, set[tuple[str, int | None]]] = defaultdict(set)
    for row in connection.execute("select album_id, artist_id, title from library.local_tracks where album_id = any(%s)",
                                  (ids["albums"],)).fetchall():
        songs[row["album_id"]].add((title_key(row["title"]), row["artist_id"]))
    # The editions of one album are one: Last.fm lists its plays once.
    albums: dict[str, Album] = {}
    players: dict[str, set[int]] = defaultdict(set)
    filed: dict[str, set[int]] = defaultdict(set)
    for album_id, (title, key) in titles.items():
        if not key:
            continue
        held = albums.get(key) or Album(title, key, frozenset(), frozenset())
        albums[key] = Album(held.title, key, held.songs | {song for song, _by in songs[album_id]},
                            held.own_songs | {song for song, by in songs[album_id] if by in (None, artist_id)})
        of_players = Counter(by for _song, by in songs[album_id] if by not in (None, artist_id))
        players[key] |= of_players.keys()
        filed[key] |= {by for by, played in of_players.items() if played >= LISTED_PART * len(songs[album_id])}
    for row in connection.execute("select id, artist_id from library.local_albums where id = any(%s)"
                                  " and artist_id <> %s", (ids["albums"], artist_id)).fetchall():
        filed[titles[row["id"]][1]].add(row["artist_id"])

    # A name in other capitals is the same Last.fm page: one of them counts, a local artist's first.
    rows = connection.execute(
        """select distinct on (listed.key, library.title_fold(listed.name)) listed.*
           from (select asked.key, page.id as page_id, page.name, sum(entry.plays)::bigint as plays,
                        array_remove(array_agg(entry.mbid::text), null) as mbids,
                        array(select link.artist_id from integration.lastfm_artist_page_links link
                              join library.local_artists artist on artist.id = link.artist_id
                              where link.page_id = page.id and artist.library_id = %(library)s) as artists
                 from unnest(%(keys)s::text[]) as asked(key)
                 cross join lateral (
                   select page_id, plays, mbid from integration.lastfm_page_items
                   where kind = 'album' and name_key = asked.key order by plays desc limit %(most)s) entry
                 join integration.lastfm_artist_pages page on page.id = entry.page_id and not page.missing
                 group by asked.key, page.id) listed
           order by listed.key, library.title_fold(listed.name), %(artist)s = any(listed.artists) desc,
                    cardinality(listed.artists) > 0 desc, listed.plays desc, listed.page_id""",
        {"keys": sorted(albums), "most": ENTRIES_A_TITLE, "artist": artist_id, "library": library_id}).fetchall()
    own, own_mbids = defaultdict(int), defaultdict(set)
    for row in rows:
        if artist_id in row["artists"]:
            own[row["key"]] += row["plays"]
            own_mbids[row["key"]].update(row["mbids"])
    others = [row for row in rows if artist_id not in row["artists"]]
    if not others:
        return []
    family = {row["id"] for row in connection.execute(
        """select related_artist_id as id from library.local_artist_family_links_current where artist_id = %(artist)s
           union select artist_id from library.local_artist_family_links_current where related_artist_id = %(artist)s""",
        ids).fetchall()}
    their_albums, their_songs = _titles_elsewhere(
        connection, sorted({by for row in others for by in row["artists"]}), ids["albums"])

    def has_album(row: Mapping[str, Any]) -> bool:
        return any(row["key"] in their_albums[by] for by in row["artists"])

    holders: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for row in others:
        if has_album(row):
            holders[row["key"]].append((row["name"], row["plays"]))
    # Two artists here have the album: the page's plays go to the one heard more with it.
    asked = [row for row in others if not has_album(row) and not any(
        plays > own[row["key"]] and connected(holder, row["name"]) for holder, plays in holders[row["key"]])]
    listed: dict[int, dict[str, int]] = defaultdict(dict)
    pairs = sorted({(row["page_id"], song) for row in asked for song in albums[row["key"]].songs})
    for row in connection.execute(
            """select asked.page_id, asked.key, found.plays
               from unnest(%s::bigint[], %s::text[]) as asked(page_id, key)
               cross join lateral (
                 select sum(plays)::bigint as plays from integration.lastfm_page_items
                 where page_id = asked.page_id and kind = 'track' and name_key = asked.key) found
               where found.plays is not null""",
            ([page_id for page_id, _key in pairs], [key for _page_id, key in pairs])).fetchall():
        listed[row["page_id"]][row["key"]] = row["plays"]
    found = (stray(albums[row["key"]], name, own[row["key"]], own_mbids[row["key"]], Listing(
        row["page_id"], row["name"], row["plays"], listed[row["page_id"]], frozenset(row["mbids"]),
        related=bool((family | players[row["key"]]).intersection(row["artists"])),
        sure=bool(filed[row["key"]].intersection(row["artists"])),
        elsewhere=frozenset().union(*(their_songs[by] for by in row["artists"])))) for row in asked)
    return [item for item in found if item]


def _titles_elsewhere(connection: Any, artist_ids: Sequence[int], ours: Sequence[int],
                      ) -> tuple[dict[int, set[str]], dict[int, set[str]]]:
    """The keys of these artists' albums and songs in the library, without the albums `ours`."""
    albums: dict[int, set[str]] = defaultdict(set)
    songs: dict[int, set[str]] = defaultdict(set)
    for row in connection.execute(
            """select artist_id, title from library.local_albums
               where artist_id = any(%s) and not (id = any(%s))""", (list(artist_ids), list(ours))).fetchall():
        albums[row["artist_id"]].add(album_key(row["title"]))
    for row in connection.execute(
            """select artist_id, title from library.local_tracks
               where artist_id = any(%s) and (album_id is null or not (album_id = any(%s)))""",
            (list(artist_ids), list(ours))).fetchall():
        songs[row["artist_id"]].add(title_key(row["title"]))
    return albums, songs
