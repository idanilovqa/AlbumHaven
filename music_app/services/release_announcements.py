"""New albums a news post announces, with the release date it states.

News outlets name an album weeks before MusicBrainz lists it, so a post may add one by itself. It must say who
(the headline's artist, whom the text names too), what (a title set in quotes or emphasis beside "album" or "EP") and
when (a release date). Anything less names nothing: a missed album comes with the next post, a wrong one stays.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import date, timedelta

from music_app.services.release_identity import normalize_text, release_identity_key
from music_app.services.release_mentions import plain_text

_MONTHS = {name: index + 1 for index, name in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
_MONTH = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|"
          r"nov(?:ember)?|dec(?:ember)?)\.?")
_DATE = re.compile(rf"\b(?:{_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?|(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH})\b(?:,?\s*(20\d\d)\b)?", re.I)
_RELEASED = re.compile(
    r"\b(?:release[ds]?|releasing|out|arriv(?:es?|ing)|due|drops?|lands?|comes? out|came out|available|street date)\b", re.I)
_DATE_LINE = re.compile(r"\breleases?\s*(?:date|worldwide)\s*:", re.I)
_ALBUM = re.compile(r"\b(album|full-length|LP|EP)\b")
# Emphasis is kept as a pair of private marks, because a post sets most titles in italics rather than in quotes.
_OPEN, _CLOSE = "\ue000", "\ue001"
_TITLE = rf"(?:{_OPEN}([^{_OPEN}{_CLOSE}\n]{{2,80}}){_CLOSE}|[‘“\"]([^“”\"\n]{{2,80}}?)[’”\"](?!\w))"
_ALBUM_TITLE = re.compile(rf"\b(album|full-length|LP|EP)\b[^.{_OPEN}{_CLOSE}‘“\"\n]{{0,40}}{_TITLE}")
_TITLE_ALBUM = re.compile(rf"{_TITLE}[ ,]{{1,3}}(?:(?:is|will be|his|her|their|the|its|a)\b[^.\n]{{0,60}}?)?\b(album|full-length|LP|EP)\b")
_ARTIST_VERB = re.compile(
    r"^(.{2,60}?)\s+(?:[-–—:]\s+)?(?:to\s+|will\s+)?(?:announc|unveil|reveal|releas|launch|shar|unleash|detail|confirm|return|drop|"
    r"premier|stream|debut|sign|welcom|hasn|remix|celebrat|set\b)", re.I)
_ARTIST_DASH = re.compile(r"^(.{2,60}?)\s+[-–—~]\s+(.{2,90})$")
_SERIES = re.compile(r"^[^:–—]{3,30}:\s+(?=.*\s[-–—]\s)")
_NOT_NEW = re.compile(
    r"\blive\b|\bin concert\b|remaster|re-?issue|anniversary|box ?-?set|compilation|greatest|best of|collection|"
    r"soundtrack|\bscore\b|remix|\bdemos?\b|re-?press|\bcovers?\b|tribute|deluxe|expanded", re.I)
_SINGLE = re.compile(r"\b(?:single|song|track|video)\b[ ,:]*$", re.I)
# "Orbital's new album, Other": the album is theirs, whoever the headline is about.
_OWNER = re.compile(r"((?:[A-Z][\w.&-]*\s+){0,4}[A-Z][\w.&-]*)[’']s?\s+(?:[\w-]+\s+){0,5}(?:album|full-length|LP|EP)\b")
_OUT_TODAY = re.compile(r"\b(?:out|released) today\b", re.I)
_REVIEW_TAIL = re.compile(r"\s*(?:\([^)]*review[^)]*\)|\[[^\]]*\]|\balbum review|\breview)\s*$", re.I)
_REVIEWED = re.compile(r"^(.{2,60}?)\s+[-–—]\s+[‘“'\"](.{1,80}?)[’”'\"]\s+(?:album )?review\b", re.I)  # Artist – ‘Title’ review: …
_PAST, _AHEAD = timedelta(days=120), timedelta(days=400)


@dataclass(frozen=True)
class Announcement:
    source: str
    artist: str
    title: str
    release_date: date
    release_type: str
    genre: str
    posted: date

    @property
    def identity_key(self) -> str:
        return release_identity_key(self.artist, self.title)


def _marked_text(markup: str) -> str:
    marked = html.unescape(markup) if "&lt;" in markup and "<p" not in markup else markup
    marked = re.sub(r"(?i)<(em|i|strong|b)(?:\s[^>]*)?>", _OPEN, marked)
    marked = re.sub(r"(?i)</(em|i|strong|b)>", _CLOSE, marked)
    text = plain_text(marked)
    text = re.sub(rf"{_OPEN}\s*{_OPEN}", _OPEN, re.sub(rf"{_CLOSE}\s*{_CLOSE}", _CLOSE, text))
    return re.sub(rf"{_OPEN}\s*([‘“\"]?)\s*(.*?)\s*,?\s*([’”\"]?),?\s*{_CLOSE}", rf"{_OPEN}\2{_CLOSE}", text)


def _dates(text: str, posted: date) -> list[date]:
    """The release dates a sentence states; one without a year is the nearest such day to the post."""
    found = []
    for match in _DATE.finditer(text):
        before = text[max(0, match.start() - 90):match.start()]
        if not (_RELEASED.search(before) or _DATE_LINE.search(text)):
            continue
        month, day = _MONTHS[(match[1] or match[4])[:3].lower()], int(match[2] or match[3])
        years = [int(match[5])] if match[5] else [posted.year - 1, posted.year, posted.year + 1]
        days = []
        for year in years:
            try:
                days.append(date(year, month, day))
            except ValueError:
                continue
        days = [one for one in days if posted - _PAST <= one <= posted + _AHEAD]
        if days:
            found.append(min(days, key=lambda one: abs(one - posted)))
    return found


def _headline_artist(headline: str) -> str:
    line = _SERIES.sub("", headline)
    match = _REVIEWED.match(line) or _ARTIST_VERB.match(line) or _ARTIST_DASH.match(line)
    return re.sub(r"[’']s$", "", match[1].strip(" -–—:,")) if match else ""


def _as_written(name: str, text: str) -> str:
    """A headline shouts its names; the text writes them properly."""
    if name.isupper():
        for match in re.finditer(re.escape(name), text, re.I):
            if match[0][:1].isupper() and not match[0].isupper():
                return match[0]
    return name


def _titles(text: str) -> list[tuple[str, str]]:
    found = []
    for rule in (_ALBUM_TITLE, _TITLE_ALBUM):
        for match in rule.finditer(text):
            groups = match.groups()
            kind, title = (groups[0], groups[1] or groups[2]) if rule is _ALBUM_TITLE else (groups[2], groups[0] or groups[1])
            between = text[match.start():match.end() - len(title) - 1] if rule is _ALBUM_TITLE else ""
            if not _SINGLE.search(between.strip(_OPEN + "‘“\"")) and not _NOT_NEW.search(match[0]):
                found.append((title.strip(" ,.!:"), "EP" if kind == "EP" else "Album"))
    return found


def announced_album(source: str, genre: str, headline: str, markup: str, posted: date) -> Announcement | None:
    headline = plain_text(headline).replace("\n", " ")
    artist = _headline_artist(headline)
    text = _marked_text(markup)
    plain = text.replace(_OPEN, "").replace(_CLOSE, "")
    if not artist or f" {normalize_text(artist)} " not in f" {normalize_text(plain)} ":
        return None
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z\ue000“‘\"])|\n", text)
    # One sentence naming the album and its day is the surest reading.
    for sentence in sentences:
        titles, days = _titles(sentence), _dates(sentence, posted)
        if titles and days:
            owner = _OWNER.search(sentence.replace(_OPEN, "").replace(_CLOSE, ""))
            return _announcement(source, genre, owner[1] if owner else artist, titles[0], days[0], posted, plain)
    if _NOT_NEW.search(headline):
        return None
    titles = _titles(headline)
    line = _SERIES.sub("", headline)
    reviewed = _REVIEWED.match(line)
    review = reviewed or _ARTIST_DASH.match(_REVIEW_TAIL.sub("", line))
    dated = [(sentence, day) for sentence in sentences for day in _dates(sentence, posted)[:1]]
    if titles and dated:
        return _announcement(source, genre, artist, titles[0], dated[0][1], posted, plain)
    if titles and _OUT_TODAY.search(headline):
        return _announcement(source, genre, artist, titles[0], posted, posted, plain)
    labelled = next((day for sentence, day in dated if _DATE_LINE.search(sentence)), None)
    if review and labelled and "single" not in headline.lower() and (reviewed or not _ARTIST_VERB.match(headline)):
        return _announcement(source, genre, artist, (review[2], "Album"), labelled, posted, plain)
    return None


def _announcement(source, genre, artist, titled, day, posted, plain) -> Announcement | None:
    title, kind = titled
    if _NOT_NEW.search(title) or normalize_text(title) in {"", normalize_text(source)}:
        return None
    return Announcement(source, _as_written(artist, plain), _as_written(title, plain), day, kind, genre, posted)
