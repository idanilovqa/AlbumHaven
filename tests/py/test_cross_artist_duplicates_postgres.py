"""Owner (2026-12-06), on a real migrated database: "ДДТ • Прекрасная Любовь" (every track by Юрий Шевчук) and
"Юрий Шевчук • Прекрасная любовь" (the same tracks, one retitled) are one album copied twice, found from either
album by the keyed duplicate read and the Problematic Files scope, and ДДТ's album is listed as "Album artist does
not match track artist". An unrelated artist's album of the same title and tracks stays apart. Synthetic tags on a
throwaway database only."""
from __future__ import annotations

from pathlib import Path, PurePath

import pytest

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


@pytest.mark.parametrize("table, source, linked", [
    ("local_artist_family_links", "manual", True),
    ("local_artist_family_links_current", "musicbrainz_family", True),
    ("local_artist_family_links_current", "discogs_family", True),
    ("local_artist_family_links", "folder_derived_runtime", False),
    ("local_artist_family_links_current", "folder_derived_current_v11", False),
])
def test_live_a_release_copied_under_a_family_linked_artist_is_a_duplicate_found_from_either_album(
    watcher_repair_inventory, table, source, linked,
):
    """Owner (2026-12-07): a band and its side project, linked in the Gallery's Artist Family, hold one release
    twice. The keyed read finds each from the other through the stored link (either direction), the stored
    results mark both, and an unlinked artist's identical album stays apart. A link an older version guessed from
    folders joins nothing."""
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
        connection.execute(f"""
            insert into library.{table} (library_id, artist_id, related_artist_id, source_family)
            values (%s, %s, %s, %s)
        """, (band["library_id"], side["artist_id"], band["artist_id"], source))
        for requested, twin in ((band, side), (side, band)):
            candidates = _load_duplicate_candidate_album_ids(connection, [requested["album_key"]], repository=repository)
            assert (twin["id"] in candidates) is linked, (requested, candidates)
            assert other["id"] not in candidates
            scope = connection.execute(problematic_index._SCOPE_SQL, {
                "library_id": requested["library_id"], "album_ids": [requested["id"]], "old_identities": [],
            }).fetchall()
            assert (twin["id"] in {int(row["album_id"]) for row in scope}) is linked
        results = repository.compute_duplicate_results_for_album_keys(connection, keys)
    if not linked:
        assert not results
        return
    assert results[band["album_key"]]["has_duplicate_files"] is True
    assert results[side["album_key"]]["has_duplicate_files"] is True
    assert other["album_key"] not in results


def test_live_linking_two_artists_in_the_artist_family_marks_both_albums_so_their_stored_results_follow(
    watcher_repair_inventory,
):
    """Owner rule (2026-11-19): stored duplicate results stay current album by album through the journal. A
    family link written after the results are stored marks the albums of both its artists (a metadata-only
    rewrite and a legacy folder-derived link mark nothing), and the next drain lists both copies as "Duplicate
    files" with no rescan or version bump. Removing the link marks them again and the marker goes."""
    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    fixture.seed(
        *_release(fixture, "ДДТ/Прекрасная Любовь", "ДДТ", "ДДТ", "Прекрасная Любовь"),
        *_release(fixture, "Шевчук и Ко/Прекрасная любовь", "Шевчук и Ко", "Шевчук и Ко", "Прекрасная любовь",
                  retitle="Живой"),
        *_release(fixture, "Другой/Прекрасная Любовь", "Другой", "Другой", "Прекрасная Любовь"),
    )
    database_url = fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]

    def settle():
        _ready_problematic_index(database_url)
        problematic_index.wait_for_background_work()

    def duplicates():
        return {item["album_artist"] for item in _indexed_problematic_items(database_url, limit=50)
                if "Duplicate files" in item["problem_reasons"]}

    def marked(connection):
        return {int(row["album_id"]) for row in connection.execute(
            "select album_id from library.problematic_index_dirty_albums").fetchall()}

    settle()
    assert duplicates() == set()
    repository = PostgresLibraryBrowseRepository(fixture.config)
    with repository._connect_to_database() as connection:
        albums = {row["name"]: row for row in connection.execute("""
            select artists.name, albums.id, albums.artist_id, albums.library_id
            from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id
        """).fetchall()}
        band, side, other = albums["ДДТ"], albums["Шевчук и Ко"], albums["Другой"]
        link = """
            insert into library.local_artist_family_links (library_id, artist_id, related_artist_id, source_family)
            values (%s, %s, %s, %s)
        """
        connection.execute("delete from library.problematic_index_dirty_albums")
        for folder_source in ("folder_derived_runtime", "folder_derived_current_v11"):
            connection.execute(link, (band["library_id"], band["artist_id"], other["artist_id"], folder_source))
        assert marked(connection) == set(), "a link guessed from folders is no family"
        connection.execute(link, (band["library_id"], side["artist_id"], band["artist_id"], "manual"))
        assert marked(connection) == {band["id"], side["id"]}
        marks_xid = "select album_id, marked_xid::text from library.problematic_index_dirty_albums order by album_id"
        connection.commit()
        before = connection.execute(marks_xid).fetchall()
        connection.execute("""
            update library.local_artist_family_links set metadata = '{"note": "unchanged link"}'::jsonb
            where source_family = 'manual'
        """)
        assert connection.execute(marks_xid).fetchall() == before, "a metadata-only rewrite changes no link"
        connection.commit()
    settle()
    assert duplicates() == {"ДДТ", "Шевчук и Ко"}

    with repository._connect_to_database() as connection:
        connection.execute("delete from library.local_artist_family_links where source_family = 'manual'")
        assert marked(connection) == {band["id"], side["id"]}
        connection.commit()
    settle()
    assert duplicates() == set()


