"""Garbage-collector pauses in the Edit Tags save-timings line (diagnostics only, FTC-TAGS-031P)."""
from __future__ import annotations

import gc
import sys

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


def _work_of_one_collection(hook, objects: int) -> tuple[int, list[str]]:
    """The bytecode steps and the C functions one start and stop of ``hook`` take while ``objects`` more are tracked."""
    held = [[i] for i in range(objects)]
    here = sys._getframe().f_code
    steps = 0
    c_calls: list[str] = []

    def count_step(frame, event, _arg):
        nonlocal steps
        frame.f_trace_opcodes = True
        steps += event == "opcode"
        return count_step

    def note_c_call(frame, event, arg):
        if event == "c_call" and frame.f_code is not here:
            c_calls.append(arg.__name__)

    tracer, profiler, collecting = sys.gettrace(), sys.getprofile(), gc.isenabled()
    gc.disable()
    sys.setprofile(note_c_call)
    sys.settrace(count_step)
    try:
        hook("start", {"generation": 2})
        hook("stop", {"generation": 2})
    finally:
        sys.settrace(tracer)
        sys.setprofile(profiler)
        if collecting:
            gc.enable()
    del held
    return steps, c_calls


def test_the_hook_does_constant_work_per_collection():
    """It reads the clock twice and adds into fixed slots, whatever the number of objects."""
    small = _work_of_one_collection(edit_tag_timings._observe_gc_pause, 10)
    large = _work_of_one_collection(edit_tag_timings._observe_gc_pause, 50_000)
    assert small[0] > 0
    assert large == small
    # A walk inside a C function is one step however long it is: only the clock may be called.
    assert small[1] == ["perf_counter", "perf_counter"]
    assert len(edit_tag_timings._GC_TOTALS) == 3 and len(edit_tag_timings._GC_STARTED) == 1


def test_the_count_sees_a_hook_that_walks_the_objects():
    def walks_in_python(_phase, _info):
        for _ in gc.get_objects():
            pass

    def walks_in_c(_phase, _info):
        len(gc.get_objects())

    small, large = (_work_of_one_collection(walks_in_python, objects)[0] for objects in (10, 5_000))
    assert large > small + 5_000
    assert "get_objects" in _work_of_one_collection(walks_in_c, 10)[1]
