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
