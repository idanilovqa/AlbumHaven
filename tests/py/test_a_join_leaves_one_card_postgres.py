"""Joining two albums by a save leaves one card: the emptied album is in no gallery page, artist page or search as soon
as the save has committed, before any background owner runs (real Postgres). So a reload in that moment shows one card
too. The number beside the artist in the tree follows with the gallery's publication, which the save queues at its end.

- "published": the save publishes its own albums.
- "deferred": another transaction's library-wide mark is not drained yet, so the save's publication waits.
- "behind": the gallery the reader opens is one generation behind, so the save's patch leaves it to the background.
"""
from __future__ import annotations

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_always_save_postgres import (  # noqa: F401 (live fixtures)
    ALBUM,
    _hold_background_owners,
    _hold_library_wide_marker,
    _lower_one_header,
    _rename,
    _rows,
    library,
    no_autovacuum,
)
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

TARGET = "Second Harbor"


def _shown(fixture):
    """The album names a reload shows: the gallery's cards, a search for either album, and the artist's tree count."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)

    def names(payload):
        return sorted(str(album.get("name")) for group in payload.get("artist_groups") or []
                      for album in group.get("albums") or [])

    gallery = repository.build_root_startup_preview_payload(query_params={"gallery_page_size": 50})
    artist = repository.build_selected_artist_payload(query_params={"artist": "Owner"})
    return {
        "gallery": names(gallery),
        "artist": names(artist),
        "search emptied": names(repository.build_search_payload(query_params={"q": ALBUM, "surface": "albums"})),
        "search joined": names(repository.build_search_payload(query_params={"q": TARGET, "surface": "albums"})),
        "tree": [(row.get("artist"), row.get("count")) for row in
                 repository.build_root_sidebar_payload()["artists_sidebar"]],
    }


@pytest.mark.parametrize("state", ["published", "deferred", "behind"])
def test_live_joining_two_albums_leaves_one_card_before_any_background_work(library, monkeypatch, state):
    fixture = library
    target = fixture.entry(f"Owner/{TARGET}/01.flac", album=TARGET)
    fixture.seed(*fixture.tracks, target)
    before = _shown(fixture)
    assert before["gallery"] == sorted([ALBUM, TARGET]), before
    if state == "behind":
        _lower_one_header(fixture)
    owners = (_hold_library_wide_marker(fixture, monkeypatch) if state == "deferred"
              else _hold_background_owners(monkeypatch))

    _rename(fixture, TARGET)

    # The renamed album's row may be kept, empty, for its songs' return: the albums are those that hold a song.
    [left] = _rows(fixture, "select title from library.local_albums where title = any(%s)"
                            " and exists (select 1 from library.local_tracks held"
                            "             where held.album_id = local_albums.id)", ([ALBUM, TARGET],))
    assert left["title"] == TARGET
    at_once = _shown(fixture)
    owners.run_owners()
    settled = _shown(fixture)
    assert before["tree"] == [("Owner", 2)], before
    assert settled["gallery"] == settled["artist"] == settled["search joined"] == [TARGET], settled
    assert settled["tree"] == [("Owner", 1)], settled
    assert [artist for artist, _count in at_once.pop("tree")] == ["Owner"]
    settled.pop("tree")
    assert at_once == settled, "a reload right after the save shows other cards than after the background work"


def _kept_without_songs(fixture):
    return [row["title"] for row in _rows(fixture, """
        select albums.title from library.local_albums_without_songs kept
        join library.local_albums albums
          on albums.library_id = kept.library_id and albums.album_key = kept.album_key
        order by albums.title""")]


def _joined(fixture, monkeypatch, *, after_seed=None):
    """The saved album renamed onto another that holds a song, and the background work of that save done: its row
    is kept without songs and no page shows its card."""
    target = fixture.entry(f"Owner/{TARGET}/01.flac", album=TARGET)
    fixture.seed(*fixture.tracks, target)
    if after_seed is not None:
        after_seed()
    owners = _hold_background_owners(monkeypatch)
    _rename(fixture, TARGET)
    assert _kept_without_songs(fixture) == [ALBUM]
    assert _shown(fixture)["gallery"] == [TARGET], "the card is gone with the save"
    owners.run_owners()
    assert _kept_without_songs(fixture) == [ALBUM], "a publication of an album without songs keeps the row"
    assert _shown(fixture)["gallery"] == [TARGET]
    return target, owners


def _assert_shown_again(fixture):
    assert _kept_without_songs(fixture) == [], "the album holds songs: the publication forgot it was kept"
    shown = _shown(fixture)
    assert shown["gallery"] == shown["artist"] == sorted([ALBUM, TARGET]), shown


def test_live_an_album_renamed_back_from_a_join_is_shown_again_by_the_saves_publication(library, monkeypatch):
    fixture = library
    _target, owners = _joined(fixture, monkeypatch)

    _rename(fixture, ALBUM)
    owners.run_owners()

    _assert_shown_again(fixture)


def test_live_a_new_file_of_an_album_kept_without_songs_shows_the_album_again(library, monkeypatch):
    """A watcher pass finds a file tagged with the kept album: the album holds a song and its card is back."""
    from tests.py.test_isolated_postgres_live import _finish_live_reconciliation

    fixture = library
    _target, owners = _joined(fixture, monkeypatch)
    found = fixture.entry(f"Owner/{ALBUM}/04.flac", album=ALBUM)

    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={found["path"]: found})
    owners.run_owners()
    _finish_live_reconciliation(fixture.config)

    _assert_shown_again(fixture)


def test_live_a_full_scan_that_finds_a_file_of_an_album_kept_without_songs_shows_the_album_again(
        library, monkeypatch):
    fixture = library
    target, _owners = _joined(fixture, monkeypatch)
    found = fixture.entry(f"Owner/{ALBUM}/04.flac", album=ALBUM)

    fixture.seed(*fixture.tracks, target, found)

    _assert_shown_again(fixture)


def test_live_a_save_whose_album_is_merged_into_one_kept_without_songs_shows_that_album_again(library, monkeypatch):
    """The kept album's stored key is not the one its tags give (an album stored by an earlier key rule), so a save
    that names it writes a second row of the same identity, and the save's merge of the two gives the song to
    the older row: the one kept without songs."""
    from tests.py.test_isolated_postgres_live import _finish_live_reconciliation

    fixture = library
    kept = {}

    def store_by_an_earlier_key():
        [row] = _rows(fixture, "update library.local_albums set album_key = album_key || '::canonical-artist'"
                               " where title = %s returning id, album_key", (ALBUM,))
        kept.update(row)
        _finish_live_reconciliation(fixture.config)
        assert _shown(fixture)["gallery"] == sorted([ALBUM, TARGET]), "the fixture: both albums are shown"

    target, owners = _joined(fixture, monkeypatch, after_seed=store_by_an_earlier_key)
    previous = {target["path"]: dict(target)}
    updated = {target["path"]: {**target, "album": ALBUM}}
    options = dict(changed_paths=set(previous), previous_file_entries=previous, updated_file_entries=updated,
                   changed_field_names={"album"})

    fixture.adapter.validate_structural_tag_edit(**options)
    fixture.adapter.persist_structural_tag_edit(**options)
    owners.run_owners()

    albums = _rows(fixture, """
        select albums.id, albums.album_key, count(tracks.id) as songs from library.local_albums albums
        left join library.local_tracks tracks on tracks.album_id = albums.id
        where albums.title = %s group by albums.id""", (ALBUM,))
    assert [(row["id"], row["album_key"], row["songs"]) for row in albums] == [(kept["id"], kept["album_key"], 1)], (
        "the two rows of one identity were merged into the older one, which was kept without songs")
    _assert_shown_again(fixture)
