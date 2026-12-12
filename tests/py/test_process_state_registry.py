from __future__ import annotations

import pytest

from music_app.services import process_state_registry
from music_app.services.process_state_registry import (
    register_process_state,
    registered_process_state,
    reset_process_state,
)


@pytest.fixture(autouse=True)
def _empty_registry(monkeypatch):
    monkeypatch.setattr(process_state_registry, "_RESETS", {})


def test_a_name_registers_once():
    first = []
    register_process_state("owner.cache", first.clear)
    register_process_state("owner.cache", first.clear)

    with pytest.raises(ValueError, match="'owner.cache' is already registered"):
        register_process_state("owner.cache", [].clear)
    assert registered_process_state() == ("owner.cache",)


def test_every_reset_runs_and_the_failures_are_raised_together():
    calls = []

    def failing(name):
        def reset():
            calls.append(name)
            raise RuntimeError(name)
        return reset

    register_process_state("first", failing("first"))
    register_process_state("second", lambda: calls.append("second"))
    register_process_state("third", failing("third"))

    with pytest.raises(RuntimeError, match="Process state reset failed for: first, third") as raised:
        reset_process_state()
    assert calls == ["first", "second", "third"]
    assert str(raised.value.__cause__) == "first"


def test_reset_returns_the_names_in_registration_order():
    register_process_state("b", lambda: None)
    register_process_state("a", lambda: None)

    assert reset_process_state() == ("b", "a")


def test_a_cancelled_timer_never_runs_and_a_fired_one_leaves_the_set():
    import threading

    from music_app.services.process_state_registry import cancel_timers, start_timer

    ran = threading.Event()
    start_timer(0.0, ran.set).join(5)
    assert ran.is_set()
    assert process_state_registry._TIMERS == set()

    late = threading.Event()
    start_timer(30.0, late.set)
    assert cancel_timers(timeout=5) == 1
    assert not late.is_set()
    assert process_state_registry._TIMERS == set()

