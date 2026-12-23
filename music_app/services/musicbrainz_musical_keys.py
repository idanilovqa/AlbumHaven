"""A classical title's key in any common naming system, read as one key (matcher 12).

"Symphony No.2 in D", "Symphonie no. 2 en Ré majeur", "Sinfonie Nr. 2 D-Dur", "Симфония № 2 ре мажор" and
"交響曲第2番 ニ長調" name one key: tonic, accidental and mode. English letters with sharp and flat in words or
signs; German (H is B natural, B is B flat, -is sharp, -es/-s flat, Dur, Moll); fixed-do solfege in Italian,
Spanish, Portuguese and French (ut, dièse, bémol, majeur); Russian; Dutch and Scandinavian (cis, bes, dur, moll,
groot, klein); Japanese (嬰/変, ハ-ロ, 長調/短調).

A note name is a key only in key context: before a mode word ("ре мажор", "D-Dur"), or after "in", "en", "em" or
"в" and before punctuation, the title's end, an accidental or a catalogue word. "La Mer", "Do You Remember" and
"Track in A Box" name no key.

``key_forms`` gives a title's comparable forms with its key and its work words (genre, number, opus) in one
language; a missing mode gives a form for either mode. Pure text work: nothing is looked up.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

Key = tuple[str, str, "str | None"]

_LETTERS = {letter: (letter, "") for letter in "abcdefg"}
# English flats written with a "b" ("Eb", "Bb").
_ENGLISH_FLATS = {letter + "b": (letter, "flat") for letter in "abcdefg"}
# German and Dutch names; "b" and "h" are read the German way only beside Dur or Moll.
_GERMAN = {"h": ("b", ""), "b": ("b", "flat"), "bes": ("b", "flat"), "es": ("e", "flat"), "as": ("a", "flat"),
           **{letter + "is": (letter, "sharp") for letter in "cdefgah"},
           **{letter + "es": (letter, "flat") for letter in "cdfg"}}
_GERMAN["his"] = ("b", "sharp")
_SOLFEGE = {"do": "c", "ut": "c", "re": "d", "mi": "e", "fa": "f", "sol": "g", "la": "a", "si": "b",
            "до": "c", "ре": "d", "ми": "e", "фа": "f", "соль": "g", "ля": "a", "си": "b"}
_ACCIDENTALS = {**dict.fromkeys(("sharp", "diese", "diesis", "sostenido", "sustenido", "диез"), "sharp"),
                **dict.fromkeys(("flat", "bemol", "bemolle", "бемоль"), "flat")}
_MODES = {**dict.fromkeys(("major", "majeur", "maggiore", "mayor", "maior", "groot", "grote", "мажор", "мажоре"),
                          "major"),
          **dict.fromkeys(("minor", "mineur", "minore", "menor", "klein", "kleine", "минор", "миноре"), "minor")}
_GERMAN_MODES = {"dur": "major", "moll": "minor"}
_IN_WORDS = frozenset(("in", "en", "em", "в"))
# Words that may follow a key with no mode: a catalogue number ("in D, Op. 36" reads "in d op 36").
_AFTER_KEY = frozenset(("op", "opus", "bwv", "k", "kv", "hob", "rv", "woo", "d", "no", "nr", "соч"))
_JAPANESE = re.compile(r"([嬰変]?)([ハニホヘトイロ])([長短])調")
_JAPANESE_TONICS = dict(zip("ハニホヘトイロ", "cdefgab"))
_TOKEN = re.compile(r"\w+|[^\w\s]")
_SIGNS = (("\u266d", " flat"), ("\u266f", " sharp"))
_SHARP_SIGN = re.compile(r"(?<=[A-Ga-g])#")
_NUMERO = re.compile(r"\bn\s*\.?\s*[º°o]\s*\.?(?=\s*\d)", re.IGNORECASE)
# A work's words in other languages, as English: "Symphonie no." and "Sinfonie Nr." are "symphony no".
_WORK_WORDS = {**dict.fromkeys(("symphony", "symphonie", "sinfonie", "sinfonia", "symfonie", "symfoni", "симфония"),
                               "symphony"),
               **dict.fromkeys(("concerto", "konzert", "concert", "concierto", "концерт"), "concerto"),
               **dict.fromkeys(("sonata", "sonate", "соната"), "sonata"),
               **dict.fromkeys(("quartet", "quatuor", "quartett", "quartetto", "cuarteto", "kwartet", "квартет"),
                               "quartet"),
               **dict.fromkeys(("no", "nr", "n", "num", "№"), "no"),
               **dict.fromkeys(("op", "opus", "соч"), "op")}


def _tokens(title: object) -> list[str]:
    text = str(title or "")
    for sign, word in _SIGNS:
        text = text.replace(sign, word)
    text = _SHARP_SIGN.sub(" sharp", text)
    text = _NUMERO.sub(" no ", unicodedata.normalize("NFKC", text))
    text = "".join(ch for ch in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(ch))
    return _TOKEN.findall(text)


def _words_from(tokens: list[str], start: int) -> list[tuple[int, str]]:
    """The words from ``start`` with their indexes, hyphens skipped ("ми-бемоль", "Es-Dur")."""
    return [(index, token) for index, token in enumerate(tokens) if index >= start and token != "-"]


def _read_key(tokens: list[str], start: int) -> tuple[Key, int] | None:
    """The key whose tonic is ``tokens[start]``, and the index after it; None outside key context."""
    words = _words_from(tokens, start)[:4]
    if not words:
        return None
    tonic_word = words[0][1]
    rest = words[1:]
    accidental = ""
    if rest and rest[0][1] in _ACCIDENTALS:
        accidental = _ACCIDENTALS[rest[0][1]]
        rest = rest[1:]
    mode_word = rest[0][1] if rest else None
    german = mode_word in _GERMAN_MODES
    if german and not accidental and tonic_word in _GERMAN:
        tonic, accidental = _GERMAN[tonic_word]
    elif tonic_word in _LETTERS:
        tonic = _LETTERS[tonic_word][0]
    elif tonic_word in _ENGLISH_FLATS and not accidental:
        tonic, accidental = _ENGLISH_FLATS[tonic_word]
    elif tonic_word in _SOLFEGE:
        tonic = _SOLFEGE[tonic_word]
    elif tonic_word in _GERMAN and not accidental:
        tonic, accidental = _GERMAN[tonic_word]
    else:
        return None
    mode = _GERMAN_MODES.get(mode_word) or _MODES.get(mode_word)
    end = (rest[0][0] + 1) if mode else ((words[1][0] + 1) if accidental and len(words) > 1 else words[0][0] + 1)
    if mode:
        return (tonic, accidental, mode), end
    preceded = start > 0 and tokens[start - 1] in _IN_WORDS
    following = tokens[end] if end < len(tokens) else None
    if preceded and (following is None or not following.isalnum() or following in _AFTER_KEY
                     or (following.isdigit())):
        return (tonic, accidental, None), end
    return None


def _find_key(tokens: list[str]) -> tuple[Key, int, int] | None:
    """The first key in ``tokens``: (key, start, end), the start taking a preceding "in" along."""
    for start, token in enumerate(tokens):
        if not token.isalnum():
            continue
        found = _read_key(tokens, start)
        if found:
            key, end = found
            return key, start - 1 if start and tokens[start - 1] in _IN_WORDS else start, end
    return None


def musical_key(title: object) -> Key | None:
    """The title's key: (tonic a-g, "", "sharp" or "flat", "major", "minor" or None); None without one."""
    return _musical_key(str(title or ""))


