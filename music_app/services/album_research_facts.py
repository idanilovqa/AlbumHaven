"""What a checked web page says about an album, its tracks or an artist, as facts to keep (``library.web_facts``), and
which of them MusicBrainz or Discogs has.

A fact is one value on one page. MusicBrainz comes first: a fact it has is history here. What it lacks is shown from
here and raises the "remote info update needed" flags.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from typing import Any
from urllib.parse import urlencode

from music_app.services.music_site_pages import months_named
from music_app.services.musicbrainz_evidence import fold
from music_app.services.title_capitals import with_accents

HIGH, MEDIUM, LOW = "high", "medium", "low"
# Our own sentences: no database of releases or artists holds them, so none lacks them.
NOTE = "note"
# Fills a gap for the reader; a provider is never told it lacks one.
GENRE = "genre"
_ACCENTS_NAMED = 3
MUSICBRAINZ_LACKS, DISCOGS_LACKS = "musicbrainz_lacks_web_facts", "discogs_lacks_web_facts"
MISSING_FROM_MUSICBRAINZ, MISSING_FROM_DISCOGS = "missing_from_musicbrainz", "missing_from_discogs"
_RELEASE_PARTS = ("labels recordings artist-credits artist-rels recording-level-rels work-rels work-level-rels release-groups genres")


def album_facts(pages: Iterable[Mapping[str, object]], album: Mapping[str, object] | None = None) -> list[dict[str, object]]:
    """The facts of an album's checked pages (``album_research_check``). A page that proves the album speaks for these
    very files; one that only names it may mean another edition, so it gives no track's length. ``album``: title and tracks as
    the files have them, for a note of the accents a page that proves it leaves out."""
    facts: list[dict[str, object]] = []
    for page in pages:
        # Nobody here could check that one's text: a search result's, or a page only the provider opened.
        if not (page["proves_album"] or page["names_album"]) or page.get("from_search") or page.get("unread"):
            continue
        sure = HIGH if page["proves_album"] else MEDIUM

        def add(field: str, value: object, *, role: object = None, written: object = None, place: tuple[int, int] | None = None,
                confidence: str = sure, page: Mapping[str, object] = page) -> None:
            if value:
                facts.append(_fact("track" if place else "release", field, value, page, confidence, role=role, written=written, place=place))
        add("date", page["date"])
        add("label", page["label"])
        add("catalogue_number", page["catalogue_number"])
        if album and page["proves_album"]:
            add(NOTE, _accents_left_out(page, album))
        places = page["places"]
        for index, place in places.items():
            add("length", page["tracks"][index]["length"], place=place)
        for person in page["lineup"]:
            add("person", person["name"], role=person["role"], written=person["written"])
        for person in page["credits"]:
            # A credit for one track counts only once we know which file that track is.
            if person["track"] is None:
                add("person", person["name"], role=person["role"], written=person["written"])
            elif person["track"] in places:
                add("person", person["name"], role=person["role"], written=person["written"], place=places[person["track"]])
    return _distinct(facts)


def _accents_left_out(page: Mapping[str, object], album: Mapping[str, object]) -> str | None:
    files, listed = album.get("tracks") or [], page.get("tracks") or []
    names = [(album.get("title"), page["title"]), *((files[place].get("title"), listed[index].get("title"))
             for index, place in sorted((page.get("paired") or {}).items()) if index < len(listed) and place < len(files))]
    lacking = [f"\u201c{str(own)[:80]}\u201d" for own, given in names if with_accents(own, str(given or "")) != unicodedata.normalize("NFC", str(given or ""))]
    more = f" and {len(lacking) - _ACCENTS_NAMED} more" if len(lacking) > _ACCENTS_NAMED else ""
    return f"This page needs an update: it leaves out the accents of {', '.join(lacking[:_ACCENTS_NAMED])}{more}." if lacking else None


def artist_facts(page: Mapping[str, object]) -> list[dict[str, object]]:
    facts = [_fact("artist", field, page[field], page, MEDIUM) for field in ("country", "begin", "end") if page[field]]
    facts += [_fact("artist", "member", person["name"], page, MEDIUM, role=person["role"], written=person["written"]) for person in page["members"]]
    return _distinct(facts)


def told_fact(about: str, field: str, value: str, page: Mapping[str, object], confidence: str, *, basis: str | None = None,
              written: str | None = None) -> dict[str, object]:
    """A genre or a note of an album's answer, about the "album" or its "artist". ``page``: {url, site, title}."""
    return {**_fact("artist" if about == "artist" else "release", field, value, page, confidence, written=written), "basis": basis}


