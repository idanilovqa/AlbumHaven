"""Each local artist's, album's and track's plays on Last.fm and a score from 0 to 100, stored ready to read by key.

All pages of one artist are added up. A song's plays go to every local copy of the same recording; plays of a title
that fits several different local recordings are divided by estimate. A song no list holds is looked up by itself
(lastfm_song_lookup). An album has its own Last.fm count, or the sum
of its songs when Last.fm lists none. Refreshing one page recalculates only the local items linked to it."""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from music_app.services import lastfm_composers as composers
from music_app.services import lastfm_history_store as history_store
from music_app.services.lastfm_strays import apply_strays, moved_plays, settle_strays
from music_app.services.scrobble_matching import (
    LocalSong, PlayMatcher, _song_title_key, whole_shares, without_bonus_discs)
from music_app.services.song_names import album_key, artist_key, title_key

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
    # How many of them Last.fm has under the composer's name.
    composer: int | None = None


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
        titled = by_title.get(key, {})
        for song in without_bonus_discs(titled.values()):
            copies[matcher.recording(song.id)].append(song)
        if not copies:
            continue
        # A bonus disc's version takes nothing from the song, but Last.fm's page of the title is its page too.
        for song_id in titled.keys() - {song.id for group in copies.values() for song in group}:
            found.setdefault(song_id, Plays(plays, listeners, estimated=True))
        if len(copies) == 1:
            shares, estimated = {recording: plays for recording in copies}, False
        else:
            weights = {recording: sum(own_plays.get(song.id, 0) for song in group) for recording, group in copies.items()}
            if not any(weights.values()):
                weights = {recording: max(album_items.get(album_key(song.album), 0) for song in group)
                           for recording, group in copies.items()}
            shares, estimated = _shares(plays, weights), True
        for recording, group in copies.items():
            for song in group:
                earlier = found.get(song.id)
                found[song.id] = Plays(
                    shares[recording] + (earlier.plays if earlier else 0),
                    max(filter(None, (listeners, earlier.listeners if earlier else None)), default=None),
                    estimated or bool(earlier and earlier.estimated))
    # A copy whose own title no list holds is still the recording that another copy names.
    of_recording = {matcher.recording(song_id): plays for song_id, plays in found.items()}
    for song in songs:
        if song.id not in found and (known := of_recording.get(matcher.recording(song.id))):
            found[song.id] = known
    return found


def _shares(plays: int, weights: Mapping[int, int]) -> dict[int, int]:
    """The plays divided among the recordings of one title. One that nothing is known of has a small part, not none:
    a hundredth of the known, together at most about a tenth."""
    least = sum(weights.values()) / max(100, 10 * sum(not weight for weight in weights.values()))
    shares = whole_shares(plays, {recording: max(weight, least) for recording, weight in weights.items()})
    for recording in [recording for recording, share in shares.items() if not share]:
        most = max(shares, key=shares.__getitem__)
        if shares[most] > 1:
            shares[most] -= 1
            shares[recording] = 1
    return shares


def recalculate_page(connection: Any, page_id: int, also: Collection[int] = ()) -> None:
    """Recalculates the local artists a page belongs to (none for a remote-only page), and those of `also`."""
    from music_app.services import lastfm_catalogue_store as store

    for artist_id in sorted({*store.linked_artists(connection, page_id), *also}):
        recalculate_artist(connection, artist_id)


def recalculate_totals(connection: Any, page_id: int) -> None:
    """The artists' own numbers alone, for a page of which only those were read."""
    from music_app.services import lastfm_catalogue_store as store

    _hold_numbers(connection)
    for artist_id in store.linked_artists(connection, page_id):
        _recalculate_artist_total(connection, artist_id)


def _hold_numbers(connection: Any) -> None:
    """One transaction at a time counts: an artist's numbers change those of others, in no fixed order."""
    connection.execute("select pg_advisory_xact_lock(hashtextextended('lastfm.popularity', 0))")


