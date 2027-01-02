"""One key for a name however a source writes it: edition labels, guests, case, accents and alphabets aside."""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache

from music_app.services.music_identity_matching import transliterate_cyrillic
from music_app.services.name_repair import kana_as_latin, script_parts, short_vowels

# How a name's key says that a guest follows; migration 0743 has the same rule.
GUEST_WORDS = ("feat", "ft", "featuring")
_GUEST_IN_KEY = re.compile(rf"(.+?) (?:{'|'.join(GUEST_WORDS)}) .")
_FEATURED = re.compile(r"\s*[\(\[]\s*(?:feat|ft|featuring)\b\.?[^)\]]*[\)\]]|\s+(?:feat\.|ft\.|featuring\s).*$", re.I)
# The same recording under another label. Live, demo, acoustic and remix are other recordings and stay in the key.
_SAME_RECORDING = (r"(?:\d{4}\s+)?(?:digital(?:ly)?\s+)?re-?master(?:ed)?(?:\s+(?:version|edition))?(?:\s+\d{4})?"
                   r"|explicit|clean|album version|single|ep|bonus track")
_TITLE_LABEL = re.compile(rf"\s*[\(\[]\s*(?:{_SAME_RECORDING})\s*[\)\]]|\s+-\s+(?:{_SAME_RECORDING})\s*$", re.I)
_EDITION = (r"[^)\]]*\b(?:edition|deluxe|expanded|re-?master(?:ed)?|re-?issue|bonus|explicit|anniversary|digipak"
            r"|limited|version)\b[^)\]]*")
# A disc of the album with its own name: "(Disc 2: Name)", "(Disc 1) - Name", "- CD 2 - Name", "(Disc Two)", "- Bonus Disc".
# A live or instrumental disc stays another recording.
_DISC = r"(?:cd|dis[ck])\s*\.?\s*(?:\d+|[ivx]+|one|two|three|four|five|six)\b"
_NAMED_DISC = (rf"(?!.*\b(?:remix(?:ed)?|live|demos?|acoustic|orchestral|instrumentals?)\b)(?:"
               rf"\s*[\(\[]\s*{_DISC}[^)\]]*[\)\]](?:\s*[-–—:]\s+.*)?|\s+[-–—]\s+{_DISC}.*"
               r"|\s+[-–—]\s+(?:bonus|extra)\s+(?:dis[ck]|cd))\s*$")
_ALBUM_LABEL = re.compile(
    rf"\s*[\(\[](?![^)\]]*\b(?:remix(?:ed)?|live|demos?|acoustic|orchestral|instrumental)\b){_EDITION}[\)\]]|\s*[\(\[,]?\s*\b(?:cd|dis[ck])\s*\.?\s*(?:\d+|[ivx]+)\s*[\)\]]?\s*$"
    # Whose pressing it is: "[2004, Example Records XX 0000 CD]".
    r"|\s*\[(?![^\]]*\b(?:remix(?:ed)?|live|demos?|acoustic|orchestral|instrumental|vol|volume|part|pt)\b)"
    r"[^\]]*(?:\b[a-z]{2,5}[ .-]?\d{2,}|\b\d{5,})(?:\s*cd)?\s*\]"
    rf"|\s+-\s+(?:single|ep|(?:\d{{4}}\s+)?re-?master(?:ed)?)\s*$|{_NAMED_DISC}", re.I)
OTHER_RECORDING = re.compile(
    r"\b(?:remix(?:ed|es)?|live|demos?|acoustic|orchestral|instrumentals?|unplugged|karaoke|концерт\w*|акусти\w*)\b", re.I)
NUMBER_WORDS = {word: index for index, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
NUMBER_WORDS.update({word: 10 * index for index, word in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2)})
NUMBERS = {word: str(number) for number, words in enumerate((
    "one i", "two ii", "three iii", "four iv", "five v", "six vi", "seven vii", "eight viii", "nine ix", "ten x"), 1)
    for word in words.split()}
# "Seventh" and "7th" are "7". "First", "second" and "third" are words of too many names to be numbers.
_ORDINALS = {word: str(number) for number, word in enumerate(
    "fourth fifth sixth seventh eighth ninth tenth".split(), 4)}
