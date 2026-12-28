"""An album stored under the wrong reading of its misread name takes the right one at its next save, as the same album:
the cover and the ratings the user chose stay on it, and no second row is left."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from music_app.services import utils
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401
    _rate_live_album, watcher_repair_inventory,
)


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
