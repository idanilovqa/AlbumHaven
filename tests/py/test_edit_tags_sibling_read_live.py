"""The Edit Tags save's sibling read: one read of the edited albums' rows against the album payloads (real Postgres).

A media-writing save weighs the edited albums' other tracks as Blank Album evidence. It found them through the
album payloads, then read the file entries of the selected and sibling paths: two reads of the same album rows.
The file entries of every track of the matched albums, from one read, must be the same entries, on hand-made
albums whose payload tracks could differ from the stored rows (CUE tracks, a file missing on disk, duplicate
copies, folded strays) and on generated libraries.
"""
from __future__ import annotations

import random

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_cue_scan_publication_live import _image_with_sheet, _publish_scan
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_stray_fold_committed_read import _albums, _generated_library, _several_sources, _split_copy
from tests.py.test_stray_fold_decision import _album, _refresh_every_album


def _repository(fixture):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    return PostgresLibraryBrowseRepository(fixture.config)


def _payload_read(repository, paths):
    """The save's two reads: the album payloads' track paths, then the entries of those and the selected paths."""
    inventory = set(paths)
    for album in repository.build_album_payloads_by_track_paths(set(paths)):
        inventory.update(
            str(track.get("path") or "").strip() for track in album.get("tracks", [])
            if str(track.get("path") or "").strip()
        )
    return repository.build_track_file_entries_by_paths(inventory)


def _assert_one_read_is_the_payload_read(fixture, selections):
    repository = _repository(fixture)
    for paths in selections:
        assert repository.build_track_file_entries_by_paths(set(paths), album_tracks=True) == _payload_read(
            repository, paths,
        ), sorted(paths)


def _stored_paths(fixture):
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return {row["private_path"] for row in connection.execute(
            "select private_path from library.local_track_files where scan_cache_stale is false")}


def _one_track_of_each_album(fixture):
    return [{sorted(album["paths"])[0]} for album in _albums(fixture).values()]


def _cue_album(fixture, monkeypatch):
    """An album holding a CUE image (one file, two logical tracks) and an ordinary track."""
    plain = fixture.entry("Owner/Plain Album/01.flac", album="Plain Album")
    # A scan publishes over a ready startup baseline, as in test_problematic_cue_sheets_postgres.
    fixture.seed(plain)
    image = _image_with_sheet(fixture, "Mixed", album="Mixed")
    bonus = fixture.entry("Owner/Mixed/bonus.flac", album="Mixed")
    bonus.update(track_number=3)
    _publish_scan(fixture, [plain, image, bonus], monkeypatch)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select count(*) as active from library.cue_programs where is_active").fetchone()[
            "active"] == 1, "the sheet is published"
    return [{bonus["path"]}, {image["path"]}]


def _missing_track(fixture, _monkeypatch):
    """An album one of whose files a scan marked missing."""
    tracks = _album(fixture, "Gone", "Gone")
    fixture.seed(*tracks)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            "update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true'::jsonb)"
            " where private_path = %s", (tracks[2]["path"],),
        )
        connection.commit()
    return [{tracks[0]["path"]}, {tracks[0]["path"], tracks[2]["path"]}]


def _duplicate_copies(fixture, _monkeypatch):
    """An album with a second copy of a track, beside an album holding a copy of it."""
    _split_copy(fixture)
    return _one_track_of_each_album(fixture)


def _folded_stray(fixture, _monkeypatch):
    """A stray folded into the largest of its sources: the stray's and a source's selections."""
    _several_sources(fixture)
    _refresh_every_album(fixture)
    albums = _albums(fixture)
    assert any(album["owner"] for album in albums.values()), "the stray folds"
    return _one_track_of_each_album(fixture) + [set().union(*(album["paths"] for album in albums.values()))]


CASES = {
    "cue_tracks": _cue_album,
    "a_track_missing_on_disk": _missing_track,
    "duplicate_copies": _duplicate_copies,
    "folded_stray": _folded_stray,
}


@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
def test_live_one_read_of_the_album_rows_is_the_payload_read(watcher_repair_inventory, monkeypatch, case):
    fixture = watcher_repair_inventory
    selections = case(fixture, monkeypatch)

    repository = _repository(fixture)
    # Not vacuous: some selection has siblings to find (a one-track stray has none).
    assert any(
        set(repository.build_track_file_entries_by_paths(set(paths), album_tracks=True)) - paths for paths in selections
    ), selections
    _assert_one_read_is_the_payload_read(fixture, selections)


@pytest.mark.parametrize("seed", range(6))
def test_live_generated_libraries_read_the_same_siblings(watcher_repair_inventory, seed):
    fixture = watcher_repair_inventory
    _generated_library(fixture, seed)
    _refresh_every_album(fixture)

    rng = random.Random(seed)
    stored = sorted(_stored_paths(fixture))
    selections = _one_track_of_each_album(fixture) + [set(rng.sample(stored, 3)) for _ in range(10)]
    _assert_one_read_is_the_payload_read(fixture, selections)
