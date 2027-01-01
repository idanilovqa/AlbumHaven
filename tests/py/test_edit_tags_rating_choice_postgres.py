"""Edit Tags asks which rating to keep when a save joins albums, on real Postgres.

An album is joined only when the save leaves it with no tracks, all of them going to one album: an album that
already exists, or a new one that two or more emptied albums make. Tracks that split off ask nothing. The choice is
checked against this account's ratings once more inside the structural save's own transaction, before any album
retires, and written there; a rating changed in between writes no choice, so the destination keeps the rating it
has. The emptied albums' rows go with the albums (their foreign key cascades).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from music_app.services.rating_choice import CHOSEN_PROVENANCE, RatingChoiceRequired
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_stray_fold_decision import PLAIN, TITLES, _album

SECRET = {"hmac": {"secret": "test-only-secret-for-rating-choice-refs", "key_version": 1}}
ONE_TRACK = (("Fourth Song", 190),)


def _into_an_existing_album(fixture):
    kept, joining = _album(fixture, "One", PLAIN), _album(fixture, "Two", "Loud Winter", titles=ONE_TRACK)
    return kept + joining, joining, {"album": PLAIN}, [[kept, joining]]


def _one_track_of_three_moves(fixture):
    kept, leaving = _album(fixture, "One", PLAIN), _album(fixture, "Two", "Loud Winter",
                                                          titles=(("Fourth Song", 190), *TITLES[1:]))
    return kept + leaving, leaving[:1], {"album": PLAIN}, []


def _two_emptied_into_a_new_album(fixture):
    first = _album(fixture, "A", "Loud Winter", titles=ONE_TRACK)
    second = _album(fixture, "B", "Cold Spring", titles=(("Fifth Song", 200),))
    return first + second, first + second, {"album": "New Harbor"}, [[first, second]]


def _a_join_beside_a_split(fixture):
    kept, joining = _album(fixture, "One", PLAIN), _album(fixture, "Two", "Loud Winter", titles=ONE_TRACK)
    split = _album(fixture, "Three", "Cold Spring", titles=(("Fifth Song", 200), ("Sixth Song", 180)))
    return kept + joining + split, joining + split[:1], {"album": PLAIN}, [[kept, joining]]


JOINS = [_into_an_existing_album, _one_track_of_three_moves, _two_emptied_into_a_new_album, _a_join_beside_a_split]


def _keys_by_path(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["private_path"]: row["album_key"] for row in connection.execute(
            """select files.private_path, albums.album_key from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id
               join library.local_albums albums on albums.id = tracks.album_id""")}


def _entries(edited, changes):
    previous = {entry["path"]: dict(entry) for entry in edited}
    return previous, {path: {**entry, **changes} for path, entry in previous.items()}


@pytest.mark.parametrize("edit", JOINS, ids=lambda edit: edit.__name__.strip("_"))
def test_live_only_albums_the_save_empties_into_one_album_are_joined(watcher_repair_inventory, edit):
    from music_app.services.stray_fold_decision import joined_albums

    fixture = watcher_repair_inventory
    seeded, edited, changes, expected = edit(fixture)
    fixture.seed(*seeded)
    keys = _keys_by_path(fixture)
    previous, updated = _entries(edited, changes)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        connection.execute("set transaction read only")
        joins = joined_albums(connection, previous_entries=previous, updated_entries=updated,
                              changed_fields=set(changes))

    assert sorted(sorted(join["album_keys"]) for join in joins) == sorted(
        sorted({keys[entries[0]["path"]] for entries in albums}) for albums in expected)


def _account(fixture, name="Second Listener"):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        handle = name.lower().replace(" ", "-")
        return connection.execute(
            """insert into app.accounts (display_name, account_kind, username_display, username_normalized,
                   contact_email, contact_email_normalized)
               values (%s, 'managed_user', %s, %s, %s, %s) returning id""",
            (name, handle, handle, f"{handle}@example.test", f"{handle}@example.test")).fetchone()["id"]


@pytest.fixture
def joined(watcher_repair_inventory):  # noqa: F811 - fixture
    fixture = watcher_repair_inventory
    seeded, edited, changes, _expected = _into_an_existing_album(fixture)
    fixture.seed(*seeded)
    keys = _keys_by_path(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        owner = connection.execute("select owner_account_id as account_id, id from library.libraries"
                                   " where name = 'Local Library'").fetchone()
    return SimpleNamespace(fixture=fixture, edited=edited, changes=changes, account_id=owner["account_id"],
                           library_id=owner["id"], kept=keys[seeded[0]["path"]], joining=keys[edited[0]["path"]])


def _rate(joined, ratings, account_id=None, provenance="file_tag_scan"):
    with isolatedPostgres._connect(joined.fixture.setup_url) as connection:
        for key, rating in ratings.items():
            connection.execute(
                """insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
                   values (%s, %s, %s, %s, %s)
                   on conflict (account_id, library_id, album_key)
                   do update set rating = excluded.rating, provenance = excluded.provenance, updated_at = now()""",
                (account_id or joined.account_id, joined.library_id, key, rating, provenance))


def _ratings(joined, account_id=None):
    with isolatedPostgres._connect(joined.fixture.setup_url) as connection:
        return {row["album_key"]: (row["rating"], row["provenance"]) for row in connection.execute(
            "select album_key, rating, provenance from app.album_ratings where account_id = %s",
            (account_id or joined.account_id,))}


def _chosen_entries(joined):
    with isolatedPostgres._connect(joined.fixture.setup_url) as connection:
        return [row["payload"]["message"] for row in connection.execute(
            "select payload from ops.log_history_events where payload ->> 'event_type' = 'album_rating_chosen'")]


def _rating_entries(joined):
    """Every rating entry: "Rating chosen", and "Rating dropped" from the retirement's hook where it is merged."""
    with isolatedPostgres._connect(joined.fixture.setup_url) as connection:
        return [row["payload"]["action"] for row in connection.execute(
            "select payload from ops.log_history_events"
            " where payload ->> 'event_type' in ('album_rating_chosen', 'album_rating_dropped')")]


