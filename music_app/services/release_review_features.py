"""One article that reviews several albums ("Triple Feature – Artist, Artist, Artist"), read as one review per album.

Each album needs its own artist and title. They come from the article's own headings ("Artist – Title") or, where the
headline names the artists, from what each part of the article says its album is called. A part that leaves a doubt is
left out.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass

from music_app.services.release_mentions import plain_text
from music_app.services.release_reviews import FEATURE_LABEL_END, review_subject, review_verdict

_PART = re.compile(r"(?:_\s*){5,}|<hr\b[^>]*>", re.I)
_HEADING = re.compile(
    r"<h([1-6])\b[^>]*>(?P<heading>.*?)</h\1>|<p\b[^>]*>\s*<(strong|b)\b[^>]*>(?P<bold>.*?)</\3>\s*(?:<br[^>]*>\s*)?</p>", re.I | re.S)
_CALLED = re.compile(
    r"(?<![\w-])(?:called|titled|entitled|named)\s+(?:<(em|i|strong|b)\b[^>]*>(?P<set>.{1,120}?)</\1>|[‘“\"](?P<quoted>.{1,90}?)[’”\"]"
    r"|(?P<plain>[^\s<,.;:]+(?:\s+[A-Z0-9][^\s<,.;:]*)*))", re.I | re.S)
_SET_TITLE = re.compile(r"(?P<before>.{0,40})<(em|i)\b[^>]*>(?P<title>.{1,120}?)</\2>", re.I | re.S)
# "their amazing 2025 EP <em>…</em>", "since 2024's <em>…</em>": an earlier album, not the one reviewed.
_EARLIER = re.compile(r"(?:\b(?:19|20)\d\d(?:[’']s)?(?:\s+(?:album|ep|lp|record|debut))?|\b(?:previous|last|earlier)\s+\w+)\s*$", re.I)
# "His new album <em>…</em>": the one reviewed, whichever others the text names first.
_NEW = re.compile(r"\bnew(?:est)?\s+(?:album|ep|lp|record|release)\W*$", re.I)
# What a WordPress site adds below its article: share buttons, tags, comments.
_BELOW = re.compile(r'<div\b[^>]*\b(?:id="jp-post-flair"|class="[^"]*\bsharedaddy\b)', re.I)
_IMAGE = re.compile(r"<img\b[^>]*>", re.I | re.S)
_SHORTEST_PART = 200
MAX_ALBUMS = 12


@dataclass(frozen=True)
class FeaturedAlbum:
    artist: str
    title: str
    verdict: str
    image_url: str
    part: str  # its part of the article, for a rating that is printed as a picture

    @property
    def anchor(self) -> str:
        """What tells this review's address from the others of the same article."""
        return re.sub(r"[^a-z0-9]+", "-", f"{self.artist} {self.title}".casefold()).strip("-")[:120] or "album"


def _headline_artists(headline: str) -> list[str]:
    line = " ".join(plain_text(headline).split())
    label = FEATURE_LABEL_END.search(line)
    if not label:
        return []
    names = re.split(r",\s*(?:and\s+|&\s+)?", line[label.end():])
    if len(names) == 1:
        names = re.split(r"\s+(?:/|\+|and|&|vs\.?)\s+", names[0])
    return [name.strip() for name in names if name.strip()]


def _text(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split()).strip(" .,;:“”\"‘’")


def _picture(part: str) -> str:
    """The part's cover: its first picture that is about as high as it is wide."""
    for image in _IMAGE.findall(part):
        size = (re.search(r'data-orig-size="(\d+),(\d+)"', image)
                or re.search(r'\bwidth="(\d+)"[^>]*\bheight="(\d+)"', image))
        address = re.search(r'data-orig-file="(https://[^"]+)"', image) or re.search(r'\bsrc="(https://[^"]+)"', image)
        if address and size and 0.8 <= int(size[1]) / max(1, int(size[2])) <= 1.25:
            return html.unescape(address[1])[:2048]
    return ""


def _title(part: str) -> str:
    named = _CALLED.search(part)
    if named:
        return _text(named["set"] or named["quoted"] or named["plain"])
    titles = [found for found in _SET_TITLE.finditer(part) if not _EARLIER.search(_text(found["before"]))]
    new = next((found for found in titles if _NEW.search(_text(found["before"]))), None)
    return _text((new or titles[0])["title"]) if titles else ""


def _headed(document: str) -> list[tuple[str, str, str]]:
    """(artist, title, part) of an article whose parts have headings of the form "Artist – Title"."""
    headings = [(found, review_subject(found["heading"] or found["bold"] or "")) for found in _HEADING.finditer(document)]
    parts = []
    for index, (found, subject) in enumerate(headings):
        end = headings[index + 1][0].start() if index + 1 < len(headings) else len(document)
        part = document[found.end():end]
        if subject and len(_text(part)) >= _SHORTEST_PART:
            parts.append((subject[0], subject[1], part))
    return parts


def _named(document: str, artists: list[str]) -> list[tuple[str, str, str]]:
    """The same of an article whose headline names the artists: each has the first part that speaks of it."""
    waiting = [part for part in _PART.split(document) if len(_text(part)) >= _SHORTEST_PART]
    parts = []
    named = sum(any(artist.casefold() in _text(part).casefold() for part in waiting) for artist in artists)
    # One part for each artist, in the headline's order: a part may call its artist by a first name only.
    in_order = len(waiting) == len(artists) and named * 2 > len(artists)
    for index, artist in enumerate(artists):
        part = waiting[index] if in_order else next((part for part in waiting if artist.casefold() in _text(part).casefold()), None)
        if part is None:
            continue
        if not in_order:
            waiting.remove(part)
        title = _title(part)
        if title:
            parts.append((artist, title, part))
    return parts


def featured_albums(headline: str, document: str) -> list[FeaturedAlbum]:
    """The albums of an article that reviews several; [] when fewer than two can be told apart."""
    body = re.sub(r"<(script|style)\b.*?</\1>", " ", document, flags=re.S | re.I)
    # The article alone, without its site's menus and footer.
    start = re.search(r'<div\b[^>]*class="[^"]*\bentry-content\b[^"]*"[^>]*>|<article\b[^>]*>', body, re.I)
    body = body[start.end():] if start else body
    below = _BELOW.search(body)
    body = body[:below.start()] if below else body
    artists = _headline_artists(headline)
    found = _headed(body)
    if len(found) < 2:
        found = _named(body, artists)
    if len(found) < 2:
        return []
    return [FeaturedAlbum(artist, title, review_verdict(plain_text(part)), _picture(part), part)
            for artist, title, part in found[:MAX_ALBUMS]]
