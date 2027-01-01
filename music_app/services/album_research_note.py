"""What Problematic Files says of an album research could not settle: a short note, and the pages where part of the album
is. Made from the stored answer alone (``research_answers``); it changes nothing."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from music_app.services.album_page_fit import page_address, supported_replacements
from music_app.services.album_research_links import site_of
from music_app.services.album_research_questions import PAGE_CLOSED, PAGE_GONE, PAGE_NOT_OPEN, PAGE_REFUSED, PAGE_UNREAD
from music_app.services.music_sites import page_badge, site_badge

_PAGES_LIMIT, _RELATED_LIMIT = 6, 20
_SENTENCES, _REASON_LENGTH = 2, 300
_NOT_OPENED = {PAGE_CLOSED, PAGE_NOT_OPEN, PAGE_UNREAD}
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[^a-zа-я])")
# The question's own numbers of the files: the reader does not see them.
_FILE_NUMBER = re.compile(r"\bF\d{1,3}\b")
_LENGTH = re.compile(r"\b\d{1,2}:\d{2}\b")
# What did not open for the provider is no news about the album; our own reader may have opened it since.
_NOT_OPEN = re.compile(r"\b(?:not|n't|cannot|never)\s+(?:be\s+|\w+\s+)?(?:open|read|load)(?:ed)?\b", re.I)


def research_note(answer: Mapping[str, object]) -> dict[str, object]:
    """``{asked_state, verdict, provider, searches, reason, check_note, pages: [{url, site, icon, fit}], related: [{url, site, icon}],
    replacements}``: ``pages`` have part of the album, the likeliest first; ``related`` is every other page that was read, those
    of the sites the reason names first, one that did not open only where nothing else stands for its site, and one that is gone
    never; ``replacements`` are those whose page has the songs (``supported_replacements``), each with its site's badge.
    ``answer`` also has ``visited``, every page the provider tried ({url, opened}), and ``song_titles``, by a file's id the
    title it is shown with now."""
    left_out = {page["url"] for page in answer.get("tried") or [] if page.get("problem") in (PAGE_REFUSED, PAGE_GONE)}
    tried = [page for page in answer.get("tried") or [] if page["url"] not in left_out]
    pages = [{"url": page["url"], **page_badge(page["site"]), "fit": _named_now(page["fit"], answer.get("song_titles") or {})} for page in tried if page.get("fit")]
    pages.sort(key=lambda page: (-page["fit"]["same"], -page["fit"]["by_title"] - page["fit"]["apart_count"], page["fit"]["from_search"]))
    pages = pages[:_PAGES_LIMIT]
    shown, sites = {page_address(page["url"]) for page in pages}, {page["site"] for page in pages}
    unread = {page_address(page["url"]) for page in tried if page.get("problem") in _NOT_OPENED}
    told = f"{answer.get('reason') or ''} {answer.get('check_note') or ''}"
    # A page of an earlier round is no source of this answer, which may still speak of it.
    visited = [{"url": page["url"], "site": site, "problem": None if page["opened"] else PAGE_NOT_OPEN} for page in answer.get("visited") or []
               if (site := site_of(page["url"])) and _is_named(site, told)]

    def is_unread(page: Mapping[str, object]) -> bool:
        return page.get("problem") in _NOT_OPENED or page_address(page["url"]) in unread

    related: list[dict[str, object]] = []
    for page in sorted([*tried, *(answer.get("sources") or []), *visited], key=lambda page: (not _is_named(page["site"], told), is_unread(page))):
        address, badge = page_address(page["url"]), page_badge(page["site"])
        if address in shown or page["url"] in left_out or is_unread(page) and badge["site"] in sites:
            continue
        shown.add(address)
        sites.add(badge["site"])
        related.append({"url": page["url"], **badge})
    return {**{name: answer.get(name) for name in ("asked_state", "verdict", "provider")},
            "searches": answer.get("searches") or 0, "replacements": [{**item, **page_badge(site_of(item["url"]))} for item in supported_replacements(answer.get("replacements") or [], pages)],
            "reason": _short(_plain(answer.get("reason"), without_lengths=bool(pages))),
            "check_note": " ".join(_plain(answer.get("check_note"), without_lengths=bool(pages))) or None,
            "pages": pages, "related": related[:_RELATED_LIMIT]}


def _named_now(fit: Mapping[str, object], titles: Mapping[str, str]) -> dict[str, object]:
    return {**fit, "apart": [{**song, "title": titles.get(str(song.get("id"))) or song["title"]} for song in fit["apart"]]}


def _is_named(site: object, text: str) -> bool:
    """Whether ``text`` names the site, as its badge does or by its host without the ending."""
    host = str(site or "")
    return any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.I) for name in {site_badge(host)["name"], *host.split(".")[-2:-1]} if name)


def _plain(text: object, *, without_lengths: bool) -> list[str]:
    """The sentences that need no file number to be understood and, where a table shows the lengths, repeat none."""
    return [sentence for sentence in _SENTENCE_END.split(str(text or "").strip()) if sentence and not _FILE_NUMBER.search(sentence)
            and not (without_lengths and _LENGTH.search(sentence))]


def _short(sentences: Sequence[str]) -> str | None:
    """The first two of them, each up to a semicolon, and one alone where both are long."""
    kept = [f"{sentence.split(';')[0]}." if ";" in sentence else sentence for sentence in sentences if not _NOT_OPEN.search(sentence)][:_SENTENCES]
    return (" ".join(kept) if len(" ".join(kept)) <= _REASON_LENGTH else kept[0]) if kept else None