def _rule(joined):
    from music_app.services.edit_tags_rating_choice import EditTagsRatingChoice

    return EditTagsRatingChoice({**joined.fixture.config, **SECRET}, connect=isolatedPostgres._connect)


def _check(joined, choice=None):
    previous, updated = _entries(joined.edited, joined.changes)
    return _rule(joined).check(account_id=joined.account_id, previous_entries=previous, updated_entries=updated,
                               changed_fields=set(joined.changes), choice=choice)


def _save(joined, plan, *, tags=None, unsaved=()):
    """The structural save with the choice, as the save task runs it; ``unsaved`` files keep their old tags."""
    from music_app.services.edit_tags_rating_choice import confirm_in_transaction, hold_in_transaction
    from music_app.services.scan_cache_persistence import SaveTransactionHook

    previous, updated = _entries([entry for entry in joined.edited if entry["path"] not in unsaved], joined.changes)
    for entry in (*previous.values(), *updated.values()):
        entry.update(tags or {})
    written = []
    joined.fixture.adapter.persist_structural_tag_edit(
        changed_paths=set(updated), previous_file_entries=previous, updated_file_entries=updated,
        changed_field_names=set(joined.changes), rebuild_relation_projection=True,
        before_commit=SaveTransactionHook(lambda connection: written.extend(hold_in_transaction(connection, plan)),
                                          lambda connection: confirm_in_transaction(connection, plan, written)))
    return _keys_by_path(joined.fixture)[joined.edited[0]["path"]]


def _choose(joined, key):
    with pytest.raises(RatingChoiceRequired) as raised:
        _check(joined)
    return raised.value.payload, _check(joined, {"copy_ref": key, "ratings_ref": raised.value.payload["ratings_ref"]})


