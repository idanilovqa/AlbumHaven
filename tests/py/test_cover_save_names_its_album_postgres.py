"""A cover save's live event names its album, and what a page reads on that event is already current.

A throwaway migrated database, the app's own role and the real routes. The work the save queues for afterwards
is held back, so every read happens where the event finds the library: committed, not yet caught up.
"""
from __future__ import annotations

import json
from concurrent.futures import Future

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.asgi_testing import decode_json
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_route_library_sql_scans_postgres import _Library

SIBLING_ALBUMS = 3


@pytest.fixture
def saved(watcher_repair_inventory, tmp_path, monkeypatch):
    from music_app.services import cache
    from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready
    from music_app.services.relation_projection_postgres import ensure_relation_projection_ready

    library = _Library(watcher_repair_inventory, tmp_path, monkeypatch)
    library.grow(SIBLING_ALBUMS)
    ensure_relation_projection_ready(library.fixture.config, connect=isolatedPostgres._connect)
    ensure_gallery_projection_ready(library.fixture.config, connect=isolatedPostgres._connect)

    held: list[Future] = []

    class HeldExecutor:
        def submit(self, _action):
            held.append(Future())
            return held[-1]

    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", HeldExecutor())
    yield library
    # Held work keeps its single-flight slot in this process until it ends; a later test's work would not be queued.
    while held:
        held.pop().set_result(None)


def _head(library) -> int:
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        return connection.execute("select coalesce(max(revision), 0) as head from library.change_events").fetchone()["head"]


def _events_after(library, head: int) -> list[tuple[list[str], dict]]:
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        return [(row["kinds"], row["refs"]) for row in connection.execute(
            "select kinds, refs from library.change_events where revision > %s order by revision", (head,),
        ).fetchall()]


def _save_front(library):
    from music_app.services import cache

    return cache.persist_cover_selection_for_tracks_for_config(
        library.app.state.config, set(library.track_paths), library.folder / "front.jpg",
        cover_revision="front-revision", cover_selection_origin="user", explicit_selection=True,
    )


def _selected_card(library, query: dict[str, str]) -> dict:
    body = decode_json(library.request("GET", "/view-data", query=query)[2])
    cards = {
        id(album): album
        for groups in (body.get("primary_artist_groups"), body.get("family_artist_groups"), body.get("artist_groups"))
        for group in groups or [] for album in group["albums"] if album["key"] == library.album_key
    }
    assert cards, f"the view {query} does not hold the saved album"
    revisions = {(card["cover_ref"], card["cover_revision"]) for card in cards.values()}
    assert len(revisions) == 1, revisions
    return next(iter(cards.values()))


def test_a_cover_save_names_its_album_in_its_one_event(saved):
    head = _head(saved)

    assert _save_front(saved)["album_rows_updated"] == 1

    assert _events_after(saved, head) == [(["covers"], {"cover_album_keys": [saved.album_key]})]


def test_a_rejected_cover_save_announces_nothing(saved):
    from music_app.services import cache

    _save_front(saved)
    head = _head(saved)

    result = cache.persist_cover_selection_for_tracks_for_config(
        saved.app.state.config, set(saved.track_paths), saved.cover, cover_revision="automatic",
        cover_selection_origin="automatic", reject_if_user_controlled=True,
    )

    assert result["blocked_by_user_selection"] is True
    assert _events_after(saved, head) == []


def test_a_change_that_shows_on_other_albums_too_names_none(saved):
    from music_app.services import scan_cache_persistence as persistence

    head = _head(saved)
    with isolatedPostgres._connect(saved.fixture.runtime_url) as connection:
        connection.execute(persistence._increment_cover_mutation_revision_sql())
        persistence.record_album_cover_changes(connection, [saved.album_id], names_every_change=False)

    assert _events_after(saved, head) == [(["covers"], {})]


