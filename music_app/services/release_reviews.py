"""Album reviews among a feed's posts: whose album, the reviewer's rating or verdict as written, and the link.

A post is a review when its headline names an artist and an album and either says "review", carries the album's
year, or the text gives a rating. A feed whose posts are all reviews needs only the headline.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

from music_app.services.release_identity import release_identity_key
from music_app.services.release_mentions import plain_text
from music_app.services.release_review_pages import scale_rating, verdict_score

_QUOTED_REVIEW = re.compile(r"^(.{2,60}?)\s+[-–—:]\s+[‘“'\"](.{1,80}?)[’”'\"]\s+(?:(?:album|ep)\s+)?review\b", re.I)
# "Artist: Album review – a line about it", the form of The Guardian's headlines.
_COLON_REVIEW = re.compile(r"^(.{2,60}?):\s+(.{1,90}?)\s+(?:(?:album|ep)\s+)?review\s+[–—-]\s+\S", re.I)
_LEAD = re.compile(r"^(?:album\s+)?review\s*[:–—-]\s*", re.I)
# A concert review names a date and a venue where an album would stand.
_CONCERT = re.compile(r"^(?:live|concert|gig|show|festival)\s+reviews?\b", re.I)
# "Artist finds a new voice on 'Title'": what stands before the album is a sentence, not a name.
_SENTENCE = re.compile(r"\s(?:on|with|in|for|from|to|at|by|about)\s+[‘“\"«]", re.I)
_TAIL = re.compile(r"\s*(?:[(\[][^)\]]*review[^)\]]*[)\]]|[-–—|:]?\s*\b(?:album\s+)?review)\s*$", re.I)
_WITH_BOOK = re.compile(r"\balbum (?:and|&) book review\b", re.I)
# A box or a new edition of an old album is no new album (owner, 2027-01-01).
_REISSUE = re.compile(
    r"\bbox[ -]?set\b|\b(?:super |ultimate )?deluxe\b|\b\d+(?:th|st|nd|rd)? (?:year )?anniversary\b|\bexpanded edition\b|\breissue\b"
    r"|\bremaster(?:ed)?\b|\bultimate collection\b|\brhino (?:high fidelity|reserve)\b", re.I)


def is_reissue(title: str) -> bool:
    return _REISSUE.search(title) is not None
_YEAR = re.compile(r"\s*[(\[]\s*(?:19|20)\d\d(?:\s*[;,/][^)\]]*)?\s*[)\]]\s*$")
_QUOTED = re.compile(r"^(.{2,60}?)\s*[-–—:]?\s+[‘“\"«](.{1,90}?)[’”\"»]$")
_DASHED = re.compile(r"^(.{2,60}?)\s+[-–—]\s+(.{1,90})$")
_NEWS = re.compile(
    r"\b(?:announc|unveil|reveal|releas|launch|shar|premier|stream|tour|interview|video|single|sign|watch|listen)\w*", re.I)
# What sites file reviews under besides the artist's name.
_PLAIN_CATEGORIES = {"album reviews", "albums", "reviews", "music", "review", "features", "news"}
_TITLE_IN_SENTENCE = re.compile(r"[‘“](.{1,90}?)[’”](?!\w)")
_LABELLED = re.compile(
    r"(?im)^\s*(?:our\s+|final\s+)?(?:rating|score|verdict|grade|оценка|рейтинг)\s*:?\s*[-–]?\s*(\S[^\n]{0,59})$")
_FRACTION = re.compile(r"(?<![\d/])(\d{1,2}(?:[.,]\d)?)\s*(?:/|out of)\s*(5|10|100)(?:\.0+)?(?![\d/])", re.I)
_STARS = re.compile(r"[★☆✭✩]{3,10}")
_WORDED = re.compile(
    r"(?i)\b(highly recommended|strongly recommended|essential listening|recommended|"
    r"очень рекомендую|настоятельно рекомендую|рекомендую)\b")
VERDICT_LENGTH = 40
ARTIST_WORDS = 6
_LIST = re.compile(r"\b(?:best of|top \d+|albums of|of the (?:year|month|week)|year[- ]end)\b", re.I)

# "Triple Feature – Artist, Artist, Artist": one article about several albums.
_COUNT = r"(?:two|three|four|five|six|seven|eight|nine|ten|\d{1,2})"
_FEATURE = re.compile(
    r"^(?:the\s+)?(?:(?:double|triple|quadruple|quad|multi)[\s-]+(?:feature|review|header)s?"
    rf"|{_COUNT}\s+(?:(?:new|short|quick|mini)\s+)?(?:albums?|records?|eps?|reviews)"
    r"|several\s+albums|(?:mini|short|quick)[\s-]+reviews|(?:album\s+)?reviews?[\s-]+round-?up|round-?up)\b", re.I)
FEATURE_LABEL_END = re.compile(r"\s*(?:\s[-–—]|:|\|)\s+")
SEVERAL_ALBUMS = "Several albums"


@dataclass(frozen=True)
class Review:
    source: str
    site_name: str
    url: str
    artist: str
    title: str
    verdict: str
    image_url: str
    posted: date

    @property
    def score(self) -> int | None:
        return verdict_score(self.verdict)

    @property
    def identity_key(self) -> str:
        return release_identity_key(self.artist, self.title)


def review_subject(headline: str) -> tuple[str, str, bool] | None:
    """The artist and album a headline names, and whether the headline itself marks an album review."""
    line = " ".join(plain_text(headline).split())
    if _CONCERT.match(line):
        return None
    quoted = _QUOTED_REVIEW.match(line)
    if quoted and len(quoted[1].split()) <= ARTIST_WORDS:
        return quoted[1].strip(), quoted[2].strip(), True
    coloned = _COLON_REVIEW.match(line)
    # A dash inside the album's part means the words before the colon name a column, not the artist.
    if (coloned and len(coloned[1].split()) <= ARTIST_WORDS and not _LIST.search(line)
            and not re.search(r"\s[-–—]\s", coloned[2])):
        return coloned[1].strip(), coloned[2].strip(" '\"‘’“”"), True
    said = bool(re.search(r"\breview", line, re.I))
    with_book = bool(_WITH_BOOK.search(line))
    line = _TAIL.sub("", _LEAD.sub("", line))
    dated = bool(_YEAR.search(line))
    line = _YEAR.sub("", line).strip()
    named = _QUOTED.match(line) or _DASHED.match(line)
    if not named or (_NEWS.search(line) and not said) or _LIST.search(line) or _SENTENCE.search(line):
        return None
    # A column's name before the artist ("Some Column: Artist") is not part of the name.
    artist = named[1].rsplit(": ", 1)[-1].strip(" -–—:")
    # A sentence about the album ("Artist finds a new voice on 'Title'") names no artist that can be trusted.
    if not artist or len(artist.split()) > ARTIST_WORDS or re.search(r"\breviews?\b|\bnew (?:album|ep|record)\b|[,;]$", artist, re.I):
        return None
    # "Album & Book (Album and Book Review)": the album is named first.
    title = re.split(r"\s+(?:&|and)\s+", named[2])[0] if with_book else named[2]
    return artist, title.strip(" '\"‘’“”-–—"), said or dated


def names_several_albums(headline: str) -> bool:
    return bool(_FEATURE.match(" ".join(plain_text(headline).split())))


def _feature_subject(headline: str) -> tuple[str, str, bool] | None:
    """An article about several albums stands under one name until its page was read and each album has its own row."""
    line = " ".join(plain_text(headline).split())
    label = FEATURE_LABEL_END.search(line) if names_several_albums(line) else None
    return (SEVERAL_ALBUMS, line[label.end():].strip(), True) if label and line[label.end():].strip() else None


def filed_subject(headline: str, categories: str) -> tuple[str, str] | None:
    """The artist and album of a review whose headline is a sentence ("Artist Finds a New Voice on ‘Title’"): the title
    is what it quotes, the artist the one the site files it under. None when that leaves a doubt."""
    line = " ".join(plain_text(headline).split())
    quoted = _TITLE_IN_SENTENCE.findall(line)
    if len(quoted) != 1:
        return None
    title = quoted[0].strip(" ,.")
    names = [name for name in (plain_text(name).strip() for name in categories.split("\n"))
             if name and name.casefold() not in _PLAIN_CATEGORIES and name.casefold() not in title.casefold()]
    named = [name for name in names if name.casefold() in line.casefold()]
    chosen = named if len(named) == 1 else names if len(names) == 1 else []
    return (chosen[0], title) if chosen else None


def review_verdict(text: str) -> str:
    """The rating or verdict in the reviewer's own words; '' when the review gives none."""
    labelled = _LABELLED.search(text)
    if labelled:
        stated = labelled[1].split(" | ")[0].strip(" .")
        fraction = _FRACTION.search(stated)
        return _fraction(fraction) if fraction else stated[:VERDICT_LENGTH].strip()
    stars = _STARS.search(text)
    if stars:
        return stars[0]
    fraction = [*_FRACTION.finditer(text[-500:])]
    if fraction:
        return _fraction(fraction[-1])
    worded = [*_WORDED.finditer(text[-400:])]
    return worded[-1][1][:1].upper() + worded[-1][1][1:] if worded else ""


def _fraction(match: re.Match[str]) -> str:
    return f"{match[1].replace(',', '.')} / {match[2]}"


def post_review(
    feed: Mapping[str, str], entry: Mapping[str, str], body: str, posted: date, *, every_post: bool,
) -> Review | None:
    link = entry.get("link", "").strip()
    several = _feature_subject(entry.get("title", ""))
    subject = several or review_subject(entry.get("title", ""))
    if subject is None and every_post:
        filed = filed_subject(entry.get("title", ""), entry.get("categories", ""))
        subject = (*filed, True) if filed else None
    if subject is None or not link.startswith(("https://", "http://")):
        return None
    artist, title, marked = subject
    if is_reissue(title):
        return None
    site = feed["name"].removesuffix(" Album Reviews")
    verdict = "" if several else scale_rating(site, review_verdict(plain_text(body)))
    if not (marked or every_post or verdict):
        return None
    image = entry.get("image", "").strip()
    return Review(
        feed.get("source") or f"feed:{feed['name']}", site, link[:2048], artist, title, verdict,
        image[:2048] if image.startswith("https://") else "", posted,
    )