def _may_ask(joined, paths):
    from music_app.services.edit_tags_rating_choice import save_may_ask

    return save_may_ask(joined.fixture.config, account_id=joined.account_id, paths=paths)


def test_live_only_a_save_that_can_empty_an_album_this_account_rates_may_ask(joined):
    """The test that ends the common save in one statement: a question needs a rated album that is left empty."""
    joining = [entry["path"] for entry in joined.edited]
    kept = [path for path, key in _keys_by_path(joined.fixture).items() if key == joined.kept]
    assert _may_ask(joined, joining) is False, "no album is rated"

    _rate(joined, {joined.kept: 6})
    assert _may_ask(joined, joining) is False, "only the album the tracks go to is rated"
    assert _may_ask(joined, kept[:1]) is False, "the rated album keeps tracks"
    assert _may_ask(joined, kept) is True

    _rate(joined, {joined.joining: 8}, account_id=_account(joined.fixture))
    assert _may_ask(joined, joining) is False, "another account's rating"
    _rate(joined, {joined.joining: 8})
    assert _may_ask(joined, joining) is True
    assert _may_ask(joined, ["/music/not/stored.flac"]) is False


@pytest.mark.parametrize("ratings", [(6, 6), (6, None), (None, 8), (None, None)],
                         ids=["same", "kept-only", "joining-only", "none"])
def test_live_equal_ratings_or_one_rated_album_ask_nothing_and_write_nothing(joined, ratings):
    _rate(joined, {key: rating for key, rating in zip((joined.kept, joined.joining), ratings) if rating})
    before = _ratings(joined)

    assert _check(joined) is None
    assert _ratings(joined) == before


def _asked_by_the_route(joined, monkeypatch):
    """(what the save's rating check answers after the save's own validation, how often the whole question was
    worked out)."""
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services import stray_fold_decision

    previous, updated = _entries(joined.edited, joined.changes)
    options = {"prevalidate_structural_tag_edit": joined.fixture.adapter.validate_structural_tag_edit}
    destinations = routes._keep_validated_destinations(options)
    options["prevalidate_structural_tag_edit"](
        changed_paths=set(updated), previous_file_entries=previous, updated_file_entries=updated,
        changed_field_names=set(joined.changes))
    assert destinations(set(updated)), "the validation worked out no destination"
    whole, read, failed = [], stray_fold_decision.joined_albums, []
    monkeypatch.setattr(stray_fold_decision, "joined_albums",
                        lambda *args, **kwargs: whole.append(1) or read(*args, **kwargs))
    logger = SimpleNamespace(warning=lambda *args, **_kwargs: failed.append(args))
    check = routes._edit_tags_rating_check(joined.fixture.config, SECRET, joined.account_id, None, logger,
                                           destinations)
    try:
        answer = check({path: dict(joined.changes) for path in updated})
    except RatingChoiceRequired as asked:
        answer = sorted(copy["rating"] for copy in asked.payload["copies"])
    assert failed == [], "the question could not be read"
    return answer, len(whole)


@pytest.mark.parametrize("ratings", [(None, 8), (6, 6), (6, None), (None, None)],
                         ids=["one rated album", "two equal ratings", "only the destination", "none"])
def test_live_a_save_no_second_rating_can_meet_pays_one_keyed_read_and_never_the_whole_question(
        joined, monkeypatch, ratings):
    _rate(joined, {key: rating for key, rating in zip((joined.kept, joined.joining), ratings) if rating})

    assert _asked_by_the_route(joined, monkeypatch) == (None, 0)


