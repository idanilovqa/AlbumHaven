"""What the app asks an AI provider, and what comes back: the same for every provider and every task.

A provider sends one request with one key. It never decides which key is next, what a call may cost or whether an
answer is true: ``album_research_calls`` owns keys and spending, and whoever asks owns the proof
(``album_research_check`` for album research).
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Protocol

from music_app.services.album_research_keys import SEARCH_USD, ResearchKey, TokenUse, price_of

_LOGGER = logging.getLogger(__name__)
# Brotli, which the clients ask for wherever some version of it is installed, is not read by every version.
PLAIN_REPLIES = {"Accept-Encoding": "gzip"}
# "cut": it reached the most it may write before its answer was whole.
ANSWERED, PAUSED, REFUSED, UNUSABLE, CUT = "answered", "paused", "refused", "unusable", "cut"
# A search's results as read by the model. No provider documents a limit; the most seen for one search or page was 15,000.
SEARCH_RESULT_TOKENS = 20_000
_IMAGE_TOKENS = 3_000
_WEB_TOOLS_TOKENS = 4_000  # How to search and open pages, as the provider tells its model.
_CLAUDE_ROUNDS = 10  # The most one call to Claude takes before it pauses.
# An entry of Claude's cache lives this long at least, and longer each time it is read.
_CACHE_SECONDS = 300
# A stream of Claude's may be silent for so long (it sends pings while it works, and each is seen): a shutdown never waits
# longer, and the adapter sees no later that the call's time is up.
LONGEST_SILENCE = 120.0
# What Claude can write in two such spans; a longer answer gets three.
_SHORT_ANSWER = 40_000
# What it writes between two searches or pages well within one: every round then finds the cache as the last one left it.
_QUICK_ANSWER = 30_000
# The dearest model that answers what another refused, beside the dearest one asked: a quarter more.
_SECOND_MODEL = Decimal("1.25")


@dataclass(frozen=True)
class ResearchRequest:
    """``models`` and ``effort`` are the task's defaults; its settings win over them (``album_research_keys``). With no
    searches and no pages the model answers from what it is given alone."""

    task: str
    models: Mapping[str, str]  # The model by provider.
    instructions: str
    question: str
    schema: dict[str, object]
    images: tuple[tuple[str, bytes], ...] = ()  # (label, JPEG bytes)
    max_searches: int = 5
    max_pages: int = 5
    page_tokens: int = 12_000
    max_output_tokens: int = 24_000
    effort: str = "medium"
    # The first searches reach these hosts alone, where the provider can do that and go on afterwards with the whole web:
    # each of the two parts may then make ``max_searches`` searches and open ``max_pages`` pages.
    first_sites: tuple[str, ...] = ()
    # Every search is kept to these hosts; with none of them open to it there is no search.
    only_sites: tuple[str, ...] = ()
    carried_tokens: int = 0  # What the calls before this one leave for it to read again.

    @property
    def uses_web(self) -> bool:
        return bool(self.max_searches or self.max_pages)

    def second_model(self, model: str) -> bool:
        """Whether another model of the line answers what ``model`` refuses. Not with the web: every attempt has all the
        searches, pages and output for itself, and each is paid for."""
        return model.startswith("claude-") and not model.startswith("claude-haiku-") and not self.uses_web

    @property
    def _cache_spans(self) -> int:
        return 2 if self.max_output_tokens <= _SHORT_ANSWER else 3

    @property
    def seconds_allowed(self) -> float:
        """When the provider's adapter ends the call: before Claude's cache can have expired once more than is held for."""
        return self._cache_spans * _CACHE_SECONDS - LONGEST_SILENCE - 10

    @property
    def round_seconds(self) -> float | None:
        """When Claude's adapter ends the call for one round, the time from one search or page to the next: before the cache can
        have expired. None: it may expire within the call, and that is held for."""
        return _CACHE_SECONDS - LONGEST_SILENCE - 10 if self.uses_web and self.max_output_tokens <= _QUICK_ANSWER else None

    def prompt_tokens(self) -> int:
        # Half a byte a letter covers scripts the tokenizer splits finely.
        text = len(f"{self.instructions}{self.question}{json.dumps(self.schema)}".encode("utf-8", "replace"))
        return self.carried_tokens + text // 2 + len(self.images) * _IMAGE_TOKENS + (_WEB_TOOLS_TOKENS if self.uses_web else 0)

    def after(self, reply: ResearchReply, message: str = "") -> ResearchRequest:
        """The same request going on with ``message`` after ``reply``, which stays in the conversation."""
        read = sum(SEARCH_RESULT_TOKENS if step.query else self.page_tokens for step in reply.steps if step.query or step.opened)
        written = sum(use.output for use in reply.uses) or self.max_output_tokens
        return replace(self, carried_tokens=self.carried_tokens + read + written + len(message.encode("utf-8", "replace")) // 2)

    def highest_cost(self, model: str) -> Decimal:
        """The most the call can cost. What it may write, the searches and the pages are limits the provider keeps, and
        ``seconds_allowed`` and ``round_seconds`` are ours."""
        price, prompt, written = price_of(model), self.prompt_tokens(), self.max_output_tokens
        rounds = _CLAUDE_ROUNDS if model.startswith("claude-") else self.max_searches + self.max_pages + 1
        results = [SEARCH_RESULT_TOKENS] * self.max_searches + [self.page_tokens * 11 // 10] * self.max_pages  # A page's limit is approximate.
        everything = prompt + sum(results) + written
        if not self.uses_web:
            read, prompts = prompt * (price.input if model.startswith("claude-") else price.cache_write), prompt
        elif model.startswith("claude-"):
            # Each token is written to the cache once, and once again whenever it expired; every later round reads it there.
            read = everything * ((1 if self.round_seconds else self._cache_spans) * price.cache_write + (rounds - 1) * price.cache_read)
            prompts = rounds * everything
        else:  # Its cache is no promise: every round reads what is there by then anew.
            results.sort(reverse=True)
            prompts = rounds * prompt + (rounds - 1) * written + sum(size * (rounds - number) for number, size in enumerate(results, 1))
            read = prompts * price.cache_write
        # Whether each round's prompt counts alone is the provider's to say: the dearer reading.
        long = price.long_prompt is not None and prompts > price.long_prompt
        tokens = read * (price.long_read if long else 1) + written * price.output * (price.long_output if long else 1)
        attempts = 1 + _SECOND_MODEL if self.second_model(model) else 1
        return (tokens * attempts / 1_000_000 + self.max_searches * SEARCH_USD).quantize(Decimal("0.000001"))


@dataclass(frozen=True)
class WebStep:
    """One search with the links it returned, one page with whether it opened, or the provider's own summary of what it
    thought in between."""

    query: str | None = None
    links: tuple[str, ...] = ()
    url: str | None = None
    opened: bool | None = None
    thought: str | None = None


@dataclass(frozen=True)
class ResearchReply:
    outcome: str
    model: str
    uses: tuple[TokenUse, ...] = ()
    searches: int = 0
    answer: dict[str, object] | None = None
    # The beginning of an answer cut off at its limit (``CUT``), for a question whose parts stand alone.
    cut_text: str | None = None
    # Each page the provider itself opened, by address, with the text it read there.
    pages: dict[str, str] = field(default_factory=dict)
    # Each page that did not open for the provider, by address, with why.
    unread: dict[str, str] = field(default_factory=dict)
    # Every search it made and every page it tried, in order.
    steps: tuple[WebStep, ...] = ()
    # Every address its searches listed or it opened.
    seen_urls: frozenset[str] = frozenset()
    # A paused call goes on from here, and a question answered with ``first_sites`` alone may: opaque to the caller.
    continuation: object = None
    # The whole conversation up to this answer, for one more message in it: opaque to the caller, None where there is no way.
    conversation: object = None

    @property
    def queries(self) -> tuple[str, ...]:
        return tuple(step.query for step in self.steps if step.query)


class ProviderError(Exception):
    """A call that gave no reply. ``kind``: 'out_of_credit', 'key_refused' or 'provider_limit' (another key may do),
    'busy' or 'unavailable' (try again later), 'rejected' (this request will not be accepted) or 'cut_off' (ended by us at
    what is held for it). ``billed`` is False
    only where the provider certainly did no work. ``resets_at``: when the provider's own limit ends, where it says."""

    def __init__(self, kind: str, *, billed: bool = False, retry_after: timedelta | None = None,
                 resets_at: datetime | None = None) -> None:
        super().__init__(kind)
        self.kind = kind
        self.billed = billed
        self.retry_after = retry_after
        self.resets_at = resets_at


