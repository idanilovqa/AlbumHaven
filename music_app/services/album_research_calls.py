"""One question to one answer, for any task: which key asks, what it may spend, and when to stop asking.

A later key is used only when every earlier one is at its monthly cap, out of credit or refused, and another provider's
only where the overflow setting allows it: else the work waits, and the admins are told once. A busy or unreachable
provider is waited for, not passed over. A provider that declines to answer the question is not asked it with another
of its keys; the next provider is.

Every question names the approved run it belongs to (``ai_runs``): the ledger refuses one without, before money is held
or anything sent, and so again each time an answer goes on.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from music_app.services.ai_notices import AiNotices
from music_app.services.ai_runs import AiScope, NoRoom, NotApproved, TryLater
from music_app.services.album_research_claude import ClaudeResearchProvider
from music_app.services.album_research_keys import (
    CLAUDE, OPENAI, ResearchKey, TokenUse, cost_usd, key_order, overflows, task_effort, task_model)
from music_app.services.album_research_ledger_postgres import ResearchLedger, Unavailable
from music_app.services.album_research_openai import OpenAIResearchProvider
from music_app.services.album_research_providers import (
    ANSWERED, CUT, PAUSED, REFUSED, ProviderError, ResearchProvider, ResearchReply, ResearchRequest, ResearchStopped, WebStep)

_LOGGER = logging.getLogger(__name__)
_MAX_CONTINUATIONS = 3
_BUSY_FOR = timedelta(minutes=2)


class KeysPaused(Exception):
    """No key may ask before ``until``."""

    def __init__(self, until: datetime | None) -> None:
        super().__init__("Every research key is paused.")
        self.until = until


class NoAnswer(Exception):
    """The question was asked and got no usable answer. ``failed``: the call itself failed, as the next one may: whoever
    asks rests before another question. ``billed``: the failed call was paid for, so it counts as a question asked; one
    that was not is no answer about anything. ``final``: it used all it may; asked again it would be paid for again and
    end the same way. ``cut_text``: the beginning of an answer cut off at its limit."""

    def __init__(self, provider: str, model: str, *, refused: bool, failed: bool = False, billed: bool = False, final: bool = False,
                 cut_text: str | None = None) -> None:
        super().__init__("The research provider gave no usable answer.")
        self.provider = provider
        self.model = model
        self.refused = refused
        self.failed, self.billed, self.final, self.cut_text = failed, billed, final, cut_text


class ResearchCalls:
    def __init__(self, config: Mapping[str, object], *, ledger: ResearchLedger | None = None,
                 providers: Mapping[str, ResearchProvider] | None = None, notices: AiNotices | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 should_stop: Callable[[], bool] = lambda: False) -> None:
        self._config = config
        self._ledger = ledger or ResearchLedger(config)
        self._notices = notices or AiNotices(config)
        self._providers = providers or {CLAUDE: ClaudeResearchProvider(), OPENAI: OpenAIResearchProvider()}
        self._now = now
        self._should_stop = should_stop

    def ask_providers(self, request: ResearchRequest, *, scope: AiScope | None = None,
                      can_wait: bool = False, keep: Callable[[str, tuple[WebStep, ...]], None] = lambda _provider, _steps: None,
                      go_on: Callable[[str, ResearchReply], str | None] = lambda _provider, _reply: None,
                      put_right: Callable[[str, ResearchReply], str | None] = lambda _provider, _reply: None
                      ) -> tuple[ResearchKey, ResearchReply]:
        """``scope``: the approved run and what of it the question is about; raises ``NotApproved`` when AI is off or
        nothing covers it. ``can_wait``: other work goes on where no key has room for this call, so nobody is told.
        ``keep``: takes what each call did on the web as soon as it is paid for, whether or not an answer comes of it.
        ``go_on``: given an answer from the request's ``first_sites`` alone, says what to ask next on the whole web, or None
        when that answer will do. ``put_right``: given the last answer, what to say of a slip in it, once; None without one."""
        request = replace(request, effort=task_effort(self._config, request.task, request.effort), models={
            provider: task_model(self._config, request.task, provider, model) for provider, model in request.models.items()})
        paused: list[tuple[ResearchKey, Unavailable]] = []
        stopped: list[tuple[ResearchKey, str]] = []
        declined: NoAnswer | None = None
        # A task may name the models of one provider only: the other's keys are not for it.
        keys = [key for key in key_order(self._config, request.task) if key.provider in request.models]
        for key in keys:
            if declined is not None and declined.provider == key.provider:
                continue
            if declined is None and paused and paused[-1][0].provider != key.provider and not overflows(self._config):
                break
            takes_over = key.provider != keys[0].provider
            try:
                outcome = self._ask_with(key, request, scope, stopped, keep, go_on, may_end_run=not takes_over)
            except (NoRoom, TryLater) as short:
                # One that takes over may be dearer than what the run's limit was approved for.
                if takes_over and (declined is not None or isinstance(short, NoRoom)):
                    break
                raise
            if isinstance(outcome, ResearchReply) and outcome.conversation is not None and (message := put_right(key.provider, outcome)):
                outcome = self._ask_on(key, request, scope, stopped, keep, outcome,
                                       self._providers[key.provider].with_message(outcome.conversation, message), message)
            if isinstance(outcome, ResearchReply):
                self._tell_stopped(stopped)
                return key, outcome
            if isinstance(outcome, NoAnswer):
                declined = outcome
            else:
                paused.append((key, outcome))
        if declined is not None or can_wait:
            self._tell_stopped(stopped)
        if declined is not None:
            raise declined
        if not can_wait:
            self._notices.work_waits(paused, now=self._now())
        raise KeysPaused(min((rest.until for _key, rest in paused), default=None))

    def _tell_stopped(self, stopped: list[tuple[ResearchKey, str]]) -> None:
        """Only once it is known that work goes on without these keys."""
        for key, reason in stopped:
            self._notices.key_stopped(key, reason, now=self._now())

    def _ask_with(self, key: ResearchKey, request: ResearchRequest, scope: AiScope | None, stopped: list[tuple[ResearchKey, str]],
                  keep: Callable[[str, tuple[WebStep, ...]], None], go_on: Callable[[str, ResearchReply], str | None],
                  *, may_end_run: bool) -> ResearchReply | NoAnswer | Unavailable:
        first = self._answered(key, request, scope, stopped, keep, may_end_run=may_end_run)
        if not isinstance(first, ResearchReply) or first.continuation is None \
                or (message := go_on(key.provider, first)) is None:
            return first
        return self._ask_on(key, request, scope, stopped, keep, first,
                            self._providers[key.provider].on_the_whole_web(first.continuation, request, message), message)

    def _ask_on(self, key: ResearchKey, request: ResearchRequest, scope: AiScope | None, stopped: list[tuple[ResearchKey, str]],
                keep: Callable[[str, tuple[WebStep, ...]], None], first: ResearchReply, onward: object, message: str) -> ResearchReply:
        """The answer to one more message, with what the one before it read; that one where none comes."""
        try:
            more = self._answered(key, request.after(first, message), scope, stopped, keep, onward, may_end_run=False)
        except (NoAnswer, NotApproved, TryLater, ResearchStopped):
            return first  # Paid for, and an answer.
        if not isinstance(more, ResearchReply):
            return first
        return replace(more, uses=first.uses + more.uses, searches=first.searches + more.searches, pages={**first.pages, **more.pages},
                       unread={**first.unread, **more.unread}, seen_urls=first.seen_urls | more.seen_urls, steps=first.steps + more.steps)

    def _answered(self, key: ResearchKey, request: ResearchRequest, scope: AiScope | None, stopped: list[tuple[ResearchKey, str]],
                  keep: Callable[[str, tuple[WebStep, ...]], None], continuation: object = None, *, may_end_run: bool) -> ResearchReply | NoAnswer | Unavailable:
        """The reply; NoAnswer when the provider declined the question; or why the key rests. A key the provider turned
        down just now is added to ``stopped``."""
        provider, model = self._providers[key.provider], request.models[key.provider]
        pages: dict[str, str] = {}
        unread: dict[str, str] = {}
        seen: frozenset[str] = frozenset()
        steps: tuple[WebStep, ...] = ()
        uses: tuple[TokenUse, ...] = ()
        searches, given_up = 0, NoAnswer(key.provider, model, refused=False, final=True)
        for number in range(_MAX_CONTINUATIONS + 1):
            try:
                held = self._ledger.hold(key, task=request.task, model=model, amount=request.highest_cost(model), now=self._now(),
                                         scope=scope, continues=continuation is not None, may_end_run=may_end_run and number == 0)
            except (NotApproved, TryLater, ResearchStopped):
                if number:  # Paused without an answer, and paid for.
                    raise given_up from None
                raise
            if isinstance(held, Unavailable):
                if number:
                    raise given_up
                return held
            try:
                reply = provider.ask_model(key, request, continuation=continuation, should_stop=self._should_stop)
            except ProviderError as error:
                self._ledger.settle(held, cost=None if error.billed else cost_usd((), 0), now=self._now())
                if error.kind in ("out_of_credit", "key_refused", "provider_limit"):
                    _LOGGER.warning("AI requests: key %s rests (%s).", key.name, error.kind.replace("_", " "))
                    stopped.append((key, error.kind))
                    return self._ledger.block(key, reason=error.kind, now=self._now(), resets_at=error.resets_at)
                # One that was paid for is asked again as an unanswered question is: counted, and a few times at most.
                if error.kind == "cut_off":
                    raise given_up from None
                if error.kind == "rejected" or error.billed:
                    raise NoAnswer(key.provider, model, refused=False, failed=True, billed=error.billed) from None
                raise TryLater(error.retry_after or _BUSY_FOR) from None
            except BaseException:
                # Stopped or failed midway: the provider may still charge for it.
                self._ledger.settle(held, cost=None, now=self._now())
                raise
            self._ledger.settle(held, cost=cost_usd(reply.uses, reply.searches), now=self._now())
            self._notices.answered(key, now=self._now())
            pages.update(reply.pages)
            unread.update(reply.unread)
            seen |= reply.seen_urls
            steps += reply.steps
            uses += reply.uses
            searches += reply.searches
            if reply.steps:
                try:
                    keep(key.provider, reply.steps)
                except Exception as error:
                    # A record beside the answer, which is paid for.
                    _LOGGER.warning("AI requests: what a call did on the web was not kept (%s).", type(error).__name__)
            if reply.outcome == PAUSED:
                request, continuation = request.after(reply), reply.continuation
                continue
            if reply.outcome == REFUSED:
                return NoAnswer(key.provider, reply.model, refused=True)
            if reply.outcome == CUT:
                raise NoAnswer(key.provider, model, refused=False, final=True, cut_text=reply.cut_text)
            if reply.outcome != ANSWERED:
                raise NoAnswer(key.provider, model, refused=False)
            return replace(reply, uses=uses, searches=searches, pages=pages, unread=unread, seen_urls=seen, steps=steps)
        raise given_up


__all__ = ["KeysPaused", "NoAnswer", "NotApproved", "ResearchCalls", "ResearchStopped", "TryLater"]
