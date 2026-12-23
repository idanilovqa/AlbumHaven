"""The rating choice on real Postgres: this account's ratings of the albums that become one are held and checked
in one transaction, the chosen one is written on every album as the user's own, and putting it back restores
only what still holds the choice."""
import threading
from types import SimpleNamespace

import pytest

from music_app.services.rating_choice import CHOSEN_PROVENANCE, AlbumRatingChoice, RatingChoiceRequired
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

SECRET = {"hmac": {"secret": "test-only-secret-for-rating-choice-refs", "key_version": 1}}


@pytest.fixture
def albums(watcher_repair_inventory):  # noqa: F811 - fixture
    fixture = watcher_repair_inventory
    # Two separate albums (names a disc rule would join, such as "(CD 1)" and "(CD 2)", would make one).
    fixture.seed(fixture.entry("Harbor Field/North Shore/01.flac", album="North Shore"),
                 fixture.entry("Harbor Field/Salt Wind/01.flac", album="Salt Wind"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select count(*) as n from library.local_albums").fetchone()["n"] == 2
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        rows = connection.execute("""select albums.album_key, albums.library_id, libraries.owner_account_id as account_id
            from library.local_albums albums join library.libraries libraries on libraries.id = albums.library_id
            order by albums.title""").fetchall()
    return SimpleNamespace(fixture=fixture, keys=[row["album_key"] for row in rows], library_id=rows[0]["library_id"],
                           account_id=rows[0]["account_id"], url=fixture.setup_url)


def _rate(albums, ratings, provenance="file_tag_scan"):
    with isolatedPostgres._connect(albums.url) as connection:
        for key, rating in zip(albums.keys, ratings):
            if rating is not None:
                connection.execute("""insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
                    values (%s, %s, %s, %s, %s)""", (albums.account_id, albums.library_id, key, rating, provenance))


def _ratings(albums):
    with isolatedPostgres._connect(albums.url) as connection:
        return {row["album_key"]: (row["rating"], row["provenance"]) for row in connection.execute(
            "select album_key, rating, provenance from app.album_ratings where account_id = %s order by 1",
            (albums.account_id,))}


def _choice(albums):
    return AlbumRatingChoice({**albums.fixture.config, **SECRET}, connect=isolatedPostgres._connect)


def _apply(albums, choice=None):
    listed = [{"album_key": key, "album": ("North Shore", "Salt Wind")[index - 1], "folder": "",
               "tracks": 1} for index, key in enumerate(albums.keys, 1)]
    return _choice(albums).apply(library_id=albums.library_id, account_id=albums.account_id,
                                 album_key=albums.keys[0], title="Tidal Atlas", albums=listed, choice=choice)


def _chosen_entries(albums):
    with isolatedPostgres._connect(albums.url) as connection:
        return [row["payload"]["message"] for row in connection.execute(
            """select payload from ops.log_history_events where library_id = %s
               and payload ->> 'event_type' = 'album_rating_chosen' order by revision""", (albums.library_id,))]


def _ref(albums):
    with pytest.raises(RatingChoiceRequired) as raised:
        _apply(albums)
    return raised.value.payload["ratings_ref"]


def test_live_the_chosen_rating_is_written_on_every_album_as_the_users_own(albums):
    _rate(albums, [8, 6])
    applied = _apply(albums, {"copy_ref": albums.keys[1], "ratings_ref": _ref(albums)})

    assert applied["rating"] == 6 and applied["replaced"] == [{"album": "North Shore", "rating": 8}]
    assert _ratings(albums) == {key: (6, CHOSEN_PROVENANCE) for key in albums.keys}
    assert _chosen_entries(albums) == ["Kept rating 6; replaced North Shore: 8."], (
        "the replaced rating left no record with the change")


@pytest.mark.parametrize("ratings", [[8, 8], [8, None], [None, None]], ids=["same", "one-unrated", "none-rated"])
def test_live_one_rating_or_one_rated_album_writes_nothing(albums, ratings):
    _rate(albums, ratings)
    before = _ratings(albums)
    assert _apply(albums) is None
    assert _ratings(albums) == before and _chosen_entries(albums) == []


def test_live_a_rating_saved_after_the_dialog_asks_again(albums):
    _rate(albums, [8, 6])
    ref = _ref(albums)
    with isolatedPostgres._connect(albums.url) as connection:
        connection.execute("update app.album_ratings set rating = 5 where album_key = %s", (albums.keys[1],))
    with pytest.raises(RatingChoiceRequired) as raised:
        _apply(albums, {"copy_ref": albums.keys[1], "ratings_ref": ref})
    assert [copy["rating"] for copy in raised.value.payload["copies"]] == [8, 5]
    assert _ratings(albums) == {albums.keys[0]: (8, "file_tag_scan"), albums.keys[1]: (5, "file_tag_scan")}


def test_live_each_album_of_the_choice_carries_its_own_cover_and_one_without_a_cover_none(albums):
    _rate(albums, [8, 6])
    with isolatedPostgres._connect(albums.url) as connection:
        connection.execute("update library.local_albums set cover_path = %s where library_id = %s and album_key = %s",
                           ("cover-of-the-first.jpg", albums.library_id, albums.keys[0]))
        connection.execute("update library.local_albums set cover_path = null where library_id = %s and album_key = %s",
                           (albums.library_id, albums.keys[1]))
    with pytest.raises(RatingChoiceRequired) as raised:
        _apply(albums)
    # The response boundary names each cover by its reference (cover_ref); a missing one stays null.
    assert [copy["cover_path"] for copy in raised.value.payload["copies"]] == ["cover-of-the-first.jpg", None]
    assert _ratings(albums) == {albums.keys[0]: (8, "file_tag_scan"), albums.keys[1]: (6, "file_tag_scan")}, (
        "asking wrote a rating")


def test_live_a_rating_written_while_the_choice_holds_the_rows_waits_and_is_checked_after_it(albums):
    _rate(albums, [8, 6])
    ref = _ref(albums)
    with isolatedPostgres._connect(albums.url) as writer:
        writer.execute("update app.album_ratings set rating = 5 where album_key = %s", (albums.keys[1],))
        outcome = {}

        def choose():
            try:
                outcome["applied"] = _apply(albums, {"copy_ref": albums.keys[1], "ratings_ref": ref})
            except RatingChoiceRequired as refusal:
                outcome["refused"] = refusal.payload

        thread = threading.Thread(target=choose)
        thread.start()
        thread.join(timeout=2)
        assert thread.is_alive(), "the choice did not wait for the writer holding a rating"
        writer.commit()
    thread.join(timeout=60)
    assert [copy["rating"] for copy in outcome["refused"]["copies"]] == [8, 5], "a rating saved meanwhile was lost"


def test_live_putting_the_choice_back_restores_the_ratings_and_keeps_one_saved_since(albums):
    _rate(albums, [8, 6])
    applied = _apply(albums, {"copy_ref": albums.keys[1], "ratings_ref": _ref(albums)})
    _choice(albums).put_back(library_id=albums.library_id, account_id=albums.account_id, applied=applied)
    assert _ratings(albums) == {albums.keys[0]: (8, "file_tag_scan"), albums.keys[1]: (6, "file_tag_scan")}
    assert _chosen_entries(albums) == [], "a choice that was put back left its entry"

    applied = _apply(albums, {"copy_ref": albums.keys[0], "ratings_ref": _ref(albums)})
    with isolatedPostgres._connect(albums.url) as connection:
        connection.execute("update app.album_ratings set rating = 3, provenance = 'explicit_import' where album_key = %s",
                           (albums.keys[1],))
    _choice(albums).put_back(library_id=albums.library_id, account_id=albums.account_id, applied=applied)
    assert _ratings(albums) == {albums.keys[0]: (8, "file_tag_scan"), albums.keys[1]: (3, "explicit_import")}



# Copies of one album share its rating: the account's own rating stays; one seeded from tags, or none, is chosen.

def _copies(*ratings):
    return [{"ref": f"copy-{index}", "rating": rating, "album": "North Shore", "artist": "Harbor Field",
             "folder": f"North Shore ({index})", "tracks": 1} for index, rating in enumerate(ratings)]


def _apply_to_copies(albums, choice=None):
    return _choice(albums).apply_to_copies(library_id=albums.library_id, account_id=albums.account_id,
                                           album_key=albums.keys[0], title="North Shore", copies=_copies(8, 6),
                                           choice=choice, source="delete")


def _copies_ref(albums):
    with pytest.raises(RatingChoiceRequired) as raised:
        _apply_to_copies(albums)
    return raised.value.payload["ratings_ref"]


def test_live_copies_keep_the_rating_the_user_set_and_ask_nothing(albums):
    _rate(albums, [9], "explicit_import")
    assert _apply_to_copies(albums) is None
    assert _ratings(albums) == {albums.keys[0]: (9, "explicit_import")} and _chosen_entries(albums) == []


@pytest.mark.parametrize("seeded", [8, None], ids=["seeded-from-tags", "no-rating"])
def test_live_copies_with_a_seeded_or_no_rating_take_the_chosen_one(albums, seeded):
    _rate(albums, [seeded])
    applied = _apply_to_copies(albums, {"copy_ref": "copy-1", "ratings_ref": _copies_ref(albums)})

    assert _ratings(albums) == {albums.keys[0]: (6, CHOSEN_PROVENANCE)}
    assert _chosen_entries(albums) == ["Kept rating 6; replaced North Shore (0): 8."]
    _choice(albums).put_back(library_id=albums.library_id, account_id=albums.account_id, applied=applied)
    assert _ratings(albums) == ({albums.keys[0]: (8, "file_tag_scan")} if seeded else {}), (
        "putting the choice back did not restore the seeded rating or remove the added one")
    assert _chosen_entries(albums) == []


def test_live_the_delete_reads_each_files_root_kind_with_its_row(albums):
    """The delete names a copy's folder by its root (library_folder_line) from the rows it already reads."""
    from music_app.services.duplicate_copy_preview import _COPY_FILES_SQL, _LISTED_COPY_FILES_SQL

    with isolatedPostgres._connect(albums.url) as connection:
        paths = [row["private_path"] for row in connection.execute(
            "select private_path from library.local_track_files order by private_path")]
        rows = connection.execute(_COPY_FILES_SQL, {"library_id": albums.library_id, "paths": paths}).fetchall()
        listed = connection.execute(_LISTED_COPY_FILES_SQL, {"library_id": albums.library_id,
                                                             "album_keys": albums.keys})
        listed_columns = [column.name for column in listed.description]
    assert len(rows) == 2 and all(isinstance(row["root_kind"], str) and row["root_kind"] for row in rows)
    assert "root_kind" in listed_columns
