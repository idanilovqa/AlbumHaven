"""The save task carries the checked rating choice into the structural save's transaction."""
from __future__ import annotations

from types import SimpleNamespace

import pytest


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


def _route_check(monkeypatch, read, may_ask=True):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services import stray_fold_decision

    from music_app.services import edit_tags_rating_choice

    reads, warnings = [], []
    monkeypatch.setattr(edit_tags_rating_choice, "save_may_ask", lambda config, **_options: may_ask)
    monkeypatch.setattr(stray_fold_decision, "save_entries", lambda config, updates: reads.append(dict(updates)) or read())
    logger = type("Logger", (), {"warning": lambda self, *args, **kwargs: warnings.append((args, kwargs))})()
    return routes._edit_tags_rating_check({}, {}, 3, None, logger), reads, warnings


@pytest.mark.parametrize("values", [
    {"exception_type": "Custom Collection", "custom_collection_name": "Mix"},
    {"title": "New Title", "genre": "Folk", "track_number": "2", "disc_number": "1"},
    {},
], ids=["exception", "in-album fields", "nothing"])
def test_a_save_that_cannot_move_a_track_to_another_album_asks_the_database_nothing(monkeypatch, values):
    check, reads, _warnings = _route_check(monkeypatch, lambda: pytest.fail("read"))

    assert check({"/music/a.flac": values}) is None
    assert reads == []


def test_a_save_that_empties_no_album_this_account_rates_reads_no_entries(monkeypatch):
    check, reads, warnings = _route_check(monkeypatch, lambda: pytest.fail("read"), may_ask=False)

    assert check({"/music/a.flac": {"album": "Other Album"}}) is None
    assert (reads, warnings) == ([], [])


def _check_after_validation(monkeypatch, validated, edited=("/music/a.flac",), may_ask=False):
    """The save's own order: its validation, then its rating check. (answer, what the short read was asked, whole
    reads)."""
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services import edit_tags_rating_choice, stray_fold_decision

    asked, read = [], []
    monkeypatch.setattr(edit_tags_rating_choice, "save_may_ask",
                        lambda config, **options: asked.append(options) or may_ask)
    monkeypatch.setattr(stray_fold_decision, "save_entries", lambda config, updates: read.append(set(updates)))
    options = {"prevalidate_structural_tag_edit": lambda **_options: validated}
    check = routes._edit_tags_rating_check({}, {}, 3, None, None, routes._keep_validated_destinations(options))
    options["prevalidate_structural_tag_edit"](changed_paths=set(edited))
    return check({"/music/a.flac": {"album": "Other Album"}}), asked, read


def test_the_question_is_asked_of_the_destinations_the_saves_validation_worked_out(monkeypatch):
    destinations = [("some band::other album", "Other Album")]

    answer, asked, read = _check_after_validation(monkeypatch, destinations)

    assert answer is None
    assert asked == [{"account_id": 3, "paths": {"/music/a.flac"}, "destinations": destinations}]
    assert read == [], "the entries were read again"


@pytest.mark.parametrize("validated, edited", [
    (None, ("/music/a.flac",)), ([("key", "Title")], ("/music/b.flac",)),
], ids=["no destination worked out", "other files validated"])
def test_a_save_whose_validation_names_no_destination_for_its_files_is_asked_as_before(monkeypatch, validated, edited):
    answer, asked, read = _check_after_validation(monkeypatch, validated, edited, may_ask=True)

    assert answer is None
    assert [options["destinations"] for options in asked] == [None]
    assert read == [{"/music/a.flac"}], "the whole question was skipped"


def test_a_save_without_a_validation_keeps_none():
    from music_app.routes import api_wave_a_asgi_routes as routes

    options = {"prevalidate_structural_tag_edit": None}
    assert routes._keep_validated_destinations(options)({"/music/a.flac"}) is None
    assert options == {"prevalidate_structural_tag_edit": None}


def test_a_rating_question_that_cannot_be_read_never_fails_the_save(monkeypatch):
    """As a failed fold read: the save goes on, and the join carries ratings as it always has."""
    def unreachable():
        raise OSError("database unreachable")

    check, reads, warnings = _route_check(monkeypatch, unreachable)

    assert check({"/music/a.flac": {"album": "Other Album"}}) is None
    assert len(reads) == 1
    assert len(warnings) == 1 and "OSError" in warnings[0][0] and "exc_info" not in warnings[0][1]


class _Ratings:
    def __init__(self):
        self.calls = []

    def write(self, ratings, connection=None):
        self.calls.append((dict(ratings), connection))


def _finalizer_with_ratings(monkeypatch, intent_id=""):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services import edit_tags_album_rating

    writer = _Ratings()
    monkeypatch.setattr(edit_tags_album_rating, "AlbumRatingWriter", lambda config, account_id: writer)
    options = {"tag_edit_intent_id": intent_id, "album_ratings": {"account_id": 3, "ratings": {"/a.mp3": 8}}}
    finalizer = routes._TagEditIntentFinalizer.from_save_options({}, options)
    assert "album_ratings" not in options
    return finalizer, writer


def test_the_save_task_writes_the_typed_rating_in_its_own_transaction_last(monkeypatch):
    finalizer, writer = _finalizer_with_ratings(monkeypatch)

    finalizer.before_commit("the save's connection")

    assert writer.calls == [({"/a.mp3": 8}, "the save's connection")]


def test_a_save_task_completed_outside_a_transaction_still_writes_the_typed_rating_once(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes

    monkeypatch.setattr(routes, "PostgresTagEditIntentRepository", lambda config: SimpleNamespace(
        complete=lambda *_args, **_kwargs: None, complete_in_transaction=lambda *_args, **_kwargs: None))
    finalizer, writer = _finalizer_with_ratings(monkeypatch, intent_id="intent-1")

    finalizer.complete()
    finalizer.before_commit("the save's connection")

    assert writer.calls == [({"/a.mp3": 8}, None)]
