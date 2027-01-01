"""Which key asks, what it may spend and when research stops asking: with fake providers and a fake ledger."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from music_app.services.ai_runs import AiScope, NoRoom
from music_app.services.album_research_calls import KeysPaused, NoAnswer, NotApproved, ResearchCalls, TryLater
from music_app.services.album_research_keys import TokenUse, configured_keys, cost_usd, key_order
from music_app.services.album_research_providers import (
    CUT, PAUSED, REFUSED, SEARCH_RESULT_TOKENS, UNUSABLE, ProviderError, ResearchRequest, ResearchStopped, WebStep)
from tests.py.album_research_fakes import KEYS, MODELS, NOW, FakeLedger, FakeNotices, FakeProvider, reply

REQUEST = ResearchRequest(task="album_search", models=MODELS, instructions="Find it.", question="Amber Cedar", schema={"type": "object"})


OVERFLOW = {**KEYS, "ALBUM_HAVEN_RESEARCH_OVERFLOW": "1"}


def _calls(claude, openai=None, *, ledger=None, config=KEYS, notices=None):
    ledger = ledger or FakeLedger()
    return ResearchCalls(config, ledger=ledger, now=lambda: NOW, notices=notices or FakeNotices(),
                         providers={"claude": claude, "openai": openai or FakeProvider()}), ledger


def test_the_first_claude_key_answers_and_its_real_cost_replaces_the_held_one():
    claude = FakeProvider(reply({"a": 1}, uses=[TokenUse("claude-opus-5-6", input=100_000, output=2_000)], searches=3))
    calls, ledger = _calls(claude)

    key, answered = calls.ask_providers(REQUEST)

    assert (key.name, answered.answer) == ("claude:1", {"a": 1})
    assert ledger.settled == [("claude:1", Decimal("0.47"), False)]  # 0.40 in, 0.04 out, 3 searches


def test_a_call_no_approved_run_covers_reaches_no_provider_and_no_other_key():
    claude, openai = FakeProvider(), FakeProvider()
    calls, ledger = _calls(claude, openai, config=OVERFLOW)
    ledger.not_approved = True

    with pytest.raises(NotApproved):
        calls.ask_providers(REQUEST, scope=AiScope(1, ("amber",)))

    assert ledger.scopes == [AiScope(1, ("amber",))] and not claude.asked and not openai.asked and not ledger.settled


@pytest.mark.parametrize("first", ["out_of_credit", "key_refused"])
def test_a_key_without_credit_or_refused_is_blocked_and_the_next_key_asks(first):
    claude = FakeProvider(ProviderError(first), reply({"a": 1}))
    calls, ledger = _calls(claude)

    key, _reply = calls.ask_providers(REQUEST)

    assert key.name == "claude:2"
    assert ledger.blocked == {"claude:1": first}
    assert ledger.settled[0] == ("claude:1", Decimal(0), False)


def test_openai_asks_only_when_both_claude_keys_cannot_and_the_setting_allows_it():
    openai = FakeProvider(reply({"a": 1}, model="gpt-6.2-sol"))
    waiting, _ledger = _calls(FakeProvider(ProviderError("key_refused")), openai, ledger=FakeLedger({"claude:1": 0}))
    with pytest.raises(KeysPaused):
        waiting.ask_providers(REQUEST)
    assert not openai.asked

    calls, _ledger = _calls(FakeProvider(ProviderError("key_refused")), openai, ledger=FakeLedger({"claude:1": 0}), config=OVERFLOW)

    key, answered = calls.ask_providers(REQUEST)

    assert (key.name, answered.model) == ("openai:1", "gpt-6.2-sol")


def test_every_key_at_its_cap_pauses_until_the_month_turns():
    claude, openai = FakeProvider(), FakeProvider()
    calls, ledger = _calls(claude, openai, ledger=FakeLedger({"claude:1": 0, "claude:2": 0, "openai:1": 0}), config=OVERFLOW)

    with pytest.raises(KeysPaused) as paused:
        calls.ask_providers(REQUEST)

    assert paused.value.until == datetime(2027, 1, 1, tzinfo=timezone.utc)
    assert not claude.asked and not openai.asked and not ledger.settled


def test_the_admins_hear_of_a_limit_only_once_no_key_is_left_and_of_a_keys_own_trouble_once_work_goes_on():
    notices = FakeNotices()
    calls, _ledger = _calls(FakeProvider(reply({"a": 1})), ledger=FakeLedger({"claude:1": 0}), notices=notices)
    calls.ask_providers(REQUEST)
    assert notices.told == [("answered", "claude:2")]

    notices = FakeNotices()
    calls, _ledger = _calls(FakeProvider(), ledger=FakeLedger({"claude:1": 0, "claude:2": 0}), notices=notices)
    with pytest.raises(KeysPaused):
        calls.ask_providers(REQUEST, can_wait=True)  # Cheaper questions may still go on.
    assert not notices.told
    with pytest.raises(KeysPaused):
        calls.ask_providers(REQUEST)
    assert notices.told == [("waits", ("claude:1", "capped"), ("claude:2", "capped"))]

    notices = FakeNotices()
    calls, _ledger = _calls(FakeProvider(ProviderError("out_of_credit"), reply({"a": 1})), notices=notices)
    calls.ask_providers(REQUEST)
    assert notices.told == [("answered", "claude:2"), ("stopped", "claude:1", "out_of_credit")]

    # With every key turned down nothing goes on, and that is all that is said.
    notices = FakeNotices()
    calls, _ledger = _calls(FakeProvider(ProviderError("key_refused"), ProviderError("key_refused")), notices=notices)
    with pytest.raises(KeysPaused):
        calls.ask_providers(REQUEST)
    assert notices.told == [("waits", ("claude:1", "key_refused"), ("claude:2", "key_refused"))]


def test_a_short_overload_tells_nobody():
    notices = FakeNotices()
    calls, _ledger = _calls(FakeProvider(ProviderError("busy")), notices=notices)
    with pytest.raises(TryLater):
        calls.ask_providers(REQUEST)
    assert not notices.told


@pytest.mark.parametrize("kind", ["busy", "unavailable"])
def test_a_busy_or_unreachable_provider_is_waited_for_and_no_other_key_asks(kind):
    openai = FakeProvider()
    calls, ledger = _calls(FakeProvider(ProviderError(kind, retry_after=timedelta(seconds=40))), openai)

    with pytest.raises(TryLater) as later:
        calls.ask_providers(REQUEST)

    assert later.value.after == timedelta(seconds=40)
    assert not openai.asked and not ledger.blocked


def test_a_record_of_the_searches_that_cannot_be_kept_does_not_lose_the_answer():
    def broken(_provider, _steps):
        raise ValueError("odd")
    calls, ledger = _calls(FakeProvider(reply({"a": 1}, steps=(WebStep(query="q"),))))
    assert calls.ask_providers(REQUEST, keep=broken)[1].answer == {"a": 1}
    assert not ledger.settled[0][2]


def test_a_call_that_may_have_been_billed_counts_in_full_and_as_a_question_asked():
    calls, ledger = _calls(FakeProvider(ProviderError("unavailable", billed=True)))

    with pytest.raises(NoAnswer):  # Not TryLater: that would ask again, uncounted, for as long as it fails.
        calls.ask_providers(REQUEST)

    assert ledger.settled == [("claude:1", REQUEST.highest_cost("claude-opus-5-6"), True)]


def test_a_paused_turn_goes_on_with_the_same_key_and_keeps_every_page():
    claude = FakeProvider(reply(outcome=PAUSED, pages={"https://a.example/1": "one"}, continuation="here"),
                          reply({"a": 1}, pages={"https://a.example/2": "two"}))
    calls, ledger = _calls(claude)

    _key, answered = calls.ask_providers(REQUEST)

    assert [asked[2] for asked in claude.asked] == [None, "here"]
    assert answered.pages == {"https://a.example/1": "one", "https://a.example/2": "two"}
    assert answered.seen_urls == {"https://a.example/1", "https://a.example/2"}
    assert len(ledger.settled) == 2


def test_what_each_paid_call_did_on_the_web_is_handed_over_at_once_even_when_no_answer_comes():
    one, two = WebStep(query="amber"), WebStep(url="https://a.example/1", opened=False)
    claude = FakeProvider(reply(outcome=PAUSED, steps=[one], continuation="here"), reply(outcome=UNUSABLE, steps=[two]))
    calls, _ledger = _calls(claude)
    kept = []

    with pytest.raises(NoAnswer):
        calls.ask_providers(REQUEST, keep=lambda provider, steps: kept.append((provider, steps)))

    assert kept == [("claude", (one,)), ("claude", (two,))]


def _limited(answer, **more):
    return reply(answer, continuation="known sites", searches=1, steps=[WebStep(query="amber")], pages={"https://a.example/1": "one"}, **more)


def test_an_answer_from_known_sites_alone_goes_on_with_the_whole_web_where_the_caller_says_so():
    claude = FakeProvider(_limited({"a": 1}), reply({"a": 2}, pages={"https://a.example/2": "two"}, searches=2, steps=[WebStep(query="cedar")]))
    calls, ledger = _calls(claude)

    _key, answered = calls.ask_providers(REQUEST, go_on=lambda provider, first: f"{provider} said {first.answer['a']}: go on")

    assert [asked[2] for asked in claude.asked] == [None, ("known sites", "claude said 1: go on")]
    assert (answered.answer, answered.searches, answered.queries, len(answered.pages)) == ({"a": 2}, 3, ("amber", "cedar"), 2)
    # What the first part read is read again: more is held for the second.
    first, second = (asked[1].highest_cost("claude-opus-5-6") for asked in claude.asked)
    assert second > first and [cost for _key, cost, _open in ledger.settled] and len(ledger.settled) == 2


@pytest.mark.parametrize("then", [reply(outcome=REFUSED), reply(outcome=UNUSABLE), ProviderError("busy"), ProviderError("rejected"),
                                  ProviderError("out_of_credit"), ResearchStopped()])
def test_the_first_answer_stands_when_the_second_part_brings_none(then):
    calls, _ledger = _calls(FakeProvider(_limited({"a": 1}), then))

    assert calls.ask_providers(REQUEST, go_on=lambda _provider, _first: "go on")[1].answer == {"a": 1}


def test_an_answer_that_will_do_is_not_asked_further():
    claude = FakeProvider(_limited({"a": 1}))
    calls, _ledger = _calls(claude)

    assert calls.ask_providers(REQUEST, go_on=lambda _provider, _first: None)[1].answer == {"a": 1} and len(claude.asked) == 1


def test_a_slip_is_named_to_the_same_provider_once_in_the_same_conversation():
    claude = FakeProvider(reply({"a": "slip"}, conversation="so far", pages={"https://a.example/1": "one"}, searches=2),
                          reply({"a": "slip"}, conversation="longer"))
    calls, ledger = _calls(claude)

    _key, answered = calls.ask_providers(REQUEST, put_right=lambda _provider, given: f"put right: {given.answer['a']}")

    # Once only: a second slip is for the caller to judge. What the first answer read still counts.
    assert [asked[2] for asked in claude.asked] == [None, ("so far", "put right: slip")] and len(ledger.settled) == 2
    assert (answered.answer, answered.searches, list(answered.pages)) == ({"a": "slip"}, 2, ["https://a.example/1"])


@pytest.mark.parametrize("first, told", [(reply({"a": 1}, conversation="so far"), None), (reply({"a": 1}), "put right")])
def test_nothing_more_is_asked_without_a_slip_or_a_way_to_ask(first, told):
    claude = FakeProvider(first)

    assert _calls(claude)[0].ask_providers(REQUEST, put_right=lambda *_given: told)[1].answer == {"a": 1} and len(claude.asked) == 1


@pytest.mark.parametrize("then", [reply(outcome=UNUSABLE), ProviderError("busy"), ProviderError("out_of_credit")])
def test_the_answer_with_the_slip_is_what_is_left_when_the_repeat_brings_none(then):
    calls, _ledger = _calls(FakeProvider(reply({"a": 1}, conversation="so far"), then))

    assert calls.ask_providers(REQUEST, put_right=lambda *_given: "put right")[1].answer == {"a": 1}


def test_the_second_part_holds_what_the_first_one_really_read():
    few, many = ([WebStep(query="amber")], [*[WebStep(query="amber")] * 5, *[WebStep(url="https://a.example/1", opened=True)] * 5])
    held = []
    for steps in (few, many):
        claude = FakeProvider(reply({"a": 1}, continuation="known sites", steps=steps, uses=[TokenUse("claude-opus-5-6", output=3_000)]), reply({"a": 2}))
        _calls(claude)[0].ask_providers(REQUEST, go_on=lambda *_given: "go on")
        held.append(claude.asked[1][1].highest_cost("claude-opus-5-6"))

    assert REQUEST.highest_cost("claude-opus-5-6") < held[0] < held[1]


def test_a_paused_turn_holds_what_was_read_before_it():
    claude = FakeProvider(reply(outcome=PAUSED, continuation="here", steps=[WebStep(query="amber")] * 4), reply({"a": 1}))
    _calls(claude)[0].ask_providers(REQUEST)

    first, second = (asked[1].highest_cost("claude-opus-5-6") for asked in claude.asked)
    assert second > first


class _Room(FakeLedger):
    """Has room for the first ``calls`` calls; then says ``without``."""

    def __init__(self, calls, without):
        super().__init__()
        self.left, self.without, self.may_end = calls, without, []

    def hold(self, key, *, may_end_run=True, **call):
        self.may_end.append(may_end_run)
        if not self.left:
            raise self.without
        self.left -= 1
        return super().hold(key, **call)


@pytest.mark.parametrize("without", [NoRoom("fixture"), TryLater(timedelta(minutes=1))])
def test_money_missing_for_the_second_part_leaves_the_first_answer_and_ends_no_run(without):
    ledger = _Room(1, without)
    calls, _ledger = _calls(FakeProvider(_limited({"a": 1})), ledger=ledger)

    assert calls.ask_providers(REQUEST, go_on=lambda *_given: "go on")[1].answer == {"a": 1}
    assert ledger.may_end == [True, False]


@pytest.mark.parametrize("without", [NoRoom("fixture"), TryLater(timedelta(minutes=1)), ResearchStopped()])
def test_a_paused_turn_that_cannot_go_on_was_asked_and_is_not_asked_again(without):
    ledger = _Room(1, without)
    calls, _ledger = _calls(FakeProvider(reply(outcome=PAUSED, continuation="here")), ledger=ledger)

    with pytest.raises(NoAnswer) as nothing:
        calls.ask_providers(REQUEST)

    assert nothing.value.final and ledger.may_end == [True, False]


def test_a_first_question_waits_for_held_money_and_goes_to_no_other_key():
    calls, _ledger = _calls(FakeProvider(), FakeProvider(), ledger=_Room(0, TryLater(timedelta(minutes=1))))

    with pytest.raises(TryLater):
        calls.ask_providers(REQUEST)


def test_a_dearer_provider_that_takes_over_neither_ends_the_run_nor_loses_what_the_first_said():
    ledger = _Room(1, NoRoom("fixture"))
    calls, _ledger = _calls(FakeProvider(reply(outcome=REFUSED)), FakeProvider(), ledger=ledger)

    with pytest.raises(NoAnswer) as nothing:
        calls.ask_providers(REQUEST)

    assert nothing.value.refused and ledger.may_end == [True, False]


@pytest.mark.parametrize("ending, text", [(reply(outcome=CUT, cut_text='{"a": 1'), '{"a": 1'), (ProviderError("cut_off", billed=True), None)])
def test_an_answer_cut_off_at_its_limit_counts_as_asked_for_good_and_hands_on_its_beginning(ending, text):
    calls, ledger = _calls(FakeProvider(ending))

    with pytest.raises(NoAnswer) as nothing:
        calls.ask_providers(REQUEST)

    assert nothing.value.final and nothing.value.cut_text == text and len(ledger.settled) == 1


def test_a_turn_that_never_ends_is_given_up():
    claude = FakeProvider(*[reply(outcome=PAUSED, continuation=n) for n in range(10)])
    calls, _ledger = _calls(claude)

    with pytest.raises(NoAnswer):
        calls.ask_providers(REQUEST)

    assert len(claude.asked) == 4


def test_a_declined_question_goes_to_the_other_provider_not_the_second_claude_key():
    claude = FakeProvider(reply(outcome=REFUSED))
    calls, _ledger = _calls(claude, FakeProvider(reply({"a": 1})))

    key, _reply = calls.ask_providers(REQUEST)

    assert key.name == "openai:1"
    assert len(claude.asked) == 1


def test_an_unusable_answer_is_no_answer_and_is_paid_for():
    calls, ledger = _calls(FakeProvider(reply(outcome=UNUSABLE, uses=[TokenUse("claude-opus-5-6", output=1_000)])))

    with pytest.raises(NoAnswer) as nothing:
        calls.ask_providers(REQUEST)

    assert not nothing.value.refused
    assert ledger.settled == [("claude:1", Decimal("0.02"), False)]


def test_the_order_is_a_setting_per_task_and_a_wrong_name_is_an_error():
    config = {**KEYS, "ALBUM_HAVEN_RESEARCH_KEY_ORDER_TAG_CLASS": "openai:1, claude:2"}

    assert [key.name for key in key_order(config, "album_search")] == ["claude:1", "claude:2", "openai:1"]
    assert [key.name for key in key_order(config, "tag_class")] == ["openai:1", "claude:2"]
    with pytest.raises(ValueError, match="names no key"):
        key_order({**KEYS, "ALBUM_HAVEN_RESEARCH_KEY_ORDER_TAG_CLASS": "claude:3"}, "tag_class")


def test_model_and_effort_are_settings_per_task_and_a_wrong_effort_is_an_error():
    config = {**KEYS, "ALBUM_HAVEN_RESEARCH_CLAUDE_MODEL_ALBUM_SEARCH": "claude-sonnet-5-6",
              "ALBUM_HAVEN_RESEARCH_EFFORT_ALBUM_SEARCH": "High", "ALBUM_HAVEN_RESEARCH_EFFORT_TAG_CLASS": "extreme"}
    claude = FakeProvider(reply({"a": 1}), reply({"a": 1}))
    calls, _ledger = _calls(claude, config=config)

    calls.ask_providers(REQUEST)
    calls.ask_providers(replace(REQUEST, task="another_feature"))

    assert [(asked[1].models["claude"], asked[1].effort) for asked in claude.asked] == [
        ("claude-sonnet-5-6", "high"), ("claude-opus-5-6", "medium")]
    with pytest.raises(ValueError, match="must be one of"):
        calls.ask_providers(replace(REQUEST, task="tag_class"))


def test_only_the_named_settings_give_a_key_and_a_key_never_shows_its_secret():
    assert configured_keys({"ANTHROPIC_API_KEY": "x", "OPENAI_API_KEY": "y"}) == {}
    (key,) = configured_keys({"ALBUM_HAVEN_CLAUDE_API_KEY_2": " secret "}).values()
    assert (key.name, key.secret) == ("claude:2", "secret")
    assert "secret" not in repr(key)


def test_every_model_is_charged_at_its_own_price_and_an_unknown_one_above_all():
    assert cost_usd([TokenUse("claude-opus-5-6", cache_read=1_000_000), TokenUse("claude-opus-4-8", output=1_000_000)], 0) \
        == Decimal("25.20")
    assert cost_usd([TokenUse("gpt-6.2-sol", input=300_000, output=100_000)], 0) == Decimal("2.70")  # long input
    small, large = TokenUse("claude-haiku-5-5", input=90_000, cache_read=10_000), TokenUse("claude-haiku-5-5", input=100_010)
    assert (cost_usd([small], 0), cost_usd([large], 0)) == (Decimal("0.0091"), Decimal("0.050005"))
    assert cost_usd([TokenUse("claude-haiku-5-5", input=200_000, output=10_000)], 0) == Decimal("0.125")
    assert cost_usd([TokenUse("some-new-model", input=1_000_000)], 0) == Decimal("10")


def _dearest_bill(request, model, *, cached, lost_after=()):
    """What the provider charges when every search and page is used and as long as allowed, and all it may write comes first.
    ``cached``: a later round reads what is there from the cache, except after the rounds ``lost_after``, where it had expired."""
    there = request.prompt_tokens()
    added = sorted([SEARCH_RESULT_TOKENS] * request.max_searches + [request.page_tokens] * request.max_pages, reverse=True)
    uses, known = [], 0
    for number, more in enumerate([*added, 0]):
        kept = known if cached and number - 1 not in lost_after else 0
        uses.append(TokenUse(model, cache_read=kept, cache_write=there - kept, output=0 if number else request.max_output_tokens))
        known, there = there, there + more + (0 if number else request.max_output_tokens)
    return cost_usd(uses, request.max_searches)


@pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"])
@pytest.mark.parametrize("request_", [REQUEST, replace(REQUEST, max_searches=4, page_tokens=10_000, max_output_tokens=30_000)])
def test_what_is_held_for_claude_covers_every_search_and_page_with_the_cache_kept(model, request_):
    """An entry lives five minutes from its last use and no round may take as long, so none expires within the call."""
    assert request_.round_seconds + 120 < 300 and request_.seconds_allowed < 600
    dearest = _dearest_bill(request_, model, cached=True)

    assert dearest <= request_.highest_cost(model)
    if model != "claude-haiku-5-5":  # Its long price is held for every round.
        assert request_.highest_cost(model) < 2 * dearest, "and no multiple of it"


@pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"])
@pytest.mark.parametrize("request_", [replace(REQUEST, max_output_tokens=31_000), replace(REQUEST, max_searches=4, page_tokens=10_000, max_output_tokens=39_000)])
def test_a_longer_answer_may_take_a_long_round_and_holds_for_a_cache_that_expired_once(model, request_):
    """An entry lives five minutes at least and a call ends before ten, so it can expire once, at the worst moment."""
    assert request_.round_seconds is None
    rounds = request_.max_searches + request_.max_pages
    assert request_.seconds_allowed < 600
    dearest = max(_dearest_bill(request_, model, cached=True, lost_after=(lost,)) for lost in range(rounds))

    assert dearest <= request_.highest_cost(model)
    if model != "claude-haiku-5-5":  # Its long price is held for every round.
        assert request_.highest_cost(model) < 2 * dearest, "and no multiple of it"


def test_a_longer_answer_may_take_longer_and_the_cache_expire_once_more():
    request = replace(REQUEST, max_output_tokens=70_000)
    assert 600 < request.seconds_allowed < 900

    dearest = max(_dearest_bill(request, "claude-sonnet-5-6", cached=True, lost_after=(one, two)) for one in range(10) for two in range(one))
    assert dearest <= request.highest_cost("claude-sonnet-5-6")


def test_nothing_is_taken_for_cached_where_the_provider_does_not_promise_it():
    for request in (REQUEST, replace(REQUEST, max_searches=8, max_pages=6)):
        assert request.highest_cost("gpt-6.2-sol") >= _dearest_bill(request, "gpt-6.2-sol", cached=False)


def test_a_question_without_the_web_holds_its_one_round_and_the_second_models_after_a_refusal():
    request = replace(REQUEST, max_searches=0, max_pages=0, max_output_tokens=8_000)
    prompt = request.prompt_tokens()
    both = cost_usd([TokenUse("claude-opus-5-6", input=prompt, output=8_000), TokenUse("claude-opus-4-8", input=prompt, output=8_000)], 0)
    one = cost_usd([TokenUse("claude-haiku-5-5", input=prompt, output=8_000)], 0)

    assert both <= request.highest_cost("claude-opus-5-6") <= both * Decimal("1.3")
    assert one <= request.highest_cost("claude-haiku-5-5") <= one * Decimal("1.3"), "it has no second model"


def test_text_in_any_script_is_counted_for_at_least_what_it_can_take():
    latin, korean = (replace(REQUEST, question=letter * 1_000).prompt_tokens() for letter in "a\uac00")
    assert korean - latin >= 900


def test_what_is_held_takes_the_long_price_as_soon_as_all_rounds_together_pass_its_limit():
    """Whether a round's prompt counts alone is not known before the bill, and a hold must never be below it."""
    request = replace(REQUEST, max_searches=1, max_pages=1, page_tokens=12_000, max_output_tokens=8_000)
    rounds, read = 3, request.prompt_tokens() + SEARCH_RESULT_TOKENS + 12_000 + 8_000
    assert read < 100_000 < 2 * read + 2 * read
    as_one = [TokenUse("claude-haiku-5-5", cache_read=2 * read, cache_write=2 * read)]
    assert request.highest_cost("claude-haiku-5-5") >= cost_usd(as_one, 1)
    # What is charged goes by each request alone.
    assert cost_usd([TokenUse("claude-haiku-5-5", cache_write=read)] * rounds, 0) == round(rounds * read * Decimal("0.125") / 1_000_000, 6)


@pytest.mark.parametrize("prompt, output, cost", [(100_000, 1_000, "0.0105"), (100_002, 1_000, "0.052501")])
def test_haiku_costs_more_over_a_hundred_thousand_prompt_tokens(prompt, output, cost):
    assert cost_usd([TokenUse("claude-haiku-5-5", input=prompt, output=output)], 0) == Decimal(cost)


def test_a_task_for_one_provider_never_uses_the_others_key():
    provider = FakeProvider(reply({"a": 1}))
    config = {"ALBUM_HAVEN_OPENAI_API_KEY_1": "o", "ALBUM_HAVEN_CLAUDE_API_KEY_1": "c", "ALBUM_HAVEN_RESEARCH_KEY_ORDER_COVER_CHECK": "openai:1,claude:1"}
    calls = ResearchCalls(config, ledger=FakeLedger(), providers={"claude": provider, "openai": FakeProvider()})
    key, _reply = calls.ask_providers(replace(REQUEST, task="cover_check", models={"claude": "claude-haiku-5-5"}))
    assert key.name == "claude:1" and len(provider.asked) == 1
