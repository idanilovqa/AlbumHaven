"""Name and album evidence for MusicBrainz artist identity.

Names only *retrieve and compare* candidates. An artist is accepted only on
album evidence: a local album whose title agrees with one of the candidate's
release groups and whose year, track count, track titles or durations agree too.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import accumulate, permutations

from music_app.services.filename_evidence import TRACK_WORDS
from music_app.services.musicbrainz_musical_keys import key_forms, names_a_work, same_work, works_differ
from music_app.services.suite_titles import album_suites, parse_suite_title, strip_suite, suite_name_in, suite_runs
from music_app.services.track_transliteration import romaji_reads_as

# Letters NFKD does not decompose, and the Cyrillic and Greek alphabets, folded
# to Latin so "Cønstantine", "ЯRuGa" and "Μόρσο" compare with "Constantine",
# "YARuGA" and "Morso". Used only for comparison keys, never for display.
_FOLD = str.maketrans({
    "ø": "o", "æ": "ae", "œ": "oe", "ß": "ss", "đ": "d", "ł": "l", "þ": "th", "ð": "d", "ı": "i",
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z",
    "и": "i", "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh",
    "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya", "і": "i", "ї": "yi",
    "є": "ye", "ґ": "g",
    "α": "a", "β": "v", "γ": "g", "δ": "d", "ε": "e", "ζ": "z", "η": "i", "θ": "th", "ι": "i",
    "κ": "k", "λ": "l", "μ": "m", "ν": "n", "ξ": "x", "ο": "o", "π": "p", "ρ": "r", "σ": "s",
    "ς": "s", "τ": "t", "υ": "y", "φ": "f", "χ": "ch", "ψ": "ps", "ω": "o",
})
_ARTICLES = ("the", "a", "an", "die", "der", "das", "les", "le", "la", "el", "los", "las", "il")
_SEPARATORS = re.compile(r"\s*(?:&|\+|\band\b|\bund\b|\bet\b)\s*")
# Trailing edition words only: "Once Deluxe Edition" is "Once", "Special Forces" stays.
_EDITION_SUFFIX = re.compile(
    r"(?:\s+(?:\d+(?:th|st|nd|rd)?\s+anniversary|remaster(?:ed)?|deluxe|expanded|edition|reissue|"
    r"bonus\s+tracks?|special|limited|collector'?s?|version|\d{4}))+$"
)
# A trailing format word is no title difference: "Omnimantia" and "Omnimantia EP".
_FORMAT_SUFFIX = re.compile(r"(?<=\S)\s+(?:ep|lp|single)$")
_BRACKETS = re.compile(r"[\(\[\{「『【〈《]([^\)\]\}」』】〉》]*)[\)\]\}」』】〉》]")
_SUBTITLE_SEPARATORS = (":", " - ", " – ", " — ", "～", "〜")
# Words a soundtrack's title may carry or leave out: "X - Music From the Motion Picture", "X OST".
_SOUNDTRACK_WORDS = re.compile(
    r"\s*(?:[-–—:,]\s*)?\b(?:(?:original\s+)?(?:motion\s+picture\s+|film\s+|movie\s+)?soundtrack"
    r"|music\s+from\s+(?:and\s+inspired\s+by\s+)?the\s+(?:motion\s+picture|film|movie)|ost)\b\s*", re.IGNORECASE)
# "Music From Lantern Gate" is the album "Lantern Gate" (matcher 12).
_MUSIC_FROM = re.compile(r"^\s*music\s+from\s+(?=\S.{3})", re.IGNORECASE)
# Each Greek letter by its English name, and a Cyrillic name of it by its folded spelling: "Пси" is "Ψ"
# (matcher 12). Latin words keep their own meaning ("Hi" is never "Χ").
_GREEK_LETTERS = dict(zip("αβγδεζηθικλμνξοπρστυφχψω", (
    "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau upsilon "
    "phi chi psi omega").split()))
_GREEK_NAMES = {**{name: name for name in _GREEK_LETTERS.values()},
                "alfa": "alpha", "dzeta": "zeta", "teta": "theta", "lyambda": "lambda", "myu": "mu", "nyu": "nu",
                "ksi": "xi", "omikron": "omicron", "ro": "rho", "ipsilon": "upsilon", "fi": "phi", "khi": "chi"}
_GREEK_OR_CYRILLIC = re.compile(r"[\u0370-\u03ff\u0400-\u04ff]")
# A disc label before the album's name: "CD 2 - Live at …".
_DISC_PREFIX = re.compile(r"^\s*(?:cd|disc|disk)\s*\d{1,2}\s*[-–—:.]\s*", re.IGNORECASE)
_NUMBER_WORDS = {word: index for index, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
_NUMBER_WORDS.update({word: 10 * index for index, word in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2)})
_SPACELESS = "#"  # folded keys hold only word characters and spaces
_CYRILLIC = re.compile(r"[\u0400-\u04ff]")
# Cyrillic and Greek letters drawn like a Latin one, by the Latin letter each looks like.
_LOOKALIKE_LETTERS = str.maketrans(
    "\u0410\u0411\u0412\u0415\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0423\u0425\u0406\u0408\u0405"
    "\u0430\u0435\u043a\u043c\u043e\u0440\u0441\u0442\u0443\u0445\u0456\u0458\u0455"
    "\u0391\u0392\u0395\u0396\u0397\u0399\u039a\u039c\u039d\u039f\u03a1\u03a4\u03a5\u03a7\u03bf",
    "ABBEKMHOPCTYXIJS" "aekmopctyxijs" "ABEZHIKMNOPTYXo")
# Latin letters that no Cyrillic letter looks like: a word with one is no Cyrillic word with a slip.
_LATIN_ALONE = re.compile(r"[bdfghlnqrsuvwzDFGLNQRSUVWZ]")
_LATIN = re.compile(r"[a-zA-Z]")
_GREEK = re.compile(r"[\u0370-\u03ff]")


_NUMERO_DEGREE = re.compile(r"\bn°")


# What one title says is worked out once and remembered: an album's titles meet every release track of
# every edition. Each remembered function depends on its text arguments alone and returns a value nothing
# can change; the least used titles are forgotten.
_REMEMBERED_TITLES = 8192


def with_latin_letters(text: str, tag: object = "") -> str:
    """``text`` with the letters of another script that stand in a Latin word for the ones they look like ("Lantern"
    with a Cyrillic "\u0435") as those. A word is Latin where most of its letters are, or where ``tag`` has it so; one that
    ``tag`` has as it is stays, and so does a word with a letter that looks like no Latin one. A word with no Latin
    letter at all is one only by the tag, in a text that has no other word of its script."""
    if not _GREEK_OR_CYRILLIC.search(text):
        return text
    own = set(re.findall(r"\w+", str(tag or "")))
    tagged = {word.casefold() for word in own}

    def latin(word: str, *, whole: bool) -> str:
        plain = word.translate(_LOOKALIKE_LETTERS)
        if plain == word or word in own or _GREEK_OR_CYRILLIC.search(plain):
            return word
        letters, others = sum(map(str.isalpha, word)), len(_GREEK_OR_CYRILLIC.findall(word))
        by_tag = plain.casefold() in tagged and (whole or letters > others)
        return plain if by_tag or letters > 2 * others and _LATIN_ALONE.search(word) else word

    every = re.sub(r"\w+", lambda word: latin(word[0], whole=True), text)
    if not _GREEK_OR_CYRILLIC.search(every):
        return every
    return re.sub(r"\w+", lambda word: latin(word[0], whole=False), text)


def fold(value: object) -> str:
    """Lower-case words of letters and digits: no accents, no punctuation, one script."""
    return _fold(str(value or ""))


@lru_cache(maxsize=2 * _REMEMBERED_TITLES)
def _fold(value: str) -> str:
    text = with_latin_letters(unicodedata.normalize("NFKC", value)).casefold()
    # "N°" writes the ordinal "Nº" (numero) with a degree sign.
    text = _NUMERO_DEGREE.sub("no", text)
    # Accents go first, so accented Greek and Cyrillic letters reach the table too.
    text = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))
    text = text.translate(_FOLD)
    return " ".join(re.sub(r"[^\w]+|_", " ", text).split())


def _compact(text: str) -> str:
    return text.replace(" ", "")


def repaired(value: object) -> str | None:
    """A tag read with the wrong code page, repaired for comparison only (never written):
    UTF-8 read as Windows-1252 ("BjÃ¶rk"), or Latin-1 read as Windows-1251, which turns
    "Öröm" into a word mixing Latin and Cyrillic letters ("Цrцm")."""
    text = str(value or "")
    try:
        fixed = text.encode("cp1252").decode("utf-8")
        if fixed != text:
            return fixed
    except UnicodeError:
        pass
    words = text.split(" ")
    changed = False
    for position, word in enumerate(words):
        if _CYRILLIC.search(word) and _LATIN.search(word):
            try:
                words[position] = word.encode("cp1251").decode("latin-1")
                changed = True
            except UnicodeError:
                return None
    return " ".join(words) if changed else None


# The code pages a Windows-1252 tag is also misread in: Baltic and Central European, whose letters stand
# where Latin-1's did ("Prelśdio" for "Prelúdio", "Canēćo" for "Canção").
_MISREAD_AS = ("cp1257", "cp1250")
_NOT_WORD = re.compile(r"\W+")


def misread_forms(value: object) -> set[str]:
    """The tag as each of ``_MISREAD_AS`` would have misread it, restored. These are real letters in
    those languages ("Wiśniewski"), so a form only compares (it agrees only with a title spelt so) and is
    written only through ``mojibake_repair``."""
    forms = set()
    for code_page in _MISREAD_AS:
        try:
            forms.add(str(value or "").encode(code_page).decode("cp1252"))
        except UnicodeError:
            continue
    return forms - {str(value or "")}


def _plain_words(text: str) -> list[str]:
    return [word for word in (_NOT_WORD.sub("", part.casefold()) for part in text.split()) if word]


def mojibake_repair(value: object, reference: object) -> str | None:
    """``value`` with its misread letters restored (``misread_forms``), when ``reference`` (the paired
    release track's title) spells every word the repair changes so; else None."""
    spelt = set(_plain_words(str(reference or "")))
    for form in sorted(misread_forms(value)):
        changed = [new for old, new in zip(_plain_words(str(value or "")), _plain_words(form)) if old != new]
        if changed and all(word in spelt for word in changed):
            return form
    return None


def _seconds(track: dict[str, object], field: str) -> float:
    value = float(track.get(field) or 0)
    return value / 1000 if field == "length" else value


# "II - Suite Name - iii - Song": the album's movement number, then the suite's own part numeral.
_MOVEMENT_PART = re.compile(r"^(?:[IVX]{1,6}|\d{1,2})\s*[-\u2013\u2014:.]\s+(?P<name>\S.*?)\s+[-\u2013\u2014]\s+"
                            r"(?P<part>[ivxIVX]{1,6}|\d{1,2})\s*[-\u2013\u2014:.)]\s+(?P<song>\S.*)$")


def _movement_part(title: object) -> object:
    """A movement's suite part as the suite parser reads one: "II - Feast - iii - Song" is "Feast, Part iii - Song"
    (matcher 12). Any other title as it is."""
    found = _MOVEMENT_PART.match(" ".join(str(title or "").split()))
    return f"{found['name']}, Part {found['part']} - {found['song']}" if found else title


def joined_suites(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]],
                  ) -> tuple[list[tuple[range, int]], list[tuple[int, range]]]:
    """A suite one side holds as consecutive parts ("Cedar Suite I - Roots" … "IV - Crown") and the
    other as one track naming it ("Cedar Suite"), their lengths adding up within 3 s or 3 % (matcher 12):
    ``merged`` pairs each local run with its release track, ``split`` each local track with the
    release's run. Every length must be known: only the sum proves it."""
    def adds_up(seconds: float, length: float) -> bool:
        return bool(seconds and length) and abs(seconds - length) <= max(3.0, 0.03 * length)

    def joins(parts_side, whole_side, parts_field, whole_field):
        found, used = [], set()
        for start, end, name in suite_runs(_movement_part(track.get("title")) for track in parts_side):
            run = range(start, end)
            if not name or len(run) < 2 or any(not _seconds(parts_side[index], parts_field) for index in run):
                continue
            total = sum(_seconds(parts_side[index], parts_field) for index in run)
            whole = next((index for index, track in enumerate(whole_side) if index not in used
                          and adds_up(total, _seconds(track, whole_field))
                          and suite_name_in(track.get("title"), name)
                          and parse_suite_title(track.get("title")) is None), None)
            if whole is not None:
                used.add(whole)
                found.append((run, whole))
        return found

    merged = joins(local_tracks, remote_tracks, "duration_seconds", "length")
    split = [(whole, run) for run, whole in joins(remote_tracks, local_tracks, "length", "duration_seconds")]
    taken = {index for _whole, run in split for index in run}
    split += [(whole, run) for whole, run in [*_listed_songs(local_tracks, remote_tracks),
                                              *_numbered_tracks(local_tracks, remote_tracks)] if not taken & set(run)]
    if not merged and not split:
        merged = _discs_as_tracks(local_tracks, remote_tracks) or _unnamed_join(local_tracks, remote_tracks) \
            or _tracks_in_several_files(local_tracks, remote_tracks)
    return merged, split


# The songs a file lists in brackets after its own name: "Part One (Song A, Song B, Song C)".
_LISTED_SONGS = re.compile(r"^[^(\[]*[(\[](?P<songs>[^)\]]+,[^)\]]+)[)\]]\s*$")


def _listed_songs(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]
                  ) -> list[tuple[int, range]]:
    """A file that names the songs it holds ("Az (Ancient Blood, When Pain Goes, The General)") holds those
    consecutive release tracks when each listed song is the release track at its place and their lengths
    add up within 3 s or 3 % (matcher 12): a concert or a vinyl side ripped as one file."""
    found = []
    for index, track in enumerate(local_tracks):
        listing = _LISTED_SONGS.match(str(track.get("title") or ""))
        songs = [song.strip() for song in listing.group("songs").split(",")] if listing else []
        if len(songs) < 2:
            continue
        keys = [_track_title_forms(song) for song in songs]
        for start in range(len(remote_tracks) - len(songs) + 1):
            run = range(start, start + len(songs))
            if all(forms & _track_title_forms(remote_tracks[other].get("title")) for forms, other in zip(keys, run)):
                total = sum(_seconds(remote_tracks[other], "length") for other in run)
                seconds = _seconds(track, "duration_seconds")
                if seconds and all(_seconds(remote_tracks[other], "length") for other in run) \
                        and abs(seconds - total) <= max(3.0, 0.03 * total):
                    found.append((index, run))
                break
    return found


# The tracks a file says it holds by their numbers: "World Suite Track 1-5".
NUMBERED_TRACKS = re.compile(r"\btracks?\s*(?P<first>\d{1,2})\s*[-–—]\s*(?P<last>\d{1,2})\s*\)?\s*$", re.IGNORECASE)


def _numbered_tracks(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]
                     ) -> list[tuple[int, range]]:
    """A file named by the track numbers it holds ("Track 1-5") holds those release tracks when their lengths, all
    known, add up within 1 % or 3 s."""
    found = []
    for index, track in enumerate(local_tracks):
        named = NUMBERED_TRACKS.search(str(track.get("title") or ""))
        run = range(int(named["first"]) - 1, int(named["last"])) if named else range(0)
        if len(run) < 2 or run.start < 0 or run.stop > len(remote_tracks):
            continue
        if whole_release_length(_seconds(track, "duration_seconds"), [remote_tracks[other] for other in run]):
            found.append((index, run))
    return found


