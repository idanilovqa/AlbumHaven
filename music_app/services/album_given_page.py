"""A web page the library owner connects an album to.

Our own reader opens it first, at no cost. Where it finds no list with songs of the album, Claude gets the text it downloaded
(``PageCopies``); only where the download fails or has no text may Claude open the page itself. Either is one question, paid
for by the run the owner's press on the button approved. Either way our own comparison pairs the files with the
page's list, so what follows are the corrections of a web page (``web_correction_source``). With fewer than half of the songs
on the page nothing is connected before the owner has seen what fits.
"""
from __future__ import annotations

import ipaddress
import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import urlsplit
from uuid import uuid4

from music_app.services.ai_runs import AiScope, NotApproved
from music_app.services.album_asked_names import compared
from music_app.services.album_page_copies import PageCopies, has_text
from music_app.services.album_page_fit import page_fit, song_pairs
from music_app.services.album_page_match import EXACT
from music_app.services.album_linked_pages import NO_PAGE, NOT_TEXT, REFUSES, SILENT
from music_app.services.album_research_calls import KeysPaused, NoAnswer, TryLater
from music_app.services.album_page_text import fold_page
from music_app.services.album_pasted_info import Paste, read_paste
from music_app.services.album_research_check import (
    NO_LIST, check_answered_page, check_discogs_release, check_given_page, check_pasted_answer, check_pasted_page, web_address)
from music_app.services.album_research_decision import TRACK, file_pairs, places_of
from music_app.services.album_research_links import is_of, site_of
from music_app.services.album_research_providers import ResearchReply, ResearchStopped
from music_app.services.album_research_questions import PAGE_NOT_OPEN, given_page_request, pasted_text_request
from music_app.services.musicbrainz_evidence import fold
from music_app.services.musicbrainz_identity_references import read_discogs_reference

_LOGGER = logging.getLogger(__name__)
# What reading the page came to.
FITS, FEW_FIT, UNREAD, GONE = "fits", "few_fit", "unread", "gone"
FACTS_ONLY = "facts"  # Pasted text without a track list, with a line-up, a label or the like: kept as that, and no error.
BY_CHOICE, BY_PASTE = "chosen", "pasted"  # How a person added a page (0521).
# How the album's request stands; "saved" ends it.
ASKING, FAILED, SAVED = "asking", "failed", "saved"
BY_OWNER = "owner"  # In place of a model's name: the owner said it is this album's page, our comparison paired the files.
PAGE_COST_LIMIT_USD = Decimal(1)  # More than the one question about it can cost (``ResearchRequest.highest_cost``).
_TRIES = 3
_LISTS_COMPARED = 8  # A page with more is a list of albums.
_LOCAL_NAMES = ("localhost", "local", "internal", "intranet", "lan", "home", "corp", "home.arpa", "test")

UNREADABLE = "The app could not read this page."
_WHY = {NO_PAGE: "This page does not exist.", REFUSES: "The site refused the request: it lets no program open this page.",
        SILENT: "The site did not answer.", NOT_TEXT: "This address leads to a file, not to a web page."}
_ONE_RELEASE = "This is not the page of one release: paste the address of one release on Discogs."
CLAUDE_OFF = "Only Claude can read this page, and AI is switched off: switch it on under Enhancement."
NO_KEY = "Only Claude can read this page, and this server is not set up to ask it."
NOT_PUBLIC = "This page is not on the public web, or its server cannot be found now."
_NO_ANSWER = "Claude gave no usable answer about this page."
_STOPPED = "AI was switched off before Claude could read this page."
_BROKEN = "This page could not be read because of an error."
_ALBUM_GONE = "This album is no longer in the library."
_KEPT = ("title", "artist", "tracks", "proves_album", "names_tracks", "match_kind", "difference", "match_note", "cuts", "file_count",
         "lacks_lengths", "from_search", "problem")
_PASTED = ("label", "catalogue_number", "date", "year", "lineup", "genres")
NOTHING_PASTED = "The app found no track list, line-up or label in this text."
PASTE_UNREAD = "The app found no track list in this text."
PASTE_LOST = "The server was restarted before Claude read the text. Paste it again."
OTHER_ALBUM = "None of this album's songs are in the pasted text."
_NOTHING = {"title": None, "artist": None, "tracks": [], "proves_album": False, "names_tracks": False, "match_kind": None,
            "difference": 0, "match_note": UNREADABLE, "cuts": [], "lacks_lengths": False, "from_search": False, "problem": UNREADABLE,
            "fit": None, "file_pairs": None, "decided_by": None, "pairs_wait": False}
