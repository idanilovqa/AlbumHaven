"""The catalogue refresh's rules that need no database: which answers pause it, for whom, and how the web process
stays out of the way of its requests."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from music_app.services import lastfm_catalogue_refresh as refresh
from music_app.services import lastfm_catalogue_store as store
from music_app.services.lastfm import LastfmError

_WEB = {"ALBUM_HAVEN_BACKGROUND_MODE": "inprocess", "LASTFM_API_KEY": "key", "LASTFM_API_SECRET": "secret"}


@pytest.fixture(autouse=True)
def _mode_from_config(monkeypatch):
    monkeypatch.delenv("ALBUM_HAVEN_BACKGROUND_MODE", raising=False)


@pytest.mark.parametrize("error, pause", [
    (LastfmError("Invalid API key", code=10), ("refused", 3600, 86400)),
    (LastfmError("Suspended API key", code=26), ("refused", 3600, 86400)),
    (LastfmError("Pro Required", code=33), ("refused", 3600, 86400)),
    (LastfmError("not configured", error_kind="configuration_error", retryable=True), ("refused", 3600, 86400)),
    (LastfmError("Rate limit exceeded", code=29, retry_after_seconds=5), ("limited", 60, 3600)),
    (LastfmError("Rate limit exceeded", code=29, retry_after_seconds=99999), ("limited", 3600, 3600)),
    (LastfmError("Try again", code=16, retryable=True), None),
    (LastfmError("Network error", retryable=True, error_kind="network_error"), None),
])
def test_only_answers_about_the_key_or_the_pace_pause_the_catalogue(error, pause):
    assert refresh._pause_for(error) == pause


def test_a_pause_holds_for_the_credentials_it_was_given_for():
    hold = {"waiting": True, "credentials_hash": refresh._credentials_hash(_WEB)}
    assert refresh._is_held(hold, _WEB)
    assert not refresh._is_held(hold, {**_WEB, "LASTFM_API_KEY": "other"})
    assert not refresh._is_held({**hold, "waiting": False}, _WEB) and not refresh._is_held(None, _WEB)
    assert "key" not in hold["credentials_hash"] and len(hold["credentials_hash"]) == 64


class _Clock:
    def __init__(self, monkeypatch, idle):
        self.now, self.idle, self.waits = 1000.0, list(idle), []
        monkeypatch.setattr(refresh, "time", SimpleNamespace(monotonic=lambda: self.now))
        monkeypatch.setattr(refresh.foreground_requests, "idle_seconds",
                            lambda: self.idle.pop(0) if len(self.idle) > 1 else self.idle[0])

    def wait(self, seconds):
        self.waits.append(seconds)
        self.now += seconds
        return False


def _run(clock, config):
    context = SimpleNamespace(config=config, wait=clock.wait, checkpoint=lambda: None, logger=logging.getLogger("test"))
    connection = SimpleNamespace(commit=lambda: None)
    refresh._wait_for_quiet(context, connection)


def test_the_web_process_waits_until_it_has_been_quiet(monkeypatch):
    clock = _Clock(monkeypatch, [0.0, 1.0, 3.5])
    _run(clock, _WEB)
    assert clock.waits == [3.0, 2.0]


def test_the_web_process_gives_up_under_steady_use_and_a_worker_never_waits(monkeypatch):
    clock = _Clock(monkeypatch, [0.0])
    with pytest.raises(refresh.RefreshPaused) as paused:
        _run(clock, _WEB)
    assert sum(clock.waits) == refresh.WEB_LONGEST_WAIT_SECONDS and not paused.value.refused
    del clock.waits[:]
    _run(clock, {**_WEB, "ALBUM_HAVEN_BACKGROUND_MODE": "worker"})
    assert clock.waits == []


def test_pages_in_the_web_process_come_late_and_far_apart(monkeypatch):
    clock = _Clock(monkeypatch, [60.0])
    monkeypatch.setattr(refresh, "_process_started", clock.now)
    monkeypatch.setattr(refresh, "_last_web_page", None)
    ran = []
    for passed in (0, refresh.WEB_START_SECONDS - 1, 1, refresh.WEB_PAGE_GAP_SECONDS - 1, 1):
        clock.now += passed
        ran.append(refresh._web_page_may_run())
    assert ran == [False, False, True, False, True]


def test_the_web_process_queues_its_first_run_for_later(monkeypatch):
    import music_app.worker as worker

    queued = []
    monkeypatch.setattr(worker, "enqueue", lambda _config, kind, **options: queued.append((kind, options)))
    refresh.start_web_catalogue_schedule({"LASTFM_API_ENABLED": True, "LASTFM_API_KEY": "key"})
    refresh.start_web_catalogue_schedule({"LASTFM_API_ENABLED": True, "LASTFM_API_KEY": ""})
    assert queued == [(refresh.SCHEDULE_JOB_KIND, {"dedupe_key": "all", "delay_seconds": refresh.WEB_START_SECONDS})]


def test_genre_spellings_join_by_their_letters_and_the_heaviest_spelling_stands_for_them():
    tags = [("rock", 100), ("Hip Hop", 60), ("hip-hop", 50), ("post-rock", 40), ("Электроника", 30), ("hiphop", 5), ("!", 1)]
    assert store.join_spellings(tags, 3) == ["Hip Hop", "rock", "post-rock"]
    assert "Электроника" in store.join_spellings(tags, 9)


def test_a_genre_with_a_shortened_word_is_the_same_genre_and_another_word_is_not():
    tags = [("Progressive Rock", 50), ("alternative metal", 40), ("prog-rock", 30), ("black metal", 20),
            ("blackened metal", 19), ("Alt. Metal", 15), ("progressive", 9), ("prog", 8)]

    assert store.join_spellings(tags, 9) == [
        "Progressive Rock", "alternative metal", "black metal", "blackened metal", "progressive", "prog"]
    assert store.join_spellings([("prog rock", 60), ("alternative metal", 70), ("progressive rock", 30)], 1) == ["prog rock"]


@pytest.mark.parametrize("longer, name, held", [
    ("Singer & Friends", "Singer", True), ("The Singer Band", "Singer", True),
    ("Singer", "Singer", False), ("The Singer", "Singer", False), ("Singers", "Singer", False), ("Other", "Singer", False),
])
def test_a_fuller_name_holds_the_shorter_one_as_whole_words(longer, name, held):
    assert store.holds_name(longer, name) is held