# A disc as long as one release track: within this share of it, or 3 s.
_DISC_AS_TRACK_SHARE = 0.01


def _discs_as_tracks(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]
                     ) -> list[tuple[range, int]]:
    """Discs of many files against a release holding each disc as one track (an opera's acts), in order,
    every disc as long as its track within 1 % or 3 s (matcher 12). None unless every disc is."""
    runs, start = [], 0
    discs = [int(track.get("disc_number") or 0) for track in local_tracks]
    for end in range(1, len(local_tracks) + 1):
        if end == len(local_tracks) or discs[end] != discs[start]:
            runs.append(range(start, end))
            start = end
    if len(runs) < 2 or len(runs) != len(remote_tracks) or len(runs) == len(local_tracks):
        return []
    for run, remote in zip(runs, remote_tracks):
        lengths = [_seconds(local_tracks[index], "duration_seconds") for index in run]
        length = _seconds(remote, "length")
        if not length or not all(lengths) or abs(sum(lengths) - length) > max(3.0, _DISC_AS_TRACK_SHARE * length):
            return []
    return [(run, other) for other, run in enumerate(runs)]


# An unnamed suite's parts add up to its one release track within this share of its length, or 3 s.
_UNNAMED_SUITE_SHARE = 0.01


def _unnamed_join(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]
                  ) -> list[tuple[range, int]]:
    """A suite no title names (matcher 12): after the tracks that agree in place from the start, and before
    those that agree from the end (two or more in all), one release track is left beside two or more files
    whose lengths add up to its own: those files are that track."""
    def agrees(local: dict[str, object], remote: dict[str, object]) -> bool:
        gap, length = _seconds_apart(local, remote), float(remote.get("length") or 0) / 1000
        return gap is not None and gap <= max(3.0, _TITLED_SHARE * length) and (
            fold(local.get("title")) == fold(remote.get("title")) or bool(near_title(local.get("title"),
                                                                                     remote.get("title"))))

    head = 0
    while head < min(len(local_tracks), len(remote_tracks)) and agrees(local_tracks[head], remote_tracks[head]):
        head += 1
    tail = 0
    while tail < min(len(local_tracks), len(remote_tracks)) - head \
            and agrees(local_tracks[-1 - tail], remote_tracks[-1 - tail]):
        tail += 1
    parts, wholes = range(head, len(local_tracks) - tail), range(head, len(remote_tracks) - tail)
    if head + tail < 2 or len(wholes) != 1 or len(parts) < 2:
        return []
    seconds = [_seconds(local_tracks[index], "duration_seconds") for index in parts]
    length = _seconds(remote_tracks[wholes[0]], "length")
    if not all(seconds) or not length or abs(sum(seconds) - length) > max(3.0, _UNNAMED_SUITE_SHARE * length):
        return []
    return [(parts, wholes[0])]


def _tracks_in_several_files(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]
                             ) -> list[tuple[range, int]]:
    """Some of the release's tracks each in two or more files, the rest a file each, all in order (matcher 18): every
    track as long as its files together within 1 % or 3 s, and at least 60 % of the tracks, three or more, named by each
    of their files ("Low Suite (Harbour)" for "Harbour", "Harbour, Movement 2" for "Harbour (Movements 1 & 2)").
    Every track is returned with its files, also one of a single file: its place shows whose song it is."""
    seconds = [_seconds(track, "duration_seconds") for track in local_tracks]
    lengths = [_seconds(track, "length") for track in remote_tracks]
    if not 3 <= len(lengths) < len(seconds) or not all(seconds) or not all(lengths):
        return []
    runs = _closest_runs(lengths, seconds, 1, lambda length, run: abs(length - sum(seconds[index] for index in run))
                         <= max(3.0, _UNNAMED_SUITE_SHARE * length))
    named = sum(all(_names_track(local_tracks[index].get("title"), remote.get("title")) for index in run)
                for run, remote in zip(runs, remote_tracks))
    if named < max(3, 0.6 * len(remote_tracks)):
        return []
    return [(run, other) for other, run in enumerate(runs)]


def _names_track(title: object, whole: object) -> bool:
    """The file's title holds the release track's own, in whole words and without what that track adds in brackets."""
    name = fold(re.sub(r"\s*[(\[][^)\]]*[)\]]\s*$", "", str(whole or "")))
    return len(name) >= 4 and f" {name} " in f" {fold(title)} "


def _closest_runs(wholes: list[float], parts: list[float], least: int, fits: Callable[[float, range], bool]) -> list[range]:
    """The consecutive ``parts`` each whole is made of, ``least`` or more a whole and none left over, where ``fits``
    accepts every whole's run; of several ways, the closest. Empty when there is none."""
    until = [0.0, *accumulate(parts)]
    # Where the wholes so far may end: (seconds off, their runs), the closest way there.
    ways: dict[int, tuple[float, list[range]]] = {0: (0.0, [])}
    for number, whole in enumerate(wholes, 1):
        further: dict[int, tuple[float, list[range]]] = {}
        for start, (off, runs) in ways.items():
            for end in range(start + least, len(parts) - least * (len(wholes) - number) + 1):
                total = until[end] - until[start]
                if total > whole + max(3.0, _WHOLE_RELEASE_SHARE * total):
                    break
                if fits(whole, range(start, end)) \
                        and (end not in further or off + abs(whole - total) < further[end][0]):
                    further[end] = (off + abs(whole - total), [*runs, range(start, end)])
        ways = further
    return ways[len(parts)][1] if len(parts) in ways else []


def _numbers_as_digits(text: str, words: dict[str, int] | None = None) -> str:
    """Folded number words as digits: "up to thirty three" is "up to 33". English by default;
    a Cyrillic title passes ``_CYRILLIC_NUMBER_WORDS`` ("Двадцать лет" is "20 лет")."""
    words = _NUMBER_WORDS if words is None else words
    out: list[str] = []
    for word in text.split():
        value = words.get(word)
        if value is not None and 0 < value < 10 and out and out[-1].isdigit() \
                and int(out[-1]) >= 20 and int(out[-1]) % 10 == 0:
            out[-1] = str(int(out[-1]) + value)
        else:
            out.append(str(value) if value is not None else word)
    return " ".join(out)


_POSSESSIVE = re.compile(r"['’]s\b", re.IGNORECASE)
_LOOSE_NAME = "~"


def name_keys(value: object) -> set[str]:
    """Comparison keys for an artist name: its folded form and its accepted variants.

    "The Blue Öyster Cult" also keys as "Blue Öyster Cult", "A & Z" as "A-Z",
    "Mystakidis, Dimitris" as "Dimitris Mystakidis", and "10cc / 10cc" as "10cc".
    """
    raw = str(value or "").strip()
    variants = {raw, repaired(raw) or raw}
    parts = [part for part in re.split(r"\s*(?:/|;)\s*", raw) if part]
    if len(parts) > 1 and len({fold(part) for part in parts}) == 1:
        variants.add(parts[0])
    for name in list(variants):
        if name.count(",") == 1:
            last, first = (part.strip() for part in name.split(","))
            if first and last:
                variants.add(f"{first} {last}")
    keys: set[str] = set()
    for name in variants:
        folded = fold(name)
        if not folded:
            continue
        for form in {folded, fold(_SEPARATORS.sub(" and ", name)), fold(_SEPARATORS.sub(" ", name))}:
            words = form.split()
            keys.add(_compact(form))
            if len(words) > 1 and words[0] in _ARTICLES:
                keys.add("".join(words[1:]))
            if len(words) > 1 and words[-1] in _ARTICLES:
                keys.add("".join(words[:-1]))
        # A band named after its leader, with a possessive or "& The" ("X's Y" is "X & The Y"): its words
        # but those (matcher 12), a key of its own kind.
        loose = [word for word in fold(_SEPARATORS.sub(" ", _POSSESSIVE.sub("", name))).split()
                 if word not in _ARTICLES and word != "and"]
        if len(loose) > 2:
            keys.add(_LOOSE_NAME + "".join(loose))
    keys.discard("")
    if not keys and raw:
        keys.add(raw.casefold())
    return keys


def candidate_name_keys(candidate: dict[str, object]) -> set[str]:
    keys = name_keys(candidate.get("canonical_name"))
    keys |= name_keys(candidate.get("sort_name"))
    for alias in candidate.get("aliases") or []:
        if isinstance(alias, dict):
            keys |= name_keys(alias.get("name"))
    return keys


# Russian number words as they fold ("двадцать" is "dvadtsat"), read only in a Cyrillic title:
# their Latin spellings ("sto", "tri") are words in other languages.
_CYRILLIC_NUMBER_WORDS = {fold(word): index for index, word in enumerate(
    "ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать "
    "четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать".split())}
_CYRILLIC_NUMBER_WORDS.update({fold(word): 10 * index for index, word in enumerate(
    "двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто".split(), start=2)})
_CYRILLIC_NUMBER_WORDS[fold("сто")] = 100


# German umlauts as a keyboard without them writes them.
_SPELLED_OUT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue"})


def title_keys(title: object, artist_names: tuple[str, ...] = ()) -> set[str]:
    """Comparison keys for an album title.

    Brackets keep their words ("[REDACTED]") and also stand alone, as an original or
    alternative title does ("Jinsei Game (人生ゲイム)"); each side of a slash is a
    title of its own ("22 Strings/Cordes"); edition suffixes and subtitles are also
    tried without; a leading or trailing band name is dropped ("Agamemnon Part I &
    II" and "Part I & II") or read as its initials ("RTJ3"); number words read as
    digits ("Up to Thirty"); spacing is ignored ("Seim A New" and "Seim Anew"); a title with umlauts is also read
    with each spelled out ("Nebelhörner" and "Nebelhoerner"), never the other way round: "ue" is seldom an umlaut.
    """
    raw = str(title or "")
    bases = {raw, repaired(raw) or raw}
    bases |= {base.translate(_SPELLED_OUT) for base in bases}
    bases |= {_DISC_MARKER.sub("", base) for base in bases} - {""}
    bases |= {" ".join(_SOUNDTRACK_WORDS.sub(" ", _DISC_PREFIX.sub("", base)).split()) for base in bases} - {""}
    bases |= {_MUSIC_FROM.sub("", base) for base in bases}
    forms: set[str] = set()
    for base in bases:
        forms |= {base, _BRACKETS.sub(r" \1 ", base), _BRACKETS.sub(" ", base)}
        # A bracketed title, each side of a slash and each script of a bilingual title
        # ("차연 差延") also stand alone when they read as a title: "(Live)" never does.
        parts = [*_BRACKETS.findall(base), *re.split(r"\s*/\s*", _BRACKETS.sub(" ", base)),
                 *(" ".join(words) for words in _words_by_script(base).values())]
        forms |= {part for part in parts if _stands_alone(part)}
        for separator in _SUBTITLE_SEPARATORS:
            if separator in base:
                forms.add(base.split(separator, 1)[0])
    band_keys = [fold(name) for name in artist_names if fold(name)]
    keys: set[str] = set()
    for form in forms:
        folded = fold(form)
        for text in {folded, _EDITION_SUFFIX.sub("", folded), _FORMAT_SUFFIX.sub("", folded)}:
            if not text:
                continue
            text = re.sub(r"\bvol(?:ume)?\b", "volume", text)
            words = text.split()
            found = {text, _numbers_as_digits(text)}
            if len(words) > 1 and words[0] in _ARTICLES and len("".join(words[1:])) >= 4:
                # "Lady in Amber" is "The Lady in Amber"; "A-Z" is never "Z".
                found.add(" ".join(words[1:]))
            if _CYRILLIC.search(form):
                found.add(_numbers_as_digits(text, _CYRILLIC_NUMBER_WORDS))
            for band in band_keys:
                initials = "".join(word[0] for word in band.split()) if len(band.split()) > 1 else ""
                if text.startswith(band + " "):
                    found.add(text[len(band) + 1:])
                    if initials:
                        found.add(initials + text[len(band):])
                if text.endswith(" " + band):
                    found.add(text[:-len(band) - 1])
            greek = _greek_named(form)
            if greek:
                found.add(greek)
            # Spacing-free keys agree only exactly, never as a near spelling.
            keys |= found | {_SPACELESS + _compact(key) for key in found}
    keys.discard("")
    if not keys:
        # A title of symbols alone ("+ −") agrees by its symbols, every dash or minus one (matcher 12).
        symbols = _DASHES.sub("-", "".join(raw.split()))
        keys = {_SPACELESS + symbols} if symbols else set()
    return keys


_DASHES = re.compile(r"[\u2010-\u2015\u2212\ufe63\uff0d]")


def _greek_named(form: str) -> str | None:
    """The title with each Greek letter, and each Cyrillic name of one, read as its English name; None
    when it has neither."""
    if not _GREEK_OR_CYRILLIC.search(form):
        return None
    words, named = [], False
    for word in re.findall(r"\w+", form):
        name = _GREEK_LETTERS.get(word.casefold()) or (
            _GREEK_NAMES.get(fold(word)) if _GREEK_OR_CYRILLIC.search(word) else None)
        named = named or bool(name)
        words.append(name or fold(word))
    return " ".join(word for word in words if word) if named else None


_AKA = re.compile(r"^\s*(?:aka|a\.k\.a\.?|also known as)\s*[:\-]?\s*", re.IGNORECASE)


def group_title_keys(group: dict[str, object], artist_names: tuple[str, ...] = ()) -> set[str]:
    """A release group's official title keys; comment titles are ranked separately."""
    return title_keys(group.get("title"), artist_names)


def _scripts(text: str) -> set[str]:
    """The scripts a text is written in: Latin, Cyrillic, Greek, or one written without spaces."""
    return {script for script, pattern in (("latin", _LATIN), ("cyrillic", _CYRILLIC), ("greek", _GREEK),
                                           ("dense", _DENSE_SCRIPT)) if pattern.search(text)}


def _words_by_script(text: str) -> dict[str, list[str]]:
    """A title's words grouped by script, only when it mixes Latin, Cyrillic, Han, kana
    or Hangul words."""
    groups: dict[str, list[str]] = {}
    for word in text.split():
        script = ("hangul" if re.search(r"[가-힯]", word) else
                  "kana" if re.search(r"[぀-ヿ]", word) else
                  "han" if re.search(r"[㐀-鿿]", word) else
                  "cyrillic" if _CYRILLIC.search(word) else
                  "latin" if _LATIN.search(word) else None)
        if script:
            groups.setdefault(script, []).append(word)
    return groups if len(groups) > 1 else {}


def _stands_alone(part: str) -> bool:
    words = _EDITION_SUFFIX.sub("", fold(part)).split()
    return len(words) >= 2 or bool(words and _DENSE_SCRIPT.search(words[0]))


def _subtitle_keys(title: object) -> set[str]:
    """The words after a subtitle separator: part of a title, never the whole of it."""
    raw = str(title or "")
    return {fold(raw.split(separator, 1)[1]) for separator in _SUBTITLE_SEPARATORS if separator in raw} - {""}


def _within_typo_distance(a: str, b: str) -> bool:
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


# Words many titles share: never the distinctive word of a partial title ("The Grey
# Album" is not "The Black Album").
_GENERIC_TITLE_WORDS = frozenset(
    "album albums live best songs song music collection edition volume part hits greatest anthology "
    "sessions session demos demo remix remixes mixes version versions original soundtrack tracks".split())
_EDITION_WORDS = frozenset("live acoustic unplugged demo demos remastered remaster deluxe edition version".split())
_DENSE_SCRIPT = re.compile(r"[\u1100-\u11ff\u3040-\u30ff\u3130-\u318f\u3400-\u9fff\uac00-\ud7af]")


