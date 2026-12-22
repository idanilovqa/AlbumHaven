"""Real persistence checks for complete targeted album aggregates."""

from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.golden_covers import write_golden_cover
from tests.py.test_isolated_postgres_live import _finish_live_startup, watcher_repair_inventory


@pytest.mark.parametrize("retag", ["edition", "separated_year", "ordinary_year"])
def test_targeted_external_identity_retag_matches_full_scan(watcher_repair_inventory, retag):
    from music_app.services.library import build_albums_from_file_cache

    fixture = watcher_repair_inventory
    changed = {**fixture.entry("Owner/Changed/song.flac"), "year": 2000}
    retained = {**fixture.entry("Owner/Retained/song.flac"), "year": 2000}
    separate_keys = {"owner::repair album"} if retag == "separated_year" else set()
    if separate_keys:
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute("""
                insert into library.separate_releases (library_id, release_key, metadata)
                select id, 'owner::repair album', '{"source":"owner"}'::jsonb
                from library.libraries where library_kind = 'local' and name = 'Local Library'
            """)
    previous = {item["path"]: item for item in (changed, retained)}
    initial_albums = build_albums_from_file_cache(previous, separate_keys)
    assert len(initial_albums) == 1
    initial_album_key = initial_albums[0].key
    fixture.adapter.save_snapshot(
        previous, "watcher-identity", 1.0,
        separate_release_keys=separate_keys, observed_library_root_ids={"repair-main"},
    )
    _finish_live_startup(fixture.config)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        established_album_id = connection.execute(
            "select id from library.local_albums where album_key = %s",
            (initial_album_key,),
        ).fetchone()["id"]
    replacement = {**changed, **({"edition": "Deluxe"} if retag == "edition" else {"year": 2001})}
    expected_albums = build_albums_from_file_cache(
        {**previous, changed["path"]: replacement}, separate_keys,
    )
    expected_membership = {str(track.path): album.key for album in expected_albums for track in album.tracks}
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={changed["path"]: replacement},
    )
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        rows = connection.execute("""
            select file.private_path, album.id as album_id, album.album_key,
                   album.release_year, album.metadata
            from library.local_track_files file
            join library.local_tracks track on track.id = file.track_id
            join library.local_albums album on album.id = track.album_id
            where file.scan_cache_stale is false order by file.private_path
        """).fetchall()
        repair_album_ids = {
            row["id"] for row in connection.execute("""
                select id from library.local_albums
                where lower(btrim(title)) = 'repair album'
            """).fetchall()
        }
    assert {row["private_path"]: row["album_key"] for row in rows} == expected_membership
    by_key = {album.key: album for album in expected_albums}
    for row in rows:
        assert row["metadata"].get("edition") == by_key[row["album_key"]].edition
    if retag == "separated_year":
        assert {row["release_year"] for row in rows} == {2000, 2001}
    if retag in {"separated_year", "ordinary_year"}:
        resulting_album_ids = {row["album_id"] for row in rows}
        assert established_album_id in resulting_album_ids
        assert len(resulting_album_ids) == 2
        assert repair_album_ids == resulting_album_ids


@pytest.mark.parametrize("other_root", [False, True])
@pytest.mark.parametrize("origin", ["automatic", "user"])
@pytest.mark.parametrize("operation", ["retag", "delete_cover_member"])
def test_targeted_automatic_cover_uses_complete_retained_membership(
    watcher_repair_inventory, other_root, origin, operation,
):
    fixture = watcher_repair_inventory
    changed = fixture.entry("Owner/Changed/song.flac")
    covered = fixture.entry("Owner/Covered/song.flac", root=int(other_root))
    automatic_cover = Path(covered["path"]).with_name("cover.png")
    automatic_cover.write_bytes(b"scoped artwork fixture")
    covered.update(cover_path=str(automatic_cover), cover_revision="automatic-revision",
                   cover_selection_origin="automatic", local_cover_width=600, local_cover_height=600)
    fixture.seed(changed, covered)
    user_cover = automatic_cover.with_name("selected.png")
    # The user's choice records the revision of its real bytes: outside the album's remaining folders it is kept
    # only while its file holds them (owner, 2026-12-07).
    user_revision = None
    if origin != "user":
        user_cover.write_bytes(b"scoped selected artwork")
    else:
        user_revision = write_golden_cover(user_cover)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute("""
                update library.local_albums set cover_path = %s,
                  metadata = metadata || jsonb_build_object('cover_revision', %s::text)
                    || '{"cover_selection_origin":"user","local_cover_width":900,"local_cover_height":800}'::jsonb
                where album_key = 'owner::repair album'
            """, (str(user_cover), user_revision))
    if operation == "delete_cover_member":
        Path(covered["path"]).unlink()
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id=fixture.roots[int(other_root)]["id"], active_file_entries={}, deleted_paths=(covered["path"],),
        )
    else:
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries={changed["path"]: {**changed, "title": "Corrected"}},
        )
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        album = connection.execute("""
            select cover_path, metadata from library.local_albums where album_key = 'owner::repair album'
        """).fetchone()
    expected = str(user_cover) if origin == "user" else str(automatic_cover) if operation == "retag" else None
    assert album["cover_path"] == expected
    if expected is not None:
        assert album["metadata"]["cover_selection_origin"] == origin
        assert album["metadata"]["cover_revision"] == (user_revision if origin == "user" else "automatic-revision")
        assert album["metadata"]["local_cover_width"] == (900 if origin == "user" else 600)
        assert album["metadata"]["local_cover_height"] == (800 if origin == "user" else 600)
    else:
        assert album["metadata"].get("cover_revision") is None
        assert album["metadata"].get("local_cover_width") is None
        assert album["metadata"].get("local_cover_height") is None


