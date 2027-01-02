"""Stand-ins for the paid parts of album research: nothing here reaches a provider or a web page."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from music_app.services.ai_runs import NotApproved
from music_app.services.album_research_ledger_postgres import CAPPED, Held, Unavailable
from music_app.services.album_research_providers import ANSWERED, ResearchReply, WebStep

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
KEYS = {"ALBUM_HAVEN_CLAUDE_API_KEY_1": "claude-one", "ALBUM_HAVEN_CLAUDE_API_KEY_2": "claude-two",
        "ALBUM_HAVEN_OPENAI_API_KEY_1": "openai-one"}
MODELS = {"claude": "claude-opus-5-6", "openai": "gpt-6.2-sol"}


def reply(answer=None, *, outcome=ANSWERED, model="claude-opus-5-6", pages=None, unread=None, seen=(), continuation=None, conversation=None, uses=(), searches=0, queries=(), steps=(), cut_text=None):
    pages = pages or {}
    return ResearchReply(outcome=outcome, model=model, answer=answer, pages=pages, unread=unread or {}, uses=tuple(uses), searches=searches, steps=(*(WebStep(query=query) for query in queries), *steps),
                         seen_urls=frozenset(seen) | frozenset(pages), continuation=continuation, conversation=conversation, cut_text=cut_text)


class FakeProvider:
    """Answers with ``script`` in order: a reply, an exception to raise, or a function of the request."""

    def __init__(self, *script):
        self.script = list(script)
        self.asked = []

    def ask_model(self, key, request, *, continuation=None, should_stop=lambda: False):
        self.asked.append((key.name, request, continuation))
        step = self.script.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step(request) if callable(step) else step

    def on_the_whole_web(self, continuation, _request, message):
        return continuation, message

    def with_message(self, conversation, message):
        return conversation, message


class FakeLedger:
    """The ledger's rules in memory: ``room`` is what each key may still hold."""

    def __init__(self, room=None):
        self.room = {name: Decimal(value) for name, value in (room or {}).items()}
        self.settled, self.continued, self.scopes, self.not_approved = [], [], [], False
        self.blocked = {}
        self.resets_at = None
        self.open = {}

    def hold(self, key, *, task, model, amount, now, scope=None, continues=False, may_end_run=True):
        self.continued.append(continues)
        self.scopes.append(scope)
        if self.not_approved:
            raise NotApproved("fixture")
        if key.name in self.blocked:
            return Unavailable(self.blocked[key.name], now + timedelta(hours=24), self.resets_at)
        if amount > self.room.get(key.name, Decimal(200)):
            return Unavailable(CAPPED, datetime(2027, 1, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc))
        self.open[len(self.open) + 1] = (key.name, amount)
        return Held(len(self.open))

    def settle(self, held, *, cost, now):
        name, amount = self.open[held.call_id]
        self.settled.append((name, amount if cost is None else cost, cost is None))

    def block(self, key, *, reason, now, resets_at=None):
        self.blocked[key.name], self.resets_at = reason, resets_at
        return Unavailable(reason, now + timedelta(hours=24), resets_at)


class FakeNotices:
    """What the admins would be told, in order."""

    def __init__(self):
        self.told = []

    def key_stopped(self, key, reason, *, now):
        self.told.append(("stopped", key.name, reason))

    def work_waits(self, paused, *, now):
        self.told.append(("waits", *((key.name, rest.reason) for key, rest in paused)))

    def answered(self, key, *, now):
        self.told.append(("answered", key.name))


class Copies:
    """``AlbumPageCopyStore`` in memory."""

    def __init__(self, kept=()):
        self.kept = {url: {"url": url, "page_hash": "", "answer": None, "model": "claude"} for url in kept}

    def copies(self, *, library_id, album_key):
        return list(self.kept.values())

    def keep(self, *, library_id, album_key, now, **copy):
        self.kept[copy["url"]] = copy
