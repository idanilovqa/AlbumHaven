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

_QUOTED_REVIEW = re.compile(r"^(.{2,60}?)\s+[-–—:]\s+[‘“'\"](.{1,80}?)[’”'\"]\s+(?:(?:album|ep)\s+)?review\b", re.I)
_LEAD = re.compile(r"^(?:album\s+)?review\s*[:–—-]\s*", re.I)
# A concert review names a date and a venue where an album would stand.
_CONCERT = re.compile(r"^(?:live|concert|gig|show|festival)\s+reviews?\b", re.I)
# "Artist finds a new voice on 'Title'": what stands before the album is a sentence, not a name.
_SENTENCE = re.compile(r"\s(?:on|with|in|for|from|to|at|by|about)\s+[‘“\"«]", re.I)
_TAIL = re.compile(r"\s*(?:[(\[][^)\]]*review[^)\]]*[)\]]|[-–—|:]?\s*\b(?:album\s+)?review)\s*$", re.I)
_YEAR = re.compile(r"\s*[(\[]\s*(?:19|20)\d\d\s*[)\]]\s*$")
_QUOTED = re.compile(r"^(.{2,60}?)\s*[-–—:]?\s+[‘“\"«](.{1,90}?)[’”\"»]$")
_DASHED = re.compile(r"^(.{2,60}?)\s+[-–—]\s+(.{1,90})$")
_NEWS = re.compile(
    r"\b(?:announc|unveil|reveal|releas|launch|shar|premier|stream|tour|interview|video|single|sign|watch|listen)\w*", re.I)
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
    said = bool(re.search(r"\breview", line, re.I))
    line = _TAIL.sub("", _LEAD.sub("", line))
    dated = bool(_YEAR.search(line))
    line = _YEAR.sub("", line).strip()
    named = _QUOTED.match(line) or _DASHED.match(line)
    if not named or (_NEWS.search(line) and not said) or _LIST.search(line) or _SENTENCE.search(line):
        return None
    # A column's name before the artist ("Some Column: Artist") is not part of the name.
    artist = named[1].rsplit(": ", 1)[-1].strip(" -–—:")
    # A sentence about the album ("Artist finds a new voice on 'Title'") names no artist that can be trusted.
    if not artist or len(artist.split()) > ARTIST_WORDS or re.search(r"\breviews?\b", artist, re.I):
        return None
    return artist, named[2].strip(" '\"‘’“”-–—"), said or dated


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
    subject = review_subject(entry.get("title", ""))
    if subject is None or not link.startswith(("https://", "http://")):
        return None
    artist, title, marked = subject
    verdict = review_verdict(plain_text(body))
    if not (marked or every_post or verdict):
        return None
    image = entry.get("image", "").strip()
    return Review(
        feed.get("source") or f"feed:{feed['name']}", feed["name"], link[:2048], artist, title, verdict,
        image[:2048] if image.startswith("https://") else "", posted,
    )
