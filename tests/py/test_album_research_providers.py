"""The two provider adapters against recorded response shapes: what is sent, and what each ending becomes."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Box

import httpx2 as httpx
import pytest

anthropic = pytest.importorskip("anthropic")
openai = pytest.importorskip("openai")

from music_app.services.album_research_claude import ClaudeResearchProvider, _client as claude_client  # noqa: E402
from music_app.services.album_research_keys import ResearchKey, TokenUse  # noqa: E402
from music_app.services.album_research_openai import OpenAIResearchProvider, _client as openai_client  # noqa: E402
from music_app.services.album_research_providers import (  # noqa: E402
    ANSWERED, CUT, PAUSED, REFUSED, UNUSABLE, ProviderError, ResearchRequest, ResearchStopped, WebStep)
from tests.py.album_research_fakes import MODELS  # noqa: E402

KEY = ResearchKey("claude", 1, "secret-value")
REQUEST = ResearchRequest(task="album_search", models=MODELS, instructions="Find it.", question="Amber Cedar",
                          schema={"type": "object"}, images=(("Local cover", b"jpeg"),))
PAGE = "https://pages.example/amber-cedar"
NO_WEB = replace(REQUEST, max_searches=0, max_pages=0)


class Stream:
    def __init__(self, events, final=None):
        self.events, self.final = events, final
        self.response = Box(iter_bytes=lambda: iter(()))

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def __iter__(self):
        for event in self.events:
            if isinstance(event, Exception):
                raise event
            yield event

    def get_final_message(self):
        return self.final


def _status_error(module, name, status, body, headers=None):
    response = httpx.Response(status, request=httpx.Request("POST", "https://api.example"), headers=headers or {})
    return getattr(module, name)(json.dumps(body), response=response, body=body.get("error") if module is openai else body)


# --- Claude -------------------------------------------------------------------------------------------------------

def _usage(iterations=None, searches=0, **tokens):
    values = {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, **tokens}
    return Box(**values, iterations=iterations, server_tool_use=Box(web_search_requests=searches))


def _message(stop_reason="end_turn", content=(), usage=None, container=None):
    return Box(stop_reason=stop_reason, content=list(content), model="claude-opus-5-6", usage=usage or _usage(), container=container)


def _text(value):
    return Box(type="text", text=value)


def _claude(result):
    sent = {}

    def stream(**parameters):
        sent.update(parameters)
        if isinstance(result, Exception):
            raise result
        return result if isinstance(result, Stream) else Stream([Box(type="ping")], result)

    def client(secret):
        sent["secret"] = secret
        return Box(beta=Box(messages=Box(stream=stream)))
    return ClaudeResearchProvider(client=client), sent


def test_haiku_gets_no_fallback_it_does_not_have_and_a_single_round_writes_no_cache():
    provider, sent = _claude(_message(content=[_text('{"a": 1}')]))

    provider.ask_model(KEY, replace(REQUEST, models={"claude": "claude-haiku-5-5"}, max_searches=0, max_pages=0))

    assert sent["model"] == "claude-haiku-5-5" and not {"fallbacks", "betas", "cache_control", "tools"} & sent.keys()


def test_claude_gets_the_question_the_schema_and_bounded_web_tools_with_the_given_key():
    provider, sent = _claude(_message(content=[_text('{"a": 1}')]))

    assert provider.ask_model(KEY, REQUEST).answer == {"a": 1}

    assert sent["secret"] == "secret-value"
    # A second model would have every search, page and token of the answer again.
    assert sent["model"] == "claude-opus-5-6" and not {"fallbacks", "betas"} & sent.keys()
    assert sent["max_tokens"] == REQUEST.max_output_tokens and [tool.get("max_content_tokens") for tool in sent["tools"]] == [None, REQUEST.page_tokens]
    assert sent["cache_control"] == {"type": "ephemeral"}, "what is held counts on it"
    assert sent["output_config"] == {"effort": "medium", "format": {"type": "json_schema", "schema": {"type": "object"}}}
    assert [(tool["type"], tool["max_uses"], tool["allowed_callers"]) for tool in sent["tools"]] == [
        ("web_search_20260318", 5, ["direct"]), ("web_fetch_20260318", 5, ["direct"])]
    # The app reads these two through their APIs.
    assert [tool.get("blocked_domains") for tool in sent["tools"]] == [None, ["discogs.com", "musicbrainz.org", "metal-archives.com"]]
    # A readable summary of what it thought comes back with the steps.
    assert sent["thinking"] == {"type": "adaptive", "display": "summarized"} and not {"tool_choice", "temperature"} & set(sent)
    assert [part["type"] for part in sent["messages"][0]["content"]] == ["text", "image", "text"]


def test_a_question_that_needs_no_web_page_offers_no_web_tools():
    claude, to_claude = _claude(_message(content=[_text("{}")]))
    openai_provider, to_openai = _openai(_response(text="{}"))

    assert claude.ask_model(KEY, NO_WEB).outcome == openai_provider.ask_model(KEY, NO_WEB).outcome == ANSWERED
    assert (to_claude["fallbacks"], to_claude["betas"]) == ("default", ["server-side-fallback-2026-07-01"])
    assert not to_claude.get("tools") and not to_openai.get("tools") and "max_tool_calls" not in to_openai


def test_claude_returns_the_last_text_and_the_pages_it_read():
    provider, _sent = _claude(_message(content=[
        _text("Looking."),
        *(Box(type="server_tool_use", id=name, name="web_search", input={"query": name}) for name in ("amber", "cedar")),
        Box(type="web_search_tool_result", tool_use_id="amber", content=[Box(url="https://pages.example/other")]),
        Box(type="web_search_tool_result", tool_use_id="cedar", content=Box(type="web_search_tool_result_error", error_code="unavailable")),
        *(Box(type="server_tool_use", id=name, name="web_fetch", input={"url": f"https://{name}.example/"}) for name in ("closed", "gone", "limit", "read")),
        *(Box(type="web_fetch_tool_result", tool_use_id=name, content=Box(type="web_fetch_tool_result_error", error_code=code))
          for name, code in (("closed", "url_not_allowed"), ("gone", "url_not_accessible"), ("limit", "max_uses_exceeded"))),
        Box(type="web_fetch_tool_result", tool_use_id="read", content=Box(type="web_fetch_result", url=PAGE, content=Box(source=Box(type="text", data="1. Dawn 3:20")))),
        _text('{"a": 2}')], usage=_usage(searches=2)))

    reply = provider.ask_model(KEY, REQUEST)

    assert (reply.outcome, reply.answer, reply.searches) == (ANSWERED, {"a": 2}, 2)
    assert reply.pages == {PAGE: "1. Dawn 3:20"}
    assert reply.unread == {"https://closed.example/": "The AI provider may not open this page.",
                            "https://gone.example/": "The page did not open."}
    assert reply.seen_urls == {PAGE, "https://pages.example/other"} and reply.queries == ("amber", "cedar")
    assert reply.steps == (WebStep(query="amber", links=("https://pages.example/other",)), WebStep(query="cedar"), *(
        WebStep(url=f"https://{name}.example/", opened=False) for name in ("closed", "gone", "limit")), WebStep(url=PAGE, opened=True))


def test_claude_counts_every_attempt_at_the_model_that_made_it():
    part = {"cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    provider, _sent = _claude(_message(content=[_text("{}")], usage=_usage([
        Box(type="message", model=None, input_tokens=100, output_tokens=1, **part),
        Box(type="fallback_message", model="claude-opus-4-8", input_tokens=120, output_tokens=9, **part)])))

    assert provider.ask_model(KEY, REQUEST).uses == (TokenUse("claude-opus-5-6", input=100, output=1),
                                               TokenUse("claude-opus-4-8", input=120, output=9))


@pytest.mark.parametrize("stop_reason, outcome", [("refusal", REFUSED), ("schema_enforcement_failed", UNUSABLE),
                                                  ("model_context_window_exceeded", UNUSABLE)])
def test_claude_endings_that_are_no_answer_never_give_their_partial_text(stop_reason, outcome):
    provider, _sent = _claude(_message(stop_reason, [_text('{"a": 1}')]))

    reply = provider.ask_model(KEY, REQUEST)

    assert (reply.outcome, reply.answer) == (outcome, None)


@pytest.mark.parametrize("text, outcome, answer", [('{"a": 1}', ANSWERED, {"a": 1}), ('{"a": 1', CUT, None), (None, CUT, None)])
def test_a_claude_answer_cut_off_at_its_limit_is_kept_where_it_is_whole(text, outcome, answer):
    provider, _sent = _claude(_message("max_tokens", [_text(text)] if text else []))

    reply = provider.ask_model(KEY, REQUEST)

    assert (reply.outcome, reply.answer, reply.cut_text) == (outcome, answer, text if outcome == CUT else None)


def _late(seconds):
    """A clock that stands still until the first event and is then ``seconds`` on."""
    times = [0.0]
    return lambda: times.append(float(seconds)) or times[-2]


LONG = replace(REQUEST, max_output_tokens=31_000)  # One round of it may take as long as the call.


@pytest.mark.parametrize("seconds, cut", [(LONG.seconds_allowed - 1, False), (LONG.seconds_allowed + 1, True)])
def test_a_call_ends_before_it_can_cost_more_than_is_held(seconds, cut):
    claude, openai_provider = _claude(_message(content=[_text("{}")]))[0], _openai(_response(text="{}"))[0]
    for provider in (claude, openai_provider):
        provider._clock = _late(seconds)
        if not cut:
            assert provider.ask_model(KEY, LONG).outcome == ANSWERED
            continue
        with pytest.raises(ProviderError) as error:
            provider.ask_model(KEY, LONG)
        assert (error.value.kind, error.value.billed) == ("cut_off", True)


@pytest.mark.parametrize("times, cut", [([160, 165, 168, 330], False), ([160, 165, 168, 340], True), ([160, 165, 175, 176], True), ([180, 181, 182, 183], True)])
def test_a_round_ends_before_the_cache_it_read_can_expire(times, cut):
    """A search's result at the second event, and the next round's first words at the third; ``times``: when each event comes."""
    kinds = ("server_tool_use", "web_search_tool_result", "text", "text")
    provider, _sent = _claude(Stream([Box(type="content_block_start", content_block=Box(type=kind, content=[])) for kind in kinds], _message(content=[_text("{}")])))
    clock = iter([0, *times])
    provider._clock = lambda: float(next(clock))
    if not cut:
        assert provider.ask_model(KEY, REQUEST).outcome == ANSWERED
        return
    with pytest.raises(ProviderError) as error:
        provider.ask_model(KEY, REQUEST)
    assert (error.value.kind, error.value.billed) == ("cut_off", True)


def test_a_call_that_only_pings_ends_in_time_too():
    """The SDK hands no ping on; the clock is looked at with each all the same."""
    sent, clock = [], [0.0]

    def pings():
        while len(sent) < 100:
            sent.append(clock[0])
            clock[0] += 15
            yield b"event: ping\ndata: {\"type\": \"ping\"}\n\n"

    answer = httpx.MockTransport(lambda _request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=pings()))
    provider = ClaudeResearchProvider(client=lambda _secret: anthropic.Anthropic(api_key="invented", max_retries=0, http_client=httpx.Client(transport=answer)),
                                      clock=lambda: clock[0])
    with pytest.raises(ProviderError) as error:
        provider.ask_model(KEY, REQUEST)
    assert (error.value.kind, error.value.billed) == ("cut_off", True) and REQUEST.round_seconds < clock[0] <= REQUEST.round_seconds + 15


@pytest.mark.parametrize("kind, cut", [("text", False), ("base64", True)])
def test_a_page_that_is_a_pdf_ends_the_call_for_no_limit_holds_for_it(kind, cut):
    page = Box(type="web_fetch_tool_result", tool_use_id="read", content=Box(type="web_fetch_result", url=PAGE, content=Box(source=Box(type=kind, data="1. Dawn"))))
    provider, _sent = _claude(Stream([Box(type="content_block_start", content_block=page)], _message(content=[_text("{}")])))
    if not cut:
        assert provider.ask_model(KEY, REQUEST).outcome == ANSWERED
        return
    with pytest.raises(ProviderError) as error:
        provider.ask_model(KEY, REQUEST)
    assert error.value.kind == "cut_off"


def test_a_paused_claude_turn_is_sent_back_unchanged_in_order():
    first = [Box(type="server_tool_use", id="s1", name="web_search", input={"query": "amber"})]
    second = [Box(type="web_search_tool_result", tool_use_id="s1", content=[Box(url=PAGE)])]
    provider, _sent = _claude(_message("pause_turn", first, container=Box(id="box-1")))
    paused = provider.ask_model(KEY, REQUEST)
    provider, _sent = _claude(_message("pause_turn", second, container=Box(id="box-1")))
    again = provider.ask_model(KEY, REQUEST, continuation=paused.continuation)
    provider, sent = _claude(_message(content=[_text("{}")]))

    provider.ask_model(KEY, REQUEST, continuation=again.continuation)

    assert (paused.outcome, sent["container"]) == (PAUSED, "box-1")
    # The search is told once, with the links that came in the next turn.
    assert paused.steps == () and again.steps == (WebStep(query="amber", links=(PAGE,)),)
    assert [turn["content"] for turn in sent["messages"][1:]] == [first, second]


KNOWN_SITES = replace(REQUEST, first_sites=("discogs.com", "closed.example"))


def test_claude_searches_known_sites_first_and_the_whole_web_in_the_same_conversation():
    first = [Box(type="thinking", thinking="The title is on Discogs."), _text('{"a": 1}')]
    provider, sent = _claude(_message(content=first))
    limited = provider.ask_model(KEY, KNOWN_SITES)
    tools = sent["tools"]
    assert tools[0]["allowed_domains"] == ["discogs.com", "closed.example"] and "discogs.com, closed.example" in sent["system"]
    assert limited.steps == (WebStep(thought="The title is on Discogs."),)

    provider, sent = _claude(_message(content=[_text('{"a": 2}')]))
    answered = provider.ask_model(KEY, KNOWN_SITES, continuation=provider.on_the_whole_web(limited.continuation, KNOWN_SITES, "Go on."))

    # What was sent stays as it was; the search tool is defined anew after it, without the sites.
    assert sent["tools"] == tools
    assert [turn["role"] for turn in sent["messages"]] == ["user", "assistant", "user", "system"]
    assert (sent["messages"][1]["content"], sent["messages"][2]["content"]) == (first, "Go on.")
    anew = sent["messages"][3]["content"][0]["tool"]["definition"]
    assert anew["name"] == "web_search" and "allowed_domains" not in anew
    assert sent["betas"][-1] == "inline-tools-2026-09-15"
    assert (answered.answer, answered.continuation) == ({"a": 2}, None)
    # One more message goes at the end of the same conversation.
    provider.ask_model(KEY, KNOWN_SITES, continuation=provider.with_message(answered.conversation, "Put it right."))
    assert [turn["role"] for turn in sent["messages"]] == ["user", "assistant", "user", "system", "assistant", "user"]
    assert sent["messages"][-1]["content"] == "Put it right." and sent["tools"] == tools


def test_a_conversation_with_haiku_goes_on_like_any_other():
    request = replace(KNOWN_SITES, models={"claude": "claude-haiku-5-5"})
    provider, sent = _claude(_message(content=[_text('{"a": 1}')]))
    limited = provider.ask_model(KEY, request)
    assert "betas" not in sent
    answered = provider.ask_model(KEY, request, continuation=provider.on_the_whole_web(limited.continuation, request, "Go on."))
    assert sent["betas"] == ["inline-tools-2026-09-15"] and "fallbacks" not in sent and answered.answer == {"a": 1}
    sent.clear()
    provider.ask_model(KEY, request, continuation=((), None))
    assert "betas" not in sent


def test_a_site_that_lets_no_search_in_is_left_out_and_the_question_sent_again():
    provider, _sent = _claude(None)
    sent = []

    def stream(**parameters):
        sent.append(parameters["tools"][0]["allowed_domains"])
        if len(sent) == 1:
            response = httpx.Response(400, request=httpx.Request("POST", "https://api.example"))
            raise anthropic.BadRequestError("not accessible: ['closed.example']", response=response, body=None)
        return Stream([], _message(content=[_text("{}")]))
    provider._client = lambda _secret: Box(beta=Box(messages=Box(stream=stream)))

    assert provider.ask_model(KEY, KNOWN_SITES).outcome == ANSWERED
    assert sent == [["discogs.com", "closed.example"], ["discogs.com"]]


def test_a_question_about_one_page_searches_its_site_alone_and_not_at_all_where_no_search_is_let_in():
    one_page = replace(REQUEST, max_searches=1, only_sites=("closed.example",))
    provider, sent = _claude(_message(content=[_text("{}")]))
    answered = provider.ask_model(KEY, one_page)
    assert sent["tools"][0]["allowed_domains"] == ["closed.example"] and "whole web" not in sent["system"]
    assert answered.continuation is None  # It goes on to no other site.

    provider, _sent = _claude(None)
    tools = []

    def stream(**parameters):
        tools.append([tool["name"] for tool in parameters["tools"]])
        if len(tools) == 1:
            response = httpx.Response(400, request=httpx.Request("POST", "https://api.example"))
            raise anthropic.BadRequestError("not accessible: ['closed.example']", response=response, body=None)
        return Stream([], _message(content=[_text("{}")]))
    provider._client = lambda _secret: Box(beta=Box(messages=Box(stream=stream)))
    assert provider.ask_model(KEY, one_page).outcome == ANSWERED
    assert [("web_search" in names, "web_fetch" in names) for names in tools] == [(True, True), (False, True)]


@pytest.mark.parametrize("name, status, body, kind", [
    ("AuthenticationError", 401, {"error": {"type": "authentication_error", "message": "invalid x-api-key"}}, "key_refused"),
    ("PermissionDeniedError", 403, {"error": {"type": "permission_error", "message": "no"}}, "key_refused"),
    ("BadRequestError", 400, {"error": {"type": "invalid_request_error", "message": "Your credit balance is too low"}}, "out_of_credit"),
    ("BadRequestError", 400, {"error": {"type": "invalid_request_error", "message": "bad"}}, "rejected"),
    ("RateLimitError", 429, {"error": {"type": "rate_limit_error", "message": "slow"}}, "busy"),
    ("InternalServerError", 500, {"error": {"type": "api_error", "message": "oops"}}, "unavailable"),
])
def test_claude_errors_say_what_to_do_next_and_cost_nothing(name, status, body, kind):
    provider, _sent = _claude(_status_error(anthropic, name, status, body, {"retry-after": "30"}))

    with pytest.raises(ProviderError) as failed:
        provider.ask_model(KEY, REQUEST)

    assert (failed.value.kind, failed.value.billed) == (kind, False)
    assert failed.value.retry_after == timedelta(seconds=30)
    assert failed.value.__suppress_context__  # neither the key nor the response text travels with it


@pytest.mark.parametrize("name, status, kind, message, resets_at", [
    ("RateLimitError", 429, "rate_limit_error", "You have reached your API usage limits: your organization has crossed its monthly API usage"
     " threshold. You will regain access on 2027-01-01 at 00:00 UTC.", datetime(2027, 1, 1, tzinfo=timezone.utc)),
    ("BadRequestError", 400, "invalid_request_error", "You have reached your specified workspace API usage limits.", None),
    ("BadRequestError", 400, "invalid_request_error", "You have reached your specified API usage limits. You will regain access on"
     " 2027-13-41 at 00:00 UTC.", None),
])
def test_anthropics_own_spending_limit_is_no_short_overload_and_names_its_end_where_it_says_one(name, status, kind, message, resets_at):
    provider, _sent = _claude(_status_error(anthropic, name, status, {"error": {"type": kind, "message": message}}, {}))

    with pytest.raises(ProviderError) as failed:
        provider.ask_model(KEY, REQUEST)

    assert (failed.value.kind, failed.value.resets_at) == ("provider_limit", resets_at)


def test_a_claude_stream_that_breaks_may_have_been_billed_and_a_shutdown_ends_it():
    error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.example"))
    provider, _sent = _claude(Stream([Box(type="ping"), error]))
    with pytest.raises(ProviderError) as failed:
        provider.ask_model(KEY, REQUEST)
    assert failed.value.billed

    provider, _sent = _claude(_message(content=[_text("{}")]))
    with pytest.raises(ResearchStopped):
        provider.ask_model(KEY, REQUEST, should_stop=lambda: True)


@pytest.mark.parametrize("ask", [lambda broken: _claude(broken)[0], lambda broken: _openai(broken)[0]])
def test_a_client_that_fails_before_an_answer_begins_cost_nothing_and_after_it_may_have(ask, caplog):
    with pytest.raises(ProviderError) as failed:
        ask(TypeError("secret-value")).ask_model(KEY, REQUEST)
    assert (failed.value.kind, failed.value.billed) == ("unavailable", False)
    assert "TypeError" in caplog.text and "secret-value" not in caplog.text

    with pytest.raises(TypeError):
        ask(Stream([TypeError("midway")])).ask_model(KEY, REQUEST)


@pytest.mark.parametrize("provider, module", [
    (lambda: _claude(_message())[0], ClaudeResearchProvider), (lambda: _openai(_response())[0], OpenAIResearchProvider)])
def test_a_reply_that_cannot_be_read_costs_what_it_says_and_is_no_answer(provider, module, monkeypatch):
    whole = provider().ask_model(KEY, REQUEST)

    def broken(*_args):
        raise KeyError("secret-value")
    monkeypatch.setattr(module, "_reply", broken)
    unread = provider().ask_model(KEY, REQUEST)
    assert (unread.outcome, unread.answer, unread.uses, unread.searches) == ("unusable", None, whole.uses, whole.searches)


@pytest.mark.parametrize("client", [claude_client, openai_client])
def test_replies_are_asked_for_in_a_packing_every_client_reads(client):
    assert client("made-up").default_headers["Accept-Encoding"] == "gzip"


# --- OpenAI -------------------------------------------------------------------------------------------------------

def _response(status="completed", output=(), text="", reason=None):
    usage = Box(input_tokens=1000, output_tokens=50, input_tokens_details=Box(cached_tokens=300, cache_write_tokens=200))
    return Box(status=status, output=list(output), output_text=text, usage=usage, model="gpt-6.2-sol-2026-11-01",
               incomplete_details=Box(reason=reason) if reason else None)


def _openai(result):
    sent = {}

    def create(**parameters):
        sent.update(parameters)
        if isinstance(result, Exception):
            raise result
        return result if isinstance(result, Stream) else Stream([Box(type="response.created"), Box(type=f"response.{result.status}", response=result)])
    return OpenAIResearchProvider(client=lambda _secret: Box(responses=Box(create=create))), sent


def test_openai_gets_the_same_request_and_names_the_pages_it_used():
    search = Box(type="web_search_call", status="completed", action=Box(type="search", query="amber", sources=[Box(url="https://pages.example/other")]))
    opened = Box(type="web_search_call", status="failed", action=Box(type="open_page", url=PAGE))
    provider, sent = _openai(_response(output=[search, opened], text='{"a": 1}'))

    reply = provider.ask_model(KEY, REQUEST)

    assert (reply.outcome, reply.answer, reply.pages) == (ANSWERED, {"a": 1}, {})
    assert reply.seen_urls == {PAGE, "https://pages.example/other"}
    assert reply.steps == (WebStep(query="amber", links=("https://pages.example/other",)), WebStep(url=PAGE, opened=False))
    assert reply.uses == (TokenUse("gpt-6.2-sol", input=500, cache_read=300, cache_write=200, output=50),)
    assert (sent["model"], sent["max_tool_calls"], sent["store"]) == ("gpt-6.2-sol", 10, False)
    assert sent["text"]["format"] == {"type": "json_schema", "name": "album_search", "schema": {"type": "object"}, "strict": True}
    assert [part["type"] for part in sent["input"][0]["content"]] == ["input_text", "input_image", "input_text"]


@pytest.mark.parametrize("response, outcome", [
    (_response(output=[Box(type="message", content=[Box(type="refusal")])], text='{"a": 1}'), REFUSED),
    (_response("incomplete", text='{"a": 1}', reason="content_filter"), REFUSED),
    (_response("incomplete", text='{"a": 1', reason="max_output_tokens"), CUT),
    (_response("failed"), UNUSABLE),
])
def test_openai_endings_that_are_no_answer(response, outcome):
    provider, _sent = _openai(response)

    reply = provider.ask_model(KEY, REQUEST)

    assert (reply.outcome, reply.answer) == (outcome, None)


def test_an_openai_answer_cut_off_at_its_limit_is_kept_where_it_is_whole():
    provider, _sent = _openai(_response("incomplete", text='{"a": 1}', reason="max_output_tokens"))

    reply = provider.ask_model(KEY, REQUEST)

    assert (reply.outcome, reply.answer) == (ANSWERED, {"a": 1})


@pytest.mark.parametrize("name, status, code, kind", [
    ("RateLimitError", 429, "insufficient_quota", "out_of_credit"), ("RateLimitError", 429, "rate_limit_exceeded", "busy"),
    ("AuthenticationError", 401, "invalid_api_key", "key_refused"), ("BadRequestError", 400, "invalid_value", "rejected"),
    ("InternalServerError", 503, None, "unavailable")])
def test_openai_errors_say_what_to_do_next(name, status, code, kind):
    provider, _sent = _openai(_status_error(openai, name, status, {"error": {"code": code, "type": "x", "message": "m"}}))

    with pytest.raises(ProviderError) as failed:
        provider.ask_model(KEY, REQUEST)

    assert (failed.value.kind, failed.value.billed) == (kind, False)


def test_an_openai_stream_without_an_end_may_have_been_billed():
    provider, _sent = _openai(Stream([Box(type="response.created")]))

    with pytest.raises(ProviderError) as failed:
        provider.ask_model(KEY, REQUEST)

    assert failed.value.billed
