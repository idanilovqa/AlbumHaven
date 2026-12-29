"""An album stored under the wrong reading of its misread name takes the right one at its next save, as the same album:
the cover and the ratings the user chose stay on it, and no second row is left."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from music_app.services import utils
from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import _plan_outline, scanned_table_rows
from tests.py.test_edits_always_save_postgres import (  # noqa: F401 (live fixtures)
    _seed_albums, _set_statistics, library, no_autovacuum,
)
from tests.py.test_edits_always_save_rows_postgres import edit_route  # noqa: F401 (live fixture)
from tests.py.test_isolated_postgres_live import (  # noqa: F401
    _finish_live_reconciliation, _rate_live_album, watcher_repair_inventory,
)
from tests.py.test_queued_tag_save_of_renamed_songs_postgres import _entry, _publish


def _stored(meant: str) -> tuple[str, str]:
    """The UTF-8 text as a Latin-1 reader stored it, and the wrong reading an earlier version showed."""
    stored = meant.encode("utf-8").decode("latin-1")
    return stored, stored.encode("latin-1").decode("cp1251")


ALBUM, WRONG_ALBUM = _stored("Клин")
# An album artist kept as Windows-1252 text: the scan's credit repair leaves such a tag as it is.
ARTIST = "Группа".encode("utf-8").decode("cp1252")


def _forget_readings():
    utils.looks_like_mojibake.cache_clear()
    utils.repair_display_text.cache_clear()


def _seed_as_earlier(fixture, monkeypatch, entries):
    with monkeypatch.context() as earlier:
        earlier.setattr(utils, "misread_text_reading", lambda text: None)
        _forget_readings()
        fixture.seed(*entries)
    _forget_readings()


def _entries(fixture, folder, **tags):
    return [{**fixture.entry(f"Owner/{folder}/{number}.flac", album=ALBUM), "track_number": number, **tags}
            for number in (1, 2)]


def _save(fixture, save, entries):
    if save == "scan":
        fixture.seed(*entries)
    else:
        changed = {**entries[0], "title": "Changed"}
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries={changed["path"]: changed})


def _choose_cover(fixture, entries):
    cover = Path(entries[0]["path"]).parent / "chosen.jpg"
    cover.write_bytes(b"chosen picture")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            """update library.local_albums set cover_path = %s, metadata = metadata || jsonb_build_object(
                 'cover_selection_origin', 'user', 'cover_selection_provenance', 'explicit',
                 'cover_revision', %s::text)""",
            (str(cover), hashlib.sha256(cover.read_bytes()).hexdigest()))
    return str(cover)


def _album_rows(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute("""
            select album.id, album.album_key, album.title, album.cover_path, artist.name as artist,
                   album.metadata ->> 'cover_selection_origin' as cover_origin,
                   (select count(*) from library.local_tracks track where track.album_id = album.id) as tracks,
                   (select max(rating.rating) from app.album_ratings rating
                    where rating.library_id = album.library_id and rating.album_key = album.album_key) as rating
            from library.local_albums album left join library.local_artists artist on artist.id = album.artist_id
            order by album.id""").fetchall()


@pytest.mark.parametrize("save", ["scan", "one changed file"])
def test_the_chosen_cover_and_rating_follow_to_the_right_name(watcher_repair_inventory, monkeypatch, save):
    fixture = watcher_repair_inventory
    entries = _entries(fixture, "Misread")
    _seed_as_earlier(fixture, monkeypatch, entries)
    (before,) = _album_rows(fixture)
    assert before["title"] == WRONG_ALBUM
    _rate_live_album(fixture, before["album_key"])
    cover = _choose_cover(fixture, entries)

    _save(fixture, save, entries)

    (after,) = _album_rows(fixture)
    assert (after["id"], after["title"], after["tracks"]) == (before["id"], "Клин", 2)
    assert after["album_key"] != before["album_key"]
    assert (after["cover_path"], after["cover_origin"], after["rating"]) == (cover, "user", 5)


@pytest.mark.parametrize("save", ["scan", "one changed file"])
def test_an_album_with_a_misread_album_artist_stays_one_album_with_its_choices(
        watcher_repair_inventory, monkeypatch, save):
    """The artist's row is named by the tag's text at every save, so it never splits the album; the readable name is
    what the album is shown under."""
    fixture = watcher_repair_inventory
    entries = _entries(fixture, "Misread Artist", album_artist=ARTIST, artist=ARTIST)
    _seed_as_earlier(fixture, monkeypatch, entries)
    (before,) = _album_rows(fixture)
    assert before["artist"] == ARTIST
    _rate_live_album(fixture, before["album_key"])
    cover = _choose_cover(fixture, entries)

    _save(fixture, save, entries)

    (after,) = _album_rows(fixture)
    assert (after["id"], after["artist"], after["title"], after["tracks"]) == (before["id"], ARTIST, "Клин", 2)
    assert (after["cover_path"], after["cover_origin"], after["rating"]) == (cover, "user", 5)
    cache = {entry["path"]: entry for entry in entries}
    assert [album.album_artist for album in fixture.adapter._build_albums(cache, set())] == ["Группа"]

    # The defect this cures: a later save must not make a second album or move a choice.
    _save(fixture, save, entries)

    (again,) = _album_rows(fixture)
    assert again == after


def _shown(route, path, **query):
    from tests.py.asgi_testing import run_asgi_request

    status, _headers, body = run_asgi_request(route.app, "GET", path, query=query)
    assert status == 200, (path, query, status, body[:300])
    return json.loads(body)


def _gallery_names(route, **query):
    payload = _shown(route, "/view-data", surface="albums", **query)
    view = payload.get("initial_view", payload)
    # A search that selects one artist sends its groups by section alone; the page joins them, as here.
    groups = ([*view["primary_artist_groups"], *view["family_artist_groups"]]
              if view.get("artist_groups_from_selected_sections") else view["artist_groups"])
    return [album["name"] for group in groups for album in group["albums"]]


@pytest.mark.parametrize("save", ["scan", "one changed file"])
def test_the_app_shows_the_right_name_alone_with_the_users_choices(edit_route, monkeypatch, save):  # noqa: F811
    """What the gallery, the artist tree and search answer after the save and the publication it queues, without a
    rescan; and the cover, the rating and the version link the user made are still the album's."""
    from mutagen.id3 import ID3, TALB, TIT2

    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    paths = list(edit_route.entries)
    for path in paths:
        tags = ID3(path)
        tags.add(TALB(encoding=3, text=[ALBUM]))
        tags.save(path)
    with monkeypatch.context() as earlier:
        earlier.setattr(utils, "misread_text_reading", lambda text: None)
        _forget_readings()
        _publish(edit_route, *paths)
        _finish_live_reconciliation(edit_route.config)
        assert _gallery_names(edit_route) == [WRONG_ALBUM], "the album starts under its wrong name"
        tree = _shown(edit_route, "/library/artist-tree", start="0", size="200")
    _forget_readings()
    before = next(row for row in _album_rows(edit_route) if row["tracks"])
    _rate_live_album(edit_route, before["album_key"])
    cover = _choose_cover(edit_route, [{"path": paths[0]}])
    with isolatedPostgres._connect(edit_route.setup_url) as connection:
        connection.execute("""insert into library.manual_versions (library_id, child_key, parent_key)
            select library_id, album_key, 'row artist::the other version' from library.local_albums where id = %s""",
                           (before["id"],))

    if save == "scan":
        PostgresScanCacheAdapter(edit_route.config, connect=isolatedPostgres._connect).save_snapshot(
            {path: _entry(path) for path in paths}, "rows-root-identity", 2.0,
            observed_library_root_ids={"rows-root"})
    else:
        tags = ID3(paths[0])
        tags.add(TIT2(encoding=3, text=["Changed"]))
        tags.save(paths[0])
        _publish(edit_route, paths[0])
    _finish_live_reconciliation(edit_route.config)

    assert _gallery_names(edit_route) == ["Клин"]
    assert _gallery_names(edit_route, q="Клин") == ["Клин"]
    assert _gallery_names(edit_route, q=WRONG_ALBUM) == []
    # The artist's row and its count of albums stay: the tree never counts the album twice.
    assert _shown(edit_route, "/library/artist-tree", start="0", size="200")["artists"] == tree["artists"]
    (after,) = (row for row in _album_rows(edit_route) if row["tracks"])
    assert (after["id"], after["title"], after["tracks"]) == (before["id"], "Клин", 3)
    assert (after["cover_path"], after["cover_origin"], after["rating"]) == (cover, "user", 5)
    with isolatedPostgres._connect(edit_route.setup_url) as connection:
        links = connection.execute("select child_key, parent_key from library.manual_versions").fetchall()
    assert [(link["child_key"], link["parent_key"]) for link in links] == [
        (after["album_key"], "row artist::the other version")]