def _contained(a: str, b: str) -> bool:
    """All words of one title of two or more words inside the other (one word in a
    script written without spaces: "차연" in "차연 差延", or beside edition words alone), or most words shared with a
    distinctive one among them ("Keys to the Paradise" and "Keys to the Palace")."""
    small, large = sorted((set(a.split()), set(b.split())), key=len)
    dense_word = len(small) == 1 and len(next(iter(small))) >= 2 and _DENSE_SCRIPT.search(next(iter(small)))
    # One word beside edition words alone ("Lantern" and "Live Lantern", matcher 12).
    edition_only = small < large and large - small <= _EDITION_WORDS and len(next(iter(small), "")) >= 4
    if small < large and (len(small) >= 2 or dense_word or edition_only):
        return True
    shared = small & large
    return len(shared) >= 2 and len(shared) / len(small | large) >= 0.5 and any(
        len(word) >= 4 and word not in _GENERIC_TITLE_WORDS for word in shared)


def _key_agreement(local: set[str], remote: set[str]) -> str | None:
    if local & remote:
        return "exact"
    local = {key for key in local if not key.startswith(_SPACELESS)}
    remote = {key for key in remote if not key.startswith(_SPACELESS)}
    for a in local:
        for b in remote:
            # A near spelling only for titles of 8+ characters of about the same length.
            if min(len(a), len(b)) >= 8 and abs(len(a) - len(b)) <= max(len(a), len(b)) // 10 + 1:
                if SequenceMatcher(None, a, b).ratio() >= 0.9:
                    return "fuzzy"
    for a in local:
        for b in remote:
            if " " in a and " " in b and _within_typo_distance(a, b):
                return "typo"
    return None


# One disc named after an album title: "… - Disc 2", "(Disc 2)", "[CD 2 of 2]".
_DISC_MARKER = re.compile(r"\s*(?:[-–—]\s*)?[\(\[]?\b(?:disc|disk|cd)\s*\d{1,2}(?:\s*of\s*\d{1,2})?[\)\]]?\s*$",
                          re.IGNORECASE)


def search_title(title: object) -> str:
    """An album title as a catalogue search reads it best: without its disc marker, its
    bracketed additions and its edition words ("Kingdom [Deluxe Edition] (Disc 2)" is "Kingdom")."""
    raw = str(title or "")
    bare = " ".join(_BRACKETS.sub(" ", _DISC_MARKER.sub("", raw)).split())
    bare = re.sub(r"(?:\s*[-–—])?\s*(?:deluxe|expanded|remastered|special|limited)\s+edition$", "", bare,
                  flags=re.IGNORECASE).strip()
    return bare or raw


# A volume or sequel number: "Vol. I", "Volume 2", "Part III", or a closing "II" or "2".
_MARKED_VOLUME = re.compile(r"\b(?:vol|volume|chapter|book|episode|seasons?)\s+(\d{1,2}|[ivx]{1,5})\b")
_CLOSING_VOLUME = re.compile(r"(?:\b(?:part|pt)\s+(\d{1,2}|[ivx]{1,5})|\b(\d{1,2}|[ivx]{2,5}))$")


def _volume(title: object) -> tuple[int | None, str]:
    """The title's volume number and the title without it."""
    folded = _numbers_as_digits(_EDITION_SUFFIX.sub("", fold(_DISC_MARKER.sub("", str(title or "")))).strip())
    match = _MARKED_VOLUME.search(folded) or _CLOSING_VOLUME.search(folded)
    number = next((group for group in match.groups() if group), "") if match else ""
    number = _ROMAN.get(number, number)
    if not number.isdigit():
        return None, folded
    return int(number), " ".join((folded[:match.start()] + folded[match.end():]).split())


# A franchise's number between its name and the album's subtitle: "… Episode V: The Harbor …".
_FRANCHISE_NUMBER = re.compile(r"\s*\b(?:episode|part|pt)\.?\s+(?:\d{1,2}|[ivx]{1,5})\b(?=\s*[:\-–—]\s*\w)",
                               re.IGNORECASE)


def _name_before_subtitle(title: object) -> str | None:
    """The name before a title's subtitle ("Sky Vela" of "Sky Vela: The Harbor"), or None."""
    raw = _BRACKETS.sub(" ", str(title or ""))
    for separator in _SUBTITLE_SEPARATORS:
        name, _, subtitle = raw.partition(separator)
        if subtitle.strip() and name.strip():
            return name
    return None


_PART_NUMBER = re.compile(r"^part (\d{1,2})$")


def _title_parts(title: object) -> list[str]:
    """A title's parts between its subtitle separators, folded, part markers as digits."""
    raw = _BRACKETS.sub(" ", str(title or ""))
    pattern = "|".join(re.escape(separator) for separator in _SUBTITLE_SEPARATORS)
    return sorted(part for part in (part_form(fold(piece)) for piece in re.split(pattern, raw)) if part)


def _reordered_agreement(local_title: object, remote_title: object) -> str | None:
    """"exact" for the same parts in another order ("Vela: Part Two - The Harbor", "The Harbor –
    Vela: Part Two"); "different" when only their part numbers differ; else None."""
    mine, theirs = _title_parts(local_title), _title_parts(remote_title)
    if len(mine) < 2 or len(theirs) < 2:
        return None
    if mine == theirs:
        return "exact"
    numbers = [[part for part in parts if _PART_NUMBER.match(part)] for parts in (mine, theirs)]
    rests = [[part for part in parts if not _PART_NUMBER.match(part)] for parts in (mine, theirs)]
    return "different" if all(numbers) and rests[0] == rests[1] and rests[0] else None


_INSTRUMENTAL = re.compile(r"\binstrumentals?\b", re.IGNORECASE)


def _agreement(local: set[str], local_title: object, remote: set[str], remote_title: object) -> str | None:
    """As ``_numbered_agreement``; but two titles agreeing only by the name before their two
    subtitles ("Sky Vela: Return of the Harbor", "Sky Vela: The Harbor Strikes Back") are two
    albums of one series, never exact; one title that is the other with a further subtitle is not. A franchise number before a subtitle is no volume when
    only one title prints it: "Sky Vela Episode V: The Harbor" is "Sky Vela: The Harbor". The same
    parts in another order are the same title. An instrumental album and the regular one never agree, either way
    ("Lantern Gate - The Instrumentals", "Lantern Gate"; matcher 12)."""
    if bool(_INSTRUMENTAL.search(str(local_title or ""))) != bool(_INSTRUMENTAL.search(str(remote_title or ""))):
        return None
    reordered = _reordered_agreement(local_title, remote_title)
    if reordered:
        return "exact" if reordered == "exact" else None
    local_bare, remote_bare = (_FRANCHISE_NUMBER.sub("", str(title or "")) for title in (local_title, remote_title))
    if (local_bare == str(local_title or "")) != (remote_bare == str(remote_title or "")) \
            and fold(_BRACKETS.sub(" ", local_bare)) == fold(_BRACKETS.sub(" ", remote_bare)):
        return "exact"
    agreement = _numbered_agreement(local, local_title, remote, remote_title)
    names = [_name_before_subtitle(title) for title in (local_title, remote_title)]
    mine, theirs = set(_title_parts(local_title)), set(_title_parts(remote_title))
    if agreement == "exact" and all(names) and not (mine <= theirs or theirs <= mine) \
            and not (local - title_keys(names[0])) & (remote - title_keys(names[1])):
        return "partial"
    return agreement


def _numbered_agreement(local: set[str], local_title: object, remote: set[str],
                        remote_title: object) -> str | None:
    """A volume never agrees with another volume (Vol. I is not II); a title with a volume
    number and one without agree at most as "partial" (the series, not this volume)."""
    (mine, local_rest), (theirs, remote_rest) = _volume(local_title), _volume(remote_title)
    if mine is not None and theirs is not None:
        if mine != theirs:
            return None
        if local_rest and local_rest == remote_rest:
            return "exact"
    agreement = _unnumbered_agreement(local, local_title, remote, remote_title)
    if agreement and (mine is None) != (theirs is None):
        numbered_rest, unnumbered = (local_rest, remote) if mine is not None else (remote_rest, local)
        if numbered_rest in unnumbered:
            return "partial"
    return agreement


def _unnumbered_agreement(local: set[str], local_title: object, remote: set[str],
                          remote_title: object) -> str | None:
    agreement = _key_agreement(local, remote)
    if agreement:
        return agreement
    local = {key for key in local | _subtitle_keys(local_title) if not key.startswith(_SPACELESS)}
    remote = remote | _subtitle_keys(remote_title)
    return "partial" if local & remote or any(_contained(a, b) for a in local for b in remote) else None


def title_agreement(local_title: object, remote_title: object, artist_names: tuple[str, ...] = ()) -> str | None:
    """"exact" when keys agree; "fuzzy" for a near spelling of a title of 8+ characters;
    "typo" within a bounded edit distance; "partial" when one title holds the other's
    words or subtitle. Typo and partial titles count only with a matching tracklist; a title of symbols alone
    agrees only exactly."""
    return _agreement(title_keys(local_title, artist_names), local_title,
                      title_keys(remote_title, artist_names), remote_title)


# Best first; "tracks" is a release matched by its tracklist alone, with no title.
TITLE_RANK = {"exact": 0, "fuzzy": 1, "typo": 2, "partial": 3, "tracks": 4}


def ranked_title_matches(local_title: object, groups: list[tuple[dict, set[str]]],
                         artist_names: tuple[str, ...] = ()) -> list[tuple[dict, str]]:
    """Every release group agreeing with a local album, best first: an exact title before
    a near spelling, a typo or a partial one, and a group titled exactly like the album
    before one that only contains it (a "Workin', Relaxin', Steamin'" compilation)."""
    local = title_keys(local_title, artist_names)
    local_folded = fold(local_title)
    matches = []
    for group, keys in groups:
        agreements = []
        official = _agreement(local, local_title, keys, group.get("title"))
        if official:
            agreements.append(official)
        comment = str(group.get("disambiguation") or "").strip()
        comment_title = _AKA.sub("", comment).strip("“”\"'«»„ ")
        comment_agreement = _agreement(
            local, local_title, title_keys(comment_title, artist_names), comment_title
        ) if comment_title else None
        if comment_agreement:
            # Unstructured comments may be descriptors; only explicit aliases keep their rank.
            agreements.append(comment_agreement if _AKA.match(comment) else "partial")
        if agreements:
            matches.append((group, min(agreements, key=TITLE_RANK.__getitem__)))
    # Among equal titles, the group titled exactly like the album first, and another version
    # ("X (instrumental)") after the regular ones.
    return sorted(matches, key=lambda item: (TITLE_RANK[item[1]], fold(item[0].get("title")) != local_folded,
                                             alternate_version(item[0].get("title"), (), local_title)))


def year_of(value: object) -> int | None:
    match = re.match(r"\s*(\d{4})", str(value or ""))
    return int(match.group(1)) if match else None


_EVIDENCE_SIGNALS = frozenset({"year", "track_count", "track_list", "durations"})


# An English contraction is its words written out: "You’ll" is "You will".
_CONTRACTIONS = {"ll": "will", "re": "are", "ve": "have", "m": "am"}
_CONTRACTION = re.compile(r"(?<=\w)['’](ll|re|ve|m)\b|n['’]t\b", re.IGNORECASE)


def _spelled_out(match: re.Match) -> str:
    return " " + _CONTRACTIONS[match.group(1).casefold()] if match.group(1) else " not"


# A track's span on one continuous recording leading its title: "3:50:18 - 4:02:15 / Vision 1".
_TIME_SPAN = re.compile(r"^\s*\d{1,2}(?::\d{2}){1,2}\s*[-–—]\s*\d{1,2}(?::\d{2}){1,2}\s*/\s*")


def _track_title_forms(title: object) -> frozenset[str]:
    """A track title with and without its brackets and edition words ("Malawëlëkaahm
    (2020 remastered)"), repaired when its tag was misread, and without a leading time span."""
    return _title_forms(str(title or ""))


@lru_cache(maxsize=_REMEMBERED_TITLES)
def _title_forms(title: str) -> frozenset[str]:
    forms = set()
    for text in {title, repaired(title) or "", _CONTRACTION.sub(_spelled_out, title),
                 _TIME_SPAN.sub("", title), *misread_forms(title)}:
        # A title and its translation in brackets: "Winter (Зима)" is "Зима" too; and beside it, in another
        # script: "Медный Экспресс · The Copper Express" is either title (matcher 12).
        translations = {inner for inner in _BRACKETS.findall(text)
                        if _scripts(inner) and _scripts(inner).isdisjoint(_scripts(_BRACKETS.sub(" ", text)))}
        sides = _TRANSLATION_SEPARATOR.split(text)
        if len(sides) == 2 and all(_scripts(side) for side in sides) \
                and _scripts(sides[0]).isdisjoint(_scripts(sides[1])):
            translations |= set(sides)
        for form in {text, _BRACKETS.sub(" ", text), _without_nested_brackets(text), _WAVE_BRACKETS.sub(" ", text),
                     *translations}:
            folded = fold(form)
            forms |= {folded, _EDITION_SUFFIX.sub("", folded), part_form(folded), _title_numbers(folded)}
    # A classical title's key and work words in one language ("en Ré majeur" is "in D").
    forms |= key_forms(title)
    # Spacing differs between tags and MusicBrainz ("Main Theme" / "MainTheme").
    forms |= {_SPACELESS + _compact(form) for form in forms}
    return frozenset(forms - {"", _SPACELESS})


def _without_nested_brackets(text: str) -> str:
    """The title without its brackets, those inside others too: "Song (theme of 「Show」)" is "Song"."""
    previous = None
    while previous != text:
        previous, text = text, _INNERMOST_BRACKETS.sub(" ", text)
    return text


# A bracket holding no other bracket, removed innermost first.
_INNERMOST_BRACKETS = re.compile(r"[\(\[\{「『【〈《][^\(\[\{「『【〈《\)\]\}」』】〉》]*[\)\]\}」』】〉》]")


# A title and its translation written side by side: "Медный Экспресс · The Copper Express".
_TRANSLATION_SEPARATOR = re.compile(r"\s+[\u00b7=]\s+")


# A part marker in any form: "Pt.1", "pt. I", "Part 1", "Part One" (folded "pt 1", "pt i", "part 1",
# "part one").
_ROMAN = {numeral: str(number) for number, numeral in enumerate(
    "i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx".split(), start=1)}
_WORDS = "one two three four five six seven eight nine ten eleven twelve".split()
_ROMAN |= {word: str(number) for number, word in enumerate(_WORDS, start=1)}
# A digit may follow the marker directly ("pt1"); a numeral or word needs the space ("Parti" is no part).
_PART_MARKER = re.compile(r"\b(?:pt|part)(?:\s*(\d{1,2})|\s+([ivx]{1,5}|" + "|".join(_WORDS) + r"))\b")


def part_form(folded: str) -> str:
    """A folded title with its part markers in one form, wherever the brackets and comma put
    them: "Barque (Amduat), Pt.1" and "Barque (Amduat pt. I)" are both "barque amduat part 1"."""
    def marker(match: re.Match) -> str:
        number = match.group(1) or match.group(2)
        return "part " + _ROMAN.get(number, number.lstrip("0"))
    return _PART_MARKER.sub(marker, folded)


def _title_numbers(folded: str) -> str:
    """A folded track title with its numbers as digits (matcher 12): number words, roman numerals of two
    letters or more, and one roman letter as the last word ("Aorta - Tak I" is "aorta tak 1")."""
    words = _numbers_as_digits(folded).split()
    last = len(words) - 1
    return " ".join(_ROMAN[word] if word in _ROMAN and (len(word) > 1 or 0 < index == last) else word
                    for index, word in enumerate(words))