@pytest.mark.parametrize("other_root", [False, True])
@pytest.mark.parametrize("mutation", ["retag", "delete"])
def test_targeted_album_metadata_uses_every_retained_member(watcher_repair_inventory, other_root, mutation):
    fixture = watcher_repair_inventory
    changed = fixture.entry("Owner/First/song.flac", artist="Owner feat. Old Guest")
    retained = fixture.entry("Owner/Other/song.flac", root=int(other_root), artist="Owner feat. Retained Guest")
    unrelated = fixture.entry("Other/Unrelated/song.flac", artist="Owner feat. Unrelated Guest", album="Unrelated")
    fixture.seed(changed, retained, unrelated)

    def albums():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return {row["album_key"]: row for row in connection.execute(
                "select album_key, artist_id, metadata from library.local_albums order by album_key"
            ).fetchall()}

    before = albums()
    replacement = {**changed, "artist": "Owner feat. New Guest"}
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main",
        active_file_entries={changed["path"]: replacement} if mutation == "retag" else {},
        deleted_paths=(changed["path"],) if mutation == "delete" else (),
    )
    after = albums()
    album = after["owner::repair album"]
    expected_artists = {"Retained Guest", "New Guest"} if mutation == "retag" else {"Retained Guest"}
    assert album["metadata"]["artists"] == ["Owner"]
    assert set(album["metadata"]["featured_artists"]) == expected_artists
    categories = {"hoard"} if other_root and mutation == "delete" else {"main_library", "hoard"} if other_root else {"main_library"}
    assert set(album["metadata"]["root_provenance"]["categories"]) == categories
    assert album["artist_id"] == before["owner::repair album"]["artist_id"]
    assert after["owner::unrelated"] == before["owner::unrelated"]


