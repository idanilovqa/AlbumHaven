from __future__ import annotations

import re

from music_app.services.release_versions import _versions_named

_TERMINAL_DESCRIPTOR = re.compile(
    r"^(?P<title>.+?)\s*(?:\((?P<paren>[^()]+)\)|\[(?P<bracket>[^\[\]]+)\])\s*$"
)
_EDITION_QUALIFIER = re.compile(
    r"\b(?:anniversary|collector(?:'s)?|definitive|deluxe|expanded|limited|special|tour)\b",
    re.IGNORECASE,
)
_RUSSIAN_EDITION = re.compile(r"\b(?:пере)?издание\b", re.IGNORECASE)

# The words that name an edition, a pressing of the same recordings. Beside "edition" any words describe it ("Limited
# Tour Edition"); the others name one only alone or among their usual company ("2011 Remaster", never "For Our Anniversary").
_NAMED = r"(?:editions?|(?:пере)?издани\w*)"
_EDITION_WORD = r"(?:re-?master(?:s|ed)?|deluxe|limited|anniversary|expanded|re-?issued?|ремастер\w*|юбилейн\w*)"
_COMPANY = r"(?:\d{4}|\d+(?:st|nd|rd|th)|\d+-?bit|super|special|digital(?:ly)?|version|and|&)"
_IS_NAMED = re.compile(rf"\b{_NAMED}\b", re.IGNORECASE)
_IS_WORD = re.compile(rf"\b{_EDITION_WORD}\b", re.IGNORECASE)
_ONLY_WORDS = re.compile(rf"(?:(?:{_EDITION_WORD}|{_COMPANY})(?:[\s+]+|$))+", re.IGNORECASE)
# An edition's own words at the end of a phrase or title: "Live Deluxe Edition", "Harbour 2011 Remaster".
_ENDING = re.compile(rf"\s+(?P<edition>(?:(?:{_EDITION_WORD}|{_NAMED}|{_COMPANY})(?:\s+|$))+)$", re.IGNORECASE)
# What stands beside a title's name: brackets, or its last words after a dash or colon.
_BESIDE = re.compile(r"\s*(?:\((?P<round>[^()]*)\)|\[(?P<square>[^\[\]]*)\]|\{(?P<curly>[^{}]*)\}"
                     r"|(?:\s[-–—]|:)\s+(?P<rest>[^-–—:()\[\]{}]*)$)")
# What stays in the title beside a version's words (release_versions): a part, a disc, a guest, a soundtrack.
_STAYS = re.compile(r"\b(?:part|pt|vol|volume|dis[ck]|cd|feat|ft|featuring|soundtrack|ost|score|часть|том|диск|саундтрек)\b",
                    re.IGNORECASE)


# One thing said two ways: "2011 Remaster" and "Remastered 2011", "Deluxe" and "Deluxe Edition".
_SAME_WORDS = ((re.compile(r"^(?:re-?master|ремастер)\w*$"), "remaster"), (re.compile(r"^re-?issue"), "reissue"),
               (re.compile(r"^(?:editions?|version|digital(?:ly)?|and|the|(?:пере)?издани\w*)$"), ""))


def names_edition(title: object) -> bool:
    """Whether a title holds a word an edition is named by, wherever it stands ("Happy Anniversary" too): a reason to
    look, where ``split_edition`` decides."""
    return bool(_IS_NAMED.search(str(title or "")) or _IS_WORD.search(str(title or "")))


def says_edition(note: object) -> bool:
    """Whether a note holds the word "edition" itself, which any words may describe ("Cloth Bound Edition")."""
    return bool(_IS_NAMED.search(str(note or "")))


_NAMING_WORD = re.compile(rf"\b(?:{_EDITION_WORD}|{_NAMED}|{_COMPANY})\b", re.IGNORECASE)


def without_edition_words(note: object) -> str:
    """A note without the words an edition is named by and those of their company: what else it says."""
    return _NAMING_WORD.sub(" ", str(note or ""))


def _names_edition(phrase: str) -> bool:
    return bool(_IS_NAMED.search(phrase) or _IS_WORD.search(phrase) and _ONLY_WORDS.fullmatch(phrase))