# Words that name a version of a song rather than another song.
_VERSION_WORDS = re.compile(
    r"\b(?:part \d+|remaster(?:ed)?|live|demo|edit|version|mix|remix|acoustic|instrumental|mono|stereo|"
    r"bonus|extended|alternate|\d{4})\b")


def loose_title(title: object) -> str:
    """A track's song once its part and version words are gone, for telling another song apart:
    "The Sacred Union (Amduat), Pt.2" and "The Sacred Union (Amduat pt. III)" share one."""
    return _loose_title(fold(title))


@lru_cache(maxsize=_REMEMBERED_TITLES)
def _loose_title(folded: str) -> str:
    return " ".join(_VERSION_WORDS.sub(" ", part_form(folded)).split())


def loosely_same_song(local: object, remote: object) -> bool:
    """Whether two titles share a song: the same loose title, or one starting the other ("Soldiers
    of Re" and "Soldiers of Re (Dying Reign pt. II)")."""
    first, second = sorted((loose_title(local).split(), loose_title(remote).split()), key=len)
    return bool(first) and len("".join(first)) >= 6 and second[:len(first)] == first


# A Japanese subtitle between wave dashes: "MainTheme ～Memory of Prize version～".
_WAVE_BRACKETS = re.compile(r"[～〜]([^～〜]*)[～〜]")
# ID3v1 keeps 30 characters; the tag ends wherever the field ran out.
_TRUNCATED_TAG_LENGTHS = range(28, 31)


# MusicBrainz lists a suite's movements after its title: "Edge of the Shore: I. The Quiet Turn
# of Tide / II. Salt Remains", "Orbit Suite - Movements 1 Through 6"; the tags name the
# suite alone.
_SUITE_MOVEMENTS = re.compile(r":\s| / |\s+[-–—]\s+")


def _remote_title_forms(title: object, works: frozenset[str] = frozenset(), *, bare_numbers: bool = True) -> frozenset[str]:
    """A remote track title's forms, those of the suite title before its movements, and those
    of the movement after a work title several tracks share (``works``)."""
    return _release_title_forms(str(title or ""), works, bare_numbers)


@lru_cache(maxsize=_REMEMBERED_TITLES)
def _release_title_forms(title: str, works: frozenset[str], bare_numbers: bool) -> frozenset[str]:
    head = _SUITE_MOVEMENTS.split(title, maxsplit=1)[0]
    return _track_title_forms(title) | (_track_title_forms(head) if head != title else frozenset()) \
        | _track_title_forms(without_work(title, works, bare_numbers=bare_numbers))


# A work's title before its movement: "Mass: Kyrie", "Suite No. 2 : Masks", "Suite - Swing".
_WORK_SEPARATOR = re.compile(r"\s*:\s|\s+[-–—]\s+")


def work_titles(titles) -> frozenset[str]:
    """Folded work titles a list of track titles names first: one before a colon or dash that
    two or more titles share, the words every title of three or more starts with
    ("Polygon Part I" … "XII"), and a suite's head before its numbered movements that two or more titles
    share ("Harbour Empire I. Random Tide", "Part 2: A Sign", matcher 12)."""
    titles = [str(title or "") for title in titles]
    # Every head before a separator, so a suite numbered in words keeps its name ("One: Harbour - A Sign" is
    # headed "one" and "one harbour", matcher 12).
    heads = [fold(title[:found.start()]) for title in titles for found in _WORK_SEPARATOR.finditer(title)]
    works = {head for head in heads if head and heads.count(head) > 1}
    suites = [fold(found.group("head")) or "part" for title in titles
              for found in [_NUMBERED_MOVEMENT.match(title)] if found and (found.group("head").strip() or found.group("part"))]
    works |= {head for head in suites if suites.count(head) > 1}
    folded = [fold(title).split() for title in titles]
    if len(folded) >= 3 and all(folded):
        common = []
        for words in zip(*folded):
            if len(set(words)) > 1:
                break
            common.append(words[0])
        prefix = " ".join(common)
        if len(prefix) >= 4 and all(len(words) > len(common) for words in folded):
            works.add(prefix)
    return frozenset(works)


# A suite's movement after its head: "Harbour Empire II. The Crossing", "Part 2: A Sign" (``part`` with no head).
_NUMBERED_MOVEMENT = re.compile(
    r"^(?P<head>.*?)\s*\b(?P<part>part\s+|pt\.?\s*)?(?:\d{1,2}|[ivxIVX]{1,5})\s*[.:]\s*\S", re.IGNORECASE)
# The movement number a work's title leaves in front: "ii the crossing".
_LEADING_NUMBER = re.compile(r"^(?:\d{1,2}|[ivx]{1,5}) (?=\S)")


def without_work(title: object, works: frozenset[str], *, bare_numbers: bool = True) -> str:
    """The folded title after one of ``works`` it starts with and the movement number after it, else "".
    Without ``bare_numbers`` a number alone after the work names no song: "" (both lists headed, "Other song 3"
    and "Night Three" share only it; "Vela Part III" still meets a release titling it "III" alone)."""
    return _without_work(fold(title), works, bare_numbers) if works else ""


@lru_cache(maxsize=_REMEMBERED_TITLES)
def _without_work(folded: str, works: frozenset[str], bare_numbers: bool) -> str:
    rest = next((folded[len(work) + 1:] for work in sorted(works, key=len, reverse=True)
                 if folded.startswith(work + " ")), "")
    if not bare_numbers and (rest.strip() in _ROMAN or rest.strip().isdigit()):
        return ""
    return _LEADING_NUMBER.sub("", rest)


def _starts_remote_title(title: object, remote_compacts: set[str]) -> bool:
    """A local title cut at ID3v1's 30 characters agrees with the remote title it starts."""
    text = str(title or "").strip()
    if len(text) not in _TRUNCATED_TAG_LENGTHS:
        return False
    compact = _compact(fold(text))
    return len(compact) >= 12 and any(remote.startswith(compact) and remote != compact for remote in remote_compacts)


# Greek written in Latin letters ("Greeklish") spells a sound several ways: χ as ch, kh or h,
# γ as g or gh, υ and η as y or i. Compared by consonants, word by word.
_GREEKLISH_DIGRAPHS = (("ch", "h"), ("kh", "h"), ("gh", "g"), ("th", "t"), ("ph", "f"), ("x", "ks"))


def _consonants(word: str) -> str:
    for spelling, sound in _GREEKLISH_DIGRAPHS:
        word = word.replace(spelling, sound)
    return re.sub(r"[aeiouyh]", "", word)


def greeklish_same(local: object, remote: object) -> bool:
    """A Latin file title spelling a Greek release title: their words' consonants agree, the
    release title's words starting the file's ("Kalokairi Mas - Our summer"), at least
    four consonants in all."""
    if not _GREEK.search(str(remote or "")) or not _LATIN.search(str(local or "")) or _GREEK.search(str(local or "")):
        return False
    remote_words = [_consonants(word) for word in fold(_BRACKETS.sub(" ", str(remote))).split()]
    local_words = [_consonants(word) for word in fold(_BRACKETS.sub(" ", str(local))).split()]
    return sum(map(len, remote_words)) >= 4 and local_words[:len(remote_words)] == remote_words


# A rip's own length offset: every track longer, or every one shorter, by at most this much.
_RIP_OFFSET_SECONDS = 15


def consistent_offset(differences: list[float]) -> float | None:
    """The offset shared by three or more length differences (local minus release) that all
    lie within 3 s of their median, else None."""
    if len(differences) < 3:
        return None
    middle = sorted(differences)[len(differences) // 2]
    return middle if all(abs(difference - middle) <= 3 for difference in differences) else None


# A leftover's title nearly the release leftover's: this similar, or one containing the other.
_NEAR_TITLE_SHARE = 0.8
_NEAR_TITLE_CONTAINED = 4
# A short title a letter off is another song: similarity counts from this many letters.
_NEAR_TITLE_LETTERS = 10
_PART_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10}
_PART_MENTION = re.compile(r"\b(?:(?:part|pt|act|no|op|vol|chapter)\s*)?(\d+|[ivx]+)\b")
_PART_WORD_BEFORE = re.compile(r"\b(?:part|pt|act|no|op|vol|chapter)\s*$")


def part_numbers(title: object) -> tuple[int, ...]:
    """The part or movement numbers a title names: digits, a roman numeral of two letters or
    more, and a single one after "part", "act", "no." and the like ("Part III" is never "Part I")."""
    return _part_numbers(fold(title))


@lru_cache(maxsize=_REMEMBERED_TITLES)
def _part_numbers(folded: str) -> tuple[int, ...]:
    numbers = []
    for match in _PART_MENTION.finditer(folded):
        word = match.group(1)
        if word.isdigit():
            numbers.append(int(word))
        elif word in _PART_ROMAN and (len(word) > 1 or _PART_WORD_BEFORE.search(folded[:match.start(1)])):
            numbers.append(_PART_ROMAN[word])
    return tuple(sorted(numbers))


def title_share(local: object, remote: object) -> float:
    return SequenceMatcher(None, _compact(fold(local)), _compact(fold(remote))).ratio()


def near_title(local: object, remote: object) -> float:
    """How nearly two leftover titles are one song's (0 when not near): the same part numbers, and
    similar spellings or one title containing the other."""
    if part_numbers(local) != part_numbers(remote):
        return 0
    compact, remote_compact = _compact(fold(local)), _compact(fold(remote))
    shorter = min(len(compact), len(remote_compact))
    if shorter >= _NEAR_TITLE_CONTAINED and (compact in remote_compact or remote_compact in compact):
        return 1
    # A short title a letter off is another song ("No Day" is not "No Way").
    share = title_share(local, remote) if shorter >= _NEAR_TITLE_LETTERS else 0
    return share if share >= _NEAR_TITLE_SHARE else 0


_ALBUM_VERSION = re.compile(r"\s*[(\[]album version[)\]]\s*$", re.IGNORECASE)


def _single_album_version(local_album: dict[str, object], remote_tracks: list[dict[str, object]]) -> set[str]:
    """{"album_version"} for a one-song album, its song titled as the album, whose song is the release's
    "<title> (Album Version)" within 3 s or 3 % (matcher 12): a single's other edits are not the album's
    song, its album version is."""
    tracks = local_album.get("tracks") or []
    if len(tracks) != 1 or not local_album.get("title") or fold(tracks[0].get("title")) != fold(local_album["title"]):
        return set()
    seconds = float(tracks[0].get("duration_seconds") or 0)
    return {"album_version"} if seconds and any(
        _ALBUM_VERSION.search(str(track.get("title") or ""))
        and fold(_ALBUM_VERSION.sub("", str(track.get("title")))) == fold(local_album["title"])
        and abs(seconds - float(track.get("length") or 0) / 1000) <= max(3.0, 0.03 * seconds)
        for track in remote_tracks) else set()


def _another_work_in_place(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]) -> bool:
    """A classical work at a track's place that is another work, its length otherwise too, or more than a
    quarter of the works in place other works: one mistagged work whose length fits is a tag to correct. A work
    the release holds at another place, at its length, is no other work: the files are other discs of it, or
    carry no disc number. Files sharing a place for want of a disc number have no known place: there only
    works the release holds nowhere are other works."""
    unnumbered = [track["track_number"] for track in local_tracks
                  if track.get("track_number") and not track.get("disc_number")]
    if len(set(unnumbered)) < len(unnumbered):
        works = [track.get("title") for track in local_tracks if names_a_work(track.get("title"))]
        listed_titles = [track.get("title") for track in remote_tracks if names_a_work(track.get("title"))]
        return bool(listed_titles) and sum(
            all(works_differ(title, listed) for listed in listed_titles) for title in works) * 4 > len(works)
    ordered = sorted(local_tracks, key=lambda track: (int(track.get("disc_number") or 1),
                                                       int(track.get("track_number") or 0)))
    pairs = [(local, remote) for local, remote in zip(ordered, remote_tracks)
             if names_a_work(local.get("title")) and names_a_work(remote.get("title"))]
    differing = [(local, remote) for local, remote in pairs if works_differ(local.get("title"), remote.get("title"))
                 and not any(_every_position_fits([local], [listed]) and same_work(local.get("title"), listed.get("title"))
                             for listed in remote_tracks)]
    return len(differing) * 4 > len(pairs) or any(not _every_position_fits([local], [remote], share=_TITLED_SHARE)
                                                  for local, remote in differing)


def album_signals(local_album: dict[str, object], remote: dict[str, object]) -> set[str]:
    """The evidence beyond the title that a local album and a remote release share.

    ``remote`` carries the release group's first-release date and, once fetched,
    the closest release's tracks (title, length in milliseconds). Three markers are
    not evidence: "lengths_unknown" when MusicBrainz has no lengths to compare,
    "lengths_differ" when every title agrees and every length is off by one offset, and
    "tracks_differ" when its fetched tracks agree on neither titles nor lengths.
    Every length off by one factor (a PAL or tape speed shift, "speed_shifted") is compared at that speed.
    A release's filler tracks (``is_filler``) are no songs of it.
    """
    remote = {**remote, "tracks": [track for track in remote.get("tracks") or [] if not is_filler(track)]} \
        if remote.get("tracks") else remote
    signals = _album_signals(local_album, remote) | _single_album_version(local_album, remote.get("tracks") or [])
    if _another_work_in_place(local_album.get("tracks") or [], remote.get("tracks") or []):
        # A classical work at a track's place that is another work (its opus, number or key) is another
        # recording programme, whatever else agrees (matcher 12).
        return (signals - {"track_list", "durations", "superset", "incomplete", "renamed_track"}) | {"tracks_differ"}
    if signals & {"durations", "superset", "incomplete"}:
        return signals
    factor = _speed_factor(local_album, remote)
    if factor is None:
        # Matcher 16: the release's own songs in its order, their lengths in one proportion, is that release.
        return signals | {"durations", "speed_shifted"} if _one_proportion(local_album, remote, signals) else signals
    shifted = _album_signals(local_album, {**remote, "tracks": [
        {**track, "length": float(track.get("length") or 0) * factor}
        for track in remote.get("tracks") or [] if isinstance(track, dict)]})
    return shifted | {"speed_shifted"} if shifted & {"durations", "superset"} else signals


def without_brackets(title: object) -> str:
    """The title without its bracketed parts: "X [Deluxe Edition] (Disc 2)" is "X"."""
    return " ".join(_BRACKETS.sub(" ", str(title or "")).split())


# A filler track is at most this long (milliseconds).
_FILLER_MS = 10_000


def is_filler(track: object) -> bool:
    """A release track titled only by its own position number and a few seconds long: a spacer between songs
    (matcher 12: an edition listing one after every song), no song of the release."""
    if not isinstance(track, dict):
        return False
    return str(track.get("title") or "").strip() == str(track.get("position") or "") != "" \
        and 0 < float(track.get("length") or 0) <= _FILLER_MS


# A speed shift: every same-titled track's lengths in one ratio, within 0.5 % of each other, between 0.95 and
# 1.05 and not about 1 (no shift), from three tracks.
_SPEED_TRACKS = 3
_SPEED_RANGE = (0.95, 1.05)
_SPEED_AGREEMENT = 0.005


def _places_by_form(forms_of_each: Iterable[Iterable[str]]) -> dict[str, list[int]]:
    """Each title form with the places of the release tracks that have it: a release may have a song several times."""
    places: dict[str, list[int]] = {}
    for index, forms in enumerate(forms_of_each):
        for form in forms:
            places.setdefault(form, []).append(index)
    return places


