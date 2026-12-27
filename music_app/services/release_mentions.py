"""Which albums a post or a newsletter names.

Nothing is invented from prose: a post only confirms an album a database already lists (artist and title close
together), and a newsletter's quoted or headline titles are only questions put to MusicBrainz.
"""
from __future__ import annotations

import html
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from music_app.services.release_identity import artist_identity, core_title, normalize_text

_NEARBY_WORDS = 30
_LONGEST_NAME_WORDS = 9
_COMMON_NAME_WORDS = 5  # how near a one-word artist and a one- or two-word title must stand
_LETTERS = re.compile(r"[^\W\d_]")
_BLOCK_END = re.compile(r"(?i)</(?:p|div|td|tr|h\d|li|title)>|<br\s*/?>")
_QUOTED = re.compile(r"[‘“\"„]([^‘’“”\"„\n]{2,80}?(?:’[a-z]{1,2}\b[^‘’“”\"„\n]{0,60}?)?)[’”\"“]|(?<!\w)'([^'\n]{2,80})'(?!\w)")
_HEADLINE = re.compile(r"^\s*(?!https?:)([^\n]{2,70}?)\s+[-–—]\s+([^\n(]{2,80}?)\s*(?:\([^\n]*\))?\s*$", re.M)
_EDITION_TAIL = re.compile(r"\s+(?:(?:ltd|limited|deluxe)\b.*|\d*\s?(?:CD|LP)s?\b.*|blu-?ray\b.*)$", re.I)
_URL = re.compile(r"\(?\s*https?://\S+")


@dataclass(frozen=True)
class Post:
    """One feed post or one newsletter.

    ``genre`` is the source's own, '' when it covers several. ``artist`` is whose own newsletter it is: such a mail
    says "the new album" and never names the artist.
    """

    source: str
    text: str
    genre: str = ""
    artist: str = ""


def plain_text(markup: str) -> str:
    text = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", markup or "")
    text = re.sub(r"<[^>]+>", " ", _BLOCK_END.sub("\n", text))
    text = _URL.sub(" ", html.unescape(html.unescape(text)))
    return "\n".join(line for line in (" ".join(part.split()) for part in text.splitlines()) if line)


def _name_positions(words: list[str], names: Mapping[str, object]) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for start in range(len(words)):
        for size in range(1, min(_LONGEST_NAME_WORDS, len(words) - start) + 1):
            name = " ".join(words[start:start + size])
            if name in names:
                found.setdefault(name, []).append(start)
    return found


def mentioned_albums(posts: Iterable[Post], albums: Iterable[Mapping[str, str]]) -> dict[str, str]:
    """``{album id: the naming source's genre}`` for the albums (id, artist, title) that a post names."""
    by_title: dict[str, list[tuple[str, str]]] = {}
    artists: dict[str, bool] = {}
    for album in albums:
        artist, title = artist_identity(album["artist"]), core_title(album["title"])
        if len(artist) < 2 or len(title) < 2 or not _LETTERS.search(artist):
            continue
        by_title.setdefault(title, []).append((artist, album["id"]))
        artists[artist] = True
    named: dict[str, str] = {}
    for post in posts:
        words, capital = [], []
        for part in post.text.split():
            for word in normalize_text(part).split():
                words.append(word)
                capital.append(not part.strip("\"'“”‘’„([")[:1].islower())
        titles = _name_positions(words, by_title)
        if not titles:
            continue
        artist_positions = _name_positions(words, artists)
        for title, title_at in titles.items():
            for artist, album_id in by_title[title]:
                if post.artist and artist == artist_identity(post.artist):
                    named[album_id] = named.get(album_id) or post.genre
                    continue
                # A self-titled album needs its name twice: once is only the artist.
                pairs = ((a, t) for a in artist_positions.get(artist, ()) for t in title_at if a != t)
                title_words = title.split()
                if len(artist.split()) == 1 and len(title_words) <= 2:
                    # "Light" and "The Whole" are also plain words: they count only written as names, side by side.
                    near = any(abs(a - t) <= _COMMON_NAME_WORDS and capital[a] and all(
                        capital[t + n] for n in range(len(title_words))) for a, t in pairs)
                else:
                    near = any(abs(a - t) <= _NEARBY_WORDS for a, t in pairs)
                if near:
                    named[album_id] = named.get(album_id) or post.genre
    return named


def candidate_titles(text: str) -> list[str]:
    """The titles a newsletter sets in quotes or in an "Artist - Title" line, each once, in order."""
    found: dict[str, str] = {}
    quoted = [match[1] or match[2] for match in _QUOTED.finditer(text)]
    for name in quoted + [match[2] for match in _HEADLINE.finditer(text)]:
        title = _EDITION_TAIL.sub("", name).strip(" ,.!")
        found.setdefault(core_title(title), title)
    return [
        title for identity, title in found.items()
        if identity and _LETTERS.search(identity) and len(identity) > 2 and len(identity.split()) <= _LONGEST_NAME_WORDS
    ]


def names_artist(post: Post, artist: str) -> bool:
    identity = artist_identity(artist)
    return len(identity) > 1 and (
        f" {identity} " in f" {normalize_text(post.text)} " or identity == artist_identity(post.artist)
    )