_ORDINAL = re.compile(r"^(\d+)(?:st|nd|rd|th)$")
# What some players put before a title: "07. ", "VIII. ".
TITLE_NUMBER = re.compile(r"^\s*(?:\d{1,3}\s*[.\-)]|[IVXLC]+\.)\s*(?=\S)")
TITLE_NOTE = re.compile(r"\s*[(\[][^()\[\]]*[)\]]\s*$")
# "02 Song", "IV - Song": a track number left in the title.
_LEADING_PLACE = re.compile(r"^\s*(?:0\d\s+|[IVXLC]+\s+-\s+)(?=\S)")
_SHORT_WORDS = {"pt": "part", "pts": "parts", "vol": "volume", "mr": "mister"}
_TENS_AND_ONE = re.compile(r"\b(twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)"
                           r" (one|two|three|four|five|six|seven|eight|nine)\b")
# "№1" and "No. 1" are "1".
NUMBER_SIGN = re.compile(r"\bno ?(?=\d)")
# Two spellings of one name are at least this alike.
SAME_SPELLING = 0.86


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


def plain_words(key: str) -> list[str]:
    """A key's words with numbers as digits ("twenty five", "iv") and "pt" as "part"."""
    key = _TENS_AND_ONE.sub(lambda said: str(NUMBER_WORDS[said[1]] + NUMBER_WORDS[said[2]]), NUMBER_SIGN.sub("", key))
    return [NUMBERS.get(word) or _ORDINALS.get(word) or _SHORT_WORDS.get(word)
            or str(NUMBER_WORDS.get(word, _ORDINAL.sub(r"\1", word)))
            for word in key.split()]


def numbers_in(key: str) -> list[str]:
    return [str(int(word)) for word in plain_words(key) if word.isdecimal()]


def alike(left: str, right: str, least: float = SAME_SPELLING) -> bool:
    matcher = SequenceMatcher(None, left, right, autojunk=False)
    return matcher.real_quick_ratio() >= least and matcher.quick_ratio() >= least and matcher.ratio() >= least


def within_typo_distance(a: str, b: str) -> bool:
    """One edit for 5 to 9 characters, two from 10, a swap counting once."""
    limit = 1 if 5 <= min(len(a), len(b)) <= 9 else 2 if min(len(a), len(b)) >= 10 else 0
    if not limit or abs(len(a) - len(b)) > limit:
        return False
    previous2, previous = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        current = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a[i - 1] != b[j - 1]))
            if previous2 and i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                current[j] = min(current[j], previous2[j - 2] + 1)
        previous2, previous = previous, current
    return previous[-1] <= limit


@lru_cache(maxsize=262144)
def artist_key(value: object) -> str:
    key = name_key(value)
    return key.removeprefix("the ") or key


def main_artist_key(key: str) -> str:
    """The key of the artist a guest is named beside ("band feat guest"); empty for a name without a guest."""
    named = _GUEST_IN_KEY.match(key)
    return named[1] if named else ""


# A guest beside an artist ("Band feat. Guest"), and in a title, in brackets or up to the next one.
_ARTIST_AND_GUEST = re.compile(r"(.*\w.*?)\s*[(\[]?\s*\b(?:feat|ft|featuring)\b\.?\s+([^)\]]+)[)\]]?\s*", re.I)
_GUEST_IN_TITLE = re.compile(r"\s*[(\[]\s*(?:feat|ft|featuring)\b\.?\s*([^)\]]+)[)\]]|\s+(?:feat\.|ft\.|featuring\s)\s*([^(\[]*[^(\[\s])", re.I)


def with_guest_in(place: str, artist: str, title: str) -> tuple[str, str]:
    """The names with the guest where `place` says: "artist" ("Band feat. Guest", "Song") or "title" ("Band",
    "Song (feat. Guest)"). Names without a guest stay as they are."""
    beside, inside = _ARTIST_AND_GUEST.fullmatch(artist), _GUEST_IN_TITLE.search(title)
    if place == "artist":
        bare = _GUEST_IN_TITLE.sub("", title).strip()
        if inside and bare:
            return artist if beside else f"{artist} feat. {(inside[1] or inside[2]).strip()}", bare
    elif beside:
        return beside[1].strip(), title if inside else f"{title} (feat. {beside[2].strip()})"
    return artist, title


def without_guest(title: str) -> str:
    return _FEATURED.sub("", title)


@lru_cache(maxsize=262144)
def title_key(value: object) -> str:
    text = str(value or "")
    return name_key(_TITLE_LABEL.sub("", without_guest(text)).strip() or text)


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
