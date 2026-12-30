"""A free look before the paid question: whether Wikipedia has an article about the album that lists its tracks.

Only Wikipedia's own API is asked, at the pace every Wikimedia request here keeps, and only for the album's artist and
title. An article is opened only where it, or an older name that leads to it, is titled like the album; what it lists is then
held to the rules of any page. One rule is stricter: ``match_page`` lets the same titles and lengths prove a page that names no
artist, which is for pages a person or the artist's own links lead to. An article our own search found counts only where its
first sentence says whose album it is. The article's text is compared and dropped.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from urllib.parse import urlencode

from music_app.services.album_asked_names import asked_names, compared
from music_app.services.album_linked_pages import Look
from music_app.services.album_page_match import TRACK_LIMIT, plain_title
from music_app.services.album_page_text import PageWords, fold_page
from music_app.services.album_research_check import _same_address, check_given_page
from music_app.services.album_research_pages import page_text
from music_app.services.album_research_questions import public_text
from music_app.services.musicbrainz_evidence import fold
from music_app.services.musicbrainz_series_wikipedia import NOT_FOUND, article, wikimedia_get_json

_FOUND, _READ, _NAMES = 5, 3, 2
_AGAIN = 3600.0
# "Amber Cedar (album)", "Amber Cedar (Amberline album)": what tells an article from others of its name.
_WHICH_ONE = re.compile(r"\s*\([^()]*\)\s*$")
# The Wikipedia of the script a name is written in; Ukrainian before Russian, Japanese before Chinese, by their own letters.
_SCRIPTS = (("uk", "[іїєґ]"), ("ru", "[а-яё]"), ("ja", "[\u3040-\u30ff]"), ("ko", "[\uac00-\ud7af]"), ("zh", "[\u4e00-\u9fff]"),
            ("el", "[α-ω]"), ("he", "[\u05d0-\u05ea]"), ("ar", "[\u0620-\u064a]"))

_PARAGRAPH = re.compile(r"<p\b[^>]*>(.*?)</p>", re.I | re.S)
_BOLD = re.compile(r"<b\b[^>]*>.*?</b>", re.I | re.S)
# A full stop after a word of three letters or more: "St." and "J." end no sentence.
_SENTENCE_END = re.compile(r"。|(?<=\w\w\w)[\"”»)]?\.(?=[\s\[]|$)")
# "released in 1993 by Slate Records", "produced by Ada North": who else an album is by.
_OTHER_WORK = re.compile(r"\b(?:released|issued|reissued|published|distributed|produced|engineered|mixed|mastered|arranged|conducted|"
                         r"written|directed|inspired|influenced|preceded|followed)\b", re.I)
_NAME_PARTS = re.compile(r"[^\s,;()\[\]]+|[,;()\[\]]")
# "by Somebody Else, featuring Amberline", "by Somebody Else in the style of Amberline": the name behind these is not whose it is.
_NOT_WHOSE = frozenset("to of with for from in on after featuring feat ft who whose which that".split())


class _NoAnswer(Exception):
    pass


class WikipediaLook:
    def __init__(self, get_json: Callable[[str], object] = wikimedia_get_json) -> None:
        self._get_json = get_json

    def look(self, album: Mapping[str, object]) -> Look:
        """``album``: artist, title, tracks and ``rejected``. At most four searches and three articles. ``again`` where
        Wikipedia did not answer: that is no answer about the album."""
        if not 0 < len(album.get("tracks") or []) <= TRACK_LIMIT:
            return Look()
        refused = {_same_address(url) for url in album.get("rejected") or []}
        read: set[str] = set()
        found: list[dict[str, object]] = []
        try:
            for artist, title in asked_names(album)[:_NAMES]:
                artist, title = public_text(artist, 200), public_text(title, 200)  # No folder or file name leaves in a search.
                if not fold(artist) or not fold(title):
                    continue
                for language in _languages(f"{artist} {title}"):
                    for link in self._titled(language, artist, title):
                        address = _same_address(link["url"])
                        if address in read or address in refused or len(read) == _READ:
                            continue
                        read.add(address)
                        html = self._html(link)
                        if not _is_by(html, compared(album, url=link["url"]).get("artist"), language):
                            continue
                        page = check_given_page(link["url"], page_text(html), album)
                        if page["proves_album"]:
                            return Look(proven=page)
                        if page["names_album"]:
                            found.append(page)
        except _NoAnswer:
            return Look(found=tuple(found), again=_AGAIN)
        return Look(found=tuple(found))

    def _titled(self, language: str, artist: str, title: str) -> list[dict[str, str]]:
        """The articles that a search for both names finds and that are titled like the album."""
        plain = plain_title(title) or title
        wanted = {fold(title), fold(plain)}
        reply = self._ask(language, action="query", list="search", srprop="redirecttitle", srlimit=str(_FOUND),
                          srsearch=f'"{_plain(plain)}" "{_plain(artist)}"')
        listed = query.get("search") if isinstance(query := reply.get("query"), Mapping) else None
        return [link for item in listed or [] if isinstance(item, Mapping)
                and any(wanted & {fold(name), fold(_WHICH_ONE.sub("", name))}
                        for name in (str(item.get("title") or ""), str(item.get("redirecttitle") or "")) if name)
                and (link := article(language, str(item.get("title") or "")))]

    def _html(self, link: Mapping[str, str]) -> str:
        parsed = self._ask(link["language"], action="parse", page=link["title"], prop="text", redirects="1").get("parse")
        return str(parsed.get("text") or "") if isinstance(parsed, Mapping) else ""

    def _ask(self, language: str, **params: str) -> Mapping[str, object]:
        reply = self._get_json(f"https://{language}.wikipedia.org/w/api.php?{urlencode({**params, 'format': 'json', 'formatversion': '2'})}")
        if reply is None:
            raise _NoAnswer
        return reply if reply != NOT_FOUND and isinstance(reply, Mapping) else {}


def _languages(names: str) -> tuple[str, ...]:
    own = next((language for language, letters in _SCRIPTS if re.search(letters, names.casefold())), None)
    return (own, "en") if own else ("en",)



def _is_by(html: str, artist: object, language: str) -> bool:
    """Whether the article's first sentence, the one with its subject in bold, says that the album is this artist's. An
    English one says it behind "by"; elsewhere the sentence must name the artist. The rest of the article may name anyone: a
    song's writer, a guest, whom it sounds like."""
    lead = re.split(r"<h2\b", html, maxsplit=1, flags=re.I)[0]
    said = next((page_text(_BOLD.sub(" ", part)) for part in _PARAGRAPH.findall(lead) if _BOLD.search(part)), "")
    sentence, name = _SENTENCE_END.split(" ".join(said.split()), maxsplit=1)[0], fold_page(artist)
    if not name:
        return False
    if language == "en":
        for by in re.finditer(r"\bby\s", sentence, re.I):
            if not _OTHER_WORK.search(re.split(r"[,;]", sentence[:by.start()])[-1]):
                return _starts_with(sentence[by.end():], name)
    return f" {name} " in f" {fold_page(sentence)} " or PageWords(sentence).writes(artist)


def _starts_with(credit: str, name: str) -> bool:
    """Whether what stands behind "by" is this name, after no more than words about it ("American rock band")."""
    parts = _NAME_PARTS.findall(credit)
    for start, part in enumerate(parts):
        for end in range(start + 1, min(start + len(name.split()) + 4, len(parts)) + 1):
            if fold_page(" ".join(parts[start:end])) == name:
                # A capital behind it is the rest of a longer name.
                return not (end < len(parts) and parts[end][:1].isupper())
        if part.casefold() in _NOT_WHOSE:
            return False
    return False


def _plain(name: str) -> str:
    return " ".join(name.replace('"', " ").split())


__all__ = ["WikipediaLook"]