# An edition named for its new mix: "20th Anniversary Edition Remix". The mix is part of the edition's own name there.
_MIXED_EDITION = re.compile(rf"(?P<edition>.*\b{_NAMED})\s+(?:\d{{4}}\s+)?(?:re-?)?mix(?:ed)?", re.IGNORECASE)


def _keeps(phrase: str) -> bool:
    mixed = _MIXED_EDITION.fullmatch(phrase)
    if mixed and _IS_WORD.search(mixed["edition"]):
        phrase = mixed["edition"]
    return bool(_versions_named(phrase) or _STAYS.search(phrase))


def split_edition(title: object, *, known: object = "") -> tuple[str, str]:
    """An album's title without the edition it names, and that edition: "Harbour (Live, 2011 Remaster)" is
    "Harbour (Live)" and "2011 Remaster". What names a recording, a part, a disc, a guest or a soundtrack stays, and so
    does a phrase that cannot be cut ("Deluxe Live Edition"). An edition written with neither brackets, dash nor colon
    ("Harbour Deluxe") leaves only a title ``known`` without it."""
    text = str(title or "").strip()
    editions: list[str] = []

    def beside(part: re.Match[str]) -> str:
        inner = part[part.lastgroup]
        if part.lastgroup == "rest" and inner.strip().casefold() == "anniversary":
            return part.group()  # "Harbour - Anniversary": a name.
        phrases = list(filter(None, re.split(r"\s*[,;/]\s*", inner.strip())))
        kept, found = [], []
        for phrase in phrases:
            ending = _ENDING.search(phrase)
            if not _keeps(phrase):
                found.append(phrase)  # An edition, or what stands beside one ("1995 Limited, Japan").
            elif ending and _names_edition(ending["edition"]) and not _names_edition(phrase[:ending.start()]) \
                    and not _IS_WORD.search(phrase[:ending.start()]):
                kept.append(phrase[:ending.start()])
                found.append(ending["edition"])
            else:
                kept.append(phrase)
        if not any(map(_names_edition, found)):
            return part.group()
        editions.extend(found)
        return part.group().replace(inner, ", ".join(kept)) if kept else ""

    plain = _BESIDE.sub(beside, text).strip()
    if not plain:
        return text, ""
    if not editions and (ending := _ENDING.search(plain)) and _names_edition(ending["edition"]) \
            and _words(plain[:ending.start()]) == _words(known):
        return plain[:ending.start()], ending["edition"]
    return plain, ", ".join(editions)


# The words of a release title's closing bracket that only say what it was sold with, or as which disc.
_SOLD_AS = re.compile(r"(?:bonus|tracks?|cds?|dis[ck]s?|dvds?|version|digipac?k|with|and|\d{1,4}"
                      r"|бонус\w*|трек(?:и|ами|ов)?|диски?|с|и)", re.IGNORECASE)
_SOLD_WITH = re.compile(r"\b(?:bonus|digipac?k|бонус\w*)\b", re.IGNORECASE)
_DISC_NUMBER = re.compile(r"(?:cd|dis[ck]|диск)\s*\d+", re.IGNORECASE)


def split_added_edition(release_title: object, *others: object) -> tuple[str, str]:
    """A release's title without a closing bracket of edition words that none of ``others`` (the tag and the release
    group's title) has, and that edition: "Harbour [Bonus Tracks]" is "Harbour" and "Bonus Tracks". A disc's number is
    no edition. Any other bracket stays: it may say which recording this is, or be another name."""
    text = str(release_title or "").strip()
    match = _TERMINAL_DESCRIPTOR.fullmatch(text)
    if match is None:
        return text, ""
    words = (match["paren"] or match["bracket"]).strip()
    if any(_words(words) in _words(other) for other in others) or _versions_named(words):
        return text, ""
    if _DISC_NUMBER.fullmatch(words):
        return match["title"].strip(), ""
    named = re.fullmatch(r"[\w ]*\b\w*edition", words, re.IGNORECASE) and not _keeps(words)
    if named or _SOLD_WITH.search(words) and all(map(_SOLD_AS.fullmatch, _words(words).split())):
        return match["title"].strip(), words
    return text, ""


