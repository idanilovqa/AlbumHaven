"""Whether an answer is true: our own comparison of what a provider says with the pages and the files.

An album the free steps leave open is the provider's to decide, and ``_decision`` only makes sure its answer is complete and
true to the page (``album_research_decision``); our own comparison is told beside it. Everywhere else, and in every free step,
a provider's word proves nothing. The track list is the one it copied from the page, and counts only when the page's text
writes every title and length of it, letter for letter and in that order (``album_page_text``). One copied from a search
result has no text to hold it against: it counts only when everything in it is the files'. An album is proven only by a
page, or a MusicBrainz release, whose track list and lengths are the files', if need be with a difference that is named
(``album_page_match``). An answer that is not proven becomes "not sure". A page the app opened without a provider is read by
its own reader (``music_page_tracks``).
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from typing import Any
from urllib.parse import urlsplit

from music_app.services.album_page_fit import page_fit, supported_replacements
from music_app.services.album_page_match import (
    EXACT, EXTRA, JOINED, LONGER, MISSING, SAME_TITLE_SHARE, TRACK_LIMIT, Match, is_various, lone_song_agrees, longer_edition, match_page, match_titles, match_whole, plain_title,
    preference, same_name)
from music_app.services.album_asked_names import asked_names, compared
from music_app.services.album_songs import cuts_of
from music_app.services.music_sites import album_address
from music_app.services.album_research_decision import BONUS, BY_APP, TRACK, UNSURE, cuts, file_pairs, places_of, slip, track_places
from music_app.services.album_title_prefix import without_prefix
from music_app.services.album_page_text import PageWords, fold_page
from music_app.services.album_research_facts import (
    GENRE, HIGH, LOW, MEDIUM, NOTE, about_the_work, album_facts, artist_facts, own_words, told_fact, written_date)
from music_app.services.album_research_links import artists_own, is_of, is_shop, site_of
from music_app.services.album_research_providers import ResearchReply
from music_app.services.album_research_roles import standard_roles
from music_app.services.album_research_questions import (
    ALBUM_MATCH, ALBUM_SEARCH, ARTIST_SCHEMA, COVER_SCHEMA, EXTRA_TRACKS, GIVEN_PAGE, JUDGED, NOWHERE, PAGE_GONE, PAGE_LIMIT, PAGE_NOT_OPEN, PAGE_REFUSED as REFUSED, PAGE_UNREAD, PASTED_SCHEMA, REPLACEMENT_LIMIT, SCHEMAS,
    SEARCH_RESULT, SHOWN_COVER, SOURCE_LIMIT, STATED, TAG_CLASS, GENRE_FILL)
from music_app.services.discogs_metadata import duration_ms
from music_app.services.music_page_tracks import page_tracks
from music_app.services.musicbrainz_evidence import fold, title_share
from music_app.services.musicbrainz_track_order import same_track_title, track_length_agrees

_LOGGER = logging.getLogger(__name__)
SAME, NOT_SAME, NOT_SURE, NOT_FOUND = "same", "not_same", "not_sure", "not_found"
# The ways a page may fit, by the question. A match in doubt is about the edition: only the exact one names another, and
# one with tracks missing from the files can confirm it. An album's extra tracks are explained only by a page that has them.
_ANY_FIT = (EXACT, MISSING, LONGER, EXTRA, JOINED)
_FITS = {ALBUM_SEARCH: _ANY_FIT, ALBUM_MATCH: (EXACT, MISSING), EXTRA_TRACKS: (EXACT, MISSING, LONGER)}
_PEOPLE_LIMIT, _NOTE_LIMIT, _GENRE_LIMIT, _DIFFERENCE_LIMIT, _SONG_LIMIT, _UNREAD_LIMIT = 120, 5, 3, 12, 60, 10
_MUSICBRAINZ_PAGE = re.compile(r"^https://musicbrainz\.org/(release|artist)/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?:[/?#].*)?$")

_OUR_OWN = ("musicbrainz.org", "discogs.com")
# Closed to programs, so nobody asks for its pages.
_CLOSED = ("metal-archives.com",)

ReadPage = Callable[[str], "str | None"]
CopyList = Callable[[str, str], "ResearchReply | None"]
CopiedPage = Callable[[str, str, "dict[str, object]"], "dict[str, object]"]
# A MusicBrainz release's address to {mbid, title, artist, year, tracks: [{disc, title, length in milliseconds}], fits},
# or None.
ReadRelease = Callable[[str], "dict[str, object] | None"]


@dataclass(frozen=True)
class Checked:
    verdict: str
    reason: str
    note: str | None = None
    sources: tuple[dict[str, object], ...] = ()
    pages: tuple[dict[str, object], ...] = ()
    replacements: tuple[dict[str, object], ...] = ()
    release: dict[str, object] | None = field(default=None)  # {mbid, title}: checked, and not the one asked about
    names_provider: bool = False  # It named a MusicBrainz page of the album or artist, checked or not.
    facts: tuple[dict[str, object], ...] = ()  # What the pages say, to keep (``album_research_facts``).
    sources_disagree: bool = False
    # Every page it named and what kept each from proving the album: {url, site, problem, names_tracks} and, where part of the
    # album is on it, ``fit`` (``album_page_fit``).
    tried: tuple[dict[str, object], ...] = ()
    # The provider's own judgement, proven or not: {release, confidence, differences}.
    judgement: dict[str, object] | None = None
    # What to tell the provider it got wrong: nothing of its answer is used before that is put right.
    slip: str | None = None
    lacks_lengths: bool = False  # Confirmed by a release that gives no track lengths: a page with them is still wanted.
    cover_hint: dict[str, object] | None = None  # That the shown cover is of something else (``cover_hint``).
    # The album's own pages on sites that let no program read them, as rows to keep: links that show and prove nothing.
    unread_links: tuple[dict[str, object], ...] = ()

    @property
    def named_only(self) -> list[dict[str, object]]:
        """The pages it named and that could not be compared, as rows to keep: what is known of each is its address and why."""
        known = {_same_address(page["url"]) for page in self.pages}
        named = [(page["url"], page["problem"]) for page in self.tried if page["problem"] != REFUSED] + [(page["url"], "Named as a source.") for page in self.sources]
        return [named_page(url, note) for url, note in {_same_address(url): (url, note) for url, note in reversed(named)
                                                        if _same_address(url) not in known and not is_of(site_of(url) or "", ("musicbrainz.org",))}.values()]

    @property
    def unsettled(self) -> bool:
        """Whether a stronger model should look too: not sure, not proven, or the pages contradict each other."""
        return self.verdict == NOT_SURE or self.sources_disagree


# No text column holds these.
UNSTORABLE = re.compile("[\x00-\x08\x0e-\x1f\x7f\ud800-\udfff]")


def cover_hint(reply: ResearchReply, revision: object) -> dict[str, object] | None:
    """What an answer noticed about the album's own cover, which the question showed it: ``{belongs_to, url, cover_revision}``
    where it says the picture belongs to something else. A hint for the cover check, which judges the picture; it decides
    nothing here. ``revision``: the shown file's."""
    seen = reply.answer.get(SHOWN_COVER) if isinstance(reply.answer, dict) else None
    if not fits_schema(seen, COVER_SCHEMA) or not seen["of_something_else"]:
        return None
    url = web_address(seen["url"])
    known = url and url.startswith("https://") and _same_address(url) in {_same_address(address) for address in reply.seen_urls}
    return {"belongs_to": _line(seen["belongs_to"], 300), "url": url if known else None, "cover_revision": _line(revision, 200)}


UNREAD_LINK = "unread_link"  # The row's origin (0521).


def unread_links(found: Sequence[Mapping[str, object]], album: Mapping[str, object], seen: Collection[str],
                 refused: Collection[str]) -> tuple[dict[str, object], ...]:
    """Of the pages an answer ``found`` ([{url, title}]) and could not read, those that are this album's own page on a site
    that refuses programs. The app decides: the address has that site's form for one album (``music_sites.album_address``),
    a search really listed it (``seen``), and its artist and album, in the address or in the result's title, are this
    album's by our own comparison of names, the corrected ones first."""
    links: dict[str, dict[str, object]] = {}
    for item in found[:PAGE_LIMIT]:
        url = web_address(item["url"])
        named = url and album_address(url)
        if not named or _same_address(url) not in seen or _same_address(url) in refused:
            continue
        told = f" {fold(item['title'])} "
        for artist, title in asked_names(album):
            if (same_name(artist, named[0]) or f" {fold(artist)} " in told) and (same_name(plain_title(title), named[1]) or f" {fold(title)} " in told):
                links.setdefault(_same_address(url), {**named_page(url, "Found by Claude; the site lets no program read it."),
                                                      "title": _line(f"{artist} – {title}", 512)})
                break
    return tuple(links.values())