def test_live_a_family_link_change_in_a_save_marks_only_title_matches_at_production_cardinality(
    watcher_repair_inventory,
):
    """FTC-TAGS-026P (heavy-gates run 47961841943): correcting a typo artist relinked it with ДДТ, and the link
    trigger marked all of ДДТ's albums, so the save stored duplicate results for 62 albums before its commit
    (the Postgres commit took 1061 ms against a 900 ms ceiling). A link changes only the albums its two artists
    share a folded title for: the marks, and the save's duplicate-result statements and rows, stay those two
    albums whatever the size of either artist's discography."""
    from music_app.services import saved_duplicate_results
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from tests.py.bounded_interactions import CountingConnection, OperationCounts

    fixture = watcher_repair_inventory
    database_url = fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]
    config = {**fixture.config, "ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED": "1"}
    repository = PostgresLibraryBrowseRepository(config)

    def measure(band_albums):
        fixture.seed(
            *_release(fixture, "ДДТ/Прекрасная Любовь", "ДДТ", "ДДТ", "Прекрасная Любовь"),
            *_release(fixture, "Шевчук и Ко/Прекрасная любовь", "Шевчук и Ко", "Шевчук и Ко", "Прекрасная любовь",
                      retitle="Живой"),
            *(
                {**fixture.entry(f"ДДТ/Альбом {number:03d}/01.flac", artist="ДДТ", album=f"Альбом {number:03d}"),
                 "album_artist": "ДДТ", "year": 1990}
                for number in range(band_albums)
            ),
        )
        _ready_problematic_index(database_url)
        with repository._connect_to_database() as connection:
            albums = connection.execute("""
                select albums.id, albums.title, albums.artist_id, albums.library_id, artists.name
                from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id
            """).fetchall()
            assert sum(row["name"] == "ДДТ" for row in albums) == band_albums + 1
            band, side = (next(row for row in albums if row["name"] == name and row["title"].startswith("Прекрасная"))
                          for name in ("ДДТ", "Шевчук и Ко"))
            connection.execute("delete from library.problematic_index_dirty_albums")
            connection.commit()
            # What the enrichment worker writes when an artist becomes family.
            connection.execute("""
                insert into library.local_artist_family_links_current
                  (library_id, artist_id, related_artist_id, source_family)
                values (%s, %s, %s, 'musicbrainz_family')
            """, (band["library_id"], side["artist_id"], band["artist_id"]))
            marked = {int(row["album_id"]) for row in connection.execute("""
                select album_id from library.problematic_index_dirty_albums
                where marked_xid = pg_current_xact_id() and album_id <> 0
            """).fetchall()}
            counts = OperationCounts()
            saved_duplicate_results.write_saved_duplicate_results(CountingConnection(connection, counts), config)
            stored = {int(row["album_id"]) for row in connection.execute("""
                select album_id from library.album_duplicate_results
                where xmin::text = mod(pg_current_xact_id()::text::bigint, 4294967296)::text
            """).fetchall()}
            connection.rollback()
        return {band["id"], side["id"]}, marked, stored, counts

    small_pair, small_marked, small_stored, small = measure(4)
    large_pair, large_marked, large_stored, large = measure(250)
    assert small_marked == small_pair and large_marked == large_pair, "only the shared title is marked"
    assert small_stored == small_pair and large_stored == large_pair, "the save stores results for those two only"
    for metric in ("sql_statements", "returned_rows", "affected_rows"):
        assert getattr(large, metric) == getattr(small, metric), (
            f"{metric} grew from {getattr(small, metric)} at 4 band albums to {getattr(large, metric)} at 250")
    # Two albums of ten tracks: the scope, their source rows and two upserts.
    assert large.sql_statements <= 10 and large.affected_rows <= 2 and large.returned_rows <= 31, large


def test_live_the_whole_library_backfill_lists_an_album_whose_only_problem_is_its_track_artist(
    watcher_repair_inventory,
):
    """Owner (2026-12-07, "I see no such type"): the backfill evaluates only the albums its SQL prefilter
    selects, and the prefilter had no arm for "Album artist does not match track artist". An album whose only
    problem is that one (cover, year, track numbers and tags complete, no copy) was never listed after a
    backfill. A clean album of the same shape stays unlisted, so cover and tags give neither another reason."""
    from music_app.services import problematic_index

    fixture = watcher_repair_inventory

    def clean_release(folder, album_artist, track_artist, album):
        cover = PurePath(fixture.roots[0]["path"]) / folder / "cover.jpg"
        Path(cover).parent.mkdir(parents=True, exist_ok=True)
        Path(cover).write_bytes(b"cover fixture")
        return [{**entry, "cover_path": str(cover)}
                for entry in _release(fixture, folder, album_artist, track_artist, album)]

    fixture.seed(
        *clean_release("ДДТ/Прекрасная Любовь", "ДДТ", "Юрий Шевчук", "Прекрасная Любовь"),
        *clean_release("Чистый/Чистый альбом", "Чистый", "Чистый", "Чистый альбом"),
    )
    database_url = fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]
    _ready_problematic_index(database_url)
    problematic_index.wait_for_background_work()
    listed = {item["album_artist"]: item["problem_reasons"] for item in _indexed_problematic_items(
        database_url, limit=50,
    )}
    assert "Чистый" not in listed, listed
    assert listed.get("ДДТ") == ["Album artist does not match track artist"], listed