def _closest_named(track: dict[str, object], forms: Iterable[str], places: Mapping[str, list[int]],
                   remote_tracks: list[dict[str, object]]) -> int | None:
    """The place of the release track named as a file, of several the one closest in length, then the first."""
    seconds = float(track.get("duration_seconds") or 0)
    return min({index for form in forms for index in places.get(form, ())}, default=None, key=lambda index: (
        abs(seconds - float(remote_tracks[index].get("length") or 0) / 1000), index))


def _same_songs_reordered(local_tracks: list[dict[str, object]], forms_of_each: list[set[str]],
                          places: Mapping[str, list[int]], remote_tracks: list[dict[str, object]]) -> bool:
    """Whether three files or more, as many as the release's tracks, are each another of its songs by title, in
    whatever order, nearly all as long within 3 s or 1 % and none further off than a titled pair (3 %)."""
    songs = [_closest_named(track, forms, places, remote_tracks) for track, forms in zip(local_tracks, forms_of_each)]
    if len(local_tracks) < 3 or None in songs or len(set(songs)) != len(remote_tracks):
        return False
    listed = [remote_tracks[place] for place in songs]
    apart, lengths = list(map(_seconds_apart, local_tracks, listed)), [_seconds(track, "length") for track in listed]
    return all(gap is not None and gap <= max(3.0, _TITLED_SHARE * length) for gap, length in zip(apart, lengths)) \
        and sum(gap <= max(3.0, 0.01 * length) for gap, length in zip(apart, lengths)) >= 0.8 * len(apart)


def _songs_no_file_holds(local_tracks: list[dict[str, object]], forms_of_each: list[set[str]],
                         split: list[tuple[int, range]], remote_tracks: list[dict[str, object]],
                         places: Mapping[str, list[int]]) -> int:
    """How many of the release's tracks neither a file's title names, nor a file of several tracks (``split``)
    holds, nor an otherwise titled file is as long as, within 3 s or 3 %."""
    whole = {index for index, _run in split}
    held = {place for _index, run in split for place in run}
    others = []
    for index, (track, forms) in enumerate(zip(local_tracks, forms_of_each)):
        named = {place for form in forms for place in places.get(form, ())}
        held |= named
        if not named and index not in whole:
            others.append(track)
    return sum(place not in held and not any(
        (apart := _seconds_apart(track, remote)) is not None
        and apart <= max(3.0, _TITLED_SHARE * _seconds(remote, "length")) for track in others)
        for place, remote in enumerate(remote_tracks))


def _speed_factor(local_album: dict[str, object], remote: dict[str, object]) -> float | None:
    """The one ratio of local to release lengths of the album's same-titled tracks (each release track
    once), or None when the ratios disagree, fall outside the range or show no shift."""
    remote_tracks = [track for track in remote.get("tracks") or [] if isinstance(track, dict)]
    by_form = _places_by_form(_track_title_forms(track.get("title")) for track in remote_tracks)
    ratios, used = [], set()
    for track in local_album.get("tracks") or []:
        index = _closest_named(track, _track_title_forms(track.get("title")), by_form, remote_tracks)
        if index is None or index in used:
            continue
        used.add(index)
        local_seconds = float(track.get("duration_seconds") or 0)
        remote_seconds = float(remote_tracks[index].get("length") or 0) / 1000
        if local_seconds and remote_seconds:
            ratios.append(local_seconds / remote_seconds)
    if len(ratios) < _SPEED_TRACKS:
        return None
    middle = sorted(ratios)[len(ratios) // 2]
    if not _SPEED_RANGE[0] <= middle <= _SPEED_RANGE[1] or abs(middle - 1) <= _SPEED_AGREEMENT \
            or any(abs(ratio / middle - 1) > _SPEED_AGREEMENT for ratio in ratios):
        return None
    return middle


# One proportion (matcher 16): the songs are the release's, title for title in its order, and this share of them
# last one ratio of their track, each within this share of it; the ratio within this range and not about 1.
# Lengths that as many songs keep one offset of, within a second, are off by that offset, not in a proportion:
# the offset's own rule speaks for them (``_RIP_OFFSET_SECONDS``).
_PROPORTION_RANGE = (0.90, 1.10)
_PROPORTION_SHARE = 0.8
_PROPORTION_AGREEMENT = 0.015
_ONE_OFFSET_SECONDS = 1


def _one_proportion(local_album: dict[str, object], remote: dict[str, object], signals: set[str]) -> bool:
    """Whether the album is the release at another speed: as many songs, each titled as the track at its place,
    and most of their lengths in one proportion to the tracks'. Lengths off without that pattern are not."""
    local_tracks = [track for track in local_album.get("tracks") or [] if isinstance(track, dict)]
    remote_tracks = [track for track in remote.get("tracks") or [] if isinstance(track, dict)]
    if len(local_tracks) != len(remote_tracks) or len(local_tracks) < _SPEED_TRACKS \
            or not {"track_list", "track_count"} <= signals or signals & {"tracks_differ", "lengths_unknown"}:
        return False
    ratios, offsets = [], []
    for local, track in zip(local_tracks, remote_tracks):
        seconds, length = float(local.get("duration_seconds") or 0), float(track.get("length") or 0) / 1000
        if not (seconds and length and _track_title_forms(local.get("title")) & _track_title_forms(track.get("title"))):
            return False
        ratios.append(seconds / length)
        offsets.append(seconds - length)
    most = _PROPORTION_SHARE * len(ratios)
    offset = sorted(offsets)[len(offsets) // 2]
    if sum(abs(off - offset) <= _ONE_OFFSET_SECONDS for off in offsets) >= most:
        return False
    middle = sorted(ratios)[len(ratios) // 2]
    return _PROPORTION_RANGE[0] <= middle <= _PROPORTION_RANGE[1] and abs(middle - 1) > _SPEED_AGREEMENT \
        and sum(abs(ratio / middle - 1) <= _PROPORTION_AGREEMENT for ratio in ratios) >= most


# A single file is a whole release within this share of its total (or 3 s), from two release tracks.
_WHOLE_RELEASE_SHARE = 0.01


def whole_release_length(seconds: float, remote_tracks: list[dict[str, object]]) -> bool:
    """One file as long as a release of two tracks or more, all with lengths: their total, within 1% (3 s at
    least). The matcher decides such a file as that release; LOCAL EXTRAS never lists it (matcher 12)."""
    lengths = [float(track.get("length") or 0) / 1000 for track in remote_tracks]
    if not seconds or len(lengths) < 2 or not all(lengths):
        return False
    return abs(seconds - sum(lengths)) <= max(3.0, _WHOLE_RELEASE_SHARE * sum(lengths))


def _whole_release_in_one_file(local: dict[str, object], remote_tracks: list[dict[str, object]]) -> bool:
    return whole_release_length(float(local.get("duration_seconds") or 0), remote_tracks)


# An album of a few files, each holding several of the release's tracks.
RELEASE_IN_SEVERAL_FILES = "release_in_several_files"


def release_runs(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]) -> list[range]:
    """The release's tracks each of two or more files holds, in order: two or more tracks a file, as long as the file
    within 1 % or 3 s, every track in one of them; of several ways, the closest. Empty when there is none."""
    files = [_seconds(track, "duration_seconds") for track in local_tracks]
    lengths = [_seconds(track, "length") for track in remote_tracks]
    if len(files) < 2 or len(lengths) < 2 * len(files) or not all(files) or not all(lengths):
        return []
    return _closest_runs(files, lengths, 2,
                         lambda seconds, run: whole_release_length(seconds, remote_tracks[run.start:run.stop]))


_LONG_WORK_SECONDS = 600


def _long_works_in_place(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]) -> bool:
    """Long works (ten minutes or more each), one file each, every length the release's track for track
    within 1% (matcher 12): lengths that long agree by chance no more than titles do."""
    lengths = [float(track.get("length") or 0) / 1000 for track in remote_tracks]
    seconds = [float(track.get("duration_seconds") or 0) for track in local_tracks]
    return len(seconds) >= 2 and len(seconds) == len(lengths) and all(
        own >= _LONG_WORK_SECONDS and abs(own - listed) <= max(3.0, _WHOLE_RELEASE_SHARE * listed)
        for own, listed in zip(seconds, lengths))


def _album_signals(local_album: dict[str, object], remote: dict[str, object]) -> set[str]:
    signals: set[str] = set()
    local_year, remote_year = year_of(local_album.get("year")), year_of(remote.get("first_release_date"))
    if local_year and remote_year and abs(local_year - remote_year) <= 1:
        signals.add("year")
    local_tracks = [track for track in local_album.get("tracks") or [] if isinstance(track, dict)]
    remote_tracks = [track for track in remote.get("tracks") or [] if isinstance(track, dict)]
    remote_count = len(remote_tracks) or int(remote.get("track_count") or 0)
    # A suite one side joins in one track counts once on both sides (``joined_suites``).
    merged, split = joined_suites(local_tracks, remote_tracks) if local_tracks and remote_tracks else ([], [])
    joined_away = sum(len(run) - 1 for run, _whole in merged)
    remote_count -= sum(len(run) - 1 for _whole, run in split)
    if len(local_tracks) == 1 and _whole_release_in_one_file(local_tracks[0], remote_tracks):
        # The whole release in one file (an image, a single rip): its length is the release's total
        # (matcher 12); a split into the release's tracks can be suggested.
        return signals | {"durations", "whole_release_in_one_file"}
    if not merged and not split and release_runs(local_tracks, remote_tracks):
        # The whole release in a few files, each holding several of its songs: their lengths are its tracks' in order.
        return signals | {"durations", RELEASE_IN_SEVERAL_FILES}
    if _long_works_in_place(local_tracks, remote_tracks):
        signals.add("long_works_in_place")
    if len(local_tracks) == 1 and local_tracks[0].get("image") and remote_count != 1:
        # The whole disc in one image file: its songs have no files to compare, so the
        # tracklist neither agrees nor differs; the title and the year decide.
        return signals
    # A file of no length beside songs that have one is a broken file, no song (matcher 12).
    sounding = [track for track in local_tracks if float(track.get("duration_seconds") or 0)] or local_tracks
    if local_tracks and remote_count and abs(len(sounding) - joined_away - remote_count) <= 1:
        signals.add("track_count")
    if local_tracks and remote_tracks:
        remote_works = work_titles(track.get("title") for track in remote_tracks)
        local_works = work_titles(track.get("title") for track in local_tracks)
        works = remote_works | local_works
        if works:
            # Titles headed by their work (a concerto's movements): a credit that differs may be the composer's
            # against the performers', which the songs cannot tell (``certainty_marker``).
            signals.add("headed_works")
        # Both lists headed: what follows each head must name a song, not a number alone (matcher 12).
        bare = not (remote_works and local_works)
        # A suite part also agrees by its song alone, whatever marks the part ("Part I -", "A)").
        remote_songs, local_songs = _suite_songs(remote_tracks), _suite_songs(local_tracks)
        remote_by_title = _places_by_form(
            _remote_title_forms(track.get("title"), works, bare_numbers=bare) | _track_title_forms(song)
            | _numbered_part_forms(track.get("title")) for track, song in zip(remote_tracks, remote_songs))
        remote_compacts = {_compact(fold(track.get("title"))) for track in remote_tracks} - {""}
        local_forms = [_track_title_forms(track.get("title"))
                       | _track_title_forms(without_work(track.get("title"), works, bare_numbers=bare))
                       | _track_title_forms(song)
                       for track, song in zip(local_tracks, local_songs)]
        local_titles = [forms for forms in local_forms if forms]
        greek = [track.get("title") for track in remote_tracks if _GREEK.search(str(track.get("title") or ""))]
        medleys = [track.get("title") for track in remote_tracks if _MEDLEY_PARTS.search(str(track.get("title") or ""))]
        joined = {index for run, _whole in merged for index in run} | {whole for whole, _run in split}
        shared = [forms for position, (forms, track) in enumerate(zip(local_forms, local_tracks)) if forms and (
            position in joined or forms & remote_by_title.keys() or _starts_remote_title(track.get("title"), remote_compacts)
            or any(greeklish_same(track.get("title"), title) for title in greek)
            or any(romaji_reads_as(track.get("title"), remote.get("title")) for remote in remote_tracks)
            or any(_misspelt_with_its_length(track, remote) or _contained_with_its_length(track, remote)
                   for remote in remote_tracks)
            or any(medley_agrees(track.get("title"), title, _track_title_forms) for title in medleys))]
        shorter = min(len(local_titles), len(remote_tracks))
        # Most local titles, or (MusicBrainz listing fewer tracks, Karma's cassette)
        # nearly all of the shorter list from four tracks.
        if local_titles and (len(shared) >= max(1, 0.6 * len(local_titles))
                             or (shorter >= 4 and len(shared) >= 0.9 * shorter)):
            signals.add("track_list")
        if split and "track_count" in signals \
                and _songs_no_file_holds(local_tracks, local_forms, split, remote_tracks, remote_by_title) > 1:
            # As many tracks only by chance: files the release lacks stand in for songs of it no file holds.
            signals.discard("track_count")
        local_lengths = [float(track.get("duration_seconds") or 0) for track in local_tracks]
        remote_lengths = [float(track.get("length") or 0) / 1000 for track in remote_tracks]
        if all(local_lengths) and not all(remote_lengths):
            signals.add("lengths_unknown")
        elif all(local_lengths):
            if len(local_lengths) == len(remote_lengths):
                # Equal counts compare track by track: a matching total never hides a
                # 7:40 track against a 3:00 one. Nearly all within 3 s (1 % of a long one), none past 15 s
                # but a bonus track, often recorded elsewhere (matcher 12).
                gaps = [abs(a - b) for a, b in zip(local_lengths, remote_lengths)]
                kept = [gap for gap, track in zip(gaps, local_tracks) if not _BONUS.search(str(track.get("title") or ""))]
                if sum(gap <= max(3, 0.01 * length) for gap, length in zip(gaps, remote_lengths)) >= 0.8 * len(gaps) \
                        and max(kept or [0]) <= 15:
                    signals.add("durations")
                elif len(shared) == len(local_tracks) and _same_songs_reordered(
                        local_tracks, local_forms, remote_by_title, remote_tracks):
                    # The release's own songs, each with its length, in another order (matcher 18).
                    signals.add("durations")
                elif len(shared) == len(local_tracks) and _one_track_off(gaps, remote_lengths):
                    signals.add("durations")
                elif len(shared) == len(local_tracks):
                    # Every title agrees. Every length off one way (each track longer, or each shorter) by up
                    # to 15 s is a rip's own offset, gaps kept or trimmed: the lengths agree (matcher 12; 16:
                    # however the offsets spread), marked "length_offset" so an edition whose lengths fit as
                    # they are still leads, unless they share one ratio (a speed shift, compared at that speed
                    # by album_signals). About one offset further off, or both ways, is another master: not
                    # evidence, and no lengths are proposed.
                    differences = [a - b for a, b in zip(local_lengths, remote_lengths)]
                    if len(differences) >= 3 and (all(d > 0 for d in differences) or all(d < 0 for d in differences)) \
                            and max(map(abs, differences)) <= _RIP_OFFSET_SECONDS \
                            and _speed_factor({"tracks": local_tracks}, {"tracks": remote_tracks}) is None:
                        signals |= {"durations", "length_offset"}
                    elif consistent_offset(differences) is not None:
                        signals.add("lengths_differ")
            else:
                named = [(track, _closest_named(track, forms, remote_by_title, remote_tracks))
                         for track, forms in zip(local_tracks, local_forms)]
                pairs = [(float(track.get("duration_seconds") or 0), float(remote_tracks[index].get("length") or 0) / 1000)
                         for track, index in named if index is not None]
                # A matching total speaks only where the names do not differ: most agree, or
                # they cannot be compared (placeholders, another script).
                if len(pairs) >= 3 and all(abs(a - b) <= 3 for a, b in pairs) \
                        or abs(sum(local_lengths) - sum(remote_lengths)) <= 0.02 * sum(remote_lengths) \
                        and (len(shared) >= 0.5 * len(local_tracks) or _titles_unusable(local_tracks, remote_tracks)):
                    signals.add("durations")
        if "track_count" not in signals and _incomplete(local_tracks, remote_tracks, local_album.get("title")):
            signals |= {"incomplete", "track_list", "durations"}
        superset = _superset_pairing(remote_tracks, local_tracks, works)
        if superset:
            # An edition and extra local tracks (bonus songs) between or after its own: that
            # edition, the extras listed as LOCAL EXTRAS. A single of a few songs is never the album.
            # Extras recognizably extra material decide it.
            paired, renamed = superset
            signals |= {"superset", "track_list", "durations"} | ({"renamed_track"} if renamed else set())
            if _extras_recognizable(paired, local_tracks):
                signals.add("bonus_extras")
                if len(remote_tracks) >= _MOST_OF_AN_ALBUM * len(local_tracks):
                    # The edition is most of the album: certain of its artist too.
                    signals.add("most_of_album")
        elif "incomplete" not in signals and 3 <= len(local_tracks) < len(remote_tracks):
            # Most of an edition in order is an incomplete copy of it; from three files, fewer is a
            # partial copy, decided and flagged, its files in order by their places too.
            if len(local_tracks) >= _MOST_OF_AN_EDITION * len(remote_tracks):
                in_order = _pairing_in_order(local_tracks, remote_tracks, works)
                if in_order:
                    signals |= {"incomplete", "track_list", "durations"} | ({"renamed_track"} if in_order[1] else set())
                elif len(shared) >= 0.6 * len(local_tracks) and _every_position_fits(
                        local_tracks, remote_tracks[:len(local_tracks)], share=_TITLED_SHARE, offset=True):
                    # The edition's opening tracks, each in its place by its length, most by their titles too:
                    # that edition, its last tracks missing and the other titles corrected (matcher 12).
                    signals |= {"incomplete", "track_list", "durations"} \
                        | ({"renamed_track"} if len(shared) < len(local_tracks) else set())
            elif (part := _part_of_edition(local_tracks, remote_tracks, works)) is not None:
                # A part of an edition, its tracks in order (by index and by place) beside songs the edition
                # lacks (local extras), most of the files from three: a few files never show the album matches
                # overall. The same tracks in another order are only a suggestion.
                in_order = _paired_in_order(part, remote_tracks, works) is not None \
                    and _paired_in_order(sorted(part, key=_place), remote_tracks, works) is not None
                signals |= {"incomplete", "partial_copy", "track_list", "durations"} if in_order else {"reordered_tracks"}
        if "incomplete" in signals and not signals & {"partial_copy", "renamed_track"} \
                and _numbered_gaps_agree(local_tracks, remote_tracks, works):
            signals.add("numbered_gaps")
        def near_in_place(local: dict[str, object], remote: dict[str, object]) -> bool:
            # Every length fits in place, so a title before its parts' list, either side of a bilingual title
            # ("A • B") and a title with its number set aside agree too: the lengths tell the songs apart.
            title = GUEST.sub("", str(local.get("title") or ""))
            forms = {remote.get("title"), _head(remote.get("title")), *_BILINGUAL.split(str(remote.get("title") or ""))}
            unnumbered = "" if names_a_work(title) else _NUMBERED.sub(" ", title)
            return any(near_title(title, form) or (len(fold(unnumbered).replace(" ", "")) >= 6
                                                   and not names_a_work(form)
                                                   and near_title(unnumbered, _NUMBERED.sub(" ", str(form or ""))))
                       for form in forms if form) or _same_movement(local.get("title"), remote.get("title"), works)

        if "track_list" not in signals and _every_position_fits(local_tracks, remote_tracks, share=_TITLED_SHARE) \
                and sum(map(near_in_place, local_tracks, remote_tracks)) >= 0.9 * len(local_tracks):
            # Wider title forms (a suite or work prefix, a guest, a dropped "The", a movement's act and number
            # written another way, a title before its parts' list) where every length agrees in place, within
            # 3 s or 3 % as a titled pair does (matcher 12).
            signals.add("track_list")
        if "track_list" not in signals and _loosely_in_place(local_tracks, remote_tracks):
            # A badly tagged copy: the titles are then ordinary title corrections (matcher 12).
            signals |= {"track_list", "loose_titles"}
        if "track_list" not in signals and lengths_prove(local_tracks, remote_tracks):
            if len(local_tracks) >= _LENGTHS_ONLY_TRACKS and _every_position_fits(local_tracks, remote_tracks) \
                    and _titles_unusable(local_tracks, remote_tracks):
                # Names that cannot be compared (placeholders, another script) leave the
                # lengths to decide: every one in place, from four tracks.
                signals |= {"track_list", "lengths_only"}
            else:
                # Every length in place, the titles otherwise: the release once the album's title
                # agrees; its titles are then ordinary title corrections. Not evidence here.
                signals.add("lengths_proven")
        if not signals & {"track_list", "durations"}:
            signals.add("tracks_differ")
    return signals


# A movement's numbering, written either way: "ACT 2: 10.", "Act II, no. 10.", "4b.", "a.".
_NUMBERING_WORD = re.compile(r"^(?:\d+[a-z]?|(?=[ivxlc])c{0,3}(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})|act|no|nr|op|[a-z])$")


def _same_movement(local: object, remote: object, works: frozenset[str]) -> bool:
    """A ballet's or opera's numbered movement under either numbering, its work title aside: the
    shorter name's words are all in the longer one, a word a typo off at most."""
    def words(title: object) -> set[str]:
        return {word for word in fold(without_work(title, works) or title).split() if not _NUMBERING_WORD.match(word)}

    shorter, longer = sorted((words(local), words(remote)), key=len)
    return bool(shorter) and all(word in longer or any(_within_typo_distance(word, other) for other in longer)
                                 for word in shorter)


# Most of an edition, in order, is an incomplete copy of it.
_MOST_OF_AN_EDITION = 0.8
# An edition with extra local tracks holds at least this share of the album's tracks (its places, when
# files share them).
_EDITION_SHARE_OF_EXTRAS = 0.5
_BONUS = re.compile(r"\bbonus\b", re.IGNORECASE)
# An edition beside bonus files that is this share of the album's files confirms its artist.
_MOST_OF_AN_ALBUM = 0.8
# A renamed track's length is its edition track's, within this many seconds, beside at least this many
# tracks paired by title.
_RENAMED_SECONDS = 3
_TITLE_PAIRED_BESIDE_A_RENAMED_TRACK = 3
# Lengths alone decide (titles unusable) from this many tracks.
_LENGTHS_ONLY_TRACKS = 4
# Every length in place proves a release whose album title agrees from this many tracks.
_LENGTH_PROVEN_TRACKS = 3
_PLACEHOLDER_TRACK_TITLE = re.compile(
    rf"^\s*(?:(?:{TRACK_WORDS}|audio\s*track)\s*\d*|untitled|unknown|\d+)?\s*$", re.IGNORECASE)
# A guest named in a title ("Song (feat. Guest)").
GUEST = re.compile(r"\s*[(\[]\s*(?:feat|ft|featuring|with|performed by)\b[^)\]]*[)\]]", re.IGNORECASE)


def _seconds_apart(local: dict[str, object], remote: dict[str, object]) -> float | None:
    seconds, length = float(local.get("duration_seconds") or 0), float(remote.get("length") or 0) / 1000
    return abs(seconds - length) if seconds and length else None


def _part_of_edition(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]],
                     works: frozenset[str]) -> list[dict[str, object]] | None:
    """The local tracks each the same song as a track of the edition, in their order, when they are three or
    more, most of the files, and the edition is the album's (``edition_held``)."""
    part = [track for track in local_tracks if any(_same_song(track, remote, works) for remote in remote_tracks)]
    return part if len(part) >= max(3, _EDITION_SHARE_OF_EXTRAS * len(local_tracks)) \
        and edition_held(len(part), len(local_tracks), len(remote_tracks)) else None


