"""Garbage-collector pauses in the Edit Tags save-timings line (diagnostics only, FTC-TAGS-031P)."""
from __future__ import annotations

import gc
import time

from music_app.services import edit_tag_timings
from music_app.services.edit_tag_timings import (
    EditTagTimingRecorder,
    collect_persistence_stages,
    persistence_stage,
    register_gc_pause_observer,
)


def test_a_full_collection_inside_a_phase_and_a_commit_stage_is_reported():
    recorder = EditTagTimingRecorder("gc-op")
    garbage = [[i] for i in range(20000)]  # something for the pass to walk
    with collect_persistence_stages() as stages:
        with recorder.measure("intent_prepare"):
            with persistence_stage("duplicate_results.build"):
                gc.collect(2)
    recorder.record_postgres_commit_stages(stages)
    report = recorder.gc_pause_report()
    assert report["gen2_passes"] >= 1 and report["gen2"] > 0
    assert report["steps"]["intent_prepare"]["gen2_passes"] >= 1
    assert report["steps"]["postgres_commit.duplicate_results.build"]["ms"] > 0
    assert "gc.duplicate_results.build" not in recorder.snapshot()["postgres_commit_stages_ms"]
    del garbage


def test_a_save_without_a_collection_reports_nothing():
    recorder = EditTagTimingRecorder("quiet-op")
    gc.disable()
    try:
        with recorder.measure("media_writes"):
            pass
        assert recorder.gc_pause_report() == {}
    finally:
        gc.enable()


def test_the_hook_is_registered_once():
    EditTagTimingRecorder("a")
    EditTagTimingRecorder("b")
    register_gc_pause_observer()
    assert gc.callbacks.count(edit_tag_timings._observe_gc_pause) == 1


def test_the_hook_does_constant_work_per_collection():
    """It reads the clock twice and adds into fixed slots: its cost does not follow the object count."""
    def hook_cost(objects: int) -> float:
        held = [[i] for i in range(objects)]
        edit_tag_timings._observe_gc_pause("start", {"generation": 2})
        start = time.perf_counter()
        for _ in range(2000):
            edit_tag_timings._observe_gc_pause("stop", {"generation": 2})
        cost = time.perf_counter() - start
        del held
        return cost

    small, large = hook_cost(10), hook_cost(300_000)
    assert large < small * 5 + 0.005
    assert len(edit_tag_timings._GC_TOTALS) == 3 and len(edit_tag_timings._GC_STARTED) == 1
