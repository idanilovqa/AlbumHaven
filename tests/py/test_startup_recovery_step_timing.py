"""Start-up recovery says how long each of its steps took (numbers only), on its own thread."""

from __future__ import annotations

import logging
import re
import threading
from types import SimpleNamespace

import music_app
from music_app.services import state as state_module

_STEP = re.compile(r"^Startup recovery step=(\S+) elapsed_ms=(\d+)(?: (\w+)=(\d+))?$")


def _runtime():
    return SimpleNamespace(config={}, logger=logging.getLogger("music_app.test-recovery-steps"), library_state={})


def _step_lines(caplog):
    return [_STEP.match(record.getMessage()).groups()[::2] + (_STEP.match(record.getMessage()).group(4),)
            for record in caplog.records if record.getMessage().startswith("Startup recovery step=")]


def test_each_recovery_step_logs_its_own_time_and_its_count(monkeypatch, caplog):
    runtime = _runtime()
    monkeypatch.setattr(
        "music_app.services.tag_edit_recovery.reconcile_unfinished_tag_edit_intents_on_startup",
        lambda app: {"completed": 2, "rolled_back": 1, "reconciled_external": 0, "failed": 1},
    )
    monkeypatch.setattr(state_module, "_migrate_startup_album_exclusions", lambda app: None)
    adapter = SimpleNamespace(
        load_lost_text_candidate_entries=lambda: {f"track-{index}": {} for index in range(113)},
        persist_targeted_inventory_mutation=lambda **_options: None,
    )
    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda config: adapter)
    monkeypatch.setattr("music_app.services.metadata.repair_stored_entry_without_read", lambda entry: None)

    with caplog.at_level(logging.INFO):
        state_module.recover_runtime_library_persistence_on_startup(runtime)

    assert _step_lines(caplog) == [
        ("tag-edit-intents", "intents", "4"),
        ("album-exclusions", None, None),
        ("lost-text-credits", "candidates", "113"),
    ]
    assert all(record.levelno == logging.INFO for record in caplog.records)


def test_a_failed_credit_repair_still_logs_its_step(monkeypatch, caplog):
    runtime = _runtime()
    monkeypatch.setattr(
        "music_app.services.tag_edit_recovery.reconcile_unfinished_tag_edit_intents_on_startup", lambda app: None,
    )
    monkeypatch.setattr(state_module, "_migrate_startup_album_exclusions", lambda app: None)

    def failing_repair(app, seen=None):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(state_module, "repair_lost_text_credits_on_startup", failing_repair)

    with caplog.at_level(logging.INFO):
        state_module.recover_runtime_library_persistence_on_startup(runtime)

    assert _step_lines(caplog) == [
        ("tag-edit-intents", "intents", "0"),
        ("album-exclusions", None, None),
        ("lost-text-credits", "candidates", "0"),
    ]


def test_the_warm_up_thread_logs_its_own_start_before_recovery(caplog):
    runtime = SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://recovery-step-timing.invalid/album_haven"},
        logger=logging.getLogger("music_app.test-recovery-steps"), library_state={},
    )
    recovered_on = []

    recovered = threading.Event()

    def recover(_runtime):
        recovered_on.append(threading.current_thread().name)
        recovered.set()

    with caplog.at_level(logging.INFO):
        handle = music_app._start_library_warmup(
            runtime, lambda _runtime: True, lambda *_args, **_options: None, lambda *_args, **_options: None,
            lambda _database_url: None, recover_persistence=recover,
        )
        assert recovered.wait(30)
        handle.request_stop()
        handle._worker.join(30)

    assert not handle._worker.is_alive()
    stages = [(record.getMessage().split("stage=")[1].split(" ")[0], record.threadName)
              for record in caplog.records if record.getMessage().startswith("Startup timing stage=")]
    warm_up = [stage for stage, thread in stages if thread == recovered_on[0]]
    assert warm_up[:2] == ["warmup-started", "warmup-recovery"]
