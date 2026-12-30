"""A database that is busy or away is waited for where answers are paid for: no reply is lost and no work stops for good."""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal

import pytest
from psycopg.errors import AdminShutdown, ConnectionTimeout, DeadlockDetected

from music_app.services.album_research_calls import ResearchCalls
from music_app.services.album_research_keys import TokenUse
from music_app.services.album_research_ledger_postgres import ResearchLedger
from music_app.services.album_research_providers import ResearchRequest
from music_app.services.waited_connections import once_more, waited_connection, write_kept
from tests.py.album_research_fakes import KEYS, MODELS, NOW, FakeNotices, FakeProvider, reply

CONFIG = {**KEYS, "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}


class Database:
    """Connections as they come: ``refusals`` cannot be had, and the statements after them meet ``errors`` in turn."""

    def __init__(self, refusals=0, errors=()):
        self.refusals, self.errors, self.asked, self.kept = refusals, list(errors), 0, []

    @contextmanager
    def connect(self, _url, *, workload="background"):
        assert workload == "background"
        self.asked += 1
        if self.refusals:
            self.refusals -= 1
            raise ConnectionTimeout()
        yield self

    @contextmanager
    def transaction(self):
        before = list(self.kept)
        try:
            yield
        except BaseException:
            self.kept = before
            raise

    def execute(self, sql, params):
        self.kept.append((sql, params))
        if self.errors:
            raise self.errors.pop(0)


def test_a_connection_is_waited_for_ever_longer_until_there_is_one():
    database, waited = Database(refusals=7), []
    connect = waited_connection(wait=waited.append, should_stop=lambda: False, connect=database.connect)

    with connect("url") as connection:
        assert connection is database

    assert waited == [2, 4, 8, 16, 32, 60, 60] and database.asked == 8


def test_an_app_that_stops_waits_for_no_connection():
    database, waited = Database(refusals=9), []
    connect = waited_connection(wait=waited.append, should_stop=lambda: bool(waited), connect=database.connect)

    with pytest.raises(ConnectionTimeout), connect("url"):
        pass
    assert database.asked == 2


def test_what_fails_inside_a_connection_is_not_taken_for_a_missing_one():
    database, waited = Database(), []
    connect = waited_connection(wait=waited.append, should_stop=lambda: False, connect=database.connect)

    with pytest.raises(AdminShutdown), connect("url"):
        raise AdminShutdown()
    assert not waited and database.asked == 1


@pytest.mark.parametrize("error", [DeadlockDetected, AdminShutdown])
def test_a_write_the_database_broke_off_is_made_whole_once_more_and_no_more(error):
    statements = [("first", {}), ("second", {})]
    database = Database(errors=[error()])
    write_kept(database.connect, "url", statements)
    assert database.kept == statements and database.asked == 2

    broken = Database(errors=[error(), error()])
    with pytest.raises(error):
        write_kept(broken.connect, "url", statements)
    assert broken.asked == 2 and not broken.kept


def test_without_a_connection_only_a_caller_that_waits_tries_again():
    """A request's own page must not wait: its ``connect`` says at once that there is none."""
    database = Database(refusals=1)
    with pytest.raises(ConnectionTimeout):
        once_more(database.connect, "url", lambda _connection: None)
    assert database.asked == 1


def test_a_paid_reply_outlives_a_database_that_is_away_when_its_cost_is_written():
    database, waited = Database(), []

    def answers(_request):
        database.refusals, database.errors = 3, [AdminShutdown()]
        return reply({"a": 1}, uses=[TokenUse("claude-opus-5-6", input=100_000, output=2_000)])
    ledger = ResearchLedger(CONFIG, connect=waited_connection(wait=waited.append, should_stop=lambda: False, connect=database.connect))
    ledger.hold = lambda *_args, **_options: type("Held", (), {"call_id": 7})()
    claude = FakeProvider(answers)
    calls = ResearchCalls(CONFIG, ledger=ledger, now=lambda: NOW, notices=FakeNotices(), providers={"claude": claude, "openai": FakeProvider()})

    _key, answered = calls.ask_providers(ResearchRequest(task="album_search", models=MODELS, instructions="Find it.", question="Amber Cedar", schema={"type": "object"}))

    assert answered.answer == {"a": 1} and len(claude.asked) == 1 and waited == [2, 4, 8]
    (_sql, settled), = database.kept
    assert (settled["call_id"], settled["cost"]) == (7, Decimal("0.44"))