# An edition lacking several of the files is the album's only when the files hold this share of it.
_EDITION_HELD = 0.4


def edition_held(paired: int, files: int, edition_tracks: int, *, share: float = _EDITION_HELD) -> bool:
    """Whether files and an edition with ``paired`` songs in common are one album: the edition lacks one file, or
    one in five, or the files hold a fair share of it. Less on both sides is another release's songs."""
    return files - paired <= max(1, files // 5) or paired >= share * edition_tracks


def _same_song(local: dict[str, object], remote: dict[str, object], works: frozenset[str]) -> bool:
    """One local track and one release track: the title agrees (its forms, or every word of it in
    the release title) and the lengths within 3 s."""
    apart = _seconds_apart(local, remote)
    if apart is None or apart > 3:
        return False
    forms = _track_title_forms(local.get("title")) | _track_title_forms(without_work(local.get("title"), works))
    words = fold(local.get("title")).split()
    return bool(forms & _remote_title_forms(remote.get("title"), works)) or bool(words) and all(
        word in _compact(fold(remote.get("title"))) for word in words) or bool(near_title(local.get("title"), remote.get("title")))


def _paired_in_order(fewer: list[dict[str, object]], more: list[dict[str, object]], works: frozenset[str], *,
                     renamed: bool = False, by_place: bool = False) -> list[int] | None:
    """The index in ``more`` of each track of ``fewer``, each the same song, in order; None when one has none.

    ``by_place``: at most one file of each place of ``more`` pairs, whichever of its files is the song.
    ``renamed``: exactly one track whose title differs pairs by its length alone (within 3 s) with the next
    track that fits; every other track is the same song, three at least (matcher 11)."""
    places: dict[object, list[int]] = {}
    for index, track in enumerate(more):
        places.setdefault(_place(track) if by_place else index, []).append(index)
    slots = list(places.values())
    paired, position, renamed_at = [], 0, None
    for count, track in enumerate(fewer):
        # Of a place's files, one naming the same kind of version first: "Starfield" pairs with
        # "Starfield", not with "Starfield (Instrumental)" beside it (matcher 12).
        extra = bool(_EXTRA_MATERIAL.search(fold(track.get("title"))))
        found = _first_slot(slots, position, lambda index: _same_song(track, more[index], works)
                            or _same_song(more[index], track, works),
                            prefer=lambda index: bool(_EXTRA_MATERIAL.search(fold(more[index].get("title")))) != extra)
        if found is None and renamed and renamed_at is None:
            found = _first_slot(slots, position, lambda index: _lengths_within(track, more[index], _RENAMED_SECONDS))
            renamed_at = count if found is not None else None
        if found is None:
            return None
        paired.append(found[1])
        position = found[0] + 1
    if renamed and (renamed_at is None or len(fewer) - 1 < _TITLE_PAIRED_BESIDE_A_RENAMED_TRACK):
        return None
    return paired


def _lengths_within(one: dict[str, object], other: dict[str, object], seconds: float) -> bool:
    """A local track and a release track, either way round, whose lengths are known and within ``seconds``."""
    local, remote = (one, other) if one.get("duration_seconds") is not None else (other, one)
    apart = _seconds_apart(local, remote)
    return apart is not None and apart <= seconds


def _first_slot(slots: list[list[int]], start: int, fits, prefer=None) -> tuple[int, int] | None:
    """The first slot from ``start`` with an index that ``fits``: (slot, index); within a slot, the first
    whose ``prefer`` key is lowest."""
    for slot in range(start, len(slots)):
        index = min((index for index in slots[slot] if fits(index)), key=prefer or (lambda _index: 0), default=None)
        if index is not None:
            return slot, index
    return None


def _pairing_in_order(fewer: list[dict[str, object]], more: list[dict[str, object]], works: frozenset[str], *,
                      by_place: bool = False) -> tuple[list[int], bool] | None:
    """Every track of ``fewer`` the same song as a track of ``more`` in order, else all but one renamed track:
    the pairing and whether a renamed track was needed."""
    paired = _paired_in_order(fewer, more, works, by_place=by_place)
    if paired is not None:
        return paired, False
    paired = _paired_in_order(fewer, more, works, renamed=True, by_place=by_place)
    return (paired, True) if paired is not None else None


def _superset_pairing(edition: list[dict[str, object]], local_tracks: list[dict[str, object]],
                      works: frozenset[str]) -> tuple[list[int], bool] | None:
    """An edition whose tracks all pair in order with local files, holding at least half the album: the
    pairing and whether a renamed track was needed. With files sharing a place (copies, other versions),
    the album's places count, each paired with one of its files (matcher 11), and pairing by place wins
    where only it leaves recognizable extras: songs 1-8 beside their instrumentals numbered 1-7 (matcher 12)."""
    if len(local_tracks) <= len(edition):
        return None
    paired = None
    if len(edition) >= max(3, _EDITION_SHARE_OF_EXTRAS * len(local_tracks)):
        paired = _pairing_in_order(edition, local_tracks, works)
    places = len({_place(track) for track in local_tracks})
    if (not paired or not _extras_recognizable(paired[0], local_tracks)) and places < len(local_tracks) \
            and len(edition) >= max(3, _EDITION_SHARE_OF_EXTRAS * places):
        by_place = _pairing_in_order(edition, local_tracks, works, by_place=True)
        if not paired or by_place and _extras_recognizable(by_place[0], local_tracks):
            paired = by_place
    return paired


def _place(track: dict[str, object]) -> tuple[int, int]:
    return int(track.get("disc_number") or 1), int(track.get("track_number") or 0)


# A title naming extra material: another version, a bonus or a recording of another kind.
_EXTRA_MATERIAL = re.compile(
    r"\b(?:bonus|live|demo|remaster(?:ed)?|version|mix|remix|edit|acoustic|instrumental|alternate|alt|take|"
    r"outtake|rehearsal|session|single|radio|extended|unplugged|karaoke|mono|stereo)\b", re.IGNORECASE)


def _extras_recognizable(paired: list[int], local_tracks: list[dict[str, object]]) -> bool:
    """Whether every local track the edition's own (``paired`` in order) leave over is extra material:
    after the edition's last track, a second file at a paired track's place, or named as another
    version or a bonus."""
    paired_set = set(paired)
    places = {_place(local_tracks[index]) for index in paired}
    extras = [(index, track) for index, track in enumerate(local_tracks) if index not in paired_set]
    return all(index > paired[-1] or _EXTRA_MATERIAL.search(fold(track.get("title"))) or _place(track) in places
               for index, track in extras)


# Another version of an album's songs: "instrumental", "live", "remixes"; on a release, named in brackets
# ("X (instrumental)", "[Live in Y]").
_OTHER_VERSIONS = r"\b(?:instrumentals?|remix(?:es|ed)?|live|acoustic|demos?|karaoke|orchestral|unplugged|a ?cappella)\b"
_VERSION_WORD = re.compile(_OTHER_VERSIONS, re.IGNORECASE)
_ALTERNATE_VERSION = re.compile(r"[(\[][^)\]]*" + _OTHER_VERSIONS, re.IGNORECASE)


def alternate_version(title: object, track_titles, album_title: object, *, local_titles=()) -> bool:
    """Whether a release is another version of the album's songs (matcher 12): its title, or every one of its
    tracks, names another version in brackets, while neither the album's own title nor every one of its files
    names one. Such a release is the album's only when no regular release fits: its songs are a bonus part of
    the regular one."""
    local = [str(name or "") for name in local_titles]
    if _VERSION_WORD.search(str(album_title or "")) or local and all(_VERSION_WORD.search(name) for name in local):
        return False
    titles = [str(name or "") for name in track_titles]
    return bool(_ALTERNATE_VERSION.search(str(title or ""))
                or titles and all(_ALTERNATE_VERSION.search(name) for name in titles))


_VERSION_KINDS = {
    "instrumental": r"\binstrumentals?\b|\bkaraoke\b", "voices": r"\ba ?cap+ella\b", "live": r"\blive\b",
    "remix": r"\b(?:re)?mix(?:ed)?\b", "demo": r"\bdemo\b", "acoustic": r"\b(?:acoustic|unplugged)\b"}
_IN_BRACKETS = re.compile(r"[(\[]([^)\]]*)")
_SAME_RECORDING_MIX = re.compile(r"\b(?:original|album|main|single|stereo|mono|remaster(?:ed)?) mix\b", re.IGNORECASE)


def version_kinds(title: object) -> set[str]:
    """The versions a title names in brackets: "live", "remix", "instrumental" and so on."""
    named = _SAME_RECORDING_MIX.sub(" ", " ".join(_IN_BRACKETS.findall(str(title or ""))))
    return {kind for kind, words in _VERSION_KINDS.items() if re.search(words, named, re.IGNORECASE)}


def another_version(local: object, remote: object) -> bool:
    """Whether two titles name different versions of a song in brackets: "(live)" beside "(instrumental)", or a
    remix beside a title naming none. A version only one of them names is otherwise the same song's."""
    mine, theirs = version_kinds(local), version_kinds(remote)
    return bool(mine and theirs and not mine & theirs) or bool({"remix"} & mine and not theirs)


# A titled pair's lengths agree within 3 s or this share of the release's (another transfer's speed).
_TITLED_SHARE = 0.03
# A title before the list of its parts: "Glass Witnesses: a). Sea Song / b). Shore".
_PARTS_LIST = re.compile(r"\s*:\s*(?:a|i|1)\s*[).].*$", re.IGNORECASE)


def _suite_songs(tracks: list[dict[str, object]]) -> list[str | None]:
    """Each track's song without its suite and part, for a suite part with a song; else None."""
    titles = [str(track.get("title") or "") for track in tracks]
    return [(strip_suite(title, part) or None) if part and part.song else None
            for title, part in zip(titles, album_suites(titles))]


# "II. Vaults": a suite's part under its numeral alone, the suite unnamed.
_PART_NUMERAL = re.compile(r"^[IVX]+\s*[.):]\s*(?=\S)")


def _numbered_part_forms(title: object) -> set[str]:
    text = str(title or "")
    return _track_title_forms(_PART_NUMERAL.sub("", text)) if _PART_NUMERAL.match(text) else set()


_BILINGUAL = re.compile(r"\s+[•·|]\s+")
_NUMBERED = re.compile(r"[#№]\s*\d+\b")


def _head(title: object) -> str:
    return _PARTS_LIST.sub("", str(title or ""))


def _every_position_fits(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]], *,
                         share: float = 0, offset: bool = False) -> bool:
    """Every length agrees in place within 3 s, or ``share`` of the release track's length if that is more;
    with ``offset``, measured from the median difference (a rip's own offset)."""
    local_lengths = [float(track.get("duration_seconds") or 0) for track in local_tracks]
    remote_lengths = [float(track.get("length") or 0) / 1000 for track in remote_tracks]
    if not local_lengths or len(local_lengths) != len(remote_lengths) or not all(local_lengths + remote_lengths):
        return False
    differences = [local - remote for local, remote in zip(local_lengths, remote_lengths)]
    shift = sorted(differences)[len(differences) // 2] if offset else 0
    return all(abs(difference - shift) <= max(3, share * length)
               for difference, length in zip(differences, remote_lengths))


# This many lengths in place, and this share of the album's, prove a release by themselves (matcher 18): the others
# may be off by a track's own gap.
_LENGTHS_IN_PLACE = 8
_LENGTHS_IN_PLACE_SHARE = 0.8


def _one_track_off(gaps: list[float], lengths: list[float]) -> bool:
    """Eight tracks or more and nine in ten within 3 s of the release's in place, the others within a tenth of their
    length (a longer fade, matcher 18): under agreeing titles the same recordings."""
    return sum(gap <= 3 for gap in gaps) >= max(_LENGTHS_IN_PLACE, 0.9 * len(gaps)) \
        and all(gap <= max(3, 0.1 * length) for gap, length in zip(gaps, lengths))


def _most_positions_fit(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]) -> bool:
    """Of as many tracks as the release's, eight lengths or more and four in five agree in place within 3 s, and
    the others within 15 s."""
    if len(local_tracks) != len(remote_tracks):
        return False
    apart = [_seconds_apart(local, remote) for local, remote in zip(local_tracks, remote_tracks)]
    if None in apart:
        return False
    fitting = sum(seconds <= 3 for seconds in apart)
    return fitting >= max(_LENGTHS_IN_PLACE, _LENGTHS_IN_PLACE_SHARE * len(apart)) and max(apart) <= _RIP_OFFSET_SECONDS


