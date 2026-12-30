"""Whether a page's text writes what an answer copied from it: letter for letter, and in the page's order.

It asks only whether each title and each length occurs, so it needs to know nothing of how the page is laid out. Case,
spacing, quotation marks, the kind of dash, and a text reader's own marks are no letters. An accent is: a title written with
another letter than the page's is refused, so that no misspelt or invented one reaches a tag.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence

from music_app.services.album_page_match import versions_named
from music_app.services.musicbrainz_evidence import _fold

CLOCK = re.compile(r"(?<![\d:])(?:(\d{1,2}):)?(\d{1,3}):([0-5]\d)(?![\d:])")
# A link as the text reader writes it, its address with a name of its own behind or without.
_LINK = re.compile(r'!?\[([^\[\]]{0,500})\]\((?:[^()\s]|\([^()\s]{0,200}\)){0,2000}(?:\s"[^"\n]{0,500}")?\)')
_BRACKET = re.compile(r"\s?[(\[]([^()\[\]]{1,200})[)\]]")
_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")
_ALIKE = str.maketrans({**dict.fromkeys('"“”„‟«»″❝❞'), **dict.fromkeys("‘’‚‛`´′ʼ", "'"), **dict.fromkeys("‐‑‒–—―−", "-"),
                        **dict.fromkeys("〜～∼", "~"), "*": None, "\u200b": None, "\u200e": None, "\u200f": None, "\xad": None})
# How far from the last title, or before the first, its length may stand, in letters.
_LAST_LENGTH_WITHIN = 400
# Written without spaces between words, so a neighbouring letter says nothing about where a title ends.
_UNSPACED = re.compile("[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\u0e00-\u0e7f]")


def fold_page(text: object) -> str:
    """A whole page as ``musicbrainz_evidence.fold`` writes a name. Not through its memory of names: that would keep
    every page's text, megabytes each, in place of the names it is for."""
    return _fold.__wrapped__(str(text or ""))


def _plain(text: object) -> str:
    text = _ESCAPED.sub(r"\1", _LINK.sub(r"\1", str(text or "")))
    return " ".join(unicodedata.normalize("NFKC", text.translate(_ALIKE)).translate(_ALIKE).casefold().split())


def seconds_of(clock: re.Match[str]) -> int:
    hours, minutes, seconds = (int(part or 0) for part in clock.groups())
    return hours * 3600 + minutes * 60 + seconds


def _joins(one: str, other: str) -> bool:
    """Whether two neighbouring characters belong to one word."""
    return one.isalnum() and other.isalnum() and not _UNSPACED.match(one) and not _UNSPACED.match(other)


class PageWords:
    def __init__(self, text: str) -> None:
        self._text = _plain(text)
        self._lengths = [(clock.start(), seconds_of(clock)) for clock in CLOCK.finditer(self._text)]

    def _find(self, words: str, start: int = 0) -> int:
        """Where ``words`` ends as words of their own, from ``start`` on; -1 where it does not occur. What is a part of a
        longer word, or stands before a version in brackets that ``words`` leaves out, is not it."""
        at = self._text.find(words, start) if words else -1
        while at >= 0:
            end = at + len(words)
            around = self._text[max(at - 2, 0):at], self._text[end:end + 2]
            version = _BRACKET.match(self._text, end)
            if not (_joins(around[0][-1:], words[0]) or _joins(words[-1], around[1][:1])
                    or around[0][-1:] == "'" and around[0][:-1].isalnum() or around[1][:1] == "'" and around[1][1:].isalnum()
                    or version and versions_named(version[1]) - versions_named(words)):
                return end
            at = self._text.find(words, at + 1)
        return -1

    def writes(self, value: object) -> bool:
        return self._find(_plain(value)) >= 0

    def refuses(self, tracks: Sequence[Mapping[str, object]]) -> str | None:
        """What of ``tracks`` ({title, length as written}, in the page's order) the page does not write; None: it writes all."""
        return None if self._each_with_its_length(tracks) else self._missing(tracks)

    def _each_with_its_length(self, tracks: Sequence[Mapping[str, object]]) -> bool:
        """Whether the page writes every title with its length as the first one behind it, in order. A title may stand on the page
        before its list too, in the heading, a comment or another song's words: only the place with the length is the list's."""
        at = 0
        for track in tracks:
            title, length = _plain(track["title"]), CLOCK.fullmatch(_plain(track["length"]))
            if not length:
                return False
            while (at := self._find(title, at)) >= 0:
                behind = next(((start, written) for start, written in self._lengths if start >= at), None)
                if behind is None:
                    return False
                if behind[1] == seconds_of(length) and behind[0] - at <= _LAST_LENGTH_WITHIN:
                    break
            if at < 0:
                return False
            at = behind[0]
        return bool(tracks)

    def _missing(self, tracks: Sequence[Mapping[str, object]]) -> str | None:
        at = 0
        places: list[tuple[int, int]] = []
        lengths: list[int | None] = []
        for track in tracks:
            title = _plain(track["title"])
            end = self._find(title, at)
            if end < 0:
                named = f"\u201c{' '.join(str(track['title'] or '').split())[:80]}\u201d"
                return f"The page does not write {named}." if self._find(title) < 0 else f"The page writes {named} in another order."
            at = end
            places.append((end - len(title), end))
            length = CLOCK.fullmatch(_plain(track["length"]))
            if str(track["length"] or "").strip() and not length:
                return _no_length(track)
            lengths.append(seconds_of(length) if length else None)
        unlike = self._unlike(places, lengths)
        return None if unlike is None else _no_length(tracks[unlike])

    def _unlike(self, places: Sequence[tuple[int, int]], lengths: Sequence[int | None]) -> int | None:
        """The first of ``lengths`` that the page writes nowhere beside its title; None: each stands behind its own title, or
        each before it, or the page writes them all in one row of their own."""
        behind = [(end, places[place + 1][0] if place + 1 < len(places) else end + _LAST_LENGTH_WITHIN) for place, (_start, end) in enumerate(places)]
        before = [(places[place - 1][1] if place else start - _LAST_LENGTH_WITHIN, start) for place, (start, _end) in enumerate(places)]
        first: int | None = None
        for spans in (behind, before):
            missing = next((place for place, (span, length) in enumerate(zip(spans, lengths)) if length is not None
                            and not any(span[0] <= at < span[1] and written == length for at, written in self._lengths)), None)
            if missing is None:
                return None
            first = missing if first is None else first
        wanted, written = [length for length in lengths if length is not None], [length for _at, length in self._lengths]
        return None if any(written[at:at + len(wanted)] == wanted for at in range(len(written) - len(wanted) + 1)) else first


def _no_length(track: Mapping[str, object]) -> str:
    return f"The page does not write the length {str(track['length'])[:12]} in this place."


__all__ = ["CLOCK", "PageWords", "seconds_of"]
