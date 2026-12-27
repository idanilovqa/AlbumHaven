import gc

from music_app.services import gc_policy


def test_freezing_start_up_objects_collects_first_then_moves_every_survivor_out_of_later_passes(monkeypatch):
    calls = []
    monkeypatch.setattr(gc_policy.gc, "collect", lambda: calls.append("collect") or 0)
    monkeypatch.setattr(gc_policy.gc, "freeze", lambda: calls.append("freeze"))
    monkeypatch.setattr(gc_policy.gc, "get_freeze_count", lambda: 1234)

    assert gc_policy.freeze_startup_objects() == 1234
    assert calls == ["collect", "freeze"]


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


def test_the_usual_passes_come_back_when_the_work_fails():
    before = gc.get_threshold()
    try:
        with gc_policy.without_full_passes():
            raise RuntimeError("the read failed")
    except RuntimeError:
        pass
    finally:
        gc.unfreeze()
    assert gc.get_threshold() == before