def _scans(plan):
    """Each scan of a table in the plan: the table and the rows that scan read."""
    own = [(plan["Relation Name"], scanned_table_rows({**plan, "Plans": ()}))] if plan.get("Relation Name") else []
    return own + [scan for child in plan.get("Plans", ()) for scan in _scans(child)]


@pytest.mark.parametrize("analysed", [False, True], ids=["never-analysed", "analysed"])
def test_the_rename_reads_no_whole_table_per_album(no_autovacuum, library, analysed):  # noqa: F811
    """At 6,001 albums, for one renamed album and for 300: a scan may read a table once, never once for each
    renamed album. Its plans are printed for the run's log."""
    from music_app.services.reread_album_names import _RENAME_SQL

    if not analysed:
        _set_statistics(library, analysed=False)
    _seed_albums(library, 6000, analyse=analysed)
    failures = []
    for count in (1, 300):
        with isolatedPostgres._connect(library.setup_url) as connection:
            incoming = connection.execute("""
                select artist.artist_key, artist.artist_key || '::right album ' || n as album_key,
                       'right album ' || n as title, album.release_year, album.metadata ->> 'edition' as edition,
                       jsonb_build_array('bulk track ' || n) as paths, jsonb_build_array(album.title) as earlier_titles,
                       '[]'::jsonb as earlier_artists
                from generate_series(1, %s) n
                join library.local_albums album on album.title = 'bulk album ' || n
                join library.local_artists artist on artist.id = album.artist_id""", (count,)).fetchall()
            assert len(incoming) == count
            parameters = {"reread_albums": json.dumps([dict(row) for row in incoming]), "input_row_count": count}
            document = connection.execute("explain (analyze, format json) " + _RENAME_SQL, parameters).fetchone()
            plan = document["QUERY PLAN"][0]["Plan"]
            renamed = connection.execute(
                "select count(*) as renamed from library.local_albums where title like 'right album %%'",
                {}).fetchone()["renamed"]
            connection.rollback()
        assert renamed == count, "the plan measured must be of a statement that renames"
        reads = _scans(plan)
        print(f"rename of {count} of 6,001 albums, analysed={analysed}: {scanned_table_rows(plan)} rows read, "
              f"by scan {reads}\n{_plan_outline(plan)}")
        # One album is found by key; for many, one pass over a table may be the cheaper read.
        limit = 50 if count == 1 else 6_001 + 10 * count
        failures += [(count, read, limit) for read in reads if read[1] > limit]
    assert not failures, f"(renamed albums, the rows one scan read, limit): {failures}"