@lru_cache(maxsize=8192)
def _musical_key(title: str) -> Key | None:
    japanese = _JAPANESE.search(title)
    if japanese:
        accidental = {"嬰": "sharp", "変": "flat"}.get(japanese.group(1), "")
        return _JAPANESE_TONICS[japanese.group(2)], accidental, "major" if japanese.group(3) == "長" else "minor"
    found = _find_key(_tokens(title))
    return found[0] if found else None


def _numbers(tokens: list[str]) -> dict[str, str]:
    """A title's catalogue and work numbers by marker: {"op": "22", "no": "1", "bwv": "12"}."""
    found: dict[str, str] = {}
    for index, token in enumerate(tokens):
        marker = "no" if token in ("no", "nr", "n", "num", "№", "#") else ("op" if token in ("op", "opus", "соч")
                                                                          else token)
        if marker not in _AFTER_KEY and marker not in ("no", "op"):
            continue
        rest = [word for word in tokens[index + 1:index + 3] if word != "."]
        if rest and rest[0].isdigit():
            found.setdefault(marker, rest[0])
    return found


@lru_cache(maxsize=8192)
def _work(title: str) -> tuple[bool, frozenset[tuple[str, str]]]:
    """Whether the title names a classical work, and its numbers by marker: a box set's every title is compared
    with every other."""
    tokens = _tokens(title)
    numbers = _numbers(tokens)
    return (musical_key(title) is not None or any(_WORK_WORDS.get(token) not in (None, "no") for token in tokens)
            or bool(set(numbers) - {"no", "d"})), frozenset(numbers.items())


def names_a_work(title: object) -> bool:
    """The title names a classical work: a key, a work word ("Sonata") or a catalogue number ("Op. 22")."""
    return _work(str(title or ""))[0]


def works_differ(one: object, other: object) -> bool:
    """Two titles naming classical works that are other works: a catalogue or work number under one marker
    differs ("Op. 22" and "Op. 44", "No. 40" and "No. 41"), or their keys differ."""
    if not (names_a_work(one) and names_a_work(other)):
        return False
    first, second = (dict(_work(str(title or ""))[1]) for title in (one, other))
    return keys_differ(one, other) or any(first[marker] != second[marker] for marker in set(first) & set(second))


def same_work(one: object, other: object) -> bool:
    """Two titles naming one classical work: a key or a number under one marker agrees and none differs."""
    return not works_differ(one, other) and bool(
        _work(str(one or ""))[1] & _work(str(other or ""))[1] or (musical_key(one) and musical_key(other)))


def keys_differ(one: object, other: object) -> bool:
    """Both titles name a key, and the keys differ in tonic, accidental or a mode both state."""
    first, second = musical_key(one), musical_key(other)
    if not (first and second):
        return False
    return first[:2] != second[:2] or bool(first[2] and second[2] and first[2] != second[2])


def key_forms(title: object) -> set[str]:
    """The title's forms with its key as one word and its work words in English, one for each mode when the
    title states none; empty when it names no key."""
    text = _JAPANESE.sub(lambda found: " key ", str(title or ""))
    key = musical_key(title)
    if key is None:
        return set()
    tokens = _tokens(text)
    found = None if text != str(title or "") else _find_key(tokens)
    if found:
        tokens = tokens[:found[1]] + ["key"] + tokens[found[2]:]
    words = [_WORK_WORDS.get(token, token) for token in tokens if token.isalnum()]
    modes = (key[2],) if key[2] else ("major", "minor")
    return {" ".join("key" + key[0] + key[1] + mode if word == "key" else word for word in words) for mode in modes}