def _fact(subject: str, field: str, value: object, page: Mapping[str, object], confidence: str, *, role: object = None,
          written: object = None, place: tuple[int, int] | None = None) -> dict[str, object]:
    disc, track = place or (None, None)
    return {"subject": subject, "disc": disc, "track": track, "field": field, "value": str(value), "role": role, "written": written,
            "url": page["url"], "site": page["site"], "page_title": page["title"], "confidence": confidence}


def _distinct(facts: list[dict[str, object]]) -> list[dict[str, object]]:
    """One of each, as the store's unique index has it, with every word its page has for it."""
    found: dict[tuple[object, ...], dict[str, object]] = {}
    for fact in facts:
        same = found.setdefault((fact["disc"], fact["track"], fact["field"], fact["value"], fact["role"], fact["url"]), fact)
        if fact["written"] and fact["written"] != same["written"]:
            same["written"] = f"{same['written']}, {fact['written']}"[:256] if same["written"] else fact["written"]
    return list(found.values())


# --- What a provider has -------------------------------------------------------------------------------------------

def read_release(client: Any, mbid: object) -> dict[str, object] | None:
    """The release with its labels and every credit, from the MusicBrainz server: empty when it has no such release,
    None when it could not be asked."""
    return _entity(client, "release", mbid, _RELEASE_PARTS)


def read_artist(client: Any, mbid: object) -> dict[str, object] | None:
    return _entity(client, "artist", mbid, "artist-rels genres")


def _entity(client: Any, kind: str, mbid: object, parts: str) -> dict[str, object] | None:
    query = urlencode({"inc": parts, "fmt": "json"})
    payload, transport = client.get_json(f"{client.base_url}/{kind}/{mbid}?{query}", client.user_agent)
    return payload if isinstance(payload, dict) else {} if transport.get("http_status") == 404 else None


def _names(value: object) -> set[str]:
    """Every artist a part of a MusicBrainz answer names, by its own name and as credited."""
    names: set[str] = set()
    if isinstance(value, list):
        for item in value:
            names |= _names(item)
    elif isinstance(value, dict):
        artist = value.get("artist")
        if isinstance(artist, dict):
            names |= {fold(artist.get("name")), fold(value.get("name")), fold(value.get("target-credit"))}
        for item in value.values():
            names |= _names(item)
    return names - {""}


def release_has(facts: Sequence[Mapping[str, object]], release: Mapping[str, object], *, disc_position: object = None,
                pairing: Sequence[Mapping[str, object]] = ()) -> set[object]:
    """The ids of the ``facts`` a MusicBrainz release (``read_release``) has. A label or number of its own answers for
    any other: a page may mean another pressing. A person counts as had wherever the release credits them."""
    labels = [item for item in release.get("label-info") or [] if isinstance(item, dict)]
    date = str(release.get("date") or "")
    everyone = _names(release)
    tracks = {(medium.get("position"), track.get("position")): track for medium in release.get("media") or []
              for track in medium.get("tracks") or []}
    paired = {(item.get("disc_number"), item.get("track_number")): (item.get("release_disc"), item.get("release_position"))
              for item in pairing}

    def has(fact: Mapping[str, object]) -> bool:
        field, value = fact["field"], str(fact["value"])
        if field == "date":
            return len(date) >= len(value)
        if field == "label":
            return any((item.get("label") or {}).get("name") for item in labels)
        if field == "catalogue_number":
            return any(item.get("catalog-number") for item in labels)
        if field == "person":
            return fold(value) in everyone
        if field == GENRE:
            return bool(release.get("genres") or (release.get("release-group") or {}).get("genres"))
        if field == "length":
            place = (fact["disc_number"], fact["track_number"])
            track = tracks.get(paired.get(place) or (disc_position or place[0], place[1])) or {}
            return bool(track.get("length") or (track.get("recording") or {}).get("length"))
        return False
    return {fact["id"] for fact in facts if has(fact)}


