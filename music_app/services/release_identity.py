"""One identity per album across release feeds and shops: normalised artist plus core title."""
from __future__ import annotations

import html
import re
import unicodedata
from datetime import date

_FOLDS = str.maketrans({"æ": "ae", "Æ": "AE", "ø": "o", "Ø": "O", "ð": "d", "ß": "ss", "ł": "l", "œ": "oe"})
_EDITION_WORDS = (
    r"anniversary|anniv|remaster|remix|edition|deluxe|expanded|reissue|re-issue|signed|testpressing|syeor|mono mix|"
    r"stereo mix|atmos|vinyl|marbled|splatter|\b\d*lps?\b|\b\d*cds?\b|digipa|blu-?ray|gold|pre-?order|bonus|limited|ltd"
)
_BRACKETED_EDITION = re.compile(r"[\(\[][^\)\]]*(?:" + _EDITION_WORDS + r")[^\)\]]*[\)\]]?", re.I)
_TRAILING_EDITION = re.compile(
    r"[\s:\-–]+(?:\d+\w*\.?\s+(?:anniversary|anniv)|(?:20\d\d\s+)?remaster|(?:20\d\d\s+)?(?:stereo )?(?:re)?mix(?:es|ed)?\b|"
    r"limited edition|deluxe edition|special edition|expanded edition|- ?(?:ep|single)$|ep$).*$", re.I,
)
_COLOUR = (r"(?:transparent|trans\.|translucent|clear|cloudy|crystal|galaxy|marbled?|smoke|hot|bone|blood|neon|dark|light|red|orange|yellow|"
           r"green|blue|purple|violet|pink|brown|black|white|grey|gray|gold|silver|bronze|copper|magenta|turq(?:uo|ou|o)ise|w/|and|&)")
_TRAILING_COLOUR = re.compile(rf"(?:[\s/]+{_COLOUR})+$", re.I)


def normalize_text(value: str) -> str:
    text = unicodedata.normalize("NFKD", html.unescape(value or "").translate(_FOLDS))
    text = "".join(char for char in text if not unicodedata.combining(char)).lower()
    text = text.replace("&", " and ").replace("'", "").replace("\u2019", "")
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def plain_title(title: str) -> str:
    """The album's title as written, without edition wording: what the databases are asked for."""
    plain = html.unescape(title or "")
    stripped = _TRAILING_EDITION.sub("", _BRACKETED_EDITION.sub("", plain)).strip(" -–:")
    return stripped if normalize_text(stripped) else plain.strip()


def title_without_colour(title: str) -> str:
    """"Curse Of Cain Orange" without its pressing's colour. Only a second guess: some albums are named for a colour."""
    return _TRAILING_COLOUR.sub("", title).strip() or title


def core_title(title: str) -> str:
    """The title without edition wording, so a reissue and its album share one identity."""
    return normalize_text(plain_title(title))


def artist_identity(artist: str) -> str:
    name = re.sub(r"^the ", "", normalize_text(artist))
    return re.sub(r" (?:and|feat|featuring|ft|with) (?:the|friends|his) .*$", "", name)


def release_identity_key(artist: str, title: str) -> str:
    return artist_identity(artist) + "|" + re.sub(r"^the ", "", core_title(title))


def date_precision(value: str) -> tuple[date, str] | None:
    parts = value.split("-")
    try:
        numbers = [int(part) for part in parts]
        if len(numbers) == 3:
            return date(*numbers), "day"
        if len(numbers) == 2:
            return date(numbers[0], numbers[1], 1), "month"
        if len(numbers) == 1:
            return date(numbers[0], 1, 1), "year"
    except ValueError:
        return None
    return None