def recalculate_artist(connection: Any, artist_id: int) -> None:
    """The artist's own numbers, its songs' and its albums', from the pages linked to it (reads by the artist)."""
    from music_app.services import lastfm_catalogue_store as store

    artist = connection.execute(
        "select id, name, library_id from library.local_artists where id = %s", (artist_id,)).fetchone()
    if artist is None:
        return
    _hold_numbers(connection)
    if store.is_placeholder(artist["name"]):
        # No artist, and no page: its songs have the numbers they were looked up with one by one.
        _recalculate_songs(connection, artist_id, artist["library_id"], Lists({"album": {}, "track": {}}, {}))
        for album in connection.execute(
                "select id, title from library.local_albums where artist_id = %s order by id", (artist_id,)).fetchall():
            _recalculate_album(connection, album["id"], None, album_key(album["title"]))
        _store(connection, "artist", [artist_id], {})
        return
    albums = {row["id"]: row for row in connection.execute(
        """select id, title, artist_id from library.local_albums
           where artist_id = %s
              or id = any(array(select album_id from library.local_tracks where artist_id = %s and album_id is not null))
              or id = any(array(
                -- Filed under another artist, but this one's on MusicBrainz's word.
                select album.id from library.local_artist_musicbrainz_matches match
                join library.local_album_artist_identities identity
                  on identity.artist_mbid = match.artist_mbid and identity.library_id = match.library_id
                join library.local_albums album
                  on album.library_id = identity.library_id and album.album_key = identity.album_key
                where match.local_artist_id = %s and match.library_id = %s and match.state = 'matched'))""",
        (artist_id, artist_id, artist_id, artist["library_id"])).fetchall()}
    owners = {**{album_id: album["artist_id"] for album_id, album in albums.items()},
              **store.musicbrainz_owners(connection, list(albums))}
    listed = {owner_id: _read_lists(connection, owner_id) for owner_id in {artist_id, *owners.values()} - {None}}
    keys = {album_id: listed[owners[album_id]].key("album", album["title"]) if owners[album_id] is not None
            else album_key(album["title"]) for album_id, album in albums.items()}
    touched, beaten = settle_strays(connection, artist_id, artist["library_id"], {
        album_id: (album["title"], keys[album_id]) for album_id, album in albums.items() if owners[album_id] == artist_id})
    _recalculate_songs(connection, artist_id, artist["library_id"], listed[artist_id])
    for album_id in sorted(albums):
        _recalculate_album(connection, album_id, owners[album_id], keys[album_id])
    _recalculate_artist_total(connection, artist_id)
    # The artists whose pages listed this one's albums have fewer plays by that much.
    for other_id in sorted(touched):
        _recalculate_songs(connection, other_id, artist["library_id"], _read_lists(connection, other_id))
        _recalculate_artist_total(connection, other_id)
    # Each time an album's plays change hands they go to one with a better claim, so this ends.
    for other_id in sorted(beaten):
        recalculate_artist(connection, other_id)


@dataclass(frozen=True)
class Lists:
    """What an artist's pages list, all pages added up: key -> plays and listeners."""

    items: Mapping[str, Mapping[str, tuple[int, int | None]]]
    # The key a name written like this counts under, where that is another entry's (lastfm_names).
    counted_as: Mapping[tuple[str, str], str]

    def key(self, kind: str, title: str) -> str:
        own = (album_key if kind == "album" else title_key)(title)
        return own if own in self.items[kind] else self.counted_as.get((kind, own), own)


def _read_lists(connection: Any, artist_id: int) -> Lists:
    items: dict[str, dict[str, tuple[int, int | None]]] = {"album": {}, "track": {}}
    counted_as: dict[tuple[str, str], str] = {}
    for row in connection.execute(
            """select item.kind, item.name, item.name_key, item.plays, item.listeners
               from integration.lastfm_artist_page_links link
               join integration.lastfm_page_items item on item.page_id = link.page_id
               join integration.lastfm_artist_pages page on page.id = link.page_id and not page.missing
               where link.artist_id = %s and link.counted order by item.plays""", (artist_id,)).fetchall():
        plays, listeners = items[row["kind"]].get(row["name_key"], (0, None))
        items[row["kind"]][row["name_key"]] = (
            plays + row["plays"], max(filter(None, (listeners, row["listeners"])), default=None))
        own = (album_key if row["kind"] == "album" else title_key)(row["name"])
        if own != row["name_key"]:
            counted_as[row["kind"], own] = row["name_key"]
    return Lists(items, counted_as)


