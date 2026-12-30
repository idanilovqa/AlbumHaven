"""A free look before the paid question: whether Wikipedia has an article about the album that lists its tracks.

Only Wikipedia's own API is asked, at the pace every Wikimedia request here keeps, and only for the album's artist and
title. An article is opened only where it, or an older name that leads to it, is titled like the album; what it lists is then
held to the rules of any page. The article's text is compared and dropped.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from urllib.parse import urlencode

from music_app.services.album_asked_names import asked_names
from music_app.services.album_linked_pages import Look
from music_app.services.album_page_match import TRACK_LIMIT, plain_title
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
                        page = check_given_page(link["url"], page_text(self._html(link)), album)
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


def _plain(name: str) -> str:
    return " ".join(name.replace('"', " ").split())


__all__ = ["WikipediaLook"]