def named_page(url: str, note: str) -> dict[str, object]:
    """An address as an album's page that shows nothing yet."""
    return {"url": url, "site": site_of(url), "title": None, "artist": None, "year": None, "label": None, "lineup": [], "tracks": [],
            "proves_album": False, "names_tracks": False, "match_kind": None, "difference": 0, "match_note": note[:200], "cuts": [],
            "file_count": None, "lacks_lengths": False, "from_search": False, "titles_cleaned": False}


def _line(value: object, limit: int) -> str | None:
    return " ".join(UNSTORABLE.sub("", str(value or "")).split())[:limit].strip() or None


def storable(value: object) -> object:
    """``value`` without the characters a row cannot hold."""
    if isinstance(value, str):
        return UNSTORABLE.sub("", value)
    if isinstance(value, dict):
        return {name: storable(part) for name, part in value.items()}
    return [storable(part) for part in value] if isinstance(value, list) else value


def fits_schema(value: object, schema: Mapping[str, object]) -> bool:
    """Whether an answer has exactly the shape asked for: a provider's own enforcement is not relied on."""
    kinds = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
    if value is None:
        return "null" in kinds
    if isinstance(value, bool):
        return "boolean" in kinds
    if isinstance(value, dict):
        properties = schema.get("properties") or {}
        return "object" in kinds and value.keys() == properties.keys() \
            and all(fits_schema(value[name], part) for name, part in properties.items())
    if isinstance(value, list):
        return "array" in kinds and all(fits_schema(item, schema["items"]) for item in value)
    if isinstance(value, str):
        return "string" in kinds and value in schema.get("enum", (value,))
    return "integer" in kinds and isinstance(value, int)


# Deezer's pages are the same in every language but for the names of roles.
_DEEZER_PAGE = re.compile(r"https://(?:www\.)?deezer\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?(album|artist|track|playlist)/(\d+)/?(?:\?.*)?$", re.I)
# Discogs writes a release's name into its address, or not, and once wrote it before the number:
# https://www.discogs.com/release/12-Artist-Title, https://www.discogs.com/Artist-Title/release/12.
_DISCOGS_RELEASE = re.compile(r"https://(?:www\.)?discogs\.com(?:/[a-z]{2})?(?:/[^/?#]+)?/release/(\d{1,12})(?![\w/])", re.I)


def web_address(value: object) -> str | None:
    """A usable HTTPS address without its fragment; an http one is read as HTTPS, and a Discogs release and a Deezer page have one."""
    text = str(value or "").strip()
    try:
        parts = urlsplit("https://" + text[7:] if text.casefold().startswith("http://") else text)
        if parts.scheme != "https" or not site_of(parts.geturl()) or parts.username or parts.port not in (None, 443):
            return None
    except ValueError:
        return None
    address = parts._replace(fragment="").geturl()
    if release := _DISCOGS_RELEASE.match(address):
        return f"https://www.discogs.com/release/{release[1]}"
    if page := _DEEZER_PAGE.match(address):
        return f"https://www.deezer.com/en/{page[1].lower()}/{page[2]}"
    return address if len(address) <= 2048 and not re.search(r"[\s\"'<>\\]", address) else None


def _same_address(url: str) -> str:
    try:
        parts = urlsplit(web_address(url) or url)
    except ValueError:
        return url
    return f"{(parts.hostname or '').removeprefix('www.')}{parts.path.rstrip('/')}?{parts.query}"


_TOGETHER = re.compile(r"\s*(?:[,;/&+]|\b(?:and|и|et|und|y)\b)\s*", re.I)


class _PageText:
    """One page's text, asked what it writes."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._folded = f" {fold_page(text)} "
        self.words = PageWords(text)

    def date(self, value: object) -> str | None:
        return written_date(value, self._text)

    def note(self, value: object) -> str | None:
        line = _line(value, 500)
        return line if line and own_words(line, self._folded) else None

    def written(self, value: object, limit: int) -> str | None:
        line = _line(value, limit)
        return line if line and self.words.writes(line) else None

    def people(self, raw: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
        """Those the page names, once for each role, by its standard name with the page's words; without one the page does not write."""
        return [{**person, "name": name, "role": role, "written": written} for person in raw[:_PEOPLE_LIMIT]
                if (name := self.written(person["name"], 128))
                for written in [self.written(person["written"], 120)]
                for role in (standard_roles(person["role"]) if written else ()) or [None]]

    def writes(self, value: object) -> bool:
        """Whether it names this, accents aside: for a name of the files, which may be spelt another way."""
        words = fold(value)
        return bool(words) and f" {words} " in self._folded

    def named(self, value: object, limit: int) -> str | None:
        line = _line(value, limit)
        return line if line and self.writes(line) else None


def _fit(album: Mapping[str, object], tracks: Sequence[Mapping[str, object]], title: object, artist: object,
         fits: Sequence[str]) -> Match | None:
    match = match_page(album, tracks, title, artist)
    # Copies beside the songs say nothing about a matched edition.
    return match if match and match.kind in fits and (EXTRA in fits or match.kind != EXACT or not match.difference) else None


def _file_places(match: Match | None, album: Mapping[str, object]) -> dict[int, tuple[int, int]]:
    """The file each listed track is, for the files that have a number. A file that holds several is none of them."""
    local = album.get("tracks") or []
    if album.get("songs_in_files"):
        return {}
    numbers = [file.get("file_track_number", file.get("track_number")) for file in local]
    return {index: (local[place].get("disc_number") or 1, numbers[place])
            for index, place in (match.places if match and match.kind != JOINED else {}).items() if numbers[place]}


