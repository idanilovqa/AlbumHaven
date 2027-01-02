"""Requests through the Claude API (official SDK, checked against its docs on 2026-12-22)."""
from __future__ import annotations

import base64
import logging
import re
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from music_app.services.album_research_keys import CLAUDE, ResearchKey, TokenUse
from music_app.services.album_research_providers import (
    ANSWERED, CUT, LONGEST_SILENCE, PAUSED, PLAIN_REPLIES, REFUSED, UNUSABLE, ProviderError, ResearchReply, ResearchRequest, ResearchStopped, WebStep,
    never_answered, never_sent, parsed_answer, retry_after, unreadable_reply)
from music_app.services.album_research_questions import PAGE_CLOSED, PAGE_NOT_OPEN

_LOGGER = logging.getLogger(__name__)
# Our own clients read the first two through their APIs; all turn an automated reader of pages away.
_NOT_FETCHED = ["discogs.com", "musicbrainz.org", "metal-archives.com"]
# The errors that say something about the page itself.
_UNREAD = {"url_not_allowed": PAGE_CLOSED, "url_not_accessible": PAGE_NOT_OPEN, "unsupported_content_type": "This is not a page of text."}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
# A tool defined anew within a conversation; ``tools`` itself must stay as it was.
_TOOLS_BETA = "inline-tools-2026-09-15"
_FIRST_SITES_ONLY = """

For now your web search reaches only some known sites, here with the likeliest first: {sites}. Web fetch opens any page. When these sites do not settle \
the question, answer with what you have; you are then asked to go on, and the search reaches the whole web."""


def _client(secret: str) -> Any:
    import anthropic

    # No retries of its own: every request sent is one the ledger holds money for.
    return anthropic.Anthropic(api_key=secret, max_retries=0, timeout=LONGEST_SILENCE, default_headers=PLAIN_REPLIES)