class ResearchStopped(Exception):
    """The application is shutting down, or the approval to ask has ended."""


class ResearchProvider(Protocol):
    def ask_model(self, key: ResearchKey, request: ResearchRequest, *, continuation: object = None,
                  should_stop: Callable[[], bool] = lambda: False) -> ResearchReply:
        """``request.models`` and ``request.effort`` are used as they are: settings were applied before."""
        ...

    def on_the_whole_web(self, continuation: object, request: ResearchRequest, message: str) -> object:
        """The continuation with which ``ask_model`` asks ``message`` next, its searches no longer kept to some sites.
        Needed only of a provider that gives an answer with a ``continuation``."""
        ...

    def with_message(self, conversation: object, message: str) -> object:
        """The continuation with which ``ask_model`` asks ``message`` next, all else as it was. Needed only of a provider
        that gives an answer with a ``conversation``."""
        ...


def parsed_answer(text: str | None) -> dict[str, object] | None:
    try:
        answer = json.loads(text or "")
    except ValueError:
        return None
    return answer if isinstance(answer, dict) else None


def retry_after(headers: object) -> timedelta | None:
    """A response's Retry-After in seconds, at most an hour."""
    try:
        seconds = float(headers.get("retry-after") or 0)
    except (AttributeError, TypeError, ValueError):
        return None
    return timedelta(seconds=min(seconds, 3600)) if seconds > 0 else None


def never_answered(error: Exception) -> ProviderError:
    """The client itself failed before an answer began, as when it could not start or read an error reply: nothing was
    worked on, so nothing is charged."""
    # The type only: a message can carry a provider's text.
    _LOGGER.warning("AI requests: the client failed before an answer (%s).", type(error).__name__)
    return ProviderError("unavailable", billed=False)


def unreadable_reply(error: Exception, model: str, uses: tuple[TokenUse, ...], searches: int = 0) -> ResearchReply:
    """A reply that came and could not be read: no answer, and it cost what it says it did."""
    _LOGGER.warning("AI requests: a reply could not be read (%s).", type(error).__name__)
    return ResearchReply(outcome=UNUSABLE, model=model, uses=uses, searches=searches)


def never_sent(error: BaseException) -> bool:
    """Whether a connection error happened before the request left: nothing answered at that address."""
    cause = error.__cause__
    return type(cause).__name__ in {"ConnectError", "ConnectTimeout"}