@pytest.mark.parametrize("stored", ["as saved", "other title", "other key"])
def test_live_a_second_rating_is_found_by_the_destinations_key_and_by_its_title(joined, monkeypatch, stored):
    with isolatedPostgres._connect(joined.fixture.setup_url) as connection:
        if stored == "other title":
            connection.execute("update library.local_albums set title = 'Another Name' where album_key = %s",
                               (joined.kept,))
        elif stored == "other key":
            joined.kept = connection.execute(
                "update library.local_albums set album_key = album_key || '::kept' where album_key = %s"
                " returning album_key", (joined.kept,)).fetchone()["album_key"]
    _rate(joined, {joined.kept: 6, joined.joining: 8})

    assert _asked_by_the_route(joined, monkeypatch) == ([6, 8], 1)


def test_live_the_chosen_rating_commits_with_the_join_and_this_account_keeps_one_entry(joined):
    listener = _account(joined.fixture)
    _rate(joined, {joined.kept: 6, joined.joining: 8})
    _rate(joined, {joined.joining: 4}, account_id=listener)

    payload, plan = _choose(joined, joined.joining)
    assert sorted(copy["rating"] for copy in payload["copies"]) == [6, 8]
    assert _ratings(joined)[joined.kept] == (6, "file_tag_scan"), "asking wrote a rating"
    destination = _save(joined, plan)

    assert destination == joined.kept
    assert _ratings(joined) == {joined.kept: (8, CHOSEN_PROVENANCE)}, "the emptied album's row was left"
    # Owed after Grouping's _log_dropped_ratings is merged: with it active, still this one entry.
    assert _rating_entries(joined) == ["Rating chosen"], "the user was told twice about one choice"
    # Another account's rating of the emptied album is carried as the join always carried it.
    assert _ratings(joined, listener)[joined.kept] == (4, "file_tag_scan")


def test_live_a_rating_changed_after_the_check_writes_no_choice_and_the_destination_keeps_its_own(joined):
    _rate(joined, {joined.kept: 6, joined.joining: 8})
    _payload, plan = _choose(joined, joined.joining)
    _rate(joined, {joined.kept: 3}, provenance="user")

    _save(joined, plan)

    # The emptied album's row goes with it (and, with the retirement's hook merged, is logged as dropped).
    assert _ratings(joined) == {joined.kept: (3, "user")}
    assert _chosen_entries(joined) == []