class ClaudeResearchProvider:
    def __init__(self, *, client: Callable[[str], Any] = _client, clock: Callable[[], float] = time.monotonic) -> None:
        self._client, self._clock = client, clock
        self._closed: set[str] = set()  # Sites the search refuses to be kept to.

    def ask_model(self, key: ResearchKey, request: ResearchRequest, *, continuation: object = None,
                  should_stop: Callable[[], bool] = lambda: False) -> ResearchReply:
        import anthropic

        while True:
            started, times = False, _Times(self._clock, request, should_stop)
            try:
                with self._client(key.secret).beta.messages.stream(**self._parameters(request, continuation)) as stream:
                    started = True
                    times.check_every_piece_of(stream.response)
                    for event in stream:
                        times.at(event)
                        if _is_document(event):
                            raise ProviderError("cut_off", billed=True)
                    message = stream.get_final_message()
                try:
                    return self._reply(message, request, continuation)
                except Exception as error:
                    return unreadable_reply(error, message.model, _uses(message, request.models[CLAUDE]), _searches(message))
            except ProviderError:
                raise
            except anthropic.APIConnectionError as error:
                raise ProviderError("unavailable", billed=started or not never_sent(error)) from None
            except anthropic.APIStatusError as error:
                if not started and continuation is None and self._leaves_out(request, error):
                    continue
                raise ProviderError(_kind(error), billed=started, retry_after=retry_after(error.response.headers),
                                    resets_at=_access_again(error)) from None
            except anthropic.APIError:
                raise ProviderError("unavailable", billed=True) from None
            except Exception as error:
                if started:
                    raise
                raise never_answered(error) from None

    def _leaves_out(self, request: ResearchRequest, error: Any) -> bool:
        """Whether the request was turned down, before any work, over sites that let no search of Claude's in: it is then
        sent again without them."""
        named = {site for site in (*self._first_sites(request), *request.only_sites) if site not in self._closed and re.search(rf"(?<![\w.-]){re.escape(site)}(?![\w-])", str(error))}
        if error.status_code != 400 or not named:
            return False
        self._closed |= named
        _LOGGER.info("Claude's search may not enter: %s.", ", ".join(sorted(named)))
        return True

    def _first_sites(self, request: ResearchRequest) -> list[str]:
        return [site for site in request.first_sites if site not in self._closed]

    def on_the_whole_web(self, continuation: Any, request: ResearchRequest, message: str) -> object:
        messages, container = continuation
        return ((*messages, {"role": "user", "content": message}, {"role": "system", "content": [
            {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": _search_tool(request.max_searches)}}]}), container)

    def with_message(self, conversation: Any, message: str) -> object:
        messages, container = conversation
        return (*messages, {"role": "user", "content": message}), container

    def _parameters(self, request: ResearchRequest, continuation: Any) -> dict[str, object]:
        sites = self._first_sites(request) if request.max_searches else []
        content: list[dict[str, object]] = []
        for label, image in request.images:
            content += [{"type": "text", "text": label},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                     "data": base64.b64encode(image).decode("ascii")}}]
        content.append({"type": "text", "text": request.question})
        parameters: dict[str, object] = {
            "model": request.models[CLAUDE], "max_tokens": request.max_output_tokens,
            "system": request.instructions + (_FIRST_SITES_ONLY.format(sites=", ".join(sites)) if sites else ""),
            "thinking": {"type": "adaptive", "display": "summarized"},
            "messages": [{"role": "user", "content": content}],
            "output_config": {"effort": request.effort, "format": {"type": "json_schema", "schema": request.schema}}}
        if request.second_model(request.models[CLAUDE]):
            parameters |= {"fallbacks": "default", "betas": [_FALLBACK_BETA]}
        # Direct calls: the pages' own text then comes back with the answer, for our check to read.
        tools: list[dict[str, object]] = []
        only = [site for site in request.only_sites if site not in self._closed]
        if request.max_searches and (only or not request.only_sites):
            tools.append(_search_tool(request.max_searches, only or sites))
        if request.max_pages:
            tools.append({"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": request.max_pages,
                          "max_content_tokens": request.page_tokens, "allowed_callers": ["direct"],
                          "blocked_domains": _NOT_FETCHED})
        if tools:
            # Only a call with several rounds reads its own prompt again; for one round a cache write costs more.
            parameters |= {"tools": tools, "cache_control": {"type": "ephemeral"}}
        if continuation is not None:
            messages, container = continuation
            parameters["messages"] += messages
            if any(message["role"] == "system" for message in messages):
                parameters.setdefault("betas", []).append(_TOOLS_BETA)
            if container:
                parameters["container"] = container
        return parameters

    def _reply(self, message: Any, request: ResearchRequest, continuation: Any) -> ResearchReply:
        messages, asked_model = continuation[0] if continuation else (), request.models[CLAUDE]
        pages, seen, unread, steps = _pages(
            message.content, [block for turn in messages if turn["role"] == "assistant" for block in turn["content"]])
        container = getattr(getattr(message, "container", None), "id", None)
        goes_on = (*messages, {"role": "assistant", "content": message.content}), container
        outcome, answer, onward, cut_text = UNUSABLE, None, None, None
        if message.stop_reason == "pause_turn":
            outcome, onward = PAUSED, goes_on
        elif message.stop_reason == "refusal":
            outcome = REFUSED
        elif message.stop_reason in ("end_turn", "max_tokens"):
            texts = [block.text for block in message.content if block.type == "text"]
            answer = parsed_answer(texts[-1] if texts else None)  # One that was cut off may be whole all the same.
            outcome = ANSWERED if answer is not None else CUT if message.stop_reason == "max_tokens" else UNUSABLE
            cut_text = texts[-1] if outcome == CUT and texts else None
            if self._first_sites(request) and not any(turn["role"] == "system" for turn in messages):
                onward = goes_on
        return ResearchReply(outcome=outcome, model=message.model, uses=_uses(message, asked_model), searches=_searches(message),
                             answer=answer, cut_text=cut_text, pages=pages, unread=unread, seen_urls=frozenset(seen), continuation=onward, steps=steps,
                             conversation=goes_on if outcome == ANSWERED else None)


class _Times:
    """Ends a call whose time is up, or that of its round: each begins once the last result of the one before it is in."""

    def __init__(self, clock: Callable[[], float], request: ResearchRequest, should_stop: Callable[[], bool]) -> None:
        self._clock, self._should_stop, self._round_seconds = clock, should_stop, request.round_seconds
        self._begun = clock()
        self._ends_at = self._begun + request.seconds_allowed
        self._result_at: float | None = None

    def _check(self) -> float:
        if self._should_stop():
            raise ResearchStopped()
        now = self._clock()
        if now > self._ends_at or self._round_seconds is not None and now - self._begun > self._round_seconds:
            raise ProviderError("cut_off", billed=True)
        return now

    def check_every_piece_of(self, response: Any) -> None:
        """Looks at the clock with every piece that comes in: while Claude thinks these are pings alone, which the SDK
        keeps to itself."""
        read = response.iter_bytes

        def checked(*args: Any, **options: Any) -> Any:
            for piece in read(*args, **options):
                self._check()
                yield piece
        response.iter_bytes = checked

    def at(self, event: Any) -> None:
        now, kind = self._check(), getattr(getattr(event, "content_block", None), "type", None)
        if kind in ("web_search_tool_result", "web_fetch_tool_result"):
            self._result_at = now
        elif kind is not None and self._result_at is not None:
            self._begun, self._result_at = self._result_at, None


def _is_document(event: Any) -> bool:
    """A page that is a PDF: the limit on a page's tokens does not hold for it."""
    block = getattr(event, "content_block", None)
    page = getattr(block, "content", None) if getattr(block, "type", None) == "web_fetch_tool_result" else None
    return getattr(page, "type", None) == "web_fetch_result" and page.content.source.type != "text"


def _search_tool(searches: int, sites: Sequence[str] = ()) -> dict[str, object]:
    return {"type": "web_search_20260318", "name": "web_search", "max_uses": searches, "allowed_callers": ["direct"],
            **({"allowed_domains": list(sites)} if sites else {})}


def _searches(message: Any) -> int:
    return message.usage.server_tool_use.web_search_requests if message.usage.server_tool_use else 0


def _uses(message: Any, asked_model: str) -> tuple[TokenUse, ...]:
    """Every model's tokens: the message's own totals leave out an attempt another model took over."""
    parts = message.usage.iterations or [message.usage]
    return tuple(TokenUse(model=getattr(part, "model", None) or (asked_model if message.usage.iterations else message.model),
                          input=part.input_tokens, cache_read=part.cache_read_input_tokens or 0,
                          cache_write=part.cache_creation_input_tokens or 0, output=part.output_tokens)
                 for part in parts)


def _pages(content: Any, before: Any = ()) -> tuple[dict[str, str], set[str], dict[str, str], tuple[WebStep, ...]]:
    """``before``: what a paused turn already said, for a result may follow its call only in the next one."""
    pages: dict[str, str] = {}
    unread: dict[str, str] = {}
    asked = {block.id: str(block.input.get("url" if block.name == "web_fetch" else "query") or "") for block in [*before, *content]
             if block.type == "server_tool_use" and block.name in ("web_fetch", "web_search")}
    steps: list[WebStep] = []
    seen: set[str] = set()
    for block in content:
        if block.type == "web_search_tool_result":
            links = tuple(result.url for result in block.content) if isinstance(block.content, list) else ()
            seen.update(links)
            steps.append(WebStep(query=asked.get(block.tool_use_id), links=links))
        elif block.type == "web_fetch_tool_result" and block.content.type == "web_fetch_result":
            seen.add(block.content.url)
            steps.append(WebStep(url=block.content.url, opened=True))
            source = block.content.content.source
            if source.type == "text":
                pages[block.content.url] = source.data
        elif block.type == "web_fetch_tool_result" and (url := asked.get(block.tool_use_id)):
            steps.append(WebStep(url=url, opened=False))
            if why := _UNREAD.get(getattr(block.content, "error_code", None)):
                unread[url] = why
        elif block.type == "thinking" and block.thinking:
            steps.append(WebStep(thought=block.thinking))
    return pages, seen, unread, tuple(steps)


_SPEND_LIMIT = re.compile(r"enforced_spend_limit_reached|reached your (?:specified )?(?:workspace )?API usage limits")
_ACCESS_AGAIN = re.compile(r"regain access on (\d{4}-\d{2}-\d{2}) at (\d{2}:\d{2}) UTC")


def _at_spend_limit(error: Any) -> bool:
    """The organization's or workspace's own spending limit: a 429 or a 400 that no waiting for a moment ends."""
    return error.status_code in (400, 429) and _SPEND_LIMIT.search(str(error)) is not None


def _access_again(error: Any) -> datetime | None:
    """When that limit ends, as the message says it; None when it does not."""
    found = _ACCESS_AGAIN.search(str(error)) if _at_spend_limit(error) else None
    try:
        return datetime.fromisoformat(f"{found[1]}T{found[2]}+00:00") if found else None
    except ValueError:
        return None


def _kind(error: Any) -> str:
    status = error.status_code
    # The SDK gives the reason only as text; it is compared here and never kept or logged.
    if status == 402 or "credit balance is too low" in str(error).casefold():
        return "out_of_credit"
    if status in (401, 403):
        return "key_refused"
    if _at_spend_limit(error):
        return "provider_limit"
    if status == 429 or status == 529:
        return "busy"
    return "rejected" if status in (400, 404, 413, 422) else "unavailable"