def test_every_read_after_the_event_shows_the_saved_cover(saved):
    root, selected_artist = {}, {"artist": "Selected Artist"}
    before = [_selected_card(saved, view)["cover_ref"] for view in (root, selected_artist)]

    _save_front(saved)

    details = decode_json(saved.request(
        "GET", "/album-details", query={"album_key": saved.album_key, "album_id": saved.album_id})[2])
    album = details["album"]
    assert album["cover_revision"] == "front-revision"
    assert len(album["tracks"]) == 2, "the details are whole although the queued work has not run"
    with isolatedPostgres._connect(saved.fixture.setup_url) as connection:
        assert connection.execute("select count(*) as rows from library.local_relation_dirty_albums").fetchone()["rows"], (
            "the queued work had already run")
    for view, replaced in zip((root, selected_artist), before):
        card = _selected_card(saved, view)
        assert card["cover_ref"] != replaced, view
        assert (card["cover_ref"], card["cover_revision"]) == (album["cover_ref"], "front-revision"), view
        # The page puts the details' cover fields on the card: no field of the card may be missing or differ there.
        fields = {name: value for name, value in card.items() if value not in (None, "") and (
            name == "poor_art_quality" or name.startswith(("cover_", "remote_cover_", "local_cover_", "selected_cover")))}
        assert {name: album.get(name) for name in fields} == fields, view


def _album_covers(library, album_ids, *, expect=(200,)):
    query = {"ids": ",".join(str(album_id) for album_id in album_ids)}
    body = library.request("GET", "/album-covers", query=query, expect=expect)[2]
    # The boundary turns each cover file into a reference: no path on this computer may leave with the answer.
    assert b"cover_path" not in body and json.dumps(str(library.folder))[1:-1].encode() not in body
    return decode_json(body)


def _cover_fields(album: dict) -> dict:
    return {name: value for name, value in album.items() if value not in (None, "") and name.startswith(
        ("cover_", "remote_cover_", "local_cover_", "selected_cover"))}


@pytest.mark.parametrize("kind", ["local", "remote", "ordered", "none"])
def test_the_covers_answer_shows_each_cover_as_a_whole_view_does(saved, kind):
    _save_front(saved)
    if kind != "local":
        with isolatedPostgres._connect(saved.fixture.setup_url) as connection:
            metadata, cover_path = {
                "remote": ("""{"remote_cover_url": "https://images.invalid/a.jpg", "remote_cover_width": 700,
                               "remote_cover_height": 700, "remote_cover_source": "example"}""", None),
                "ordered": ("""{"selected_covers_revision": 3, "selected_covers": [
                               {"selection_id": "first", "kind": "remote", "url": "https://images.invalid/a.jpg"},
                               {"selection_id": "second", "kind": "remote", "url": "https://images.invalid/b.jpg"}]}""",
                            str(saved.cover)),
                "none": ("{}", None),
            }[kind]
            connection.execute(
                "update library.local_albums set cover_path = %s, metadata = metadata || %s::jsonb where id = %s",
                (cover_path, metadata, saved.album_id))

    body = _album_covers(saved, [saved.album_id])

    assert [cover["album_id"] for cover in body["covers"]] == [saved.album_id]
    for view in ({}, {"artist": "Selected Artist"}):
        fields = _cover_fields(_selected_card(saved, view))
        answered = body["covers"][0]
        assert {name: answered.get(name) for name in fields} == fields, view


def test_the_covers_answer_leaves_out_an_unknown_album_and_one_of_another_library_alike(saved):
    with isolatedPostgres._connect(saved.fixture.setup_url) as connection:
        library_id = connection.execute(
            "insert into library.libraries (owner_account_id, name, library_kind) "
            "select owner_account_id, 'Another Library', 'local' from library.libraries where id = %s returning id",
            (saved.actor.current_library_id,)).fetchone()["id"]
        foreign = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title) "
            "select %s, null, 'foreign::album', 'Foreign' returning id", (library_id,)).fetchone()["id"]

    asked_alone = _album_covers(saved, [saved.album_id])

    assert _album_covers(saved, [foreign]) == _album_covers(saved, [999999999]) == {"ok": True, "covers": []}
    assert _album_covers(saved, [foreign, saved.album_id, 999999999]) == asked_alone


def test_the_covers_answer_costs_one_read_whatever_the_number_of_albums(saved, monkeypatch):
    from tests.py.test_library_route_scanned_rows_postgres import measure

    with isolatedPostgres._connect(saved.fixture.setup_url) as connection:
        album_ids = [row["id"] for row in connection.execute("select id from library.local_albums order by id").fetchall()]
    assert len(album_ids) == SIBLING_ALBUMS + 1

    one, all_albums = (
        measure(monkeypatch, saved.app, "/album-covers", {"ids": ",".join(map(str, asked))})
        for asked in (album_ids[:1], album_ids)
    )

    assert one.sql_statements == all_albums.sql_statements
