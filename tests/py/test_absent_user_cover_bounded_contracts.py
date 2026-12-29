"""Bounded-interaction contract: an album publication checks the disk only for a user's choice it did not read.

Owner (2026-12-07): a user's chosen picture that is gone from its stored path is shown as absent. The watcher's
album publication (_publish_album_credits) learns that per album: one stat per kept choice in the album's own
folder, never a folder listing or a read of the chosen bytes (a read only for a choice outside the album's
folders). Throwaway database and generated files only.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

_PUBLISH = "py:services/scan_cache_persistence.py#_publish_album_credits"
_ABSENT = 2


def _publish(fixture, monkeypatch, album_count: int, *, renamed: str | None = None) -> OperationCounts:
    """Publish ``album_count`` albums with a chosen cover each. ``_ABSENT`` of the covers are gone, or, with
    ``renamed``, each album's folder (or the one folder above them all) has another name than the stored paths."""
    from music_app.services.scan_cache_persistence import (
        _publish_album_credits, _synchronize_album_cover_file_entries_sql,
    )
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    entries, covers = [], {}
    for index in range(album_count):
        entry = fixture.entry(f"Owner/Size {album_count}/Album {index:04d}/01.flac", album=f"S{album_count} A{index:04d}")
        cover = Path(entry["path"]).parent / "chosen.jpg"
        cover.write_bytes(f"chosen picture {album_count} {index}".encode())
        entries.append(entry)
        covers[entry["album"]] = cover
    fixture.seed(*entries)
    stored = dict(covers)
    if renamed == "each album":
        stored = {title: path.parent.with_name(f"Was {path.parent.name}") / path.name for title, path in covers.items()}
    elif renamed == "their parent":
        stored = {title: path.parents[1].with_name(f"Was {album_count}") / path.parent.name / path.name
                  for title, path in covers.items()}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        album_ids = []
        for title, cover in covers.items():
            row = connection.execute(
                """
                update library.local_albums
                set cover_path = %(path)s,
                    metadata = metadata || jsonb_build_object(
                      'cover_selection_origin', 'user', 'cover_selection_provenance', 'explicit',
                      'cover_revision', %(revision)s::text)
                where title = %(title)s
                returning id, album_key
                """,
                {"path": str(stored[title]), "revision": hashlib.sha256(cover.read_bytes()).hexdigest(), "title": title},
            ).fetchone()
            album_ids.append((row["id"], row["album_key"]))
        # The tracks' scan entries carry their album's choice, as a cover save leaves them.
        connection.execute(_synchronize_album_cover_file_entries_sql(by_album_ids=True),
                           {"album_ids": [album_id for album_id, _key in album_ids]})
    absent = [] if renamed else list(covers)[:_ABSENT]
    for title in absent:
        covers[title].unlink()  # outside the app

    counts = OperationCounts()
    with fixture.adapter._connect_to_database() as connection:
        with count_filesystem_and_media(monkeypatch, counts):
            _publish_album_credits(
                connection, fixture.adapter._build_albums, set(), {key for _id, key in album_ids},
                with_cover_and_year=True,
            )
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        shown = {
            row["title"]: row["cover_path"]
            for row in connection.execute(
                "select title, cover_path from library.local_albums where title = any(%(titles)s)",
                {"titles": list(covers)},
            ).fetchall()
        }
    assert {title for title, path in shown.items() if path is None} == set(absent), "only the absent choices"
    assert all(shown[title] == str(covers[title]) for title in covers if title not in absent)
    return counts


def test_an_album_publication_checks_the_disk_only_for_absent_user_choices(watcher_repair_inventory, monkeypatch):
    from tests.py.bounded_interactions import _checked_in_entries

    entry = _checked_in_entries()[_PUBLISH]
    measure_scale_pair(
        interaction_id=_PUBLISH,
        small=entry["cardinalities"]["small"],
        large=entry["cardinalities"]["production"],
        run=lambda size: _publish(watcher_repair_inventory, monkeypatch, size),
        budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )


@pytest.mark.parametrize("renamed", ["each album", "their parent"])
def test_renamed_folders_cost_the_same_disk_work_for_each_album(watcher_repair_inventory, monkeypatch, capsys, renamed):
    """Per album: one look at the old place, one at the new one and one read of the file there. A missing folder is
    listed once, and so is each folder above it, however many albums it held."""
    for size in (10, 200):
        counts = _publish(watcher_repair_inventory, monkeypatch, size, renamed=renamed)
        with capsys.disabled():
            print(f"\nCD {renamed} renamed, {size} albums: {counts.stat_calls} stats, {counts.open_calls} reads, "
                  f"{counts.filesystem_enumerations} folder listings")
        assert (counts.stat_calls, counts.open_calls) == (2 * size, size)
        assert counts.filesystem_enumerations <= 3 + (size if renamed == "each album" else 0)
