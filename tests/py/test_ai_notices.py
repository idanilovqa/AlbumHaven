"""The words of the AI notices, and that a notice never stops the work it is about."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from music_app.services.ai_notices import AiNotices, notice_text
from music_app.services.album_research_keys import ResearchKey
from tests.py.album_research_fakes import KEYS, NOW

JANUARY = datetime(2027, 1, 1, tzinfo=timezone.utc)
WAITING = [{"count": 1312, "one": "album search", "many": "album searches"}, {"count": 1, "one": "cover check", "many": "cover checks"}]


def _notice(reason, key_name=None, resets_at=None, waits=True, waiting=WAITING):
    return {"reason": reason, "key_name": key_name, "provider": "claude", "resets_at": resets_at, "work_waits": waits, "waiting": waiting}


@pytest.mark.parametrize("notice, text", [
    (_notice("capped", resets_at=JANUARY), "Claude has reached this month's limit. It resets on 2027-01-01 00:00 UTC."
     " 1,312 album searches and 1 cover check will continue then."),
    (_notice("capped", resets_at=JANUARY, waiting=[]), "Claude has reached this month's limit. It resets on 2027-01-01 00:00 UTC."),
    (_notice("provider_limit"), "Claude has reached the spending limit set at Anthropic. Anthropic did not say when it resets."
     " The app tries again every day. 1,312 album searches and 1 cover check will continue then."),
    (_notice("out_of_credit", "claude:2"), "Claude's second API key is out of credit. Add credit in the Anthropic console."
     " 1,312 album searches and 1 cover check wait for it."),
    (_notice("key_refused", "claude:1", waits=False, waiting=[]), "Anthropic refuses Claude's first API key. Check it in the"
     " Anthropic console and in this server's settings. The other AI work goes on."),
    ({**_notice("out_of_credit", "openai:1", waiting=[]), "provider": "openai"},
     "OpenAI's API key is out of credit. Add credit in the OpenAI console."),
])
def test_each_cause_has_its_own_words(notice, text):
    assert notice_text(notice) == text


def test_a_notice_that_cannot_be_stored_does_not_stop_the_work(caplog):
    def broken(_url):
        raise RuntimeError("private detail")
    notices, key = AiNotices(KEYS, connect=broken), ResearchKey("claude", 1, "secret-value")

    notices.key_stopped(key, "key_refused", now=NOW)
    notices.answered(key, now=NOW)

    assert "RuntimeError" in caplog.text and "private" not in caplog.text and "secret-value" not in caplog.text


def test_without_a_key_there_is_nothing_to_tell_and_nothing_is_read():
    assert AiNotices({}, connect=None).open(1, now=NOW) == []


# --- The status route's part: an admin gets the open notices, and a fault in the code is never swallowed ---

def _status_notices(monkeypatch, *, allowed=True, opens=lambda account_id, now: [{"key": "k", "account": account_id, "aware": now.tzinfo is not None}]):
    from types import SimpleNamespace

    from music_app.routes import api_read_asgi_routes as routes

    monkeypatch.setattr(routes, "allowed_actions_for_request", lambda _request, actions: SimpleNamespace(as_payload=lambda: dict.fromkeys(actions, allowed)))
    monkeypatch.setattr(routes, "_app_config", lambda _request: {})
    monkeypatch.setattr(routes, "AiNotices", lambda _config: SimpleNamespace(open=lambda account_id, *, now: opens(account_id, now)))
    return routes._ai_notices(SimpleNamespace(state=SimpleNamespace(current_actor=SimpleNamespace(account_id=7))))


def test_the_status_gives_an_admin_the_open_notices_as_of_now(monkeypatch):
    assert _status_notices(monkeypatch) == [{"key": "k", "account": 7, "aware": True}]
    assert _status_notices(monkeypatch, allowed=False) == []


def test_the_status_goes_on_without_notices_only_when_the_database_cannot_be_read(monkeypatch):
    import psycopg

    def unreadable(_account_id, _now):
        raise psycopg.OperationalError("down")

    def broken(_account_id, _now):
        raise NameError("a fault in the code")

    assert _status_notices(monkeypatch, opens=unreadable) == []
    with pytest.raises(NameError):
        _status_notices(monkeypatch, opens=broken)


def test_a_server_without_a_database_has_no_notices_and_keeps_its_status():
    assert AiNotices({**KEYS, "ALBUM_HAVEN_APP_DATABASE_URL": " "}).open(1, now=NOW) == []