def test_an_album_of_another_name_is_not_renamed(watcher_repair_inventory):
    """A stored name that no reading of the tag gives was a different name: the save treats it as today."""
    from music_app.services.reread_album_names import rename_reread_albums
    from music_app.services.scan_cache_persistence import _inventory_rows_from_albums

    fixture = watcher_repair_inventory
    entries = _entries(fixture, "Other")
    fixture.seed(*({**entry, "album": "Another Name"} for entry in entries))
    cache = {entry["path"]: entry for entry in entries}
    _artists, albums, _featured, tracks, _files = _inventory_rows_from_albums(
        cache, fixture.adapter._build_albums(cache, set()))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        rename_reread_albums(connection, albums, tracks, cache)
    assert [row["title"] for row in _album_rows(fixture)] == ["Another Name"]


def test_a_save_without_a_misread_name_sends_no_statement():
    from music_app.services.reread_album_names import rename_reread_albums

    class NoStatement:
        def execute(self, *_args, **_options):
            raise AssertionError("an album whose tags read right needs no statement")

    rename_reread_albums(
        NoStatement(), [{"album_key": "a", "artist_key": "b", "title": "Björn"}],
        [{"album_key": "a", "track_key": "1"}], {"1": {"album": "Björn", "album_artist": "Rósa Sól"}})