def artist_has(facts: Sequence[Mapping[str, object]], artist: Mapping[str, object]) -> set[object]:
    span = artist.get("life-span") or {}
    related = _names(artist.get("relations"))

    def has(fact: Mapping[str, object]) -> bool:
        field, value = fact["field"], str(fact["value"])
        if field == "country":
            return bool(artist.get("country") or artist.get("area"))
        if field in ("begin", "end"):
            return len(str(span.get(field) or "")) >= len(value)
        if field == GENRE:
            return bool(artist.get("genres"))
        return field == "member" and fold(value) in related
    return {fact["id"] for fact in facts if has(fact)}


def discogs_has(facts: Sequence[Mapping[str, object]], release: Mapping[str, object]) -> set[object]:
    """The ids of the ``facts`` a stored Discogs release has: ``released``, ``labels``, ``tracks``, ``extraartists``."""
    labels, tracks = release["labels"] or [], release["tracks"] or []
    # Discogs writes "(2)" after a name several artists share.
    people = {fold(re.sub(r" \(\d+\)$", "", str(person.get(name) or "")))
              for credits in (release["extraartists"] or [], *(track.get("extraartists") or [] for track in tracks))
              for person in credits for name in ("name", "anv")}
    has = {"date": lambda value: len(str(release["released"] or "")) >= len(value),
           "label": lambda _value: any(item.get("name") for item in labels),
           "catalogue_number": lambda _value: any(item.get("catno") for item in labels),
           # Its own track order can differ from the files', so it has the lengths when it has them all.
           "length": lambda _value: bool(tracks) and all(track.get("length") for track in tracks),
           "person": lambda value: fold(value) in people}
    return {fact["id"] for fact in facts if fact["field"] in has and has[str(fact["field"])](str(fact["value"]))}


# --- A page's own words ---------------------------------------------------------------------------------------------

_COPIED_WORDS = 8
_CLOCK = re.compile(r"\d*(?::\d+)+")  # A track's length beside a year is no day or month.


def own_words(note: str, folded_page: str) -> bool:
    """Whether a note is a summary: no run of eight words is the page's, and every number in it is on the page.
    ``folded_page``: the page through ``fold``, with a space at each end."""
    words = fold(note).split()
    copied = any(f" {' '.join(words[start:start + _COPIED_WORDS])} " in folded_page
                 for start in range(len(words) - _COPIED_WORDS + 1))
    return bool(words) and not copied and "://" not in note and all(
        f" {word} " in folded_page for word in words if word.isdigit() and len(word) > 1)


# What a carrier is: a sentence that names one beside how it is made, sold or numbered tells of a product, not of the work.
_CARRIER = r"vinyls?|lps?|cds?|cassettes?|tapes?|downloads?|digital(?:ly)?|digipac?ks?|gatefolds?|box ?sets?|picture discs?|streaming|винил\w*|пластинк\w*|кассет\w*|компакт-диск\w*|диджипак\w*|цифров\w*"
_TRADE = (r"sold|sells?|sale|available|limited|editions?|versions?|variants?|press(?:ed|ings?)|copies|colou?r(?:ed|s)?|formats?|released on|issued on|comes?|came"
          r"|booklets?|inserts?|bonus(?:es)?|carrie[sd]|includ(?:es?|ed|ing)|fit(?:ting)?|spread"
          r"|продаётся|продается|продают\w*|доступ\w*|издан\w*|вышел|вышла|вышло|вариант\w*|версии|версия|тираж\w*|цвет\w*")