Album = Mapping[str, object]
ReadPage = Callable[[str], tuple[str | None, str | None]]  # The page's text, or why it did not open (``_WHY``).
ReadDiscogs = Callable[[int], tuple[Mapping[str, object] | None, str | None]]  # The release, or why there is none.


def check_web_page(value: object, album: Album, *, read_page: ReadPage,
                   read_discogs: ReadDiscogs = lambda _number: (None, UNREADABLE)) -> dict[str, object]:
    """``{status: 'invalid'}``, or ``{status: 'ok', url, site, outcome}`` with how the page fits ``album`` (artist, title,
    tracks, copies), ``fit`` as ``page_fit`` has it, and the pairs of the files it has. ``problem`` says what keeps it from
    proving the album, else None; ``match_note`` what differs. ``discogs_release``: the release a Discogs page is of."""
    url = web_address(value)
    if url is None or not _public_name(urlsplit(url).hostname or "") or is_of(site_of(url) or "", ("musicbrainz.org",)):
        return {"status": "invalid"}
    if is_of(site_of(url) or "", ("discogs.com",)):
        reference = read_discogs_reference(url)
        release, problem = read_discogs(int(reference["release_id"])) if reference["status"] == "ok" else (None, _ONE_RELEASE)
        # Its pages open for no program, so there is nothing for Claude to read either.
        return {**_connected(check_discogs_release(album, release), album), "discogs_release": release} if release \
            else _nothing(url, album, GONE, problem)
    text, why = read_page(url)
    if not text:
        return _nothing(url, album, GONE if why == NO_PAGE else UNREAD, _WHY.get(why, NO_LIST))
    return _connected(check_given_page(url, text, album), album)


def _public_name(host: str) -> bool:
    """Not this computer, not a name of a home or office network, and no address of one."""
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host and not is_of(host, _LOCAL_NAMES)


def _nothing(url: str, album: Album, outcome: str, problem: str | None) -> dict[str, object]:
    return {"status": "ok", "url": url, "site": site_of(url), **_NOTHING, "file_count": album.get("file_count"), "outcome": outcome,
            "match_note": problem, "problem": problem}


def _connected(page: Mapping[str, object], album: Album) -> dict[str, object]:
    """``page`` with the files' pairs. A page without a song of the album has none, and counts as not read."""
    album = compared(album, url=page["url"])
    fit = page_fit(album, page["tracks"], page["title"], page["artist"], from_search=page["from_search"])
    enough = page["proves_album"] or fit is not None and 2 * (fit["same"] + fit["by_title"]) >= fit["files"]
    # Songs that share a file are paired with none.
    paired = page["paired"] if page["proves_album"] else song_pairs(album, page["tracks"]) if fit and not album.get("songs_in_files") else {}
    places = list(places_of(page["tracks"]))
    files = [{"file": file + 1, "kind": TRACK, "artist": "", "disc": places[at][0], "number": places[at][1]} for at, file in sorted(paired.items())]
    pairs = file_pairs(files, album) or None
    # Nobody but the owner says it is this album, or nobody could look at the lengths.
    waits = not enough or page["from_search"] or not any(track.get("length") for track in page["tracks"])
    return {"status": "ok", "url": page["url"], "site": page["site"], **{name: page[name] for name in _KEPT}, "fit": fit,
            "outcome": FITS if enough else FEW_FIT if fit else UNREAD, "file_pairs": pairs, "decided_by": BY_OWNER if pairs else None,
            "pairs_wait": bool(pairs and waits)}


def check_pasted_text(value: object, pasted: str, album: Album) -> dict[str, object]:
    """Text its owner copied from the page at ``value`` and pasted: ``{status: 'invalid'}`` for no address of a public web
    page, else what ``check_web_page`` answers, with ``added_by``, the facts it gives (``_PASTED``), and ``text``, the page's
    text, where only Claude may make out its track list (``unsure``). ``outcome`` is ``FACTS_ONLY`` where there is no list
    and something else to keep. Nothing is downloaded."""
    url = web_address(value)
    if url is None or not _public_name(urlsplit(url).hostname or "") or is_of(site_of(url) or "", ("musicbrainz.org",)):
        return {"status": "invalid"}
    paste = read_paste(url, pasted)
    page = _pasted(check_pasted_page(url, paste.text, album, _read(paste)), album)
    if paste.lists:
        page = _one_of(paste, url, album) or page
    about = page["outcome"] != UNREAD or _speaks_of(paste.text, album)
    if paste.guessed and page["outcome"] == UNREAD and about:  # Lines of this album's page that are no list of its songs.
        page = _pasted(check_pasted_page(url, paste.text, album, _read(replace(paste, tracks=()))), album)
    return {**page, "text": paste.text, "unsure": about and not page["tracks"] and (paste.unsure or page["outcome"] == UNREAD)}


