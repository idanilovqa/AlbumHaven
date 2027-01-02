import gc
from threading import Event, Thread

import pytest

from music_app.services import gc_policy
from music_app.services.scan_cache_persistence import ScanCacheReadStopped


def test_freezing_start_up_objects_runs_no_collector_pass_because_requests_are_served_meanwhile():
    passes = []

    def note(phase, info):
        if phase == "start":
            passes.append(info["generation"])

    thresholds = gc.get_threshold()
    gc.collect()
    gc.set_threshold(0)  # no pass by itself: one that runs was asked for
    gc.callbacks.append(note)
    try:
        frozen = gc_policy.freeze_startup_objects()
        assert passes == []
        assert frozen == gc.get_freeze_count() > 0
    finally:
        gc.callbacks.remove(note)
        gc.set_threshold(*thresholds)
        gc.unfreeze()


def test_a_frozen_object_is_skipped_by_full_collections():
    survivor = {"kept": [1, 2, 3]}
    gc.collect()
    try:
        gc_policy.freeze_startup_objects()
        assert gc.get_freeze_count() > 0
        assert all(survivor is not item for item in gc.get_objects())
    finally:
        gc.unfreeze()


def test_no_full_pass_runs_inside_the_block_and_what_it_built_is_frozen_at_its_end():
    full_passes = []

    def note(phase, info):
        if phase == "start" and info["generation"] == 2:
            full_passes.append(info)

    before = gc.get_threshold()
    gc.set_threshold(700, 10, 1)
    gc.callbacks.append(note)
    try:
        built = []
        with gc_policy.without_full_passes():
            with gc_policy.without_full_passes():
                built.append([{"entry": index} for index in range(60_000)])
            assert gc.get_threshold()[2] > 1_000_000, "the inner block's end is not the outer one's"
            built.append([{"entry": index} for index in range(60_000)])
            assert full_passes == []
            assert gc.get_threshold()[:2] == (700, 10), "young objects are collected as always"
        assert full_passes == [], "nor does its end run one"
        assert gc.get_threshold() == (700, 10, 1)
        assert all(built[0] is not item for item in gc.get_objects())
    finally:
        gc.callbacks.remove(note)
        gc.set_threshold(*before)
        gc.unfreeze()


def test_work_that_fails_or_is_stopped_leaves_the_collector_as_it_found_it():
    before, frozen = gc.get_threshold(), gc.get_freeze_count()
    with pytest.raises(ScanCacheReadStopped), gc_policy.without_full_passes():
        raise ScanCacheReadStopped()
    assert gc.get_threshold() == before
    assert gc.get_freeze_count() == frozen


def test_two_threads_whose_work_overlaps_put_the_usual_threshold_back_only_at_the_last_end():
    before = gc.get_threshold()
    first_in, second_in, first_out = Event(), Event(), Event()
    seen = {}

    def first():
        with gc_policy.without_full_passes():
            first_in.set()
            assert second_in.wait(10)
        seen["one still works"] = gc.get_threshold()[2]
        first_out.set()

    def second():
        assert first_in.wait(10)
        with gc_policy.without_full_passes():
            second_in.set()
            assert first_out.wait(10)

    threads = [Thread(target=first), Thread(target=second)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
    finally:
        gc.unfreeze()
    assert seen["one still works"] > 1_000_000
    assert gc.get_threshold() == before
