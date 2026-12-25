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


def _names_edition(phrase: str) -> bool:
    return bool(_IS_NAMED.search(phrase) or _IS_WORD.search(phrase) and _ONLY_WORDS.fullmatch(phrase))


def _keeps(phrase: str) -> bool:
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
        kept, found = [], []
        for phrase in filter(None, re.split(r"\s*[,;/]\s*", inner.strip())):
            ending = _ENDING.search(phrase)
            if not _keeps(phrase):
                (found if _names_edition(phrase) else kept).append(phrase)
            elif ending and _names_edition(ending["edition"]) and not _names_edition(phrase[:ending.start()]) \
                    and not _IS_WORD.search(phrase[:ending.start()]):
                kept.append(phrase[:ending.start()])
                found.append(ending["edition"])
            else:
                kept.append(phrase)
        if not found:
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


def with_edition(tag: object, edition: str) -> str:
    """The edition tag with ``edition`` added after what it holds, unless it says so already."""
    tag = str(tag or "").strip()
    if f" {_words(edition)} " in f" {_words(tag)} ":
        return tag
    return f"{tag}, {edition}" if tag else edition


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