_CARRIER_TRADE = re.compile(rf"\b(?:{_CARRIER})\b[^.!?]*\b(?:{_TRADE})\b|\b(?:{_TRADE})\b[^.!?]*\b(?:{_CARRIER})\b", re.IGNORECASE)
# Selling, pressing and shipping, whatever is sold. "It sold 4000 copies" is none of it: that is how the album was received.
_SHOP = re.compile(r"""\b(?:
    pre-?orders?|bundles?|merch(?:andise)?|name[- ]your[- ]price|pay[- ]what[- ]you[- ]want|priced?|prices|shipping|ships|web ?shop|web ?store
    |for\ sale|on\ sale|(?:is|are|was|were|being)\ sold|sold\ (?:on|at|through|via|by|as|in)\b(?!\ (?:19|20)\d\d)|purchas\w+|buy|bought
    |can\ be\ (?:ordered|streamed|downloaded)|available\ (?:on|as|at|from|through|via|for|in|to)
    |limited\ (?:to|edition|run|pressing|release|number)|(?:hand-?)?numbered\ (?:copies|edition)|edition\ of\ \d|run\ of\ \d
    |(?:only|just)\ \d[\d,.\ ]*\ copies|\d[\d,.\ ]*\ copies\ (?:were|was|are|have\ been)\ (?:made|pressed|printed|produced|issued)
    |(?:(?:19|20)\d\d|deluxe|special|expanded|anniversary|remastered|japanese)\ (?:edition|re-?issue|re-?release|version)
    |re-?press\w*|test\ pressings?|re-?issued?\ (?:on|by|as|with)|catalog(?:ue)?\ (?:number|no\b)|cat\.\ ?no
    |предзаказ\w*|бандл\w*|мерч\w*|в\ продаже|продаётся|продается|купить|покупк\w+|цен[аеуы]\b|доставк\w+|магазин\w*
    |ограниченн\w+\ (?:тираж\w*|издани\w+)|лимитированн\w+|тираж\w*\ (?:в\ )?\d|нумерованн\w+|переиздан\w*\ (?:на|лейбл\w*)|каталожн\w+\ номер\w*
    )""", re.IGNORECASE | re.VERBOSE)


# What the album's own page already shows: which of the artist's albums it is, its date, type, label, lineup, and how many
# tracks or minutes it has. Such a sentence is a fact only as part of a story, which these words begin.
_ORDINAL = (r"debut|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|eleventh|twelfth|\d+(?:st|nd|rd|th)|sophomore|latest|newest|last|final"
            r"|дебютн\w+|перв\w+|втор\w+|трет\w+|четв[её]рт\w+|пят\w+|шест\w+|седьм\w+|восьм\w+|девят\w+|десят\w+|последн\w+|нов\w+|\d+-?(?:й|ый|ой|ий)")
_RELEASE_WORD = r"albums?|eps?|e\.p\.|records?|releases?|lps?|singles?|mini-albums?|full-lengths?|альбом\w*|мини-альбом\w*|сингл\w*|релиз\w*|пластинк\w*|диск\w*|запис[ьи]"
_COUNTED = r"\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|один|одну|одна|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять"
_OBVIOUS = re.compile(rf"""
    \b(?:{_ORDINAL})\b[^.!?]{{0,40}}?\b(?:{_RELEASE_WORD})\b
    |\b(?:released|issued|came\ out|out)\ (?:on|in|by|through|via)\b|\b(?:вышел|вышла|вышло|выпущен\w*|издан\w*)\b
    |\b(?:{_COUNTED})\b\ (?:\w+\ )?(?:tracks?|songs?|pieces|discs?|cds?|minutes|hours?|треков?|трека|песен|песни|композици\w+|дисков?|диска|минут\w*)\b
    |\b(?:is|was)\ an?\ (?:\w+\ ){{0,2}}(?:album|ep|compilation|single|soundtrack|live\ album|mini-album)\b|\bэто\ (?:\w+\ ){{0,2}}(?:альбом|сборник|сингл|саундтрек|мини-альбом)\b
    |\b(?:line-?up|band|group|trio|quartet|quintet)\ (?:is|was|consists\ of|comprises|includes|included)\b|\bсостав\w*\b[^.!?]{{0,20}}?\b(?:входят|входили|состоит)\b|\bв\ состав\w*\b
    |\b(?:follows|followed|precedes|preceded|follow-up|successor|predecessor)\b|\b(?:следует\ за|предшеств\w+|следующ\w+\ после)\b
    """, re.IGNORECASE | re.VERBOSE)
