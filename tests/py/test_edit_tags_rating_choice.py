"""The save task carries the checked rating choice into the structural save's transaction."""
from __future__ import annotations


def test_the_finalizer_writes_the_choice_in_the_save_transaction_before_completing_the_intent(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services import edit_tags_rating_choice

    plan = {"account_id": 3, "library_id": 1, "joins": [{"rating": 8}]}
    applied = []
    monkeypatch.setattr(edit_tags_rating_choice, "apply_in_transaction",
                        lambda connection, value: applied.append((connection, value)))
    options = {"tag_edit_intent_id": "", "rating_choice": plan}
    finalizer = routes._TagEditIntentFinalizer.from_save_options({}, options)

    assert "rating_choice" not in options, "the choice leaked into the persistence options"
    finalizer.before_commit("the save's connection")
    assert applied == [("the save's connection", plan)]


def test_a_save_without_a_choice_writes_no_rating():
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services.edit_tags_rating_choice import apply_in_transaction

    finalizer = routes._TagEditIntentFinalizer.from_save_options({}, {"tag_edit_intent_id": ""})
    assert finalizer.before_commit(object()) is None
    assert apply_in_transaction(object(), None) == []