@pytest.mark.parametrize("stage_first_track", [False, True])
def test_targeted_additions_publish_tagged_or_inferred_album_artist_identity(
    watcher_repair_inventory,
    stage_first_track,
):
    fixture = watcher_repair_inventory
    fixture.seed()  # an empty library after startup
    additions = [
        (
            "Various Artists/Rain Man",
            "Rain Man",
            "Various Artists",
            ("Belle Stars", "Watcher Compilation Performer"),
        ),
        ("!Air/Collation Air", "Watcher Collation Air", "!Air", ("!Air",)),
        (
            "I'm with Her/Collation Apostrophe",
            "Watcher Collation Apostrophe",
            "I'm with Her",
            ("I'm with Her",),
        ),
        ("IZZ/Collation IZZ", "Watcher Collation IZZ", "IZZ", ("IZZ",)),
        (
            "'Til Tuesday/Collation Til",
            "Watcher Collation Til",
            "'Til Tuesday",
            ("'Til Tuesday",),
        ),
        (
            "Jordsjø and Breidablik/Joint Credit",
            "Watcher Joint Credit Release",
            "Jordsjø / Breidablik",
            ("Jordsjø", "Breidablik"),
        ),
    ]

    for addition_index, (folder, album, album_artist, track_artists) in enumerate(
        additions
    ):
        entries = []
        for index, track_artist in enumerate(track_artists, start=1):
            entry = fixture.entry(
                f"{folder}/{index:02}.flac",
                artist=track_artist,
                album=album,
            )
            entry["album_artist"] = album_artist
            entry["track_number"] = index
            if album == "Rain Man":
                entry["is_compilation"] = True
            entries.append(entry)
        if stage_first_track and addition_index == 0:
            fixture.adapter.persist_targeted_inventory_mutation(
                root_id="repair-main",
                active_file_entries={entries[0]["path"]: entries[0]},
            )
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main",
            active_file_entries={entry["path"]: entry for entry in entries},
        )

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        albums = connection.execute(
            """
            select album.title, album.metadata, owner.name as owner_name,
                   array_agg(distinct featured_artist.name order by featured_artist.name)
                     filter (where featured.featured_kind = 'featured_track_artist')
                     as featured_names
            from library.local_albums album
            left join library.local_artists owner on owner.id = album.artist_id
            left join library.local_album_featured_artists featured
              on featured.album_id = album.id
            left join library.local_artists featured_artist
              on featured_artist.id = featured.artist_id
            where exists (
              select 1
              from library.local_tracks track
              join library.local_track_files file on file.track_id = track.id
              where track.album_id = album.id and file.scan_cache_stale is false
            )
            group by album.id, owner.name
            order by album.title
            """
        ).fetchall()

    by_title = {row["title"]: row for row in albums}
    assert set(by_title) == {album for _folder, album, _owner, _artists in additions}
    assert by_title["Rain Man"]["owner_name"] is None
    assert by_title["Rain Man"]["metadata"]["album_artist"] == "Various Artists"
    assert set(by_title["Rain Man"]["featured_names"]) == {
        "Belle Stars",
        "Watcher Compilation Performer",
    }
    for _folder, album, album_artist, _track_artists in additions[1:5]:
        assert by_title[album]["owner_name"] == album_artist
    assert by_title["Watcher Joint Credit Release"]["owner_name"] is None
    assert set(by_title["Watcher Joint Credit Release"]["featured_names"]) == {
        "Breidablik",
        "Jordsjø",
    }


@pytest.mark.parametrize("owned_directory_name", [
    "watcher-reconciliation",
    "gallery-native-response-overlap",
    "watcher-grouped-feature-credit",
    "generated-preview-storage",
    "disc-part-folder-duplicates",
])
@pytest.mark.parametrize("mixed_album", [False, True])
def test_watcher_cleanup_removes_all_owned_albums_or_refuses_mixed_ownership(
    watcher_repair_inventory,
    mixed_album,
    owned_directory_name,
):
    from pathlib import Path
    from tests.e2e.support import watcherFixture

    fixture = watcher_repair_inventory
    owned = fixture.entry(f"cases/{owned_directory_name}/Owner/Target/song.flac", album="Target")
    sibling = fixture.entry(f"cases/{owned_directory_name}/Owner/Sibling/song.flac", album="Sibling")
    outside = fixture.entry("cases/watcher-reconciliation-other/Owner/Outside/song.flac", album="Target" if mixed_album else "Outside")
    fixture.seed(owned, sibling, outside)
    owned_root = Path(fixture.roots[0]["path"]) / "cases" / owned_directory_name
    for item in (owned, sibling):
        Path(item["path"]).unlink()

    def inventory():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return connection.execute("select private_path, metadata from library.local_track_files order by private_path").fetchall()

    before = inventory()
    if mixed_album:
        with pytest.raises(RuntimeError, match="outside"):
            watcherFixture.remove_watched_inventory(owned_root)
        assert inventory() == before, "the entire cleanup must roll back before mutating mixed ownership"
    else:
        watcherFixture.remove_watched_inventory(owned_root)
        assert [row["private_path"] for row in inventory()] == [outside["path"]]
        assert Path(outside["path"]).exists(), "prefix collision is outside fixture ownership"
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            assert [row["album_key"] for row in connection.execute("select album_key from library.local_albums").fetchall()] == ["owner::outside"]
            revision = connection.execute("select metadata ->> 'inventory_mutation_revision' as revision from library.libraries where library_kind = 'local'").fetchone()["revision"]
        watcherFixture.remove_watched_inventory(owned_root)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            assert connection.execute("select metadata ->> 'inventory_mutation_revision' as revision from library.libraries where library_kind = 'local'").fetchone()["revision"] == revision


