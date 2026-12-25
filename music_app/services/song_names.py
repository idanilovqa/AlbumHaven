"""One key for a name however a source writes it: edition labels, guests, case, accents and alphabets aside."""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

from music_app.services.cover_provider_matching import transliterate_cyrillic
from music_app.services.name_repair import kana_as_latin, script_parts, short_vowels

_FEATURED = re.compile(r"\s*[\(\[]\s*(?:feat|ft|featuring)\b\.?[^)\]]*[\)\]]|\s+(?:feat\.|ft\.|featuring\s).*$", re.I)
# The same recording under another label. Live, demo, acoustic and remix are other recordings and stay in the key.
_SAME_RECORDING = (r"(?:\d{4}\s+)?(?:digital(?:ly)?\s+)?re-?master(?:ed)?(?:\s+(?:version|edition))?(?:\s+\d{4})?"
                   r"|explicit|clean|album version|single|ep|bonus track")
_TITLE_LABEL = re.compile(rf"\s*[\(\[]\s*(?:{_SAME_RECORDING})\s*[\)\]]|\s+-\s+(?:{_SAME_RECORDING})\s*$", re.I)
_EDITION = (r"[^)\]]*\b(?:edition|deluxe|expanded|re-?master(?:ed)?|re-?issue|bonus|explicit|anniversary|digipak"
            r"|limited|version)\b[^)\]]*")
_ALBUM_LABEL = re.compile(
    rf"\s*[\(\[](?![^)\]]*\b(?:remix(?:ed)?|live|demos?|acoustic|orchestral|instrumental)\b){_EDITION}[\)\]]|\s*[\(\[,]?\s*\b(?:cd|dis[ck])\s*\.?\s*\d+\s*[\)\]]?\s*$"
    r"|\s+-\s+(?:single|ep|(?:\d{4}\s+)?re-?master(?:ed)?)\s*$", re.I)
OTHER_RECORDING = re.compile(
    r"\b(?:remix(?:ed|es)?|live|demos?|acoustic|orchestral|instrumentals?|unplugged|karaoke|концерт\w*|акусти\w*)\b", re.I)
NUMBERS = {word: str(number) for number, words in enumerate((
    "one i", "two ii", "three iii", "four iv", "five v", "six vi", "seven vii", "eight viii", "nine ix", "ten x"), 1)
    for word in words.split()}
# What some players put before a title: "07. ", "VIII. ".
TITLE_NUMBER = re.compile(r"^\s*(?:\d{1,3}\s*[.\-)]|[IVXLC]+\.)\s*(?=\S)")
TITLE_NOTE = re.compile(r"\s*[(\[][^()\[\]]*[)\]]\s*$")
# "02 Song": a track number left in the title.
_LEADING_PLACE = re.compile(r"^\s*0\d\s+(?=\S)")
SHORT_WORDS = {"pt": "part", "pts": "parts", "vol": "volume"}


def name_key(value: object) -> str:
    """One spelling for a name: case, accents, punctuation, "&" and Cyrillic aside; other scripts stay."""
    text = unicodedata.normalize("NFKC", str(value or "")).replace("&", " and ").replace("'", "").replace("’", "")
    folded = (text if text.isascii() else unicodedata.normalize("NFKD", transliterate_cyrillic(text))).casefold()
    words = "".join(
        " " if not (char.isalnum() or unicodedata.combining(char)) else char
        for char in folded if not "\u0300" <= char <= "\u036f"
    ).split()
    # A name made only of symbols ("?") is still a name.
    return " ".join(words) or "".join(str(value or "").split())


@lru_cache(maxsize=262144)
def artist_key(value: object) -> str:
    key = name_key(value)
    return key.removeprefix("the ") or key


@lru_cache(maxsize=262144)
def title_key(value: object) -> str:
    text = str(value or "")
    return name_key(_TITLE_LABEL.sub("", _FEATURED.sub("", text)).strip() or text)


@lru_cache(maxsize=65536)
def album_key(value: object) -> str:
    text = str(value or "")
    previous = None
    stripped = text
    while stripped != previous:
        previous, stripped = stripped, _ALBUM_LABEL.sub("", stripped)
    return name_key(stripped.strip() or text)


@lru_cache(maxsize=262144)
def other_title_keys(title: str) -> tuple[str, ...]:
    """Keys of a title's parts in each script, and of its kana in Latin letters. Latin keys have short vowels."""
    parts = script_parts(title)
    whole = TITLE_NOTE.sub("", title).strip()
    named = [] if OTHER_RECORDING.search(title) else [whole] if whole else []
    # "Suite, Part 3: Song" is also "Song".
    named += [name.rpartition(": ")[2] for name in (title, *named) if ": " in name]
    keys = [title_key(name) for name in named if name != title]
    keys += [title_key(part) for part in parts]
    keys += [short_vowels(key) for key in (*keys, title_key(title)) if key.isascii()]
    keys += [kana_as_latin(part) for part in (parts[1:] or (title,)) if not part.isascii()]
    return tuple(dict.fromkeys(key for key in keys if key))


def plain_titles(title: str) -> tuple[str, ...]:
    """The title, then without the number before it, then without a closing note that names no other recording."""
    numbered = _LEADING_PLACE.sub("", TITLE_NUMBER.sub("", title)).strip() or title
    bare = numbered if OTHER_RECORDING.search(numbered) else TITLE_NOTE.sub("", numbered).strip() or numbered
    return tuple(dict.fromkeys((title, numbered, bare)))