_STORY = re.compile(r"""\b(?:
    after|since|when|because|while|during|until|although|though|despite|so\ that|in\ order|instead|without|whose|which|where|who
    |inspir\w+|dedicat\w+|about|record(?:ed|ing)|writ(?:ten|ing)|wrote|compos\w+|produc(?:ed|ing)|idea|want\w+|drew|influenc\w+|sa(?:ys|id)|explain\w*|tells?|told
    |according|interview\w*|critic\w*|review\w*|prais\w+|award\w*|chart\w*|reached|sold|tour\w*|concept\w*|story|stories
    |после|когда|потому|так\ как|пока|во\ время|хотя|несмотря|чтобы|котор\w+|где|посвящ\w+|вдохнов\w+|записан\w*|записыва\w+|написан\w*|сочин\w+|иде[яюи]
    |рассказ\w+|по\ словам|хотел\w*|критик\w*|рецензи\w+|наград\w+|гастрол\w+|концепци\w+|истори\w+
    )\b""", re.IGNORECASE | re.VERBOSE)
_SENTENCES = re.compile(r"(?<=[.!?…])\s+")


def _read_off_the_page(sentence: str) -> bool:
    return bool(_OBVIOUS.search(sentence)) and not _STORY.search(sentence)


def about_the_work(note: object) -> bool:
    """Whether a note tells of the album or artist as music, and something its page does not: how or why it was written or
    recorded, what it is about, how it was received. Not where it tells of carriers, pressings, limited runs, prices or shops:
    those are a release's facts. And not where all it says can be read off the album's page: which of the artist's albums it
    is, its date, type, label, lineup, tracks and length."""
    text = unicodedata.normalize("NFKC", str(note or "")).strip()
    if not text or _SHOP.search(text) or _CARRIER_TRADE.search(text):
        return False
    return not all(_read_off_the_page(sentence) for sentence in _SENTENCES.split(text) if sentence.strip())


def written_date(value: object, page_text: str) -> str | None:
    """A date as far as the page writes it: its day and month count only beside its year."""
    found = re.fullmatch(r"([12]\d{3})(?:-(\d{2})(?:-(\d{2}))?)?", str(value or "").strip())
    if not found:
        return None
    year, month, day = found.groups()
    best = None
    for place in re.finditer(rf"(?<!\d){year}(?!\d)", page_text):
        # Each side by itself: beside a clock the year would go with it ("1993:45").
        beside = " ".join(_CLOCK.sub(" ", part) for part in (
            page_text[max(0, place.start() - 24):place.start()], page_text[place.end():place.end() + 12])).casefold()
        numbers = [int(number) for number in re.findall(r"\d+", beside)]
        named = months_named(beside)
        best = best or year
        if month and 1 <= int(month) <= 12 and (int(month) in named or int(month) in numbers):
            best = max(best, f"{year}-{month}", key=len)
            if int(month) not in named:
                numbers.remove(int(month))
            if day and 1 <= int(day) <= 31 and int(day) in numbers:
                return f"{year}-{month}-{day}"
    return best


__all__ = ["album_facts", "artist_facts", "artist_has", "discogs_has", "own_words", "read_artist", "read_release",
           "release_has", "told_fact", "written_date"]