def lengths_prove(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]) -> bool:
    """Whether the lengths alone say each file is the release's track at its own place (``lengths_proven``)."""
    return len(local_tracks) >= _LENGTH_PROVEN_TRACKS and (
        _every_position_fits(local_tracks, remote_tracks) or _most_positions_fit(local_tracks, remote_tracks))


# A badly tagged copy (matcher 12): of the same count, every length in place, this share of the names
# agrees loosely; a Japanese title's reading this near the Latin one.
_LOOSE_SHARE = 0.7
_LOOSE_READING_SHARE = 0.7
_STEM_LETTERS = 5


def _stems(title: object) -> set[str]:
    """A title's folded words of four letters or more, each cut to its first five letters (an inflected
    "Мельника" and "Мельнику" meet), the generic words aside."""
    return {word[:_STEM_LETTERS] for word in fold(title).split()
            if len(word) >= 4 and word not in _GENERIC_TITLE_WORDS}


def _loosely_in_place(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]) -> bool:
    """Two or more tracks, as many as the release's, every length in place within 3 s or 3 % and most names
    sharing a word stem or read alike. A release listing no lengths needs every name read alike from
    Japanese: the reading alone tells the songs apart."""
    if len(local_tracks) < 2 or len(local_tracks) != len(remote_tracks) \
            or not all(float(track.get("duration_seconds") or 0) for track in local_tracks):
        return False
    pairs = [(local.get("title"), remote.get("title")) for local, remote in zip(local_tracks, remote_tracks)]
    if not any(track.get("length") for track in remote_tracks):
        return all(romaji_reads_as(local, remote, share=_LOOSE_READING_SHARE) for local, remote in pairs)
    named = sum(bool(_stems(local) & _stems(remote)) or romaji_reads_as(local, remote, share=_LOOSE_READING_SHARE)
                for local, remote in pairs)
    return named >= _LOOSE_SHARE * len(pairs) \
        and _every_position_fits(local_tracks, remote_tracks, share=_TITLED_SHARE)


def _titles_unusable(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]) -> bool:
    """Local names that cannot be compared: all placeholders ("Track 01", "Untitled"), or in
    another script than the release's."""
    local_titles = [str(track.get("title") or "") for track in local_tracks]
    if all(_PLACEHOLDER_TRACK_TITLE.match(title) for title in local_titles):
        return True
    return has_non_latin_letters(*local_titles) != has_non_latin_letters(*(track.get("title") for track in remote_tracks))


def _numbered_gaps_agree(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]],
                         works: frozenset[str]) -> bool:
    """An incomplete copy whose own track numbers skip where the release's missing tracks sit (matcher 16): every
    file is the song at its number in the release, and a number below the last file's is absent. Files numbered
    1 to n without a gap show no such thing: they may be a shorter edition."""
    numbers = [int(track.get("track_number") or 0) for track in local_tracks]
    if any(int(track.get("disc_number") or 1) != 1 for track in local_tracks) or len(set(numbers)) != len(numbers) \
            or not numbers or min(numbers) < 1 or max(numbers) > len(remote_tracks) \
            or len(numbers) == max(numbers):
        return False
    return all(_same_song(track, remote_tracks[number - 1], works) for track, number in zip(local_tracks, numbers))


def _incomplete(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]],
                album_title: object = None) -> bool:
    """A few tracks of a longer release (decided, with the album marked incomplete): each file in its own place
    of the release, within 3 s of its length, every word of its title in that track's title ("Intro - Low
    Tide" is "Low Tide (intro) (live)"). One file only when it is not the album's title song, which may be
    the single (matcher 12); the album's title and year then decide with it (``_decision``)."""
    if not 1 <= len(local_tracks) < len(remote_tracks):
        return False
    if len(local_tracks) == 1 and (not fold(album_title) or fold(album_title) in fold(local_tracks[0].get("title"))):
        return False
    for track in local_tracks:
        place = int(track.get("track_number") or 0)
        if int(track.get("disc_number") or 1) != 1 or not 1 <= place <= len(remote_tracks):
            return False
        remote = remote_tracks[place - 1]
        seconds, length = float(track.get("duration_seconds") or 0), float(remote.get("length") or 0) / 1000
        words = fold(track.get("title")).split()
        if not (seconds and length and abs(seconds - length) <= 3 and words) \
                or not all(word in _compact(fold(remote.get("title"))) for word in words):
            return False
    return True


def _misspelt_with_its_length(local: dict[str, object], remote: dict[str, object]) -> bool:
    """A title a letter or two off (a tag or a MusicBrainz title that lost its accented letters)
    with the same length, within 3 s. A title of four letters may be one letter off after its first
    ("Grey" and "Gray", matcher 12): the typo rule alone starts at five letters, since a short word a letter
    off is often another word; the length is what tells a slip."""
    seconds, length = float(local.get("duration_seconds") or 0), float(remote.get("length") or 0) / 1000
    if not (seconds and length) or abs(seconds - length) > 3:
        return False
    a, b = _compact(fold(local.get("title"))), _compact(fold(remote.get("title")))
    return _within_typo_distance(a, b) or len(a) == len(b) == _SHORT_SLIP_LETTERS and a[0] == b[0] and sum(
        x != y for x, y in zip(a, b)) == 1


_SHORT_SLIP_LETTERS = 4
# A title inside the other names its song from this many letters.
_CONTAINED_TITLE_LETTERS = 4


def _contained_with_its_length(local: dict[str, object], remote: dict[str, object]) -> bool:
    """Every word of one title inside the other ("Second Battle - Intro" and "Second Battle", "[Bonus] Tribute -
    My Sweet Lantern (Ada North)" and "My Sweet Lantern") with the same length, within 3 s (matcher 12). A title
    naming only the other's part in brackets ("Finale" of "Harbour Clan (Finale)") is another track."""
    seconds, length = float(local.get("duration_seconds") or 0), float(remote.get("length") or 0) / 1000
    if not (seconds and length) or abs(seconds - length) > 3:
        return False
    titles = sorted((str(local.get("title") or ""), str(remote.get("title") or "")), key=lambda title: len(fold(title).split()))
    shorter, longer = fold(titles[0]).split(), fold(titles[1]).split()
    unbracketed = set(fold(_BRACKETS.sub(" ", titles[1])).split())
    return len("".join(shorter)) >= _CONTAINED_TITLE_LETTERS and set(shorter) <= set(longer) \
        and bool(set(shorter) & unbracketed)


# A medley's parts: "Main Title / Harbour Lights". One named by one of its songs has at most
# this many parts; its parts run together agree from this many letters at this similarity (a few
# typos in a long run of cue names).
# " / ", or a slash between two words of three letters or more ("Main Title/Harbour Lights", not "AC/DC").
_MEDLEY_PARTS = re.compile(r"\s+/\s+|(?<=[^\W\d_]{3})/(?=[^\W\d_]{3})")
_MEDLEY_PART_LIMIT = 3
_MEDLEY_RUN_LETTERS = 20
_MEDLEY_RUN_SIMILARITY = 0.9


def medley_agrees(local: object, remote: object, forms) -> bool:
    """A medley ("Main Title / Harbour Lights") agrees with a file naming one song of a short
    medley, or a run of two or more of its parts, slashes kept or dropped, with a few typos."""
    parts = [part for part in _MEDLEY_PARTS.split(str(remote or "")) if part.strip()]
    if len(parts) < 2:
        return False
    local_parts = [part for part in _MEDLEY_PARTS.split(str(local or "")) if part.strip()]
    if len(local_parts) == 1 and len(parts) <= _MEDLEY_PART_LIMIT \
            and any(forms(local) & forms(part) for part in parts):
        return True
    if len(local_parts) >= 2 and any(
            all(forms(mine) & forms(theirs) for mine, theirs in zip(local_parts, parts[start:]))
            for start in range(len(parts) - len(local_parts) + 1)):
        return True
    compact = _compact(fold(" ".join(local_parts)))
    if len(compact) < _MEDLEY_RUN_LETTERS:
        return False
    return any(SequenceMatcher(None, compact, _compact(fold(" ".join(parts[start:end])))).ratio()
               >= _MEDLEY_RUN_SIMILARITY
               for start in range(len(parts)) for end in range(start + 2, len(parts) + 1))


def album_level(title: str | None, signals: set[str]) -> str | None:
    """"strong" (title plus two signals), "agree" (title plus one), "title" (title only).

    A typo, a partial title or a release matched by its tracks alone counts only with
    a matching tracklist, and an album whose fetched tracks differ in titles and
    lengths is no evidence at all."""
    if not title or "tracks_differ" in signals:
        # Matching is led by the tracks (owner, 2026-11-10): a release whose fetched tracks
        # differ in titles and lengths is not this album, whatever its title, year or count.
        return None
    evidence = signals & _EVIDENCE_SIGNALS
    if title in {"typo", "partial", "tracks"} and "track_list" not in evidence:
        return None
    if title == "tracks" and ("track_count" not in evidence or not signals & {"durations", "lengths_unknown"}):
        # Tracks alone, with no title to agree, need their count and lengths too.
        return None
    if len(evidence) >= 2:
        return "strong"
    if evidence:
        return "agree"
    # A near spelling is never evidence on its own.
    return "title" if title == "exact" else None


# MusicBrainz's special-purpose artists name no artist; never a match.
SPECIAL_PURPOSE_ARTISTS = frozenset({
    "89ad4ac3-39f7-470e-963a-56509c546377",  # Various Artists
    "125ec42a-7229-4250-afc5-e057484327fe",  # [unknown]
})
_COLLABORATION = re.compile(
    r"\s(?:&|and|und|et|y|и|with|feat\.?|ft\.?|featuring|vs\.?|x|meets|\+|-|–)\s|,\s|/|;|×|\s·\s", re.IGNORECASE)
_LEVEL_RANK = {"strong": 2, "agree": 1}


def has_non_latin_letters(*texts: object) -> bool:
    """Whether any text has a letter outside the Latin script ("Навигатор", "天門")."""
    return any(character.isalpha() and not unicodedata.name(character, "").startswith("LATIN")
               for text in texts for character in str(text or ""))


def collaboration_participants(name: object) -> list[str]:
    """The artists a collaboration name joins ("A & B", "A feat. B", "A/B"); none for one name."""
    parts = [part.strip() for part in _COLLABORATION.split(str(name or "")) if part and part.strip()]
    return parts if len(parts) > 1 else []


