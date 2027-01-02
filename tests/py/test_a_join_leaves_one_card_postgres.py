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