def test_live_two_albums_emptied_into_a_new_album_take_the_chosen_rating(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    seeded, edited, changes, _expected = _two_emptied_into_a_new_album(fixture)
    fixture.seed(*seeded)
    keys = _keys_by_path(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        owner = connection.execute("select owner_account_id as account_id, id from library.libraries"
                                   " where name = 'Local Library'").fetchone()
    first, second = keys[edited[0]["path"]], keys[edited[1]["path"]]
    joined = SimpleNamespace(fixture=fixture, edited=edited, changes=changes, account_id=owner["account_id"],
                             library_id=owner["id"], kept=first, joining=second)
    _rate(joined, {first: 5, second: 9})

    _payload, plan = _choose(joined, second)
    destination = _save(joined, plan)

    assert _keys_by_path(fixture)[edited[1]["path"]] == destination
    assert _ratings(joined) == {destination: (9, CHOSEN_PROVENANCE)}
    assert len(_chosen_entries(joined)) == 1


def _rate_discs(joined, ratings):
    with isolatedPostgres._connect(joined.fixture.setup_url) as connection:
        for (key, disc), rating in ratings.items():
            connection.execute(
                """insert into app.album_disc_ratings (account_id, library_id, album_key, disc_key, rating, provenance)
                   values (%s, %s, %s, %s, %s, 'user')""", (joined.account_id, joined.library_id, key, disc, rating))


def _disc_ratings(joined):
    with isolatedPostgres._connect(joined.fixture.setup_url) as connection:
        return {(row["album_key"], row["disc_key"]): row["rating"] for row in connection.execute(
            "select album_key, disc_key, rating from app.album_disc_ratings where account_id = %s",
            (joined.account_id,))}


def test_live_each_disc_keeps_the_chosen_albums_rating_and_a_disc_only_the_other_rates_carries(joined):
    _rate(joined, {joined.kept: 6, joined.joining: 8})
    _rate_discs(joined, {(joined.kept, "1"): 7, (joined.joining, "1"): 9, (joined.joining, "2"): 4,
                         (joined.kept, "3"): 5})
    _payload, plan = _choose(joined, joined.joining)

    _save(joined, plan)

    assert _disc_ratings(joined) == {(joined.kept, "1"): 9, (joined.kept, "2"): 4, (joined.kept, "3"): 5}
    assert len(_chosen_entries(joined)) == 1
    assert "disc 1: 7" in _chosen_entries(joined)[0], "the replaced disc rating is not named"


def test_live_a_tag_rating_on_the_moved_files_never_replaces_the_chosen_one(joined):
    _rate(joined, {joined.kept: 6, joined.joining: 8})
    _payload, plan = _choose(joined, joined.joining)

    _save(joined, plan, tags={"album_rating": 3})

    assert _ratings(joined) == {joined.kept: (8, CHOSEN_PROVENANCE)}


def _joining_two_tracks(fixture):
    kept = _album(fixture, "One", PLAIN)
    joining = _album(fixture, "Two", "Loud Winter", titles=(("Fourth Song", 190), ("Fifth Song", 200)))
    return kept, joining


def test_live_a_join_one_of_whose_moved_files_is_not_saved_keeps_both_ratings_and_logs_nothing(
        watcher_repair_inventory):
    fixture = watcher_repair_inventory
    kept, joining = _joining_two_tracks(fixture)
    fixture.seed(*kept, *joining)
    keys = _keys_by_path(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        owner = connection.execute("select owner_account_id as account_id, id from library.libraries"
                                   " where name = 'Local Library'").fetchone()
    joined = SimpleNamespace(fixture=fixture, edited=joining, changes={"album": PLAIN},
                             account_id=owner["account_id"], library_id=owner["id"],
                             kept=keys[kept[0]["path"]], joining=keys[joining[0]["path"]])
    _rate(joined, {joined.kept: 6, joined.joining: 8})
    _payload, plan = _choose(joined, joined.joining)

    _save(joined, plan, unsaved={joining[1]["path"]})

    assert _keys_by_path(fixture)[joining[1]["path"]] == joined.joining, "the unsaved file left its album"
    assert _ratings(joined) == {joined.kept: (6, "file_tag_scan"), joined.joining: (8, "file_tag_scan")}
    assert _chosen_entries(joined) == []


def test_live_a_rating_changed_after_the_check_of_a_join_not_made_stays_as_it_is(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    kept, joining = _joining_two_tracks(fixture)
    fixture.seed(*kept, *joining)
    keys = _keys_by_path(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        owner = connection.execute("select owner_account_id as account_id, id from library.libraries"
                                   " where name = 'Local Library'").fetchone()
    joined = SimpleNamespace(fixture=fixture, edited=joining, changes={"album": PLAIN},
                             account_id=owner["account_id"], library_id=owner["id"],
                             kept=keys[kept[0]["path"]], joining=keys[joining[0]["path"]])
    _rate(joined, {joined.kept: 6, joined.joining: 8})
    _payload, plan = _choose(joined, joined.joining)
    _rate(joined, {joined.kept: 3}, provenance="user")

    _save(joined, plan, unsaved={joining[1]["path"]})

    assert _keys_by_path(fixture)[joining[0]["path"]] == joined.kept, "the save did not complete"
    assert _ratings(joined) == {joined.kept: (3, "user"), joined.joining: (8, "file_tag_scan")}
    assert _chosen_entries(joined) == []


def test_live_of_two_joins_in_one_save_only_the_complete_one_keeps_its_choice(watcher_repair_inventory):
    from music_app.services.edit_tags_rating_choice import confirm_in_transaction, hold_in_transaction
    from music_app.services.scan_cache_persistence import SaveTransactionHook

    fixture = watcher_repair_inventory
    first_kept, first_joining = _album(fixture, "One", PLAIN), _album(fixture, "Two", "Loud Winter",
                                                                       titles=ONE_TRACK)
    second_kept = _album(fixture, "Three", "Cold Spring", artist="Other Artist", titles=(("Sixth Song", 180),))
    second_joining = _album(fixture, "Four", "Warm Field", artist="Other Artist",
                            titles=(("Seventh Song", 170), ("Eighth Song", 160)))
    fixture.seed(*first_kept, *first_joining, *second_kept, *second_joining)
    keys = _keys_by_path(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        owner = connection.execute("select owner_account_id as account_id, id from library.libraries"
                                   " where name = 'Local Library'").fetchone()
    joined = SimpleNamespace(fixture=fixture, account_id=owner["account_id"], library_id=owner["id"])
    k1, j1, k2, j2 = (keys[album[0]["path"]] for album in (first_kept, first_joining, second_kept, second_joining))
    _rate(joined, {k1: 6, j1: 8, k2: 3, j2: 9})
    previous = {entry["path"]: dict(entry) for entry in (*first_joining, *second_joining)}
    updated = {**{entry["path"]: {**entry, "album": PLAIN} for entry in first_joining},
               **{entry["path"]: {**entry, "album": "Cold Spring"} for entry in second_joining}}
    rule = _rule(joined)

    def check(choice):
        return rule.check(account_id=joined.account_id, previous_entries=previous, updated_entries=updated,
                          changed_fields={"album"}, choice=choice)

    answers = []
    for _ in range(2):
        with pytest.raises(RatingChoiceRequired) as raised:
            check(answers)
        asked = {copy["album_key"] for copy in raised.value.payload["copies"]}
        answers.append({"copy_ref": j1 if j1 in asked else j2, "ratings_ref": raised.value.payload["ratings_ref"]})
    plan = check(answers)
    assert len(plan["joins"]) == 2

    unsaved = second_joining[1]["path"]
    saved = {path: entry for path, entry in updated.items() if path != unsaved}
    written = []
    fixture.adapter.persist_structural_tag_edit(
        changed_paths=set(saved), previous_file_entries={path: previous[path] for path in saved},
        updated_file_entries=saved, changed_field_names={"album"}, rebuild_relation_projection=True,
        before_commit=SaveTransactionHook(lambda connection: written.extend(hold_in_transaction(connection, plan)),
                                          lambda connection: confirm_in_transaction(connection, plan, written)))

    ratings = _ratings(joined)
    assert ratings[k1] == (8, CHOSEN_PROVENANCE) and j1 not in ratings
    assert (ratings[k2], ratings[j2]) == ((3, "file_tag_scan"), (9, "file_tag_scan"))
    assert len(_chosen_entries(joined)) == 1


def test_live_a_join_with_disc_ratings_not_made_after_all_leaves_every_disc_row_as_it_was(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    kept, joining = _joining_two_tracks(fixture)
    fixture.seed(*kept, *joining)
    keys = _keys_by_path(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        owner = connection.execute("select owner_account_id as account_id, id from library.libraries"
                                   " where name = 'Local Library'").fetchone()
    joined = SimpleNamespace(fixture=fixture, edited=joining, changes={"album": PLAIN},
                             account_id=owner["account_id"], library_id=owner["id"],
                             kept=keys[kept[0]["path"]], joining=keys[joining[0]["path"]])
    _rate(joined, {joined.kept: 6, joined.joining: 8})
    discs = {(joined.kept, "1"): 7, (joined.joining, "1"): 9, (joined.joining, "2"): 4}
    _rate_discs(joined, discs)
    _payload, plan = _choose(joined, joined.joining)

    _save(joined, plan, unsaved={joining[1]["path"]})

    assert _disc_ratings(joined) == discs, "a disc row changed or was added for a join that was not made"
    assert _ratings(joined) == {joined.kept: (6, "file_tag_scan"), joined.joining: (8, "file_tag_scan")}
    assert _chosen_entries(joined) == []
