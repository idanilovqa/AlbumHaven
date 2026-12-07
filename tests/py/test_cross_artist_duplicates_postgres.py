"""Owner (2026-12-06), on a real migrated database: "ДДТ • Прекрасная Любовь" (every track by Юрий Шевчук) and
"Юрий Шевчук • Прекрасная любовь" (the same tracks, one retitled) are one album copied twice, found from either
album by the keyed duplicate read and the Problematic Files scope, and ДДТ's album is listed as "Album artist does
not match track artist". An unrelated artist's album of the same title and tracks stays apart. Synthetic tags on a
throwaway database only."""
from __future__ import annotations

from pathlib import PurePath

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_problematic_albums import _indexed_problematic_items, _ready_problematic_index

TITLES = [f"Песня {number}" for number in range(1, 11)]


def _release(fixture, folder, album_artist, track_artist, album, *, retitle=None):
    entries = []
    for number, title in enumerate(TITLES, start=1):
        entry = fixture.entry(f"{folder}/{number:02d}.flac", artist=track_artist, album=album)
        entry.update(album_artist=album_artist, title=retitle if number == 4 and retitle else title,
                     track_number=number, duration_seconds=180 + number * 11, year=2007)
        entries.append(entry)
    return entries


def _seed(fixture):
    fixture.seed(
        *_release(fixture, "ДДТ/Прекрасная Любовь", "ДДТ", "Юрий Шевчук", "Прекрасная Любовь"),
        *_release(fixture, "Юрий Шевчук/Прекрасная любовь", "Юрий Шевчук", "Юрий Шевчук", "Прекрасная любовь",
                  retitle="Живой"),
        *_release(fixture, "Другой/Прекрасная Любовь", "Другой", "Другой", "Прекрасная Любовь"),
    )
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = connection.execute("""
            select distinct albums.id, albums.album_key, files.private_path
            from library.local_albums albums
            join library.local_tracks tracks on tracks.album_id = albums.id and tracks.library_id = albums.library_id
            join library.local_track_files files on files.track_id = tracks.id
        """).fetchall()
    return {PurePath(row["private_path"]).parts[-3]: (int(row["id"]), str(row["album_key"])) for row in rows}


def test_live_a_release_copied_under_its_track_artist_is_a_duplicate_found_from_either_album(
    watcher_repair_inventory,
):
    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository, _load_duplicate_candidate_album_ids,
    )

    fixture = watcher_repair_inventory
    albums = _seed(fixture)
    ddt, shevchuk, other = albums["ДДТ"], albums["Юрий Шевчук"], albums["Другой"]
    repository = PostgresLibraryBrowseRepository(fixture.config)
    with repository._connect_to_database() as connection:
        library_id = int(connection.execute(
            "select library_id from library.local_albums where id = %s", (ddt[0],),
        ).fetchone()["library_id"])
        for requested, twin in ((ddt, shevchuk), (shevchuk, ddt)):
            candidates = _load_duplicate_candidate_album_ids(connection, [requested[1]], repository=repository)
            assert twin[0] in candidates, (requested, candidates)
            assert other[0] not in candidates
            # A tag save or watcher change of either album re-evaluates the other's stored result.
            scope = connection.execute(problematic_index._SCOPE_SQL, {
                "library_id": library_id, "album_ids": [requested[0]], "old_identities": [],
            }).fetchall()
            assert twin[0] in {int(row["album_id"]) for row in scope}
        results = repository.compute_duplicate_results_for_album_keys(connection, [ddt[1], shevchuk[1], other[1]])
    assert results[ddt[1]]["has_duplicate_files"] is True
    assert results[shevchuk[1]]["has_duplicate_files"] is True
    assert other[1] not in results

    database_url = fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]
    _ready_problematic_index(database_url)
    problematic_index.wait_for_background_work()
    listed = {item["album_artist"]: set(item["problem_reasons"]) for item in _indexed_problematic_items(
        database_url, limit=50,
    )}
    assert {"Duplicate files", "Album artist does not match track artist"} <= listed["ДДТ"]
    assert "Duplicate files" in listed["Юрий Шевчук"]
    assert "Album artist does not match track artist" not in listed["Юрий Шевчук"]
    assert not {"Duplicate files", "Album artist does not match track artist"} & listed.get("Другой", set())


def test_live_a_release_copied_under_a_family_linked_artist_is_a_duplicate_found_from_either_album(
    watcher_repair_inventory,
):
    """Owner (2026-12-07): a band and its side project, linked in the Gallery's Artist Family, hold one release
    twice. The keyed read finds each from the other through the stored link (either direction), the stored
    results mark both, and an unlinked artist's identical album stays apart."""
    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository, _load_duplicate_candidate_album_ids,
    )

    fixture = watcher_repair_inventory
    fixture.seed(
        *_release(fixture, "ДДТ/Прекрасная Любовь", "ДДТ", "ДДТ", "Прекрасная Любовь"),
        *_release(fixture, "Шевчук и Ко/Прекрасная любовь", "Шевчук и Ко", "Шевчук и Ко", "Прекрасная любовь",
                  retitle="Живой"),
        *_release(fixture, "Другой/Прекрасная Любовь", "Другой", "Другой", "Прекрасная Любовь"),
    )
    repository = PostgresLibraryBrowseRepository(fixture.config)
    with repository._connect_to_database() as connection:
        albums = {
            PurePath(row["private_path"]).parts[-3]: row
            for row in connection.execute("""
                select distinct albums.id, albums.album_key, albums.artist_id, albums.library_id, files.private_path
                from library.local_albums albums
                join library.local_tracks tracks on tracks.album_id = albums.id
                join library.local_track_files files on files.track_id = tracks.id
            """).fetchall()
        }
        band, side, other = albums["ДДТ"], albums["Шевчук и Ко"], albums["Другой"]
        assert len({band["artist_id"], side["artist_id"], other["artist_id"]}) == 3
        keys = [band["album_key"], side["album_key"], other["album_key"]]
        assert not repository.compute_duplicate_results_for_album_keys(connection, keys)
        connection.execute("""
            insert into library.local_artist_family_links (library_id, artist_id, related_artist_id, source_family)
            values (%s, %s, %s, 'manual')
        """, (band["library_id"], side["artist_id"], band["artist_id"]))
        for requested, twin in ((band, side), (side, band)):
            candidates = _load_duplicate_candidate_album_ids(connection, [requested["album_key"]], repository=repository)
            assert twin["id"] in candidates, (requested, candidates)
            assert other["id"] not in candidates
            scope = connection.execute(problematic_index._SCOPE_SQL, {
                "library_id": requested["library_id"], "album_ids": [requested["id"]], "old_identities": [],
            }).fetchall()
            assert twin["id"] in {int(row["album_id"]) for row in scope}
        results = repository.compute_duplicate_results_for_album_keys(connection, keys)
    assert results[band["album_key"]]["has_duplicate_files"] is True
    assert results[side["album_key"]]["has_duplicate_files"] is True
    assert other["album_key"] not in results
