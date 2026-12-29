"""Bounded-interaction contract: an album publication asks the disk about a fixed number of chosen covers at most.

Owner (2026-12-07): a user's chosen picture that is gone from its stored path is shown as absent. The watcher's
album publication (_publish_album_credits) learns that before its lock (_prove_covers_of_snapshot), which a user's save
waits for. Under the lock: never a folder listing or a read of the chosen bytes, and at most _COVER_CHECKS_UNDER_LOCK
stats, however many albums it publishes. Throwaway database and generated files only.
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


def _publish(
    fixture, monkeypatch, album_count: int, *, renamed: str | None = None, before_the_lock: OperationCounts | None = None,
    proofs_are: str | None = None,
) -> OperationCounts:
    """Publish ``album_count`` albums with a chosen cover each. ``_ABSENT`` of the covers are gone, or, with
    ``renamed``, each album's folder (or the one folder above them all) has another name than the stored paths.
    ``before_the_lock`` counts what the proofs cost; the answer counts the publication alone, which holds the lock.
    ``proofs_are``: "missing" for every album (a silent drive), or "outdated", as when the user chose anew since."""
    from music_app.services.chosen_cover_files import CoverProof
    from music_app.services.publication_cancellation import NO_CANCELLATION
    from music_app.services.scan_cache_persistence import (
        _prove_covers_of_snapshot, _publish_album_credits, _synchronize_album_cover_file_entries_sql,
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
    proofs = {"missing": {}, "outdated": {album_id: CoverProof("an earlier choice", None) for album_id, _key in album_ids},
              None: None}[proofs_are]
    with fixture.adapter._connect_to_database() as connection:
        if before_the_lock is not None:
            keys = dict(zip((key for _id, key in album_ids), entries))
            with count_filesystem_and_media(monkeypatch, before_the_lock):
                proofs = _prove_covers_of_snapshot(
                    connection, {key: [entry["path"]] for key, entry in keys.items()}, NO_CANCELLATION)
        with count_filesystem_and_media(monkeypatch, counts):
            _publish_album_credits(
                connection, fixture.adapter._build_albums, set(), {key for _id, key in album_ids},
                with_cover_and_year=True, cover_proofs=proofs,
            )
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        shown = {
            row["title"]: row["cover_path"]
            for row in connection.execute(
                "select title, cover_path from library.local_albums where title = any(%(titles)s)",
                {"titles": list(covers)},
            ).fetchall()
        }
    noticed = set() if proofs_are == "missing" else set(absent)
    assert {title for title, path in shown.items() if path is None} == noticed, "only the absent choices"
    assert all(shown[title] == str(covers[title]) for title in covers if title not in noticed)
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
def test_renamed_folders_are_searched_before_the_lock(watcher_repair_inventory, monkeypatch, capsys, renamed):
    """Before the lock, per album: one look at the old place, one at the new one and one read of the file there. A
    missing folder is listed once, and so is each folder above it, however many albums it held. The file that was read
    is looked at once more at the end. Under the lock, which a user's save waits for, the disk is not asked."""
    for size in (10, 200):
        counts = OperationCounts()
        locked = _publish(watcher_repair_inventory, monkeypatch, size, renamed=renamed, before_the_lock=counts)
        with capsys.disabled():
            for when, spent in (("before the lock", counts), ("under the lock", locked)):
                print(f"\nCD {renamed} renamed, {size} albums, {when}: {spent.stat_calls} stats, "
                      f"{spent.open_calls} reads, {spent.filesystem_enumerations} folder listings")
        assert (locked.stat_calls, locked.open_calls, locked.filesystem_enumerations) == (0, 0, 0)
        assert (counts.stat_calls, counts.open_calls) == (3 * size, size)
        assert counts.filesystem_enumerations <= 3 + (size if renamed == "each album" else 0)


@pytest.mark.parametrize(("proofs_are", "checks"), [("missing", 0), ("outdated", 20)])
def test_albums_without_a_valid_proof_never_multiply_the_checks_under_the_lock(
    watcher_repair_inventory, monkeypatch, proofs_are, checks,
):
    """An album that got no proof keeps its choice unasked until the next scan. A choice the user changed since its
    proof is asked about, up to the fixed number."""
    for size in (200, 1_000):
        locked = _publish(watcher_repair_inventory, monkeypatch, size, proofs_are=proofs_are)
        assert (locked.stat_calls, locked.open_calls, locked.filesystem_enumerations) == (checks, 0, 0), size


def test_absent_choices_above_the_checks_under_the_lock_stay_until_the_next_scan(watcher_repair_inventory):
    """A save writes 25 albums whose chosen pictures are all gone: 20 are asked about and shown as absent, the other
    choices stay exactly as they are, and the next scan, which asks before the lock, shows those as absent too."""
    from music_app.services.publication_cancellation import NO_CANCELLATION
    from music_app.services.scan_cache_persistence import _prove_covers_of_snapshot, _publish_album_credits

    fixture = watcher_repair_inventory
    entries = [fixture.entry(f"Owner/Gone {index:02d}/01.flac", album=f"Gone {index:02d}") for index in range(25)]
    fixture.seed(*entries)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for entry in entries:
            folder = Path(entry["path"]).parent
            folder.mkdir(parents=True, exist_ok=True)
            connection.execute(
                """
                update library.local_albums
                set cover_path = %s, metadata = metadata || jsonb_build_object(
                  'cover_selection_origin', 'user', 'cover_selection_provenance', 'explicit',
                  'cover_revision', %s::text)
                where title = %s
                """, (str(folder / "chosen.jpg"), hashlib.sha256(b"chosen").hexdigest(), entry["album"]))

    def albums():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return {row["album_key"]: row for row in connection.execute(
                "select album_key, title, cover_path, metadata from library.local_albums where title like 'Gone %'")}

    def publish(*, proves):
        with fixture.adapter._connect_to_database() as connection:
            proofs = _prove_covers_of_snapshot(connection, paths, NO_CANCELLATION) if proves else None
            _publish_album_credits(connection, fixture.adapter._build_albums, set(), set(paths),
                                   with_cover_and_year=True, cover_proofs=proofs)

    before = albums()
    track_paths = {entry["album"]: [entry["path"]] for entry in entries}
    paths = {key: track_paths[row["title"]] for key, row in before.items()}
    assert len(before) == 25

    publish(proves=False)
    saved = albums()
    unasked = {key for key, row in saved.items() if row["cover_path"]}
    assert len(unasked) == 5
    for key in unasked:
        assert saved[key]["cover_path"] == before[key]["cover_path"]
        assert saved[key]["metadata"]["cover_revision"] == before[key]["metadata"]["cover_revision"]
        assert "absent_cover" not in saved[key]["metadata"]

    publish(proves=True)
    assert [key for key, row in albums().items() if row["cover_path"]] == []
    assert all(row["metadata"]["cover_selection_origin"] == "user" for row in albums().values()), "still the user's choice"