def test_watcher_cleanup_removes_owned_loose_tracks_with_their_albums(watcher_repair_inventory):
    """FTC-UTIL-PROBLEMS-020's files without album tags are loose tracks (no album row); cleanup removes them too."""
    from tests.e2e.support import watcherFixture

    fixture = watcher_repair_inventory
    owned_root = Path(fixture.roots[0]["path"]) / "cases" / "problematic-files-owner-defects"
    album_track = fixture.entry("cases/problematic-files-owner-defects/Owner/Album/song.flac", album="Album")
    loose_track = fixture.entry("cases/problematic-files-owner-defects/PF Loose Untagged/stray.flac", album="")
    outside = fixture.entry("Owner/Outside/song.flac", album="Outside")
    fixture.seed(album_track, loose_track, outside)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute(
            "select track.album_id from library.local_track_files file"
            " join library.local_tracks track on track.id = file.track_id where file.private_path = %s",
            (loose_track["path"],),
        ).fetchone()["album_id"] is None
    for item in (album_track, loose_track):
        Path(item["path"]).unlink()

    assert watcherFixture.remove_watched_inventory(owned_root) == {
        "removed_albums": 1, "removed_loose_tracks": 1, "removed_files": 2, "removed_folder_counts": 0,
    }
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert [row["private_path"] for row in connection.execute(
            "select private_path from library.local_track_files order by private_path").fetchall()] == [outside["path"]]
        assert connection.execute(
            "select count(*) as count from library.local_tracks where album_id is null").fetchone()["count"] == 0


def test_watcher_cleanup_removes_the_cases_folder_and_its_counts_once_no_owner_is_left(watcher_repair_inventory):
    """FTC-COVERS-064/070/072: the fixture media has no cases folder. The watcher fixtures create it and the
    watcher counts it; once the last owned directory under it is gone, the folder and its counts go too."""
    import shutil

    from music_app.services.folder_file_counts import _LIBRARY_SQL, folder_key_sql
    from tests.e2e.support import watcherFixture

    fixture = watcher_repair_inventory
    music = Path(fixture.roots[0]["path"])
    cases = music / "cases"
    owned_root = cases / "watcher-release-save"
    other_owner = cases / "watcher-viewer-arrows"
    fixture.seed(fixture.entry("cases/watcher-release-save/Owner/Album/song.flac", album="Album"),
                 fixture.entry("Owner/Outside/song.flac", album="Outside"))
    other_owner.mkdir()

    def key(connection, folder):
        return connection.execute(f"select {folder_key_sql('folder.path')} as folder_key from (select %s::text as path) folder", (str(folder),)).fetchone()["folder_key"]

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for folder in (cases, owned_root, other_owner, music / "Owner"):
            connection.execute(f"""
                with library as materialized ({_LIBRARY_SQL})
                insert into library.local_folder_file_counts (library_id, folder_key, audio_file_count, other_file_count, counted_at)
                select library.id, %s, 0, 0, now() from library""", (key(connection, folder),))
        outside_key = key(connection, music / "Owner")
        cases_keys = sorted(key(connection, folder) for folder in (cases, other_owner))

    def counts():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return sorted(row["folder_key"] for row in connection.execute(
                "select folder_key from library.local_folder_file_counts").fetchall())

    shutil.rmtree(owned_root)

    # Another owner's directory is still there: the cases folder and its counts stay.
    assert watcherFixture.remove_watched_inventory(owned_root)["removed_folder_counts"] == 1
    assert cases.is_dir()
    assert counts() == sorted([outside_key, *cases_keys])

    other_owner.rmdir()
    assert watcherFixture.remove_watched_inventory(owned_root)["removed_folder_counts"] == 2
    assert not cases.exists()
    assert counts() == [outside_key]


@pytest.mark.parametrize("owned_directory_name", [
    "watcher-reconciliation", "gallery-native-response-overlap",
    "watcher-grouped-feature-credit", "generated-preview-storage", "disc-part-folder-duplicates",
    "watcher-artist-collation-curly",
])
def test_watcher_cleanup_accepts_exact_response_overlap_owner_before_database_access(monkeypatch, tmp_path, owned_directory_name):
    from tests.e2e.support import watcherFixture

    owned_root = tmp_path / "cases" / owned_directory_name
    owned_root.mkdir(parents=True)

    def accepted_owner():
        raise RuntimeError("accepted response-overlap owner")

    monkeypatch.setattr(isolatedPostgres, "resolve_isolated_database_urls", accepted_owner)

    with pytest.raises(RuntimeError, match="accepted response-overlap owner"):
        watcherFixture.remove_watched_inventory(owned_root)
