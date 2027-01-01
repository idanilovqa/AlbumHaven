"""Requests through the OpenAI Responses API (official SDK, checked against its docs on 2026-12-22).

Its web search names the pages it read but not their text, so a page counts as proof only once our own reader has
opened it (``album_research_pages``).
"""
from __future__ import annotations

import base64
import time
from collections.abc import Callable
from typing import Any

from music_app.services.album_research_keys import OPENAI, ResearchKey, TokenUse
from music_app.services.album_research_providers import (
    ANSWERED, CUT, PLAIN_REPLIES, REFUSED, UNUSABLE, ProviderError, ResearchReply, ResearchRequest, ResearchStopped, WebStep,
    never_answered, never_sent, parsed_answer, retry_after, unreadable_reply)

# The longest silence within a stream, so a shutdown never waits longer.
_TIMEOUT_SECONDS = 180.0
_FINAL_EVENTS = frozenset({"response.completed", "response.incomplete", "response.failed"})
_NO_CREDIT = frozenset({"insufficient_quota", "billing_hard_limit_reached"})


def _client(secret: str) -> Any:
    import openai

    return openai.OpenAI(api_key=secret, max_retries=0, timeout=_TIMEOUT_SECONDS, default_headers=PLAIN_REPLIES)


class OpenAIResearchProvider:
    def __init__(self, *, client: Callable[[str], Any] = _client, clock: Callable[[], float] = time.monotonic) -> None:
        self._client, self._clock = client, clock

    def ask_model(self, key: ResearchKey, request: ResearchRequest, *, continuation: object = None,
                  should_stop: Callable[[], bool] = lambda: False) -> ResearchReply:
        import openai

        started, response, ends_at = False, None, self._clock() + request.seconds_allowed
        try:
            with self._client(key.secret).responses.create(**self._parameters(request)) as stream:
                started = True
                for event in stream:
                    if should_stop():
                        raise ResearchStopped()
                    if self._clock() > ends_at:
                        raise ProviderError("cut_off", billed=True)
                    if event.type in _FINAL_EVENTS:
                        response = event.response
        except ProviderError:
            raise
        except openai.APIConnectionError as error:
            raise ProviderError("unavailable", billed=started or not never_sent(error)) from None
        except openai.APIStatusError as error:
            raise ProviderError(_kind(error), billed=started, retry_after=retry_after(error.response.headers)) from None
        except openai.APIError:
            raise ProviderError("unavailable", billed=True) from None
        except Exception as error:
            if started:
                raise
            raise never_answered(error) from None
        if response is None or response.usage is None:
            raise ProviderError("unavailable", billed=True)
        try:
            return self._reply(response, request.models[OPENAI])
        except Exception as error:
            return unreadable_reply(error, response.model, (_use(response, request.models[OPENAI]),),
                                    sum(item.type == "web_search_call" for item in response.output))

    def _parameters(self, request: ResearchRequest) -> dict[str, object]:
        content: list[dict[str, object]] = []
        for label, image in request.images:
            content += [{"type": "input_text", "text": label},
                        {"type": "input_image", "detail": "low",
                         "image_url": "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")}]
        content.append({"type": "input_text", "text": request.question})
        parameters: dict[str, object] = {
            "model": request.models[OPENAI], "instructions": request.instructions, "input": [{"role": "user", "content": content}],
            "reasoning": {"effort": request.effort}, "max_output_tokens": request.max_output_tokens,
            "text": {"format": {"type": "json_schema", "name": request.task, "schema": request.schema, "strict": True}},
            "store": False, "stream": True}
        if calls := request.max_searches + request.max_pages:
            # "approximate" alone: no location, not even the default country, goes with a search.
            parameters |= {"max_tool_calls": calls, "include": ["web_search_call.action.sources"], "tools": [
                {"type": "web_search", "search_context_size": "medium", "user_location": {"type": "approximate"}}]}
        return parameters

    def _reply(self, response: Any, asked_model: str) -> ResearchReply:
        seen: set[str] = set()
        searches = 0
        steps: list[WebStep] = []
        refused = False
        for item in response.output:
            if item.type == "web_search_call":
                searches += 1
                links = tuple(source.url for source in getattr(item.action, "sources", None) or [])
                seen.update(links)
                if query := getattr(item.action, "query", None):
                    steps.append(WebStep(query=query, links=links))
                if url := getattr(item.action, "url", None):
                    seen.add(url)
                    steps.append(WebStep(url=url, opened=item.status == "completed"))
            elif item.type == "message":
                refused = refused or any(part.type == "refusal" for part in item.content)
        reason = getattr(response.incomplete_details, "reason", None)
        is_cut = response.status == "incomplete" and reason == "max_output_tokens"
        answer = parsed_answer(response.output_text) if (response.status == "completed" or is_cut) and not refused else None
        outcome = REFUSED if refused or reason == "content_filter" else ANSWERED if answer is not None else CUT if is_cut else UNUSABLE
        return ResearchReply(outcome=outcome, model=response.model, uses=(_use(response, asked_model),), searches=searches, answer=answer,
                             seen_urls=frozenset(seen), steps=tuple(steps))


def _use(response: Any, asked_model: str) -> TokenUse:
    usage, details = response.usage, response.usage.input_tokens_details
    return TokenUse(model=asked_model, input=usage.input_tokens - details.cached_tokens - details.cache_write_tokens,
                    cache_read=details.cached_tokens, cache_write=details.cache_write_tokens, output=usage.output_tokens)


def _kind(error: Any) -> str:
    if error.code in _NO_CREDIT or error.type in _NO_CREDIT:
        return "out_of_credit"
    status = error.status_code
    if status in (401, 403):
        return "key_refused"
    if status == 429:
        return "busy"
    return "rejected" if status in (400, 404, 413, 422) else "unavailable"