def _match_fields(match: Match | None, album: Mapping[str, object], problem: str | None,
                  tracks: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """How the page fits, as it is stored: ``match_note`` says what differs, or why the page proves nothing."""
    lacks_lengths = match is not None and not any(track.get("length") for track in tracks)
    files = album.get("songs_in_files")
    if match and files:
        # The songs are not files: the page is kept as one that cuts the files, with no pair.
        said = f"{len(album['tracks'])} tracks in {files} {'file' if files == 1 else 'files'}."
        # A cut for each track of the page: only where each is one of the songs.
        match = replace(match, places={}, note=" ".join(filter(None, (match.note, said)))[:200],
                        cuts=tuple(cuts_of(album["tracks"])) if match.kind == EXACT and len(tracks) == len(album["tracks"]) else ())
    return {"proves_album": match is not None, "match_kind": match and match.kind, "difference": match.difference if match else 0,
            "match_note": match.note if match else problem, "cuts": list(match.cuts) if match else [],
            "file_count": album.get("file_count") or len(album.get("tracks") or []), "lacks_lengths": lacks_lengths, "from_search": False, "titles_cleaned": False,
            # The file each listed track is, by their places in both lists; none where a file holds several.
            "paired": dict(match.places) if match and match.kind != JOINED else {}}


def _same_title(album: Mapping[str, object], title: object) -> bool:
    return title_share(album.get("title"), title) >= SAME_TITLE_SHARE or same_name(album.get("title"), title)


def check_discogs_release(album: Mapping[str, object], release: Mapping[str, object], *,
                          fits: Sequence[str] = _ANY_FIT) -> dict[str, object]:
    """A Discogs release (``release_id``, ``title``, ``artists``, ``released``, ``tracks`` and, where known, ``labels``)
    as a page of the web: compared by the same rules, from what Discogs' own API says."""
    album = compared(album, discogs_release_id=release["release_id"])
    tracks = [{"disc": track.get("disc") or 1, "title": str(track.get("title") or "")[:512], "length": track.get("length")}
              for track in release["tracks"] or []]
    artists = [str(artist.get("name") or "") for artist in release["artists"] or []]
    own = album.get("artist")
    # As the release itself writes the name ("anv"), or as Discogs does.
    credited = [str(artist.get("anv") or "") for artist in release["artists"] or []]
    artist = next((name for name in (*artists, *credited) if same_name(own, name)), " & ".join(artists))
    headed = [{**track, "section": listed.get("section")} for track, listed in zip(tracks, release["tracks"] or [])]
    match = _fit(album, headed, release["title"], artist, fits) or match_titles(album, tracks, release["title"], artist)
    problem = None if match else _problem(album.get("tracks") or [], tracks)
    names_album = same_name(own, artist) and _same_title(album, release["title"])
    date, label = str(release.get("released") or ""), next(iter(release.get("labels") or []), {})
    year = date[:4]
    return {"url": f"https://www.discogs.com/release/{release['release_id']}", "site": "discogs.com",
            "title": _line(release["title"], 512), "artist": _line(artist, 512),
            "year": int(year) if year.isdigit() and int(year) >= 1000 else None, "date": date or None,
            "label": _line(label.get("name"), 256), "catalogue_number": _line(label.get("catno"), 128), "lineup": [],
            "credits": [], "tracks": tracks[:TRACK_LIMIT], "problem": problem, "names_album": names_album,
            "names_tracks": match is None and names_album and _same_titles_only(album, tracks),
            "places": _file_places(match, album), **_match_fields(match, album, problem, tracks)}


def check_catalogue_album(album: Mapping[str, object], url: str, name: str, *, title: object, artist: object,
                          tracks: Sequence[Mapping[str, object]]) -> dict[str, object] | None:
    """An album as a catalogue's own API lists it (``tracks``: [{disc, title, length in milliseconds}]), held to the rules
    of any page: the page that proves the album, or None. Only this artist's album of this title that lists every file's
    track and no other counts. Nothing the catalogue says is kept: the page carries its address and our verdict alone."""
    album = compared(album, url=url)
    if not same_name(album.get("artist"), artist) or not _same_title(album, title) or _fit(album, tracks, title, artist, (EXACT,)) is None:
        return None
    count = len(album["tracks"])
    return {**named_page(url, f"{name} lists this album: {count} {'track' if count == 1 else 'tracks'} with the same titles and lengths."),
            "date": None, "catalogue_number": None, "credits": [], "names_album": True, "problem": None, "places": {},
            "proves_album": True, "match_kind": EXACT, "file_count": album.get("file_count") or count}


def check_given_page(url: str, text: str, album: Mapping[str, object]) -> dict[str, object]:
    """A page a person named: its track list is read by our own reader alone, on any site."""
    return _own_reading(url, text, album, _ANY_FIT)


NO_LIST = "This page has no track list."


def check_answered_page(reply: ResearchReply, url: str, album: Mapping[str, object],
                        read: Callable[[str], str | None], fits: Sequence[str] = _ANY_FIT) -> tuple[dict[str, object] | None, str | None]:
    """One page as Claude's answer (``GIVEN_PAGE``) copied it, or None and, where it can be told, why not:
    ``PAGE_NOT_OPEN`` when it did not open for Claude. ``read``: our own reader, for a page whose text did not come with the answer."""
    given = reply.answer
    if not fits_schema(given, SCHEMAS[GIVEN_PAGE]):
        return None, None
    if given["read_from"] == NOWHERE or not given["tracks"]:
        return None, PAGE_NOT_OPEN if not reply.pages else NO_LIST
    item = {**given, "url": url, **dict.fromkeys(("date", "label", "catalogue_number")), "lineup": [], "credits": []}
    listed = _listed_tracks(item["tracks"][:TRACK_LIMIT])
    if given["read_from"] == SEARCH_RESULT:
        if _same_address(url) not in {_same_address(address) for address in reply.seen_urls}:
            return None, None
        page = _page_from_search(item, album, url)
    else:
        text = _true_text(next((text for address, text in reply.pages.items() if _same_address(address) == _same_address(url)), None),
                          item["tracks"], lambda: read(url))
        if not text or len(item["tracks"]) > TRACK_LIMIT or _PageText(text).words.refuses(item["tracks"]):
            return None, "Claude's copy of the track list does not agree with the page, so it was not used."
        page = _checked_page(item, text, album, url, fits=fits)
    # A list that proves nothing is still its list.
    return {**page, "tracks": page["tracks"] or listed}, None


def _own_reading(url: str, text: str, album: Mapping[str, object], fits: Sequence[str]) -> dict[str, object]:
    album = compared(album, url=url)
    raw = {"title": plain_title(album.get("title")), "artist": album.get("artist"), "tracks": [], "lineup": [], "credits": [],
           **dict.fromkeys(("date", "label", "catalogue_number"))}
    page = _checked_page(raw, text, album, url, read_list=True, fits=fits)
    if not page["tracks"] and not page["proves_album"] and page["problem"] != ONE_FILE:
        page["problem"] = "The app found no track list with lengths on this page."
    return page


def _opened_ourselves(unread: Mapping[str, str], album: Mapping[str, object], read_page: ReadPage, known: set[str],
                      fits: Sequence[str], copied: CopiedPage) -> tuple[list[dict[str, object]], dict[str, str]]:
    """The pages the provider could not open, each tried once by our own reader: those that list something of the album, and
    why each of the others does not help. ``known``: the addresses to leave alone."""
    pages, problems = [], {}
    for given in list(unread)[:_UNREAD_LIMIT]:
        url = web_address(given)
        if url is None or _same_address(url) in known or is_of(site_of(url) or "", (*_OUR_OWN, *_CLOSED)):
            continue
        known.add(_same_address(url))
        if not (text := read_page(url)):
            continue
        page = copied(url, text, _own_reading(url, text, album, fits))
        if page["proves_album"] or page_fit(album, page["tracks"], page["title"], page["artist"]):
            pages.append(page)
        else:
            problems[given] = page["problem"]
    return pages, problems


def _copying(raw: Mapping[str, object], album: Mapping[str, object], fits: Sequence[str], copy_list: CopyList) -> CopiedPage:
    """For a page our own reader opened and found no list on: the same page with the list Claude copies from its text. Only
    one that can hold the album: the answer names it, or it is the artist's own and writes the album's title or a song's."""
    named = {_same_address(url) for item in [*raw["pages"], *raw["sources"], raw.get("album") or {"url": None}] if (url := web_address(item["url"]))}

    def copied(url: str, text: str, page: dict[str, object]) -> dict[str, object]:
        if page["tracks"] or page["proves_album"]:
            return page
        if _same_address(url) not in named:
            words = _PageText(text)
            if not artists_own(site_of(url), album.get("own_sites") or ()) \
                    or not any(words.writes(title) for title in (album.get("title"), *(track.get("title") for track in album["tracks"]))):
                return page
        reply = copy_list(url, text)
        if reply is None:
            return page
        found, problem = check_answered_page(reply, url, album, lambda _url: None, fits)
        return found or {**page, "problem": problem or page["problem"]}
    return copied


def check_pasted_page(url: str, text: str, album: Mapping[str, object], read: Mapping[str, object]) -> dict[str, object]:
    """Text the library owner pasted of the page at ``url``, as our own reader took it apart: ``read`` has ``title`` and
    ``artist`` where the page's layout gives them, ``tracks`` ([{disc, title, length in milliseconds or None}]), ``lineup``,
    ``label``, ``catalogue_number`` and ``date``. Held against ``text`` and compared as a page our reader downloaded."""
    album = compared(album, url=url)
    raw = {"title": read.get("title") or plain_title(album.get("title")), "artist": read.get("artist") or album.get("artist"),
           "tracks": [], "credits": [], **{name: read.get(name) for name in ("date", "label", "catalogue_number")}, "lineup": read.get("lineup") or []}
    listed = [dict(track) for track in read.get("tracks") or []][:TRACK_LIMIT]
    page = _checked_page(raw, text, album, url, read_list=True, listed=listed)
    words = PageWords(text)
    # A list without lengths proves nothing and is still the page's list, to pair the files with.
    return {**page, "tracks": page["tracks"] or listed,
            "genres": [name for value in (read.get("genres") or [])[:8] if (name := _line(value, 64)) and words.writes(name)]}


def check_pasted_answer(reply: ResearchReply, url: str, text: str, album: Mapping[str, object], own: Mapping[str, object]) -> dict[str, object] | None:
    """Claude's reading of pasted ``text`` (``PASTED_SCHEMA``) as ``check_pasted_page`` leaves it; None when it has not the
    shape asked for. A list with a title the text does not write is no list. What our own reader took (``own``, as
    ``check_pasted_page`` has it) stands before what Claude says of the same."""
    given = reply.answer
    if not fits_schema(given, PASTED_SCHEMA):
        return None
    tracks = given["tracks"][:TRACK_LIMIT]
    listed = [] if PageWords(text).refuses(tracks) else _listed_tracks(tracks)
    known = {fold(person["name"]) for person in own["lineup"]}
    return check_pasted_page(url, text, album, {
        **given, **{name: value for name, value in own.items() if value}, "tracks": listed,
        "lineup": [*own["lineup"], *(person for person in given["lineup"] if fold(person["name"]) not in known)]})


def _checked_page(raw: Mapping[str, object], text: str, album: Mapping[str, object], url: str, *, read_list: bool = False,
                  listed: Sequence[Mapping[str, object]] | None = None, fits: Sequence[str] = _ANY_FIT) -> dict[str, object]:
    page, album = _PageText(text), compared(album, url=url)
    # The names of a page without an answer are the files' own.
    title, artist = ((page.named if read_list else page.written)(raw[name], 512) for name in ("title", "artist"))
    date, site = page.date(raw["date"]), site_of(url)
    if read_list:
        refusal, listed = None, page_tracks(text) or [] if listed is None else listed
        tracks = listed
    else:
        listed, refusal = raw["tracks"], page.words.refuses(raw["tracks"])
        # A list with a track the page does not write is not the page's.
        tracks = [] if refusal or len(listed) > TRACK_LIMIT else _listed_tracks(listed)
    found = _fit(album, tracks, title, artist, fits) if tracks else None
    cleaned = None if found else without_prefix(tracks, album.get("artist"), artist, album.get("title"), title)
    if cleaned and (found := _fit(album, cleaned, title, artist, fits)):
        tracks = cleaned
        found = replace(found, note=" ".join(filter(None, (found.note, "The page writes a name or number before every title.")))[:200])
    else:
        cleaned = None
    if not found and not any(track["length"] for track in tracks):
        tracks = []
    # "Not on the page" must be true: a file the page does name was left out of the list, so the list proves nothing.
    if found and found.kind in (EXACT, EXTRA) and found.difference and any(page.writes(file.get("title")) for place, file in enumerate(album["tracks"])
                                             if place not in found.places.values()):
        found = None
    local = album["tracks"]
    names_album = (page.writes(album.get("artist")) or same_name(album.get("artist"), artist)) and _same_title(album, title)
    names_tracks = found is None and names_album and _names_tracks(album, raw["tracks"], page)
    problem = None if found else refusal or _problem(local, listed)
    return {"url": url, "site": site, "title": title, "artist": artist,
            "date": date, "year": int(date[:4]) if date else None, "label": page.written(raw["label"], 256),
            "catalogue_number": page.written(raw["catalogue_number"], 128), "tracks": tracks,
            "lineup": page.people(raw["lineup"]),
            "credits": [{**person, "track": person["track"] - 1 if person["track"] and len(tracks) == len(raw["tracks"]) else None}
                        for person in page.people(raw["credits"])],
            "names_album": names_album, "names_tracks": names_tracks, "problem": problem,
            **_match_fields(found, album, problem, tracks), "titles_cleaned": cleaned is not None,
            "artists_own": artists_own(site, album.get("own_sites") or ()),
            "places": _file_places(found, album)}


def _listed_tracks(raw: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """An answer's track list as it is compared. Beside tracks with a length, a line without one is a part of a track or a
    heading."""
    tracks = [{"disc": track["disc"] if track["disc"] and 0 < track["disc"] < 100 else 1, "title": _line(track["title"], 512) or "",
               "length": duration_ms(track["length"])} for track in raw]
    return [track for track in tracks if track["length"]] or tracks


def _page_from_search(raw: Mapping[str, object], album: Mapping[str, object], url: str) -> dict[str, object]:
    """A page nobody could open, with the track list a search result shows of it."""
    album = compared(album, url=url)
    tracks = _listed_tracks(raw["tracks"][:TRACK_LIMIT])
    title, artist, site, year = _line(raw["title"], 512), _line(raw["artist"], 512), site_of(url), re.match(r"\d{4}", str(raw["date"] or ""))
    # Nobody can look whether a line without a length is a heading or a song whose length the result left out.
    gaps = any(track["length"] for track in tracks) and not all(duration_ms(track["length"]) for track in raw["tracks"])
    found = match_whole(album, tracks, title, artist) if len(raw["tracks"]) <= TRACK_LIMIT and not gaps else None
    where = f"The track list is from a search result of {site}, not from the page itself."
    if found:
        found = replace(found, note=where[:200])
    problem = None if found else f"{where} {'It gives only some of the lengths.' if gaps else _problem(album['tracks'], raw['tracks'])}"
    names_album = same_name(album.get("artist"), artist) and _same_title(album, title)
    return {**named_page(url, ""), "title": title, "artist": artist, "date": None, "year": int(year[0]) if year and int(year[0]) >= 1000 else None,
            "catalogue_number": None, "tracks": tracks if found else [], "credits": [], "names_album": names_album,
            "problem": problem, **_match_fields(found, album, problem and problem[:200], tracks), "places": _file_places(found, album),
            "from_search": True, "artists_own": artists_own(site, album.get("own_sites") or ())}


def _names_tracks(album: Mapping[str, object], listed: Sequence[Mapping[str, object]], page: _PageText) -> bool:
    """Whether the page writes every track title of the album, in its order, and no length of any."""
    return all(page.writes(track["title"]) for track in listed) \
        and _same_titles_only(album, [{**track, "length": duration_ms(track["length"])} for track in listed])


def _same_titles_only(album: Mapping[str, object], listed: Sequence[Mapping[str, object]]) -> bool:
    """The album's tracks by number, order and title, and no length of any: worth showing, and no proof."""
    local = album.get("tracks") or []
    return bool(local) and len(local) == len(listed) and all(
        not track["length"] and same_track_title(own.get("title"), track["title"]) for own, track in zip(local, listed))


# One file about as long as a whole list, and not near enough to it to say where each song starts (``match_page`` cuts
# one that is): its songs are compared once the matcher's own reader of them tells them apart.
ONE_FILE = "This album is stored as one file about as long as this whole list; its songs cannot be compared one by one yet."
_ONE_FILE_WITHIN = 0.25


def _problem(local: Sequence[object], listed: Sequence[Mapping[str, object]]) -> str:
    """Why a page's track list does not prove the album."""
    if not listed:
        return "It lists no tracks."
    lengths = [duration_ms(track["length"]) if isinstance(track["length"], str) else track["length"] for track in listed]
    if not any(lengths):
        return "It gives no track lengths."
    if len(local) == 1 and len(listed) > 1 and all(lengths) and isinstance(local[0], Mapping) \
            and abs(float(local[0].get("duration_seconds") or 0) * 1000 / sum(lengths) - 1) <= _ONE_FILE_WITHIN:
        return ONE_FILE
    if len(listed) != len(local):
        return f"It lists {len(listed)} tracks; there are {len(local)} files."
    return "Its titles or lengths differ from the files'."


def _an_extra(work: Callable[[], Any]) -> Any:
    """What ``work`` gives, None when it fails: an extra must not cost the answer, which is paid for."""
    try:
        return work()
    except Exception as error:
        # The type only: no page's text.
        _LOGGER.warning("Album research: an extra of an answer could not be made (%s).", type(error).__name__)
        return None


def _fits_of(raw: Mapping[str, object], album: Mapping[str, object], pages: Sequence[Mapping[str, object]],
             read: Callable[[object], tuple[str, str | None] | None], seen: set[str]) -> dict[str, tuple[str, dict[str, object]]]:
    """What fits of each page that proves nothing, with its address: of the lists the answer copied, unless the page's own text
    has none such, and of the single songs whose lengths it saw at an address it came across (``seen``), which nobody opens for this."""
    found: dict[str, tuple[str, dict[str, object]]] = {}

    def add(url: str, tracks: Sequence[Mapping[str, object]], title: str | None, artist: str | None, **how: bool) -> None:
        if fit := page_fit(compared(album, url=url), tracks, title, artist, **how):
            found.setdefault(_same_address(url), (url, fit))

    # The others were not in the answer: our own reader opened them.
    named = {_same_address(str(item["url"])) for item in raw["pages"][:PAGE_LIMIT]}
    for page in pages:
        if page["site"] == "discogs.com" or _same_address(page["url"]) not in named:
            add(page["url"], page["tracks"], page["title"], page["artist"])
    for item in raw["pages"][:PAGE_LIMIT]:
        url, text = read(item["url"]) or (None, None)
        if not url or not 0 < len(item["tracks"]) <= TRACK_LIMIT:
            continue
        title, artist = _line(item["title"], 512), _line(item["artist"], 512)
        if text:
            page_text = _PageText(text)
            if page_text.words.refuses(item["tracks"]):
                continue
            title, artist = page_text.written(title, 512), page_text.written(artist, 512)
        add(url, _listed_tracks(item["tracks"]), title, artist, from_search=item["read_from"] == SEARCH_RESULT)
    songs: dict[str, list[dict[str, object]]] = {}
    for song in (raw.get("song_lengths") or [])[:_SONG_LIMIT]:
        url = web_address(song["url"])
        if url and _same_address(url) in seen and not is_of(site_of(url) or "", _OUR_OWN):
            songs.setdefault(url, []).append({"title": _line(song["title"], 512) or "", "length": duration_ms(song["length"])})
    for url, listed in songs.items():
        add(url, listed, None, None, whole=False)
    for page in pages:
        if page["proves_album"]:
            found.pop(_same_address(page["url"]), None)
    return found


def _tried(raw: Mapping[str, object], pages: Sequence[Mapping[str, object]], unfit_release: str | None,
           refused: set[str], unread: Mapping[str, str], fits: Mapping[str, tuple[str, dict[str, object]]]) -> tuple[dict[str, object], ...]:
    # A page of our own two catalogues is not to be opened at all.
    unread = {url: problem for url, problem in unread.items() if not is_of(site_of(url) or "", _OUR_OWN)}
    why = {_same_address(url): problem for url, problem in unread.items()}
    found = {_same_address(page["url"]): {"url": page["url"], "site": page["site"], "problem": page["problem"],
                                          "names_tracks": page["names_tracks"]} for page in pages}
    named = [(url, why.get(_same_address(url), PAGE_UNREAD))
             for url in map(web_address, [*(item["url"] for item in raw["pages"][:PAGE_LIMIT]), raw["discogs_release"]])
             if url and not _MUSICBRAINZ_PAGE.match(url)]
    if unfit_release:
        named.append((unfit_release, "Its track list does not fit the files."))
    for address, problem in [*named, *unread.items()]:
        if url := web_address(address):
            problem = REFUSED if _same_address(url) in refused else problem
            found.setdefault(_same_address(url), {"url": url, "site": site_of(url), "problem": problem, "names_tracks": False})
    for address, (url, fit) in fits.items():
        if address not in refused:
            page = found.setdefault(address, {"url": url, "site": site_of(url), "problem": "It has single songs, not the album.", "names_tracks": False})
            page["fit"] = fit
    return tuple(found.values())


def with_pages(checked: Checked, pages: Sequence[Mapping[str, object]], album: Mapping[str, object]) -> Checked:
    """The same answer with what the app itself found before it asked: pages that name the album and prove nothing, each
    {url, site, problem, names_tracks, title, artist, tracks}. They are kept already."""
    known = {_same_address(page["url"]) for page in checked.pages}
    # A page the answer names too is told as its own check left it.
    fits = {_same_address(page["url"]): page["fit"] for page in checked.tried if "fit" in page}
    added = []
    for page in pages:
        if _same_address(page["url"]) not in known:
            # The titles of a page that names every track without a length are the files' own, and not kept.
            judged = compared(album, url=page["url"])
            tracks = page["tracks"] or ([{"title": file["title"], "length": None} for file in judged["tracks"]] if page["names_tracks"] else [])
            fit = _an_extra(lambda: page_fit(judged, tracks, page["title"], page["artist"])) or fits.get(_same_address(page["url"]))
            added.append({**{name: page[name] for name in ("url", "site", "problem", "names_tracks")}, **({"fit": fit} if fit else {})})
    told = {_same_address(page["url"]) for page in added}
    return replace(checked, tried=(*added, *(page for page in checked.tried if _same_address(page["url"]) not in told)))


def _true_text(text: str | None, listed: Sequence[Mapping[str, object]], ours: Callable[[], str | None]) -> str | None:
    """A page's text as the provider read it, else as our own reader does (``ours``), which is free. Ours also where the
    provider's does not write the list its answer copied and ours does: its copy of a page may leave out or move parts."""
    if not text:
        return ours()
    if listed and PageWords(text).refuses(listed) and (own := ours()) and PageWords(own).refuses(listed) is None:
        return own
    return text


def _readable(reply: ResearchReply, read_page: ReadPage, pages: Sequence[Mapping[str, object]] = ()) -> Callable[[object], tuple[str, str | None] | None]:
    """A page's address and text, None where nobody could read it: as the provider read it, else as our own reader does,
    and only an address the provider really came across. MusicBrainz and Discogs are read through their APIs alone.
    ``pages``: the answer's, whose lists say which reading is the true one."""
    lists = {_same_address(address): item["tracks"] for item in pages if item["tracks"] and (address := web_address(item["url"]))}
    opened = {_same_address(url): text for url, text in reply.pages.items()}
    seen = {_same_address(url) for url in reply.seen_urls}

    def read(value: object) -> tuple[str, str] | None:
        url = web_address(value)
        if url is None or _same_address(url) not in seen or is_of(site_of(url) or "", _OUR_OWN):
            return None
        closed = is_of(site_of(url) or "", _CLOSED)
        return url, _true_text(opened.get(_same_address(url)), lists.get(_same_address(url)) or (), lambda: None if closed else read_page(url)) or None
    return read


def _sources(raw: Sequence[Mapping[str, object]], reply: ResearchReply, first: Sequence[dict[str, object]]) -> tuple[dict[str, object], ...]:
    """The pages to show, the proving ones first; an address the provider never came across is left out."""
    seen = {_same_address(url) for url in reply.seen_urls}
    found = {_same_address(item["url"]): item for item in first}
    for item in raw:
        url = web_address(item["url"])
        if url and _same_address(url) in seen:
            found.setdefault(_same_address(url), {"url": url, "site": site_of(url), "title": _line(item["title"], 200) or site_of(url)})
    return tuple(found.values())[:SOURCE_LIMIT]


def _decision(raw: Mapping[str, object], reply: ResearchReply, album: Mapping[str, object], pages: list[dict[str, object]],
              read: Callable[[object], tuple[str, str | None] | None], refused: set[str]) -> str | None:
    """Takes the provider's own decision that a page is the album: that page then proves it, first of ``pages``. Returns the
    slip that keeps it from being used, else None; also None for a release MusicBrainz or Discogs has, which the app reads."""
    given = raw["album"]
    url = web_address(given["url"])
    if raw["verdict"] != SAME or url and is_of(site_of(url) or "", _OUR_OWN) \
            or not given["url"] and (raw["musicbrainz_release"] or raw["discogs_release"]):
        return None
    seen = {_same_address(address) for address in reply.seen_urls}
    if url is None or _same_address(url) not in seen:
        return "\"album\" must give the page you decided on, one you opened or a search returned."
    if _same_address(url) in refused:
        return REFUSED
    item = next((item for item in raw["pages"] if (address := web_address(item["url"])) and _same_address(address) == _same_address(url)), None)
    if item and item["tracks"] and is_shop(site_of(url) or "") and (better := _same_list(item, raw["pages"], seen - refused, read)):
        item, url = better, web_address(better["url"])
        given = {**given, "title": item["title"], "artist": item["artist"], "year": 0}
        raw = {**raw, "files": [{**file, "title": ""} for file in raw["files"]]}  # Copied from the shop's list; the places are the same.
    if item is None or not item["tracks"]:
        return "The page in \"album\" must be in \"pages\" with its whole track list."
    if len(item["tracks"]) > TRACK_LIMIT or not all(0 < len(" ".join(track["title"].split())) <= 512 for track in item["tracks"]):
        return "Its track list has an empty or overlong title, or too many tracks."
    text = (read(url) or (url, None))[1]
    files, names = raw["files"], {name: _line(given[name], 512) for name in ("title", "artist")}
    if text:
        page_text = _PageText(text)
        if problem := page_text.words.refuses(item["tracks"]):
            return problem
        # A name the page does not write is not proposed as its name.
        names = {name: page_text.written(value, 512) for name, value in names.items()}
        files = [{**file, "artist": page_text.written(file["artist"], 512) or ""} for file in files]
    tracks = [{**track, "disc": track["disc"] if track["disc"] and 0 < track["disc"] < 100 else 1, "title": _line(track["title"], 512),
               "length": duration_ms(track["length"])} for track in item["tracks"]]
    places = places_of(tracks)
    count = len(album["tracks"])
    if problem := slip(raw["files"], raw["missing"], count, places, lambda address: _same_address(web_address(address) or "") in seen):
        return problem
    # One song has nothing else that would show it is another recording.
    if count == 1 and raw["files"][0]["kind"] == TRACK and not lone_song_agrees(
            album["tracks"][0], places[raw["files"][0]["disc"] or 1, raw["files"][0]["number"]]):
        return "F1 is the only file, and its length or title is too far from that track's: it is another recording."
    own = next((page for page in pages if _same_address(page["url"]) == _same_address(url)), None)
    agrees = own is not None and own["proves_album"]
    doubtful = raw["confidence"] == "low" or raw["sources_disagree"] or any(file["kind"] == UNSURE for file in raw["files"]) \
        or not text  # Nobody but the provider saw that list.
    # The titles alone, or lengths it says it saw elsewhere: enough to know the album, not to change it unasked.
    doubtful = doubtful or not any(track["length"] for track in tracks)
    page = {**(own or {**named_page(url, PAGE_UNREAD), "date": None, "catalogue_number": None, "credits": [],
                       "names_album": True, "from_search": item["read_from"] == SEARCH_RESULT, "places": {}, "problem": None}),
            **names, "tracks": tracks, "proves_album": True,
            "year": (own or {}).get("year") or (given["year"] if given["year"] and 1000 <= given["year"] <= 9999 else None),
            "file_count": album.get("file_count") or count, "lacks_lengths": not any(track["length"] for track in tracks),
            "places": track_places(raw["files"], album, places), "file_pairs": file_pairs(files, album), "decided_by": reply.model[:128], "pairs_wait": doubtful,
            "unread": not text}
    if not agrees:
        problem = own["problem"] if own and own["problem"] else "It could not read the page."
        at = cuts(raw["files"], album, places)
        page |= {"match_kind": JOINED if at else None, "cuts": at, "problem": None, "difference": 0, "titles_cleaned": False,
                 "match_note": _line(f"Claude decided this. The app's own comparison: {problem}" if reply.model.startswith("claude")
                                     else f"{reply.model[:60]} decided this. The app's own comparison: {problem}", 200)}
    if own:
        pages.remove(own)
    pages.insert(0, page)
    return None


def _same_list(shops: Mapping[str, object], pages: Sequence[Mapping[str, object]], known: set[str],
               read: Callable[[object], tuple[str, str | None] | None]) -> Mapping[str, object] | None:
    """Another of the answer's pages with the titles and lengths of a shop's page, spaces aside, on a site that is no shop, whose text writes it."""
    def listed(page: Mapping[str, object]) -> list[tuple[int, str, int | None]]:
        return [(track["disc"] or 1, fold(track["title"]).replace(" ", ""), duration_ms(track["length"])) for track in page["tracks"]]

    for page in pages[:PAGE_LIMIT]:
        address = web_address(page["url"])
        if address and _same_address(address) in known and not is_shop(site_of(address) or "") and listed(page) == listed(shops):
            text = (read(address) or (address, None))[1]
            if text and page["title"] and (words := _PageText(text)).writes(page["title"]) and not words.words.refuses(page["tracks"]):
                return page
    return None


def undecided(checked: Checked, why: str) -> Checked:
    """The same answer with nothing of its decision used: ``why`` is told."""
    return replace(checked, verdict=NOT_SURE, note=why, release=None, facts=(), slip=None,
                   pages=tuple(page for page in checked.pages if not page.get("decided_by")))


def check_album(task: str, reply: ResearchReply, album: Mapping[str, object], *, read_page: ReadPage,
                read_release: ReadRelease, read_discogs: ReadRelease = lambda _url: None,
                genres: Callable[[list[str]], Mapping[str, str]] = lambda _names: {}, gone: Collection[str] = (),
                copy_list: CopyList = lambda _url, _text: None) -> Checked | None:
    """The answer as our own comparison leaves it; None when it does not have the shape asked for. ``read_discogs``: a
    Discogs release's address to what ``check_discogs_release`` compares, or None; ``genres``: names to MusicBrainz's own
    for them, those it has; ``gone``: filled by ``read_page``, the addresses whose page no longer exists; ``copy_list``:
    the address and text of a page the provider could not open to Claude's copy of its list (``PageCopies``), or None.

    ``album``: title, artist, tracks, ``asked`` {mbid, title, tracks} for a match that is in doubt, and ``rejected``, the
    addresses the library owner refused for it."""
    raw = reply.answer
    if not fits_schema(raw, SCHEMAS[task]):
        return None
    read = cache(_readable(reply, read_page, raw["pages"][:PAGE_LIMIT]))
    fits, refused = _FITS[task], {_same_address(url) for url in album.get("rejected") or []}
    copied, unopened = _copying(raw, album, fits, copy_list), {_same_address(url) for url in reply.unread}
    pages = []
    for item in [*raw["pages"][:PAGE_LIMIT], {"url": raw["discogs_release"]}]:
        address = web_address(item["url"])
        if not address or _same_address(address) in refused or address in {known["url"] for known in pages}:
            continue
        if _DISCOGS_RELEASE.match(address):
            if on_discogs := read_discogs(address):
                pages.append(check_discogs_release(album, on_discogs, fits=fits))
        elif "tracks" in item and (found := read(address)):
            try:
                if found[1]:
                    # Without a list of the answer's, our own reader's.
                    page = _checked_page(item, found[1], album, found[0], read_list=not item["tracks"], fits=fits)
                    pages.append(copied(found[0], found[1], page) if not item["tracks"] and _same_address(address) in unopened else page)
                elif item["read_from"] == SEARCH_RESULT:
                    pages.append(_page_from_search(item, album, found[0]))
            except Exception as error:
                # One page's odd value must not cost the others, which are paid for. The type only: no page's text.
                _LOGGER.warning("Album research: a page could not be compared (%s).", type(error).__name__)
    known = refused | {_same_address(page["url"]) for page in pages}
    opened, problems = _an_extra(lambda: _opened_ourselves(reply.unread, album, read_page, known, fits, copied)) or ([], {})
    pages += opened
    unread = {**reply.unread, **problems, **{url: PAGE_GONE for url in [*reply.unread, *(item["url"] for item in raw["pages"][:PAGE_LIMIT])]
                                             if web_address(url) in gone}}
    decided = None
    wrong = _decision(raw, reply, album, pages, read, refused) if task == ALBUM_SEARCH else None
    if pages and pages[0].get("decided_by"):
        decided = pages[0]
    proving = sorted((page for page in pages if page["proves_album"]),
                     key=lambda page: (page is not decided, preference(page)))
    asked = album.get("asked") or {}
    release = unfit_release = found = None
    # Given as the page or as the release, it is looked up.
    address = next((url for url in map(web_address, [raw["musicbrainz_release"], *(item["url"] for item in raw["pages"][:PAGE_LIMIT])])
                    if url and (match := _MUSICBRAINZ_PAGE.match(url)) and match.group(1) == "release"), None)
    if address:
        release = read_release(address)
        # Its own lengths prove it; without them its titles must agree and another page give the lengths.
        if release and asked.get("mbid"):
            # Files with tracks missing fit many an edition: they can confirm the matched one, and name no other.
            fits = (EXACT, MISSING, LONGER) if release["mbid"] == asked["mbid"] else (EXACT,)
        judged = compared(album, release_mbid=release["mbid"]) if release else album
        found = release and (_fit(judged, release["tracks"], release["title"], release["artist"], fits)
                             or match_titles(judged, release["tracks"], release["title"], release["artist"]))
        if release and not (found or release["fits"] and proving):
            release = None
        unfit_release = None if release else address
    if proving:
        with_longer_edition(album, proving[0], pages)
    evidence = [{"url": page["url"], "site": page["site"], "title": page["title"] or page["site"]} for page in proving]
    if release:
        evidence.append({"url": f"https://musicbrainz.org/release/{release['mbid']}", "site": "musicbrainz.org",
                         "title": release["title"]})
    another = release if release and release["mbid"] != asked.get("mbid") else None
    verdict, note = _album_verdict(raw["verdict"], asked, proving, release, another)
    if verdict == NOT_SURE and (left := _left_over(album, asked)):
        named = ", ".join(_line(file.get("title"), 80) or "?" for file in left[:5]) + (f" and {len(left) - 5} more" if len(left) > 5 else "")
        note = f"Not fully matched: {len(album['tracks']) - len(left)} of {len(album['tracks'])} files are the matched release's tracks. Not on it: {named}."
    elif note is None and found and release:
        note = found.note
    if wrong and verdict == SAME:
        note = _line(f"The app's own comparison confirms it. The answer's table of files could not be used: {wrong}", 500)
    elif wrong:
        verdict, note, another = NOT_SURE, _line(f"This answer could not be used: {wrong}", 500), None
    elif decided:
        verdict, note = SAME, decided["match_note"]
    # A bonus track's edition is a link of the album too.
    named = [*raw["sources"], *({"url": file["url"], "title": f"Another edition, with {_line(file['title'], 100) or 'a bonus track'}"}
                                for file in (raw["files"] if decided else ()) if file["kind"] == BONUS and file["url"])]
    told = _an_extra(lambda: _told(raw, album, pages, read, genres, refused, {_same_address(address) for address in reply.seen_urls})) or []
    fits_of = {} if verdict == SAME else _an_extra(lambda: _fits_of(raw, album, pages, read, {_same_address(address) for address in reply.seen_urls})) or {}
    tried = _tried(raw, pages, unfit_release, refused, unread, fits_of)
    # Named by the provider alone they prove nothing: their page's songs are the album's.
    replacements = tuple(supported_replacements(_replacements(raw["replacements"], reply), tried)) if verdict == NOT_FOUND else ()
    return Checked(verdict=verdict, note=note, reason=_line(raw["reason"], 2000) or "No reason was given.", slip=wrong,
                   sources=_sources(named, reply, evidence), pages=tuple(pages), replacements=replacements,
                   release={"mbid": another["mbid"], "group": another.get("group"), "title": release_line(another)}
                   if another and verdict in (SAME, NOT_SAME) else None,
                   lacks_lengths=verdict == SAME and not proving and bool(release) and not any(track["length"] for track in release["tracks"]),
                   names_provider=raw["musicbrainz_release"] is not None, facts=(*album_facts(pages, album), *told),
                   sources_disagree=raw["sources_disagree"], tried=tried,
                   unread_links=unread_links(raw["unread_pages"], album, {_same_address(address) for address in reply.seen_urls},
                                             refused | {_same_address(page["url"]) for page in pages}),
                   judgement={"release": _line(raw["release_name"], 300), "confidence": raw["confidence"],
                              "differences": [line for item in raw["differences"][:_DIFFERENCE_LIMIT] if (line := _line(item, 300))]})


def _told(raw: Mapping[str, object], album: Mapping[str, object], pages: Sequence[Mapping[str, object]],
          read: Callable[[object], tuple[str, str | None] | None], official: Callable[[list[str]], Mapping[str, str]],
          refused: set[str], seen: set[str]) -> list[dict[str, object]]:
    """The answer's genres and notes, as facts: each stands on a page that somebody could read and that names what it is
    about, a stated genre in the page's own word. A genre from a page that only the provider saw (``seen``) counts as
    judged, whatever it says. A page the library owner refused tells nothing."""
    known = {_same_address(page["url"]): page for page in pages}
    texts = {_same_address(url): (url, _PageText(text)) for url, text in filter(None, map(read, dict.fromkeys(
        str(item["url"]) for item in [*raw["album_genres"][:_GENRE_LIMIT], *raw["artist_genres"][:_GENRE_LIMIT], *raw["facts"][:_NOTE_LIMIT]]
        if _same_address(str(item["url"])) not in refused)))
             if text}
    various = is_various(album.get("artist"))
    # As the files name the artist, or the page that proves the album does; two together may stand apart on a page.
    artists = []
    for name in [album.get("artist"), *(page["artist"] for page in pages if page["proves_album"] and not is_various(page["artist"]))]:
        parts = _TOGETHER.split(str(name or ""))
        artists += [[name], *([parts] if len(parts) > 1 and all(len(fold(part)) > 1 for part in parts) else [])]

    def page_about(about: str, address: object) -> tuple[_PageText, dict[str, object], bool] | None:
        url, text = texts.get(_same_address(str(address))) or (None, None)
        if text is None or about == "artist" and various:
            return None
        page = known.get(_same_address(url)) or {}
        names_artist = various or any(all(map(text.writes, parts)) for parts in artists)
        named = page.get("proves_album") or page.get("names_album") or names_artist and (
            about == "artist" or text.writes(plain_title(album.get("title"))))
        return (text, {"url": url, "site": site_of(url), "title": page.get("title")}, bool(page.get("proves_album"))) if named else None

    facts = []
    names = official([name for part in ("album_genres", "artist_genres") for item in raw[part][:_GENRE_LIMIT]
                      if (name := _line(item["name"], 256))])
    for about in ("album", "artist"):
        for item in raw[f"{about}_genres"][:_GENRE_LIMIT]:
            name, url = names.get(_line(item["name"], 256) or ""), web_address(item["url"])
            if not name or not url or _same_address(url) in refused or about == "artist" and various:
                continue
            basis, written = item["basis"], _line(item["written"], 256) if item["basis"] == STATED else None
            if _same_address(url) not in texts:
                if _same_address(url) in seen:
                    facts.append(told_fact(about, GENRE, name, {"url": url, "site": site_of(url), "title": None}, LOW, basis=JUDGED, written=written))
                continue
            found = page_about(about, url)
            if found and (basis == JUDGED or written and found[0].written(written, 256)):
                sure = LOW if basis == JUDGED else HIGH if found[2] else MEDIUM
                facts.append(told_fact(about, GENRE, name, found[1], sure, basis=basis, written=written))
    for item in raw["facts"][:_NOTE_LIMIT]:
        # A fact about selling or pressing that a model returns anyway is dropped: no fact is better than such a one.
        if (found := page_about(item["about"], item["url"])) and (note := found[0].note(item["text"])) and about_the_work(note):
            facts.append(told_fact(item["about"], NOTE, note, found[1], LOW))
    return list({(fact["subject"], fact["field"], fact["value"], fact["url"]): fact for fact in reversed(facts)}.values())[::-1]


def with_longer_edition(album: Mapping[str, object], first: dict[str, object], pages: Sequence[dict[str, object]]) -> None:
    """One of ``pages`` that has all the files' tracks in the same order and more is another edition: ``first``, the page
    that lists exactly the files, then tells what it adds. Where the files' numbers there are others, that page keeps its pairs,
    and what follows from them waits for the library owner."""
    if first["match_kind"] != EXACT or first["difference"]:
        return
    for page in pages:
        places = None if page is first or page["from_search"] else longer_edition(compared(album, url=page["url"]), page["tracks"], page["title"], page["artist"])
        if places is None:
            continue
        more = [_line(track["title"], 60) or "?" for index, track in enumerate(page["tracks"]) if index not in places]
        first["match_note"] = _line(" ".join(filter(None, (first["match_note"], (
            f"An edition on {page['site']} has {len(more)} more: {', '.join(more[:4])}{' and others' if len(more) > 4 else ''}.")))), 200)
        listed = {id(track): place for place, track in places_of(page["tracks"]).items()}
        files = [{"file": file + 1, "kind": TRACK, "artist": "", "disc": place[0], "number": place[1]}
                 for index, file in places.items() for place in [listed[id(page["tracks"][index])]]]
        own = [album["tracks"][file["file"] - 1] for file in files]
        # Where it puts a file on another disc, its numbers alone would be wrong.
        if all(file["disc"] == int(track.get("disc_number") or 1) for file, track in zip(files, own)) \
                and any(file["number"] != int(track.get("track_number") or 0) for file, track in zip(files, own)):
            page |= {"file_pairs": file_pairs(files, album), "decided_by": BY_APP, "pairs_wait": True}
        return


def release_line(release: Mapping[str, object]) -> str:
    year = f" ({release['year']})" if release.get("year") else ""
    return f"{str(release['title'])[:480]}{year}"


def _album_verdict(claimed: str, asked: Mapping[str, object], proving: Sequence[Mapping[str, object]],
                   release: Mapping[str, object] | None, another: Mapping[str, object] | None) -> tuple[str, str | None]:
    if not asked and (proving or release):
        # Our own comparison settles it, whatever the provider makes of a missing track or another year.
        return SAME, proving[0]["match_note"] if proving else None
    # The provider sees no track list of a release our own clients read, so "not sure" settles nothing here.
    exact = [page for page in proving if page["match_kind"] == EXACT]
    if claimed != NOT_FOUND and exact and asked.get("mbid") and release is another \
            and (unlike := _other_count(asked.get("tracks") or [], len(exact[0]["tracks"]))):
        # Its title says nothing: the pages show another edition of the album.
        return (NOT_SURE if claimed == SAME else NOT_SAME), unlike
    if claimed in (NOT_SURE, NOT_FOUND):
        return claimed, None
    if not proving and not release:
        return NOT_SURE, "No page it names shows this album's track list and lengths, so the answer is not confirmed."
    # The album is proven; whether the matched release is it depends on that release.
    same_title = any(title_share(asked.get("title"), page["title"]) >= SAME_TITLE_SHARE for page in proving)
    # A match to the album alone, no edition, is confirmed by any edition of it.
    confirms = release is not None and not asked.get("mbid") or another is None and (release is not None or same_title)
    if claimed == SAME:
        return (SAME, proving[0]["match_note"] if proving else None) if confirms else (NOT_SURE, "The page that shows these tracks does not name the matched release.")
    if another is not None or exact and not same_title:
        return NOT_SAME, None
    return NOT_SURE, "The pages it names show these tracks under the matched release's own title."


def _left_over(album: Mapping[str, object], asked: Mapping[str, object]) -> list[Mapping[str, object]]:
    """The files that are not on the matched release, when all its tracks are among them."""
    tracks = [{"disc": track.get("disc_number") or 1, "title": track.get("title"), "length": track.get("length")} for track in asked.get("tracks") or []]
    match = match_page(album, tracks, asked.get("title"), asked.get("artist"))
    if match is None or match.kind != EXTRA:
        return []
    return [file for place, file in enumerate(album["tracks"]) if place not in match.places.values()]


def with_bonus_tracks(album: Mapping[str, object], asked: Mapping[str, object],
                      read_editions: Callable[[], Sequence[Mapping[str, object]]]) -> Checked | None:
    """The matched release and tracks of the same album's other editions (``read_editions``: each {id, title, date, media}), by
    title and length: the match is right, and each such file keeps the address of its edition. None when a file is on none."""
    album = compared(album, release_mbid=asked.get("mbid"))
    left = _left_over(album, asked)
    if not left or any(same_track_title(file.get("title"), track.get("title")) for file in left for track in asked["tracks"]):
        return None  # A second copy of its own track is no bonus.
    held = []
    for edition in read_editions():
        tracks = [track for medium in edition.get("media") or [] for track in medium.get("tracks") or []]
        places = {place for place, file in enumerate(left) if any(
            track_length_agrees(file, track) and same_track_title(file.get("title"), track.get("title")) for track in tracks)}
        if edition["id"] != asked["mbid"] and places:
            held.append((edition, places))
    # The fewest editions: the one with most of the files first, then the earliest.
    held.sort(key=lambda item: (-len(item[1]), str(item[0].get("date") or "9999"), str(item[0]["id"])))
    homes = [next((edition for edition, places in held if place in places), None) for place in range(len(left))]
    if None in homes:
        return None
    sources = [{"url": f"https://musicbrainz.org/release/{asked['mbid']}", "site": "musicbrainz.org", "title": _line(asked["title"], 200)}]
    for edition, _places in held:
        if titles := [str(file.get("title")) for file, home in zip(left, homes) if home is edition]:
            on = release_line({"title": edition["title"], "year": str(edition.get("date") or "")[:4]})
            sources.append({"url": f"https://musicbrainz.org/release/{edition['id']}", "site": "musicbrainz.org",
                            "title": _line(f"{', '.join(titles)}: {on}", 200)})
    return Checked(verdict=SAME, reason="MusicBrainz lists all of the matched release's tracks, and the other files on another edition of the album.",
                   note=f"{len(left)} {'file is a track' if len(left) == 1 else 'files are tracks'} of another edition of this album.",
                   sources=tuple(sources[:SOURCE_LIMIT]))


def without_lengths(album: Mapping[str, object], asked: Mapping[str, object]) -> Checked | None:
    """The match itself, where MusicBrainz gives its release no lengths and names, number and order of the tracks agree."""
    match = match_titles(compared(album, release_mbid=asked.get("mbid")), asked["tracks"], asked["title"], asked["artist"])
    return match and Checked(
        verdict=SAME, reason="The matched release names the same artist, album and tracks in the same order.", note=match.note, lacks_lengths=True,
        sources=({"url": f"https://musicbrainz.org/release/{asked['mbid']}", "site": "musicbrainz.org", "title": _line(asked["title"], 200)},))


def unchecked(reply: ResearchReply) -> Checked:
    """What is kept of an answer whose check failed: the addresses it named. It was paid for, and asking again would be too."""
    pages = reply.answer.get("pages") if isinstance(reply.answer, dict) else None
    named = [url for page in pages or [] if isinstance(page, dict) and (url := web_address(page.get("url")))]
    return Checked(verdict=NOT_SURE, reason="The app could not check this answer.", tried=tuple(
        {"url": url, "site": site_of(url), "problem": PAGE_UNREAD, "names_tracks": False} for url in dict.fromkeys(named[:PAGE_LIMIT])))


def _other_count(tracks: Sequence[Mapping[str, object]], files: int) -> str | None:
    """What tells the matched release from an album whose exact page was found: neither it nor a disc of it has as many
    tracks as there are files."""
    counts = {len(tracks), *Counter(track.get("disc_number") or 1 for track in tracks).values()}
    return f"The matched release has {len(tracks)} tracks; there are {files} files." if tracks and files not in counts else None


def _replacements(raw: Sequence[Mapping[str, object]], reply: ResearchReply) -> tuple[dict[str, object], ...]:
    seen = {_same_address(url) for url in reply.seen_urls}
    found = []
    for item in raw:
        url, title = web_address(item["url"]), _line(item["title"], 300)
        if url and title and _same_address(url) in seen:
            found.append({"title": title, "artist": _line(item["artist"], 300), "url": url, "site": site_of(url),
                          "year": item["year"] if item["year"] and 1000 <= item["year"] <= 9999 else None,
                          "reason": _line(item["reason"], 500)})
    return tuple(found[:REPLACEMENT_LIMIT])


_SHORT_TITLE = 5


def check_artist(reply: ResearchReply, name: object, albums: Sequence[object], *, read_page: ReadPage) -> Checked | None:
    """The ``artist`` part of an album's answer, as ``reply.answer``."""
    raw = reply.answer
    if not fits_schema(raw, ARTIST_SCHEMA):
        return None
    verdict, note, evidence, facts = raw["verdict"], None, [], []
    if verdict == SAME:
        found = _readable(reply, read_page)(raw["artist_page"])
        page = _PageText(found[1]) if found and found[1] else None
        # A title of a few letters ("Live", "II") is on any page: it tells the artist only beside another.
        written = [album for album in albums if page and page.writes(album)]
        if page and page.writes(name) and (len(written) > 1 or any(len(fold(album)) > _SHORT_TITLE for album in written)):
            evidence = [{"url": found[0], "site": site_of(found[0]), "title": _line(name, 200)}]
            facts = artist_facts({**evidence[0], "country": page.written(raw["country"], 128), "begin": page.date(raw["begin"]),
                                  "end": page.date(raw["end"]), "members": page.people(raw["members"])})
        else:
            verdict, note = NOT_SURE, "No page it names shows this artist with one of these albums, so the answer is not confirmed."
    address = web_address(raw["musicbrainz_artist"])
    if verdict == SAME and address and _MUSICBRAINZ_PAGE.match(address):
        raw["sources"].append({"url": address, "title": "MusicBrainz artist"})
    return Checked(verdict=verdict, note=note, reason=_line(raw["reason"], 2000) or "No reason was given.",
                   sources=_sources(raw["sources"], reply, evidence), names_provider=raw["musicbrainz_artist"] is not None,
                   facts=tuple(facts), sources_disagree=raw["sources_disagree"])


def check_genres(reply: ResearchReply, album: Mapping[str, object], *, genres: Callable[[list[str]], Mapping[str, str]],
                 read_page: ReadPage) -> list[dict[str, object]] | None:
    """What an answer about genres alone tells of ``album`` and its artist, as facts, by the rules of an album's answer
    (``_told``): only of what the question asked for (``lacks_genre``). None for an answer of another shape."""
    raw = reply.answer
    if not fits_schema(raw, SCHEMAS[GENRE_FILL]):
        return None
    asked = {"artist" if about == "artist" else "release" for about in album.get("lacks_genre") or ()}
    refused = {_same_address(str(url)) for url in album.get("rejected") or ()}
    told = _told({**raw, "facts": []}, album, [], _readable(reply, read_page), genres, refused, {_same_address(address) for address in reply.seen_urls})
    return [fact for fact in told if fact["subject"] in asked]


def check_tags(reply: ResearchReply, tags: Mapping[str, str], *, genres: Callable[[list[str]], set[str]],
               read_page: ReadPage) -> list[dict[str, object]] | None:
    """One answer for each tag of ``tags`` (the text sent to the tag's own key): a class needs a page that writes the
    tag, and a genre a name MusicBrainz has (``genres``: which of these it has). A tag left out is "not sure"."""
    raw = reply.answer
    if not fits_schema(raw, SCHEMAS[TAG_CLASS]):
        return None
    read = _readable(reply, read_page)
    answers = {str(item["tag"]).casefold(): item for item in raw["tags"]}
    known = genres([name.casefold() for item in raw["tags"] if (name := _line(item["genre"], 256))])
    texts: dict[str, tuple[str, _PageText] | None] = {}
    found = []
    for sent, key in tags.items():
        item = answers.get(sent.casefold())
        answer = {"tag": key, "class": NOT_SURE, "genre": None, "url": None,
                  "reason": _line(item["reason"], 1000) if item and _line(item["reason"], 1000) else "No answer was given."}
        if item and item["class"] != NOT_SURE:
            address = str(item["page"] or "")
            if address not in texts:
                page = read(address)
                texts[address] = (page[0], _PageText(page[1])) if page and page[1] else None
            genre = (_line(item["genre"], 256) or "").casefold() if item["class"] == "genre" else None
            if texts[address] and texts[address][1].writes(sent) and (genre is None or genre in known):
                answer.update({"class": item["class"], "genre": genre, "url": texts[address][0]})
        found.append(answer)
    return found


__all__ = ["Checked", "check_album", "check_artist", "check_genres", "check_given_page", "check_catalogue_album", "check_discogs_release", "check_pasted_answer", "check_pasted_page", "unread_links", "UNREAD_LINK", "check_tags", "fits_schema", "release_line", "web_address"]