def _one_of(paste: Paste, url: str, album: Album) -> dict[str, object] | None:
    """The page with the one of its lists that is this album song for song; None where none or several are."""
    if len(paste.lists) > _LISTS_COMPARED:
        return None
    fitting = [page for tracks in paste.lists
               if _is_whole(page := _pasted(check_pasted_page(url, paste.text, album, _read(replace(paste, tracks=tracks))), album))]
    return fitting[0] if len(fitting) == 1 else None


def _is_whole(page: Mapping[str, object]) -> bool:
    if page["proves_album"]:
        return page["match_kind"] == EXACT and not page["difference"]
    fit = page["fit"]
    return bool(fit) and not fit["has_lengths"] and fit["by_title"] == fit["files"] == fit["listed"]


def _speaks_of(text: str, album: Album) -> bool:
    """Whether a text names the album, its artist or one of its songs. One that names none of them is not worth a question."""
    words = f" {fold_page(text)} "
    names = [album.get("artist"), album.get("title"), *(track.get("title") for track in album.get("tracks") or [])]
    return any(len(name) > 2 and f" {name} " in words for name in map(fold, names))


def _read(paste: Paste) -> dict[str, object]:
    return {"title": paste.title, "artist": paste.artist, "tracks": paste.tracks, "lineup": paste.lineup, "label": paste.label,
            "catalogue_number": paste.catalogue_number, "date": paste.date, "genres": paste.genres}


def _pasted(checked: Mapping[str, object], album: Album) -> dict[str, object]:
    """A checked paste as a page to connect. What it says of the album is its owner's word for that page."""
    page = {**_connected(checked, album), **{name: checked[name] for name in _PASTED}, "added_by": BY_PASTE}
    if page["outcome"] != UNREAD:
        return page
    taken = [words for words, has in (("line-up", page["lineup"]), ("label", page["label"]), ("catalogue number", page["catalogue_number"]),
                                      ("release date", page["date"]), ("genres", page["genres"])) if has]
    if page["tracks"]:  # A list of another album: nothing of it is this album's.
        named = " by ".join(filter(None, (page["title"] and f"“{page['title']}”", page["artist"])))
        problem = " ".join(filter(None, (OTHER_ALBUM, named and f"It names {named}.")))
        return {**page, "problem": problem, "match_note": problem}
    if not taken:
        return {**page, "problem": NOTHING_PASTED, "match_note": NOTHING_PASTED}
    saved = f"{', '.join(taken[:-1])} and {taken[-1]}" if len(taken) > 1 else taken[0]
    note = f"{saved[0].upper()}{saved[1:]} saved. No track list found."
    return {**page, "outcome": FACTS_ONLY, "problem": None, "match_note": note}


def answered_page(reply: ResearchReply, url: str, album: Album, read_page: ReadPage) -> tuple[dict[str, object] | None, str | None]:
    """What Claude's copy of the page's list comes to, as ``check_web_page`` has it, or None and why it is not used."""
    page, problem = check_answered_page(reply, url, album, lambda address: read_page(address)[0])
    if problem == PAGE_NOT_OPEN:  # Claude is not told why; the site tells our own reader.
        problem = _WHY.get(read_page(url)[1], NO_LIST)
    if page is None:
        return None, problem or _NO_ANSWER
    page = _connected(page, album)
    return (page, None) if page["outcome"] != UNREAD else (None, "None of this album's songs are on this page.")


def without_claude(*, enabled: bool, can_ask: bool) -> str | None:
    """Why Claude cannot be asked about a page; None when it can."""
    return CLAUDE_OFF if not enabled else NO_KEY if not can_ask else None


class PastedTexts:
    """The text of each paste that waits for Claude, by album: in this process alone and never stored, so a restart loses
    it and the request then says to paste again. A few at a time; each at most ``TEXT_LIMIT`` characters."""

    LIMIT, TEXT_LIMIT = 8, 400_000

    def __init__(self) -> None:
        self._texts: dict[tuple[int, str, str], str] = {}
        self._lock = threading.Lock()

    def keep(self, row: Mapping[str, object], text: str | None) -> None:
        if text is None:
            return
        with self._lock:
            self._texts.pop(self._key(row), None)
            while len(self._texts) >= self.LIMIT:
                self._texts.pop(next(iter(self._texts)))
            self._texts[self._key(row)] = text[:self.TEXT_LIMIT]

    def take(self, row: Mapping[str, object]) -> str | None:
        with self._lock:
            return self._texts.pop(self._key(row), None)

    @staticmethod
    def _key(row: Mapping[str, object]) -> tuple[int, str, str]:
        return int(row["library_id"]), str(row["album_key"]), str(row["url"])


# The route that takes a paste and the worker that asks about it are one process.
PASTED_TEXTS = PastedTexts()


