"""An album stored under the wrong reading of its misread title is one album under the right one after its next save."""
from __future__ import annotations

import pytest

from music_app.services import utils
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401
    _live_album_rows, _rate_live_album, watcher_repair_inventory,
)

STORED = "Клин".encode("utf-8").decode("latin-1")
WRONG = STORED.encode("latin-1").decode("cp1251")


def _forget_readings():
    utils.looks_like_mojibake.cache_clear()
    utils.repair_display_text.cache_clear()


@pytest.mark.parametrize("save", ["scan", "one changed file"])
def test_a_stored_album_takes_the_right_name_and_keeps_its_rating(watcher_repair_inventory, monkeypatch, save):
    fixture = watcher_repair_inventory
    entries = [
        {**fixture.entry(f"Owner/Misread/{number}.flac", album=STORED), "track_number": number} for number in (1, 2)
    ]
    # The album as an earlier version stored it: without the certain reading.
    with monkeypatch.context() as earlier:
        earlier.setattr(utils, "misread_text_reading", lambda text: None)
        _forget_readings()
        fixture.seed(*entries)
    _forget_readings()
    albums, _members = _live_album_rows(fixture)
    assert [row["title"] for row in albums.values()] == [WRONG]
    _rate_live_album(fixture, next(iter(albums)))

    if save == "scan":
        fixture.seed(*entries)
    else:
        changed = {**entries[0], "title": "Changed"}
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries={changed["path"]: changed})

    albums, members = _live_album_rows(fixture)
    assert [row["title"] for row in albums.values()] == ["Клин"]
    assert set(members) == {entry["path"] for entry in entries}
    assert set(members.values()) == set(albums), "both files stay in the one album"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        ratings = connection.execute("select album_key, rating from app.album_ratings").fetchall()
    assert {(row["album_key"], int(row["rating"])) for row in ratings if row["album_key"] in albums} == {
        (next(iter(albums)), 5)}