def same_collaboration(local_name: object, name: object) -> bool:
    """Whether two collaboration names join the same artists, each named fully or by part of
    its name ("Tam Hollis & Corin Varga" and MusicBrainz's duo "Varga & Hollis")."""
    local, other = collaboration_participants(local_name), collaboration_participants(name)
    if not local or len(local) != len(other) or len(local) > 6:
        return False
    words = [set(fold(part).split()) for part in local]
    other_words = [set(fold(part).split()) for part in other]
    return any(all(a and b and (a <= b or b <= a) for a, b in zip(words, order))
               for order in permutations(other_words))


def name_relation(local_name: object, candidate: dict[str, object]) -> str:
    """How a candidate's name relates to the local name: "same", "spelling" (a near or
    reordered spelling), "contains" (one name inside the other), "collaboration" (the
    local name joins several artists and the candidate is only one of them) or "different"."""
    local_keys = name_keys(local_name)
    candidate_keys = candidate_name_keys(candidate)
    if local_keys & candidate_keys:
        return "same"
    local = fold(local_name)
    names = [fold(candidate.get("canonical_name"))] + [
        fold(alias.get("name")) for alias in candidate.get("aliases") or [] if isinstance(alias, dict)]
    names = [name for name in names if name]
    if any(sorted(name.split()) == sorted(local.split()) or SequenceMatcher(None, local, name).ratio() >= 0.85
           for name in names):
        return "spelling"
    if _COLLABORATION.search(str(local_name or "")):
        return "collaboration"
    if any(re.search(rf"\b{re.escape(name)}\b", local) or re.search(rf"\b{re.escape(local)}\b", name)
           for name in names if local):
        return "contains"
    return "different"


def album_rank(album: dict[str, object]) -> tuple[int, int, int, int]:
    """How strongly one album agrees: level, then a certain tracklist (all titles and the
    count), then track-level signals, then all signals.

    A wrong year in the tags never outweighs matching tracks. The year is never needed for a
    certain match (``_CERTAIN_SIGNALS``) and only breaks ties left by the tracks, such as
    between two editions with the same tracklist."""
    signals = set(album.get("signals") or ()) & _EVIDENCE_SIGNALS
    return (_LEVEL_RANK.get(str(album.get("level")), 0), int(certain_tracklist(set(album.get("signals") or ()))),
            len(signals & {"track_list", "durations"}), len(signals))


def fit_rank(album: dict[str, object]) -> tuple[int, int, int, int]:
    """``album_rank`` for choosing between releases that fit: the tag's year, which cannot be trusted, never
    prefers one."""
    *certainty, signals = album_rank(album)
    return (*certainty, signals - ("year" in set(album.get("signals") or ())))


def assign_albums(candidates: list[dict[str, object]]) -> None:
    """Give each local album to the one candidate with strictly the strongest evidence on it.

    Two candidates agreeing equally on the same album prove neither: the album is
    shared and counts for no one. Sets ``assigned`` on every album entry.
    """
    album_count = max((len(candidate.get("albums") or []) for candidate in candidates), default=0)
    for index in range(album_count):
        entries = [candidate["albums"][index] for candidate in candidates
                   if index < len(candidate.get("albums") or [])]
        for entry in entries:
            entry["assigned"] = False
        agreeing = sorted((entry for entry in entries if _LEVEL_RANK.get(str(entry.get("level")), 0)),
                          key=album_rank, reverse=True)
        if agreeing and (len(agreeing) == 1 or album_rank(agreeing[0]) > album_rank(agreeing[1])):
            agreeing[0]["assigned"] = True


def contested_albums(candidates: list[dict[str, object]]) -> set[int]:
    """Albums on which more than one candidate agrees."""
    counts: dict[int, int] = {}
    for candidate in candidates:
        for index, album in enumerate(candidate.get("albums") or []):
            if _LEVEL_RANK.get(str(album.get("level")), 0):
                counts[index] = counts.get(index, 0) + 1
    return {index for index, count in counts.items() if count > 1}


def candidate_score(albums: list[dict[str, object]]) -> tuple[int, int, int]:
    """(score, agreeing albums, strong albums) over the albums assigned to a candidate."""
    held = [album for album in albums if album.get("assigned", True)]
    strong = sum(album.get("level") == "strong" for album in held)
    agreeing = sum(album.get("level") in {"strong", "agree"} for album in held)
    return 2 * strong + (agreeing - strong), agreeing, strong


# An album certainly belongs to a MusicBrainz artist when its title, track titles and
# track count agree with one of that artist's releases (owner decision, 2026-11-08).
_CERTAIN_SIGNALS = frozenset({"track_list", "track_count"})
# An edition in order beside recognizable bonus files, most of the album, is as certain of the artist.
_CERTAIN_BESIDE_BONUS = frozenset({"track_list", "bonus_extras", "most_of_album"})


def certain_tracklist(signals: set[str]) -> bool:
    """Whether an album's tracks certainly are this release's: its titles and count, or an edition that is
    most of the album beside recognizable bonus files."""
    return _CERTAIN_SIGNALS <= signals or _CERTAIN_BESIDE_BONUS <= signals


def certain_albums(candidates: list[dict[str, object]]) -> dict[int, dict[str, object]]:
    """Local albums exactly one candidate certainly matches, by album index."""
    holders: dict[int, dict[str, dict[str, object]]] = {}
    for candidate in candidates:
        for index, album in enumerate(candidate.get("albums") or []):
            if album.get("level") == "strong" and certain_tracklist(set(album.get("signals") or ())):
                holders.setdefault(index, {})[str(candidate.get("mbid"))] = candidate
    return {index: next(iter(owners.values())) for index, owners in holders.items() if len(owners) == 1}


def decide(candidates: list[dict[str, object]], local_name: object = "") -> dict[str, object]:
    """Albums decide first: each album that certainly matches one artist takes it, with no
    margin. Certain albums of one artist match it under any name; certain albums of
    several artists split the local artist per album (Amarok). Without a certain album,
    or for a collaboration, the evidence rules below decide. ``certain`` maps each
    certain album's index to its artist."""
    candidates = [candidate for candidate in candidates
                  if str(candidate.get("mbid") or "").lower() not in SPECIAL_PURPOSE_ARTISTS]
    certain = certain_albums(candidates)
    if _COLLABORATION.search(str(local_name or "")) or any(candidate.get("joint_credit") for candidate in candidates):
        certain = {}
    decision = _decide_on_evidence(candidates, local_name)
    if not certain:
        return {**decision, "certain": certain}
    owners = list({str(owner["mbid"]): owner for owner in certain.values()}.values())
    if len(owners) == 1:
        return {"classification": "matched", "selected": owners[0],
                "candidates": decision.get("candidates") or owners, "certain": certain}
    return {"classification": "per_album", "candidates": owners, "certain": certain}


def _decide_on_evidence(candidates: list[dict[str, object]], local_name: object = "") -> dict[str, object]:
    """Accept one candidate only on decisive album evidence.

    Each candidate carries ``albums`` (its evidence per local album), and may carry
    ``name_agrees``, ``credit_agrees`` and ``sibling`` (an already matched local
    artist with this name). Albums go to the candidate with the strongest evidence
    on them. The winner holds a strong album, and the runner-up holds no album, or
    the winner holds twice its score with two more albums. The winner then needs
    its name, a credit or a sibling to agree; or two strong albums; or, for an
    artist with one local album, a strong album with its tracks confirmed and a
    name that is a spelling or a part of the local one. When no album agrees with
    anyone, a single matched sibling is accepted: its own albums proved it. A name
    alone never decides; a collaboration ("A & B") is never given to one of its artists.
    """
    candidates = [candidate for candidate in candidates
                  if str(candidate.get("mbid") or "").lower() not in SPECIAL_PURPOSE_ARTISTS]
    assign_albums(candidates)
    for candidate in candidates:
        candidate["evidence"] = candidate_score(candidate.get("albums") or [])
    ranked = sorted(candidates, key=lambda candidate: (candidate["evidence"], int(candidate.get("score") or 0)),
                    reverse=True)
    contenders = [candidate for candidate in ranked if candidate["evidence"][1] > 0]
    if contenders:
        winner = contenders[0]
        runner = contenders[1] if len(contenders) > 1 else None
        decisive = runner is None or (
            winner["evidence"][0] >= 2 * runner["evidence"][0]
            and winner["evidence"][1] - runner["evidence"][1] >= 2
        )
        if winner["evidence"][2] >= 1 and decisive:
            relation = name_relation(local_name, winner)
            if winner.get("joint_credit") and relation != "same":
                # MusicBrainz credits the album to several artists ("Petrucci & Rudess"):
                # the local artist is that collaboration, not this one member.
                relation = "collaboration"
            albums = winner.get("albums") or []
            tracks_confirmed = any(
                album.get("assigned", True) and album.get("level") == "strong"
                and set(album.get("signals") or ()) & {"track_list", "durations"} for album in albums)
            if (winner.get("name_agrees") or winner.get("credit_agrees") or winner.get("sibling")
                    or (relation != "collaboration" and (
                        winner["evidence"][2] >= 2
                        or (len(albums) == 1 and tracks_confirmed and relation in {"spelling", "contains"})))):
                return {"classification": "matched", "selected": winner, "candidates": ranked}
            return {"classification": "unconfirmed", "candidates": contenders[:3]}
        return {"classification": "ambiguous" if runner else "unconfirmed", "candidates": contenders}
    tied = [candidate for candidate in ranked
            if any(_LEVEL_RANK.get(str(album.get("level")), 0) for album in candidate.get("albums") or [])]
    if tied:
        # Albums several candidates agree on equally: the members of a joint credit
        # (a collaboration, offered for confirmation) or same-named artists.
        joint = all(candidate.get("joint_credit") for candidate in tied)
        return {"classification": "unconfirmed" if joint or len(tied) == 1 else "ambiguous",
                "candidates": tied[:3] if joint else tied}
    siblings ={str(candidate.get("mbid")): candidate for candidate in ranked if candidate.get("sibling")}
    if len(siblings) == 1:
        # The same artist under another tag spelling ("Chick_Corea"), already matched
        # on its albums, and no album here points anywhere else.
        return {"classification": "matched", "selected": next(iter(siblings.values())), "candidates": ranked,
                "sibling_only": True}
    named = [candidate for candidate in ranked if candidate.get("name_agrees")]
    if len(named) == 1:
        return {"classification": "unconfirmed", "candidates": named}
    if named:
        return {"classification": "ambiguous", "candidates": named}
    return {"classification": "not_found", "candidates": []}


# A split name's undecided albums: first by a sample of their recordings,
# then, only without recordings evidence, by the folder they share with decided albums.
_GENERIC_TRACK = re.compile(
    r"^(?:intro|outro|interlude|untitled|bonus(?: track)?|hidden track|skit|reprise|"
    r"(?:track|part|chapter) \d+|\d+)$")
_RECORDING_SAMPLE = 3
_DISC_FOLDER = re.compile(r"^(?:cd|disc|disk|side)\s*\d+\b", re.IGNORECASE)


def recording_sample(tracks: list[dict[str, object]]) -> list[str]:
    """Up to three of an album's most distinctive track titles: generic titles and titles of
    fewer than four letters are skipped, longer titles first. Fewer than two means no sample."""
    usable: dict[str, str] = {}
    for track in tracks or []:
        title = str((track or {}).get("title") or "").strip()
        folded = fold(title)
        if not folded or folded in usable or _GENERIC_TRACK.match(folded) \
                or sum(ch.isalpha() for ch in folded) < 4:
            continue
        usable[folded] = title
    ranked = sorted(usable.values(), key=lambda title: (-len(fold(title)), fold(title)))[:_RECORDING_SAMPLE]
    return ranked if len(ranked) >= 2 else []


def decide_by_recordings(sample: list[str], results: dict[str, list[dict[str, object]]],
                         candidates: list[str]) -> dict[str, object]:
    """``results`` maps each sampled title to the recordings a search returned. Exactly one
    candidate with two or more sampled titles takes the album; when several do, the one with a
    release holding two or more of the sample takes it. ``outcome`` is "decided", "tie" (several
    qualify: stops here, no folder fallback), "mixed" (each of two candidates holds a sampled
    title the other lacks: stops here too), "weak" (some recordings evidence, under two) or
    "none" (nothing found)."""
    found: dict[str, set[str]] = {mbid: set() for mbid in candidates}
    releases: dict[str, dict[str, set[str]]] = {mbid: {} for mbid in candidates}
    for title in sample:
        forms = _track_title_forms(title)
        for recording in results.get(title) or []:
            if not forms & _track_title_forms(recording.get("title")):
                continue
            for mbid in recording.get("artist_mbids") or []:
                if mbid in found:
                    found[mbid].add(title)
                    for release in recording.get("release_mbids") or []:
                        releases[mbid].setdefault(release, set()).add(title)
    counts = {mbid: len(titles) for mbid, titles in found.items()}
    # Interim until albums are grouped by MBID: when each of two
    # candidates holds a sampled title the other lacks, the local album mixes two releases
    # (same tags in two folders), so no artist takes it, and neither does its folder.
    if any(found[first] - found[second] and found[second] - found[first]
           for index, first in enumerate(candidates) for second in candidates[index + 1:]):
        return {"outcome": "mixed", "found": counts}
    shared = {mbid: next((release for release, titles in sorted(held.items()) if len(titles) >= 2), None)
              for mbid, held in releases.items()}
    qualified = [mbid for mbid in candidates if counts[mbid] >= 2]
    if len(qualified) > 1:
        sharing = [mbid for mbid in qualified if shared[mbid]]
        qualified = sharing if len(sharing) == 1 else qualified
    if len(qualified) == 1:
        artist = qualified[0]
        return {"outcome": "decided", "artist_mbid": artist, "found": counts,
                "method": "release" if shared[artist] else "recordings", "release_mbid": shared[artist]}
    if qualified:
        return {"outcome": "tie", "found": counts}
    return {"outcome": "weak" if any(counts.values()) else "none", "found": counts}


def favoured_artist(found: dict[str, int]) -> str | None:
    """The one candidate more sampled recordings lead to than to any other: a suggestion for
    the library owner, never a decision. None on equal evidence."""
    most = max(found.values(), default=0)
    leaders = [mbid for mbid, count in found.items() if count == most]
    return leaders[0] if most and len(leaders) == 1 else None


def album_folders(folders: list[str]) -> tuple[str, str] | None:
    """An album's (album folder, artist folder) from its files' "<root id>:<path under root>"
    folders: the deepest folder holding all of them, one up from a disc folder ("CD1"), and that
    folder's parent. None when the files span roots or the album has no artist folder."""
    roots, paths = set(), []
    for folder in folders or []:
        root, _, path = str(folder).partition(":")
        roots.add(root)
        paths.append([part for part in path.split("/") if part])
    if len(roots) != 1 or not paths:
        return None
    common = paths[0]
    for parts in paths[1:]:
        length = 0
        while length < min(len(common), len(parts)) and common[length].casefold() == parts[length].casefold():
            length += 1
        common = common[:length]
    if common and _DISC_FOLDER.match(common[-1]):
        common = common[:-1]
    if len(common) < 2:  # an album directly under the root, or the root itself: no artist folder
        return None
    root = next(iter(roots))
    return f"{root}:{'/'.join(common)}", f"{root}:{'/'.join(common[:-1])}"


def decide_by_folder(artist_folder: str, decided: dict[str, set[str]]) -> str | None:
    """The one candidate whose decided albums share this artist folder; None when two or more
    do (one general folder) or none does. ``decided`` maps artist MBIDs to artist folders."""
    owners = [mbid for mbid, folders in decided.items() if artist_folder in folders]
    return owners[0] if len(owners) == 1 else None