class GivenPages:
    """The research worker's first step: the next page a person waits for."""

    def __init__(self, *, requests, pages, calls, copies: PageCopies, album: Callable[[int, str], Album | None], read_page: ReadPage,
                 pasted: PastedTexts | None = None, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._requests, self._pages, self._calls, self._copies, self._pasted = requests, pages, calls, copies, pasted or PASTED_TEXTS
        self._held: str | None = None  # The pasted text now asked about: put back when the question is asked again.
        self._own: dict[str, object] | None = None  # The facts the app itself read of that text, kept whatever Claude does.
        self._album, self._read_page, self._now = album, read_page, now

    def next(self) -> bool:
        """Whether there was one."""
        row = self._requests.claim(now=self._now())
        if row is None:
            return False
        if row["attempt_count"] > _TRIES:  # Its answers could not be stored, and each costs.
            self._requests.settle(row, state=FAILED, message=_BROKEN)
            return True
        try:
            page, problem = self._asked(row)
        except ResearchStopped:
            self._requests.put_back(row, at=self._now())
            raise
        except TryLater as busy:
            if row["attempt_count"] < _TRIES:
                self._requests.put_back(row, at=self._now() + busy.after)
                return True
            page, problem = self._own_facts("Claude did not answer, so this page was not read.")
        if page is not None and page["outcome"] in (FITS, FACTS_ONLY):
            self._pages.choose(library_id=row["library_id"], album_key=row["album_key"], page=page, account_id=row["account_id"],
                               now=self._now(), request_ref=uuid4().hex, asked_at=row["requested_at"])
        else:
            self._requests.settle(row, state=FEW_FIT if page else FAILED, message=problem, page=page)
        return True

    def _own_facts(self, problem: str) -> tuple[dict[str, object] | None, str | None]:
        """What stands in for an answer that did not come: the app's own facts of a paste, else ``problem``."""
        return (self._own, None) if self._own else (None, problem)

    def _asked(self, row: Mapping[str, object]) -> tuple[dict[str, object] | None, str | None]:
        self._own = None
        try:
            album = self._album(int(row["library_id"]), str(row["album_key"]))
            if album is None:
                return None, _ALBUM_GONE
            url = str(row["url"])
            if row.get("pasted"):
                return self._asked_about_paste(row, url, album)
            text, why = self._read_page(url)
            if why == NO_PAGE:
                return None, _WHY[NO_PAGE]
            if text:
                page = _connected(check_given_page(url, text, album), album)
                if page["outcome"] != UNREAD:  # It did not open, or had another list, when the button was pressed.
                    return page, None
            if has_text(text):
                return answered_page(self._copies.for_owner(row, url, text, album), url, album, lambda _url: (text, None))
            _key, reply = self._calls.ask_providers(given_page_request(url, album), scope=AiScope(int(row["run_id"]), (str(row["album_key"]),)),
                                                    can_wait=True)
            return answered_page(reply, url, album, lambda _url: (text, why))
        except (ResearchStopped, TryLater):
            if row.get("pasted"):  # Asked again with the same text.
                self._pasted.keep(row, self._held)
            raise
        except NoAnswer:
            return self._own_facts(_NO_ANSWER)
        except NotApproved:
            return self._own_facts(_STOPPED)
        except KeysPaused as pause:
            until = pause.until and f"{pause.until.day} {pause.until:%B %Y}"
            return self._own_facts(f"Claude cannot be asked before {until}, because its keys are paused." if until else "Claude is not available now.")
        except Exception as error:
            # The type only: a message can carry a page's text.
            _LOGGER.warning("A given web page could not be read (%s).", type(error).__name__)
            return self._own_facts(_BROKEN)

    def _asked_about_paste(self, row: Mapping[str, object], url: str, album: Album) -> tuple[dict[str, object] | None, str | None]:
        self._held = self._pasted.take(row)
        if self._held is None:
            return None, PASTE_LOST
        own = _read(replace(read_paste(url, self._held), tracks=()))  # Of its lists none is known to be this album's.
        page = _pasted(check_pasted_page(url, self._held, album, own), album)
        self._own = page if page["outcome"] == FACTS_ONLY else None
        _key, reply = self._calls.ask_providers(pasted_text_request(url, self._held, album), can_wait=True,
                                                scope=AiScope(int(row["run_id"]), (str(row["album_key"]),)))
        checked = check_pasted_answer(reply, url, self._held, album, own)
        if checked is None:
            return self._own_facts(_NO_ANSWER)
        page = _pasted(checked, album)
        return (page, None) if page["outcome"] != UNREAD else self._own_facts(PASTE_UNREAD if page["problem"] == NOTHING_PASTED else page["problem"])