def _recalculate_songs(connection: Any, artist_id: int, library_id: int, lists: Lists) -> None:
    """The artist's songs, together with those the library files under it with a guest ("Band feat. Guest"): a guest
    may stand in the artist or in the title, and the plays of both spellings are the one song's."""
    from music_app.services import lastfm_catalogue_store as store

    main_id, guest_ids = store.with_guests(connection, artist_id)
    if main_id != artist_id:
        artist_id, lists = main_id, _read_lists(connection, main_id)
    counted = {artist_id, *guest_ids}
    track_items = dict(lists.items["track"])
    album_items = {key: plays for key, (plays, _listeners) in lists.items["album"].items()}
    apply_strays(moved_plays(connection, artist_id, library_id), track_items, album_items)
    songs, song_artists = history_store.read_songs(connection, library_id, sorted(counted))
    mine = [song for song in songs if song_artists[song.id] in counted]
    own = Counter()
    for row in connection.execute(
            """select track_id, sum(plays + estimated) as plays from integration.lastfm_track_plays
               where track_id = any(%s) group by track_id""", ([song.id for song in mine],)).fetchall():
        own[row["track_id"]] = int(row["plays"])
    matcher = PlayMatcher(mine)
    history_store.want_fingerprints(connection, matcher.songs_to_compare())
    found = track_plays(mine, track_items, album_items, own, matcher)
    for song in mine:
        # Its own title is a noisier name of a listed song.
        if song.id not in found and (known := track_items.get(lists.key("track", song.title))):
            found[song.id] = Plays(*known)
    # Plays that all went to another artist's album, or to another recording of the title, leave a song with none: it
    # shows what its own Last.fm page has, as an estimate, for the other song counts them too.
    emptied = {song_id for song_id, plays in found.items() if not plays.plays}
    looked_up = store.want_songs(connection, [song.id for song in mine if song.id not in found or song.id in emptied],
                                 list(found.keys() - emptied))
    for song_id, row in looked_up.items():
        if row["plays"] or song_id not in emptied:
            found[song_id] = Plays(row["plays"], row["listeners"], estimated=row["guessed"] or song_id in emptied)
    _add_composers(connection, mine, found, {song_id: row["artist"] for song_id, row in looked_up.items()})
    # A song whose lookup has no answer yet keeps the number it had: an edited title never empties it meanwhile.
    _store(connection, "track", [song.id for song in mine if song.id in found or song.id in looked_up], found)


def _add_composers(connection: Any, songs: Sequence[LocalSong], found: dict[int, Plays],
                   filed_under: Mapping[int, str]) -> None:
    """Adds to the songs' plays those of the same piece under its composer's name. `filed_under`: the artist of the
    page a song was looked up on; where that is the composer, its plays are the composer's already."""
    names = {song.id: composers.names_beside(song, filed_under.get(song.id, "")) for song in songs}
    states = composers.composer_states(connection, {key for of_song in names.values() for key in of_song})
    wanted: dict[int, dict[str, str]] = {}
    for song_id, of_song in names.items():
        page = artist_key(filed_under.get(song_id, ""))
        if page in of_song and states.get(page):
            wanted[song_id] = {}
            if found[song_id].plays:
                found[song_id] = replace(found[song_id], estimated=True, composer=found[song_id].plays)
        else:
            wanted[song_id] = {key: name for key, name in of_song.items() if states.get(key, False) is not False}
    for song_id, row in composers.want_composer_songs(connection, wanted).items():
        own = found.get(song_id, Plays(0))
        found[song_id] = Plays(own.plays + row["plays"], max(filter(None, (own.listeners, row["listeners"])), default=None),
                               estimated=True, composer=row["plays"])


