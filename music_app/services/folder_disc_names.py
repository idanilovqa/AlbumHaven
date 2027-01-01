"""Whether two folder names name different discs, parts or acts of one album: "(CD1)" and "(CD2)" anywhere in the
name, "Disc One" and "Disc Two", "Act I" and "Act II", "Часть 1" and "Часть 2", "1" and "2", "CD" and "DVD".

Read from the names alone. The caller knows that both folders stand under one parent and hold one album.
"""
from __future__ import annotations

import re
from functools import lru_cache

from music_app.services.release_versions import with_digits

# Words for one thing, whatever the language. Folded text writes Cyrillic letters as Latin ones: "Часть" is "chast".
_DISC = "cd|dvd|disc|disk|disco|disque"
_KINDS = {
    "disc": _DISC,
    "part": "part|pt|parte|partie|teil|chast",
    "act": "act|acte|acto|akt|otdelenie|deistvie",
    "volume": "vol|volume|volumen|tom|tomo",
    "side": "side|lado|storona",
}
_NUMERAL = r"0*(\d{1,2}|x{0,1}(?:ix|iv|v?i{1,3}|v)|x)"
_NUMBER_AFTER = {kind: re.compile(rf"(?<![a-z])(?:{words}) ?{_NUMERAL}(?![a-z0-9])") for kind, words in _KINDS.items()}
# "II отделение", "Second Act". Before a word for a disc a plain number counts discs ("2 CD"), so only the Russian
# ordinals' digits are read there ("Второй диск": the counted form is "2 диска").
_NUMBER_BEFORE = {kind: re.compile(rf"(?<![a-z0-9]){_NUMERAL}(?:st|nd|rd|th)? (?:{'disk' if kind == 'disc' else words})(?![a-z0-9])")
                  for kind, words in _KINDS.items()}
_WHOLE_NUMBER = re.compile(_NUMERAL)
_LEADING_NUMBER = re.compile(r"0*(\d{1,2})(?= )")
_ROMAN = {numeral: number for number, numeral in enumerate(
    "i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix".split(), start=1)}
# The number words ``with_digits`` leaves, English ordinals and Spanish.
_WORDS = {word: str(number) for words in (
    "first second third fourth fifth sixth", "uno dos tres cuatro cinco seis", "primero segundo tercero cuarto quinto sexto",
    "primera segunda tercera cuarta quinta sexta") for number, word in enumerate(words.split(), start=1)}
# The discs of one album called by what they are.
_MEDIA = {"cd", "dvd", "bd", "blu ray", "bluray"}


@lru_cache(maxsize=2048)
def _read(name: str) -> tuple[str, dict[str, int]]:
    """The folded folder name and its numbers, read once for each name: a folder is compared with all its siblings."""
    folded = " ".join(_WORDS.get(word, word) for word in with_digits(name).split())
    return folded, _numbers(folded)


def _number(numeral: str) -> int:
    return _ROMAN.get(numeral) or int(numeral)


def _numbers(name: str) -> dict[str, int]:
    """The numbers a folded folder name gives, by what they number."""
    numbers = {}
    for kind in _KINDS:
        if found := _NUMBER_AFTER[kind].search(name) or _NUMBER_BEFORE[kind].search(name):
            numbers[kind] = _number(found.group(1))
    if whole := _WHOLE_NUMBER.fullmatch(name):
        numbers["name"] = _number(whole.group(1))
    if leading := _LEADING_NUMBER.match(name):
        numbers["place"] = int(leading.group(1))
    return numbers


def name_different_discs(left: str, right: str) -> bool:
    """Whether the two folder names give different numbers to the same thing, or are two sides or media of one set."""
    (first, ours), (second, theirs) = _read(left), _read(right)
    if first == second:
        return False
    if {first, second} <= _MEDIA or (len(first) == len(second) == 1 and first.isalpha() and second.isalpha()):
        return True
    return any(ours[kind] != theirs[kind] for kind in ours.keys() & theirs.keys())
