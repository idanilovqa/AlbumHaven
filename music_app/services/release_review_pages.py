"""What a site's pages say that its feed does not: a review's rating, and Pitchfork's list of all its reviews.

Ratings are kept as the site writes them and also on one scale of 0 to 100, so reviews of sites that count
differently can be sorted together.
"""
from __future__ import annotations

import html
import json
import re

from music_app.services.release_mentions import plain_text

_RATED_LABEL = re.compile(r'aria-label="Rated\s+(\d{1,3}(?:\.\d+)?)\s+out of\s+(5|10|100)"', re.I)
_MUSIC_RATING = re.compile(r'"musicRating":\{[^{}]*"score":(\d{1,2}(?:\.\d+)?)')
_REVIEW_RATING = re.compile(r'"reviewRating"\s*:\s*\{([^{}]*)\}')
_RATING_NUMBER = re.compile(r'"(ratingValue|bestRating)"\s*:\s*"?(\d{1,3}(?:\.\d+)?)')
_STAR_BOX = re.compile(r'class="[^"]*\barticle-review__stars\b[^"]*"[^>]*>(.*?)(?=</section|<article|<p[\s>]|$)', re.S)
_STAR = re.compile(r'class="c-svg\s*(article-review__star--[a-z-]+)?\s*"')
_ARTICLE_SCORE = re.compile(r"<(?:strong|b)>\s*(\d{1,2}(?:\.\d)?)\s*/\s*(5|10)\s*</(?:strong|b)>", re.I)
_META = re.compile(r"<meta\b[^>]*>", re.I)
_NAMES_PICTURE = re.compile(r'(?:property|name)="og:image"', re.I)
_CONTENT = re.compile(r'\bcontent="([^"]+)"', re.I)
_PITCHFORK_STATE = "window.__PRELOADED_STATE__ ="

_VERDICT_FRACTION = re.compile(r"^\s*(\d{1,3}(?:[.,]\d+)?)\s*/\s*(5|10|100)\b")
_WORDED_SCORES = (
    (re.compile(r"essential listening|strongly recommended|настоятельно", re.I), 95),
    (re.compile(r"highly recommended|очень рекомендую", re.I), 90),
    (re.compile(r"\brecommended\b|рекомендую", re.I), 80),
    # Angry Metal Guy's words for its own numbers, from 5.0 down.
    # A verdict may end in "!", "…" or a footnote's digit, and a double review opens with "Consensus:".
    *((re.compile(rf"^\s*(?:consensus:\s*)?{word}\s*[!….]*\s*\d?\s*$", re.I), score) for word, score in (
        ("iconic", 100), ("excellent", 90), ("great", 80), ("very good", 70), ("good", 60), ("mixed", 50),
        ("disappointing", 40), ("bad", 30), ("embarrassing", 20))),
)
# Sites whose rating is sometimes the word of their own published scale: the card prints the number it stands for.
_SCALE_WORD_SITES = {"Angry Metal Guy"}


def scale_rating(site: str, verdict: str) -> str:
    """The number a site's own scale word stands for, as "3.0 / 5"; the verdict unchanged for anything else."""
    if site not in _SCALE_WORD_SITES or _VERDICT_FRACTION.match(verdict):
        return verdict
    score = next((score for pattern, score in _WORDED_SCORES[3:] if pattern.search(verdict)), None)
    return verdict if score is None else f"{score / 20:.1f} / 5"


def verdict_score(verdict: str) -> int | None:
    """A rating or verdict on the common scale of 0 to 100; None when it states no measure."""
    fraction = _VERDICT_FRACTION.match(verdict)
    if fraction:
        value, best = float(fraction[1].replace(",", ".")), int(fraction[2])
        return round(value * 100 / best) if value <= best else None
    stars = re.fullmatch(r"\s*([★✭]*)([☆✩]*)\s*", verdict)
    if stars and verdict.strip():
        return round(len(stars[1]) * 100 / len(verdict.strip()))
    if re.search(r"\b(?:not|hardly|cannot be|can't be)\s+(?:\w+\s+)?recommended\b", verdict, re.I):
        return None
    return next((score for pattern, score in _WORDED_SCORES if pattern.search(verdict)), None)


def _number(value: str) -> str:
    return value[:-2] if value.endswith(".0") else value


def page_verdict(document: str) -> str:
    """The rating a review page prints in its markup, as "8 / 10"; '' when it prints none we know."""
    labelled = _RATED_LABEL.search(document)
    if labelled:
        return f"{_number(labelled[1])} / {labelled[2]}"
    scored = _MUSIC_RATING.search(document)
    if scored:
        return f"{_number(scored[1])} / 10"
    for rating in _REVIEW_RATING.finditer(document):
        numbers = dict(_RATING_NUMBER.findall(rating[1]))
        if "ratingValue" in numbers:
            best = _number(numbers.get("bestRating", "5"))
            if best in {"5", "10", "100"} and float(numbers["ratingValue"]) <= float(best):
                return f"{_number(numbers['ratingValue'])} / {best}"
    box = _STAR_BOX.search(document)
    if box:
        stars = _STAR.findall(box[1])[:5]
        # A star of a kind not seen before is not guessed at.
        if len(stars) == 5 and set(stars) <= {"article-review__star--active", ""} and any(stars):
            return f"{sum(map(bool, stars))} / 5"
    printed = _ARTICLE_SCORE.search(document)
    return f"{_number(printed[1])} / {printed[2]}" if printed else ""


def page_picture(document: str) -> str:
    """The picture a page names as its own (og:image); '' when it names none."""
    named = next((tag for tag in _META.findall(document) if _NAMES_PICTURE.search(tag)), "")
    address = _CONTENT.search(named)
    url = html.unescape(address[1]).strip() if address else ""
    return url if url.startswith("https://") else ""


def pitchfork_reviews(document: str) -> list[dict[str, str]]:
    """The albums of one page of Pitchfork's review list, from the data the page is drawn with. Its feed names no
    artist and no rating. ValueError when the page no longer holds that data."""
    start = document.find(_PITCHFORK_STATE)
    if start < 0:
        raise ValueError("Pitchfork's list no longer reads as reviews.")
    state, _end = json.JSONDecoder().raw_decode(document[start + len(_PITCHFORK_STATE):].lstrip())
    listed: dict[str, dict[str, str]] = {}
    waiting = [state]
    while waiting:
        node = waiting.pop()
        if isinstance(node, dict):
            rating, artist = node.get("ratingValue"), node.get("subHed")
            if isinstance(rating, dict) and isinstance(artist, dict) and isinstance(node.get("source"), dict):
                address = str(node.get("url") or "")
                title = str(node["source"].get("hed") or "").strip("* ")
                if address.startswith("/reviews/albums/") and title and artist.get("name"):
                    score = rating.get("score")
                    large = ((((node.get("image") or {}).get("segmentedSources") or {}).get("lg") or [{}])[0]).get("url")
                    listed[address] = {
                        "url": f"https://pitchfork.com{address}", "artist": str(artist["name"]), "title": title,
                        "verdict": f"{score} / 10" if isinstance(score, (int, float)) else "",
                        "image": str(large or ""), "date": str(node.get("pubDate") or node.get("date") or ""),
                    }
            waiting.extend(node.values())
        elif isinstance(node, list):
            waiting.extend(node)
    return list(listed.values())


def article_text(document: str) -> str:
    """The page's own article as plain text, without menus and other posts."""
    body = re.search(r"<article\b.*?</article>", document, re.S | re.I)
    return plain_text(re.sub(r"<(script|style)\b.*?</\1>", " ", body[0] if body else document, flags=re.S | re.I))
