"""Edit Tags' Album Rating is the account's app rating (real Postgres).

The field writes this account's own app.album_ratings row (provenance ``user``) with one Log History entry, and no
rating tag goes into a file. Clearing it keeps a cleared row, so a later scan's seed never brings the file's rating
back. A save that also empties the album into another asks nothing: the typed rating is the choice, and it is
written last in the save's transaction, after the join carried ratings, so the carry never overwrites it.
"""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_edit_tags_rating_choice_postgres import (  # noqa: F401 (live fixtures)
    _entries,
    _keys_by_path,
    _rate,
    _ratings,
    _rule,
    anew,
    joined,
    watcher_repair_inventory,
)


def _writer(joined):
    from music_app.services.edit_tags_album_rating import AlbumRatingWriter

    return AlbumRatingWriter(joined.fixture.config, joined.account_id, connect=isolatedPostgres._connect)


def _entries_of(joined, event_type):
    with isolatedPostgres._connect(joined.fixture.setup_url) as connection:
        return [row["payload"]["message"] for row in connection.execute(
            "select payload from ops.log_history_events where payload ->> 'event_type' = %s order by revision",
            (event_type,))]


def _set_entries(joined):
    return _entries_of(joined, "album_rating_set")


def test_live_the_typed_rating_is_this_accounts_app_rating_with_one_entry(joined):
    _rate(joined, {joined.kept: 6, joined.joining: 6})
    path = joined.edited[0]["path"]

    _writer(joined).write({path: 8})
    _writer(joined).write({path: 8})

    assert _ratings(joined)[joined.joining] == (8, "user")
    assert _ratings(joined)[joined.kept] == (6, "file_tag_scan"), "another album took the typed rating"
    assert len(_set_entries(joined)) == 1, "an unchanged rating was logged again"
    assert "6" in _set_entries(joined)[0] and "8" in _set_entries(joined)[0]


def test_live_a_cleared_rating_stays_cleared_when_a_scan_reads_the_files_rating(joined):
    from music_app.services.album_ratings_postgres import PostgresAlbumRatingsService

    _rate(joined, {joined.joining: 6})
    _writer(joined).write({joined.edited[0]["path"]: None})
    assert _ratings(joined)[joined.joining] == (None, "user")

    with isolatedPostgres._connect(joined.fixture.setup_url) as connection:
        PostgresAlbumRatingsService(joined.fixture.config).seed_missing_album_ratings_in_transaction(
            connection, [{"album_key": joined.joining, "tag_album_rating": 6}], source="file_tag_scan")

    assert _ratings(joined)[joined.joining] == (None, "user"), "the scan brought the file's rating back"


def _save_typed(joined, rating):
    """The save task's order: the typed rating held on every joined album right after the inventory lock, so the
    join drops nothing, then written last on the album the tracks end in. Returns the plan the check gave."""
    from music_app.services.edit_tags_rating_choice import confirm_in_transaction, hold_in_transaction
    from music_app.services.scan_cache_persistence import SaveTransactionHook

    previous, updated = _entries(joined.edited, joined.changes)
    typed = {path: rating for path in updated}
    plan = _rule(joined).check(account_id=joined.account_id, previous_entries=previous, updated_entries=updated,
                               changed_fields=set(joined.changes), choice=None, typed_ratings=typed)
    writer, written = _writer(joined), []

    def last(connection):
        if plan:
            confirm_in_transaction(connection, plan, written)
        writer.write(typed, connection=connection)

    joined.fixture.adapter.persist_structural_tag_edit(
        changed_paths=set(updated), previous_file_entries=previous, updated_file_entries=updated,
        changed_field_names=set(joined.changes), rebuild_relation_projection=True,
        before_commit=SaveTransactionHook(
            lambda connection: written.extend(hold_in_transaction(connection, plan) if plan else ()), last))
    return plan


def test_live_a_typed_rating_on_a_join_asks_nothing_and_the_carry_never_overwrites_it(anew):
    _rate(anew, {anew.kept: 6, anew.joining: 9})

    assert _save_typed(anew, 8), "the typed rating was not taken as the choice"

    destination = _keys_by_path(anew.fixture)[anew.edited[0]["path"]]
    assert _keys_by_path(anew.fixture)[anew.edited[1]["path"]] == destination
    assert _ratings(anew) == {destination: (8, "user")}
    assert _entries_of(anew, "album_rating_dropped") == []
    assert len(_entries_of(anew, "album_rating_chosen")) == 1 and _set_entries(anew) == []


def test_live_a_typed_rating_on_songs_renamed_onto_an_album_that_holds_songs_rates_that_album_only(joined):
    """Nothing is chosen for such a save, so the typed rating is written once, on the album the songs end in; the
    renamed album's own rating stays with its row, kept for its songs."""
    _rate(joined, {joined.kept: 6, joined.joining: 9})

    assert _save_typed(joined, 8) is None

    assert _keys_by_path(joined.fixture)[joined.edited[0]["path"]] == joined.kept
    assert _ratings(joined) == {joined.kept: (8, "user"), joined.joining: (9, "file_tag_scan")}
    assert _entries_of(joined, "album_rating_dropped") == []
    assert _entries_of(joined, "album_rating_chosen") == [] and len(_set_entries(joined)) == 1


def test_live_an_edit_of_two_albums_rates_each_album_its_tracks_are_in(joined):
    _rate(joined, {joined.kept: 6, joined.joining: 9})
    kept_path = next(path for path, key in _keys_by_path(joined.fixture).items() if key == joined.kept)

    _writer(joined).write({kept_path: 7, joined.edited[0]["path"]: 5})

    assert _ratings(joined) == {joined.kept: (7, "user"), joined.joining: (5, "user")}
    assert len(_set_entries(joined)) == 1, "one save logs its ratings once"
