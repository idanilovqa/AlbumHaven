"""Other readings of a name: what it said before a wrong code page garbled it, and each script it is written in.

For comparison only. Callers accept a reading when it names something they know; nothing is written back.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

_LATIN = re.compile(r"[A-Za-z]")
_CYRILLIC = re.compile(r"[\u0400-\u04ff]")
_KANA = "\u3041-\u3096\u30a1-\u30fa\u30fc"
_ASIAN_LETTERS = f"{_KANA}\u3005\u4e00-\u9fff\uac00-\ud7af"
_ASIAN = re.compile(f"[{_ASIAN_LETTERS}]")
_ASIAN_PART = re.compile(f"[{_ASIAN_LETTERS}](?:.*[{_ASIAN_LETTERS}])?")
_ONLY_KANA = re.compile(f"[{_KANA}\\s・]+")
# Double-byte text read as a one-byte page always leaves some of these: no letter of any alphabet sits there.
_NOT_LETTERS = re.compile("[\x80-\xbf\u2010-\u203a\u20ac\u2116\u2122]")
_LOOKALIKES = dict(zip("АВЕЅІЈКМНОРСТХУасеіјорхуѕ", "ABESIJKMHOPCTXYaceijopxys"))
_LATIN_LOOKALIKE = str.maketrans(_LOOKALIKES)
_CYRILLIC_LOOKALIKE = str.maketrans({latin: cyrillic for cyrillic, latin in _LOOKALIKES.items()
                                     if cyrillic not in "ЅІЈіјѕ"})

_KANA_ROWS = {
    "": "あいうえお", "k": "かきくけこ", "g": "がぎぐげご", "s": "さしすせそ", "z": "ざじずぜぞ", "t": "たちつてと",
    "d": "だぢづでど", "n": "なにぬねの", "h": "はひふへほ", "b": "ばびぶべぼ", "p": "ぱぴぷぺぽ", "m": "まみむめも",
    "r": "らりるれろ",
}
_SYLLABLES = {kana: row + vowel for row, letters in _KANA_ROWS.items() for kana, vowel in zip(letters, "aiueo")}
_SYLLABLES.update(zip("しじちぢつづふやゆよわをんゔ", "shi ji chi ji tsu zu fu ya yu yo wa o n vu".split()))
_SMALL = dict(zip("ぁぃぅぇぉゃゅょ", "a i u e o ya yu yo".split()))
_LONG_VOWEL = re.compile(r"ou|([aeiou])\1+")


@lru_cache(maxsize=65536)
def repaired_names(value: str) -> tuple[str, ...]:
    """What a garbled name can have said, likeliest first. Empty for a name that is not garbled."""
    if value.isascii():
        return ()
    readings = [_utf8(value), _japanese(value), _cyrillic(value), *_mixed_words(value)]
    return tuple(dict.fromkeys(reading for reading in readings if reading and reading != value))


def script_parts(value: str) -> tuple[str, ...]:
    """The Latin and the Asian part of a name written in both ("Akane (茜)"). Empty for a name in one script."""
    asian = _ASIAN_PART.search(value)
    if asian is None:
        return ()
    latin = (value[:asian.start()] + " " + value[asian.end():]).strip(" ()[]~〜～-/（）")
    return (latin, asian[0]) if _LATIN.search(latin) else ()


def kana_as_latin(value: str) -> str:
    """Kana in Latin letters, long vowels shortened as `short_vowels` does. Empty when other characters, whose
    reading only a dictionary knows, are among them."""
    text = unicodedata.normalize("NFKC", value)
    if not _ONLY_KANA.fullmatch(text):
        return ""
    out = ""
    doubled = False
    for char in text:
        char = chr(ord(char) - 0x60) if "ァ" <= char <= "ヴ" else char
        if char == "っ":
            doubled = True
        elif char in _SMALL:
            small = _SMALL[char]
            stem = out[:-1] if out else ""
            out = stem + (small[1:] if stem.endswith(("sh", "ch", "j")) else small)
        elif char in _SYLLABLES:
            syllable = _SYLLABLES[char]
            out += (syllable[0] if doubled else "") + syllable
            doubled = False
        elif char in "・ \u3000":
            out += " "
    return short_vowels(out)


def short_vowels(value: str) -> str:
    """One spelling for "Kyoto", "Kyouto" and "Kyooto"."""
    return _LONG_VOWEL.sub(lambda found: found[0][0], value)


def _reread(value: str, wrong: str, right: str) -> str:
    try:
        return value.encode(wrong).decode(right)
    except UnicodeError:
        return ""


def _utf8(value: str) -> str:
    return next(filter(None, (_reread(value, page, "utf-8") for page in ("cp1252", "latin-1", "cp1251"))), "")


def _japanese(value: str) -> str:
    if not _NOT_LETTERS.search(value):
        return ""
    for page in ("cp1251", "latin-1", "cp1252"):
        text = _reread(value, page, "cp932")
        # Other text can decode by chance, but then into half-width or private characters.
        if _ASIAN.search(text) and not re.search("[\uff61-\uff9f\ue000-\uf8ff\x80-\xff]", text):
            return text
    return ""


def _cyrillic(value: str) -> str:
    """Windows-1251 read as Latin-1: whole words of accented letters, as no Latin language has."""
    words = re.findall(r"[^\W\d_÷×]+", value)
    if _LATIN.search(value) or not any(len(word) >= 3 for word in words):
        return ""
    return _reread(value, "latin-1", "cp1251") or _reread(value, "cp1252", "cp1251")


def _mixed_words(value: str) -> list[str]:
    """Words mixing Latin and Cyrillic letters: Latin-1 read as Windows-1251 ("Bjшrn"), or a letter typed on the
    other keyboard ("No Оne"). Accents are mostly small letters, so a capital that looks right is the latter."""
    decoded, typed, capital = [], [], False
    for word in value.split(" "):
        cyrillic = _CYRILLIC.findall(word)
        if not cyrillic or not _LATIN.search(word):
            decoded.append(word)
            typed.append(word)
            continue
        latin = _LATIN.findall(word)
        lookalike = word.translate(_LATIN_LOOKALIKE if len(latin) >= len(cyrillic) else _CYRILLIC_LOOKALIKE)
        sound = not (_LATIN.search(lookalike) and _CYRILLIC.search(lookalike))
        capital |= sound and (len(latin) < len(cyrillic) or any(char.isupper() for char in cyrillic))
        decoded.append(_reread(word, "cp1251", "latin-1") or word)
        typed.append(lookalike if sound else word)
    readings = [" ".join(decoded), " ".join(typed)]
    return readings[::-1] if capital else readings
