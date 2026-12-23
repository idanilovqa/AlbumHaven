"""The save task carries the checked rating choice into the structural save's transaction."""
from __future__ import annotations


def test_the_finalizer_writes_the_choice_after_the_inventory_lock_and_confirms_the_join_at_commit(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services import edit_tags_rating_choice
    from music_app.services.scan_cache_persistence import SaveTransactionHook

    plan = {"account_id": 3, "library_id": 1, "joins": [{"rating": 8}]}
    steps = []
    monkeypatch.setattr(edit_tags_rating_choice, "hold_in_transaction",
                        lambda connection, value: steps.append(("hold", connection, value)) or ["record"])
    monkeypatch.setattr(edit_tags_rating_choice, "confirm_in_transaction",
                        lambda connection, value, written: steps.append(("confirm", connection, written)))
    options = {"tag_edit_intent_id": "", "rating_choice": plan}
    finalizer = routes._TagEditIntentFinalizer.from_save_options({}, options)

    assert "rating_choice" not in options, "the choice leaked into the persistence options"
    assert isinstance(finalizer.before_commit, SaveTransactionHook)
    finalizer.before_commit.after_inventory_lock("the save's connection")
    finalizer.before_commit("the save's connection")
    assert steps == [("hold", "the save's connection", plan), ("confirm", "the save's connection", ["record"])]


def test_a_save_without_a_choice_writes_no_rating():
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services.scan_cache_persistence import SaveTransactionHook

    finalizer = routes._TagEditIntentFinalizer.from_save_options({}, {"tag_edit_intent_id": ""})
    assert not isinstance(finalizer.before_commit, SaveTransactionHook)
    assert finalizer.before_commit(object()) is None


def test_a_join_whose_ratings_changed_is_left_alone_at_commit_even_when_it_was_not_made():
    from music_app.services.edit_tags_rating_choice import confirm_in_transaction

    class Untouched:
        def execute(self, *_args, **_kwargs):
            raise AssertionError("a join with no choice written was read or put back")

    confirm_in_transaction(Untouched(), {"account_id": 3, "library_id": 1, "joins": [{"rating": 8}]}, [None])
