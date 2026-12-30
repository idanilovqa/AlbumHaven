"""Claude's copy of a page's track list, from the text our own reader downloaded.

For a page whose list our own reader could not make out: one the library owner pasted, and one the provider could not open
during a search. The text goes with the question, so nothing is opened or searched for, and it is not kept; the list Claude
copied is, so each page is paid for once an album. Whether that list is the page's and the album's, our own comparison says.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from hashlib import sha256

from music_app.services.ai_runs import AiScope
from music_app.services.album_research_calls import NoAnswer
from music_app.services.album_research_check import fits_schema, storable
from music_app.services.album_research_providers import ANSWERED, ResearchReply
from music_app.services.album_research_questions import FROM_PAGE, GIVEN_PAGE, SCHEMAS, SEARCH_RESULT, page_text_request

_LOGGER = logging.getLogger(__name__)
# For the pages of a search; one the owner pastes is always read.
PAGES_AN_ALBUM = 3
# A page that a script fills in leaves a line or two.
_LEAST_TEXT = 200


def has_text(text: str | None) -> bool:
    return len(text or "") >= _LEAST_TEXT


class PageCopies:
    def __init__(self, calls, store, *, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._calls, self._store, self._now = calls, store, now

    def for_owner(self, row: Mapping[str, object], url: str, text: str, album: Mapping[str, object]) -> ResearchReply:
        """Asks again only about a page that changed or gave no usable answer. ``row``: library_id, album_key and run_id.
        Raises as ``ResearchCalls.ask_providers`` does."""
        known = next((copy for copy in self._copies(row) if copy["url"] == url), None)
        if known and known["answer"] and known["page_hash"] == _hash(text):
            return _reply(known, url, text)
        return self._ask(row, url, text, album)

    def for_search(self, row: Mapping[str, object], album: Mapping[str, object]) -> Callable[[str, str], ResearchReply | None]:
        """For the pages of one answer about ``album``: a page's address and text to its copy, None where it is not asked
        about or there is no answer. It raises nothing: the answer it adds to is paid for."""
        resting = False

        def copied(url: str, text: str) -> ResearchReply | None:
            nonlocal resting
            try:
                copies = self._copies(row)
                if known := next((copy for copy in copies if copy["url"] == url), None):
                    return _reply(known, url, text) if known["answer"] else None
                if resting or len(copies) >= PAGES_AN_ALBUM or not has_text(text):
                    return None
                return self._ask(row, url, text, album)
            except NoAnswer:
                return None
            except Exception as error:
                # No key, no money left or a provider that is busy: the next page would fare no better. The type only.
                resting = True
                _LOGGER.warning("Album research: a page's text was not read (%s).", type(error).__name__)
                return None
        return copied

    def _copies(self, row: Mapping[str, object]) -> list[dict[str, object]]:
        return self._store.copies(library_id=int(row["library_id"]), album_key=str(row["album_key"]))

    def _ask(self, row: Mapping[str, object], url: str, text: str, album: Mapping[str, object]) -> ResearchReply:
        def keep(answer: object, model: str) -> None:
            try:
                self._store.keep(library_id=int(row["library_id"]), album_key=str(row["album_key"]), url=url, page_hash=_hash(text),
                                 answer=storable(answer) if fits_schema(answer, SCHEMAS[GIVEN_PAGE]) else None, model=model, now=self._now())
            except Exception as error:  # The answer is paid for.
                _LOGGER.warning("A page's copied track list was not kept (%s).", type(error).__name__)
        try:
            _key, reply = self._calls.ask_providers(page_text_request(url, text, album), can_wait=True,
                                                    scope=AiScope(int(row["run_id"]), (str(row["album_key"]),)))
        except NoAnswer as nothing:
            keep(None, nothing.model)
            raise
        keep(reply.answer, reply.model)
        return _reply({"answer": reply.answer, "model": reply.model}, url, text)


def _hash(text: str) -> str:
    return sha256(text.encode("utf-8", "replace")).hexdigest()


def _reply(copy: Mapping[str, object], url: str, text: str) -> ResearchReply:
    """The copy as an answer that read the page."""
    answer = copy["answer"]
    if isinstance(answer, dict) and answer.get("read_from") == SEARCH_RESULT:
        answer = {**answer, "read_from": FROM_PAGE}  # There was no search: its list is held against the text like any other.
    return ResearchReply(outcome=ANSWERED, model=str(copy["model"]), answer=answer, pages={url: text}, seen_urls=frozenset({url}))
