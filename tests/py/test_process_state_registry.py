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
