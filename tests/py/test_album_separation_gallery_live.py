"""The background separation pass publishes its albums while a gallery scope is behind an earlier scan: neither its own
albums nor the scan's stay missing on the gallery. On isolated PostgreSQL."""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_album_bonus_join_scan_live import _albums, _entries
from tests.py.test_album_whole_discs_live import CUT, _match
from tests.py.test_gallery_membership_catch_up_postgres import (
    _found_by_a_scan,
    _save_during_the_catch_up,
    _settle,
    _shown,
)
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from music_app.services.album_separation_drain import drain


def _two_discs_to_join(fixture):
    """A scope behind a scan, and two discs decided to be one album since: what the pass publishes. Returns the
    scope, the scan's album and the joined disc's."""
    from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins

    fixture.seed(*_entries(fixture, CUT[0], 4, folder="Solenium One"),
                 *_entries(fixture, CUT[1], 3, folder="Solenium Two"))
    behind, found = _found_by_a_scan(fixture, "Found By The Scan")
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        discs = _albums(connection, *CUT)
        first, second = (discs[title] for title in CUT)
        outcome, now = _match(connection, [first, second])
        _store_bonus_joins(connection, [outcome], [first["id"], second["id"]], now)
        connection.commit()
    assert not _shown(fixture, behind, found) and _shown(fixture, behind, second["album_key"])
    return behind, found, second["album_key"]


def test_live_the_pass_during_a_quick_scans_catch_up_does_not_lose_the_scans_albums(
        watcher_repair_inventory, monkeypatch):
    from music_app.services.gallery_projection_postgres import refresh_gallery_after_quick_scan

    fixture = watcher_repair_inventory
    behind, found, joined = _two_discs_to_join(fixture)
    waiting = _save_during_the_catch_up(
        monkeypatch, lambda: drain(fixture.config, connect=isolatedPostgres._connect))

    result = refresh_gallery_after_quick_scan(fixture.config, connect=isolatedPostgres._connect)
    _settle(fixture, timeout=5)

    assert waiting == [], "the pass ran during the catch-up"
    assert _shown(fixture, behind, found), f"the scan's album is missing on the gallery: {result}"
    assert not _shown(fixture, behind, joined), "the joined disc has no card of its own"


def test_live_the_pass_brings_its_albums_to_a_scope_that_was_behind(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    behind, found, joined = _two_discs_to_join(fixture)

    drain(fixture.config, connect=isolatedPostgres._connect)
    _settle(fixture, timeout=5)

    assert not _shown(fixture, behind, joined), "the joined disc still has a card of its own"
    assert _shown(fixture, behind, found)