def _recalculate_album(connection: Any, album_id: int, owner_id: int | None, key: str) -> None:
    """`owner_id`: the artist it belongs to, on MusicBrainz's word or the library's; `key`: what it is listed under."""
    listed = connection.execute(
        """select sum(item.plays)::bigint as plays, max(item.listeners) as listeners
           from integration.lastfm_artist_page_links link
           join integration.lastfm_page_items item on item.page_id = link.page_id
           join integration.lastfm_artist_pages page on page.id = link.page_id and not page.missing
           where link.artist_id = %s and link.counted and item.kind = 'album' and item.name_key = %s""",
        (owner_id, key)).fetchone()
    moved = connection.execute(
        "select sum(plays)::bigint as plays from integration.lastfm_strays where to_artist_id = %s and album_key = %s",
        (owner_id, key)).fetchone()["plays"]
    if listed["plays"] is not None or moved is not None:
        found = Plays((listed["plays"] or 0) + (moved or 0), listed["listeners"])
    else:
        # Last.fm has no page for the album: its songs' plays, counted here.
        songs = connection.execute(
            """select sum(popularity.plays)::bigint as plays from library.local_tracks track
               join integration.lastfm_popularity popularity
                 on popularity.kind = 'track' and popularity.local_id = track.id
               where track.album_id = %s""", (album_id,)).fetchone()["plays"]
        found = None if songs is None else Plays(songs, estimated=True)
    _store(connection, "album", [album_id], {album_id: found} if found else {})


def _recalculate_artist_total(connection: Any, artist_id: int) -> None:
    pages = connection.execute(
        """select sum(page.plays)::bigint as plays, max(page.listeners) as listeners
           from integration.lastfm_artist_page_links link
           join integration.lastfm_artist_pages page on page.id = link.page_id
           where link.artist_id = %s and link.counted and not page.missing and page.plays is not null""", (artist_id,)).fetchone()
    library_id = connection.execute(
        "select library_id from library.local_artists where id = %s", (artist_id,)).fetchone()["library_id"]
    gained, given = (sum(item.total for item in items) for items in moved_plays(connection, artist_id, library_id))
    found = None
    if pages["plays"] is not None or gained:
        found = Plays(max(0, (pages["plays"] or 0) + gained - given), pages["listeners"])
    else:
        # Last.fm has no page of the name (a joint credit): its songs' plays, counted here.
        songs = connection.execute(
            # A composer's plays are not the performer's.
            """select nullif(sum(popularity.plays - coalesce(popularity.composer_plays, 0)), 0)::bigint as plays
               from (select id from library.local_tracks where artist_id = %s
                     union select track.id from library.local_albums album
                     join library.local_tracks track on track.album_id = album.id and track.artist_id is null
                     where album.artist_id = %s) mine
               join integration.lastfm_popularity popularity
                 on popularity.kind = 'track' and popularity.local_id = mine.id""",
            (artist_id, artist_id)).fetchone()["plays"]
        found = None if songs is None else Plays(songs, estimated=True)
    _store(connection, "artist", [artist_id], {artist_id: found} if found else {})


def _store(connection: Any, kind: str, local_ids: Sequence[int], found: Mapping[int, Plays]) -> None:
    """Stores these items' numbers; an item of `local_ids` with none loses its row (unknown, never zero)."""
    connection.execute(
        "delete from integration.lastfm_popularity where kind = %s and local_id = any(%s) and not (local_id = any(%s))",
        (kind, list(local_ids), list(found)))
    connection.execute(
        """insert into integration.lastfm_popularity (kind, local_id, plays, listeners, estimated, score, score_version,
                                                     composer_plays)
           select %s, local_id, plays, listeners, estimated, score, %s, composer
           from unnest(%s::bigint[], %s::bigint[], %s::bigint[], %s::boolean[], %s::smallint[], %s::bigint[])
             as sent(local_id, plays, listeners, estimated, score, composer)
           on conflict (kind, local_id) do update
             set plays = excluded.plays, listeners = excluded.listeners, estimated = excluded.estimated,
                 score = excluded.score, score_version = excluded.score_version,
                 composer_plays = excluded.composer_plays, updated_at = now()""",
        (kind, SCORE_VERSION, list(found), [item.plays for item in found.values()],
         [item.listeners for item in found.values()], [item.estimated for item in found.values()],
         [score(kind, item.plays) for item in found.values()], [item.composer for item in found.values()]))


def read_popularity(connection: Any, kind: str, local_ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    """The listed items' stored numbers (one read by primary key); items without a row are unknown."""
    rows = connection.execute(
        """select local_id, plays, listeners, estimated, score from integration.lastfm_popularity
           where kind = %s and local_id = any(%s)""", (kind, list(local_ids))).fetchall()
    return {row["local_id"]: row for row in rows}
