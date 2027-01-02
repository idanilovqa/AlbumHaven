"""The plays a classical piece has under its composer's name. Listeners file one recording under the performer or under
the composer, so a performer's song shows both together, and how many of them are the composer's.

Who is a composer is Last.fm's word (is_composer), never a list of names here; which composer a song is by is what its
credits, its album and its title say before a colon or dash, or whom Last.fm itself files the song under."""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from music_app.services.lastfm_song_search import FOUND, NAMES, Read, RemoteSong, Search, same_work
from music_app.services.scrobble_matching import LocalSong
from music_app.services.song_identity import credited_artists, same_artist, song_name, title_likeness
from music_app.services.song_names import artist_key, name_key, numbers_in, plain_titles

_HEAD = re.compile(r":\s+|\s+[-–—]\s+")
_CLASSICAL = re.compile(r"(?:(?:contemporary|modern) )?classical(?: music)?")
_COMPOSER = re.compile(r"composers?")
# A few listeners call a performer a composer; of a composer many do.
COMPOSER_WEIGHT = 5
# "Johann Sebastian Bach" has three words; a longer head is a title.
NAME_WORDS = 5


def is_composer(tags: Iterable[tuple[str, int]]) -> bool:
    """Whether Last.fm's tags name a composer of classical music: "classical" before all else, and "composer". A
    songwriter or a film composer is mostly known by own recordings, whose plays are no other performer's."""
    weights = {tag.casefold(): weight for tag, weight in tags}
    most = max(weights.values(), default=0)
    return any(weight == most and _CLASSICAL.fullmatch(tag) for tag, weight in weights.items()) and sum(
        weight for tag, weight in weights.items() if _COMPOSER.fullmatch(tag)) >= COMPOSER_WEIGHT


def names_beside(song: LocalSong, filed_under: str = "") -> dict[str, str]:
    """Who may have composed the song, as key -> name: never the performer itself. `filed_under`: the artist of the
    page Last.fm has for the song."""
    heads = [parts[0] for text in (song.album, song.title, song.folder)
             if len(parts := _HEAD.split(text.strip(), maxsplit=1)) > 1]
    credits = [part for artist in song.artists for part in credited_artists(artist)]
    own = {artist_key(artist) for artist in song.artists}
    named = {artist_key(name): name.strip() for name in (filed_under, *credits, *heads)
             if name.strip() and len(name.split()) <= NAME_WORDS and not any(sign.isdigit() for sign in name)}
    return {key: name for key, name in named.items() if key and key not in own}


def work_titles(song: LocalSong, composers: Iterable[str]) -> list[str]:
    """What the piece may be called under its composer: without the composer's name before it, and a name many works
    share ("Overture") only together with the album's."""
    keys = {artist_key(name) for name in composers}

    def without_composer(text: str) -> str:
        head, *rest = _HEAD.split(text.strip(), maxsplit=1)
        return rest[0] if rest and artist_key(head) in keys else text.strip()

    titles = []
    for title in filter(None, (song.title, song.tag_title)):
        piece = without_composer(title)
        if len(_HEAD.split(piece)) == 1 and not song_name(piece) and not numbers_in(name_key(piece)):
            work = without_composer(song.album)
            if not song_name(work):
                continue
            piece = f"{work}: {piece}"
        titles += plain_titles(piece)
    return list(dict.fromkeys(titles))[:NAMES]


def find_under_composer(composer: str, titles: Sequence[str], read: Read, search: Search) -> RemoteSong | None:
    """The piece's page under the composer's name with the most plays: under these titles, or one the search finds."""
    if not titles:
        return None
    pages = [(composer, titles[0])]
    fitting = [(max(title_likeness(title, found.title) for title in titles), found)
               for found in search(titles[0], composer)
               if _is_name_of(composer, found.artist) and same_work(titles[0], found.title)]
    best = max((likeness for likeness, _found in fitting), default=0)
    pages += [(found.artist, found.title) for likeness, found in fitting if best and likeness == best][:FOUND]
    return max((found for page in dict.fromkeys(pages) if (found := read(*page)) and found.plays),
               key=lambda found: found.plays, default=None)


def _is_name_of(short: str, full: str) -> bool:
    """Whether the names are one composer's: "Mozart" or "J.S. Bach" for the whole name."""
    if same_artist(short, full):
        return True
    (*firsts, last), (*full_firsts, full_last) = artist_key(short).split() or [""], artist_key(full).split() or [""]
    initials = "".join(name[0] for name in full_firsts)
    return bool(last) and last == full_last and (
        not firsts or "".join(firsts) == initials or [name[0] for name in firsts] == list(initials))


def composer_states(connection: Any, keys: Iterable[str]) -> dict[str, bool | None]:
    """Of the names Last.fm has a page of, whether each is a composer; None while its tags were never read."""
    rows = connection.execute(
        """select page.name_key, page.tags_read_at is not null as known,
                  coalesce((select array_agg(tag.tag) from integration.lastfm_artist_tags tag
                            where tag.page_id = page.id), '{}') as tags,
                  coalesce((select array_agg(tag.weight) from integration.lastfm_artist_tags tag
                            where tag.page_id = page.id), '{}') as weights
           from integration.lastfm_artist_pages page where page.name_key = any(%s) and not page.missing""",
        (sorted(set(keys)),)).fetchall()
    states: dict[str, bool | None] = {}
    for row in rows:
        state = is_composer(zip(row["tags"], row["weights"])) if row["known"] else None
        states[row["name_key"]] = states.get(row["name_key"]) or state
    return states


def want_composer_songs(connection: Any, names: Mapping[int, Mapping[str, str]]) -> dict[int, dict[str, Any]]:
    """Asks for a lookup of the songs under these names (track id -> names) and returns the answers there are."""
    named = {track_id: list(of_song.values()) for track_id, of_song in names.items() if of_song}
    connection.execute("delete from integration.lastfm_composer_songs where track_id = any(%s)",
                       (sorted(set(names) - set(named)),))
    for track_id, of_song in sorted(named.items()):
        connection.execute(
            """insert into integration.lastfm_composer_songs as known (track_id, names) values (%s, %s)
               on conflict (track_id) do update set names = excluded.names,
                 due_at = case when excluded.names <@ known.names then known.due_at else now() end
               where known.names <> excluded.names""", (track_id, of_song))
    return {row["track_id"]: row for row in connection.execute(
        """select track_id, plays, listeners from integration.lastfm_composer_songs
           where track_id = any(%s) and plays > 0""", (sorted(named),)).fetchall()}