def with_edition(tag: object, edition: str) -> str:
    """The edition tag with ``edition`` added after what it holds, without what it says already, in the same or other
    words: a tag "2011 Remaster" takes nothing from "Remastered" and "Deluxe" from "Remastered, Deluxe"."""
    tag = str(tag or "").strip()
    held = [_meaning(phrase) for phrase in tag.split(",")]
    new = [phrase for phrase in map(str.strip, edition.split(","))
           if phrase and not any(_meaning(phrase) <= said for said in held)]
    return ", ".join(filter(None, (tag, *new)))


def dropped_edition(current: object, proposed: object) -> str:
    """The edition the title ``current`` names and ``proposed`` does not; "" for none. A phrase naming a version with it
    ("Deluxe Live Edition") counts whole."""
    plain, edition = split_edition(current, known=proposed)
    edition = edition or ", ".join(part[part.lastgroup] for part in _BESIDE.finditer(plain)
                                   if names_edition(part[part.lastgroup]))
    return "" if _words(edition) in _words(proposed) else edition


def title_with_edition(title: object, tag: object) -> str:
    """The title naming the editions of its edition tag, as it did before they moved there: what a search for the
    album's release compares, so it finds the same one after the move. Other words of the tag are left out."""
    title = str(title or "").strip()
    named = ", ".join(phrase for phrase in map(str.strip, str(tag or "").split(",")) if _names_edition(phrase))
    return f"{title} ({named})" if title and named and not split_edition(title)[1] else title


# The versions named beside the album's own songs: "Deluxe with Live Bonus Disc", "Album + Instrumentals".
_VERSION_BESIDE = re.compile(r"\b(?:bonus|tracks?|with|incl\w*|plus|and|dis[ck]s?|cds?|dvds?|бонус\w*|трек\w*)\b|[+&/]", re.IGNORECASE)
_VERSIONS = {"instrumental", "live", "remix", "demo", "acoustic", "orchestral", "voices"}


def compared_title(title: object, tag: object) -> str:
    """The title a release is looked for by: ``title_with_edition``, and the version of the whole album that its edition
    tag alone names. "Harbour" tagged "Instrumental" is "Harbour (Instrumental)", never the album with its vocals."""
    title = str(title or "").strip()
    named = [phrase for phrase in map(str.strip, str(tag or "").split(","))
             if (versions := _versions_named(phrase) & _VERSIONS) and not versions <= _versions_named(title)
             and not _names_edition(phrase) and not _VERSION_BESIDE.search(phrase)]
    return title_with_edition(f"{title} ({', '.join(named)})" if title and named else title, tag)


def _meaning(phrase: str) -> set[str]:
    words = set(_words(phrase).split())
    said = {next((same for pattern, same in _SAME_WORDS if pattern.match(word)), word) for word in words} - {""}
    return said or words


def _words(text: object) -> str:
    return " ".join(re.findall(r"\w+", str(text or "").casefold()))


def parse_edition_title(value: object) -> dict[str, str] | None:
    title = str(value or "").strip()
    match = _TERMINAL_DESCRIPTOR.fullmatch(title)
    if match is None:
        return None
    canonical_title = match.group("title").strip()
    edition = (match.group("paren") or match.group("bracket")).strip()
    if not canonical_title or not edition:
        return None
    edition_folded = edition.casefold()
    if re.search(r"\bsoundtrack\b", edition_folded):
        return None
    is_named_edition = (
        "edition" in edition_folded and _EDITION_QUALIFIER.search(edition)
    ) or _RUSSIAN_EDITION.search(edition)
    is_expanded_remaster = (
        "expanded" in edition_folded and "remaster" in edition_folded
    )
    if not is_named_edition and not is_expanded_remaster:
        return None
    return {"title": canonical_title, "edition": edition}


def reviewable_edition_title(
    local_title: object,
    current_edition: object,
) -> dict[str, str] | None:
    candidate = parse_edition_title(local_title)
    if candidate is None:
        return None
    existing = str(current_edition or "").strip()
    if existing and existing.casefold() != candidate["edition"].casefold():
        return None
    return candidate


def match_official_edition_title(
    local_title: object,
    *,
    official_title: object,
    source_id: object,
) -> dict[str, str] | None:
    source = str(source_id or "").strip()
    candidate = parse_edition_title(local_title)
    if not source or candidate is None:
        return None
    if str(official_title or "").strip() != candidate["title"]:
        return None
    return {**candidate, "source_id": source}

