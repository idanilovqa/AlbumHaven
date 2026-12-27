from __future__ import annotations

import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Lock, Thread
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest
from argon2 import PasswordHasher

from tests.e2e.support import isolatedPostgres


_NON_ALBUM_ROOT_IO_BLOCK_CEILING = 40_000


@pytest.fixture
def album_identity_lineage_inventory(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    try:
        with isolatedPostgres._connect(setup_url) as connection:
            library_id = int(
                connection.execute(
                    """
                    select libraries.id
                    from app.bootstrap_owners as owners
                    join library.libraries as libraries
                      on libraries.owner_account_id = owners.account_id
                    where owners.owner_key = 'local-bootstrap-owner'
                      and libraries.name = 'Local Library'
                    """
                ).fetchone()["id"]
            )
            artist_id = int(
                connection.execute(
                    """
                    insert into library.local_artists (
                      library_id, artist_key, name, sort_name
                    ) values (%s, 'lineage artist', 'Lineage Artist', 'Lineage Artist')
                    returning id
                    """,
                    (library_id,),
                ).fetchone()["id"]
            )

            def add_album(key, title):
                return int(
                    connection.execute(
                        """
                        insert into library.local_albums (
                          library_id, artist_id, album_key, title
                        ) values (%s, %s, %s, %s)
                        returning id
                        """,
                        (library_id, artist_id, key, title),
                    ).fetchone()["id"]
                )

            album_ids = {
                "old": add_album("lineage::old", "Old Album"),
                "left": add_album("lineage::left", "Left Album"),
                "right": add_album("lineage::right", "Right Album"),
                "merged": add_album("lineage::merged", "Merged Album"),
            }
            paths = {}
            for index in range(1, 4):
                track_id = int(
                    connection.execute(
                        """
                        insert into library.local_tracks (
                          library_id, album_id, artist_id, track_key, title
                        ) values (%s, %s, %s, %s, %s)
                        returning id
                        """,
                        (
                            library_id,
                            album_ids["old"],
                            artist_id,
                            f"lineage-track-{index}",
                            f"Track {index}",
                        ),
                    ).fetchone()["id"]
                )
                path = f"C:\\Music\\Lineage\\{index:02d}.flac"
                connection.execute(
                    """
                    insert into library.local_track_files (track_id, private_path)
                    values (%s, %s)
                    """,
                    (track_id, path),
                )
                paths[index] = path
            connection.commit()
        yield SimpleNamespace(
            setup_url=setup_url,
            runtime_url=runtime_url,
            library_id=library_id,
            album_ids=album_ids,
            paths=paths,
        )
    finally:
        isolatedPostgres.reset_application_tables(setup_url)


def test_live_album_identity_lineage_survives_rename_split_merge_and_restart(
    album_identity_lineage_inventory,
):
    from music_app.services.album_identity_lineage_postgres import (
        AlbumIdentityLineageRepository,
    )

    fixture = album_identity_lineage_inventory
    repository = AlbumIdentityLineageRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": fixture.runtime_url},
        connect=isolatedPostgres._connect,
    )

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            "update library.local_albums set album_key = 'lineage::renamed' where id = %s",
            (fixture.album_ids["old"],),
        )
        connection.commit()

    renamed = repository.resolve(
        album_id=fixture.album_ids["old"], album_key="lineage::old"
    )
    assert renamed["status"] == "resolved"
    assert renamed["album"]["album_key"] == "lineage::renamed"

    stale_id_with_current_key = repository.resolve(
        album_id=999_999_999,
        album_key="lineage::renamed",
    )
    assert stale_id_with_current_key["status"] == "current"
    assert stale_id_with_current_key["album"]["album_id"] == fixture.album_ids["old"]

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        tracks = connection.execute(
            "select id from library.local_tracks order by track_key"
        ).fetchall()
        connection.execute(
            "update library.local_tracks set album_id = %s where id in (%s, %s)",
            (fixture.album_ids["left"], tracks[0]["id"], tracks[1]["id"]),
        )
        connection.execute(
            "update library.local_tracks set album_id = %s where id = %s",
            (fixture.album_ids["right"], tracks[2]["id"]),
        )
        connection.commit()

    split = repository.resolve(
        album_id=fixture.album_ids["old"], album_key="lineage::old"
    )
    assert split["status"] == "split"
    assert {choice["album_id"] for choice in split["choices"]} == {
        fixture.album_ids["left"],
        fixture.album_ids["right"],
    }
    agreed_child = repository.resolve(
        album_id=fixture.album_ids["left"],
        album_key="lineage::old",
    )
    assert agreed_child["status"] == "resolved"
    assert agreed_child["album"]["album_id"] == fixture.album_ids["left"]
    assert repository.resolve(
        album_id=fixture.album_ids["left"],
        album_key="lineage::right",
    )["status"] == "unresolved"
    chosen = repository.resolve(
        album_id=fixture.album_ids["old"],
        album_key="lineage::old",
        track_paths={fixture.paths[1], fixture.paths[2]},
    )
    assert chosen["status"] == "resolved"
    assert chosen["album"]["album_id"] == fixture.album_ids["left"]

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            "update library.local_tracks set album_id = %s where album_id in (%s, %s)",
            (
                fixture.album_ids["merged"],
                fixture.album_ids["left"],
                fixture.album_ids["right"],
            ),
        )
        connection.commit()

    restarted_repository = AlbumIdentityLineageRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": fixture.runtime_url},
        connect=isolatedPostgres._connect,
    )
    merged = restarted_repository.resolve(
        album_id=fixture.album_ids["old"], album_key="lineage::old"
    )
    assert merged["status"] == "resolved"
    assert merged["album"]["album_id"] == fixture.album_ids["merged"]


def test_live_notification_summary_flags_a_card_whose_tracks_now_belong_to_two_albums(
    album_identity_lineage_inventory,
):
    """Owner (round 13): only a card that may open the release chooser waits for its gallery answer."""
    from music_app.services.cover_lookup_tasks_postgres import CoverLookupTasksPostgresAdapter

    fixture = album_identity_lineage_inventory
    adapter = CoverLookupTasksPostgresAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": fixture.runtime_url}, connect=isolatedPostgres._connect,
    )
    paths = sorted(fixture.paths.values())
    adapter.upsert_notifications([({
        "id": "split-flag-card",
        "status": "completed",
        "source_family": "cover_lookup",
        "album_payload": {"album_id": fixture.album_ids["old"], "key": "lineage::old", "name": "Old"},
        "track_paths": paths,
    }, None)])

    def flag():
        page = adapter.load_notification_summary_page(limit=50, cursor=None, active_only=False)
        return {item["id"]: item.get("possible_split") for item in page["items"]}.get("split-flag-card")

    assert flag() is False, "one album holds every track: the card opens at once"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        tracks = connection.execute("select id from library.local_tracks order by track_key").fetchall()
        connection.execute(
            "update library.local_tracks set album_id = %s where id in (%s, %s)",
            (fixture.album_ids["left"], tracks[0]["id"], tracks[1]["id"]),
        )
        connection.execute(
            "update library.local_tracks set album_id = %s where id = %s",
            (fixture.album_ids["right"], tracks[2]["id"]),
        )
        connection.commit()
    assert flag() is True, "two albums now hold the card's tracks: it may open the release chooser"


def test_live_lookup_cards_follow_the_owners_split_and_merge_back_cases(album_identity_lineage_inventory):
    """BUGFIX-05 / UI-5 (owner, 2026-11-24; regression 2026-12-11): a lookup card's album is split only while two
    albums hold its tracks. Merged back into the album that kept its id (d5dbaacac), no card opens the chooser:
    not the whole album's, not one on the split's second album, not one whose chooser picked it. Split again,
    the whole album's card opens it again.
    """
    from music_app.services.album_identity_lineage_postgres import AlbumIdentityLineageRepository
    from music_app.services.cover_lookup_tasks_postgres import CoverLookupTasksPostgresAdapter

    fixture = album_identity_lineage_inventory
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": fixture.runtime_url}
    lineage = AlbumIdentityLineageRepository(config, connect=isolatedPostgres._connect)
    adapter = CoverLookupTasksPostgresAdapter(config, connect=isolatedPostgres._connect)
    whole, moved = set(fixture.paths.values()), {fixture.paths[3]}
    remixes, remixes2 = fixture.album_ids["old"], fixture.album_ids["right"]
    cards = {
        # Case 1, 2 and 5: the search ran on the whole album.
        "whole": ({"album_id": remixes, "key": "lineage::old", "name": "Old Album"}, whole),
        # Case 3: the chooser picked the split's second album for the card.
        "chosen": ({"album_id": remixes2, "key": "lineage::right", "name": "Right Album",
                    "identity_resolution": "album_split_choice"}, moved),
        # Case 4: a search on the split's second album.
        "second": ({"album_id": remixes2, "key": "lineage::right", "name": "Right Album"}, moved),
    }
    adapter.upsert_notifications([({
        "id": f"owner-case-{name}", "status": "completed", "source_family": "cover_lookup",
        "album_payload": payload, "track_paths": sorted(paths),
    }, None) for name, (payload, paths) in cards.items()])

    def move_track_3(album_id):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute(
                """
                update library.local_tracks set album_id = %s
                where id = (select track_id from library.local_track_files where private_path = %s)
                """,
                (album_id, fixture.paths[3]),
            )
            connection.commit()

    # The gallery route opens the release chooser only for a "split" answer, with its choices; any other answer
    # opens Cover Look Up of the album the card resolves to.
    def surfaces():
        page = adapter.load_notification_summary_page(limit=50, cursor=None, active_only=False)
        flags = {item["id"]: item.get("possible_split") for item in page["items"]}
        answers = {}
        for name, (payload, paths) in cards.items():
            resolved = lineage.resolve(album_id=payload["album_id"], album_key=payload["key"], track_paths=paths)
            answers[name] = (
                flags[f"owner-case-{name}"],
                resolved["status"] == "split",
                sorted(choice["album_id"] for choice in resolved["choices"]),
            )
        return answers

    merged = {name: (False, False, []) for name in cards}
    for round_number in (1, 2):  # Case 5: split, merge, split, merge.
        move_track_3(remixes2)
        assert surfaces() == {
            "whole": (True, True, sorted([remixes, remixes2])),
            "chosen": (False, False, []),
            "second": (False, False, []),
        }, f"round {round_number}, case 1: the whole album's card opens the chooser; a release's card opens it"
        move_track_3(remixes)
        assert surfaces() == merged, f"round {round_number}, cases 2-4: one album again, so no chooser"


def test_live_album_identity_lineage_rejects_cycles_and_cross_library_moves(
    album_identity_lineage_inventory,
):
    from music_app.services.album_identity_lineage_postgres import (
        AlbumIdentityLineageRepository,
    )

    fixture = album_identity_lineage_inventory
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        account_id = int(
            connection.execute(
                "select account_id from app.bootstrap_owners where owner_key = 'local-bootstrap-owner'"
            ).fetchone()["account_id"]
        )
        other_library_id = int(
            connection.execute(
                """
                insert into library.libraries (
                  owner_account_id, name, library_kind
                ) values (%s, 'Other Library', 'local')
                returning id
                """,
                (account_id,),
            ).fetchone()["id"]
        )
        other_album_id = int(
            connection.execute(
                """
                insert into library.local_albums (library_id, album_key, title)
                values (%s, 'other::album', 'Other Album')
                returning id
                """,
                (other_library_id,),
            ).fetchone()["id"]
        )
        connection.commit()

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        track_id = connection.execute(
            "select id from library.local_tracks order by track_key limit 1"
        ).fetchone()["id"]
        with pytest.raises(Exception, match="cannot cross libraries"):
            connection.execute(
                "update library.local_tracks set album_id = %s where id = %s",
                (other_album_id, track_id),
            )
        connection.rollback()

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            """
            insert into library.local_album_identity_transitions (
              library_id, predecessor_album_id, predecessor_album_key,
              successor_album_id, successor_album_key
            ) values
              (%s, %s, 'lineage::old', %s, 'lineage::left'),
              (%s, %s, 'lineage::left', %s, 'lineage::old')
            """,
            (
                fixture.library_id,
                fixture.album_ids["old"],
                fixture.album_ids["left"],
                fixture.library_id,
                fixture.album_ids["left"],
                fixture.album_ids["old"],
            ),
        )
        connection.commit()

    repository = AlbumIdentityLineageRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": fixture.runtime_url},
        connect=isolatedPostgres._connect,
    )
    assert repository.resolve(
        album_id=fixture.album_ids["old"], album_key="lineage::old"
    )["status"] == "invalid"


def _finish_live_startup(config):
    """Startup publishes the relation and gallery baselines that watcher and edit writes need."""
    from music_app.services.gallery_projection_postgres import initialize_gallery_membership
    from music_app.services.relation_projection_postgres import ensure_relation_projection_ready

    assert ensure_relation_projection_ready(config).get("ready")
    initialize_gallery_membership(config)


def _finish_live_reconciliation(config):
    """Finish the publication that production queues after a low-level mutation."""
    from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready
    from music_app.services.scoped_relation_projection import ensure_pending_relation_projection_ready

    ensure_pending_relation_projection_ready(config)
    ensure_gallery_projection_ready(config)


def _clone_first_album_rows(connection, albums, *, artists=1500, artist_digits=4):
    """Albums 1 .. albums - 1 ("Artist {i % artists}/Album {i:05d}/...", the artist number zero-padded to
    `artist_digits`) as copies of album 0's rows, every track of it, as the save wrote them: every text and JSON
    value names the copy, and each reference points at the copy's own row."""
    first_artist = "Artist " + "0" * artist_digits

    def renamed(expression, data_type="text"):
        if data_type not in ("text", "jsonb"):
            return expression
        text = f"{expression}::text" if data_type == "jsonb" else expression
        for old, new in ((first_artist, "copy.artist"), (first_artist.lower(), "lower(copy.artist)"),
                         ("Album 00000", "copy.album"), ("album 00000", "lower(copy.album)")):
            text = f"replace({text}, '{old}', {new})"
        return f"({text})::jsonb" if data_type == "jsonb" else text

    def copy_of(table, key, reference):
        copied_key = renamed(f"original.{key}")
        return f"""(select id from library.{table} where (library_id, {key}) = (
                      select original.library_id, {copied_key} from library.{table} original
                      where original.id = template.{reference}))"""

    first_album = f"library.local_albums.album_key = '{first_artist.lower()}::album 00000'"
    artist, album, track = (("local_artists", "artist_key", "artist_id"), ("local_albums", "album_key", "album_id"),
                            ("local_tracks", "track_key", "track_id"))
    for table, template, references, last in (
        ("local_artists", f"select * from library.local_artists where artist_key = '{first_artist.lower()}'", (),
         artists - 1),
        ("local_albums", f"select * from library.local_albums where {first_album}", (artist,), albums - 1),
        ("local_tracks", f"""select library.local_tracks.* from library.local_tracks
                             join library.local_albums on library.local_albums.id = library.local_tracks.album_id
                             where {first_album}""", (artist, album), albums - 1),
        ("local_track_files", f"""select library.local_track_files.* from library.local_track_files
                                  join library.local_tracks on library.local_tracks.id = library.local_track_files.track_id
                                  join library.local_albums on library.local_albums.id = library.local_tracks.album_id
                                  where {first_album}""", (track,), albums - 1),
        ("local_album_featured_artists", f"""select library.local_album_featured_artists.*
                                             from library.local_album_featured_artists
                                             join library.local_albums
                                               on library.local_albums.id = library.local_album_featured_artists.album_id
                                             where {first_album}""", (artist, album), albums - 1),
    ):
        columns = connection.execute(
            """select column_name, data_type from information_schema.columns
               where table_schema = 'library' and table_name = %s and column_name <> 'id' and is_generated = 'NEVER'
               order by ordinal_position""",
            (table,),
        ).fetchall()
        by_reference = {reference: copy_of(table_name, key, reference) for table_name, key, reference in references}
        values = [by_reference.get(row["column_name"]) or renamed(f"template.{row['column_name']}", row["data_type"])
                  for row in columns]
        template_rows = connection.execute(f"select count(*) as n from ({template}) template").fetchone()["n"]
        with connection.transaction():
            for trigger in _REPEATED_CLONE_MARKS.get(table, ()):
                connection.execute(f"alter table library.{table} disable trigger {trigger}")
            inserted = connection.execute(
                f"""insert into library.{table} ({", ".join(row["column_name"] for row in columns)})
                    select {", ".join(values)}
                    from ({template}) template
                    cross join lateral (
                      select 'Artist ' || lpad((i %% %(artists)s)::text, %(digits)s, '0') as artist,
                        'Album ' || lpad(i::text, greatest(5, length(i::text)), '0') as album
                      from generate_series(1, %(last)s) i
                    ) copy""",
                {"last": last, "artists": artists, "digits": artist_digits},
            ).rowcount
            for trigger in _REPEATED_CLONE_MARKS.get(table, ()):
                connection.execute(f"alter table library.{table} enable trigger {trigger}")
        assert inserted == last * template_rows, table


# Row triggers a clone skips, each re-enabled in the transaction that disabled it: every copied album's own insert
# already journals it (local_albums_relation_dirty), so its tracks' and files' marks of that album repeat it in the
# same transaction; and a track of an album is never loose, so the Loose Tracks trigger marks none of them. They
# cost about 1.5 ms of a copied file's 3.4 ms (PR Gates 49194029882: 160,000 tracks took 400 s).
_REPEATED_CLONE_MARKS = {
    "local_tracks": ("local_tracks_relation_dirty",),
    "local_track_files": ("local_files_relation_dirty", "local_track_files_loose_track_inserted"),
}


@pytest.fixture
def watcher_repair_inventory(monkeypatch, tmp_path):
    """Real migrated inventory used only by the bounded watcher repair cases."""
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    roots = [
        {"id": "repair-main", "path": str(tmp_path / "Music"), "layout_mode": "artist", "category": "main_library_roots"},
        {"id": "repair-hoard", "path": str(tmp_path / "Hoard"), "category": "hoarding_library_roots"},
    ]
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url, "MUSIC_DIR": roots[0]["path"], "APP_NAME": "Album Haven", "SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()}
    try:
        PostgresLibraryRootSettingsStore(config).save_settings({
            "main_library_roots": [roots[0]], "hoarding_library_roots": [roots[1]], "new_arrivals_roots": [],
        })
        adapter = PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect)

        def entry(relative, *, root=0, artist="Owner", album="Repair Album", exception=None):
            path = Path(roots[root]["path"]) / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"media fixture")
            return {"path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size,
                    "album": album, "album_artist": "Owner", "artist": artist, "title": path.stem,
                    "track_number": 1, "disc_number": 1, "duration_seconds": 60, "year": 2026,
                    "edition": "", "album_rating": 0, "library_root_id": roots[root]["id"],
                    "library_root_category": "main_library" if root == 0 else "hoard", "exception_type": exception}

        def seed(*entries, startup_baseline=True):
            adapter.save_snapshot({item["path"]: item for item in entries},
                                  "watcher-repair", 1.0, observed_library_root_ids={root["id"] for root in roots})
            # A full scan publishes its relation views; watcher publication
            # requires that ready baseline, as after startup. A test that proves
            # the gallery build itself seeds without it.
            if startup_baseline:
                _finish_live_startup(config)
                # As after a first build: the albums it queued for separation (0464), by the background pass.
                from music_app.services.album_separation_drain import drain
                drain(config, connect=isolatedPostgres._connect)

        yield SimpleNamespace(setup_url=setup_url, runtime_url=runtime_url, config=config, roots=roots, adapter=adapter, entry=entry, seed=seed)
    finally:
        isolatedPostgres.reset_application_tables(setup_url)


def test_live_performance_restore_publishes_common_scopes_at_current_generation(watcher_repair_inventory):
    """FTC-COVERS-019P: a performance restore leaves the app nothing to publish at startup, as in production.

    Otherwise its first start builds both common scopes after relation readiness and a measured read answers
    gallery_projection_pending meanwhile.
    """
    import importlib.util

    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services import library_browse_postgres as browse

    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Owner/Restored/one.flac", album="Restored"), startup_baseline=False)
    common_scopes = [browse._root_sidebar_view_state(params) for params in ({}, {"gallery_scope": "new_arrivals"})]
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        context = gallery.gallery_projection_context(connection)
        assert [gallery._ready_header(connection, context, scope) for scope in common_scopes] == [None, None]

    loader_path = Path(__file__).parents[2] / "scripts" / "ci" / "load-fixture-profile.py"
    spec = importlib.util.spec_from_file_location("album_haven_ci_fixture_loader_live", loader_path)
    loader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loader)
    loader.prepare_relation_projection(fixture.setup_url)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        context = gallery.gallery_projection_context(connection)
        headers = [gallery._ready_header(connection, context, scope) for scope in common_scopes]
    assert all(header is not None for header in headers), "both common scopes publish at the current generation"
    assert {header["source_generation"] for header in headers} == {context["generation"]}
    assert headers[0]["album_count"] == 1


def test_live_targeted_invalidation_publishes_new_album_to_gallery(
    watcher_repair_inventory,
    monkeypatch,
):
    from music_app.services import state
    from music_app.services.gallery_projection_postgres import (
        ensure_gallery_projection_ready,
    )
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Existing/Existing Album/01.flac"))
    ensure_gallery_projection_ready(fixture.config, connect=isolatedPostgres._connect)

    added = fixture.entry(
        "I'm with Her/Watcher Album/01.flac",
        artist="I'm with Her",
        album="Watcher Album",
    )
    result = TargetedLibraryReconciler(
        fixture.config,
        repository=fixture.adapter,
        root_definitions=fixture.roots,
        metadata_reader=lambda path: {**added, "path": str(path)},
        wait=lambda _seconds: None,
    ).reconcile(
        SimpleNamespace(
            root_id="repair-main",
            paths=(Path(added["path"]),),
            deleted_paths=(),
            deleted_subtrees=(),
            moves=(),
        )
    )

    scheduled = []
    original_schedule = state.queue_journaled_relation_drain
    monkeypatch.setattr(
        state,
        "queue_journaled_relation_drain",
        lambda config: scheduled.append(
            original_schedule(config, connect=isolatedPostgres._connect)
        ),
    )
    state.invalidate_targeted_library_projections(
        {},
        fixture.config,
        revision=result.revision,
        affected_album_keys=result.affected_album_keys,
    )
    scheduled[0].result(timeout=30)

    sidebar = PostgresLibraryBrowseRepository(
        fixture.config,
        connect=isolatedPostgres._connect,
    ).build_root_sidebar_payload()
    assert any(item["artist"] == "I'm with Her" for item in sidebar["artists_sidebar"])


def test_live_cover_changes_keep_rules_current_and_leave_the_gallery_published(
    watcher_repair_inventory,
    monkeypatch,
):
    from music_app.services import cache, library_browse_postgres as browse
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services.relation_projection_postgres import ensure_relation_projection_ready

    fixture = watcher_repair_inventory
    config, connect = fixture.config, isolatedPostgres._connect
    first = fixture.entry("Owner/Alpha/01.flac", album="Alpha")
    second = fixture.entry("Owner/Beta/01.flac", album="Beta")
    last = fixture.entry("Owner/Gamma/01.flac", album="Gamma")
    fixture.seed(first, second, last)
    with connect(fixture.setup_url) as connection:
        connection.execute("""
            insert into library.ignored_versions (library_id, version_key)
            select library_id, album_key from library.local_albums where title = 'Alpha'
        """)
    ensure_relation_projection_ready(config, connect=connect)
    gallery.ensure_gallery_projection_ready(config, connect=connect)
    monkeypatch.setattr(cache, "_select_runtime_scan_cache_adapter", lambda _config: fixture.adapter)
    repository = browse.PostgresLibraryBrowseRepository(config, connect=connect)

    # Problematic Files reads its persisted index, which the journal keeps current per album
    # (problematic_index); Rules is the cached projection a cover change patches.
    def opened():
        return repository.build_utility_rules_payload()

    browse.invalidate_postgres_utility_projection_cache(database_url=fixture.runtime_url)
    opened()
    # (album, cover edge; None clears): the ignored version gaining, changing and losing its cover,
    # and another album's cover, which Rules does not show.
    for entry, edge in ((first, 1200), (second, 1200), (first, 300), (first, None)):
        cover = Path(entry["path"]).with_name("cover.jpg")
        if edge:
            cover.write_bytes(f"cover {edge}".encode())
            options = {"local_cover_width": edge, "local_cover_height": edge, "cover_revision": f"revision-{edge}"}
        else:
            options = {"clear_selection": True}
        cache.persist_cover_selection_for_tracks_for_config(
            config, {entry["path"]}, cover if edge else None, **options,
        )
        with monkeypatch.context() as patch:
            patch.setattr(browse, "_utility_rules_projection_payload",
                          lambda _rows: pytest.fail("a cover change rebuilt Rules"))
            scoped = opened()
        browse.invalidate_postgres_utility_projection_cache(database_url=fixture.runtime_url)
        assert scoped == opened()

    with monkeypatch.context() as patch:
        patch.setattr(browse.PostgresLibraryBrowseRepository, "_load_relation_alias_maps",
                      lambda *_args, **_kwargs: pytest.fail("a published gallery loaded the alias maps"))
        assert gallery.ensure_gallery_projection_ready(config, connect=connect) == {"built": 0}


def test_live_gallery_refresh_builds_no_scope_for_a_search_or_browse_read_while_ready(
    watcher_repair_inventory, monkeypatch,
):
    """Case 60 (freeze guard): once the gallery is ready, a search and a browse read each build 0 gallery
    scopes, at any size. Only startup preparation, a builder change or an owner-started rebuild may build a
    whole scope. The save-path and targeted-invalidation cases wait, red, for their fix (case60-red-cases.patch)."""
    import time

    from music_app.services import gallery_projection_postgres, state
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from tests.py.bounded_interactions import OperationCounts, _checked_in_entries, measure_scale_pair

    fixture = watcher_repair_inventory
    built = []
    publish = gallery_projection_postgres.publish_gallery_projection
    monkeypatch.setattr(gallery_projection_postgres, "publish_gallery_projection",
                        lambda *args, **kwargs: built.append(args[2]) or publish(*args, **kwargs))
    schedule = gallery_projection_postgres._schedule_gallery_projection_refresh
    scheduled = []

    def schedule_with_test_connection(config, **options):
        options.setdefault("connect", isolatedPostgres._connect)
        scheduled.append(schedule(config, **options))
        return scheduled[-1]

    monkeypatch.setattr(gallery_projection_postgres, "_schedule_gallery_projection_refresh", schedule_with_test_connection)
    monkeypatch.setattr(state, "queue_journaled_relation_drain", lambda config, **options: schedule_with_test_connection(config, incremental_membership=True, **options))

    def scopes_built_by(action):
        built.clear()
        scheduled.clear()
        action()
        for future in [future for future in scheduled if future is not None]:
            future.result(timeout=60)
        deadline = time.monotonic() + 60
        while gallery_projection_postgres._PENDING and time.monotonic() < deadline:
            time.sleep(0.05)  # a coalesced trailing refresh still running
        return len(built)

    def run(albums):
        entries = [fixture.entry(f"Artist {index:03d}/Album {index:03d}/01.flac", artist=f"Artist {index:03d}",
                                 album=f"Album {index:03d}") for index in range(albums)]
        fixture.seed(*entries)
        gallery_projection_postgres.ensure_gallery_projection_ready(fixture.config, connect=isolatedPostgres._connect)
        browse = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
        counts = OperationCounts()
        # Each whole gallery scope a refresh publishes counts as one builder call.
        counts.builder_calls = scopes_built_by(browse.build_root_sidebar_payload) + scopes_built_by(
            lambda: browse.build_search_payload(query_params={"q": "Album", "surface": "albums"}),
        )
        return counts

    interaction = "py:services/gallery_projection_postgres.py#_schedule_gallery_projection_refresh.<locals>.build"
    entry = _checked_in_entries()[interaction]
    measure_scale_pair(
        interaction_id=interaction,
        small=entry["cardinalities"]["small"],
        large=entry["cardinalities"]["production"],
        run=run,
        budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )


# Rows a Loose Tracks read returns beside its stored list: state, mark count, the marks it drains, their
# candidate rows, alias maps and roots (about 155 measured at both sizes in helper 1's run at fdecfdb59).
_LOOSE_READ_FIXED_ROWS = 200
# The read at 20,000 stored rows took about 2.0 s on the hosted runner (expand, sort, 5,000 track entries);
# 3.0 s leaves 50% headroom for runner variance while still catching a read that scans the store twice.
_LOOSE_READ_SECONDS_AT_SCALE = 3.0
# The library-wide list's first page answer (owner, 2026-12-08: page Loose Tracks), encoded: one page of
# tracks (about 950 bytes each) and the section totals, at any store size. The whole capped list was 4.7 MB.
_LOOSE_FIRST_PAGE_BYTES = 256_000
# Table rows the inline drain itself reads (sequential tuples read plus index tuples fetched, summed over
# every user table) may differ between 20 and 20,000 stored rows by at most this many: index depth and
# planner choices on the small tables, never a pass over the store.
_DRAIN_ROWS_READ_SLACK = 100

# The page size the drain contract's next-page shape asks for, so both store sizes have a second page.
_NEXT_PAGE_SIZE = 20
# Stored rows of the one custom collection the drain contract seeds at every size.
_COLLECTION_ROWS = 5
# The keyed request shapes of /library/loose-tracks beside the library-wide list: a collection's page, the
# Interviews page, an artist's loose tracks and a search (owner 2026-12-07: every shape the page sends).
_LOOSE_REQUEST_SHAPES = (
    ("collection", {"collection": "Stored Collection"}),
    ("interviews", {"collection": "@interviews"}),
    ("artist", {"artist": "Owner"}),
    ("search", {"q": "Loose Artist 1"}),
)


def _measure_loose_shape(fixture, params):
    """One read of a request shape on a counted connection: the stored rows it read, its statements, the
    loader's candidate rows and the tracks it shows."""
    from music_app.services import library_browse_postgres as browse, loose_track_store
    from tests.py.bounded_interactions import CountingConnection, OperationCounts

    counts = OperationCounts()
    repository = browse.PostgresLibraryBrowseRepository(
        fixture.config, connect=lambda *args: CountingConnection(isolatedPostgres._connect(*args), counts))
    stored = []
    originals = {name: getattr(loose_track_store, name)
                 for name in ("read_page", "read_scoped_candidates", "read_search_candidates")}
    loads = []
    load = repository._inventory_repository.load_non_album_candidates
    repository._inventory_repository.load_non_album_candidates = lambda **kwargs: loads.append(load(**kwargs)) or loads[-1]

    def counted(name):
        def read(*args, **kwargs):
            result = originals[name](*args, **kwargs)
            stored.append(len(result[0] if name in ("read_search_candidates", "read_page") else result))
            return result
        return read

    try:
        for name in originals:
            setattr(loose_track_store, name, counted(name))
        payload = repository.build_library_loose_tracks_payload(
            query_params={"category": ["main_library", "new_arrivals", "hoard"], **params})
    finally:
        for name, original in originals.items():
            setattr(loose_track_store, name, original)
    return {
        "stored_rows": sum(stored),
        "sql_statements": counts.sql_statements,
        "candidate_rows": sum(len(rows) for rows in loads),
        "shown": len(payload.get("library_non_album_tracks") or payload.get("non_album_tracks") or []),
    }


_DRAIN_ROWS_READ_SQL = """
    select relname, coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as rows_read
    from pg_stat_xact_user_tables
"""


def _loose_library(fixture, albums, loose=3):
    entries = [
        fixture.entry(f"Artist {index:03d}/Album {index:03d}/01.flac", artist=f"Artist {index:03d}", album=f"Album {index:03d}")
        for index in range(albums)
    ]
    loose_entries = [
        fixture.entry(f"Loose/Single {index}/01.flac", artist=f"Loose Artist {index}", album="", exception="Non-album rarity")
        for index in range(loose)
    ]
    fixture.seed(*entries, *loose_entries)
    return entries, loose_entries


def _store_rows(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {
            row["track_id"]: (row["track"], row["updated_at"])
            for row in connection.execute("select track_id, track, updated_at from library.non_album_track_rows").fetchall()
        }


def _marks(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute("select count(*) as marks from library.non_album_track_marks").fetchone()["marks"]


def _prepare_store(fixture):
    from music_app.services import library_browse_postgres as browse, loose_track_store

    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    loose_track_store.prepare(repository._inventory_repository, repository._owned_connection_context)
    return repository


def _loose_pages(repository, page_size=None):
    """Every page of the library-wide list in order, as the client scrolls through it, and the totals the
    first page names."""
    tracks, after, totals = [], None, None
    while True:
        params = {**({"after": after} if after else {}), **({"page_size": str(page_size)} if page_size else {})}
        payload = repository.build_library_loose_tracks_payload(query_params=params)
        tracks += payload["library_non_album_tracks"]
        totals = totals or payload["loose_tracks_totals"]
        after = payload["loose_tracks_page"]["after"]
        if not after:
            return tracks, totals


def _assert_tallies_recount_rows(fixture):
    """The tallies (0361), kept by the difference each write makes, equal a recount of every stored row's."""
    recount_sql = """
        select root_id, library_category, exception_type, collection_name, count(*)::bigint as tracks,
          coalesce(sum(duration_seconds), 0)::numeric(20, 3) as duration_seconds
        from library.non_album_track_rows stored
        cross join lateral jsonb_to_recordset(coalesce(stored.tally, '[]'::jsonb)) as entry(
          root_id bigint, library_category text, exception_type text, collection_name text,
          duration_seconds double precision)
        group by 1, 2, 3, 4"""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        recounted = {tuple(row.values()) for row in connection.execute(recount_sql).fetchall()}
        tallied = {tuple(row.values()) for row in connection.execute(
            """select root_id, library_category, exception_type, collection_name, tracks,
                 duration_seconds::numeric(20, 3) as duration_seconds
               from library.non_album_track_tallies where tracks <> 0 or duration_seconds <> 0""").fetchall()}
    assert tallied == recounted


def _loose_payload(repository):
    tracks, totals = _loose_pages(repository)
    assert totals["track_count"] == len(tracks), "the tallies count exactly the listed tracks"
    return sorted(json.dumps(track, sort_keys=True, default=str) for track in tracks)


@pytest.mark.parametrize("albums", [5, 60])
def test_live_loose_track_reads_without_a_store_never_queue_a_build(watcher_repair_inventory, monkeypatch, albums):
    """Case 64 (freeze guard, red): a Loose Tracks read without a ready store answers "preparing" and never
    queues the whole-library loose-track build, however often it is asked and at any library size."""
    from music_app.services import library_browse_postgres as browse

    fixture = watcher_repair_inventory
    _loose_library(fixture, albums)
    queued = []
    monkeypatch.setattr(browse.PostgresLibraryBrowseRepository, "queue_utility_projection_prewarm",
                        lambda self, kind: queued.append(kind))
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)

    answers = [
        repository.build_library_loose_tracks_payload(query_params={})
        for _read in range(50)
    ]

    assert all(answer.get("non_album_tracks_deferred") for answer in answers), "without a store a read answers preparing"
    assert queued == [], "a read never queues the loose-track build"


@pytest.mark.parametrize("albums", [5, 60])
def test_live_one_changed_loose_track_rewrites_one_stored_row(watcher_repair_inventory, albums):
    """Case 64: once the store is ready, one changed loose file marks its track and the drain rewrites one row."""
    fixture = watcher_repair_inventory
    _entries, loose_entries = _loose_library(fixture, albums)
    repository = _prepare_store(fixture)
    before = _store_rows(fixture)
    assert before and _marks(fixture) == 0

    retitled = {**loose_entries[0], "title": "Retitled loose track", "mtime": loose_entries[0]["mtime"] + 1}
    fixture.adapter.persist_targeted_inventory_mutation(root_id="repair-main", active_file_entries={retitled["path"]: retitled})
    assert _marks(fixture) == 1, "one changed loose file marks one track"
    _loose_payload(repository)  # a read drains the few waiting marks inline
    after = _store_rows(fixture)

    changed = [track_id for track_id in after if before.get(track_id) != after[track_id]]
    assert len(changed) == 1 and set(after) == set(before), "exactly that track's row was rewritten"
    assert _marks(fixture) == 0


@pytest.mark.parametrize("stored", [20, 6_000])
def test_live_selected_artist_reads_only_its_own_loose_track_rows_by_scope_key(watcher_repair_inventory, stored):
    """FTC-GALLERY-STARTUP-005Q (0300): a selected artist's loose tracks come from the store by its scope keys.
    With 20 and 6,000 other artists' rows stored (past the 5,000-row cap), the read returns that artist's own
    rows, through the scope-key index, and reads no other artist's rows."""
    from music_app.services import library_browse_postgres as browse
    from tests.py.bounded_interactions import CountingConnection, OperationCounts

    fixture = watcher_repair_inventory
    synthetic_base = 9_000_000_000
    _entries, loose_entries = _loose_library(fixture, 3, loose=2)
    _prepare_store(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # Other artists' rows, written straight into the store as copies of a real stored row.
        connection.execute("""
            insert into library.non_album_track_rows (library_id, track_id, track, scope_keys, updated_at)
            select seed.library_id, %(base)s + n, jsonb_build_object('files', jsonb_build_array(
                (seed.track -> 'files' -> 0) || jsonb_build_object('track_id', %(base)s + n,
                  'track_file_id', %(base)s + n,
                  'private_path', (seed.track -> 'files' -> 0 ->> 'private_path') || '.stored-' || n))),
              array['a:stored artist ' || n, 'p:stored ' || n], now()
            from (select library_id, track from library.non_album_track_rows
                  where track_id < %(base)s order by track_id limit 1) seed,
              generate_series(1, %(stored)s) n
        """, {"base": synthetic_base, "stored": stored})
        connection.execute("analyze library.non_album_track_rows")
    artist = "Owner"  # the fixture's album artist of every real loose track
    counts = OperationCounts()
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    with isolatedPostgres._connect(fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
        rows = repository._stored_loose_candidates_in_scope(CountingConnection(connection, counts), [artist], {}, {})
        keys = sorted(browse._non_album_scope_query_keys(*browse._non_album_artist_scope([artist], {}, {})))
        plan = " ".join(str(next(iter(dict(row).values()))) for row in connection.execute(
            "explain select track_id from library.non_album_track_rows where scope_keys && %s::text[]", (keys,),
        ).fetchall())

    assert len(rows) == len(loose_entries) and all(int(row["track_id"]) < synthetic_base for row in rows), rows
    assert counts.returned_rows <= len(loose_entries) + 2, f"the read returned {counts.returned_rows} rows at {stored} stored"
    if stored > 5_000:
        assert "non_album_track_rows_scope_keys" in plan, plan


def _collection_library(fixture, *, collection="Road Trip", members=3):
    """Loose tracks: ``members`` in one custom collection (by override, as the tag editor saves it), one
    interview, two plain rarities, and an album."""
    from psycopg.types.json import Jsonb

    members_entries = [fixture.entry(f"Loose/Trip/{n}.flac", album="", exception="Custom Collection") for n in range(members)]
    interview = fixture.entry("Loose/Talk/01.flac", album="", exception="Interview")
    rarities = [fixture.entry(f"Loose/Rare/{n}.flac", album="", exception="Non-album rarity") for n in range(2)]
    fixture.seed(*members_entries, interview, *rarities, fixture.entry("Owner/Album/01.flac", album="Album"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for item in members_entries:
            connection.execute(
                """insert into library.exception_overrides(library_id, track_key, override_payload)
                   select library_id, %s, %s from library.local_tracks where track_key = %s""",
                (item["path"], Jsonb({"exception_type": "Custom Collection", "custom_collection_name": collection}),
                 item["path"]))
    return members_entries, interview, rarities


@pytest.mark.parametrize("stored", [20, 6_000])
def test_live_collection_page_reads_only_its_own_loose_track_rows_by_collection_key(watcher_repair_inventory, stored):
    """Owner 2026-12-07 (Sandbox1: opening one collection read all 815 loose tracks, 809 KB, 1.1-1.5 s): a
    collection's page reads its own rows by their collection key (builder 5, the 0300 index), with 20 and 6,000
    other rows stored, and lists exactly what the library-wide list shows for that collection."""
    from music_app.services import library_browse_postgres as browse, loose_track_store
    from tests.py.bounded_interactions import CountingConnection, OperationCounts

    fixture = watcher_repair_inventory
    synthetic_base = 9_000_000_000
    members, interview, _rarities = _collection_library(fixture)
    _prepare_store(fixture)
    everything = {"category": ["main_library", "new_arrivals", "hoard"]}
    # The library-wide list is read before the other rows are stored: at 6,000 it stops at the loader's cap
    # (5,000), past which a collection's tracks are not listed at all.
    plain = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    library = plain.build_library_loose_tracks_payload(query_params=everything)["library_non_album_tracks"]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""
            insert into library.non_album_track_rows (library_id, track_id, track, scope_keys, updated_at)
            select seed.library_id, %(base)s + n, jsonb_build_object('files', jsonb_build_array(
                (seed.track -> 'files' -> 0) || jsonb_build_object('track_id', %(base)s + n,
                  'track_file_id', %(base)s + n,
                  'private_path', (seed.track -> 'files' -> 0 ->> 'private_path') || '.stored-' || n))),
              array['a:stored artist ' || n, 'p:stored ' || n], now()
            from (select library_id, track from library.non_album_track_rows
                  where track_id < %(base)s
                    and not exists (select from unnest(scope_keys) key where key like 'c:%%')
                  order by track_id limit 1) seed,
              generate_series(1, %(stored)s) n
        """, {"base": synthetic_base, "stored": stored})
        connection.execute("analyze library.non_album_track_rows")

    def page(collection):
        counts = OperationCounts()
        repository = browse.PostgresLibraryBrowseRepository(
            fixture.config, connect=lambda *args: CountingConnection(isolatedPostgres._connect(*args), counts))
        read = []
        original = loose_track_store.read_scoped_candidates
        loose_track_store.read_scoped_candidates = lambda *args, **kwargs: read.append(original(*args, **kwargs)) or read[-1]
        try:
            payload = repository.build_library_loose_tracks_payload(query_params={**everything, "collection": collection})
        finally:
            loose_track_store.read_scoped_candidates = original
        return payload, sum(len(rows) for rows in read), counts

    trip, trip_rows, trip_counts = page("Road Trip")
    assert sorted(track["path"] for track in trip["library_non_album_tracks"]) == sorted(item["path"] for item in members)
    expected = [
        track for track in library
        if track.get("exception_type") == "Custom Collection" and track.get("custom_collection_name") == "Road Trip"
    ]
    differences = [
        (track.get("path"), {key: (track.get(key), want.get(key)) for key in set(track) | set(want)
                             if track.get(key) != want.get(key)})
        for track, want in zip(trip["library_non_album_tracks"], expected) if track != want
    ]
    assert len(trip["library_non_album_tracks"]) == len(expected) and not differences, (
        f"the page lists exactly the library-wide list's tracks of that collection: {differences}")
    assert trip["collection"] == "Road Trip"
    assert trip_rows == len(members), f"read {trip_rows} stored rows at {stored} stored"
    assert trip_counts.returned_rows <= len(members) + _LOOSE_READ_FIXED_ROWS
    assert not any(int(track_id) >= synthetic_base for track_id in (
        track.get("track_id") or 0 for track in trip["library_non_album_tracks"]))

    talks, talk_rows, _counts = page(loose_track_store.INTERVIEWS_COLLECTION_KEY)
    assert [track["path"] for track in talks["library_non_album_tracks"]] == [interview["path"]]
    assert talk_rows == 1

    nothing, nothing_rows, _counts = page("No Such Collection")
    assert nothing["library_non_album_tracks"] == [] and nothing_rows == 0


def test_live_a_loose_tracks_page_through_a_found_track_reaches_it_in_whole_pages(watcher_repair_inventory):
    """LOOSE-SEARCH-CLEAR-01 (owner: "it stays somewhere, but not at that find"): a cleared search's found track can
    sit pages further down the paged list (0361). One page read ``through`` its path reaches it in whole pages from
    where the shown rows end, in one more statement; an unlisted path or one already shown reads one plain page."""
    from music_app.services import library_browse_postgres as browse
    from tests.py.bounded_interactions import CountingConnection, OperationCounts

    fixture = watcher_repair_inventory
    _loose_library(fixture, 2, loose=11)
    repository = _prepare_store(fixture)
    listed = [track["path"] for track in _loose_pages(repository, page_size=3)[0]]
    assert len(listed) == 11

    def read(**params):
        counts = OperationCounts()
        counted = browse.PostgresLibraryBrowseRepository(
            fixture.config, connect=lambda *args: CountingConnection(isolatedPostgres._connect(*args), counts))
        payload = counted.build_library_loose_tracks_payload(query_params={"page_size": "3", **params})
        return [track["path"] for track in payload["library_non_album_tracks"]], payload["loose_tracks_page"]["after"], counts

    first, after, _counts = read()
    assert first == listed[:3]
    _next, _after, plain_counts = read(after=after)
    found = listed[7]
    reached, reached_after, through_counts = read(after=after, through=found)
    assert reached == listed[3:9], "two whole pages, the found track's the last"
    assert reached_after, "the rest still follows a page at a time"
    assert through_counts.sql_statements == plain_counts.sql_statements + 1
    assert read(through=found)[0] == listed[:9], "from the start, three whole pages"
    assert read(after=after, through=listed[1])[0] == listed[3:6], "a track already shown: one plain page"
    assert read(after=after, through="D:/Not/Listed.flac")[0] == listed[3:6], "an unlisted path: one plain page"


def test_live_loose_tracks_revision_moves_only_when_the_loose_list_changes(watcher_repair_inventory):
    """Owner 2026-12-07 (Sandbox1): album-only work (background cover lookups) moved the inventory revision
    three times in 20 s and each move read the open collection's whole Loose Tracks list again. The status poll's
    loose_tracks_revision moves only when the stored list does; a read that drains the waiting marks answers with
    the revision after its drain, which the next status poll names too."""
    from music_app.services import library_browse_postgres as browse

    fixture = watcher_repair_inventory
    _entries, loose_entries = _loose_library(fixture, 3)
    repository = _prepare_store(fixture)
    first = repository.loose_tracks_status()
    assert first["loose_tracks_preparation"] is None
    assert first["loose_tracks_revision"] and not first["loose_tracks_revision"].endswith(".w")
    # A search answer names it too, matched or not: a search sent before the first status poll is keyed by it
    # (FTC-TAGS-051).
    for query in ("No Such Loose Track", loose_entries[0]["artist"]):
        searched = repository.build_library_loose_tracks_payload(query_params={"q": query})
        assert searched["loose_tracks_revision"] == first["loose_tracks_revision"]

    # An album's own change (its tracks are not loose) marks nothing and leaves the revision as it is.
    album = _entries[0]
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={album["path"]: {**album, "title": "Retitled album track",
                                                                    "mtime": album["mtime"] + 1}})
    assert _marks(fixture) == 0
    assert repository.loose_tracks_status() == first

    # A drain that rewrites a row to the same content leaves it as well.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""insert into library.non_album_track_marks (library_id, track_id, marked_xid)
                              select library_id, track_id, pg_current_xact_id() from library.non_album_track_rows
                              order by track_id limit 1""")
    assert repository.loose_tracks_status()["loose_tracks_revision"] == first["loose_tracks_revision"] + ".w"
    unchanged = repository.build_library_loose_tracks_payload(query_params={})
    assert unchanged["loose_tracks_revision"] == first["loose_tracks_revision"]
    assert repository.loose_tracks_status() == first

    # A loose track's change: waiting, then the read drains it and answers with the new revision.
    retitled = {**loose_entries[0], "title": "Retitled loose track", "mtime": loose_entries[0]["mtime"] + 1}
    fixture.adapter.persist_targeted_inventory_mutation(root_id="repair-main", active_file_entries={retitled["path"]: retitled})
    assert repository.loose_tracks_status()["loose_tracks_revision"] == first["loose_tracks_revision"] + ".w"
    answered = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)\
        .build_library_loose_tracks_payload(query_params={})
    after = repository.loose_tracks_status()["loose_tracks_revision"]
    assert after not in (first["loose_tracks_revision"], first["loose_tracks_revision"] + ".w")
    assert answered["loose_tracks_revision"] == after
    assert "Retitled loose track" in {track.get("title") for track in answered["library_non_album_tracks"]}


def test_live_selected_artist_keyed_store_read_matches_the_loader_track_for_track(watcher_repair_inventory):
    """FTC-GALLERY-STARTUP-005Q (0300): for each selected artist, the keyed Loose Tracks store read and the
    loader return the same loose tracks: own tracks, a featured credit, a compilation (album artist
    "Various Artists"), an alias of a family artist and a folder-only match."""
    from music_app.services import library_browse_postgres as browse

    fixture = watcher_repair_inventory

    def loose(relative, artist, album_artist):
        return {**fixture.entry(relative, artist=artist, album="", exception="Non-album rarity"),
                "album_artist": album_artist}

    entries = [
        loose("Broadcast/Loose/01 own.flac", "Broadcast", "Broadcast"),
        loose("Misc/02 feature.flac", "Broadcast feat. Guest", "Broadcast feat. Guest"),
        loose("Compilations/VA Loose/03 compilation.flac", "Broadcast", "Various Artists"),
        loose("Former/04 alias.flac", "Former Name", "Former Name"),
        loose("Broadcast/Session/05 folder only.flac", "Unknown Performer", "Unknown Performer"),
        loose("Stereolab/06 other.flac", "Stereolab", "Stereolab"),
        loose("Various/07 various.flac", "Laetitia Sadier", "Various Artists"),
        # The alias is this file's artist, but the matcher scopes it by its album artist: the alias-expanded
        # keys fetch the row, and only the matcher's post-filter keeps it out of Broadcast.
        loose("Elsewhere/08 alias credit.flac", "Former Name", "Someone Else"),
    ]
    fixture.seed(fixture.entry("Owner/Album/01.flac"), *entries)
    _prepare_store(fixture)
    alias_to_canonical = {"Former Name": "Broadcast"}
    canonical_to_aliases = {"Broadcast": ["Former Name"]}
    families = {
        "Broadcast": ["Broadcast", "Broadcast feat. Guest"],
        "Former Name": ["Former Name"],
        "Stereolab": ["Stereolab", "Laetitia Sadier"],
        "Various Artists": ["Various Artists"],
        "Unknown Performer": ["Unknown Performer"],
        "Someone Else": ["Someone Else"],
    }
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)

    def tracks(selected, *, keyed):
        family = browse._expanded_artist_name_list(families[selected], alias_to_canonical, canonical_to_aliases)
        with isolatedPostgres._connect(fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
            if keyed:  # what a request reads
                found = repository._load_non_album_entries(
                    view_state={}, alias_to_canonical=alias_to_canonical, canonical_to_aliases=canonical_to_aliases,
                    visible_artist_names=family, query="", connection=connection,
                )
            else:  # the loader's whole-library path scan, which no request runs any more
                found = browse._non_album_entries_from_inventory_candidates(
                    repository._inventory_repository.load_non_album_candidates(
                        artist_names=family, limit=browse.MAX_NON_ALBUM_CANDIDATE_LIMIT, connection=connection,
                    ),
                    visible_library_categories=[], alias_to_canonical=alias_to_canonical,
                    canonical_to_aliases=canonical_to_aliases, visible_artist_names=family, query="",
                )
        return sorted(Path(str(entry.get("path") or "")).name for entry in found)

    for selected in families:
        assert tracks(selected, keyed=True) == tracks(selected, keyed=False), selected
    # The matcher scopes a loose track by its album artist first, so the compilation belongs to
    # "Various Artists"; the featured credit, the alias and the folder-only track belong to Broadcast.
    assert tracks("Broadcast", keyed=True) == ["01 own.flac", "02 feature.flac", "04 alias.flac", "05 folder only.flac"]
    assert tracks("Various Artists", keyed=True) == ["03 compilation.flac", "07 various.flac"]
    assert tracks("Someone Else", keyed=True) == ["08 alias credit.flac"]
    family = browse._expanded_artist_name_list(families["Broadcast"], alias_to_canonical, canonical_to_aliases)
    with isolatedPostgres._connect(fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
        fetched = repository._stored_loose_candidates_in_scope(
            connection, family, alias_to_canonical, canonical_to_aliases,
        )
    assert "08 alias credit.flac" in {Path(str(row.get("private_path") or "")).name for row in fetched}, (
        "the alias-expanded keys fetch the extra row the matcher must reject"
    )


def test_live_loose_track_read_drains_fifty_waiting_marks_by_key_at_any_store_size(watcher_repair_inventory, monkeypatch):
    """Case 64 (selected-set contract, keyed by waiting marks): with INLINE_DRAIN_LIMIT marks waiting, the
    read request drains them itself in one keyed candidate load. At 20 and 20,000 stored loose rows it reads
    one candidate row per marked file, writes one store row per marked track (affected rows also count the
    cleared marks) and runs a constant number of statements."""
    from music_app.services import library_browse_postgres as browse, loose_track_store
    from tests.py.bounded_interactions import (
        CountingConnection, OperationCounts, _checked_in_entries, measure_scale_pair,
    )

    import sys
    from time import monotonic

    fixture = watcher_repair_inventory
    waiting = loose_track_store.INLINE_DRAIN_LIMIT
    synthetic_base = 9_000_000_000
    started = monotonic()
    drains = []
    shapes = {}

    def phase(name, stored):
        # Written past pytest's capture, so a run that times out still shows where its time went.
        print(f"[case64-drain-contract] stored={stored} {name} t={monotonic() - started:.1f}s",
              file=sys.__stderr__, flush=True)

    def run(stored):
        # The library holds only the INLINE_DRAIN_LIMIT real loose tracks that get marked; the other ``stored``
        # loose rows are written straight into the store, set-based, as copies of a real stored row. The
        # contract is about stored rows: seeding a real library of that size ran the full-scan publication,
        # the startup relation and gallery builds and a drain of every new track before anything was counted.
        _entries, loose_entries = _loose_library(fixture, 5, loose=waiting)
        _prepare_store(fixture)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute("delete from library.non_album_track_rows where track_id >= %s", (synthetic_base,))
            # The first COLLECTION_ROWS stored rows belong to one custom collection, at both sizes, so the
            # collection's page has the same rows to read whatever else is stored.
            connection.execute("""
                insert into library.non_album_track_rows
                  (library_id, track_id, track, scope_keys, list_key, tally, updated_at)
                select seed.library_id, %(base)s + n, jsonb_build_object('files', jsonb_build_array(
                    (seed.track -> 'files' -> 0) || jsonb_build_object(
                      'track_id', %(base)s + n, 'track_file_id', %(base)s + n,
                      'private_path', (seed.track -> 'files' -> 0 ->> 'private_path') || '.stored-' || n,
                      '_order', jsonb_build_array('zz stored', 'Stored ' || lpad(n::text, 6, '0'), '', %(base)s + n))
                    || case when n <= %(collection_rows)s then jsonb_build_object(
                         'exception_type', 'Custom Collection', 'custom_collection_name', 'Stored Collection',
                         'exception_override_present', true) else '{}'::jsonb end)),
                  case when n <= %(collection_rows)s then array['c:Stored Collection'] else array[]::text[] end,
                  -- Listed after the real rows, in their own sections, as the store's writer keys them.
                  case when n <= %(collection_rows)s then '2' || chr(1) || 'custom collection' || chr(1)
                    || 'stored collection' else '0' || chr(1) || 'non-album rarity' || chr(1) end
                    || chr(1) || 'zz stored' || chr(1) || '1' || chr(1) || 'stored ' || lpad(n::text, 6, '0'),
                  jsonb_build_array(jsonb_build_object(
                    'root_id', (seed.track -> 'files' -> 0 ->> 'root_id')::bigint, 'library_category', 'main_library',
                    'exception_type', case when n <= %(collection_rows)s then 'Custom Collection'
                      else 'Non-album rarity' end,
                    'collection_name', case when n <= %(collection_rows)s then 'Stored Collection' else '' end,
                    'duration_seconds', 0)),
                  now()
                from (select library_id, track from library.non_album_track_rows
                      where track_id < %(base)s order by track_id limit 1) seed,
                  generate_series(1, %(stored)s) n
            """, {"base": synthetic_base, "stored": stored, "collection_rows": _COLLECTION_ROWS})
            # Setup only: fresh statistics for the seeded store, so the planner never judges 20,000 rows by
            # an empty table's estimates before autovacuum gets to it; at the larger size also for the library
            # tables the drain's keyed load joins, as autovacuum gives them, so no plan can scan them.
            connection.execute("analyze library.non_album_track_rows")
            if stored > 20:
                connection.execute("analyze library.local_tracks, library.local_artists, library.local_albums,"
                                   " library.local_track_files, library.library_roots")
        phase("seed done", stored)
        before = _store_rows(fixture)
        assert len(before) == stored + waiting
        # Warm the read once (no marks wait yet), so both sizes are measured warm: the relation alias maps
        # are cached per process, and a cold first size ran one more statement (10 vs 9).
        _loose_payload(browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect))
        changed = {
            entry["path"]: {**entry, "title": f"Changed {index}", "mtime": entry["mtime"] + 1}
            for index, entry in enumerate(loose_entries[:waiting])
        }
        fixture.adapter.persist_targeted_inventory_mutation(root_id="repair-main", active_file_entries=changed)
        assert _marks(fixture) == waiting
        counts = OperationCounts()
        repository = browse.PostgresLibraryBrowseRepository(
            fixture.config, connect=lambda *args: CountingConnection(isolatedPostgres._connect(*args), counts),
        )
        loads = []
        load = repository._inventory_repository.load_non_album_candidates

        def counted_load(**kwargs):
            rows = load(**kwargs)
            loads.append(kwargs.get("track_ids"))
            counts.count("candidate_rows", len(rows))
            return rows

        monkeypatch.setattr(repository._inventory_repository, "load_non_album_candidates", counted_load)
        drain = loose_track_store.drain

        def rows_read(raw):
            return {row["relname"]: int(row["rows_read"]) for row in raw.execute(_DRAIN_ROWS_READ_SQL).fetchall()}

        def measured_drain(inventory, connection, **kwargs):
            # The drain on its own: what it adds to the read's shared counters, its wall time, and the table
            # rows it reads. The drain runs inside the read's transaction, so the transaction-local statistics
            # (pg_stat_xact_user_tables) give its reads exactly, with no wait for the asynchronous stats
            # flush. They are read on the uncounted connection, so they add nothing to the read's counters.
            raw = getattr(connection, "_connection", connection)
            read_before = rows_read(raw)
            statements, rows = counts.sql_statements, counts.returned_rows
            drain_started = monotonic()
            cleared = drain(inventory, connection, **kwargs)
            seconds = monotonic() - drain_started
            statement_delta, row_delta = counts.sql_statements - statements, counts.returned_rows - rows
            read_after = rows_read(raw)
            per_table = {
                table: read_after[table] - read_before.get(table, 0)
                for table in read_after if read_after[table] != read_before.get(table, 0)
            }
            drains.append({"stored": stored, "statements": statement_delta, "returned_rows": row_delta,
                           "seconds": seconds, "rows_read": sum(per_table.values()), "per_table": per_table})
            phase(f"drain alone {seconds * 1000:.0f} ms, {sum(per_table.values())} table rows read {per_table}",
                  stored)
            return cleared

        read_page = loose_track_store.read_page
        stored_read = []
        # Patched for the measured read only, so the next size's preparation drains unmeasured.
        with monkeypatch.context() as measured:
            measured.setattr(loose_track_store, "drain", measured_drain)
            measured.setattr(loose_track_store, "read_page", lambda *args, **kwargs: stored_read.append(
                read_page(*args, **kwargs)) or stored_read[-1])
            # These bracket the whole read (state, mark count, inline drain, first page, totals, expand and
            # sort); the drain's own time and reads are logged by measured_drain.
            phase("read start", stored)
            read_started = monotonic()
            first_page = repository.build_library_loose_tracks_payload(query_params={})  # drains inline
            read_seconds = monotonic() - read_started
            page_bytes = len(json.dumps(first_page, default=str))
            phase(f"read done in {read_seconds:.3f} s, {page_bytes} bytes", stored)
        assert len(stored_read) == 1, "one keyed page read"
        assert len(stored_read[0][0]) == min(stored + waiting, loose_track_store.PAGE_SIZE), (
            "the read returns one page of the stored list, whatever the store holds"
        )
        assert len(first_page["library_non_album_tracks"]) == min(stored + waiting, loose_track_store.PAGE_SIZE)
        assert bool(first_page["loose_tracks_page"]["after"]) is (stored + waiting > loose_track_store.PAGE_SIZE)
        # The counts are the whole list's, from the tallies, never from a read of every row.
        assert first_page["loose_tracks_totals"]["track_count"] == stored + waiting
        assert page_bytes <= _LOOSE_FIRST_PAGE_BYTES, f"the first page was {page_bytes} bytes at {stored} stored"
        assert read_seconds < _LOOSE_READ_SECONDS_AT_SCALE, f"the read took {read_seconds:.2f} s at {stored} stored"
        after = _store_rows(fixture)
        assert _marks(fixture) == 0, "the read drained every waiting mark"
        assert len(loads) == 1 and len(loads[0]) == waiting, "one candidate load, keyed by the marked tracks"
        assert sum(1 for track_id in after if before.get(track_id) != after[track_id]) == waiting
        # The read returns one page of the stored list, plus a fixed number of rows for its state, marks,
        # drain, totals and alias maps.
        assert counts.returned_rows <= loose_track_store.PAGE_SIZE + _LOOSE_READ_FIXED_ROWS, (
            f"the read returned {counts.returned_rows} rows at {stored} stored"
        )
        shapes[stored] = {shape: _measure_loose_shape(fixture, params) for shape, params in _LOOSE_REQUEST_SHAPES}
        # A next page reads by key from where the one before ended: the same rows and statements at any size.
        # Where a short first page ends, read uncounted: the measured read is the first page above.
        short_first = browse.PostgresLibraryBrowseRepository(
            fixture.config, connect=isolatedPostgres._connect,
        ).build_library_loose_tracks_payload(query_params={"page_size": str(_NEXT_PAGE_SIZE)})
        shapes[stored]["next page"] = _measure_loose_shape(
            fixture, {"page_size": str(_NEXT_PAGE_SIZE), "after": short_first["loose_tracks_page"]["after"]})
        phase(f"shapes {shapes[stored]}", stored)
        return counts

    interaction = "py:routes/api_read_asgi_routes.py#library_loose_tracks"
    entry = _checked_in_entries()[interaction]
    small, large = measure_scale_pair(
        interaction_id=interaction,
        small=entry["cardinalities"]["small"],
        large=entry["cardinalities"]["production"],
        run=run,
        budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )
    # The registry's growth metric is candidate_rows; a statement per stored track must fail here too.
    assert small.sql_statements == large.sql_statements, (
        f"statements grew from {small.sql_statements} at 20 stored rows to {large.sql_statements} at 20,000"
    )
    # The drain alone is keyed by its marks: the same statements and returned rows at both store sizes.
    assert len(drains) == 2, f"one inline drain per size: {drains}"
    small_drain, large_drain = drains
    assert (small_drain["statements"], small_drain["returned_rows"]) == (
        large_drain["statements"], large_drain["returned_rows"]), f"the drain grew with the store: {drains}"
    # The table rows the drain reads, not just the rows it returns: a drain that scans the store reads 20,000
    # more rows at scale even when it returns the same 50.
    assert large_drain["rows_read"] - small_drain["rows_read"] <= _DRAIN_ROWS_READ_SLACK, (
        f"the drain read {small_drain['rows_read']} table rows at 20 stored and {large_drain['rows_read']} at "
        f"20,000: {small_drain['per_table']} vs {large_drain['per_table']}"
    )
    # Every other request shape the page sends (owner 2026-12-07: opening one collection read the whole list)
    # reads only its own keyed rows: the same stored rows, statements and shown tracks at 20 and 20,000 stored,
    # within the entry's own candidate_rows and sql_statements budgets.
    small_shapes, large_shapes = (shapes[size] for size in sorted(shapes))
    assert small_shapes == large_shapes, f"a keyed shape grew with the store: {small_shapes} vs {large_shapes}"
    for shape, measured in large_shapes.items():
        assert measured["stored_rows"] <= entry["budgets"]["candidate_rows"], (shape, measured)
        assert measured["sql_statements"] <= entry["budgets"]["sql_statements"], (shape, measured)
    assert large_shapes["collection"]["shown"] == _COLLECTION_ROWS
    assert large_shapes["artist"]["shown"] == waiting
    assert large_shapes["next page"]["shown"] == _NEXT_PAGE_SIZE


def test_live_loose_track_drain_load_reaches_library_tables_only_by_key(watcher_repair_inventory):
    """Case 64 (affected-set drain, plan shape): the drain's keyed candidate load, run exactly as the drain runs it
    (on its connection and session state) with the library tables analyzed, reaches every library table only by
    its key. With the statistics of a small library the planner scanned a one-page table once per marked track
    instead (5,859 table rows read for 50 marks on run 46212860478), a read that grows with the library."""
    from music_app.services import library_browse_postgres as browse, loose_track_store

    fixture = watcher_repair_inventory
    _entries, loose_entries = _loose_library(fixture, 5, loose=loose_track_store.INLINE_DRAIN_LIMIT)
    repository = _prepare_store(fixture)
    library_tables = {"local_tracks", "local_artists", "local_albums", "local_track_files", "library_roots"}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("analyze " + ", ".join(f"library.{table}" for table in sorted(library_tables)))
        track_ids = [row["id"] for row in connection.execute(
            "select id from library.local_tracks order by id desc limit %s",
            (loose_track_store.INLINE_DRAIN_LIMIT,)).fetchall()]

    plans = []

    class Explaining:
        """The drain's connection: each candidate statement is also explained in the same session state."""

        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, params=None, *args, **kwargs):
            if "local_track_files" in str(sql) and str(sql).lstrip().lower().startswith("with"):
                plans.append(self._inner.execute("explain (format json) " + str(sql), params).fetchone())
            return self._inner.execute(sql, params, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        rows = loose_track_store._load_candidates(repository._inventory_repository, Explaining(connection), track_ids)
    assert len({row["track_id"] for row in rows}) == len(track_ids)
    assert len(plans) == 1, "one keyed candidate statement"

    def nodes(node):
        yield node
        for child in node.get("Plans", ()):
            yield from nodes(child)

    plan = list(plans[0].values())[0][0]["Plan"]
    scanned = sorted({node.get("Relation Name") for node in nodes(plan)
                      if node["Node Type"] == "Seq Scan" and node.get("Relation Name") in library_tables})
    assert scanned == [], f"the keyed load scanned library tables {scanned}"

def test_live_loose_track_drain_reads_only_its_marked_tracks_at_any_library_size(watcher_repair_inventory):
    """Case 64 (affected-set drain): draining INLINE_DRAIN_LIMIT marked loose tracks reads the same table rows
    whether the library holds 5 or 400 other albums. A plan that reaches the marked tracks through the
    library's index reads every track of the library, so its reads grow with the library."""
    from music_app.services import loose_track_store

    fixture = watcher_repair_inventory
    waiting = loose_track_store.INLINE_DRAIN_LIMIT
    reads = {}
    for albums in (5, 400):
        _entries, loose_entries = _loose_library(fixture, albums, loose=waiting)
        repository = _prepare_store(fixture)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute("analyze library.local_tracks")
            connection.execute("analyze library.local_track_files")
        changed = {
            entry["path"]: {**entry, "title": f"Changed {index}", "mtime": entry["mtime"] + 1}
            for index, entry in enumerate(loose_entries)
        }
        fixture.adapter.persist_targeted_inventory_mutation(root_id="repair-main", active_file_entries=changed)
        assert _marks(fixture) == waiting
        with isolatedPostgres._connect(fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
            # Structural proof that the index path exists, not the performance proof: with sequential scans
            # off, every read is one of the query's own index paths, so the rows counted are the rows its
            # scoping reaches (a few hundred rows otherwise make a whole-table pass the cheapest plan). The
            # real proof is the default-planner drain measurement, flat at both store sizes, in
            # test_live_loose_track_read_drains_fifty_waiting_marks_by_key_at_any_store_size.
            connection.execute("set local enable_seqscan = off")
            before = {row["relname"]: int(row["rows_read"]) for row in connection.execute(_DRAIN_ROWS_READ_SQL)}
            assert loose_track_store.drain(repository._inventory_repository, connection) == waiting
            after = {row["relname"]: int(row["rows_read"]) for row in connection.execute(_DRAIN_ROWS_READ_SQL)}
        reads[albums] = {table: after[table] - before.get(table, 0) for table in after
                         if after[table] != before.get(table, 0)}
    small, large = reads[5], reads[400]
    # Structural proof that the index path exists: at each size, every table is read at most three rows per
    # marked track (its mark, file and owners).
    for albums, per_table in reads.items():
        assert all(rows <= 3 * waiting for rows in per_table.values()), (
            f"the drain beside {albums} albums read more than {3 * waiting} rows of a table: {per_table}"
        )
    assert sum(large.values()) - sum(small.values()) <= _DRAIN_ROWS_READ_SLACK, (
        f"the drain read {sum(small.values())} table rows beside 5 albums and {sum(large.values())} beside 400: "
        f"{small} vs {large}"
    )


def test_live_real_changes_run_every_loose_track_trigger_function_with_overrides(watcher_repair_inventory):
    """Case 64 (phase 1 on sandbox2's data, 42703): a real album-tag change failed in the file trigger, which
    read a column exception_overrides does not have. With overrides present (an object and a bare-string
    payload), a real file change, a track update and an artist rename each run 64's functions without error,
    mark their track, and the drained store equals a full rebuild."""
    from music_app.services import loose_track_store

    fixture = watcher_repair_inventory
    _entries, loose_entries = _loose_library(fixture, 5)
    repository = _prepare_store(fixture)

    def setup_sql(sql, params=None):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute(sql, params or {})
        # A low-level change journals a relation publication that production finishes before the next edit.
        _finish_live_reconciliation(fixture.config)

    def track_of(entry):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return connection.execute(
                """select tracks.id, tracks.library_id, tracks.artist_id from library.local_track_files files
                   join library.local_tracks tracks on tracks.id = files.track_id where files.private_path = %(path)s""",
                {"path": entry["path"]},
            ).fetchone()

    # Tag changes go to loose 0 (keyed override) and loose 1 (none); the track and artist edits to loose 2,
    # whose override names its track, so a tag change cannot replace the track they edit.
    keyed, by_track = track_of(loose_entries[0]), track_of(loose_entries[2])
    setup_sql("""insert into library.exception_overrides (library_id, track_key, override_payload)
                 values (%(library)s, %(path)s, '{"exception_type": "Interview"}'::jsonb)""",
              {"library": keyed["library_id"], "path": loose_entries[0]["path"]})
    # The loader also reads a bare JSON string payload as the exception type.
    setup_sql("""insert into library.exception_overrides (library_id, track_id, override_payload)
                 values (%(library)s, %(track)s, '"Non-album rarity"'::jsonb)""",
              {"library": by_track["library_id"], "track": by_track["id"]})
    loose_track_store.prepare(repository._inventory_repository, repository._owned_connection_context)
    assert _marks(fixture) == 0

    def marked_by(step, action):
        action()
        assert _marks(fixture) >= 1, f"{step} marks its track"
        drained = _loose_payload(repository)
        loose_track_store.build(repository._inventory_repository, repository._owned_connection_context)
        assert drained == _loose_payload(repository), f"after {step}, the drained store differs from a full rebuild"

    for index, entry in enumerate(loose_entries[:2]):
        tagged = {**entry, "album": f"Real Album {index}", "mtime": entry["mtime"] + 1}
        marked_by(f"a real album-tag change ({index})", lambda tagged=tagged: (
            fixture.adapter.persist_targeted_inventory_mutation(root_id="repair-main", active_file_entries={tagged["path"]: tagged})
        ))
    marked_by("a track update", lambda: setup_sql(
        "update library.local_tracks set title = title || ' (edit)' where id = %(track)s", {"track": by_track["id"]},
    ))
    marked_by("an artist rename", lambda: setup_sql(
        "update library.local_artists set name = name || ' (renamed)' where id = %(artist)s", {"artist": by_track["artist_id"]},
    ))


def test_live_loose_tracks_show_the_rows_stored_so_far_while_the_store_builds(watcher_repair_inventory, monkeypatch):
    """Owner (relayed 2026-11-22): "If at least one loose track is already indexed let that page show it",
    with a note that more may appear. The build commits its rows in keyed batches while its state stays
    "building": a read between batches shows the rows stored so far, flagged partial, and queues nothing.
    Each batch loads only its own tracks; only the whole build, once, covers the library."""
    from music_app.services import library_browse_postgres as browse, loose_track_store

    fixture = watcher_repair_inventory
    _entries, loose_entries = _loose_library(fixture, 5, loose=5)
    monkeypatch.setattr(loose_track_store, "BUILD_BATCH", 2)
    queued = []
    monkeypatch.setattr(browse.PostgresLibraryBrowseRepository, "queue_utility_projection_prewarm",
                        lambda self, kind: queued.append(kind))
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    loads = []
    load = repository._inventory_repository.load_non_album_candidates

    def counted_load(**kwargs):
        rows = load(**kwargs)
        loads.append((kwargs.get("track_ids"), len(rows)))
        return rows

    monkeypatch.setattr(repository._inventory_repository, "load_non_album_candidates", counted_load)
    reads, progress = [], []

    def report(stage, **values):
        progress.append((stage, values))
        if stage == "batch":
            payload = repository.build_library_loose_tracks_payload(query_params={})
            reads.append((len(payload["library_non_album_tracks"]), payload["non_album_tracks_deferred"],
                          payload.get("non_album_tracks_partial", False)))

    loose_track_store.build(repository._inventory_repository, repository._owned_connection_context, progress=report)

    assert reads, "the build reports each committed batch"
    for rows, deferred, partial in reads:
        assert (deferred, partial) == ((True, False) if rows == 0 else (False, True)), (
            "no stored row: preparing; any stored row: shown, with more to come"
        )
    assert any(0 < rows < len(loose_entries) for rows, _deferred, _partial in reads), (
        "rows appear batch by batch, before the build ends"
    )
    batches = [values for stage, values in progress if stage == "batch"]
    assert [values["done"] for values in batches] == sorted(values["done"] for values in batches)
    assert batches[-1]["done"] == batches[-1]["total"], "progress reaches tracks done of total"
    assert loads and all(track_ids is not None and 0 < len(track_ids) <= 2 for track_ids, _rows in loads), (
        "every batch loads only its own tracks"
    )
    final = repository.build_library_loose_tracks_payload(query_params={})
    assert len(final["library_non_album_tracks"]) == len(loose_entries)
    assert final["non_album_tracks_deferred"] is False and "non_album_tracks_partial" not in final
    assert queued == [], "a read during the build never queues it"


def test_live_a_rebuild_over_an_existing_store_never_shows_an_empty_list(watcher_repair_inventory, monkeypatch):
    """6.5: a rebuild (builder change, owner rebuild, failed build's retry) builds over the stored rows: each
    batch replaces its own tracks' rows, and only the end removes rows no batch touched. A read between
    batches never sees an empty or shrunken list, and the finished store equals a fresh build."""
    from music_app.services import library_browse_postgres as browse, loose_track_store

    fixture = watcher_repair_inventory
    _entries, loose_entries = _loose_library(fixture, 5, loose=5)
    repository = _prepare_store(fixture)
    before = _loose_payload(repository)
    assert len(before) == len(loose_entries)
    monkeypatch.setattr(loose_track_store, "BUILD_BATCH", 2)
    queued = []
    monkeypatch.setattr(browse.PostgresLibraryBrowseRepository, "queue_utility_projection_prewarm",
                        lambda self, kind: queued.append(kind))
    reads = []

    def report(stage, **_values):
        if stage == "batch":
            payload = repository.build_library_loose_tracks_payload(query_params={})
            reads.append((len(payload["library_non_album_tracks"]), payload["non_album_tracks_deferred"]))

    loose_track_store.build(repository._inventory_repository, repository._owned_connection_context, progress=report)

    assert reads and all(rows == len(loose_entries) and not deferred for rows, deferred in reads), (
        f"the stored list is replaced batch by batch, never emptied: {reads}"
    )
    assert _loose_payload(repository) == before
    assert queued == []


def test_live_loose_track_store_equals_a_full_rebuild_after_each_change(watcher_repair_inventory):
    """Case 64's deciding test: after each change the drained store reads the same as a full rebuild."""
    from music_app.services import loose_track_store

    fixture = watcher_repair_inventory
    entries, loose_entries = _loose_library(fixture, 8)
    repository = _prepare_store(fixture)

    def setup_sql(sql, params=None):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute(sql, params or {})
        # A low-level change journals a relation publication that production finishes before the next edit.
        _finish_live_reconciliation(fixture.config)

    def rebuilt_equals_drained(step):
        drained = _loose_payload(repository)
        drained_totals = _loose_pages(repository)[1]
        # One track per page: each page continues the one before it in list order.
        assert _loose_pages(repository, page_size=1)[0] == _loose_pages(repository)[0], (
            f"after {step}, paging one track at a time differs from one page")
        loose_track_store.build(repository._inventory_repository, repository._owned_connection_context)
        rebuilt = _loose_payload(repository)
        assert drained == rebuilt, f"after {step}, the drained store differs from a full rebuild"
        # The tallies the drained writes kept by difference equal the rebuild's, and a recount of the rows.
        assert drained_totals == _loose_pages(repository)[1], f"after {step}, the tallies differ from a full rebuild"
        _assert_tallies_recount_rows(fixture)

    no_problem = {**loose_entries[1], "title": "No problem, new title", "mtime": loose_entries[1]["mtime"] + 1}
    fixture.adapter.persist_targeted_inventory_mutation(root_id="repair-main", active_file_entries={no_problem["path"]: no_problem})
    rebuilt_equals_drained("a tag edit of a loose file without a membership problem")

    gaining = {**entries[0], "exception_type": "Non-album rarity", "mtime": entries[0]["mtime"] + 1}
    fixture.adapter.persist_targeted_inventory_mutation(root_id="repair-main", active_file_entries={gaining["path"]: gaining})
    rebuilt_equals_drained("an album track becoming a rarity")

    setup_sql("update library.local_artists set name = name || ' (renamed)' where name = %(name)s", {"name": "Loose Artist 2"})
    rebuilt_equals_drained("an artist rename")

    setup_sql("""update library.local_albums set title = 'Unknown Album'
                 where id = (select album_id from library.local_tracks where album_id is not null limit 1)""")
    rebuilt_equals_drained("an album retitled to a loose value")

    marks_before = _marks(fixture)
    setup_sql("update library.library_roots set is_active = false where metadata ->> 'root_id' = 'repair-hoard'")
    assert _marks(fixture) == marks_before, "a root on or off writes no mark"
    rebuilt_equals_drained("a root turned off")

    setup_sql("""insert into library.exception_overrides (library_id, track_key, override_payload)
                 select tracks.library_id, files.private_path, '{"exception_type": "Interview"}'::jsonb
                 from library.local_track_files files join library.local_tracks tracks on tracks.id = files.track_id
                 where files.private_path = %(path)s""", {"path": entries[1]["path"]})
    rebuilt_equals_drained("an override added")
    setup_sql("delete from library.exception_overrides where track_key = %(path)s", {"path": entries[1]["path"]})
    rebuilt_equals_drained("an override removed")

    unchanged = {entry["path"]: entry for entry in entries[2:4]}
    marks_before = _marks(fixture)
    fixture.adapter.persist_targeted_inventory_mutation(root_id="repair-main", active_file_entries=unchanged)
    assert _marks(fixture) == marks_before, "a no-change pass writes no mark"

    removed = loose_entries[0]
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={}, deleted_paths=(removed["path"],),
    )
    rebuilt_equals_drained("a loose file deleted")


def test_live_featured_artist_rebuild_preserves_guests_and_suppresses_owner_variants(
    watcher_repair_inventory,
    monkeypatch,
):
    from scripts import rebuild_local_album_featured_artists as rebuild

    fixture = watcher_repair_inventory
    owner = fixture.entry(
        "Owner/Rebuild Album/01.flac",
        artist="Owner",
        album="Rebuild Album",
    )
    guest = fixture.entry(
        "Owner/Rebuild Album/02.flac",
        artist="Guest Artist",
        album="Rebuild Album",
    )
    fixture.seed(owner, guest)
    monkeypatch.setenv("ALBUM_HAVEN_DATABASE_URL", fixture.setup_url)
    monkeypatch.setattr(rebuild, "_connect", isolatedPostgres._connect)

    rebuild.rebuild_featured_artist_rows(apply=True)

    alias = fixture.entry(
        "Owner/Rebuild Album/03.flac",
        artist="OWNER.",
        album="Rebuild Album",
    )
    fixture.seed(owner, guest, alias)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            """
            insert into library.local_album_featured_artists (
              library_id,
              album_id,
              artist_id,
              featured_kind,
              metadata
            )
            select
              album.library_id,
              album.id,
              artist.id,
              'featured_track_artist',
              '{"source":"test_owner_variant"}'::jsonb
            from library.local_albums as album
            join library.local_artists as artist
              on artist.library_id = album.library_id
             and artist.name = 'OWNER.'
            where album.title = 'Rebuild Album'
            on conflict do nothing
            """
        )
        connection.commit()

    rebuild.rebuild_featured_artist_rows(apply=True)

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        rows = connection.execute(
            """
            select artist.name, featured.featured_kind
            from library.local_album_featured_artists as featured
            join library.local_albums as album
              on album.id = featured.album_id
            join library.local_artists as artist
              on artist.id = featured.artist_id
            where album.title = 'Rebuild Album'
            order by artist.name, featured.featured_kind
            """
        ).fetchall()

    assert ("OWNER.", "featured_track_artist") not in {
        (row["name"], row["featured_kind"]) for row in rows
    }, rows
    assert ("Owner", "owner") in {
        (row["name"], row["featured_kind"]) for row in rows
    }, rows
    assert ("Guest Artist", "featured_track_artist") in {
        (row["name"], row["featured_kind"]) for row in rows
    }, rows


@pytest.mark.parametrize("missing_cover", [False, True])
def test_live_spotify_quota_problem_is_durable_and_clears_after_recovery(watcher_repair_inventory, missing_cover):
    from music_app.services.cover_provider_outcomes_postgres import persist_cover_provider_outcomes
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    entry = fixture.entry("Owner/Quota Album/01.flac", album="Quota Album")
    if not missing_cover:
        cover = Path(entry["path"]).with_name("cover.jpg")
        cover.write_bytes(b"existing-test-cover")
        entry.update(cover_path=str(cover), local_cover_width=1200, local_cover_height=1200)
    fixture.seed(entry)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        album = connection.execute("select id, album_key from library.local_albums where title = 'Quota Album'").fetchone()
    repository = PostgresLibraryBrowseRepository(fixture.config)
    initial = repository.build_problematic_files_payload()
    assert all("Spotify cover search quota exceeded" not in item["problem_reasons"] for item in initial["items"])

    persist_cover_provider_outcomes(fixture.config, album_id=album["id"], album_key=album["album_key"], outcomes={
        "search_spotify": {"category": "rate_limit_quota", "http_status": 429, "retry_at": 9999999999},
    })
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        outcome = connection.execute("select task_key, status, metadata from ops.cover_lookup_tasks where metadata ->> 'source_family' = 'automatic_cover_provider_outcomes_v1'").fetchone()
    assert outcome is not None
    assert outcome["task_key"] == f"{album['id']}:search_spotify"
    assert outcome["status"] == "failed"
    assert outcome["metadata"]["category"] == "rate_limit_quota"
    assert any(row["spotify_cover_quota_exceeded"] for row in repository._load_problematic_file_rows())
    payload = repository.build_problematic_files_payload()
    item = next(item for item in payload["items"] if item["name"] == "Quota Album")
    assert "Spotify cover search quota exceeded" in item["problem_reasons"]
    assert ("Missing cover art" in item["problem_reasons"]) is missing_cover
    detail = repository.build_problematic_file_detail_payload(item["key"])
    assert "Spotify cover search quota exceeded" in detail["problem_reasons"]

    persist_cover_provider_outcomes(fixture.config, album_id=album["id"], album_key=album["album_key"], outcomes={
        "search_spotify": {"category": "no_candidate"},
    })
    recovered = repository.build_problematic_files_payload()
    assert all("Spotify cover search quota exceeded" not in item["problem_reasons"] for item in recovered["items"])
    if missing_cover:
        item = next(item for item in recovered["items"] if item["name"] == "Quota Album")
        assert "Missing cover art" in item["problem_reasons"]


def test_live_duplicate_sources_only_projection_matches_complete_candidate_rows(watcher_repair_inventory):
    from music_app.services.library_browse_postgres import _duplicate_sources_from_rows, _problematic_files_sql
    from psycopg.types.json import Jsonb

    fixture = watcher_repair_inventory
    entries = []
    for root in (0, 1):
        for disc in (1, 2):
            item = fixture.entry(f"Owner/Unicode Copy/CD{disc}/song.flac", root=root, album="Caf\u00e9")
            item.update(album_artist="Stra\u00dfe", artist="Stra\u00dfe", disc_number=disc)
            entries.append(item)
    mixed = fixture.entry("Owner/Mixed/CD1/main.flac", album="Mixed Main")
    companion = fixture.entry("Owner/Mixed/CD2/companion.flac", album="Mixed Companion")
    entries.extend([mixed, companion])
    for year in (2001, 2002):
        item = fixture.entry(f"Owner/Year Split/{year}.flac", album="Year Split")
        item["year"] = year
        entries.append(item)
    metadata_entries = {}
    for kind in ("missing", "null", "scalar", "empty", "explicit_null"):
        item = fixture.entry(f"Owner/Metadata {kind}/song.flac", album=f"Metadata {kind}")
        metadata_entries[kind] = item
        entries.append(item)
    stale = fixture.entry("Owner/Stale/song.flac", album="Stale")
    entries.append(stale)
    fixture.seed(*entries)

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for kind, item in metadata_entries.items():
            if kind == "missing":
                connection.execute("update library.local_track_files set metadata = metadata #- '{scan_cache,file_entry}' where private_path = %s", (item["path"],))
            else:
                raw = {"null": None, "scalar": "not-an-object", "empty": {},
                       "explicit_null": {"album": None, "album_artist": None, "year": None}}[kind]
                connection.execute("update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,file_entry}', %s::jsonb) where private_path = %s", (Jsonb(raw), item["path"]))
        connection.execute("update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true'::jsonb) where private_path = %s", (stale["path"],))
        # Omit the companion ID: both query modes must discover it through the
        # complete physical-container closure, including the other disc folder.
        companion_id = connection.execute("select tracks.album_id from library.local_track_files files join library.local_tracks tracks on tracks.id = files.track_id where files.private_path = %s", (companion["path"],)).fetchone()["album_id"]
        album_ids = [row["id"] for row in connection.execute("select id from library.local_albums where id <> %s", (companion_id,)).fetchall()]
        for inactive in (False, True):
            if inactive:
                connection.execute("update library.library_roots set is_active = false where root_path = %s", (fixture.roots[1]["path"],))
            params = {"album_ids": album_ids}
            full = connection.execute(_problematic_files_sql(duplicate_candidates=True), params).fetchall()
            slim = connection.execute(_problematic_files_sql(duplicate_candidates=True, duplicate_sources_only=True), params).fetchall()
            full_by_identity = {(row["album_key"], row["track_key"], row["file_private_path"]): row for row in full}
            slim_by_identity = {(row["album_key"], row["track_key"], row["file_private_path"]): row for row in slim}
            assert len(full_by_identity) == len(full)
            assert len(slim_by_identity) == len(slim)
            assert set(slim_by_identity) == set(full_by_identity)
            slim_by_path = {row["file_private_path"]: row for row in slim if row["file_private_path"]}
            assert companion["path"] in slim_by_path
            assert stale["path"] not in slim_by_path
            assert any(path.startswith(fixture.roots[1]["path"]) for path in slim_by_path) is not inactive
            preserved = (
                "album_key", "album_title", "album_release_year", "album_cover_path", "artist_name",
                "track_key", "track_title", "disc_number", "track_number", "duration_seconds",
                "file_private_path", "file_library_root_id", "file_library_root_category",
                "file_entry",
            )
            for identity, row in full_by_identity.items():
                assert {key: slim_by_identity[identity][key] for key in preserved} == {key: row[key] for key in preserved}
                assert slim_by_identity[identity].get("file_entry_is_object") == row.get("file_entry_is_object")
            assert slim_by_path[metadata_entries["missing"]["path"]]["file_entry"] is None
            assert slim_by_path[metadata_entries["null"]["path"]]["file_entry"] is None
            assert slim_by_path[metadata_entries["scalar"]["path"]]["file_entry"] == "not-an-object"
            assert slim_by_path[metadata_entries["empty"]["path"]]["file_entry"] == {}
            assert slim_by_path[metadata_entries["explicit_null"]["path"]]["file_entry"] == {"album": None, "album_artist": None, "year": None}
            assert _duplicate_sources_from_rows(slim) == _duplicate_sources_from_rows(full)


def test_live_stray_soundtrack_copy_is_duplicate_not_gallery_album(
    watcher_repair_inventory,
):
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
        _duplicate_candidate_album_ids_for_keys_sql,
        _duplicate_source_rows_for_album_ids_sql,
        _duplicate_sources_from_rows,
        _root_gallery_membership_sql,
    )

    fixture = watcher_repair_inventory

    def track(path, *, album, album_artist, title, number, duration, year=2026):
        entry = fixture.entry(path, album=album, artist=album_artist)
        entry.update(
            album_artist=album_artist,
            title=title,
            track_number=number,
            duration_seconds=duration,
            year=year,
        )
        return entry

    fixture.seed(
        track(
            "Various Artists/The Prince Of Egypt/01.flac",
            album="The Prince Of Egypt",
            album_artist="Various Artists",
            title="Deliver Us",
            number=1,
            duration=240,
        ),
        track(
            "Various Artists/The Prince Of Egypt/02.flac",
            album="The Prince Of Egypt",
            album_artist="Various Artists",
            title="The Reprimand",
            number=2,
            duration=125,
        ),
        track(
            "Various Artists/The Prince Of Egypt/03.flac",
            album="The Prince Of Egypt",
            album_artist="Various Artists",
            title="Following Tzipporah",
            number=3,
            duration=110,
        ),
        track(
            "Guest Copies/Ofra Haza & Eden Riegel - Deliver Us.flac",
            album="The Prince Of Égypt",
            album_artist="Ofra Haza & Eden Riegel",
            title="Deliver Ús",
            number=1,
            duration=242,
            year=2025,
        ),
        track(
            "Singles/Genuine Artist/Only Song.flac",
            album="Only Song",
            album_artist="Genuine Artist",
            title="Only Song",
            number=1,
            duration=180,
        ),
        track(
            "Other/Different Song.flac",
            album="The Prince Of Egypt",
            album_artist="Different Artist",
            title="Not Deliver Us",
            number=1,
            duration=242,
        ),
    )

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        albums = {
            row["album_key"]: row
            for row in connection.execute(
                """
                select id, album_key,
                  metadata -> 'stray_duplicate_of' as stray_duplicate_of
                from library.local_albums
                """
            ).fetchall()
        }
        stray_key = next(
            key for key in albums if key.startswith("ofra haza & eden riegel::")
        )
        source_key = next(key for key in albums if key.startswith("various artists::"))
        assert albums[stray_key]["stray_duplicate_of"]["album_key"] == source_key
        assert all(
            row["stray_duplicate_of"] is None
            for key, row in albums.items()
            if key != stray_key
        )
        gallery_keys = {
            row["album_key"]
            for row in connection.execute(
                _root_gallery_membership_sql(),
                {"category_count": 0, "visible_categories": []},
            ).fetchall()
        }
        candidate_ids = {
            row["album_id"]
            for row in connection.execute(
                _duplicate_candidate_album_ids_for_keys_sql(),
                {"album_keys": [source_key]},
            ).fetchall()
        }
        duplicate_rows = connection.execute(
            _duplicate_source_rows_for_album_ids_sql(),
            {"album_ids": sorted(candidate_ids)},
        ).fetchall()
        duplicate_projection = _duplicate_sources_from_rows(duplicate_rows)
        assert {albums[source_key]["id"], albums[stray_key]["id"]} <= candidate_ids
        assert duplicate_projection[source_key]["has_duplicate_files"], {
            "candidate_ids": candidate_ids,
            "projection_keys": sorted(duplicate_projection),
        }
    assert stray_key not in gallery_keys
    assert source_key in gallery_keys
    assert any(key.startswith("genuine artist::") for key in gallery_keys)
    assert any(key.startswith("different artist::") for key in gallery_keys)

    repository = PostgresLibraryBrowseRepository(fixture.config)
    source = repository.build_problematic_file_detail_payload(source_key)
    stray = repository.build_problematic_file_detail_payload(stray_key)
    assert "Duplicate files" in source["problem_reasons"], source.get("duplicate_sources")
    assert "Duplicate files" in stray["problem_reasons"], stray.get("duplicate_sources")
    assert any(
        "Ofra Haza & Eden Riegel - Deliver Us.flac" in track["path"]
        for duplicate_source in source["duplicate_sources"]
        for track in duplicate_source["tracks"]
    )
    # SMALL-SOUNDTRACK-GUEST: the guest copy has its own Duplicate files row in the soundtrack's open entry.
    guest_rows = [row for row in source["track_problem_rows"]
                  if row["path"].endswith("Ofra Haza & Eden Riegel - Deliver Us.flac")]
    assert [row["reasons"] for row in guest_rows] == [["Duplicate files"]], source["track_problem_rows"]
    assert guest_rows[0]["path"] in source["problematic_track_paths"]

    from music_app.services.scoped_relation_projection import (
        _refresh_stray_duplicate_ownership,
    )
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        connection.execute(
            """
            update library.local_track_files files
            set metadata=jsonb_set(files.metadata, '{scan_cache,stale}', 'true'::jsonb)
            from library.local_tracks tracks
            where tracks.id=files.track_id and tracks.album_id=%s
            """,
            (albums[source_key]["id"],),
        )
        library_id = connection.execute(
            "select library_id from library.local_albums where id=%s",
            (albums[stray_key]["id"],),
        ).fetchone()["library_id"]
        # Only the guest copy is the input: the owner it leaves is republished too, so the soundtrack's
        # Problematic Files duplicates drop it (SMALL-SOUNDTRACK-GUEST).
        republished = _refresh_stray_duplicate_ownership(connection, library_id, {albums[stray_key]["id"]})
        connection.commit()
        assert republished == {albums[stray_key]["id"], albums[source_key]["id"]}
        assert connection.execute(
            "select metadata -> 'stray_duplicate_of' as ownership from library.local_albums where id=%s",
            (albums[stray_key]["id"],),
        ).fetchone()["ownership"] is None
        gallery_keys = {
            row["album_key"]
            for row in connection.execute(
                _root_gallery_membership_sql(),
                {"category_count": 0, "visible_categories": []},
            ).fetchall()
        }
    assert stray_key in gallery_keys

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        connection.execute(
            """
            update library.local_track_files files
            set metadata=jsonb_set(files.metadata, '{scan_cache,stale}', 'false'::jsonb)
            from library.local_tracks tracks
            where tracks.id=files.track_id and tracks.album_id=%s
            """,
            (albums[source_key]["id"],),
        )
        # The guest copy joins the soundtrack again: the owner it joins is republished with it, and an
        # unchanged same-title album is not.
        republished = _refresh_stray_duplicate_ownership(connection, library_id, {albums[stray_key]["id"]})
        connection.commit()
        assert republished == {albums[stray_key]["id"], albums[source_key]["id"]}
        assert connection.execute(
            "select metadata #>> '{stray_duplicate_of,album_key}' as owner from library.local_albums where id=%s",
            (albums[stray_key]["id"],),
        ).fetchone()["owner"] == source_key
        assert _refresh_stray_duplicate_ownership(connection, library_id, {albums[stray_key]["id"]}) == {
            albums[stray_key]["id"]}


@pytest.mark.parametrize("stored_albums", [2, 1])
def test_live_complete_duplicate_albums_with_title_variants_share_one_gallery_card(
    watcher_repair_inventory, stored_albums,
):
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
        _root_gallery_membership_sql,
    )
    from music_app.services.scoped_relation_projection import _refresh_stray_duplicate_ownership

    fixture = watcher_repair_inventory

    def track(path, *, album, title, number, duration):
        entry = fixture.entry(path, album=album, artist="Fabrizio De André")
        entry.update(
            album_artist="Fabrizio De André",
            title=title,
            track_number=number,
            duration_seconds=duration,
            year=1971,
        )
        return entry

    titles = [
        ("La Guerra Di Piero", 205),
        ("Il Testamento Di Tito", 310),
        ("Il Suonatore Jones", 265),
    ]
    variants = [
        "Non Al Denaro Non all'amore Nè Al Cielo",
        "Non al denaro non all'amore né al cielo",
    ]
    # A full scan stores title variants as one album. Two rows come from albums stored apart, so
    # seed the second under a title of its own and give it the variant afterwards.
    seeded_titles = variants if stored_albums == 1 else [variants[0], "Stored Apart"]
    fixture.seed(*[
        track(
            f"Fabrizio De André/{folder}/{number:02}.flac",
            album=album,
            title=title,
            number=number,
            duration=duration,
        )
        for folder, album in zip(variants, seeded_titles)
        for number, (title, duration) in enumerate(titles, start=1)
    ])
    if stored_albums == 1:
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            albums = connection.execute("select album_key from library.local_albums").fetchall()
            cards = connection.execute(
                _root_gallery_membership_sql(),
                {"category_count": 0, "visible_categories": []},
            ).fetchall()
        assert len(albums) == 1
        assert {row["album_key"] for row in cards} == {albums[0]["album_key"]}
        detail = PostgresLibraryBrowseRepository(fixture.config).build_problematic_file_detail_payload(
            albums[0]["album_key"],
        )
        assert "Duplicate files" in detail["problem_reasons"]
        return
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_albums set title = %s where title = 'Stored Apart'", (variants[1],))
        connection.commit()
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = connection.execute("select id, library_id from library.local_albums").fetchall()
        _refresh_stray_duplicate_ownership(connection, rows[0]["library_id"], {row["id"] for row in rows})
        connection.commit()

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        matching_albums = connection.execute(
            """
            select id, album_key, metadata -> 'stray_duplicate_of' as duplicate_of
            from library.local_albums
            where lower(title) like 'non al denaro%'
            order by id
            """
        ).fetchall()
        assert len(matching_albums) == 2
        assert matching_albums[0]["duplicate_of"] is None
        assert matching_albums[1]["duplicate_of"]["album_id"] == matching_albums[0]["id"]

        gallery_keys = {
            row["album_key"]
            for row in connection.execute(
                _root_gallery_membership_sql(),
                {"category_count": 0, "visible_categories": []},
            ).fetchall()
        }
        assert len(gallery_keys & {row["album_key"] for row in matching_albums}) == 1


@pytest.mark.parametrize("exception_source", ["stored", "path_override", "track_override", "clear_override"])
def test_live_missing_album_projection_respects_effective_rarity(watcher_repair_inventory, exception_source):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from psycopg.types.json import Jsonb
    fixture = watcher_repair_inventory
    item = fixture.entry("Owner/Rarity/song.flac")
    ordinary = fixture.entry("Owner/Ordinary/song.flac", album="Ordinary Album")
    fixture.seed(item, ordinary)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        if exception_source in {"stored", "clear_override"}:
            connection.execute("update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,file_entry,exception_type}', '\"non-album rarity\"'::jsonb) where private_path = %s", (item["path"],))
        if exception_source != "stored":
            connection.execute("""
                insert into library.exception_overrides (library_id, track_key, track_id, override_payload)
                select library.local_tracks.library_id, %s, %s::bigint,
                       %s::jsonb from library.local_tracks where track_key = %s
            """, (item["path"] if exception_source != "track_override" else "unmatched-override-key",
                  connection.execute("select id from library.local_tracks where track_key = %s", (item["path"],)).fetchone()["id"] if exception_source == "track_override" else None,
                  Jsonb({"exception_type": None if exception_source == "clear_override" else "non-album rarity"}), item["path"]))
        connection.execute("update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true'::jsonb)")
    repository = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    rows = repository._load_missing_album_rows()
    assert {row["album_key"] for row in rows} == ({"owner::repair album", "owner::ordinary album"} if exception_source == "clear_override" else {"owner::ordinary album"})
    assert {row["album_key"] for row in repository._load_missing_album_rows("owner::ordinary album")} == {"owner::ordinary album"}
    assert repository._load_missing_album_rows("owner::absent") == []


def test_live_problematic_files_retains_source_album_after_rarity_override(watcher_repair_inventory):
    from music_app.services.cache import persist_structural_tag_edit_for_config
    from music_app.services.exception_overrides import set_track_exception_override
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    first = fixture.entry("Owner/Rarity Source/01.flac", album="Rarity Source")
    second = fixture.entry("Owner/Rarity Source/02.flac", album="Rarity Source")
    first["track_number"] = 2
    # An exception alone never lists an album (owner, 2026-11-30): this one is listed for its missing cover.
    fixture.seed(first, second)
    repository = PostgresLibraryBrowseRepository(
        fixture.config,
        connect=isolatedPostgres._connect,
    )

    [listed] = [item for item in repository.build_problematic_files_payload()["items"] if item["name"] == "Rarity Source"]
    assert listed["problem_reasons"] == ["Missing cover art"]

    set_track_exception_override(fixture.config, first["path"], "Non-album rarity")
    persist_structural_tag_edit_for_config(
        fixture.config,
        changed_paths={first["path"]},
        previous_file_entries={first["path"]: dict(first)},
        updated_file_entries={
            first["path"]: {**first, "exception_type": "Non-album rarity"}
        },
        changed_field_names={"exception_type"},
    )

    item = next(
        item
        for item in repository.build_problematic_files_payload()["items"]
        if item["name"] == "Rarity Source"
    )
    assert item["problem_reasons"] == ["Missing cover art"]
    detail = repository.build_problematic_file_detail_payload(item["key"])
    assert detail is not None
    assert first["path"] in detail["track_paths"]


@pytest.mark.parametrize("other_root", [False, True])
@pytest.mark.parametrize("operation", ["update", "delete"])
def test_live_targeted_featured_sync_keeps_other_album_directories(watcher_repair_inventory, other_root, operation):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler
    fixture = watcher_repair_inventory
    changed = fixture.entry("Owner/Copy One/one.flac", artist="Owner feat. Old Guest")
    untouched = fixture.entry("Owner/Copy Two/two.flac", root=int(other_root), artist="Owner feat. Retained Guest")
    fixture.seed(changed, untouched)
    # Rated, so deleting both copies keeps the album as Missing instead of removing it as untouched.
    _rate_live_album(fixture, "owner::repair album")
    changed = {**changed, "artist": "Owner feat. New Guest"}
    if operation == "delete":
        Path(changed["path"]).unlink()
    result = TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: {**changed, "path": str(path)}, wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(root_id="repair-main", paths=(Path(changed["path"]),) if operation == "update" else (), deleted_paths=() if operation == "update" else (Path(changed["path"]),), deleted_subtrees=(), moves=()))
    assert result.revision > 0
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        rows = connection.execute("""
            select a.name from library.local_album_featured_artists f
            join library.local_artists a on a.id = f.artist_id
            join library.local_albums album on album.id = f.album_id
            where album.album_key = 'owner::repair album' and f.featured_kind = 'featured_track_artist'
        """).fetchall()
    assert {row["name"] for row in rows} == ({"New Guest", "Retained Guest"} if operation == "update" else {"Retained Guest"})
    if operation == "delete":
        Path(untouched["path"]).unlink()
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id=fixture.roots[int(other_root)]["id"], active_file_entries={}, deleted_paths=(untouched["path"],),
        )
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            retained = connection.execute("""
                select a.name from library.local_album_featured_artists f
                join library.local_artists a on a.id = f.artist_id
                join library.local_albums album on album.id = f.album_id
                where album.album_key = 'owner::repair album' and f.featured_kind = 'featured_track_artist'
            """).fetchall()
            assert connection.execute("select bool_and(scan_cache_stale) as all_stale from library.local_track_files").fetchone()["all_stale"]
        assert {row["name"] for row in retained} == {"Retained Guest"}


def _rate_live_album(fixture, album_key, rating=5):
    """A user rating: the album is the user's, so deleting its files keeps it as Missing."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            """insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
               select owners.account_id, albums.library_id, albums.album_key, %s, 'user'
               from library.local_albums albums
               join library.libraries libraries on libraries.id = albums.library_id
               join app.bootstrap_owners owners on owners.account_id = libraries.owner_account_id
               where albums.album_key = %s""",
            (rating, album_key),
        )


def freeze_legacy_copy(connection):
    """A database prepared before 0312 kept a copy of the legacy contract in the library row."""
    connection.execute("""update library.libraries set metadata=jsonb_set(metadata,'{scan_cache,relation_views}',
        library.local_relation_compatibility_views(id)) where library_kind='local'""")


def _live_album_rows(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        albums = {
            row["album_key"]: row for row in connection.execute(
                "select album_key, title, release_year, metadata ->> 'source' as source from library.local_albums"
            ).fetchall()
        }
        members = {
            row["private_path"]: row["album_key"] for row in connection.execute(
                """
                select files.private_path, albums.album_key
                from library.local_track_files files
                join library.local_tracks tracks on tracks.id = files.track_id
                left join library.local_albums albums on albums.id = tracks.album_id
                where files.scan_cache_stale is false
                """
            ).fetchall()
        }
    return albums, members


def _live_reconcile(fixture, entries, *folders):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    return TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: dict(entries[str(path)]), wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(
        root_id="repair-main", paths=tuple(Path(folder) for folder in folders),
        deleted_paths=(), deleted_subtrees=(), moves=(),
    ))


def test_live_watcher_album_of_a_new_year_never_rewrites_another_years_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    old_year = {**fixture.entry("Owner/Demo 2020/01.flac", album="Demo Album"), "year": 2020}
    fixture.seed(old_year)
    new_year = {**fixture.entry("Owner/Demo 2021/01.flac", album="Demo Album"), "year": 2021}

    result = _live_reconcile(fixture, {new_year["path"]: new_year}, Path(new_year["path"]).parent)

    assert result.revision > 0
    albums, members = _live_album_rows(fixture)
    # Both years are year-split exactly as a full scan would; neither album is rewritten.
    years = {albums[key]["release_year"] for key in members.values()}
    assert years == {2020, 2021}
    assert albums[members[old_year["path"]]]["release_year"] == 2020
    assert albums[members[new_year["path"]]]["release_year"] == 2021
    assert members[old_year["path"]] != members[new_year["path"]]


def test_live_watcher_follows_the_year_split_key_a_full_scan_created(watcher_repair_inventory):
    # Mirrors sandbox2 2026-11-04: incoming 'unknown artist::' (2021) collided
    # with the full scan's 'unknown artist::::year::2021'.
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Owner/Seed/01.flac", album="Seed Album"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        owner = connection.execute(
            "select id, library_id from library.local_artists where artist_key = 'owner'"
        ).fetchone()
        connection.execute(
            """
            insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)
            values (%(library)s, %(artist)s, 'owner::demo album', 'Demo Album', 2020, '{"source": "legacy"}'::jsonb),
                   (%(library)s, %(artist)s, 'owner::demo album::year::2021', 'Demo Album', 2021, '{"source": "legacy"}'::jsonb)
            """,
            {"library": owner["library_id"], "artist": owner["id"]},
        )
    arrival = {**fixture.entry("Owner/Demo 2021/01.flac", album="Demo Album"), "year": 2021}

    result = _live_reconcile(fixture, {arrival["path"]: arrival}, Path(arrival["path"]).parent)

    assert result.revision > 0
    albums, members = _live_album_rows(fixture)
    assert members[arrival["path"]] == "owner::demo album::year::2021"
    assert albums["owner::demo album"]["release_year"] == 2020, "the other year's album is not rewritten"


def test_live_watcher_keeps_two_editions_in_separate_folders_as_two_albums(watcher_repair_inventory):
    # SMALL-11: Dragonland «Holy War», 2002 (13 tracks, no disc tag) in the library and a
    # 2014 reissue (12 tracks tagged disc 1) in a download folder. A watcher batch that
    # saw both folders collapsed the 2014 files into the 2002 album.
    fixture = watcher_repair_inventory
    first = [
        {**fixture.entry(f"Owner/2002 - Holy War/{number:02d}.flac", album="Holy War"),
         "year": 2002, "track_number": number, "disc_number": None}
        for number in range(1, 14)
    ]
    reissue = [
        {**fixture.entry(f"Downloads/Owner - Holy War (2014)/{number:02d}.flac", album="Holy War"),
         "year": 2014, "track_number": number, "disc_number": 1}
        for number in range(1, 13)
    ]
    fixture.seed(*first, *reissue)
    entries = {entry["path"]: entry for entry in (*first, *reissue)}

    result = _live_reconcile(
        fixture, entries, Path(first[0]["path"]).parent, Path(reissue[0]["path"]).parent,
    )

    assert result.revision > 0
    albums, members = _live_album_rows(fixture)
    first_keys = {members[entry["path"]] for entry in first}
    reissue_keys = {members[entry["path"]] for entry in reissue}
    assert len(first_keys) == 1 and len(reissue_keys) == 1
    assert first_keys != reissue_keys, "the two editions stay two albums"
    assert albums[first_keys.pop()]["release_year"] == 2002
    assert albums[reissue_keys.pop()]["release_year"] == 2014


def test_live_guest_artist_track_stays_in_its_soundtrack_album(watcher_repair_inventory):
    # Owner (MusicBrainz review, sandbox6): «The Hobbit: The Desolation of Smaug»
    # showed Ed Sheeran's «I See Fire» as its own one-track album. The soundtrack
    # folder tags most tracks Howard Shore / VA and that one Ed Sheeran.
    fixture = watcher_repair_inventory
    album = "The Hobbit: The Desolation of Smaug"
    folder = "OST/2013 - The Hobbit - The Desolation of Smaug - (Special Edition)"
    score = [
        {**fixture.entry(f"{folder}/disc {disc}/{number:02d}.flac", artist="Howard Shore", album=album),
         "album_artist": "VA" if disc == 1 and number == 1 else "Howard Shore",
         "edition": "Special Edition", "disc_number": disc, "track_number": number, "year": 2013}
        for disc in (1, 2) for number in range(1, 15) if (disc, number) != (2, 14)
    ]
    guest = {**fixture.entry(f"{folder}/disc 2/14. I See Fire (Ed Sheeran).flac", artist="Ed Sheeran", album=album),
             "album_artist": "Ed Sheeran", "edition": "Special Edition", "disc_number": 2,
             "track_number": 14, "year": 2013}
    fixture.seed(*score, guest)

    albums, members = _live_album_rows(fixture)
    soundtrack = members[guest["path"]]
    assert {members[entry["path"]] for entry in (*score, guest)} == {soundtrack}, "one soundtrack album after a scan"
    assert soundtrack.startswith("howard shore::")

    # A watcher batch that sees only the guest's file keeps it in the soundtrack.
    entries = {entry["path"]: entry for entry in (*score, guest)}
    result = _live_reconcile(fixture, entries, Path(guest["path"]).parent)
    assert result.revision > 0
    albums, members = _live_album_rows(fixture)
    soundtrack = members[score[0]["path"]]
    assert members[guest["path"]] == soundtrack
    assert sum(key == soundtrack for key in members.values()) == 28


def test_live_untagged_files_are_flagged_loose_tracks_and_retire_placeholder_albums(watcher_repair_inventory):
    # Owner 2026-11-04: absent artist/album tags never make "Unknown Artist" or
    # "Unknown Album"; those files are loose tracks flagged in Problematic Files.
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
        invalidate_postgres_utility_projection_cache,
    )

    fixture = watcher_repair_inventory
    tagged = fixture.entry("Owner/Real/01.flac", album="Real Album")
    untagged = {**fixture.entry("Untagged/01.flac", album=""), "artist": "", "album_artist": "Unknown Artist"}
    no_album = fixture.entry("Owner/No Album/01.flac", album="")
    fixture.seed(tagged, untagged, no_album)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_artists limit 1").fetchone()["library_id"]
        # A placeholder album an older scan published, plus a real album that
        # must survive the retirement untouched.
        artist = connection.execute("""insert into library.local_artists (library_id, artist_key, name)
            values (%s, 'unknown artist', 'Unknown Artist')
            on conflict (library_id, artist_key) do update set name = excluded.name returning id""",
            (library_id,)).fetchone()["id"]
        placeholder = connection.execute("""insert into library.local_albums (library_id, artist_id, album_key, title)
            values (%s, %s, 'unknown artist::', '') returning id""", (library_id, artist)).fetchone()["id"]
        connection.execute("""update library.local_tracks set album_id = %s where id = (
            select track_id from library.local_track_files where private_path = %s)""", (placeholder, untagged["path"]))

    fixture.seed(tagged, untagged, no_album)

    albums, members = _live_album_rows(fixture)
    assert members[tagged["path"]] == "owner::real album"
    assert members[untagged["path"]] is None and members[no_album["path"]] is None
    assert set(albums) == {"owner::real album"}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        problems = {row["private_path"]: row["problem"] for row in connection.execute("""select private_path,
            metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' as problem
            from library.local_track_files""").fetchall()}
    assert problems[untagged["path"]] == "Missing artist and album"
    assert problems[no_album["path"]] == "Missing album"
    repository = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    sidebar = [item["artist"] for item in repository.build_root_sidebar_payload()["artists_sidebar"]]
    assert "Owner" in sidebar and "Unknown Artist" not in sidebar
    # Earlier cases share this database URL; start from a cold utility projection.
    invalidate_postgres_utility_projection_cache(database_url=fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"])
    reasons = {reason for item in repository.build_problematic_files_payload()["items"] for reason in item["problem_reasons"]}
    assert {"Missing artist and album", "Missing album"} <= reasons


def test_live_slash_band_name_is_one_artist(watcher_repair_inventory):
    # ID-001: 'To/Die/For' is one band, tagged as a single value.
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    entries = []
    for year, album in ((1999, "All Eternity"), (2001, "Epilogue"), (2003, "Jaded"), (2005, "IV")):
        entry = fixture.entry(f"To Die For/{year} - {album}/01 - Track.flac", artist="To/Die/For", album=album)
        entries.append({**entry, "album_artist": "To/Die/For", "artists": ["To/Die/For"], "year": year})
    fixture.seed(*entries)

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        artists = {row["name"] for row in connection.execute("select name from library.local_artists").fetchall()}
    assert "To" not in artists and "To/Die/For" in artists
    sidebar = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect).build_root_sidebar_payload()
    counts = {item["artist"]: item.get("count") for item in sidebar["artists_sidebar"]}
    assert "To" not in counts and "To/Die/For" in counts


def test_live_root_catch_up_rereads_only_changed_files(watcher_repair_inventory):
    # sandbox2 2026-11-04: an N: catch-up re-read all 54k files and never finished.
    from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    fixture = watcher_repair_inventory
    unchanged, edited = (
        {**fixture.entry(f"Owner/Catch Up/0{index}.flac", album="Catch Up"), "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
         "release_date": None, "compilation_tag": None}
        for index in (1, 2)
    )
    fixture.seed(unchanged, edited)
    Path(edited["path"]).write_bytes(b"retagged media fixture")
    read = []

    def reader(path):
        read.append(str(path))
        stat = Path(path).stat()
        return {**edited, "title": "Retagged", "mtime": stat.st_mtime, "size": stat.st_size}

    root = Path(fixture.roots[0]["path"])
    result = TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=reader, wait=lambda _seconds: None,
    ).reconcile(
        SimpleNamespace(root_id="repair-main", paths=(root,), deleted_paths=(), deleted_subtrees=(root,), moves=()),
        reuse_unchanged_entries=True,
    )

    assert result.health == "healthy"
    assert read == [edited["path"]]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        titles = {row["private_path"]: row["title"] for row in connection.execute("""
            select files.private_path, tracks.title from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id where files.scan_cache_stale is false""").fetchall()}
    assert titles == {unchanged["path"]: "01", edited["path"]: "Retagged"}


def test_live_inventory_published_since_lists_only_newer_watcher_files(watcher_repair_inventory):
    # A superseded full scan adopts exactly these files instead of discarding itself.
    import time

    fixture = watcher_repair_inventory
    untouched = fixture.entry("Owner/Untouched/01.flac", album="Untouched")
    edited = fixture.entry("Owner/Edited/01.flac", album="Edited")
    deleted = fixture.entry("Owner/Deleted/01.flac", album="Deleted")
    fixture.seed(untouched, edited, deleted)
    # Rated, so its deleted file stays as a missing row instead of being removed as untouched.
    _rate_live_album(fixture, "owner::deleted")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        scan_started = connection.execute("select extract(epoch from clock_timestamp()) as now").fetchone()["now"]
    time.sleep(0.05)
    retagged = {**edited, "title": "Watcher Title"}
    _live_reconcile(fixture, {edited["path"]: retagged}, Path(edited["path"]).parent)
    Path(deleted["path"]).unlink()
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler
    TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: {"path": str(path)}, wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(
        root_id="repair-main", paths=(), deleted_paths=(Path(deleted["path"]),), deleted_subtrees=(), moves=(),
    ))

    published, removed = fixture.adapter.load_inventory_published_since(float(scan_started))

    assert set(published) == {edited["path"]}
    assert published[edited["path"]]["title"] == "Watcher Title"
    assert removed == {deleted["path"]}


def test_live_library_loose_tracks_come_without_the_gallery(
    watcher_repair_inventory,
    monkeypatch,
):
    # Owner PERF-1: library-wide Loose Tracks took minutes because it shipped the whole gallery.
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    album_track = fixture.entry("Owner/Album/01.flac", album="Album")
    family_loose = {
        **fixture.entry("Owner/Loose/01.flac", album=""),
        "title": "Family Loose",
    }
    other_loose = {
        **fixture.entry("Other/Loose/01.flac", album="", artist="Other"),
        "album_artist": "Other",
        "title": "Other Loose",
    }
    fixture.seed(album_track, family_loose, other_loose)

    repository = _prepare_store(fixture)  # case 64: the store's own owner builds it once
    payload = repository.build_library_loose_tracks_payload()

    assert "artist_groups" not in payload
    assert {track.get("path") for track in payload["library_non_album_tracks"]} == {
        family_loose["path"],
        other_loose["path"],
    }
    assert payload["non_album_tracks_deferred"] is False

    cached_repository = PostgresLibraryBrowseRepository(
        fixture.config, connect=isolatedPostgres._connect,
    )
    monkeypatch.setattr(
        cached_repository,
        "_load_non_album_entries",
        lambda **_kwargs: pytest.fail("the stored rows must avoid a global rebuild"),
    )
    assert cached_repository.build_library_loose_tracks_payload(
        query_params={"artist": "Owner", "availability": "1"}
    ) == {"non_album_track_count": 1}
    family_payload = cached_repository.build_library_loose_tracks_payload(
        query_params={"artist": "Owner"}
    )
    assert [track["path"] for track in family_payload["non_album_tracks"]] == [
        family_loose["path"]
    ]

    added_loose = {
        **fixture.entry("Owner/Loose/02.flac", album=""),
        "title": "Added Loose",
    }
    fixture.seed(album_track, family_loose, other_loose, added_loose)
    # Case 64: the added track is marked and the next read drains it inline; nothing is rebuilt.
    refreshed = PostgresLibraryBrowseRepository(
        fixture.config, connect=isolatedPostgres._connect,
    ).build_library_loose_tracks_payload(
        query_params={"artist": "Owner", "availability": "1"}
    )
    assert refreshed == {"non_album_track_count": 2}


def test_live_superseded_scan_never_republishes_an_album_removed_after_its_walk(watcher_repair_inventory):
    # An untouched New Arrivals album whose files were deleted is removed outright (no missing row is
    # left; d1c6423d9, owner rule: elsewhere it waits as "Album not found"), so a full scan that read it
    # before the deletion must still drop it.
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    fixture = watcher_repair_inventory
    new_arrivals = {"id": "repair-new", "path": str(Path(fixture.roots[0]["path"]).parent / "New Arrivals"),
                    "category": "new_arrivals_roots"}
    fixture.roots.append(new_arrivals)
    PostgresLibraryRootSettingsStore(fixture.config).save_settings({
        "main_library_roots": [fixture.roots[0]], "hoarding_library_roots": [fixture.roots[1]],
        "new_arrivals_roots": [new_arrivals],
    })
    kept = fixture.entry("Owner/Kept/01.flac", album="Kept")
    removed_album = {**fixture.entry("Owner/Removed/01.flac", root=2, album="Removed"),
                     "library_root_category": "new_arrivals"}
    fixture.seed(kept, removed_album)
    new_file = fixture.entry("Owner/New/01.flac", album="New")
    Path(removed_album["path"]).unlink()
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler
    TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: {"path": str(path)}, wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(
        root_id="repair-new", paths=(), deleted_paths=(Path(removed_album["path"]),), deleted_subtrees=(), moves=(),
    ))
    assert "owner::removed" not in _live_album_rows(fixture)[0], "the untouched album was removed"

    scanned = [kept["path"], removed_album["path"], new_file["path"]]
    assert fixture.adapter.load_removed_unpublished_paths(scanned) == {removed_album["path"]}


def test_live_published_file_counts_are_per_configured_root_and_skip_stale(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    main_a = fixture.entry("Owner/Counted/01.flac", album="Counted")
    main_b = fixture.entry("Owner/Counted/02.flac", album="Counted")
    hoard = fixture.entry("Owner/Hoarded/01.flac", root=1, album="Hoarded")
    fixture.seed(main_a, main_b, hoard)
    assert fixture.adapter.count_published_files_by_root() == {"repair-main": 2, "repair-hoard": 1}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            "update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true') where private_path = %s",
            (main_b["path"],),
        )
    assert fixture.adapter.count_published_files_by_root() == {"repair-main": 1, "repair-hoard": 1}


def _row_versions(fixture, album_key):
    """The xmin of an album's own row and of its tracks' and files' rows: unchanged unless a write touched them."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return sorted(tuple(row.values()) for row in connection.execute(
            """select albums.xmin::text as album, tracks.xmin::text as track, files.xmin::text as file
               from library.local_albums albums
               join library.local_tracks tracks on tracks.album_id = albums.id
               join library.local_track_files files on files.track_id = tracks.id
               where albums.album_key = %s""", (album_key,)).fetchall())


def _live_quick_scan(fixture, previous, scanned, changed):
    """The status button's quick scan, driven through the real scan state machine and Postgres publication: the
    walk reports `scanned` (each folder once, flagging `changed` as the scanner's stat check would)."""
    from music_app.services import scan_state, state as state_service

    config = {**fixture.config, "CACHE_MAX_AGE_SECONDS": 0}
    library_state = {
        "file_cache": dict(previous), "albums": [], "last_scan": 2.0, "scan_mode": "background",
        "scan_in_progress": True,
        "relation_views": fixture.adapter.load_snapshot_strict("watcher-repair")[2],
    }
    folders = {}
    for path, entry in scanned.items():
        folders.setdefault((entry["library_root_id"], str(Path(path).parent)), {})[path] = entry

    def walk(*, publication_state, on_entries_ready, **_options):
        publication_state["observed_library_root_ids"] = {root["id"] for root in fixture.roots}
        for (root_id, folder), entries in folders.items():
            on_entries_ready(root_id, {folder: entries}, False, frozenset(set(entries) & set(changed)))
        return dict(scanned), 3.0

    def no_full_publication(**_options):
        raise AssertionError("a quick scan never runs the whole-library publication")

    scan_state.refresh_library_state(
        library_state, config=config, logger=logging.getLogger("quick-scan"), force=True, cache_lock=Lock(),
        scan_music_incremental=walk, refresh_relation_views=no_full_publication,
        finish_quick_scan=lambda **options: state_service.finish_quick_scan_for_state(library_state, config, **options),
        start_manual_cover_refresh=lambda **_options: {}, start_background_cover_refresh=lambda **_: None,
    )
    assert library_state["scan_outcome"] == "completed", library_state.get("last_error")
    _finish_live_reconciliation(config)
    return library_state


def test_live_quick_scan_publishes_only_the_albums_whose_files_changed(watcher_repair_inventory, monkeypatch):
    # Owner, 2026-12-01 ("Fix before release"): a quick scan of sandbox2's library spent 14 of its 23 minutes
    # republishing every album, fingerprinting every relation and comparing every file with the walk.
    from music_app.services import gallery_projection_postgres
    from music_app.services.relation_projection_postgres import (
        build_relation_views_from_postgres_rows,
        load_relation_source_rows_sql,
    )

    fixture = watcher_repair_inventory
    unchanged = [fixture.entry(f"Owner/Kept/{index:02d}.flac", album="Kept") for index in (1, 2)]
    retitled = fixture.entry("Owner/Retitled/01.flac", album="Retitled")
    removed = fixture.entry("Owner/Removed/01.flac", album="Removed")
    hoarded = fixture.entry("Owner/Hoarded/01.flac", root=1, album="Hoarded")
    previous = {entry["path"]: entry for entry in (*unchanged, retitled, removed, hoarded)}
    fixture.seed(*previous.values())
    _rate_live_album(fixture, "owner::removed")  # a rated album waits as Missing instead of being removed
    kept_before, hoarded_before = _row_versions(fixture, "owner::kept"), _row_versions(fixture, "owner::hoarded")

    Path(removed["path"]).unlink()
    added = {**fixture.entry("Newcomer/Arrival/01.flac", artist="Newcomer", album="Arrival"),
             "album_artist": "Newcomer"}
    changed = {**retitled, "title": "Retitled Track", "mtime": retitled["mtime"] + 5}
    scanned = {entry["path"]: entry for entry in (*unchanged, hoarded, changed, added)}
    # The scan's own end publishes whatever its albums journaled, before it makes the gallery scopes current and
    # reports done; no background drain does it for the scan.
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", lambda *_args, **_kwargs: None)
    scan_state = _live_quick_scan(fixture, previous, scanned, changed={changed["path"], added["path"]})

    assert _row_versions(fixture, "owner::kept") == kept_before, "an unchanged album's rows are not rewritten"
    assert _row_versions(fixture, "owner::hoarded") == hoarded_before
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        titles = {row["private_path"]: (row["title"], row["scan_cache_stale"]) for row in connection.execute(
            """select files.private_path, tracks.title, files.scan_cache_stale from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id""").fetchall()}
        source_rows = connection.execute(load_relation_source_rows_sql()).fetchall()
        journaled = connection.execute("select count(*) as count from library.local_relation_dirty_albums").fetchone()
    assert titles[changed["path"]] == ("Retitled Track", False), "the changed file's album is republished"
    assert titles[added["path"]] == ("01", False), "the added album is published"
    assert titles[removed["path"]][1] is True, "the file the walk no longer found is marked missing"
    assert journaled["count"] == 0, "the keyed drain published every journaled album"
    from music_app.services.library_roots import library_root_cache_identity

    published = fixture.adapter.load_snapshot_strict(library_root_cache_identity(fixture.config))[2]
    rebuilt = build_relation_views_from_postgres_rows(fixture.config, source_rows)
    assert set(published["artists"]) == set(rebuilt["artists"]) >= {"Owner", "Newcomer"}
    assert published == rebuilt, "the per-album relations equal a whole-library rebuild"
    assert scan_state["relations_total"] == scan_state["relations_processed"] == len(rebuilt["artists"]), (
        "the relations step reports the published artists after a quick scan")


def test_live_quick_scan_with_no_change_writes_no_album_and_marks_nothing(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    previous = {entry["path"]: entry for entry in (
        fixture.entry("Owner/Kept/01.flac", album="Kept"), fixture.entry("Owner/Other/01.flac", album="Other"))}
    fixture.seed(*previous.values())
    before = {key: _row_versions(fixture, key) for key in ("owner::kept", "owner::other")}

    _live_quick_scan(fixture, previous, previous, changed=set())

    assert {key: _row_versions(fixture, key) for key in before} == before
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        stale = connection.execute("select count(*) as count from library.local_track_files where scan_cache_stale")
        assert stale.fetchone()["count"] == 0
        scan_cache = connection.execute(
            "select metadata -> 'scan_cache' as scan_cache from library.libraries where library_kind = 'local'"
        ).fetchone()["scan_cache"]
    assert scan_cache["last_scan"] == 3.0, "the scan's time is recorded"
    assert scan_cache.get("relation_projection"), "the stored relation metadata is kept"


def test_live_journal_replay_of_fifteen_thousand_albums_runs_in_short_keyed_batches(
        watcher_repair_inventory, record_property):
    # Measured 2026-12-01: one replay of a 14,671-album journal ran over 2 h as a single transaction, holding the
    # inventory lock every save waits for; its gallery membership read compared every candidate album with every
    # eligible track. Each batch is now its own transaction of at most REPLAY_BATCH_ALBUMS albums by key.
    import time

    from music_app.services import scoped_relation_projection as scoped
    from music_app.services.relation_projection_postgres import (
        _connect as relations_connect,
        build_relation_views_from_postgres_rows,
        inventory_publication_advisory_lock_sql,
        load_relation_source_rows_sql,
    )

    albums, artists = 15_000, 1_500
    fixture = watcher_repair_inventory

    def album_entry(index):
        artist = f"Artist {index % artists:04d}"
        return {**fixture.entry(f"{artist}/Album {index:05d}/01.flac", artist=artist, album=f"Album {index:05d}"),
                "album_artist": artist}

    # The first album goes through a scan's save and startup publishes it. The others are its rows, cloned in one
    # statement per table: publishing 15,000 albums through the save took 379 s of this test's 30-minute shard
    # (PR Gates 46973386404), and the replay below is what this test measures. Their inserts journal them too.
    fixture.seed(album_entry(0))
    for index in range(1, albums):
        album_entry(index)  # each album's file exists, as a scan's would
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        _clone_first_album_rows(connection, albums)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # One statement over every file, as a migration or a large missing-file mark: every album is journaled.
        connection.execute("update library.local_track_files set metadata = metadata || '{\"touched\": true}'::jsonb")
        assert connection.execute("select count(*) as n from library.local_relation_dirty_albums").fetchone()["n"] >= albums

    batches, lock_waits, lock_wait_ends, replaying = [], [], [], Event()
    replaying.set()

    def a_save_takes_the_inventory_lock():  # saves keep arriving while the replay runs
        while replaying.is_set():
            started = time.monotonic()
            with isolatedPostgres._connect(fixture.setup_url) as connection:
                connection.execute(inventory_publication_advisory_lock_sql())
            lock_wait_ends.append(time.monotonic())
            lock_waits.append(lock_wait_ends[-1] - started)
            time.sleep(0.2)

    # (table, "autovacuum" or "autoanalyze", when it ended), for the report of every run; the view keeps only
    # each table's latest, so it is read while the replay runs.
    maintenance_seen, noting_failed = set(), []

    def the_servers_maintenance_is_noted():  # on a connection of its own, every two seconds and once at the end
        try:
            with isolatedPostgres._connect(fixture.setup_url) as connection:
                connection.autocommit = True
                last = False
                while not last:
                    last = not replaying.is_set()
                    for row in connection.execute(
                            """select relname, extract(epoch from last_autovacuum) as autovacuum,
                                      extract(epoch from last_autoanalyze) as autoanalyze
                               from pg_stat_user_tables where schemaname = 'library'""").fetchall():
                        maintenance_seen.update((row["relname"], kind, float(row[kind]))
                                                for kind in ("autovacuum", "autoanalyze") if row[kind] is not None)
                    if not last:
                        time.sleep(2)
        except Exception as error:  # raised by the test below: a thread's own error would only be a warning
            noting_failed.append(error)

    # Per batch: the rows its transaction read by table, and the blocks of the library's tables and indexes read
    # while it ran (the server's count, so a vacuum's are in it) by relation.
    batch_reads = []

    def blocks_read(connection):
        connection.execute("select pg_stat_force_next_flush()")
        connection.commit.__wrapped__()  # the statistics of this connection reach the view as it goes idle
        read = {row["relation"]: int(row["blocks"]) for row in connection.execute(
            """select relname as relation, heap_blks_read + heap_blks_hit as blocks
               from pg_statio_user_tables where schemaname = 'library'
               union all
               select indexrelname, idx_blks_read + idx_blks_hit
               from pg_statio_user_indexes where schemaname = 'library'""").fetchall()}
        connection.commit.__wrapped__()
        return read

    def the_replay_counts_its_reads(database_url):
        connection = relations_connect(database_url)
        commit, before = connection.commit, {}

        def counted_commit():
            rows = {row["relname"]: int(row["rows"]) for row in connection.execute(
                """select relname, coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as rows
                   from pg_stat_xact_user_tables where schemaname = 'library'
                     and coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) > 0""").fetchall()}
            commit()
            after = blocks_read(connection)
            batch_reads.append((rows, {relation: blocks - before.get(relation, 0) for relation, blocks in after.items()
                                       if blocks > before.get(relation, 0)}))
            before.clear()
            before.update(after)

        counted_commit.__wrapped__ = commit
        connection.commit = counted_commit
        before.update(blocks_read(connection))
        return connection

    saves = Thread(target=a_save_takes_the_inventory_lock, daemon=True)
    noted = Thread(target=the_servers_maintenance_is_noted, daemon=True)
    saves.start()
    noted.start()
    started = time.monotonic()
    wall_offset = time.time() - started  # maps monotonic times to Postgres timestamps for the stall diagnostic
    try:
        result = scoped.ensure_pending_relation_projection_ready(
            fixture.config, keyed_only=True, connect=the_replay_counts_its_reads,
            progress=lambda update: batches.append((time.monotonic(), update)))
    finally:
        replaying.clear()
        saves.join(30)
        noted.join(30)
    elapsed = time.monotonic() - started
    assert not noted.is_alive(), "the read of the server's maintenance times did not end"
    if noting_failed:
        raise noting_failed[0]
    # One update as each batch commits; the last batch's says the replay completed.
    durations = [later - earlier for (earlier, _), (later, _) in zip([(started, None), *batches], batches)]
    # Every run reports how close it sat to the limit, a passing one too.
    ends = [wall_offset + at for at, _ in batches]
    record_property("replay_seconds", f"{elapsed:.1f}")
    record_property("replay_batch_seconds", str([round(each, 2) for each in durations]))
    if durations:
        longest = max(range(len(durations)), key=durations.__getitem__)
        record_property("replay_longest_batch", f"batch {longest + 1} of {len(durations)}: {durations[longest]:.2f} s")
    record_property("replay_batch_maintenance", str({
        number: tables for number, (began, ended) in enumerate(zip([wall_offset + started, *ends], ends), start=1)
        if (tables := sorted(f"{kind} {table}" for table, kind, at in maintenance_seen if began <= at <= ended))}))
    batch_reads = batch_reads[:len(batches)]  # the connection's closing commit is no batch
    batch_blocks = [sum(blocks.values()) for _, blocks in batch_reads]
    record_property("replay_batch_rows_read", str([sum(rows.values()) for rows, _ in batch_reads]))
    record_property("replay_batch_blocks_read", str(batch_blocks))
    most = max(range(len(batch_blocks)), key=batch_blocks.__getitem__)
    for name, number in (("first", 0), ("most_blocks", most), ("last_but_one", max(len(batch_reads) - 2, 0))):
        for what, read in zip(("rows_by_table", "blocks_by_relation"), batch_reads[number]):
            record_property(f"replay_{what}_{name}_batch", f"batch {number + 1}: " + str(
                sorted(read.items(), key=lambda item: -item[1])[:8]))
    # A publication looks names and connection keys up in the GIN indexes of the tables it rewrites, a lookup
    # per value. With a pending list each lookup reads everything written since the last vacuum (migration 0491).
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        value_indexes = {row["relname"] for row in connection.execute(
            """select index.relname from pg_index
               join pg_class index on index.oid = pg_index.indexrelid and 'fastupdate=off' = any(index.reloptions)
               join pg_am on pg_am.oid = index.relam and pg_am.amname = 'gin'
               where pg_index.indrelid = any(array[
                 'library.local_relation_album_facts', 'library.local_relation_projection_entries',
                 'library.local_relation_compatibility_entries']::regclass[])""").fetchall()}
    value_index_blocks = [sum(read for relation, read in blocks.items() if relation in value_indexes)
                          for _, blocks in batch_reads]
    record_property("replay_batch_value_index_blocks_read", str(value_index_blocks))

    assert result["replayed"]["albums"] >= albums
    assert len(value_indexes) == 8
    # These are the eight indexes migration 0491 alters. With pending lists a batch read up to 9.1 times the
    # first batch's blocks of the tables' GIN indexes before a vacuum emptied them (3,000 albums, twelve
    # batches); without, 2.0 times of these eight (23,306 to 46,022), as the indexes fill from empty. The
    # multiple is provisional: it becomes 1.5 times the largest ratio this test records on the hosted runner at
    # 15,000 albums, and never more than 3.
    assert max(value_index_blocks) <= 3 * value_index_blocks[0], value_index_blocks
    # A batch is 250 albums of 250 artists, by key. The albums go round the artists, so by batch n each artist
    # has ceil(250 n / artists) albums and that many gallery entries a header; its relation entries do not grow
    # with its albums, but from its second album on a batch reads, deletes and rewrites them. The multiples of
    # the first batch are provisional: they are set from the hosted record of this test at 15,000 albums.
    #
    # The gallery entries have one accepted read beyond the keyed ones. library.patch_gallery_membership reads
    # its affected artists' entries on a cached generic plan; chosen while the table was nearly empty, that
    # plan walks every entry of the scope once and filters by artist, until autoanalyze reaches the table and
    # the plan is made again by key. So a batch may read each header's whole scope once: 2.2 ms for a scope of
    # 3,000 entries. Do not rewrite that read as a lookup per artist (a lateral in any form): on the same
    # stale statistics each lookup walks the whole scope, 250 times the buffers (465,000 against 1,860).
    table_rows = {table: [rows.get(table, 0) for rows, _ in batch_reads] for table in (
        "gallery_membership_entries", "local_relation_projection_entries", "local_relation_compatibility_entries")}
    for table, read in table_rows.items():
        record_property(f"replay_batch_rows_read_{table}", str(read))
    albums_an_artist = [-(-number * scoped.REPLAY_BATCH_ALBUMS // artists) for number in range(1, len(batch_reads) + 1)]
    gallery, *relation_entries = table_rows.values()
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        headers = connection.execute(
            "select count(*) as headers from library.gallery_membership_headers").fetchone()["headers"]
    replayed = [update["step"] for _, update in batches]  # albums published by the end of each batch: a scope's entries
    record_property("replay_gallery_headers", str(headers))
    assert all(rows <= headers * scope_entries + 3 * gallery[0] * most
               for rows, scope_entries, most in zip(gallery, replayed, albums_an_artist)), (headers, gallery)
    for read in relation_entries:
        assert max(read) <= 7 * read[0], read  # 5.0 and 5.9 times by key, 8.9 and 10.9 times with every entry read
    assert len(batches) == result["replayed"]["batches"] >= albums // scoped.REPLAY_BATCH_ALBUMS
    steps = [update["step"] for _, update in batches]
    assert steps == sorted(steps) and batches[-1][1] == {
        "state": "completed", "step": result["replayed"]["albums"], "steps": result["replayed"]["albums"]}
    assert {update["state"] for _, update in batches[:-1]} == {"running"}
    assert all(later - earlier <= scoped.REPLAY_BATCH_ALBUMS for earlier, later in zip([0, *steps], steps))

    def slowest_batch_diagnostic():
        # Read only after the replay, so nothing here runs inside a measured batch.
        slowest = max(range(len(durations)), key=durations.__getitem__)
        began, ended = batches[slowest - 1][0] if slowest else started, batches[slowest][0]
        window_start, window_end = wall_offset + began, wall_offset + ended
        waits = [round(wait, 2) for wait, end in zip(lock_waits, lock_wait_ends) if began <= end <= ended]
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            checkpoint = connection.execute(
                "select extract(epoch from checkpoint_time) as at from pg_control_checkpoint()").fetchone()["at"]
            maintenance = connection.execute(
                """select relname, extract(epoch from last_autovacuum) as vacuumed,
                          extract(epoch from last_autoanalyze) as analyzed
                   from pg_stat_user_tables where schemaname = 'library'""").fetchall()
        inside = lambda at: at is not None and window_start <= float(at) <= window_end
        return (
            f"the longest batch took {durations[slowest]:.1f} s: batch {slowest + 1} of {len(durations)}, "
            f"batches around it {[round(each, 2) for each in durations[max(slowest - 3, 0):slowest + 4]]} s; "
            f"saves' lock waits ending in it {waits} s; "
            f"latest checkpoint {'inside' if inside(checkpoint) else 'outside'} it; autovacuum or autoanalyze inside it: "
            f"{sorted(row['relname'] for row in maintenance if inside(row['vacuumed']) or inside(row['analyzed']))}"
        )

    assert max(durations) < 15, slowest_batch_diagnostic()
    assert max(lock_waits) < max(durations) + 1, "a save waits at most one batch, never the whole replay"
    assert elapsed < 600, f"the replay finished in {elapsed:.0f} s"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select count(*) as n from library.local_relation_dirty_albums").fetchone()["n"] == 0
        source_rows = connection.execute(load_relation_source_rows_sql()).fetchall()
    published = fixture.adapter.load_snapshot_strict("watcher-repair")[2]
    assert published == build_relation_views_from_postgres_rows(fixture.config, source_rows)

    # The named-album gallery read over every album: index-driven, so it scales with the albums asked for. Joined,
    # its plan paired each album with a full read of the files (2.3 billion comparisons at 14,671 albums).
    from music_app.services import library_browse_postgres as browse

    keyed_sql = browse._root_gallery_membership_sql(candidate_albums_only=True)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("analyze")
        album_ids = [row["id"] for row in connection.execute("select id from library.local_albums").fetchall()]
        params = {**browse._root_sidebar_params({}), "gallery_album_ids": album_ids}
        plan = connection.execute("explain (format json) " + keyed_sql, params).fetchone()["QUERY PLAN"][0]["Plan"]
        started = time.monotonic()
        keyed = connection.execute(keyed_sql, params).fetchall()
        keyed_seconds = time.monotonic() - started
        library_wide = connection.execute(browse._root_gallery_membership_sql(), browse._root_sidebar_params({})).fetchall()

    def file_reads(node):
        found = [node["Node Type"]] if node.get("Relation Name") == "local_track_files" else []
        return found + [read for child in node.get("Plans", ()) for read in file_reads(child)]

    assert set(file_reads(plan)) == {"Index Scan"}, "every file read goes through the track_id index"
    assert keyed_seconds < 30, f"the named-album read of {len(album_ids)} albums took {keyed_seconds:.1f} s"
    assert {row["album_id"] for row in keyed} == {row["album_id"] for row in library_wide} != set()


def test_live_one_album_identity_collision_does_not_roll_back_its_root(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    retagged = {**fixture.entry("Owner/Untagged/01.flac", album="Demo Album"), "year": 2020}
    fixture.seed(retagged)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        owner = connection.execute(
            "select id, library_id from library.local_artists where artist_key = 'owner'"
        ).fetchone()
        # A row keyed from another owner spelling already holds Owner / Demo Album / 2021.
        holder = connection.execute(
            """
            insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)
            values (%s, %s, 'owner (legacy)::demo album', 'Demo Album', 2021, '{"source": "legacy"}'::jsonb)
            returning id
            """,
            (owner["library_id"], owner["id"]),
        ).fetchone()
    retagged = {**retagged, "year": 2021}
    clean = {**fixture.entry("Owner/Clean Album/01.flac", album="Clean Album"), "year": 2021}

    result = _live_reconcile(
        fixture, {retagged["path"]: retagged, clean["path"]: clean},
        Path(retagged["path"]).parent, Path(clean["path"]).parent,
    )

    assert result.revision > 0, "the rest of the root still publishes"
    albums, members = _live_album_rows(fixture)
    assert members[clean["path"]] == "owner::clean album"
    # The retag joins the album holding its identity, the one a full scan matches (29cb0e7b7).
    assert members[retagged["path"]] == "owner (legacy)::demo album"
    assert albums["owner (legacy)::demo album"]["release_year"] == 2021
    assert "owner::demo album" not in albums, "the emptied album does not linger beside its holder"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute(
            "select id from library.local_albums where album_key = 'owner (legacy)::demo album'"
        ).fetchone()["id"] == holder["id"], "the holder keeps its identity"


def test_live_custom_collection_catalog_matches_loose_tracks_without_building_them(watcher_repair_inventory):
    # Owner FIX-COL-03 / COL-01: the Custom Collections tree must not wait for, or depend on,
    # the library-wide Loose Tracks payload or the Artist tree selection.
    from psycopg.types.json import Jsonb
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    named = [{**fixture.entry(f"Loose/Car/{n}.flac", album=""), "exception_type": "Custom Collection"} for n in range(3)]
    tagged = {**fixture.entry("Loose/Tagged/01.flac", album="", root=1), "exception_type": "Custom Collection",
              "custom_collection_name": "Tagged Hoard"}
    reclassified = {**fixture.entry("Loose/Car/interview.flac", album=""), "exception_type": "Custom Collection"}
    removed = {**fixture.entry("Loose/Car/removed.flac", album=""), "exception_type": "Custom Collection"}
    fixture.seed(*named, tagged, reclassified, removed, fixture.entry("Owner/Album/01.flac", album="Album"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for item in (*named, removed):
            connection.execute(
                """insert into library.exception_overrides(library_id, track_key, override_payload)
                   select library_id, %s, %s from library.local_tracks where track_key = %s""",
                (item["path"], Jsonb({"exception_type": "Custom Collection", "custom_collection_name": "Женя машина"}),
                 item["path"]))
        # An override that carries a type wins over the file's stored Custom Collection type.
        connection.execute(
            """insert into library.exception_overrides(library_id, track_key, override_payload)
               select library_id, %s, %s from library.local_tracks where track_key = %s""",
            (reclassified["path"], Jsonb({"exception_type": "Interview"}), reclassified["path"]))
    Path(removed["path"]).unlink()
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id=fixture.roots[0]["id"], active_file_entries={}, deleted_paths=(removed["path"],))

    repository = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    everything = {"category": ["main_library", "new_arrivals", "hoard"]}
    catalog = repository.build_custom_collection_catalog_payload(query_params=everything)
    # No Loose Tracks store yet: the All Loose Tracks total is unknown, never a wrong number.
    assert catalog["loose_tracks_count"] is None
    # A read never builds the store; its start-up owner does (main's case 64 Loose Tracks store).
    _prepare_store(fixture)
    page = repository.build_library_loose_tracks_payload(query_params=everything)["library_non_album_tracks"]
    assert page, "the store lists the seeded loose tracks"
    # Owner 2026-11-16: the All Loose Tracks row and header show the same total as the page.
    catalog = repository.build_custom_collection_catalog_payload(query_params=everything)
    assert catalog["loose_tracks_count"] == len(page)
    from_page = {}
    for track in page:
        if track.get("exception_type") == "Custom Collection" and track.get("custom_collection_name"):
            from_page[track["custom_collection_name"]] = from_page.get(track["custom_collection_name"], 0) + 1

    assert sorted((row["name"], row["count"]) for row in catalog["custom_collections"]) == sorted(from_page.items())
    assert sorted((row["name"], row["count"]) for row in catalog["custom_collections"]) == [
        ("Tagged Hoard", 1), ("Женя машина", 3)]
    assert repository.build_custom_collection_catalog_payload(
        query_params={**everything, "artist": "Owner"}) == catalog
    main_only = repository.build_custom_collection_catalog_payload(query_params={"category": ["main_library"]})
    assert [(row["name"], row["count"]) for row in main_only["custom_collections"]] == [("Женя машина", 3)]
    assert main_only["loose_tracks_count"] == len(repository.build_library_loose_tracks_payload(
        query_params={"category": ["main_library"]})["library_non_album_tracks"])

    # Owner 2026-11-17: a search narrows the tree to collections with a matching track, counted exactly as the
    # searched collection table filters them; the All Loose Tracks row counts every matching loose track.
    for query, expected in (("tagged", [("Tagged Hoard", 1)]), ("женя", [("Женя машина", 3)]), ("nomatchxyz", [])):
        searched = repository.build_custom_collection_catalog_payload(query_params={**everything, "q": query})
        assert [(row["name"], row["count"]) for row in searched["custom_collections"]] == expected
        assert searched["loose_tracks_count"] == len(repository.build_library_loose_tracks_payload(
            query_params={**everything, "q": query})["library_non_album_tracks"])


def test_live_nul_in_one_files_tags_does_not_block_its_root(watcher_repair_inventory):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    fixture = watcher_repair_inventory
    clean = fixture.entry("Owner/Root Catch-up/01.flac")
    broken = fixture.entry("Owner/Root Catch-up/02.flac")
    fixture.seed()
    tags = {
        clean["path"]: dict(clean),
        broken["path"]: {**broken, "title": "Bad\x00Title", "album": "Repair Album\x00", "genre": "Rock\x00"},
    }
    result = TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: dict(tags[str(path)]), wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(
        root_id="repair-main", paths=(Path(clean["path"]).parent,), deleted_paths=(), deleted_subtrees=(), moves=(),
    ))

    assert result.revision > 0
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        rows = connection.execute(
            "select private_path, scan_file_album, metadata #>> '{scan_cache,file_entry,title}' as title "
            "from library.local_track_files where scan_cache_stale is false order by private_path"
        ).fetchall()
    assert [row["private_path"] for row in rows] == [clean["path"], broken["path"]]
    assert all("\x00" not in str(row["title"]) + str(row["scan_file_album"]) for row in rows)
    assert rows[1]["title"] == "Bad; Title" and rows[1]["scan_file_album"] == "Repair Album"


def test_live_metadata_repair_lease_admits_one_instance_at_a_time(watcher_repair_inventory):
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    fixture = watcher_repair_inventory
    first = fixture.adapter.try_acquire_metadata_repair_lease()
    second_instance = PostgresScanCacheAdapter(fixture.config, connect=isolatedPostgres._connect)
    try:
        assert first is not None
        assert second_instance.try_acquire_metadata_repair_lease() is None
    finally:
        first.release()
    again = second_instance.try_acquire_metadata_repair_lease()
    assert again is not None
    again.release()


def test_live_outdated_file_metadata_is_detected_for_a_startup_repair_scan(watcher_repair_inventory):
    from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION

    fixture = watcher_repair_inventory
    current = {"metadata_schema_version": FILE_METADATA_SCHEMA_VERSION, "release_date": None}
    tracks = [
        {**fixture.entry(f"Art Zoyd/Génération sans futur/0{index}.flac", artist="Art Zoyd", album="Génération sans futur"), **current}
        for index in (1, 2)
    ]
    fixture.seed(*tracks)
    assert fixture.adapter.has_outdated_file_metadata() is False

    # An entry read before the subtitle/edition fix still carries a per-track edition.
    stale_reader = {**tracks[1], "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION - 1, "edition": "Speedy Gonzalez"}
    fixture.seed(tracks[0], stale_reader)
    assert fixture.adapter.has_outdated_file_metadata() is True


@pytest.mark.parametrize("stale_track_editions", [False, True])
def test_live_problematic_files_lists_cross_root_copies_as_duplicate_files(watcher_repair_inventory, stale_track_editions):
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
        invalidate_postgres_utility_projection_cache,
    )

    fixture = watcher_repair_inventory
    # The owner's two real copies: a Bandcamp copy in the main library and a
    # Soulseek copy whose older reader stored each track subtitle as an edition.
    main_titles = ["La Ville", "Speedy Gonzales", "Divertissement", "Trois Miniatures", "Génération Sans Futur", "Les fourmis"]
    arrival_titles = ["La Ville", "Speedy Gonzalez", "Génération sans futur", "Divertissement", "Trois miniatures"]

    def copy(root, folder, album, titles, disc_number):
        return [
            {**fixture.entry(f"{folder}/0{index}.flac", root=root, artist="Art Zoyd", album=album),
             "title": title, "track_number": index, "disc_number": disc_number, "year": 1980,
             "edition": title if stale_track_editions and root == 1 else ""}
            for index, title in enumerate(titles, start=1)
        ]

    fixture.seed(*copy(0, "Prog 80s leftovers/1980 - Art Zoyd - Génération Sans Futur", "Génération Sans Futur", main_titles, None),
                 *copy(1, "Art Zoyd (1980) - Génération sans futur", "Génération sans futur", arrival_titles, 1))
    # Earlier cases share this database URL; start from a cold utility projection.
    invalidate_postgres_utility_projection_cache(database_url=fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"])
    payload = PostgresLibraryBrowseRepository(fixture.config).build_problematic_files_payload()
    duplicate_items = [
        item for item in payload["items"]
        if "duplicate" in " ".join(map(str, item.get("problem_reasons") or [])).casefold()
    ]
    assert duplicate_items, payload["items"]


def test_live_watcher_folder_deletion_marks_its_main_library_loose_tracks_missing(watcher_repair_inventory):
    import shutil

    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    fixture = watcher_repair_inventory
    loose = [
        fixture.entry(f"Формы времени/{index:02d} - Трек.flac", artist="Начало Века", album=album, exception=exception)
        for index, (album, exception) in enumerate((("Формы времени", "Random songs"), (None, "Custom Collection")), start=1)
    ]
    kept = fixture.entry("Начало Века/2009 - Тебя ждала (single)/01.flac", artist="Начало Века", album=None)
    fixture.seed(*loose, kept)
    folder = Path(loose[0]["path"]).parent
    shutil.rmtree(folder)

    result = TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: {"path": str(path)}, wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(
        root_id="repair-main", paths=(), deleted_paths=(), deleted_subtrees=(folder,), moves=(),
    ))

    assert result.revision > 0, "deleting album-less loose tracks is an inventory change"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        rows = connection.execute(
            "select private_path, scan_cache_stale from library.local_track_files order by private_path"
        ).fetchall()
    stale = {row["private_path"]: row["scan_cache_stale"] for row in rows}
    # Owner 2026-11-18 (d1c6423d9): only New Arrivals files are removed without confirmation.
    # These loose tracks are in a Main Library root, so the deleted folder's tracks stay as
    # missing until the owner confirms; the sibling outside the folder is untouched.
    # test_missing_album_auto_removal_postgres.py covers the New Arrivals removal itself.
    assert {entry["path"]: stale.get(entry["path"]) for entry in loose} == {entry["path"]: True for entry in loose}
    assert stale[kept["path"]] is False


@pytest.mark.parametrize("blocked_root", ["repair-main", "repair-hoard"])
def test_live_targeted_publication_rechecks_health_after_inventory_lock_wait(watcher_repair_inventory, blocked_root):
    from music_app.services.library_watch_health import LibraryWatchHealthProblem, PostgresLibraryWatchHealthStore
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    fixture = watcher_repair_inventory
    item = fixture.entry("Owner/Album/song.flac")
    fixture.seed(item)
    destination = fixture.entry("Owner/Moved/song.flac", root=1)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        revision_before = connection.execute("select metadata ->> 'inventory_mutation_revision' as revision from library.libraries where library_kind = 'local'").fetchone()["revision"]
    entered = Event()
    finished = Event()
    failures = []
    backend_pid = []

    def connect(url):
        connection = isolatedPostgres._connect(url)
        backend_pid.append(connection.info.backend_pid)
        entered.set()
        return connection

    def publish():
        try:
            PostgresScanCacheAdapter(fixture.config, connect=connect).persist_targeted_inventory_mutation(
                root_id="repair-main", active_file_entries={destination["path"]: destination}, deleted_paths=(item["path"],),
                moves=({"source_path": item["path"], "destination_path": destination["path"], "source_root_id": "repair-main", "destination_root_id": "repair-hoard"},),
            )
        except BaseException as exc:
            failures.append(exc)
        finally:
            finished.set()

    worker = Thread(target=publish, daemon=True)
    with isolatedPostgres._connect(fixture.setup_url) as blocker:
        blocker.execute("select pg_advisory_xact_lock(hashtext('album-haven:local-inventory-publication'))")
        worker.start()
        try:
            assert entered.wait(2)
            with isolatedPostgres._connect(fixture.setup_url) as inspect:
                import time
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    if inspect.execute("select exists(select 1 from pg_locks where pid = %s and locktype = 'advisory' and not granted) as waiting", (backend_pid[0],)).fetchone()["waiting"]:
                        break
                    time.sleep(0.01)
                else:
                    pytest.fail("targeted publisher never waited for the publication lock")
            PostgresLibraryWatchHealthStore(fixture.config, connect=isolatedPostgres._connect).upsert(
                LibraryWatchHealthProblem(blocked_root, "overflow", datetime.now(timezone.utc).isoformat())
            )
        finally:
            blocker.commit()
            worker.join(5)
    assert finished.is_set() and not worker.is_alive()
    assert len(failures) == 1 and type(failures[0]).__name__ == "LibraryRootUnhealthyError", failures
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        row = connection.execute("select scan_cache_stale from library.local_track_files where private_path = %s", (item["path"],)).fetchone()
        assert connection.execute("select count(*) as count from library.local_track_files").fetchone()["count"] == 1
        assert connection.execute("select metadata ->> 'inventory_mutation_revision' as revision from library.libraries where library_kind = 'local'").fetchone()["revision"] == revision_before
    assert row["scan_cache_stale"] is False


def _skip_or_fail_ci(message: str) -> None:
    ci_values = (os.environ.get("CI"), os.environ.get("GITHUB_ACTIONS"))
    if any(
        str(value or "").strip().casefold() in {"1", "true", "yes"}
        for value in ci_values
    ):
        pytest.fail(message, pytrace=False)
    pytest.skip(message)


def _dedicated_database_urls_or_skip(monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    setup_value = str(os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV) or "").strip()
    runtime_value = str(os.environ.get(isolatedPostgres.RUNTIME_DATABASE_ENV) or "").strip()
    if not setup_value and not runtime_value:
        _skip_or_fail_ci("Dedicated isolated Postgres URLs are not configured.")

    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    pgpass_value = str(os.environ.get("PGPASSFILE") or "").strip()
    if not pgpass_value:
        _skip_or_fail_ci("Dedicated isolated Postgres PGPASSFILE is not configured.")
    pgpass_path = Path(pgpass_value)
    if not pgpass_path.is_file():
        _skip_or_fail_ci(
            f"Dedicated isolated Postgres pgpass file is unavailable: {pgpass_path}"
        )
    monkeypatch.setenv("PGPASSFILE", str(pgpass_path))

    try:
        import psycopg
    except ImportError:
        _skip_or_fail_ci("psycopg is required for dedicated isolated Postgres tests.")
        raise AssertionError("unreachable")
    try:
        with isolatedPostgres._connect(setup_url) as connection:
            isolatedPostgres._assert_connected_role(connection, isolatedPostgres.SETUP_ROLE)
        with isolatedPostgres._connect(runtime_url) as connection:
            isolatedPostgres._assert_connected_role(connection, isolatedPostgres.RUNTIME_ROLE)
    except psycopg.OperationalError as exc:
        _skip_or_fail_ci(f"Dedicated isolated Postgres database is unavailable: {exc}")
    return setup_url, runtime_url


@pytest.mark.parametrize(
    ("status", "built_from_fingerprint", "expected"),
    [
        ("ready", "a" * 64, "Devin Townsend"),
        ("stale", "a" * 64, "Devin Townsend"),
        ("stale", "b" * 64, ""),
        ("stale", "", ""),
    ],
)
def test_live_artist_search_projection_requires_matching_stale_authority(
    monkeypatch, status, built_from_fingerprint, expected
):
    """Artist lookup may reuse stale data only when its authority still matches."""
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    fingerprint = "a" * 64
    from music_app.services.relation_projection_postgres import (
        RELATION_PROJECTION_BUILDER_VERSION,
    )

    builder_version = RELATION_PROJECTION_BUILDER_VERSION
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute(
            """
            select library.libraries.id
            from library.libraries
            join app.bootstrap_owners
              on app.bootstrap_owners.account_id = library.libraries.owner_account_id
            where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
              and library.libraries.name = 'Local Library'
            """
        ).fetchone()["id"]
        connection.execute(
            """
            insert into library.local_artist_search_projection
              (library_id, normalized_artist_key, canonical_artist_name,
               builder_version, source_fingerprint, relations_last_built)
            values (%s, 'devin', 'Devin Townsend', %s, %s, extract(epoch from now()))
            on conflict (library_id, normalized_artist_key) do update set
              canonical_artist_name = excluded.canonical_artist_name,
              builder_version = excluded.builder_version,
              source_fingerprint = excluded.source_fingerprint
            """,
            (library_id, builder_version, fingerprint),
        )
        connection.execute(
            """
            update library.libraries
            set metadata = jsonb_set(
              jsonb_set(coalesce(metadata, '{}'::jsonb), '{scan_cache}', coalesce(metadata -> 'scan_cache', '{}'::jsonb)),
              '{scan_cache,relation_projection}',
              jsonb_build_object(
                'status', %s::text,
                'builder_version', %s::text,
                'source_fingerprint', %s::text,
                'built_from_fingerprint', %s::text
              ), true)
            where id = %s
            """,
            (status, builder_version, fingerprint, built_from_fingerprint, library_id),
        )
        # Since 7a7dd593 authority also needs the normalized publication both semantics agree on.
        connection.execute(
            """insert into library.local_relation_projection_state
                 (library_id, builder_version, source_fingerprint, last_publication_xid)
               values (%s, %s, %s, pg_current_xact_id())""",
            (library_id, builder_version, fingerprint),
        )
        connection.execute(
            """insert into library.local_relation_compatibility_state
                 (library_id, legacy_semantics, current_semantics, source_fingerprint,
                  relations_last_built, last_publication_xid)
               values (%s, 'legacy-v11-broad-aliases', 'current-v11-explicit-collaboration', %s,
                       extract(epoch from now()), pg_current_xact_id())""",
            (library_id, fingerprint),
        )
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}
    )
    with isolatedPostgres._connect(runtime_url) as connection:
        assert repository._artist_search_projection_is_authoritative(connection=connection) is bool(expected)


_drop_application_schemas = isolatedPostgres.drop_application_schemas


def _lifecycle_counts(setup_url: str) -> tuple[int, int]:
    with isolatedPostgres._connect(setup_url) as connection:
        isolatedPostgres._assert_connected_role(connection, isolatedPostgres.SETUP_ROLE)
        row = connection.execute(
            """
            select
              (select count(*) from app.e2e_problematic_file_fixture_seeds
               where seed_key = 'problematic-files-small') as seed_count,
              (select count(*) from app.accounts
               where metadata ->> 'source' = 'isolated_e2e_launcher') as launcher_account_count
            """
        ).fetchone()
    return int(row["seed_count"]), int(row["launcher_account_count"])


def _account_foreign_key_integrity(connection) -> tuple[dict[str, int], int, set[int]]:
    from psycopg import sql

    references = connection.execute(
        """
        select constraint_table.oid::regclass::text as table_name,
               source_column.attname as column_name
        from pg_constraint constraint_record
        join pg_class constraint_table
          on constraint_table.oid = constraint_record.conrelid
        join lateral unnest(constraint_record.conkey, constraint_record.confkey)
          as key_columns(source_attnum, target_attnum) on true
        join pg_attribute source_column
          on source_column.attrelid = constraint_record.conrelid
         and source_column.attnum = key_columns.source_attnum
        join pg_attribute target_column
          on target_column.attrelid = constraint_record.confrelid
         and target_column.attnum = key_columns.target_attnum
        where constraint_record.contype = 'f'
          and constraint_record.confrelid = 'app.accounts'::regclass
          and target_column.attname = 'id'
        order by table_name, column_name
        """
    ).fetchall()
    counts: dict[str, int] = {}
    account_ids: set[int] = set()
    orphan_count = 0
    for reference in references:
        table_name = str(reference["table_name"])
        schema_name, relation_name = table_name.split(".", 1)
        column_name = str(reference["column_name"])
        row = connection.execute(
            sql.SQL(
                """
                select count(*) filter (where source.{column} is not null) as row_count,
                       count(*) filter (
                         where source.{column} is not null and target.id is null
                       ) as orphan_count,
                       array_agg(distinct source.{column}) filter (
                         where source.{column} is not null
                       ) as account_ids
                from {schema}.{table} source
                left join app.accounts target on target.id = source.{column}
                """
            ).format(
                column=sql.Identifier(column_name),
                schema=sql.Identifier(schema_name),
                table=sql.Identifier(relation_name),
            )
        ).fetchone()
        counts[f"{table_name}.{column_name}"] = int(row["row_count"])
        orphan_count += int(row["orphan_count"])
        account_ids.update(int(value) for value in (row["account_ids"] or ()))
    return counts, orphan_count, account_ids


def _explain_index_names(plan_document: object) -> set[str]:
    if not isinstance(plan_document, list) or not plan_document:
        return set()
    root = plan_document[0]
    if not isinstance(root, dict) or not isinstance(root.get("Plan"), dict):
        return set()
    names: set[str] = set()
    pending = [root["Plan"]]
    while pending:
        node = pending.pop()
        index_name = str(node.get("Index Name") or "").strip()
        if index_name:
            names.add(index_name)
        pending.extend(
            child for child in list(node.get("Plans") or []) if isinstance(child, dict)
        )
    return names


def _explain_nodes(plan_document: object) -> list[dict[str, object]]:
    if not isinstance(plan_document, list) or not plan_document:
        return []
    root = plan_document[0]
    if not isinstance(root, dict) or not isinstance(root.get("Plan"), dict):
        return []
    nodes: list[dict[str, object]] = []
    pending = [root["Plan"]]
    while pending:
        node = pending.pop()
        nodes.append(node)
        pending.extend(
            child for child in list(node.get("Plans") or []) if isinstance(child, dict)
        )
    return nodes


def _phase6_plan_evidence(plan_document: object) -> dict[str, object]:
    root = plan_document[0]
    root_plan = root["Plan"]
    nodes = _explain_nodes(plan_document)
    return {
        "actual_rows": int(root_plan["Actual Rows"]),
        "execution_ms": round(float(root["Execution Time"]), 3),
        "indexes": sorted(_explain_index_names(plan_document)),
        "external_sorts": sum(
            1
            for node in nodes
            if str(node.get("Sort Method") or "").casefold().startswith("external")
        ),
        "shared_read_blocks": int(root_plan.get("Shared Read Blocks") or 0),
        "shared_hit_blocks": int(root_plan.get("Shared Hit Blocks") or 0),
    }


def test_phase6_plan_evidence_uses_cumulative_root_buffer_counters_once():
    plan_document = [
        {
            "Execution Time": 3.25,
            "Plan": {
                "Actual Rows": 2,
                "Shared Hit Blocks": 10,
                "Shared Read Blocks": 2,
                "Plans": [
                    {
                        "Actual Rows": 2,
                        "Index Name": "child_index",
                        "Shared Hit Blocks": 8,
                        "Shared Read Blocks": 1,
                    }
                ],
            },
        }
    ]

    assert _phase6_plan_evidence(plan_document) == {
        "actual_rows": 2,
        "execution_ms": 3.25,
        "indexes": ["child_index"],
        "external_sorts": 0,
        "shared_read_blocks": 2,
        "shared_hit_blocks": 10,
    }


def test_live_auth_preauth_migration_reapply_privileges_and_concurrent_consume(
    monkeypatch,
):
    from music_app.services.auth_preauth_postgres import PostgresPreAuthCsrfService

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    migration_sql = (
        Path(__file__).resolve().parents[2]
        / "migrations"
        / "postgres"
        / "0047_add_auth_preauth_tokens.sql"
    ).read_text(encoding="utf-8")
    cleanup_complete = False
    try:
        _drop_application_schemas(setup_url)
        isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(migration_sql)
            connection.execute(migration_sql)
            privileges = connection.execute(
                """
                select
                  has_table_privilege('album_haven_app',
                    'app.auth_preflight_tokens', 'SELECT, INSERT, UPDATE, DELETE')
                    as app_table_access,
                  has_sequence_privilege('album_haven_app',
                    'app.auth_preflight_tokens_id_seq', 'USAGE, SELECT')
                    as app_sequence_access,
                  has_table_privilege('album_haven_readonly',
                    'app.auth_preflight_tokens', 'SELECT') as readonly_select,
                  has_sequence_privilege('album_haven_readonly',
                    'app.auth_preflight_tokens_id_seq', 'USAGE') as readonly_usage
                """
            ).fetchone()

        assert privileges == {
            "app_table_access": True,
            "app_sequence_access": True,
            "readonly_select": False,
            "readonly_usage": False,
        }

        service = PostgresPreAuthCsrfService(
            {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url},
            connect=isolatedPostgres._connect,
        )
        issued = service.issue_login_token()
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda _attempt: service.consume_login_token(issued.raw_token),
                    range(2),
                )
            )
        assert sorted(results) == [False, True]

        _drop_application_schemas(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            _drop_application_schemas(setup_url)


def test_live_auth_bootstrap_concurrent_reruns_preserve_owner_and_one_credential(
    monkeypatch,
):
    from music_app.services.auth_bootstrap_postgres import (
        PostgresAuthBootstrapService,
    )

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    passwords = (
        "first isolated owner credential value",
        "second isolated owner credential value",
    )
    encoded_hashes = tuple(PasswordHasher().hash(value) for value in passwords)
    try:
        isolatedPostgres.reset_application_tables(setup_url)
        isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            initial = connection.execute(
                """
                select app.bootstrap_owners.account_id,
                       library.libraries.id as library_id
                from app.bootstrap_owners
                join library.libraries
                  on library.libraries.owner_account_id =
                     app.bootstrap_owners.account_id
                where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                  and library.libraries.library_kind = 'local'
                """
            ).fetchone()
            initial_fk_counts, initial_orphans, initial_fk_account_ids = (
                _account_foreign_key_integrity(connection)
            )
        assert initial is not None
        assert initial_orphans == 0
        assert initial_fk_account_ids == {int(initial["account_id"])}

        def reconcile(encoded_hash):
            service = PostgresAuthBootstrapService(
                {
                    "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
                    "bootstrap_email_normalized": "Rendref+owner@example.test",
                    "welcome_enabled": True,
                    "argon2": {
                        "memory_cost": 65_536,
                        "time_cost": 3,
                        "parallelism": 1,
                        "salt_len": 16,
                        "hash_len": 32,
                    },
                    "argon2_policy_version": 1,
                },
                connect=isolatedPostgres._connect,
            )
            return service.reconcile_owner(
                encoded_hash=encoded_hash,
                hash_policy_version=1,
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(reconcile, encoded_hashes))

        assert sorted(result.credential_created for result in results) == [False, True]
        assert {result.account_id for result in results} == {int(initial["account_id"])}
        assert {result.library_id for result in results} == {int(initial["library_id"])}
        assert sorted(result.welcome_queued for result in results) == [False, True]
        assert len({result.welcome_outbox_id for result in results}) == 1

        with isolatedPostgres._connect(setup_url) as connection:
            persisted = connection.execute(
                """
                select app.accounts.id,
                       app.accounts.username_display,
                       app.accounts.username_normalized,
                       app.accounts.contact_email_normalized,
                       app.account_credentials.encoded_hash,
                       library.libraries.id as library_id,
                       library.library_memberships.membership_role,
                       (select count(*) from app.accounts) as account_count,
                       (select count(*) from library.libraries) as library_count,
                       (select count(*) from app.account_credentials)
                         as credential_count,
                       (select count(*)
                          from app.mail_outbox
                         where message_category = 'welcome') as welcome_count,
                       (select min(delivery_status)
                          from app.mail_outbox
                         where message_category = 'welcome') as welcome_status
                from app.accounts
                join app.account_credentials
                  on app.account_credentials.account_id = app.accounts.id
                join library.libraries
                  on library.libraries.owner_account_id = app.accounts.id
                join library.library_memberships
                  on library.library_memberships.library_id = library.libraries.id
                 and library.library_memberships.account_id = app.accounts.id
                where app.accounts.id = %s
                """,
                (int(initial["account_id"]),),
            ).fetchone()
            final_fk_counts, final_orphans, final_fk_account_ids = (
                _account_foreign_key_integrity(connection)
            )

        assert persisted is not None
        assert persisted["username_display"] == "Rendref"
        assert persisted["username_normalized"] == "rendref"
        assert persisted["contact_email_normalized"] == "Rendref+owner@example.test"
        assert persisted["membership_role"] == "owner"
        assert int(persisted["library_id"]) == int(initial["library_id"])
        assert int(persisted["account_count"]) == 1
        assert int(persisted["library_count"]) == 1
        assert int(persisted["credential_count"]) == 1
        assert int(persisted["welcome_count"]) == 1
        assert persisted["welcome_status"] == "pending"
        assert final_orphans == 0
        assert final_fk_account_ids == {int(initial["account_id"])}
        assert all(
            final_fk_counts[reference] >= row_count
            for reference, row_count in initial_fk_counts.items()
        )
        persisted_hash = persisted["encoded_hash"]
        assert persisted_hash in encoded_hashes
        assert PasswordHasher().verify(
            persisted_hash,
            passwords[encoded_hashes.index(persisted_hash)],
        )

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_admin_account_updates_serialize_on_the_same_target(monkeypatch):
    from music_app.services.admin_member_mutation_postgres import (
        PostgresAdminMemberMutationService,
    )

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    now = datetime.now(timezone.utc)
    first_locked = Event()
    second_attempting_lock = Event()
    connection_counter_lock = Lock()
    connection_count = 0

    class CoordinatedConnection:
        def __init__(self, connection, sequence):
            self._connection = connection
            self._sequence = sequence

        def __enter__(self):
            self._connection.__enter__()
            return self

        def __exit__(self, exc_type, exc, traceback):
            return self._connection.__exit__(exc_type, exc, traceback)

        def transaction(self):
            return self._connection.transaction()

        def execute(self, sql, params=()):
            statement = " ".join(sql.casefold().split())
            if "with locked_accounts as" not in statement:
                return self._connection.execute(sql, params)
            if self._sequence == 0:
                cursor = self._connection.execute(sql, params)
                first_locked.set()
                assert second_attempting_lock.wait(timeout=10)
                return cursor
            assert first_locked.wait(timeout=10)
            second_attempting_lock.set()
            return self._connection.execute(sql, params)

    def connect(database_url):
        nonlocal connection_count
        connection = isolatedPostgres._connect(database_url)
        with connection_counter_lock:
            sequence = connection_count
            connection_count += 1
        return CoordinatedConnection(connection, sequence)

    try:
        isolatedPostgres.reset_application_tables(setup_url)
        isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            authority = connection.execute(
                """
                select app.bootstrap_owners.account_id,
                       library.libraries.id as library_id
                from app.bootstrap_owners
                join library.libraries
                  on library.libraries.owner_account_id =
                     app.bootstrap_owners.account_id
                where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                  and library.libraries.library_kind = 'local'
                """
            ).fetchone()
            assert authority is not None
            target_id = int(connection.execute(
                """
                insert into app.accounts (
                  display_name, account_kind, username_display,
                  username_normalized, contact_email,
                  contact_email_normalized
                ) values (
                  'Concurrent administrator target', 'managed_user',
                  'Concurrent target', 'concurrent-target',
                  'concurrent-target@example.test',
                  'concurrent-target@example.test'
                )
                returning id
                """
            ).fetchone()["id"])
            connection.execute(
                """
                insert into library.library_memberships (
                  library_id, account_id, membership_role
                ) values (%s, %s, 'member')
                """,
                (int(authority["library_id"]), target_id),
            )

        from music_app.services.auth_sessions_postgres import PostgresAuthSessionService
        actor_session = PostgresAuthSessionService(
            {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}, clock=lambda: now,
        ).issue_session(int(authority["account_id"]))
        service = PostgresAdminMemberMutationService(
            {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url},
            connect=connect,
            clock=lambda: now,
        )

        def update(capability_key):
            service.update_account(
                actor_account_id=int(authority["account_id"]),
                actor_session_id=actor_session.session_id,
                actor_authenticated_at=now,
                library_id=int(authority["library_id"]),
                target_account_id=target_id,
                is_active=True,
                current_library_access=True,
                capability_keys=(capability_key,),
                confirm_disable=False,
                confirm_remove_access=False,
                request_ref=f"concurrent-admin-{capability_key}",
            )

        requested_capabilities = (
            "library.browse.read",
            "library.media.read",
        )
        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(update, requested_capabilities))

        with isolatedPostgres._connect(setup_url) as connection:
            persisted = connection.execute(
                """
                select
                  array_agg(capability_key order by capability_key)
                    filter (where revoked_at is null) as active_capabilities,
                  count(*) filter (
                    where revoked_at is not null
                  ) as revoked_capability_count
                from app.capabilities
                where account_id = %s
                  and scope_kind = 'library'
                  and scope_id = %s
                """,
                (target_id, int(authority["library_id"])),
            ).fetchone()
            audit_count = int(connection.execute(
                """
                select count(*) as count
                from app.security_audit_events
                where target_account_id = %s
                  and event_category = 'account_management'
                  and outcome = 'success'
                  and reason_code = 'account_updated'
                """,
                (target_id,),
            ).fetchone()["count"])

        assert tuple(persisted["active_capabilities"]) in {
            (requested_capabilities[0],),
            (requested_capabilities[1],),
        }
        assert int(persisted["revoked_capability_count"]) == 1
        assert audit_count == 2

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_phase_7_partial_indexes_match_representative_runtime_predicates(
    monkeypatch,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    now = datetime.now(timezone.utc)
    try:
        isolatedPostgres.reset_application_tables(setup_url)
        isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            account_id = int(connection.execute(
                """
                select account_id
                from app.bootstrap_owners
                where owner_key = 'local-bootstrap-owner'
                """
            ).fetchone()["account_id"])
            probes = (
                (
                    "password_reset_tokens_active_account_purpose_idx",
                    """
                    select id from app.password_reset_tokens
                    where account_id = %s and purpose = 'password_reset'
                      and consumed_at is null and revoked_at is null
                    """,
                    (account_id,),
                ),
                (
                    "account_sessions_active_account_idx",
                    """
                    select id from app.account_sessions
                    where account_id = %s and revoked_at is null
                      and idle_expires_at > %s and absolute_expires_at > %s
                    order by idle_expires_at
                    """,
                    (account_id, now, now),
                ),
                (
                    "mail_outbox_pending_claim_idx",
                    """
                    select id from app.mail_outbox
                    where delivery_status in ('pending', 'failed')
                      and (next_attempt_at is null or next_attempt_at <= %s)
                    order by next_attempt_at nulls first, id
                    """,
                    (now,),
                ),
                (
                    "mail_outbox_unknown_reconciliation_idx",
                    """
                    select id from app.mail_outbox
                    where delivery_status = 'unknown'
                    order by claimed_at, id
                    """,
                    (),
                ),
                (
                    "password_reset_transactions_active_expiry_idx",
                    """
                    select id from app.password_reset_transactions
                    where consumed_at is null and expires_at > %s
                    order by expires_at, id
                    """,
                    (now,),
                ),
            )
            with connection.transaction():
                connection.execute("set local enable_seqscan = off")
                for expected_index, query, params in probes:
                    plan = connection.execute(
                        "explain (analyze, buffers, format json) " + query,
                        params,
                    ).fetchone()["QUERY PLAN"]
                    assert expected_index in _explain_index_names(plan)

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_cover_upgrade_compare_and_swap_rejects_stale_automatic_state(
    monkeypatch,
    tmp_path,
):
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    track_path = (tmp_path / "Artist" / "Album" / "song.flac").resolve()
    old_cover = track_path.parent / "cover-old.jpg"
    manual_cover = track_path.parent / "cover-manual.jpg"
    automatic_cover = track_path.parent / "cover-automatic.jpg"
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    old_cover.write_bytes(b"old-cover")
    manual_cover.write_bytes(b"manual-cover")
    automatic_cover.write_bytes(b"automatic-cover")

    try:
        isolatedPostgres.reset_application_tables(setup_url)
        isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            library_id = int(connection.execute(
                """
                select library.libraries.id
                from app.bootstrap_owners
                join library.libraries
                  on library.libraries.owner_account_id = app.bootstrap_owners.account_id
                where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                  and library.libraries.library_kind = 'local'
                limit 1
                """
            ).fetchone()["id"])
            artist_id = int(connection.execute(
                """
                insert into library.local_artists (library_id, artist_key, name, sort_name)
                values (%s, 'cover-cas-artist', 'Cover CAS Artist', 'Cover CAS Artist')
                returning id
                """,
                (library_id,),
            ).fetchone()["id"])
            album_id = int(connection.execute(
                """
                insert into library.local_albums (
                  library_id, artist_id, album_key, title, cover_path, metadata
                ) values (
                  %s, %s, 'cover-cas-album', 'Cover CAS Album', %s,
                  jsonb_build_object(
                    'cover_selection_origin', 'user',
                    'cover_revision', 'old-revision'
                  )
                )
                returning id
                """,
                (library_id, artist_id, str(old_cover)),
            ).fetchone()["id"])
            track_id = int(connection.execute(
                """
                insert into library.local_tracks (
                  library_id, album_id, artist_id, track_key, title
                ) values (%s, %s, %s, 'cover-cas-track', 'Cover CAS Track')
                returning id
                """,
                (library_id, album_id, artist_id),
            ).fetchone()["id"])
            connection.execute(
                """
                insert into library.local_track_files (track_id, private_path, metadata)
                values (%s, %s, '{}'::jsonb)
                """,
                (track_id, str(track_path)),
            )

        adapter = PostgresScanCacheAdapter({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url})
        manual_result = adapter.persist_cover_selection(
            track_paths={str(track_path)},
            selected_cover_path=manual_cover,
            cover_revision="manual-revision",
            cover_selection_origin="user",
        )
        stale_automatic_result = adapter.persist_cover_selection(
            track_paths={str(track_path)},
            selected_cover_path=automatic_cover,
            cover_revision="automatic-revision",
            cover_selection_origin="user",
            expected_cover_selection_origin="user",
            expected_cover_revision="old-revision",
        )

        assert manual_result["album_rows_updated"] == 1
        assert stale_automatic_result == {
            "album_rows_updated": 0,
            "track_file_rows_updated": 0,
            "blocked_by_expected_cover_state": True,
        }
        with isolatedPostgres._connect(runtime_url) as connection:
            persisted = connection.execute(
                """
                select cover_path, metadata
                from library.local_albums
                where id = %s
                """,
                (album_id,),
            ).fetchone()
        assert persisted["cover_path"] == str(manual_cover)
        assert persisted["metadata"]["cover_selection_origin"] == "user"
        assert persisted["metadata"]["cover_revision"] == "manual-revision"

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_waveform_peak_cache_roundtrip_invalidation_upsert_grants_and_cascade(
    monkeypatch,
    tmp_path,
):
    from music_app.services.waveform_peak_cache_postgres import (
        PostgresWaveformPeakCacheRepository,
    )
    from music_app.services.waveform_peaks import WaveformPeaks

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    private_path = str((tmp_path / "private" / "fixture-track.flac").resolve())
    sample_count = 4
    initial_validators = {
        "private_path": private_path,
        "file_size_bytes": 4096,
        "modified_at_ns": 1_786_473_012_345_678_900,
        "content_signature": "sha256:fixture-track-v1",
        "sample_count": sample_count,
        "analyzer_version": "waveform-peaks-v2",
    }
    initial_peaks = WaveformPeaks(
        left=(0.0, 0.25, 0.5, 1.0),
        right=(1.0, 0.5, 0.25, 0.0),
        sample_count=sample_count,
    )
    replacement_peaks = WaveformPeaks(
        left=(0.125, 0.375, 0.625, 0.875),
        right=(0.875, 0.625, 0.375, 0.125),
        sample_count=sample_count,
    )
    cleanup_complete = False

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            library_id = int(
                connection.execute(
                    "select id from library.libraries where name = 'Local Library'"
                ).fetchone()["id"]
            )
            track_id = int(
                connection.execute(
                    """
                    insert into library.local_tracks (library_id, track_key, title)
                    values (%s, 'waveform-cache-live-track', 'Waveform Cache Live Track')
                    returning id
                    """,
                    (library_id,),
                ).fetchone()["id"]
            )
            track_file_id = int(
                connection.execute(
                    """
                    insert into library.local_track_files (
                      track_id, private_path, file_size_bytes, content_signature, metadata
                    ) values (%s, %s, %s, %s, '{}'::jsonb)
                    returning id
                    """,
                    (
                        track_id,
                        private_path,
                        initial_validators["file_size_bytes"],
                        initial_validators["content_signature"],
                    ),
                ).fetchone()["id"]
            )
            privilege_row = connection.execute(
                """
                select
                  exists (select 1 from pg_roles where rolname = 'album_haven_app')
                    as app_role_exists,
                  exists (select 1 from pg_roles where rolname = 'album_haven_readonly')
                    as readonly_role_exists,
                  has_table_privilege('album_haven_app',
                    'library.local_track_waveform_peaks', 'SELECT') as app_select,
                  has_table_privilege('album_haven_app',
                    'library.local_track_waveform_peaks', 'INSERT') as app_insert,
                  has_table_privilege('album_haven_app',
                    'library.local_track_waveform_peaks', 'UPDATE') as app_update,
                  has_table_privilege('album_haven_app',
                    'library.local_track_waveform_peaks', 'DELETE') as app_delete,
                  has_table_privilege('album_haven_readonly',
                    'library.local_track_waveform_peaks', 'SELECT') as readonly_select,
                  has_table_privilege('album_haven_readonly',
                    'library.local_track_waveform_peaks', 'INSERT') as readonly_insert,
                  has_table_privilege('album_haven_readonly',
                    'library.local_track_waveform_peaks', 'UPDATE') as readonly_update,
                  has_table_privilege('album_haven_readonly',
                    'library.local_track_waveform_peaks', 'DELETE') as readonly_delete
                """
            ).fetchone()

        assert privilege_row == {
            "app_role_exists": True,
            "readonly_role_exists": True,
            "app_select": True,
            "app_insert": True,
            "app_update": True,
            "app_delete": False,
            "readonly_select": True,
            "readonly_insert": False,
            "readonly_update": False,
            "readonly_delete": False,
        }

        repository = PostgresWaveformPeakCacheRepository(
            {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url},
            connect=isolatedPostgres._connect,
        )
        assert repository.put_for_path(**initial_validators, peaks=initial_peaks) is True

        initial_hit = repository.get_for_path(**initial_validators)
        assert initial_hit is not None
        assert initial_hit.sample_count == sample_count
        assert initial_hit.left == pytest.approx(initial_peaks.left, abs=1e-6)
        assert initial_hit.right == pytest.approx(initial_peaks.right, abs=1e-6)

        for changed_validator in (
            {"file_size_bytes": initial_validators["file_size_bytes"] + 1},
            {"modified_at_ns": initial_validators["modified_at_ns"] + 1},
            {"analyzer_version": "waveform-peaks-v3"},
            {"content_signature": "sha256:fixture-track-v2"},
        ):
            assert repository.get_for_path(
                **{**initial_validators, **changed_validator}
            ) is None

        assert repository.put_for_path(
            **{
                **initial_validators,
                "content_signature": "sha256:stale-caller",
                "analyzer_version": "waveform-peaks-v3",
            },
            peaks=replacement_peaks,
        ) is False
        assert repository.get_for_path(**initial_validators) is not None

        replacement_validators = {
            **initial_validators,
            "modified_at_ns": initial_validators["modified_at_ns"] + 1,
            "analyzer_version": "waveform-peaks-v3",
        }
        assert repository.put_for_path(
            **replacement_validators,
            peaks=replacement_peaks,
        ) is True
        assert repository.get_for_path(**initial_validators) is None
        replacement_hit = repository.get_for_path(**replacement_validators)
        assert replacement_hit is not None
        assert replacement_hit.left == pytest.approx(replacement_peaks.left, abs=1e-6)
        assert replacement_hit.right == pytest.approx(replacement_peaks.right, abs=1e-6)

        with isolatedPostgres._connect(setup_url) as connection:
            persisted_row = connection.execute(
                """
                select count(*) as row_count,
                       min(pg_typeof(left_peaks)::text) as left_type,
                       min(pg_typeof(right_peaks)::text) as right_type
                from library.local_track_waveform_peaks
                where track_file_id = %s
                """,
                (track_file_id,),
            ).fetchone()
            assert persisted_row == {
                "row_count": 1,
                "left_type": "real[]",
                "right_type": "real[]",
            }

            connection.execute(
                "delete from library.local_track_files where id = %s",
                (track_file_id,),
            )
            cascade_count = int(
                connection.execute(
                    """
                    select count(*) as row_count
                    from library.local_track_waveform_peaks
                    where track_file_id = %s
                    """,
                    (track_file_id,),
                ).fetchone()["row_count"]
            )
        assert cascade_count == 0

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_isolated_postgres_pristine_bootstrap_cleanup_and_second_run(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    try:
        _drop_application_schemas(setup_url)

        # A pristine dedicated database is a valid pre-migration reset state.
        isolatedPostgres.reset_application_tables(setup_url)
        isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
        assert _lifecycle_counts(setup_url) == (1, 1)

        isolatedPostgres.reset_application_tables(setup_url)
        assert _lifecycle_counts(setup_url) == (1, 0)

        isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
        assert _lifecycle_counts(setup_url) == (1, 1)

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
        assert _lifecycle_counts(setup_url) == (1, 0)
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_aggregate_appearance_persists_and_clears_migrated_player_colors(monkeypatch):
    from music_app.services.appearance_preferences_postgres import (
        AppearanceRevisionConflict,
        PostgresAppearancePreferencesRepository,
    )
    from tests.py.test_appearance_preferences_postgres import aggregate_write

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    legacy = {"background": "#123456", "fill": "#345678", "edge": "#567890"}
    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            account_id = int(connection.execute("select min(id) as id from app.accounts").fetchone()["id"])
        repository = PostgresAppearancePreferencesRepository({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url})
        payload = aggregate_write(player_override=legacy, player_style_override=None)

        inserted = repository.save_preferences(account_id=account_id, preferences=payload, expected_revision=0)
        assert inserted["revision"] == 1
        assert repository.load_preferences(account_id=account_id)["player_override"] == legacy

        updated = repository.save_preferences(
            account_id=account_id, preferences={**payload, "album_details_layout": "stacked_bar"}, expected_revision=1,
        )
        assert updated["revision"] == 2
        assert updated["album_details_layout"] == "stacked_bar"
        assert repository.load_preferences(account_id=account_id)["player_override"] == legacy

        cleared = repository.save_preferences(
            account_id=account_id, preferences={**payload, "player_override": None}, expected_revision=2,
        )
        reloaded = repository.load_preferences(account_id=account_id)
        assert reloaded["revision"] == cleared["revision"] == 3
        assert reloaded["player_override"] is None
        assert reloaded["player_style_override"] is None
        with isolatedPostgres._connect(runtime_url) as connection:
            row = connection.execute(
                "select player_background_color, player_waveform_fill_color, player_waveform_edge_color "
                "from app.user_appearance_preferences where account_id = %s and client_profile = 'desktop'",
                (account_id,),
            ).fetchone()
        assert dict(row) == {"player_background_color": None, "player_waveform_fill_color": None, "player_waveform_edge_color": None}

        with pytest.raises(AppearanceRevisionConflict):
            repository.save_preferences(account_id=account_id, preferences=payload, expected_revision=2)
        assert repository.load_preferences(account_id=account_id) == reloaded
    finally:
        isolatedPostgres.reset_application_tables(setup_url)


def test_live_appearance_constraints_reject_nested_json_nulls(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    psycopg = pytest.importorskip("psycopg")
    cleanup_complete = False
    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        with isolatedPostgres._connect(setup_url) as connection:
            account_id = int(
                connection.execute(
                    "select min(id) as account_id from app.accounts"
                ).fetchone()["account_id"]
            )
            connection.execute(
                "insert into app.user_appearance_preferences (account_id) values (%s)",
                (account_id,),
            )

        invalid_assignments = (
            ("selection_accent", '{"enabled":true,"color":null}'),
            (
                "player_style_override",
                json.dumps(
                    {
                        "surface": {
                            "mode": None,
                            "angle": 0,
                            "start": "#112233",
                            "end": "#445566",
                        },
                        "controls": {"fill": "#112233", "border": "#445566"},
                        "waveform": {"fill": "#112233", "edge": "#445566"},
                        "handles": {"color": "#112233"},
                    }
                ),
            ),
            ("player_recent_sets", "null"),
        )
        for column_name, invalid_value in invalid_assignments:
            with isolatedPostgres._connect(setup_url) as connection:
                connection.autocommit = True
                with pytest.raises(psycopg.errors.CheckViolation) as exc_info:
                    connection.execute(
                        f"update app.user_appearance_preferences "
                        f"set {column_name} = %s::jsonb where account_id = %s",
                        (invalid_value, account_id),
                    )
                assert exc_info.value.sqlstate == "23514"

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_semantic_album_delete_grant_repair_closes_historical_gap(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    migration_path = (
        Path(__file__).resolve().parents[2]
        / "migrations"
        / "postgres"
        / "0039_repair_semantic_album_reconciliation_delete_grants.sql"
    )
    target_tables = (
        "library.ignored_versions",
        "library.manual_versions",
    )
    cleanup_complete = False

    def production_runtime_delete_privileges() -> tuple[bool, bool]:
        with isolatedPostgres._connect(setup_url) as connection:
            isolatedPostgres._assert_connected_role(
                connection,
                isolatedPostgres.SETUP_ROLE,
            )
            row = connection.execute(
                """
                select
                  has_table_privilege(
                    'album_haven_app', 'library.ignored_versions', 'DELETE'
                  )
                    as ignored_versions_delete,
                  has_table_privilege(
                    'album_haven_app', 'library.manual_versions', 'DELETE'
                  )
                    as manual_versions_delete
                """
            ).fetchone()
        return (
            bool(row["ignored_versions_delete"]),
            bool(row["manual_versions_delete"]),
        )

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        with isolatedPostgres._connect(setup_url) as connection:
            isolatedPostgres._assert_connected_role(
                connection,
                isolatedPostgres.SETUP_ROLE,
            )
            connection.execute(
                """
                revoke delete on table
                  library.ignored_versions,
                  library.manual_versions
                from album_haven_app
                """
            )

        assert production_runtime_delete_privileges() == (False, False)

        migration_sql = migration_path.read_text(encoding="utf-8")
        with isolatedPostgres._connect(setup_url) as connection:
            isolatedPostgres._assert_connected_role(
                connection,
                isolatedPostgres.SETUP_ROLE,
            )
            connection.execute(migration_sql)

        assert production_runtime_delete_privileges() == (True, True)

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        with isolatedPostgres._connect(setup_url) as connection:
            isolatedPostgres._assert_connected_role(
                connection,
                isolatedPostgres.SETUP_ROLE,
            )
            for table_name in target_tables:
                connection.execute(
                    f"grant delete on table {table_name} to album_haven_app"
                )
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_targeted_album_rename_commits_without_rebuilding_unrelated_inventory(
    monkeypatch,
    tmp_path,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    music_dir = (tmp_path / "Music").resolve()
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
        "MUSIC_DIR": str(music_dir),
        "APP_NAME": "Album Haven",
    }

    def file_entry(path: Path, *, album: str, title: str) -> dict[str, object]:
        return {
            "path": str(path),
            "mtime": 1.0,
            "size": 100,
            "album": album,
            "album_artist": "Structural Artist",
            "artist": "Structural Artist",
            "title": title,
            "track_number": 1,
            "disc_number": 1,
            "duration_seconds": 60,
            "cover_path": str(music_dir / "Structural Artist" / "Old Album" / "cover.jpg"),
            "cover_revision": "structural-cover-sha",
            "year": 2026,
            "edition": "",
            "album_rating": 0,
            "library_root_id": "structural-root",
            "library_root_category": "main_library",
            "exception_type": None,
        }

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
        from music_app.services.scan_cache_persistence import (
            PostgresScanCacheAdapter,
            ScanCachePublicationSuperseded,
        )

        PostgresLibraryRootSettingsStore(config).save_settings(
            {
                "main_library_roots": [
                    {
                        "id": "structural-root",
                        "path": str(music_dir),
                        "layout_mode": "artist",
                    }
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
            }
        )
        first_path = music_dir / "Structural Artist" / "Old Album" / "01 First.flac"
        second_path = music_dir / "Structural Artist" / "Old Album" / "02 Second.flac"
        stale_path = music_dir / "Structural Artist" / "Old Album" / "03 Removed.flac"
        unrelated_path = music_dir / "Other Artist" / "Untouched Album" / "01 Untouched.flac"
        conflict_path = music_dir / "Structural Artist" / "Existing Album" / "01 Existing.flac"
        previous = {
            str(first_path): file_entry(first_path, album="Old Album", title="First"),
            str(second_path): {
                **file_entry(second_path, album="Old Album", title="Second"),
                "track_number": 2,
            },
            str(unrelated_path): {
                **file_entry(unrelated_path, album="Untouched Album", title="Untouched"),
                "album_artist": "Other Artist",
                "artist": "Other Artist",
            },
            str(conflict_path): file_entry(
                conflict_path,
                album="Existing Album",
                title="Existing",
            ),
        }
        adapter = PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect)
        adapter.save_snapshot(
            {
                **previous,
                str(stale_path): {
                    **file_entry(stale_path, album="Old Album", title="Removed"),
                    "track_number": 3,
                },
            },
            "structural-root-identity",
            1.0,
            observed_library_root_ids={"structural-root"},
        )
        adapter.save_snapshot(
            previous,
            "structural-root-identity",
            1.1,
            observed_library_root_ids={"structural-root"},
        )
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(
                """
                update library.local_albums
                   set metadata = metadata || '{"owner_note":"keep album metadata"}'::jsonb
                 where title = 'Old Album'
                """
            )
            connection.execute(
                """
                update library.local_track_files
                   set metadata = jsonb_set(
                     metadata,
                     '{scan_cache,file_entry}',
                     %(file_entry)s::jsonb,
                     true
                   )
                 where private_path = %(private_path)s
                """,
                {
                    "file_entry": json.dumps(
                        {
                            **file_entry(
                                stale_path,
                                album="Old Album",
                                title="Removed",
                            ),
                            "track_number": 3,
                        }
                    ),
                    "private_path": str(stale_path),
                },
            )
            before_rows = connection.execute(
                """
                select
                  library.local_track_files.private_path,
                  library.local_tracks.id as track_id,
                  library.local_track_files.id as track_file_id,
                  library.local_tracks.album_id
                from library.local_track_files
                join library.local_tracks on library.local_tracks.id = library.local_track_files.track_id
                order by library.local_track_files.private_path
                """
            ).fetchall()
            old_album = connection.execute(
                """
                select id, library_id, album_key
                from library.local_albums
                where title = 'Old Album'
                """
            ).fetchone()
            connection.execute(
                """
                insert into app.album_ratings (
                  account_id, library_id, album_key, rating, provenance
                )
                select
                  app.bootstrap_owners.account_id,
                  %(library_id)s,
                  %(album_key)s,
                  9,
                  'user'
                from app.bootstrap_owners
                where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                """,
                {
                    "library_id": old_album["library_id"],
                    "album_key": old_album["album_key"],
                },
            )
        before_by_path = {str(row["private_path"]): dict(row) for row in before_rows}
        from music_app.services import relation_projection_postgres as relations
        from music_app.services import gallery_projection_postgres as gallery
        from music_app.services import scan_cache_persistence as persistence

        relations.ensure_relation_projection_ready(config, connect=isolatedPostgres._connect)
        gallery.ensure_gallery_projection_ready(config, connect=isolatedPostgres._connect)
        with isolatedPostgres._connect(setup_url) as connection:
            unrelated_relation_entries = connection.execute(
                """select section,entry_key,payload,artist_names,connection_keys,low_value_keys
                   from library.local_relation_projection_entries
                   where library_id=%s and %s=any(artist_names)
                   order by section,entry_key""",
                (old_album["library_id"], "Other Artist"),
            ).fetchall()
        assert unrelated_relation_entries

        # The scoped publication reads only load_scoped_relation_source_rows; the full loader is forbidden.
        monkeypatch.setattr(
            relations, "load_relation_source_rows_sql",
            lambda: pytest.fail("a targeted rename must not reload the full relation inventory"),
        )
        monkeypatch.setattr(
            persistence, "load_relation_source_rows_sql",
            lambda: pytest.fail("a targeted rename must not rebuild the full relation inventory"),
        )
        prepared_inventory_revision = adapter.load_inventory_mutation_revision()
        updated = {
            path: {**entry, "album": "New Album"}
            for path, entry in previous.items()
            if path not in {str(unrelated_path), str(conflict_path)}
        }

        result = adapter.persist_structural_tag_edit(
            changed_paths=set(updated),
            previous_file_entries=previous,
            updated_file_entries={**previous, **updated},
            changed_field_names={"album"},
            rebuild_relation_projection=True,
        )

        assert result["track_rows_updated"] == 2
        assert result["track_file_rows_updated"] == 2
        assert result["inventory_mutation_revision"] == prepared_inventory_revision + 1
        with isolatedPostgres._connect(setup_url) as connection:
            persisted_unrelated_entries = connection.execute(
                """select section,entry_key,payload,artist_names,connection_keys,low_value_keys
                   from library.local_relation_projection_entries
                   where library_id=%s and %s=any(artist_names)
                   order by section,entry_key""",
                (old_album["library_id"], "Other Artist"),
            ).fetchall()
            aliases = connection.execute(
                """select entry_key,payload from library.local_relation_projection_entries
                   where library_id=%s and section='alias_to_canonical'
                     and entry_key=any(%s) order by entry_key""",
                (old_album["library_id"], ["Other Artist", "Structural Artist"]),
            ).fetchall()
            compatibility = connection.execute(
                """select current.source_fingerprint, current.last_publication_xid::text xid,
                          legacy.source_fingerprint legacy_fingerprint,
                          legacy.last_publication_xid::text legacy_xid,
                          legacy.legacy_semantics,legacy.current_semantics
                   from library.local_relation_projection_state current
                   join library.local_relation_compatibility_state legacy using(library_id)
                   where current.library_id=%s""",
                (old_album["library_id"],),
            ).fetchone()
            pending_relations = connection.execute(
                "select album_id from library.local_relation_dirty_albums where library_id=%s",
                (old_album["library_id"],),
            ).fetchall()
        assert persisted_unrelated_entries == unrelated_relation_entries
        assert {row["entry_key"]: row["payload"] for row in aliases} == {
            "Other Artist": "Other Artist", "Structural Artist": "Structural Artist",
        }
        assert compatibility["source_fingerprint"]
        assert compatibility["xid"] is not None
        assert compatibility["source_fingerprint"] == compatibility["legacy_fingerprint"]
        assert compatibility["xid"] == compatibility["legacy_xid"]
        assert compatibility["legacy_semantics"] == "legacy-v11-broad-aliases"
        assert compatibility["current_semantics"] == "current-v11-explicit-collaboration"
        assert pending_relations == []
        with isolatedPostgres._connect(setup_url) as connection:
            after_rows = connection.execute(
                """
                select
                  library.local_track_files.private_path,
                  library.local_tracks.id as track_id,
                  library.local_track_files.id as track_file_id,
                  library.local_tracks.album_id,
                  library.local_track_files.metadata as file_metadata,
                  library.local_albums.title as album_title,
                  library.local_albums.cover_path,
                  library.local_albums.metadata as album_metadata
                from library.local_track_files
                join library.local_tracks on library.local_tracks.id = library.local_track_files.track_id
                left join library.local_albums on library.local_albums.id = library.local_tracks.album_id
                order by library.local_track_files.private_path
                """
            ).fetchall()
        after_by_path = {str(row["private_path"]): dict(row) for row in after_rows}
        for path in updated:
            assert after_by_path[path]["track_id"] == before_by_path[path]["track_id"]
            assert after_by_path[path]["track_file_id"] == before_by_path[path]["track_file_id"]
            assert after_by_path[path]["album_id"] == before_by_path[path]["album_id"]
            assert after_by_path[path]["album_title"] == "New Album"
            assert after_by_path[path]["cover_path"].endswith("cover.jpg")
            assert after_by_path[path]["album_metadata"]["owner_note"] == "keep album metadata"
            assert after_by_path[path]["file_metadata"]["scan_cache"]["file_entry"]["album"] == "New Album"
        unrelated_key = str(unrelated_path)
        assert after_by_path[unrelated_key]["track_id"] == before_by_path[unrelated_key]["track_id"]
        assert after_by_path[unrelated_key]["track_file_id"] == before_by_path[unrelated_key]["track_file_id"]
        assert after_by_path[unrelated_key]["album_title"] == "Untouched Album"
        with isolatedPostgres._connect(setup_url) as connection:
            stale_row = connection.execute(
                """
                select
                  metadata #>> '{scan_cache,stale}' as stale,
                  metadata #>> '{scan_cache,file_entry,album}' as file_album
                from library.local_track_files
                where private_path = %(private_path)s
                """,
                {"private_path": str(stale_path)},
            ).fetchone()
        assert stale_row["stale"] == "true"
        assert stale_row["file_album"] == "Old Album"
        with isolatedPostgres._connect(setup_url) as connection:
            album_transition = connection.execute(
                """
                select
                  count(*) filter (where id = %(old_album_id)s and title = 'New Album') as retained_id_count,
                  count(*) filter (where album_key = %(old_album_key)s or title = 'Old Album') as old_album_count,
                  count(*) filter (where title = 'New Album') as new_album_count
                from library.local_albums
                """,
                {
                    "old_album_id": old_album["id"],
                    "old_album_key": old_album["album_key"],
                },
            ).fetchone()
            rating = connection.execute(
                """
                select app.album_ratings.rating, app.album_ratings.album_key
                from app.album_ratings
                join library.local_albums
                  on library.local_albums.library_id = app.album_ratings.library_id
                 and library.local_albums.album_key = app.album_ratings.album_key
                where library.local_albums.title = 'New Album'
                """
            ).fetchone()
        assert int(album_transition["retained_id_count"]) == 1
        assert int(album_transition["old_album_count"]) == 0
        assert int(album_transition["new_album_count"]) == 1
        assert int(rating["rating"]) == 9

        revision_before_merge = adapter.load_inventory_mutation_revision()
        with isolatedPostgres._connect(setup_url) as connection:
            existing_destination_before = connection.execute(
                """
                select id, album_key, cover_path, metadata
                from library.local_albums
                where title = 'Existing Album'
                """
            ).fetchone()
        merge_update = {
            path: {**entry, "album": "Existing Album"}
            for path, entry in updated.items()
        }
        merge_result = adapter.persist_structural_tag_edit(
            changed_paths=set(merge_update),
            previous_file_entries={**previous, **updated},
            updated_file_entries={**previous, **merge_update},
            changed_field_names={"album"},
            rebuild_relation_projection=True,
        )
        assert merge_result["track_rows_updated"] == 2
        assert merge_result["track_file_rows_updated"] == 2
        assert adapter.load_inventory_mutation_revision() == revision_before_merge + 1
        with isolatedPostgres._connect(setup_url) as connection:
            after_merge = connection.execute(
                """
                select
                  count(*) filter (where title = 'New Album') as new_album_count,
                  count(*) filter (where title = 'Existing Album') as existing_album_count,
                  count(*) filter (where title = 'Old Album') as old_album_count,
                  max(id) filter (where title = 'Existing Album') as existing_album_id,
                  max(cover_path) filter (where title = 'Existing Album') as existing_cover_path
                from library.local_albums
                """
            ).fetchone()
            merged_track_count = connection.execute(
                """
                select count(*) as track_count
                from library.local_tracks
                join library.local_albums
                  on library.local_albums.id = library.local_tracks.album_id
                where library.local_albums.title = 'Existing Album'
                """
            ).fetchone()["track_count"]
        assert int(after_merge["new_album_count"]) == 1
        assert int(after_merge["existing_album_count"]) == 1
        assert int(after_merge["old_album_count"]) == 0
        assert after_merge["existing_album_id"] == existing_destination_before["id"]
        assert after_merge["existing_cover_path"] == existing_destination_before["cover_path"]
        assert int(merged_track_count) == 3

        current_cover_revision = adapter.load_cover_mutation_revision()
        with pytest.raises(ScanCachePublicationSuperseded, match="Inventory changed"):
            adapter.save_snapshot(
                previous,
                "structural-root-identity",
                2.0,
                expected_cover_mutation_revision=current_cover_revision,
                expected_inventory_mutation_revision=prepared_inventory_revision,
            observed_library_root_ids={"structural-root"},
            )

        current_entries = {**previous, **merge_update}
        artist_paths = set(merge_update) | {str(conflict_path)}
        renamed_entries = {
            path: {**current_entries[path], "artist": "Corrected Structural Artist",
                   "album_artist": "Corrected Structural Artist"}
            for path in artist_paths
        }
        renamed = adapter.persist_structural_tag_edit(
            changed_paths=artist_paths,
            previous_file_entries=current_entries,
            updated_file_entries={**current_entries, **renamed_entries},
            changed_field_names={"artist", "album_artist"},
            rebuild_relation_projection=True,
        )
        assert renamed["track_rows_updated"] == 3
        assert "Structural Artist" in renamed["orphaned_source_artists"]
        with isolatedPostgres._connect(setup_url) as connection:
            old_artist_entries = connection.execute(
                """select section,entry_key from library.local_relation_projection_entries
                   where library_id=%s and %s=any(artist_names)
                   union all
                   select section,entry_key from library.local_relation_compatibility_entries
                   where library_id=%s and %s=any(artist_names)""",
                (old_album["library_id"], "Structural Artist",
                 old_album["library_id"], "Structural Artist"),
            ).fetchall()
            corrected_alias = connection.execute(
                """select payload from library.local_relation_projection_entries
                   where library_id=%s and section='alias_to_canonical' and entry_key=%s""",
                (old_album["library_id"], "Corrected Structural Artist"),
            ).fetchone()
            final_unrelated_entries = connection.execute(
                """select section,entry_key,payload,artist_names,connection_keys,low_value_keys
                   from library.local_relation_projection_entries
                   where library_id=%s and %s=any(artist_names)
                   order by section,entry_key""",
                (old_album["library_id"], "Other Artist"),
            ).fetchall()
            final_journal = connection.execute(
                "select album_id from library.local_relation_dirty_albums where library_id=%s",
                (old_album["library_id"],),
            ).fetchall()
        assert old_artist_entries == []
        assert corrected_alias["payload"] == "Corrected Structural Artist"
        assert final_unrelated_entries == unrelated_relation_entries
        assert final_journal == []

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_edit_tags_merge_album_details_returns_every_persisted_track(
    monkeypatch,
    tmp_path,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        import shutil
        import subprocess

        import imageio_ffmpeg
        from mutagen.id3 import ID3, TALB, TDRC, TIT2, TPE1, TPE2, TRCK

        import config as app_config
        from music_app.services.library_roots_postgres import (
            PostgresLibraryRootSettingsStore,
        )
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
        from tests.py.asgi_testing import create_test_asgi_app, decode_json, run_asgi_request

        monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        monkeypatch.setattr(
            app_config.Config,
            "ALBUM_HAVEN_APP_DATABASE_URL",
            runtime_url,
        )
        asgi_app = create_test_asgi_app(tmp_path / "merged-album-asgi", monkeypatch)
        config = asgi_app.state.config
        config["ALBUM_HAVEN_APP_DATABASE_URL"] = runtime_url
        music_dir = Path(config["MUSIC_DIR"])

        base_audio = tmp_path / "merge-base.mp3"
        generated = subprocess.run(
            [
                imageio_ffmpeg.get_ffmpeg_exe(),
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=0.05:sample_rate=44100",
                "-codec:a",
                "libmp3lame",
                "-q:a",
                "9",
                str(base_audio),
            ],
            capture_output=True,
            text=True,
            check=False,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        assert generated.returncode == 0, generated.stderr

        def write_track(path: Path, *, album: str, title: str, number: int) -> dict[str, object]:
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(base_audio, path)
            tags = ID3(path)
            for frame_name in ("TALB", "TDRC", "TIT2", "TPE1", "TPE2", "TRCK"):
                tags.delall(frame_name)
            tags.add(TALB(encoding=3, text=[album]))
            tags.add(TDRC(encoding=3, text=["2026"]))
            tags.add(TIT2(encoding=3, text=[title]))
            tags.add(TPE1(encoding=3, text=["Merge Contract Artist"]))
            tags.add(TPE2(encoding=3, text=["Merge Contract Artist"]))
            tags.add(TRCK(encoding=3, text=[str(number)]))
            tags.save(path)
            stat = path.stat()
            return {
                "path": str(path),
                "mtime": stat.st_mtime,
                "size": stat.st_size,
                "album": album,
                "album_artist": "Merge Contract Artist",
                "artist": "Merge Contract Artist",
                "title": title,
                "track_number": number,
                "disc_number": 1,
                "duration_seconds": 1,
                "year": 2026,
                "edition": "",
                "album_rating": 0,
                "library_root_id": "merge-contract-root",
                "library_root_category": "main_library",
                "exception_type": None,
            }

        entries = {}
        destination_titles = ["Destination One", "Destination Two", "Destination Three"]
        for number, title in enumerate(destination_titles, 1):
            path = music_dir / "Merge Contract Artist" / "Merged Album" / f"{number:02d} {title}.mp3"
            entries[str(path)] = write_track(
                path,
                album="Merged Album",
                title=title,
                number=number,
            )
        source_path = music_dir / "Merge Contract Artist" / "Source Album" / "04 Moved Track.mp3"
        entries[str(source_path)] = write_track(
            source_path,
            album="Source Album",
            title="Moved Track",
            number=4,
        )

        PostgresLibraryRootSettingsStore(config).save_settings(
            {
                "main_library_roots": [
                    {
                        "id": "merge-contract-root",
                        "path": str(music_dir),
                        "layout_mode": "artist",
                    }
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
            }
        )
        PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect).save_snapshot(
            entries,
            "merge-contract-root-identity",
            1.0,
            observed_library_root_ids={"merge-contract-root"},
        )
        _finish_live_startup(config)

        with isolatedPostgres._connect(setup_url) as connection:
            albums_before = {
                row["title"]: dict(row)
                for row in connection.execute(
                    """
                    select id, album_key, title
                    from library.local_albums
                    where title = any(%s::text[])
                    """,
                    (["Merged Album", "Source Album"],),
                ).fetchall()
            }
        destination_before = albums_before["Merged Album"]
        source_before = albums_before["Source Album"]

        edit_status, _edit_headers, edit_body = run_asgi_request(
            asgi_app,
            "POST",
            "/utilities/edit-tags",
            json_body={
                "confirmed": True,
                "album": {
                    "album_id": source_before["id"],
                    "key": source_before["album_key"],
                    "name": "Source Album",
                    "album_artist": "Merge Contract Artist",
                    "year": 2026,
                    "tracks": [{"path": str(source_path)}],
                },
                "updates": {str(source_path): {"album": "Merged Album"}},
            },
        )
        edit_payload = decode_json(edit_body)
        assert edit_status == 200, edit_payload
        assert edit_payload["save_task_status"] == "completed"
        assert edit_payload["destination_album_id"] == destination_before["id"]

        task_status, _task_headers, task_body = run_asgi_request(
            asgi_app,
            "GET",
            f"/utilities/save-task/{edit_payload['save_task_id']}",
        )
        task_payload = decode_json(task_body)
        assert task_status == 200
        assert task_payload["status"] == "completed"

        view_status, _view_headers, view_body = run_asgi_request(
            asgi_app,
            "GET",
            "/view-data",
            query={
                "artist": "Merge Contract Artist",
                "surface": "albums",
                "omit_sidebar": "1",
            },
        )
        view_payload = decode_json(view_body)
        assert view_status == 200, view_payload
        current_cards = [
            album
            for group in [
                *view_payload["primary_artist_groups"],
                *view_payload["family_artist_groups"],
            ]
            for album in group["albums"]
            if album["name"] == "Merged Album"
        ]
        assert len(current_cards) == 1
        current_card = current_cards[0]
        assert current_card["key"] == edit_payload["destination_album_key"]
        assert current_card["track_count_preview"] == 4

        detail_status, _detail_headers, detail_body = run_asgi_request(
            asgi_app,
            "GET",
            "/album-details",
            query={
                "album_key": current_card["key"],
            },
        )
        detail_payload = decode_json(detail_body)
        assert detail_status == 200, detail_payload
        assert detail_payload["album"]["album_id"] == destination_before["id"]
        assert [track["title"] for track in detail_payload["album"]["tracks"]] == [
            *destination_titles,
            "Moved Track",
        ]

        stale_status, _stale_headers, stale_body = run_asgi_request(
            asgi_app,
            "GET",
            "/album-details",
            query={
                "album_id": source_before["id"],
                "album_key": source_before["album_key"],
                "resolve_lineage": "1",
            },
        )
        stale_payload = decode_json(stale_body)
        assert stale_status == 200, stale_payload
        assert stale_payload["album"]["album_id"] == destination_before["id"]
        assert len(stale_payload["album"]["tracks"]) == 4

        with isolatedPostgres._connect(setup_url) as connection:
            persisted_titles = [
                row["title"]
                for row in connection.execute(
                    """
                    select tracks.title
                    from library.local_tracks as tracks
                    where tracks.album_id = %s
                    order by tracks.track_number, tracks.id
                    """,
                    (destination_before["id"],),
                ).fetchall()
            ]
        assert persisted_titles == [*destination_titles, "Moved Track"]

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_partial_year_split_preserves_source_album_and_selected_file_year(
    monkeypatch,
    tmp_path,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    music_dir = (tmp_path / "Music").resolve()
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
        "MUSIC_DIR": str(music_dir),
        "APP_NAME": "Album Haven",
    }

    def file_entry(path: Path, *, title: str, track_number: int) -> dict[str, object]:
        return {
            "path": str(path),
            "mtime": 1.0,
            "size": 100,
            "album": "Year Split Album",
            "album_artist": "Year Split Artist",
            "artist": "Year Split Artist",
            "title": title,
            "track_number": track_number,
            "disc_number": 1,
            "duration_seconds": 60,
            "year": 2004,
            "release_date": "2004-07-16",
            "edition": "",
            "album_rating": 0,
            "library_root_id": "year-split-root",
            "library_root_category": "main_library",
            "exception_type": None,
        }

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        from music_app.services.library_roots_postgres import (
            PostgresLibraryRootSettingsStore,
        )
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

        PostgresLibraryRootSettingsStore(config).save_settings(
            {
                "main_library_roots": [
                    {
                        "id": "year-split-root",
                        "path": str(music_dir),
                        "layout_mode": "artist",
                    }
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
            }
        )
        selected_path = (
            music_dir
            / "Year Split Artist"
            / "Year Split Album"
            / "01 Selected.flac"
        )
        sibling_path = (
            music_dir
            / "Year Split Artist"
            / "Year Split Album"
            / "02 Sibling.flac"
        )
        previous = {
            str(selected_path): file_entry(
                selected_path,
                title="Selected",
                track_number=1,
            ),
            str(sibling_path): file_entry(
                sibling_path,
                title="Sibling",
                track_number=2,
            ),
        }
        adapter = PostgresScanCacheAdapter(
            config,
            connect=isolatedPostgres._connect,
        )
        adapter.save_snapshot(
            previous,
            "partial-year-split-root",
            1.0,
        )
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(
                """
                update library.local_albums
                   set metadata = coalesce(metadata, '{}'::jsonb)
                     || jsonb_build_object(
                          'release_date',
                          %(release_date)s::text
                        )
                 where title = 'Year Split Album'
                """,
                {"release_date": "2004-07-16"},
            )
        _finish_live_startup(config)
        updated = {
            **previous,
            str(selected_path): {
                **previous[str(selected_path)],
                "year": 2014,
                "release_date": "2014",
            },
        }

        adapter.validate_structural_tag_edit(
            changed_paths={str(selected_path)},
            previous_file_entries=previous,
            updated_file_entries=updated,
            changed_field_names={"year"},
        )
        result = adapter.persist_structural_tag_edit(
            changed_paths={str(selected_path)},
            previous_file_entries=previous,
            updated_file_entries=updated,
            changed_field_names={"year"},
        )

        assert result["track_rows_updated"] == 1
        assert result["track_file_rows_updated"] == 1
        with isolatedPostgres._connect(setup_url) as connection:
            albums = connection.execute(
                """
                select
                  id,
                  album_key,
                  title,
                  release_year,
                  metadata ->> 'release_date' as release_date
                from library.local_albums
                where title = 'Year Split Album'
                order by release_year
                """
            ).fetchall()
            tracks = connection.execute(
                """
                select
                  library.local_track_files.private_path,
                  library.local_albums.release_year,
                  library.local_track_files.metadata
                    #>> '{scan_cache,file_entry,year}' as file_year,
                  library.local_track_files.metadata
                    #>> '{scan_cache,file_entry,release_date}' as file_release_date
                from library.local_track_files
                join library.local_tracks
                  on library.local_tracks.id = library.local_track_files.track_id
                join library.local_albums
                  on library.local_albums.id = library.local_tracks.album_id
                where library.local_track_files.private_path = any(%(paths)s::text[])
                order by library.local_track_files.private_path
                """,
                {"paths": list(previous)},
            ).fetchall()

        assert [
            (str(row["title"]), int(row["release_year"]))
            for row in albums
        ] == [
            ("Year Split Album", 2004),
            ("Year Split Album", 2014),
        ]
        assert len({str(row["album_key"]) for row in albums}) == 2
        assert [
            (int(row["release_year"]), str(row["release_date"]))
            for row in albums
        ] == [
            (2004, "2004-07-16"),
            (2014, "2014"),
        ]
        tracks_by_path = {
            str(row["private_path"]): dict(row)
            for row in tracks
        }
        assert int(tracks_by_path[str(selected_path)]["release_year"]) == 2014
        assert tracks_by_path[str(selected_path)]["file_year"] == "2014"
        assert tracks_by_path[str(selected_path)]["file_release_date"] == "2014"
        assert int(tracks_by_path[str(sibling_path)]["release_year"]) == 2004
        assert tracks_by_path[str(sibling_path)]["file_year"] == "2004"
        assert (
            tracks_by_path[str(sibling_path)]["file_release_date"]
            == "2004-07-16"
        )

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_year_edit_preserves_owner_explicit_separate_release_memberships(
    monkeypatch,
    tmp_path,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    music_dir = (tmp_path / "Music").resolve()
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
        "MUSIC_DIR": str(music_dir),
        "APP_NAME": "Album Haven",
    }

    def file_entry(
        path: Path,
        *,
        title: str,
        track_number: int,
        year: int,
    ) -> dict[str, object]:
        return {
            "path": str(path),
            "mtime": 1.0,
            "size": 100,
            "album": "Explicit Separate Album",
            "album_artist": "Explicit Separate Artist",
            "artist": "Explicit Separate Artist",
            "title": title,
            "track_number": track_number,
            "disc_number": 1,
            "duration_seconds": 60,
            "year": year,
            "release_date": str(year),
            "edition": "",
            "album_rating": 0,
            "library_root_id": "explicit-separate-root",
            "library_root_category": "main_library",
            "exception_type": None,
        }

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        from music_app.services.library_roots_postgres import (
            PostgresLibraryRootSettingsStore,
        )
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

        PostgresLibraryRootSettingsStore(config).save_settings(
            {
                "main_library_roots": [
                    {
                        "id": "explicit-separate-root",
                        "path": str(music_dir),
                        "layout_mode": "artist",
                    }
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
            }
        )
        first_path = (
            music_dir
            / "Explicit Separate Artist"
            / "Explicit Separate Album"
            / "01 First.flac"
        )
        second_path = (
            music_dir
            / "Explicit Separate Artist"
            / "Explicit Separate Album"
            / "02 Second.flac"
        )
        previous = {
            str(first_path): file_entry(
                first_path,
                title="First",
                track_number=1,
                year=2004,
            ),
            str(second_path): file_entry(
                second_path,
                title="Second",
                track_number=2,
                year=2014,
            ),
        }
        adapter = PostgresScanCacheAdapter(
            config,
            connect=isolatedPostgres._connect,
        )
        separate_release_key = (
            "explicit separate artist::explicit separate album"
        )
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(
                """
                insert into library.separate_releases (
                  library_id, release_key, metadata
                )
                select
                  library.libraries.id,
                  %(release_key)s,
                  '{"source":"owner"}'::jsonb
                from app.bootstrap_owners
                join library.libraries
                  on library.libraries.owner_account_id =
                     app.bootstrap_owners.account_id
                 and library.libraries.name = 'Local Library'
                 and library.libraries.library_kind = 'local'
                where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                on conflict (library_id, release_key) do nothing
                """,
                {"release_key": separate_release_key},
            )
        adapter.save_snapshot(
            previous,
            "explicit-separate-root",
            1.0,
            separate_release_keys={separate_release_key},
        )

        with isolatedPostgres._connect(setup_url) as connection:
            before_albums = connection.execute(
                """
                select id, album_key, release_year,
                       semantic_identity_discriminator
                from library.local_albums
                where title = 'Explicit Separate Album'
                order by release_year
                """
            ).fetchall()
        assert len(before_albums) == 2
        assert all(
            str(row["semantic_identity_discriminator"] or "")
            == str(row["album_key"])
            for row in before_albums
        )

        updated = {
            **previous,
            str(first_path): {
                **previous[str(first_path)],
                "year": 2014,
                "release_date": "2014",
            },
        }
        adapter.persist_structural_tag_edit(
            changed_paths={str(first_path)},
            previous_file_entries=previous,
            updated_file_entries=updated,
            changed_field_names={"year"},
        )

        with isolatedPostgres._connect(setup_url) as connection:
            marker_count = connection.execute(
                """
                select count(*) as count
                from library.separate_releases
                where release_key = %(release_key)s
                """,
                {"release_key": separate_release_key},
            ).fetchone()["count"]
            albums = connection.execute(
                """
                select id, album_key, release_year,
                       semantic_identity_discriminator
                from library.local_albums
                where title = 'Explicit Separate Album'
                order by id
                """
            ).fetchall()
            memberships = connection.execute(
                """
                select
                  library.local_track_files.private_path,
                  library.local_albums.id as album_id
                from library.local_track_files
                join library.local_tracks
                  on library.local_tracks.id = library.local_track_files.track_id
                join library.local_albums
                  on library.local_albums.id = library.local_tracks.album_id
                where library.local_track_files.private_path = any(%(paths)s::text[])
                order by library.local_track_files.private_path
                """,
                {"paths": list(previous)},
            ).fetchall()

        assert int(marker_count) == 1
        assert len(albums) == 2
        assert {int(row["release_year"]) for row in albums} == {2014}
        edited_album = next(
            row
            for row in albums
            if int(row["id"]) == int(before_albums[0]["id"])
        )
        assert str(edited_album["album_key"]) == str(
            before_albums[0]["album_key"]
        )
        assert all(
            str(row["semantic_identity_discriminator"] or "")
            == str(row["album_key"])
            for row in albums
        )
        assert len({int(row["album_id"]) for row in memberships}) == 2
        assert {
            str(row["private_path"]): int(row["album_id"])
            for row in memberships
        } == {
            str(first_path): int(before_albums[0]["id"]),
            str(second_path): int(before_albums[1]["id"]),
        }

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_year_split_survives_rebuild_from_stored_postgres_file_entries(
    monkeypatch,
    tmp_path,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    music_dir = (tmp_path / "Music").resolve()
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
        "MUSIC_DIR": str(music_dir),
        "APP_NAME": "Album Haven",
    }

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        from music_app.services.library import (
            album_separate_release_key,
            build_albums_from_file_cache,
        )
        from music_app.services.library_roots_postgres import (
            PostgresLibraryRootSettingsStore,
        )
        from music_app.services.rule_state_postgres import RuleStatePostgresAdapter
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

        PostgresLibraryRootSettingsStore(config).save_settings(
            {
                "main_library_roots": [
                    {
                        "id": "year-rebuild-root",
                        "path": str(music_dir),
                        "layout_mode": "artist",
                    }
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
            }
        )
        selected_path = (
            music_dir
            / "Year Rebuild Artist"
            / "Year Rebuild Album"
            / "01 Selected.flac"
        )
        sibling_path = (
            music_dir
            / "Year Rebuild Artist"
            / "Year Rebuild Album"
            / "02 Sibling.flac"
        )

        def file_entry(
            path: Path,
            *,
            title: str,
            track_number: int,
        ) -> dict[str, object]:
            return {
                "path": str(path),
                "mtime": 1.0,
                "size": 100,
                "album": "Year Rebuild Album",
                "album_artist": "Year Rebuild Artist",
                "artist": "Year Rebuild Artist",
                "title": title,
                "track_number": track_number,
                "disc_number": 1,
                "duration_seconds": 60,
                "year": 2004,
                "release_date": "2004-07-16",
                "edition": "",
                "album_rating": 0,
                "library_root_id": "year-rebuild-root",
                "library_root_category": "main_library",
                "exception_type": None,
            }

        previous = {
            str(selected_path): file_entry(
                selected_path,
                title="Selected",
                track_number=1,
            ),
            str(sibling_path): file_entry(
                sibling_path,
                title="Sibling",
                track_number=2,
            ),
        }
        root_identity = "year-rebuild-root-identity"
        adapter = PostgresScanCacheAdapter(
            config,
            connect=isolatedPostgres._connect,
        )
        adapter.save_snapshot(
            previous,
            root_identity,
            1.0,
        )
        updated = {
            **previous,
            str(selected_path): {
                **previous[str(selected_path)],
                "year": 2014,
                "release_date": "2014",
            },
        }
        adapter.persist_structural_tag_edit(
            changed_paths={str(selected_path)},
            previous_file_entries=previous,
            updated_file_entries=updated,
            changed_field_names={"year"},
        )

        stored_file_entries, *_snapshot_metadata = adapter.load_snapshot_strict(
            root_identity,
        )
        stored_separate_release_keys = RuleStatePostgresAdapter(
            config,
            connect=isolatedPostgres._connect,
        ).load_separate_release_keys()
        rebuilt_albums = build_albums_from_file_cache(
            stored_file_entries,
            stored_separate_release_keys,
        )
        rebuilt_year_groups = sorted(
            (
                int(album.year),
                [track.title for track in album.tracks],
            )
            for album in rebuilt_albums
            if album.name == "Year Rebuild Album"
        )

        assert rebuilt_year_groups == [
            (2004, ["Sibling"]),
            (2014, ["Selected"]),
        ]
        assert (
            album_separate_release_key(
                "Year Rebuild Artist",
                "Year Rebuild Album",
                None,
            )
            in stored_separate_release_keys
        )

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_partial_album_split_clones_album_state_and_moves_only_selected_track(
    monkeypatch,
    tmp_path,
):
    from music_app.services import gallery_projection_postgres

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    # The structural save queues a background gallery refresh after commit. Left running, it still
    # read the library while teardown truncated it (DeadlockDetected, CI job 136952138736). The test
    # publishes explicitly through _finish_live_reconciliation, so record the request instead.
    scheduled_gallery_refreshes = []
    monkeypatch.setattr(
        gallery_projection_postgres,
        "_schedule_gallery_projection_refresh",
        lambda *args, **kwargs: scheduled_gallery_refreshes.append(kwargs),
    )
    music_dir = (tmp_path / "Music").resolve()
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
        "MUSIC_DIR": str(music_dir),
        "APP_NAME": "Album Haven",
    }
    cover_path = music_dir / "Split Artist" / "Source Album" / "cover.jpg"

    def file_entry(path: Path, *, title: str, track_number: int) -> dict[str, object]:
        return {
            "path": str(path),
            "mtime": 1.0,
            "size": 100,
            "album": "Source Album",
            "album_artist": "Split Artist",
            "artist": "Split Artist",
            "title": title,
            "track_number": track_number,
            "disc_number": 1,
            "duration_seconds": 60,
            "cover_path": str(cover_path),
            "cover_revision": "split-cover-sha",
            "year": 2026,
            "edition": "Owner Edition",
            "album_rating": 0,
            "library_root_id": "split-root",
            "library_root_category": "main_library",
            "exception_type": None,
        }

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

        PostgresLibraryRootSettingsStore(config).save_settings(
            {
                "main_library_roots": [
                    {
                        "id": "split-root",
                        "path": str(music_dir),
                        "layout_mode": "artist",
                    }
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
            }
        )
        selected_path = music_dir / "Split Artist" / "Source Album" / "01 Selected.flac"
        second_selected_path = music_dir / "Split Artist" / "Source Album" / "02 Second Selected.flac"
        sibling_path = music_dir / "Split Artist" / "Source Album" / "03 Sibling.flac"
        previous = {
            str(selected_path): file_entry(
                selected_path,
                title="Selected",
                track_number=1,
            ),
            str(second_selected_path): file_entry(
                second_selected_path,
                title="Second Selected",
                track_number=2,
            ),
            # The source's remaining track credits a guest, so the source keeps that scan-derived credit
            # when its credits are republished from its retained tracks (f87e48077).
            str(sibling_path): {
                **file_entry(sibling_path, title="Sibling", track_number=3),
                "artist": "Scan Only Guest",
            },
        }
        adapter = PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect)
        adapter.save_snapshot(
            previous,
            "partial-album-split-root",
            1.0,
        )

        with isolatedPostgres._connect(setup_url) as connection:
            source_album = connection.execute(
                """
                update library.local_albums
                   set metadata = metadata || '{"owner_note":"clone this"}'::jsonb
                 where title = 'Source Album'
                returning id, library_id, album_key, cover_path, metadata
                """
            ).fetchone()
            guest_artist_id = connection.execute(
                """
                insert into library.local_artists (
                  library_id, artist_key, name, sort_name
                ) values (
                  %(library_id)s, 'split guest', 'Split Guest', 'Split Guest'
                )
                returning id
                """,
                {"library_id": source_album["library_id"]},
            ).fetchone()["id"]
            connection.execute(
                """
                insert into library.local_album_featured_artists (
                  library_id, album_id, artist_id, featured_kind, metadata
                ) values (
                  %(library_id)s, %(album_id)s, %(artist_id)s,
                  'featured_member', '{"source":"owner"}'::jsonb
                )
                """,
                {
                    "library_id": source_album["library_id"],
                    "album_id": source_album["id"],
                    "artist_id": guest_artist_id,
                },
            )
            connection.execute(
                """
                insert into app.album_ratings (
                  account_id, library_id, album_key, rating, provenance, metadata
                )
                select
                  app.bootstrap_owners.account_id,
                  %(library_id)s,
                  %(album_key)s,
                  8,
                  'user',
                  '{"source":"owner"}'::jsonb
                from app.bootstrap_owners
                where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                """,
                {
                    "library_id": source_album["library_id"],
                    "album_key": source_album["album_key"],
                },
            )
            before_tracks = connection.execute(
                """
                select
                  library.local_track_files.private_path,
                  library.local_tracks.id as track_id,
                  library.local_track_files.id as track_file_id
                from library.local_track_files
                join library.local_tracks
                  on library.local_tracks.id = library.local_track_files.track_id
                where library.local_track_files.private_path = any(%(paths)s::text[])
                """,
                {"paths": list(previous)},
            ).fetchall()
        before_by_path = {
            str(row["private_path"]): dict(row)
            for row in before_tracks
        }
        _finish_live_startup(config)
        updated_selected = {
            **previous[str(selected_path)],
            "album": "Destination Album",
        }

        result = adapter.persist_structural_tag_edit(
            changed_paths={str(selected_path)},
            previous_file_entries=previous,
            updated_file_entries={
                **previous,
                str(selected_path): updated_selected,
            },
            changed_field_names={"album"},
        )
        _finish_live_reconciliation(config)

        assert result["track_rows_updated"] == 1
        assert result["track_file_rows_updated"] == 1
        with isolatedPostgres._connect(setup_url) as connection:
            albums = connection.execute(
                """
                select
                  id, album_key, title, cover_path, metadata
                from library.local_albums
                where title in ('Source Album', 'Destination Album')
                order by title
                """
            ).fetchall()
            tracks = connection.execute(
                """
                select
                  library.local_track_files.private_path,
                  library.local_tracks.id as track_id,
                  library.local_track_files.id as track_file_id,
                  library.local_albums.title as album_title
                from library.local_track_files
                join library.local_tracks
                  on library.local_tracks.id = library.local_track_files.track_id
                join library.local_albums
                  on library.local_albums.id = library.local_tracks.album_id
                where library.local_track_files.private_path = any(%(paths)s::text[])
                order by library.local_track_files.private_path
                """,
                {"paths": list(previous)},
            ).fetchall()
            ratings = connection.execute(
                """
                select library.local_albums.title, app.album_ratings.rating,
                       app.album_ratings.metadata
                from library.local_albums
                join app.album_ratings
                  on app.album_ratings.library_id = library.local_albums.library_id
                 and app.album_ratings.album_key = library.local_albums.album_key
                where library.local_albums.title in ('Source Album', 'Destination Album')
                order by library.local_albums.title
                """
            ).fetchall()
            featured = connection.execute(
                """
                select library.local_albums.title, library.local_artists.name,
                       library.local_album_featured_artists.featured_kind,
                       library.local_album_featured_artists.metadata
                from library.local_album_featured_artists
                join library.local_albums
                  on library.local_albums.id = library.local_album_featured_artists.album_id
                join library.local_artists
                  on library.local_artists.id = library.local_album_featured_artists.artist_id
                where library.local_albums.title in ('Source Album', 'Destination Album')
                  and library.local_artists.name = 'Split Guest'
                order by library.local_albums.title
                """
            ).fetchall()
            scan_only_memberships = connection.execute(
                """
                select album.title, array_agg(credit.featured_kind order by credit.featured_kind) as kinds
                from library.local_album_featured_artists credit
                join library.local_albums album on album.id = credit.album_id
                join library.local_artists artist on artist.id = credit.artist_id
                where artist.artist_key = 'scan only guest'
                group by album.title
                order by album.title
                """
            ).fetchall()

        assert len(albums) == 2
        albums_by_title = {str(row["title"]): dict(row) for row in albums}
        source = albums_by_title["Source Album"]
        destination = albums_by_title["Destination Album"]
        assert source["id"] != destination["id"]
        assert source["cover_path"] == str(cover_path)
        assert destination["cover_path"] == str(cover_path)
        assert source["metadata"]["cover_revision"] == "split-cover-sha"
        assert destination["metadata"]["cover_revision"] == "split-cover-sha"
        # The album state is cloned; only the credits derived from each album's own tracks differ: the
        # guest credited by the source's remaining track stays with the source.
        credit_fields = {"artists", "featured_artists"}
        assert {key: value for key, value in destination["metadata"].items() if key not in credit_fields} == {
            key: value for key, value in source["metadata"].items() if key not in credit_fields}
        assert source["metadata"]["artists"] == ["Split Artist", "Scan Only Guest"]
        assert source["metadata"]["featured_artists"] == ["Scan Only Guest"]
        assert destination["metadata"]["artists"] == ["Split Artist"]
        assert destination["metadata"]["featured_artists"] == []

        tracks_by_path = {str(row["private_path"]): dict(row) for row in tracks}
        assert tracks_by_path[str(selected_path)]["album_title"] == "Destination Album"
        assert tracks_by_path[str(second_selected_path)]["album_title"] == "Source Album"
        assert tracks_by_path[str(sibling_path)]["album_title"] == "Source Album"
        for path in previous:
            assert tracks_by_path[path]["track_id"] == before_by_path[path]["track_id"]
            assert tracks_by_path[path]["track_file_id"] == before_by_path[path]["track_file_id"]

        assert [(row["title"], int(row["rating"])) for row in ratings] == [
            ("Destination Album", 8),
            ("Source Album", 8),
        ]
        assert all(row["metadata"]["source"] == "owner" for row in ratings)
        assert [
            (row["title"], row["name"], row["featured_kind"])
            for row in featured
        ] == [
            ("Destination Album", "Split Guest", "featured_member"),
            ("Source Album", "Split Guest", "featured_member"),
        ]
        assert all(row["metadata"]["source"] == "owner" for row in featured)
        assert [row["title"] for row in scan_only_memberships] == ["Source Album"]

        destination_cover_path = (
            music_dir / "Split Artist" / "Destination Album" / "destination-cover.jpg"
        )
        with isolatedPostgres._connect(setup_url) as connection:
            destination_authority = connection.execute(
                """
                update library.local_albums
                   set cover_path = %(cover_path)s,
                       metadata = metadata || jsonb_build_object(
                         'cover_revision', 'destination-cover-sha',
                         'owner_note', 'destination authority'
                       )
                 where title = 'Destination Album'
                returning id, album_key, cover_path, metadata
                """,
                {"cover_path": str(destination_cover_path)},
            ).fetchone()
            connection.execute(
                """
                update app.album_ratings
                   set rating = 10,
                       metadata = '{"source":"destination"}'::jsonb
                 where library_id = %(library_id)s
                   and album_key = %(album_key)s
                """,
                {
                    "library_id": source_album["library_id"],
                    "album_key": destination_authority["album_key"],
                },
            )
            connection.execute(
                """
                update library.local_album_featured_artists
                   set metadata = '{"source":"destination"}'::jsonb
                  from library.local_albums
                 where library.local_albums.id =
                       library.local_album_featured_artists.album_id
                   and library.local_albums.title = 'Destination Album'
                """
            )

        revision_before_merge = adapter.load_inventory_mutation_revision()
        updated_second_selected = {
            **previous[str(second_selected_path)],
            "album": "Destination Album",
        }
        entries_after_first_split = {
            **previous,
            str(selected_path): updated_selected,
        }
        entries_after_second_move = {
            **entries_after_first_split,
            str(second_selected_path): updated_second_selected,
        }
        adapter.validate_structural_tag_edit(
            changed_paths={str(second_selected_path)},
            previous_file_entries=entries_after_first_split,
            updated_file_entries=entries_after_second_move,
            changed_field_names={"album"},
        )
        merge_result = adapter.persist_structural_tag_edit(
            changed_paths={str(second_selected_path)},
            previous_file_entries=entries_after_first_split,
            updated_file_entries=entries_after_second_move,
            changed_field_names={"album"},
        )
        assert merge_result["track_rows_updated"] == 1
        assert merge_result["track_file_rows_updated"] == 1
        assert adapter.load_inventory_mutation_revision() == revision_before_merge + 1

        with isolatedPostgres._connect(setup_url) as connection:
            final_albums = connection.execute(
                """
                select id, album_key, title, cover_path, metadata
                from library.local_albums
                where title in ('Source Album', 'Destination Album')
                order by title
                """
            ).fetchall()
            final_tracks = connection.execute(
                """
                select
                  library.local_track_files.private_path,
                  library.local_tracks.id as track_id,
                  library.local_track_files.id as track_file_id,
                  library.local_albums.title as album_title
                from library.local_track_files
                join library.local_tracks
                  on library.local_tracks.id = library.local_track_files.track_id
                join library.local_albums
                  on library.local_albums.id = library.local_tracks.album_id
                where library.local_track_files.private_path = any(%(paths)s::text[])
                order by library.local_track_files.private_path
                """,
                {"paths": list(previous)},
            ).fetchall()
            final_ratings = connection.execute(
                """
                select library.local_albums.title, app.album_ratings.rating,
                       app.album_ratings.metadata
                from library.local_albums
                join app.album_ratings
                  on app.album_ratings.library_id = library.local_albums.library_id
                 and app.album_ratings.album_key = library.local_albums.album_key
                where library.local_albums.title in ('Source Album', 'Destination Album')
                order by library.local_albums.title
                """
            ).fetchall()
            final_featured = connection.execute(
                """
                select library.local_albums.title,
                       library.local_album_featured_artists.metadata
                from library.local_album_featured_artists
                join library.local_albums
                  on library.local_albums.id = library.local_album_featured_artists.album_id
                join library.local_artists
                  on library.local_artists.id = library.local_album_featured_artists.artist_id
                where library.local_albums.title in ('Source Album', 'Destination Album')
                  and library.local_artists.name = 'Split Guest'
                order by library.local_albums.title
                """
            ).fetchall()

        final_albums_by_title = {
            str(row["title"]): dict(row)
            for row in final_albums
        }
        final_destination = final_albums_by_title["Destination Album"]
        assert final_destination["id"] == destination_authority["id"]
        assert final_destination["album_key"] == destination_authority["album_key"]
        assert final_destination["cover_path"] == str(destination_cover_path)
        assert final_destination["metadata"]["cover_revision"] == "destination-cover-sha"
        assert final_destination["metadata"]["owner_note"] == "destination authority"

        final_tracks_by_path = {
            str(row["private_path"]): dict(row)
            for row in final_tracks
        }
        assert final_tracks_by_path[str(selected_path)]["album_title"] == "Destination Album"
        assert final_tracks_by_path[str(second_selected_path)]["album_title"] == "Destination Album"
        assert final_tracks_by_path[str(sibling_path)]["album_title"] == "Source Album"
        for path in previous:
            assert final_tracks_by_path[path]["track_id"] == before_by_path[path]["track_id"]
            assert final_tracks_by_path[path]["track_file_id"] == before_by_path[path]["track_file_id"]

        assert [(row["title"], int(row["rating"])) for row in final_ratings] == [
            ("Destination Album", 10),
            ("Source Album", 8),
        ]
        assert [row["metadata"]["source"] for row in final_ratings] == [
            "destination",
            "owner",
        ]
        assert [row["metadata"]["source"] for row in final_featured] == [
            "destination",
            "owner",
        ]
        assert scheduled_gallery_refreshes, "Each structural save must still request its gallery refresh."

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_album_splits_with_newer_file_years_restore_into_existing_semantic_album(
    monkeypatch,
    tmp_path,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    music_dir = (tmp_path / "Music").resolve()
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
        "MUSIC_DIR": str(music_dir),
        "APP_NAME": "Album Haven",
    }
    source_album = "Студийные записи"
    touched_track_numbers = frozenset({1, 2, 3, 4})
    yearless_track_numbers = frozenset({9, 10, 11, 16})

    def file_entry(track_number: int) -> dict[str, object]:
        path = (
            music_dir
            / "ДДТ"
            / source_album
            / f"{track_number:02d} Studio Track {track_number}.flac"
        )
        year = (
            1990
            if track_number in touched_track_numbers
            else None
            if track_number in yearless_track_numbers
            else 1988
        )
        return {
            "path": str(path),
            "mtime": 1.0,
            "size": 100,
            "album": source_album,
            "album_artist": "ДДТ",
            "artist": "ДДТ",
            "title": f"Studio Track {track_number}",
            "track_number": track_number,
            "disc_number": 1,
            "duration_seconds": 60,
            "year": year,
            "edition": "",
            "album_rating": 0,
            "library_root_id": "mixed-year-restore-root",
            "library_root_category": "main_library",
            "exception_type": None,
        }

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        from music_app.services.library import album_separate_release_key
        from music_app.services.library_roots_postgres import (
            PostgresLibraryRootSettingsStore,
        )
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

        PostgresLibraryRootSettingsStore(config).save_settings(
            {
                "main_library_roots": [
                    {
                        "id": "mixed-year-restore-root",
                        "path": str(music_dir),
                        "layout_mode": "artist",
                    }
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
            }
        )
        current_entries = {
            str(entry["path"]): entry
            for entry in (file_entry(track_number) for track_number in range(1, 17))
        }
        original_entries = {
            path: dict(entry)
            for path, entry in current_entries.items()
        }
        touched_paths = {
            track_number: next(
                path
                for path, entry in current_entries.items()
                if entry["track_number"] == track_number
            )
            for track_number in touched_track_numbers
        }
        adapter = PostgresScanCacheAdapter(
            config,
            connect=isolatedPostgres._connect,
        )
        adapter.save_snapshot(
            current_entries,
            "mixed-year-restore-root-identity",
            1.0,
        )
        _finish_live_startup(config)

        derived_destination_key = album_separate_release_key(
            "ДДТ",
            source_album,
            None,
        )
        stored_original_key = f"{derived_destination_key}::canonical-artist"
        with isolatedPostgres._connect(setup_url) as connection:
            original_before = connection.execute(
                """
                update library.local_albums
                   set album_key = %(stored_album_key)s,
                       release_year = %(persisted_release_year)s
                 where title = %(source_album)s
                returning id, album_key, release_year
                """,
                {
                    "persisted_release_year": 1988,
                    "source_album": source_album,
                    "stored_album_key": stored_original_key,
                },
            ).fetchone()

        assert int(original_before["release_year"]) == 1988
        assert str(original_before["album_key"]) == stored_original_key
        assert stored_original_key != derived_destination_key

        for suffix, track_number in zip(range(2, 6), range(1, 5), strict=True):
            selected_path = touched_paths[track_number]
            previous_entries = {
                path: dict(entry)
                for path, entry in current_entries.items()
            }
            current_entries[selected_path] = {
                **current_entries[selected_path],
                "album": f"Ремиксы{suffix}",
            }
            split_result = adapter.persist_structural_tag_edit(
                changed_paths={selected_path},
                previous_file_entries=previous_entries,
                updated_file_entries=current_entries,
                changed_field_names={"album"},
            )
            _finish_live_reconciliation(config)
            assert split_result["track_rows_updated"] == 1
            assert split_result["track_file_rows_updated"] == 1
            watcher_result = adapter.persist_targeted_inventory_mutation(
                root_id="mixed-year-restore-root",
                active_file_entries=current_entries,
            )
            assert watcher_result["inventory_mutation_revision"] >= 1

        with isolatedPostgres._connect(setup_url) as connection:
            split_rows = connection.execute(
                """
                select
                  library.local_albums.id,
                  library.local_albums.album_key,
                  library.local_albums.title,
                  library.local_albums.release_year,
                  count(library.local_tracks.id) as track_count
                from library.local_albums
                left join library.local_tracks
                  on library.local_tracks.album_id = library.local_albums.id
                where library.local_albums.title = %(source_album)s
                   or library.local_albums.title like 'Ремиксы%%'
                group by library.local_albums.id
                order by library.local_albums.title
                """,
                {"source_album": source_album},
            ).fetchall()
            touched_file_rows = connection.execute(
                """
                select
                  library.local_track_files.private_path,
                  library.local_tracks.id as track_id,
                  library.local_track_files.id as track_file_id,
                  library.local_tracks.album_id,
                  library.local_track_files.metadata #>>
                    '{scan_cache,file_entry,year}' as file_year
                from library.local_track_files
                join library.local_tracks
                  on library.local_tracks.id = library.local_track_files.track_id
                where library.local_track_files.private_path = any(%(paths)s)
                order by library.local_track_files.private_path
                """,
                {"paths": list(touched_paths.values())},
            ).fetchall()

        split_by_title = {
            str(row["title"]): dict(row)
            for row in split_rows
        }
        assert int(split_by_title[source_album]["id"]) == int(original_before["id"])
        assert str(split_by_title[source_album]["album_key"]) == stored_original_key
        assert int(split_by_title[source_album]["release_year"]) == 1988
        assert int(split_by_title[source_album]["track_count"]) == 12
        for suffix in range(2, 6):
            split_album = split_by_title[f"Ремиксы{suffix}"]
            assert int(split_album["release_year"]) == 1988
            assert int(split_album["track_count"]) == 1
        touched_before_restore = {
            str(row["private_path"]): dict(row)
            for row in touched_file_rows
        }
        assert {
            row["file_year"]
            for row in touched_before_restore.values()
        } == {"1990"}

        for suffix, track_number in zip(range(2, 6), range(1, 5), strict=True):
            selected_path = touched_paths[track_number]
            previous_entries = {
                path: dict(entry)
                for path, entry in current_entries.items()
            }
            current_entries[selected_path] = {
                **current_entries[selected_path],
                "album": source_album,
            }
            adapter.validate_structural_tag_edit(
                changed_paths={selected_path},
                previous_file_entries=previous_entries,
                updated_file_entries=current_entries,
                changed_field_names={"album"},
            )
            restore_result = adapter.persist_structural_tag_edit(
                changed_paths={selected_path},
                previous_file_entries=previous_entries,
                updated_file_entries=current_entries,
                changed_field_names={"album"},
            )
            _finish_live_reconciliation(config)
            assert restore_result["track_rows_updated"] == 1
            assert restore_result["track_file_rows_updated"] == 1

        with isolatedPostgres._connect(setup_url) as connection:
            original_after = connection.execute(
                """
                select
                  library.local_albums.id,
                  library.local_albums.album_key,
                  library.local_albums.release_year,
                  count(library.local_tracks.id) as track_count
                from library.local_albums
                left join library.local_tracks
                  on library.local_tracks.album_id = library.local_albums.id
                where library.local_albums.artist_id = (
                    select artist_id
                    from library.local_albums
                    where id = %(original_album_id)s
                )
                  and lower(btrim(library.local_albums.title)) =
                    lower(btrim(%(source_album)s))
                  and library.local_albums.release_year = 1988
                group by library.local_albums.id
                order by library.local_albums.id
                """,
                {
                    "original_album_id": original_before["id"],
                    "source_album": source_album,
                },
            ).fetchall()
            touched_after = connection.execute(
                """
                select
                  library.local_track_files.private_path,
                  library.local_tracks.id as track_id,
                  library.local_track_files.id as track_file_id,
                  library.local_tracks.album_id,
                  library.local_track_files.metadata #>>
                    '{scan_cache,file_entry,year}' as file_year
                from library.local_track_files
                join library.local_tracks
                  on library.local_tracks.id = library.local_track_files.track_id
                where library.local_track_files.private_path = any(%(paths)s)
                order by library.local_track_files.private_path
                """,
                {"paths": list(touched_paths.values())},
            ).fetchall()

        assert len(original_after) == 1
        assert int(original_after[0]["id"]) == int(original_before["id"])
        assert str(original_after[0]["album_key"]) == stored_original_key
        assert int(original_after[0]["track_count"]) == 16
        for row in touched_after:
            selected_path = str(row["private_path"])
            before_row = touched_before_restore[selected_path]
            assert int(row["album_id"]) == int(original_before["id"])
            assert int(row["track_id"]) == int(before_row["track_id"])
            assert int(row["track_file_id"]) == int(before_row["track_file_id"])
            assert row["file_year"] == "1990"
            assert current_entries[selected_path] == original_entries[selected_path]

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_album_exclusion_persistence_preserves_durable_album_key_across_replacement(
    monkeypatch,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    durable_album_key = "split artist::split release"
    projected_album_key = f"{durable_album_key}::year::1988"
    album_rule_key = (
        f"{projected_album_key}::problem-album::missing-cover-art"
    )
    later_file_rule_key = (
        "C:/Music/Split Artist/Split Release/01.flac"
        "::problem-file::missing-year"
    )

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        from music_app.services.rule_state_postgres import RuleStatePostgresAdapter

        adapter = RuleStatePostgresAdapter(
            {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url},
            connect=isolatedPostgres._connect,
        )
        adapter.save_ignored_repair_keys(
            {album_rule_key},
            album_keys_by_repair_key={album_rule_key: durable_album_key},
        )
        adapter.save_ignored_repair_keys(
            {album_rule_key, later_file_rule_key},
        )

        with isolatedPostgres._connect(runtime_url) as connection:
            stored_row = connection.execute(
                """
                select repair_key, metadata ->> 'album_key' as album_key
                from library.ignored_repairs
                where repair_key = %(repair_key)s
                """,
                {"repair_key": album_rule_key},
            ).fetchone()

        assert stored_row is not None
        assert str(stored_row["repair_key"]) == album_rule_key
        assert str(stored_row["album_key"]) == durable_album_key

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_utility_rules_sql_joins_the_separately_stored_durable_album_key(
    monkeypatch,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    literal_durable_key = "delimiter artist::literal release::year::2026"
    literal_prefix_decoy_key = "delimiter artist::literal release"
    split_durable_key = "split artist::split release"
    split_projected_key = f"{split_durable_key}::year::1988"
    literal_rule_key = (
        f"{literal_durable_key}::problem-album::missing-cover-art"
    )
    split_rule_key = (
        f"{split_projected_key}::problem-album::missing-cover-art"
    )

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(
                """
                with bootstrap_context as (
                  select library.libraries.id as library_id
                  from app.bootstrap_owners
                  join library.libraries
                    on library.libraries.owner_account_id =
                       app.bootstrap_owners.account_id
                  where app.bootstrap_owners.owner_key =
                        'local-bootstrap-owner'
                ),
                inserted_artist as (
                  insert into library.local_artists (
                    library_id, artist_key, name, sort_name
                  )
                  select
                    bootstrap_context.library_id,
                    'album exclusion identity artist',
                    'Album Exclusion Identity Artist',
                    'Album Exclusion Identity Artist'
                  from bootstrap_context
                  returning library_id, id
                )
                insert into library.local_albums (
                  library_id, artist_id, album_key, title,
                  release_year, metadata
                )
                select
                  inserted_artist.library_id,
                  inserted_artist.id,
                  album_seed.album_key,
                  album_seed.title,
                  album_seed.release_year,
                  jsonb_build_object(
                    'album_artist', 'Album Exclusion Identity Artist'
                  )
                from inserted_artist
                cross join (
                  values
                    (%(literal_durable_key)s, 'Literal Year-Key Album', 2026),
                    (%(literal_prefix_decoy_key)s, 'Wrong Prefix Album', 2026),
                    (%(split_durable_key)s, 'Split Durable Album', 1988),
                    (%(split_projected_key)s, 'Projected Identity Decoy', 1988)
                ) as album_seed(album_key, title, release_year)
                """,
                {
                    "literal_durable_key": literal_durable_key,
                    "literal_prefix_decoy_key": literal_prefix_decoy_key,
                    "split_durable_key": split_durable_key,
                    "split_projected_key": split_projected_key,
                },
            )
            connection.execute(
                """
                with bootstrap_context as (
                  select library.libraries.id as library_id
                  from app.bootstrap_owners
                  join library.libraries
                    on library.libraries.owner_account_id =
                       app.bootstrap_owners.account_id
                  where app.bootstrap_owners.owner_key =
                        'local-bootstrap-owner'
                )
                insert into library.ignored_repairs (
                  library_id, repair_key, metadata
                )
                select
                  bootstrap_context.library_id,
                  repair_seed.repair_key,
                  jsonb_build_object(
                    'source', 'isolated_postgres_regression',
                    'album_key', repair_seed.durable_album_key
                  )
                from bootstrap_context
                cross join (
                  values
                    (%(literal_rule_key)s, %(literal_durable_key)s),
                    (%(split_rule_key)s, %(split_durable_key)s)
                ) as repair_seed(repair_key, durable_album_key)
                """,
                {
                    "literal_rule_key": literal_rule_key,
                    "literal_durable_key": literal_durable_key,
                    "split_rule_key": split_rule_key,
                    "split_durable_key": split_durable_key,
                },
            )
            stored_transports = connection.execute(
                """
                select repair_key, metadata ->> 'album_key' as album_key
                from library.ignored_repairs
                where repair_key = any(%(repair_keys)s::text[])
                order by repair_key
                """,
                {"repair_keys": [literal_rule_key, split_rule_key]},
            ).fetchall()

        assert {
            str(row["repair_key"]): str(row["album_key"])
            for row in stored_transports
        } == {
            literal_rule_key: literal_durable_key,
            split_rule_key: split_durable_key,
        }

        from music_app.services.library_browse_postgres import (
            _utility_rules_params,
            _utility_rules_projection_payload,
            _utility_rules_sql,
        )

        with isolatedPostgres._connect(runtime_url) as connection:
            isolatedPostgres._assert_connected_role(
                connection,
                isolatedPostgres.RUNTIME_ROLE,
            )
            rows = list(connection.execute(_utility_rules_sql(), _utility_rules_params()).fetchall())

        repair_rows = [
            row for row in rows if str(row["row_kind"]) == "problem_ignore"
        ]
        assert len(repair_rows) == 2
        assert {
            str(row["ignored_repair_key"]): str(row["album_key"])
            for row in repair_rows
        } == {
            literal_rule_key: literal_durable_key,
            split_rule_key: split_durable_key,
        }

        payload = _utility_rules_projection_payload(rows)
        problem_rule = next(
            rule for rule in payload["rules"] if rule["key"] == "problem-ignores"
        )
        album_items = list(problem_rule["album_items"])

        assert len(album_items) == 2
        assert {
            str(item["row_key"]): str(item["album"])
            for item in album_items
        } == {
            literal_rule_key: "Literal Year-Key Album",
            split_rule_key: "Split Durable Album",
        }
        assert {str(item["row_key"]) for item in album_items} == {
            literal_rule_key,
            split_rule_key,
        }

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_phase6_browse_queries_use_bounded_production_plans_and_search_indexes(
    monkeypatch,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)

    migration_sql = (
        Path(__file__).resolve().parents[2]
        / "migrations"
        / "postgres"
        / "0024_add_library_search_trigram_indexes.sql"
    ).read_text(encoding="utf-8")
    index_names = {
        "local_albums_normalized_title_trgm_idx",
        "local_artists_normalized_name_trgm_idx",
        "local_albums_normalized_credited_artist_trgm_idx",
        "local_tracks_normalized_title_trgm_idx",
        "local_track_files_normalized_basename_trgm_idx",
        "local_track_files_normalized_stem_trgm_idx",
    }
    cleanup_complete = False
    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            for index_name in sorted(index_names):
                connection.execute(f"drop index if exists library.{index_name}")

            library_id = int(
                connection.execute(
                    "select id from library.libraries where name = 'Local Library'"
                ).fetchone()["id"]
            )
            artist_id = int(
                connection.execute(
                    """
                    insert into library.local_artists (library_id, artist_key, name, sort_name)
                    values (%s, 'joseph search probe', 'Joseph Search Probe', 'Joseph Search Probe')
                    returning id
                    """,
                    (library_id,),
                ).fetchone()["id"]
            )
            album_id = int(
                connection.execute(
                    """
                    insert into library.local_albums (
                      library_id, artist_id, album_key, title, metadata
                    ) values (
                      %s, %s, 'joseph-search-probe', 'Joseph Search Album',
                      '{"album_artist":"Joseph Search Credit"}'::jsonb
                    )
                    returning id
                    """,
                    (library_id, artist_id),
                ).fetchone()["id"]
            )
            connection.execute(
                """
                insert into library.local_album_featured_artists (
                  library_id, album_id, artist_id, featured_kind
                ) values (%s, %s, %s, 'owner')
                """,
                (library_id, album_id, artist_id),
            )
            track_id = int(
                connection.execute(
                    """
                insert into library.local_tracks (
                  library_id, album_id, artist_id, track_key, title, track_number,
                  duration_seconds
                ) values (
                  %s, %s, %s, 'joseph-search-track', 'Joseph Search Track', null, 245
                )
                returning id
                """,
                    (library_id, album_id, artist_id),
                ).fetchone()["id"]
            )
            connection.execute(
                """
                insert into library.local_track_files (track_id, private_path, metadata)
                values (%s, 'C:\\Music\\Joseph Search File.mp3', '{}'::jsonb)
                """,
                (track_id,),
            )
            connection.execute(
                """
                insert into library.local_track_files (track_id, private_path, metadata)
                values (%s, 'C:\\Music\\Joseph Search File Duplicate.mp3', '{}'::jsonb)
                """,
                (track_id,),
            )
            featured_artist_id = int(
                connection.execute(
                    """
                    insert into library.local_artists (library_id, artist_key, name, sort_name)
                    values (%s, 'plain featured artist', 'Plain Featured Artist', 'Plain Featured Artist')
                    returning id
                    """,
                    (library_id,),
                ).fetchone()["id"]
            )
            connection.execute(
                """
                insert into library.local_album_featured_artists (
                  library_id, album_id, artist_id, featured_kind
                ) values (%s, %s, %s, 'featured_member')
                """,
                (library_id, album_id, featured_artist_id),
            )
            connection.execute(
                """
                insert into library.local_artists (
                  library_id, artist_key, name, sort_name
                )
                select
                  %s,
                  format('scale artist %%s', artist_index),
                  format('Scale Artist %%s', artist_index),
                  format('Scale Artist %%s', artist_index)
                from generate_series(0, 39) as artist_index
                """,
                (library_id,),
            )
            connection.execute(
                """
                insert into library.local_albums (
                  library_id, artist_id, album_key, title, release_year, metadata
                )
                select
                  %s,
                  artists.id,
                  format('scale-album-%%s-%%s', artist_index, album_index),
                  format('Scale Album %%s-%%s', artist_index, album_index),
                  2000 + album_index,
                  jsonb_build_object('album_artist', artists.name)
                from generate_series(0, 39) as artist_index
                cross join generate_series(0, 9) as album_index
                join library.local_artists as artists
                  on artists.library_id = %s
                 and artists.artist_key = format('scale artist %%s', artist_index)
                """,
                (library_id, library_id),
            )
            connection.execute(
                """
                insert into library.local_album_featured_artists (
                  library_id, album_id, artist_id, featured_kind
                )
                select
                  albums.library_id,
                  albums.id,
                  albums.artist_id,
                  'owner'
                from library.local_albums as albums
                where albums.library_id = %s
                  and albums.album_key like 'scale-album-%%'
                """,
                (library_id,),
            )
            connection.execute(
                """
                insert into library.local_tracks (
                  library_id, album_id, artist_id, track_key, title, track_number,
                  duration_seconds
                )
                select
                  albums.library_id,
                  albums.id,
                  albums.artist_id,
                  format('%%s-track-%%s', albums.album_key, track_index),
                  format('Scale Track %%s', track_index),
                  track_index,
                  180 + track_index
                from library.local_albums as albums
                cross join generate_series(1, 18) as track_index
                where albums.library_id = %s
                  and albums.album_key like 'scale-album-%%'
                """,
                (library_id,),
            )
            connection.execute(
                """
                insert into library.local_track_files (track_id, private_path, metadata)
                select
                  tracks.id,
                  format('C:\\Music\\Scale\\%%s\\%%s.mp3', tracks.album_id, tracks.track_key),
                  '{}'::jsonb
                from library.local_tracks as tracks
                where tracks.library_id = %s
                  and tracks.track_key like 'scale-album-%%'
                """,
                (library_id,),
            )
            root_id = int(
                connection.execute(
                    """
                    insert into library.library_roots (
                      library_id, root_path, root_kind, is_active, metadata
                    ) values (
                      %s, 'C:\\Music', 'main_library', true,
                      '{"root_id":"phase6-query-plan-root"}'::jsonb
                    )
                    returning id
                    """,
                    (library_id,),
                ).fetchone()["id"]
            )
            connection.execute(
                """
                insert into library.local_tracks (
                  library_id, artist_id, track_key, title, track_number, duration_seconds,
                  metadata
                )
                select
                  %s,
                  %s,
                  format('non-album-track-%%s', track_index),
                  format('Non Album Track %%s', track_index),
                  track_index,
                  180 + (track_index %% 60),
                  jsonb_build_object(
                    'album', '',
                    'album_artist', 'Joseph Search Probe'
                  )
                from generate_series(1, 1200) as track_index
                """,
                (library_id, artist_id),
            )
            connection.execute(
                """
                insert into library.local_track_files (
                  track_id, library_root_id, private_path, metadata
                )
                select
                  tracks.id,
                  %s,
                  format('C:\\Music\\Singles\\%%s.mp3', tracks.track_key),
                  jsonb_build_object(
                    'library_root_category', 'main_library',
                    'scan_cache', jsonb_build_object(
                      'stale', false,
                      'file_entry', jsonb_build_object(
                        'album', '',
                        'album_artist', 'Joseph Search Probe',
                        'artist', 'Joseph Search Probe',
                        'title', tracks.title,
                        'track_number', tracks.track_number::text,
                        'library_root_category', 'main_library'
                      )
                    )
                  )
                from library.local_tracks as tracks
                where tracks.library_id = %s
                  and tracks.track_key like 'non-album-track-%%'
                """,
                (root_id, library_id),
            )
            precedence_rows = connection.execute(
                """
                select
                  tracks.id as track_id,
                  tracks.track_key,
                  track_files.private_path
                from library.local_tracks as tracks
                join library.local_track_files as track_files
                  on track_files.track_id = tracks.id
                where tracks.library_id = %s
                  and tracks.track_key in ('non-album-track-1199', 'non-album-track-1200')
                order by tracks.track_key
                """,
                (library_id,),
            ).fetchall()
            assert [row["track_key"] for row in precedence_rows] == [
                "non-album-track-1199",
                "non-album-track-1200",
            ]
            tie_track_id = int(precedence_rows[0]["track_id"])
            tie_private_path = str(precedence_rows[0]["private_path"])
            path_track_id = int(precedence_rows[1]["track_id"])
            path_private_path = str(precedence_rows[1]["private_path"])

            connection.execute(
                """
                insert into library.exception_overrides (
                  library_id, track_id, track_key, override_payload, updated_at
                ) values (
                  %s, %s, 'track-id-older-1199',
                  '{"exception_type":"Track ID older","winner":"no"}'::jsonb,
                  '2026-07-15 10:00:00+00'
                )
                """,
                (library_id, tie_track_id),
            )
            connection.execute(
                """
                insert into library.exception_overrides (
                  library_id, track_id, track_key, override_payload, updated_at
                ) values (
                  %s, %s, 'track-id-newer-first-1199',
                  '{"exception_type":"Track ID newer first","winner":"no"}'::jsonb,
                  '2026-07-15 11:00:00+00'
                )
                """,
                (library_id, tie_track_id),
            )
            tie_winner_id = int(
                connection.execute(
                    """
                    insert into library.exception_overrides (
                      library_id, track_id, track_key, override_payload, updated_at
                    ) values (
                      %s, %s, 'track-id-newer-id-winner-1199',
                      '{"exception_type":"Track ID newest ID winner","winner":"tie_id"}'::jsonb,
                      '2026-07-15 11:00:00+00'
                    )
                    returning id
                    """,
                    (library_id, tie_track_id),
                ).fetchone()["id"]
            )
            connection.execute(
                """
                insert into library.exception_overrides (
                  library_id, track_id, track_key, override_payload, updated_at
                ) values (
                  %s, %s, 'track-id-newest-1200',
                  '{"exception_type":"Track ID newest","winner":"no"}'::jsonb,
                  '2026-07-15 12:00:00+00'
                )
                """,
                (library_id, path_track_id),
            )
            path_winner_id = int(
                connection.execute(
                    """
                    insert into library.exception_overrides (
                      library_id, track_id, track_key, override_payload, updated_at
                    ) values (
                      %s, %s, %s,
                      '{"exception_type":"Path priority winner","winner":"path"}'::jsonb,
                      '2026-07-15 09:00:00+00'
                    )
                    returning id
                    """,
                    (library_id, path_track_id, path_private_path),
                ).fetchone()["id"]
            )
            connection.execute(
                """
                update library.local_albums
                   set cover_path = format('C:\\Covers\\%%s.jpg', album_key)
                 where library_id = %s
                """,
                (library_id,),
            )
            connection.execute(
                """
                update library.local_track_files as track_files
                   set library_root_id = %s,
                       metadata = track_files.metadata || jsonb_build_object(
                         'library_root_category', 'main_library',
                         'scan_cache', jsonb_build_object(
                           'stale', false,
                           'file_entry', jsonb_build_object(
                             'album', albums.title,
                             'album_artist', artists.name,
                             'artist', artists.name,
                             'title', tracks.title,
                             'year', albums.release_year::text,
                             'track_number', tracks.track_number::text,
                             'cover_path', albums.cover_path,
                             'library_root_category', 'main_library'
                           )
                         )
                       )
                  from library.local_tracks as tracks
                  join library.local_albums as albums
                    on albums.id = tracks.album_id
                   and albums.library_id = tracks.library_id
                  join library.local_artists as artists
                    on artists.id = albums.artist_id
                 where track_files.track_id = tracks.id
                   and tracks.library_id = %s
                """,
                (root_id, library_id),
            )
            connection.execute(
                """
                insert into library.ignored_versions (library_id, version_key)
                values (%s, 'scale-album-0-0')
                """,
                (library_id,),
            )
            connection.execute(
                """
                insert into library.ignored_repairs (library_id, repair_key)
                values (%s, 'C:\\Music\\Joseph Search File.mp3::metadata')
                """,
                (library_id,),
            )
            connection.execute("analyze library.local_artists")
            connection.execute("analyze library.local_albums")
            connection.execute("analyze library.local_tracks")
            connection.execute("analyze library.local_track_files")
            connection.execute("analyze library.local_album_featured_artists")
            connection.execute("analyze library.exception_overrides")
            connection.execute("analyze library.ignored_versions")
            connection.execute("analyze library.ignored_repairs")

            from music_app.services.library_browse_postgres import (
                MOJIBAKE_CANDIDATE_PATTERN,
                MOJIBAKE_ENCODING_CANDIDATE_CHARS,
                _album_detail_sql,
                _problematic_album_projection_payloads,
                _problematic_album_summary_payload,
                _problematic_files_sql,
                _root_gallery_page_rows_sql,
                _root_sidebar_params,
                _search_preview_sql,
                _selected_artist_sql,
                _utility_rules_params,
                _utility_rules_sql,
            )
            from music_app.services.library_inventory_postgres import (
                _non_album_candidates_sql,
            )

            precedence_params = {
                "track_ids": [tie_track_id, path_track_id],
                "track_id_count": 2,
                "private_paths": [tie_private_path, path_private_path],
                "private_path_count": 2,
                "limit": 10,
            }
            precedence_candidates = connection.execute(
                _non_album_candidates_sql(),
                precedence_params,
            ).fetchall()
            assert [row["track_key"] for row in precedence_candidates] == [
                "non-album-track-1199",
                "non-album-track-1200",
            ]
            assert [row["track_file_id"] for row in precedence_candidates] == list(
                dict.fromkeys(row["track_file_id"] for row in precedence_candidates)
            )
            assert len(precedence_candidates) == 2
            tie_winner, path_winner = precedence_candidates
            assert tie_winner["exception_override_id"] == tie_winner_id
            assert tie_winner["exception_override_track_key"] == "track-id-newer-id-winner-1199"
            assert tie_winner["exception_override_payload"] == {
                "exception_type": "Track ID newest ID winner",
                "winner": "tie_id",
            }
            assert tie_winner["exception_type"] == "Track ID newest ID winner"
            assert path_winner["exception_override_id"] == path_winner_id
            assert path_winner["exception_override_track_key"] == path_private_path
            assert path_winner["exception_override_payload"] == {
                "exception_type": "Path priority winner",
                "winner": "path",
            }
            assert path_winner["exception_type"] == "Path priority winner"
            assert connection.execute(
                _non_album_candidates_sql(),
                {**precedence_params, "limit": 1},
            ).fetchall() == [tie_winner]

            production_params = {
                "query_like": "%joseph%",
                "query_latin_like": "%joseph%",
                "category_count": 0,
                "visible_categories": [],
                "include_missing": True,
                "search_artist_keys": ["joseph search probe"],
            }
            search_before_plan = connection.execute(
                "explain (analyze, buffers, format json) " + _search_preview_sql(),
                production_params,
            ).fetchone()["QUERY PLAN"]
            assert int(search_before_plan[0]["Plan"]["Actual Rows"]) == 1

            connection.execute(migration_sql)
            connection.execute(migration_sql)
            connection.execute("analyze library.local_artists")
            connection.execute("analyze library.local_albums")
            connection.execute("analyze library.local_tracks")
            connection.execute("analyze library.local_track_files")

            browse_params = _root_sidebar_params(
                {"visible_library_categories": ["main_library", "hoard", "new_arrivals"]}
            )
            # The root page's album rows, as the route reads them: one page of albums by key.
            page_params = {**browse_params, "gallery_album_ids": [row["id"] for row in connection.execute(
                "select id from library.local_albums order by id limit 50").fetchall()]}
            plan_specs = {
                "root_browse": (
                    _root_gallery_page_rows_sql(),
                    page_params,
                    len(connection.execute(_root_gallery_page_rows_sql(), page_params).fetchall()),
                    250.0,
                ),
                "selected_artist": (
                    _selected_artist_sql(),
                    {"artist_keys": ["scale artist 0"], **browse_params},
                    180,
                    750.0,
                ),
                "normalized_search": (_search_preview_sql(), production_params, 1, 250.0),
                "problematic_files": (
                    _problematic_files_sql(candidate_summary=True),
                    {
                        "mojibake_candidate_pattern": MOJIBAKE_CANDIDATE_PATTERN,
                        "encoding_candidate_chars": MOJIBAKE_ENCODING_CANDIDATE_CHARS,
                    },
                    2,
                    1500.0,
                ),
                "utility_rules": (_utility_rules_sql(), _utility_rules_params(), 2, 250.0),
                "non_album_reads": (
                    _non_album_candidates_sql(),
                    {
                        "track_ids": [],
                        "track_id_count": 0,
                        "private_paths": [],
                        "private_path_count": 0,
                        "limit": 1000,
                    },
                    1000,
                    750.0,
                ),
                "cover_path_lookup": (
                    _album_detail_sql(),
                    {"album_key": "joseph-search-probe"},
                    2,
                    250.0,
                ),
            }
            plan_evidence: dict[str, dict[str, object]] = {
                "normalized_search_before_0024": _phase6_plan_evidence(search_before_plan),
            }
            for surface, (sql, params, expected_rows, execution_ceiling_ms) in plan_specs.items():
                plan = connection.execute(
                    "explain (analyze, buffers, format json) " + sql,
                    params,
                ).fetchone()["QUERY PLAN"]
                evidence = _phase6_plan_evidence(plan)
                if (
                    evidence["actual_rows"] != expected_rows
                    or evidence["execution_ms"] >= execution_ceiling_ms
                    or evidence["external_sorts"] != 0
                ):
                    print("PHASE6_FAILED_QUERY_PLAN=" + json.dumps({
                        "surface": surface,
                        "expected_rows": expected_rows,
                        "execution_ceiling_ms": execution_ceiling_ms,
                        "evidence": evidence,
                        "plan": plan,
                    }, sort_keys=True))
                assert evidence["actual_rows"] == expected_rows
                assert evidence["execution_ms"] < execution_ceiling_ms, (surface, evidence)
                assert evidence["external_sorts"] == 0
                plan_evidence[surface] = evidence

            candidate_params = {
                "mojibake_candidate_pattern": MOJIBAKE_CANDIDATE_PATTERN,
                "encoding_candidate_chars": MOJIBAKE_ENCODING_CANDIDATE_CHARS,
            }
            candidate_rows = connection.execute(
                _problematic_files_sql(candidate_summary=True),
                candidate_params,
            ).fetchall()
            full_rows = connection.execute(
                _problematic_files_sql(candidate_summary=False),
                {"album_key": None},
            ).fetchall()

            def projected_summaries(rows):
                return {
                    summary["key"]: {
                        "problem_reasons": summary["problem_reasons"],
                        "track_count": summary["track_count"],
                    }
                    for album in _problematic_album_projection_payloads(list(rows))
                    if (summary := _problematic_album_summary_payload(album)) is not None
                }

            candidate_summaries = projected_summaries(candidate_rows)
            full_summaries = projected_summaries(full_rows)
            assert candidate_summaries == full_summaries
            assert set(candidate_summaries) == {"joseph-search-probe"}
            assert "Duplicate files" in candidate_summaries["joseph-search-probe"]["problem_reasons"]

            assert "local_albums_library_album_key_idx" in plan_evidence["cover_path_lookup"]["indexes"]
            assert {
                "local_tracks_album_id_idx",
                "local_track_files_track_id_idx",
            } <= set(plan_evidence["selected_artist"]["indexes"])
            non_album_root_io_blocks = (
                int(plan_evidence["non_album_reads"]["shared_hit_blocks"])
                + int(plan_evidence["non_album_reads"]["shared_read_blocks"])
            )
            assert non_album_root_io_blocks < _NON_ALBUM_ROOT_IO_BLOCK_CEILING

            connection.execute("set local enable_seqscan = off")
            connection.execute("set local enable_indexonlyscan = off")

            probes = [
                (
                    "local_albums_normalized_title_trgm_idx",
                    "select id from library.local_albums where lower(btrim(coalesce(title, ''))) like '%joseph%'",
                ),
                (
                    "local_artists_normalized_name_trgm_idx",
                    "select id from library.local_artists where lower(btrim(coalesce(name, ''))) like '%joseph%'",
                ),
                (
                    "local_albums_normalized_credited_artist_trgm_idx",
                    "select id from library.local_albums where lower(btrim(coalesce(metadata ->> 'album_artist', ''))) like '%joseph%'",
                ),
                (
                    "local_tracks_normalized_title_trgm_idx",
                    "select id from library.local_tracks where lower(btrim(coalesce(title, ''))) like '%joseph%'",
                ),
                (
                    "local_track_files_normalized_basename_trgm_idx",
                    r"select id from library.local_track_files where lower(btrim(regexp_replace(coalesce(private_path, ''), '^.*[\\/]', ''))) like '%joseph%'",
                ),
                (
                    "local_track_files_normalized_stem_trgm_idx",
                    r"select id from library.local_track_files where lower(btrim(regexp_replace(regexp_replace(coalesce(private_path, ''), '^.*[\\/]', ''), '\.[^.]*$', ''))) like '%joseph%'",
                ),
            ]
            for expected_index, probe_sql in probes:
                plan = connection.execute(
                    "explain (analyze, buffers, format json) " + probe_sql
                ).fetchone()["QUERY PLAN"]
                assert expected_index in _explain_index_names(plan)

            production_plan = connection.execute(
                "explain (analyze, buffers, format json) " + _search_preview_sql(),
                production_params,
            ).fetchone()["QUERY PLAN"]
            assert float(production_plan[0]["Execution Time"]) < 100.0
            # Artist matching folds accents (7a7dd5933): the production plan reaches artists through 0124's
            # accent-folding indexes instead of the two plain artist-name indexes probed above.
            production_index_names = (index_names - {
                "local_artists_normalized_name_trgm_idx", "local_albums_normalized_credited_artist_trgm_idx",
            }) | {
                "local_artists_name_accent_trgm_idx", "local_albums_album_artist_accent_trgm_idx",
                "local_albums_artists_accent_trgm_idx",
            }
            assert production_index_names <= _explain_index_names(production_plan)
            plan_evidence["normalized_search_forced_index_proof"] = _phase6_plan_evidence(
                production_plan
            )
            print("PHASE6_QUERY_PLAN_EVIDENCE=" + json.dumps(plan_evidence, sort_keys=True))

        from music_app.services.library_browse_postgres import (
            PostgresLibraryBrowseRepository,
        )

        repository = PostgresLibraryBrowseRepository(
            {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}
        )
        view_state = {
            "visible_library_categories": ["main_library", "hoard", "new_arrivals"],
        }

        def load_rows() -> list[dict[str, object]]:
            return [dict(row) for row in repository._load_search_rows("joseph", view_state)]

        expected_rows = load_rows()
        assert [row["artist_name"] for row in expected_rows] == [
            "Joseph Search Probe",
        ]
        assert {credit["artist_name"] for credit in expected_rows[0]["album_featured_artists"]} == {
            "Joseph Search Probe", "Plain Featured Artist"
        }
        assert {row["album_title"] for row in expected_rows} == {"Joseph Search Album"}
        assert {row["track_count"] for row in expected_rows} == {1}
        assert {row["total_duration_seconds"] for row in expected_rows} == {245}

        with ThreadPoolExecutor(max_workers=4) as executor:
            concurrent_results = list(executor.map(lambda _index: load_rows(), range(8)))
        assert concurrent_results == [expected_rows] * 8

        _drop_application_schemas(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            _drop_application_schemas(setup_url)


def test_live_root_linkage_resolution_and_production_scan_writer(monkeypatch, tmp_path):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    psycopg = pytest.importorskip("psycopg")
    migration_sql = (
        Path(__file__).resolve().parents[2]
        / "migrations"
        / "postgres"
        / "0023_link_local_track_files_to_library_roots.sql"
    ).read_text(encoding="utf-8")
    cleanup_complete = False
    try:
        _drop_application_schemas(setup_url)
        isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)

        main_root = (tmp_path / "Music").resolve()
        nested_root = (main_root / "Nested").resolve()
        from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

        root_store = PostgresLibraryRootSettingsStore(
            {
                "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
                "MUSIC_DIR": str(main_root),
            }
        )
        root_store.save_settings(
            {
                "main_library_roots": [
                    {"id": "main-logical", "path": str(main_root), "layout_mode": "artist"}
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
            }
        )

        with isolatedPostgres._connect(setup_url) as connection:
            library_id = int(
                connection.execute(
                    "select id from library.libraries where name = 'Local Library'"
                ).fetchone()["id"]
            )
            main_root_id = int(
                connection.execute(
                    "select id from library.library_roots where library_id = %s and metadata ->> 'root_id' = 'main-logical'",
                    (library_id,),
                ).fetchone()["id"]
            )
            inserted = connection.execute(
                """
                insert into library.library_roots (library_id, root_path, root_kind, is_active, metadata)
                values
                  (%s, %s, 'main_library', true, '{"root_id":"nested-logical"}'::jsonb),
                  (%s, %s, 'main_library', true, '{"root_id":"ambiguous-logical"}'::jsonb),
                  (%s, %s, 'main_library', true, '{"root_id":"ambiguous-logical"}'::jsonb),
                  (%s, %s, 'main_library', false, '{"root_id":"inactive-logical"}'::jsonb),
                  (%s, %s, 'main_library', true, '{"root_id":"windows-case-logical"}'::jsonb),
                  (%s, %s, 'main_library', true, '{"root_id":"posix-upper-logical"}'::jsonb),
                  (%s, %s, 'main_library', true, '{"root_id":"posix-lower-logical"}'::jsonb)
                returning id, metadata ->> 'root_id' as logical_id
                """,
                (
                    library_id,
                    str(nested_root),
                    library_id,
                    str(main_root / "AmbiguousA"),
                    library_id,
                    str(main_root / "AmbiguousB"),
                    library_id,
                    str(tmp_path / "InactiveMusic"),
                    library_id,
                    r"C:\Music",
                    library_id,
                    "/Music",
                    library_id,
                    "/music",
                ),
            ).fetchall()
            root_ids = {str(row["logical_id"]): int(row["id"]) for row in inserted}
            nested_root_id = root_ids["nested-logical"]

            second_account_id = int(
                connection.execute(
                    """
                    insert into app.accounts (
                      display_name, account_kind, username_display,
                      username_normalized, contact_email,
                      contact_email_normalized
                    ) values (
                      'Other Owner', 'managed', 'other-owner',
                      'other-owner', 'other-owner@example.test',
                      'other-owner@example.test'
                    ) returning id
                    """
                ).fetchone()["id"]
            )
            second_library_id = int(
                connection.execute(
                    "insert into library.libraries (owner_account_id, name, library_kind) values (%s, 'Other Library', 'local') returning id",
                    (second_account_id,),
                ).fetchone()["id"]
            )
            connection.execute(
                """
                insert into library.library_roots (library_id, root_path, metadata)
                values (%s, %s, '{"root_id":"cross-library"}'::jsonb)
                """,
                (second_library_id, str(tmp_path / "OtherMusic")),
            )

            def resolve(private_path: str, metadata: dict[str, object]):
                return connection.execute(
                    "select * from library.local_track_file_root_resolution(%s, %s, %s::jsonb)",
                    (library_id, private_path, psycopg.types.json.Jsonb(metadata)),
                ).fetchone()

            logical = resolve(
                str(nested_root / "Artist" / "logical.flac"),
                {"library_root_id": "main-logical", "library_root_path": str(nested_root)},
            )
            assert (logical["resolution_status"], logical["library_root_id"], logical["resolution_method"]) == (
                "resolved",
                main_root_id,
                "logical-root-id",
            )

            explicit = resolve(
                str(nested_root / "Artist" / "explicit.flac"),
                {"library_root_path": str(main_root)},
            )
            assert (explicit["library_root_id"], explicit["resolution_method"]) == (
                main_root_id,
                "explicit-root-path",
            )

            contained_path = str(nested_root / "Artist" / "contained.flac").replace("\\", "/")
            contained = resolve(contained_path, {})
            assert (contained["library_root_id"], contained["resolution_method"]) == (
                nested_root_id,
                "longest-path-containment",
            )
            assert resolve(f"{main_root}ology\\outside.flac", {})["resolution_status"] == "unresolved"

            windows_case = resolve(r"c:/MUSIC/Artist/Album/track.flac", {})
            assert (
                windows_case["library_root_id"],
                windows_case["resolution_method"],
            ) == (
                root_ids["windows-case-logical"],
                "longest-path-containment",
            )

            posix_upper = resolve("/Music/Artist/Album/track.flac", {})
            assert (
                posix_upper["library_root_id"],
                posix_upper["resolution_method"],
            ) == (
                root_ids["posix-upper-logical"],
                "longest-path-containment",
            )
            posix_lower = resolve("/music/Artist/Album/track.flac", {})
            assert (
                posix_lower["library_root_id"],
                posix_lower["resolution_method"],
            ) == (
                root_ids["posix-lower-logical"],
                "longest-path-containment",
            )
            assert resolve("/MUSIC/Artist/Album/track.flac", {})["resolution_status"] == "unresolved"
            assert resolve(r"C:\Musicology\Artist\track.flac", {})["resolution_status"] == "unresolved"
            assert resolve(r"D:\Music\Artist\Album\track.flac", {})["resolution_status"] == "unresolved"

            path_keys = connection.execute(
                """
                select
                  library.local_path_key('C:\\Music\\Artist') = library.local_path_key('c:/MUSIC/Artist') as windows_equal,
                  library.local_path_key('/Music/Artist') <> library.local_path_key('/music/Artist') as posix_distinct,
                  library.local_path_style('C:\\Music') <> library.local_path_style('/Music') as styles_distinct
                """
            ).fetchone()
            assert all(bool(value) for value in path_keys.values())

            ambiguous = resolve(
                str(main_root / "Unknown" / "ambiguous.flac"),
                {"library_root_id": "ambiguous-logical"},
            )
            assert (ambiguous["resolution_status"], ambiguous["candidate_count"]) == ("ambiguous", 2)
            assert resolve(str(tmp_path / "Nowhere" / "unresolved.flac"), {})["resolution_status"] == "unresolved"
            assert resolve(
                str(tmp_path / "InactiveMusic" / "ignored.flac"),
                {"library_root_id": "inactive-logical"},
            )["resolution_status"] == "unresolved"
            assert resolve(
                str(tmp_path / "OtherMusic" / "rejected.flac"),
                {"library_root_id": "cross-library"},
            )["resolution_status"] == "unresolved"

            connection.execute(migration_sql)
            connection.execute(migration_sql)
            privileges = connection.execute(
                """
                select
                  has_function_privilege('album_haven_app', 'library.local_track_file_root_resolution(bigint,text,jsonb)', 'execute') as app_resolve,
                  has_function_privilege('album_haven_app', 'library.require_local_track_file_root_id(bigint,text,jsonb)', 'execute') as app_require,
                  has_function_privilege('album_haven_migrator', 'library.local_track_file_root_resolution(bigint,text,jsonb)', 'execute') as migrator_resolve,
                  has_function_privilege('album_haven_migrator', 'library.require_local_track_file_root_id(bigint,text,jsonb)', 'execute') as migrator_require
                """
            ).fetchone()
            assert all(bool(value) for value in privileges.values())

        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

        track_path = str(main_root / "Artist" / "Album" / "01 Track.flac")
        file_entry = {
            "path": track_path,
            "mtime": 1710000000.0,
            "size": 12345,
            "album": "Album",
            "album_artist": "Artist",
            "title": "Track",
            "track_number": 1,
            "disc_number": 1,
            "disc_number_raw": "1",
            "artist": "Artist",
            "duration_seconds": 180,
            "cover_path": None,
            "year": 2026,
            "edition": "",
            "album_rating": 0,
            "library_root_id": "main-logical",
            "library_root_category": "main_library",
            "exception_type": None,
        }
        adapter = PostgresScanCacheAdapter({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url})
        adapter.save_snapshot({track_path: file_entry}, "root-linkage-live", 1710000001.0)

        with isolatedPostgres._connect(setup_url) as connection:
            persisted = connection.execute(
                "select library_root_id from library.local_track_files where private_path = %s",
                (track_path,),
            ).fetchone()
            assert int(persisted["library_root_id"]) == main_root_id
            connection.execute(
                "update library.library_roots set is_active = false where id = %s",
                (main_root_id,),
            )

        loaded, _last_scan, _relations, _built_at, error = adapter.load_snapshot(
            "root-linkage-live"
        )
        assert error is None
        assert loaded == {}

        unresolved_path = r"Z:\Outside\Artist\Album\01 Track.flac"
        unresolved_entry = {**file_entry, "path": unresolved_path, "library_root_id": None}
        with pytest.raises(psycopg.errors.CheckViolation) as exc_info:
            adapter.save_snapshot(
                {unresolved_path: unresolved_entry},
                "root-linkage-unresolved",
                1710000002.0,
            )
        assert exc_info.value.sqlstate == "23514"

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_root_linkage_migration_fails_atomically_then_succeeds_after_remediation(
    monkeypatch,
):
    setup_url, _runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    psycopg = pytest.importorskip("psycopg")
    migrations_root = Path(__file__).resolve().parents[2] / "migrations" / "postgres"
    migration_path = migrations_root / "0023_link_local_track_files_to_library_roots.sql"
    migration_sql = migration_path.read_text(encoding="utf-8")
    cleanup_complete = False
    try:
        _drop_application_schemas(setup_url)
        with isolatedPostgres._connect(setup_url) as connection:
            isolatedPostgres._assert_connected_role(connection, isolatedPostgres.SETUP_ROLE)
            for path in sorted(migrations_root.glob("*.sql")):
                if path.name >= migration_path.name:
                    break
                connection.execute(path.read_text(encoding="utf-8"))

            account_id = int(
                connection.execute(
                    "insert into app.accounts (display_name, account_kind) values ('Root Migration Owner', 'local') returning id"
                ).fetchone()["id"]
            )
            library_id = int(
                connection.execute(
                    "insert into library.libraries (owner_account_id, name, library_kind) values (%s, 'Root Migration Library', 'local') returning id",
                    (account_id,),
                ).fetchone()["id"]
            )
            root_id = int(
                connection.execute(
                    "insert into library.library_roots (library_id, root_path, root_kind, is_active, metadata) values (%s, 'C:\\Music', 'main_library', true, '{\"root_id\":\"main-root\"}'::jsonb) returning id",
                    (library_id,),
                ).fetchone()["id"]
            )
            artist_id = int(
                connection.execute(
                    "insert into library.local_artists (library_id, artist_key, name, sort_name) values (%s, 'migration-artist', 'Migration Artist', 'Migration Artist') returning id",
                    (library_id,),
                ).fetchone()["id"]
            )
            album_id = int(
                connection.execute(
                    "insert into library.local_albums (library_id, artist_id, album_key, title) values (%s, %s, 'migration-album', 'Migration Album') returning id",
                    (library_id, artist_id),
                ).fetchone()["id"]
            )
            track_ids = connection.execute(
                """
                insert into library.local_tracks (
                  library_id, album_id, artist_id, track_key, title
                ) values
                  (%s, %s, %s, 'resolved-track', 'Resolved Track'),
                  (%s, %s, %s, 'unresolved-track', 'Unresolved Track')
                returning id, track_key
                """,
                (library_id, album_id, artist_id, library_id, album_id, artist_id),
            ).fetchall()
            track_id_by_key = {str(row["track_key"]): int(row["id"]) for row in track_ids}
            connection.execute(
                """
                insert into library.local_track_files (track_id, private_path, metadata)
                values
                  (%s, 'C:\\Music\\Artist\\resolved.flac', '{"sentinel":"resolved"}'::jsonb),
                  (%s, 'Z:\\Outside\\Artist\\unresolved.flac', '{"sentinel":"unresolved"}'::jsonb)
                """,
                (track_id_by_key["resolved-track"], track_id_by_key["unresolved-track"]),
            )

        with pytest.raises(psycopg.errors.CheckViolation) as exc_info:
            with isolatedPostgres._connect(setup_url) as connection:
                connection.execute(migration_sql)
        assert exc_info.value.sqlstate == "23514"
        assert exc_info.value.diag.message_detail == "unresolved_local_track_file_count=1"
        assert "repair active library-root" in str(exc_info.value.diag.message_hint)

        with isolatedPostgres._connect(setup_url) as connection:
            rolled_back_files = connection.execute(
                "select private_path, library_root_id, metadata from library.local_track_files order by private_path"
            ).fetchall()
            assert [row["library_root_id"] for row in rolled_back_files] == [None, None]
            assert [row["metadata"] for row in rolled_back_files] == [
                {"sentinel": "resolved"},
                {"sentinel": "unresolved"},
            ]
            functions = connection.execute(
                """
                select
                  to_regprocedure('library.local_path_style(text)') as path_style,
                  to_regprocedure('library.local_path_key(text)') as path_key,
                  to_regprocedure('library.local_track_file_root_resolution(bigint,text,jsonb)') as resolution,
                  to_regprocedure('library.require_local_track_file_root_id(bigint,text,jsonb)') as requirement
                """
            ).fetchone()
            assert all(value is None for value in functions.values())

            outside_root_id = int(
                connection.execute(
                    "insert into library.library_roots (library_id, root_path, root_kind, is_active, metadata) values (%s, 'Z:\\Outside', 'main_library', true, '{\"root_id\":\"outside-root\"}'::jsonb) returning id",
                    (library_id,),
                ).fetchone()["id"]
            )
            connection.execute(migration_sql)

        with isolatedPostgres._connect(setup_url) as connection:
            remediated_files = connection.execute(
                "select private_path, library_root_id, metadata from library.local_track_files order by private_path"
            ).fetchall()
            assert [int(row["library_root_id"]) for row in remediated_files] == [
                root_id,
                outside_root_id,
            ]
            assert [row["metadata"]["sentinel"] for row in remediated_files] == [
                "resolved",
                "unresolved",
            ]
            assert all(
                row["metadata"]["root_linkage"] == {
                    "status": "resolved",
                    "method": "longest-path-containment",
                    "migration": "0023_link_local_track_files_to_library_roots",
                }
                for row in remediated_files
            )
            function_count = int(
                connection.execute(
                    """
                    select count(*)
                    from unnest(array[
                      to_regprocedure('library.local_path_style(text)'),
                      to_regprocedure('library.local_path_key(text)'),
                      to_regprocedure('library.local_track_file_root_resolution(bigint,text,jsonb)'),
                      to_regprocedure('library.require_local_track_file_root_id(bigint,text,jsonb)')
                    ]) as installed(function_oid)
                    where function_oid is not null
                    """
                ).fetchone()["count"]
            )
            assert function_count == 4
            connection.execute(migration_sql)
            rerun_files = connection.execute(
                "select private_path, library_root_id, metadata from library.local_track_files order by private_path"
            ).fetchall()
            assert rerun_files == remediated_files

        _drop_application_schemas(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            _drop_application_schemas(setup_url)


def test_live_startup_relation_projection_collapses_inventory_whitespace_and_stays_atomic(
    monkeypatch,
    tmp_path,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    from music_app.services import relation_projection_postgres as projection

    cleanup_complete = False
    music_dir = (tmp_path / "Music").resolve()
    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        config = {
            "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
            "MUSIC_DIR": str(music_dir),
        }
        from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

        PostgresLibraryRootSettingsStore(config).save_settings(
            {
                "main_library_roots": [
                    {"id": "startup-music", "path": str(music_dir), "layout_mode": "artist"}
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
            }
        )

        morse_path = str(
            music_dir / "Families" / "Progressive" / "Morse" / "Album" / "01.mp3"
        )
        paul_path = str(
            music_dir / "Families" / "Progressive" / "Paul" / "Album" / "01.mp3"
        )
        file_cache = {
            morse_path: {
                "path": morse_path,
                "mtime": 1.0,
                "size": 100,
                "album": "Morse Album",
                "album_artist": "Morse  Portnoy George",
                "artist": "Morse  Portnoy George",
                "title": "Morse Track",
                "track_number": 1,
                "disc_number": 1,
                "duration_seconds": 60,
                "year": 2026,
                "edition": "",
                "album_rating": 0,
            },
            paul_path: {
                "path": paul_path,
                "mtime": 1.0,
                "size": 100,
                "album": "Paul Album",
                "album_artist": "Paul  Gilbert",
                "artist": "Paul  Gilbert",
                "title": "Paul Track",
                "track_number": 1,
                "disc_number": 1,
                "duration_seconds": 60,
                "year": 2026,
                "edition": "",
                "album_rating": 0,
            },
        }
        PostgresScanCacheAdapter(
            config,
            connect=isolatedPostgres._connect,
        ).save_snapshot(
            file_cache,
            "startup-relation-normalization",
            1.0,
        )
        with isolatedPostgres._connect(setup_url) as connection:
            library_id = int(
                connection.execute(
                    "select id from library.libraries where name = 'Local Library'"
                ).fetchone()["id"]
            )
            published_artists = connection.execute(
                """
                select artist_key, name
                from library.local_artists
                where library_id = %s
                order by artist_key
                """,
                (library_id,),
            ).fetchall()
        assert [(row["artist_key"], row["name"]) for row in published_artists] == [
            ("morse portnoy george", "Morse  Portnoy George"),
            ("paul gilbert", "Paul  Gilbert"),
        ]
        result = projection.ensure_relation_projection_ready(
            config,
            connect=isolatedPostgres._connect,
        )

        assert result["ready"] is True
        with isolatedPostgres._connect(setup_url) as connection:
            original_links = connection.execute(
                """
                select selected.artist_key, related.artist_key as family_artist_key
                from library.local_artist_family_links as links
                join library.local_artists as selected on selected.id = links.artist_id
                join library.local_artists as related on related.id = links.related_artist_id
                where links.source_family = 'folder_derived_runtime'
                order by selected.artist_key, related.artist_key
                """
            ).fetchall()
            status = connection.execute(
                """
                select metadata #>> '{scan_cache,relation_projection,status}' as status
                from library.libraries where id = %s
                """,
                (library_id,),
            ).fetchone()["status"]
        assert [
            (row["artist_key"], row["family_artist_key"])
            for row in original_links
        ] == [
            ("morse portnoy george", "paul gilbert"),
            ("paul gilbert", "morse portnoy george"),
        ]
        assert status == "ready"

        monkeypatch.setattr(
            projection,
            "build_relation_views_from_postgres_rows",
            lambda *_args: {
                "artists": ["Morse  Portnoy George", "Missing Artist"],
                "artists_sidebar": [],
                "family_to_artists": {},
                "folder_related": {"Morse  Portnoy George": {"Missing Artist"}},
                "sidebar_families": [],
                "alias_to_canonical": {},
                "canonical_to_aliases": {},
            },
        )
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(
                """
                update library.libraries
                   set metadata = jsonb_set(
                     metadata,
                     '{scan_cache,relation_projection,status}',
                     '"failed"'::jsonb,
                     true
                   )
                 where id = %s
                """,
                (library_id,),
            )

        # Since 35cfab68a startup serves an initialized library's stored relations; the explicit full
        # initializer owns the rebuild, which must fail atomically.
        from music_app.services.scoped_relation_projection import initialize_scoped_relation_projection

        with pytest.raises(RuntimeError, match="unresolved_family_count=1"):
            initialize_scoped_relation_projection(
                config,
                connect=isolatedPostgres._connect,
            )

        with isolatedPostgres._connect(setup_url) as connection:
            retained_links = connection.execute(
                """
                select selected.artist_key, related.artist_key as family_artist_key
                from library.local_artist_family_links as links
                join library.local_artists as selected on selected.id = links.artist_id
                join library.local_artists as related on related.id = links.related_artist_id
                where links.source_family = 'folder_derived_runtime'
                order by selected.artist_key, related.artist_key
                """
            ).fetchall()
            failed_status = connection.execute(
                """
                select metadata #>> '{scan_cache,relation_projection,status}' as status
                from library.libraries where id = %s
                """,
                (library_id,),
            ).fetchone()["status"]
        assert retained_links == original_links
        assert failed_status == "failed"

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_startup_relation_projection_accepts_malformed_legacy_stale_metadata(
    monkeypatch,
    tmp_path,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    from music_app.services import state as state_service
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    cleanup_complete = False
    music_dir = (tmp_path / "Music").resolve()
    malformed_path = str(music_dir / "Malformed Artist" / "Album" / "01 Track.mp3")
    active_false_path = str(music_dir / "Active False Artist" / "Album" / "01 Track.mp3")
    stale_true_path = str(music_dir / "Stale True Artist" / "Album" / "01 Track.mp3")
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
        "MUSIC_DIR": str(music_dir),
    }

    def file_entry(path: str, artist: str) -> dict[str, object]:
        return {
            "path": path,
            "mtime": 1.0,
            "size": 100,
            "album": f"{artist} Album",
            "album_artist": artist,
            "artist": artist,
            "title": "Track",
            "track_number": 1,
            "disc_number": 1,
            "duration_seconds": 60,
            "year": 2026,
            "edition": "",
            "album_rating": 0,
        }

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        PostgresLibraryRootSettingsStore(config).save_settings(
            {
                "main_library_roots": [
                    {"id": "malformed-stale", "path": str(music_dir), "layout_mode": "artist"}
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
            }
        )
        PostgresScanCacheAdapter(
            config,
            connect=isolatedPostgres._connect,
        ).save_snapshot(
            {
                malformed_path: file_entry(malformed_path, "Malformed Stale Artist"),
                active_false_path: file_entry(active_false_path, "Active False Artist"),
                stale_true_path: file_entry(stale_true_path, "Stale True Artist"),
            },
            "malformed-stale-live",
            1.0,
        )

        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(
                """
                update library.local_track_files
                   set metadata = jsonb_set(
                     metadata,
                     '{scan_cache,stale}',
                     '"definitely-not-a-boolean"'::jsonb,
                     true
                   )
                 where private_path = %s
                returning private_path, scan_cache_stale
                """,
                (malformed_path,),
            )
            connection.execute(
                """
                update library.local_track_files
                   set metadata = jsonb_set(
                     metadata,
                     '{scan_cache,stale}',
                     'true'::jsonb,
                     true
                   )
                 where private_path = %s
                """,
                (stale_true_path,),
            )
            connection.execute(
                """
                update library.libraries
                   set metadata = jsonb_set(
                     metadata,
                     '{scan_cache,relation_projection,status}',
                     '"failed"'::jsonb,
                     true
                   )
                 where name = 'Local Library'
                   and library_kind = 'local'
                """
            )
            stale_rows = connection.execute(
                """
                select private_path, scan_cache_stale
                from library.local_track_files
                order by private_path
                """
            ).fetchall()
        assert {row["private_path"]: row["scan_cache_stale"] for row in stale_rows} == {
            active_false_path: False,
            malformed_path: False,
            stale_true_path: True,
        }

        runtime = SimpleNamespace(
            config=config,
            library_state={},
            logger=logging.getLogger("test.malformed_stale_relation_projection"),
        )
        result = state_service.ensure_runtime_relation_projection_ready(runtime)

        assert result["ready"] is True
        assert result["startup_rebuilt"] is True
        projected_artists = set(result["relation_views"]["artists"])
        assert "Malformed Stale Artist" in projected_artists
        assert "Active False Artist" in projected_artists
        assert "Stale True Artist" not in projected_artists
        assert runtime.library_state["relation_projection_ready"] is True
        assert runtime.library_state["relation_projection_rebuild_reason"] == "missing_projection"
        with isolatedPostgres._connect(setup_url) as connection:
            relation_status = connection.execute(
                """
                select metadata #>> '{scan_cache,relation_projection,status}' as status
                from library.libraries
                where name = 'Local Library'
                  and library_kind = 'local'
                """
            ).fetchone()["status"]
        assert relation_status == "ready"

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_deletion_only_targeted_mutation_preserves_surviving_album_projection(
    monkeypatch,
    tmp_path,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    music_dir = (tmp_path / "Music").resolve()
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
        "MUSIC_DIR": str(music_dir),
        "APP_NAME": "Album Haven",
    }

    def file_entry(path: Path, *, title: str, track_number: int, artist: str):
        return {
            "path": str(path),
            "mtime": 1.0,
            "size": 100,
            "album": "Surviving Album",
            "album_artist": "Owner",
            "artist": artist,
            "title": title,
            "track_number": track_number,
            "disc_number": 1,
            "duration_seconds": 60,
            "year": 2026,
            "edition": "",
            "album_rating": 0,
            "library_root_id": "deletion-only-root",
            "library_root_category": "main_library",
            "exception_type": None,
        }

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
        from music_app.services.relation_projection_postgres import load_relation_source_rows_sql
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

        PostgresLibraryRootSettingsStore(config).save_settings(
            {
                "main_library_roots": [
                    {
                        "id": "deletion-only-root",
                        "path": str(music_dir),
                        "layout_mode": "artist",
                    }
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
            }
        )
        deleted_path = music_dir / "Owner" / "Surviving Album" / "01 Deleted.flac"
        surviving_path = music_dir / "Owner" / "Surviving Album" / "02 Survives.flac"
        adapter = PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect)
        adapter.save_snapshot(
            {
                str(deleted_path): file_entry(
                    deleted_path,
                    title="Deleted",
                    track_number=1,
                    artist="Owner feat. Guest",
                ),
                str(surviving_path): file_entry(
                    surviving_path,
                    title="Survives",
                    track_number=2,
                    artist="Owner",
                ),
            },
            "deletion-only-root-identity",
            1.0,
            observed_library_root_ids={"deletion-only-root"},
        )
        _finish_live_startup(config)

        mutation = adapter.persist_targeted_inventory_mutation(
            root_id="deletion-only-root",
            active_file_entries={},
            deleted_paths=(str(deleted_path),),
        )

        with isolatedPostgres._connect(setup_url) as connection:
            memberships = connection.execute(
                """
                select library.local_artists.name
                from library.local_album_featured_artists
                join library.local_albums
                  on library.local_albums.id = library.local_album_featured_artists.album_id
                join library.local_artists
                  on library.local_artists.id = library.local_album_featured_artists.artist_id
                where library.local_albums.title = 'Surviving Album'
                order by library.local_artists.name
                """
            ).fetchall()
            relation_rows = list(connection.execute(load_relation_source_rows_sql()).fetchall())

        assert mutation["affected_album_keys"] == ["owner::surviving album"]
        assert {str(row["name"]) for row in memberships} == {"Owner"}
        projected_paths = {str(row["private_path"]) for row in relation_rows}
        assert str(surviving_path) in projected_paths
        assert str(deleted_path) not in projected_paths

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_watch_health_keeps_newer_warning_when_older_write_finishes_last(
    monkeypatch,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    release_older = Event()
    older_write: Thread | None = None
    older_errors: list[BaseException] = []

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        from music_app.services.library_watch_health import (
            LibraryWatchHealthProblem,
            LibraryWatchHealthService,
            PostgresLibraryWatchHealthStore,
        )

        older = LibraryWatchHealthProblem(
            root_id="main-root",
            state="root_unavailable",
            detected_at="2026-09-08T10:00:00+00:00",
            observed_at="2026-09-08T10:00:00+00:00",
        )
        newer = LibraryWatchHealthProblem(
            root_id="main-root",
            state="overflow",
            detected_at="2026-09-08T10:02:00+00:00",
            observed_at="2026-09-08T10:02:00+00:00",
        )
        older_started = Event()

        class DelayedConnection:
            def __init__(self, connection):
                self._connection = connection

            def __enter__(self):
                self._connection.__enter__()
                return self

            def __exit__(self, *args):
                return self._connection.__exit__(*args)

            def execute(self, sql, params=None):
                received = dict(params or {})
                if (
                    "watch_health_upsert" in str(sql)
                    and received.get("detected_at_text") == older.detected_at
                ):
                    older_started.set()
                    assert release_older.wait(5)
                return self._connection.execute(sql, params)

            def commit(self):
                return self._connection.commit()

        delayed_store = PostgresLibraryWatchHealthStore(
            {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url},
            connect=lambda _database_url: DelayedConnection(
                isolatedPostgres._connect(runtime_url)
            ),
        )
        store = PostgresLibraryWatchHealthStore(
            {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url},
            connect=isolatedPostgres._connect,
        )

        def write_older():
            try:
                delayed_store.upsert(older)
            except BaseException as error:
                older_errors.append(error)

        older_write = Thread(target=write_older)
        older_write.start()
        assert older_started.wait(5)
        store.upsert(newer)
        assert store.load() == [newer]
        release_older.set()
        older_write.join(5)

        assert not older_write.is_alive()
        if older_errors:
            raise older_errors[0]
        service = LibraryWatchHealthService(store)
        assert service.clear_after_scan(
            scan_mode="manual_full_rescan",
            observed_root_ids={"main-root"},
            scan_started_at="2026-09-08T10:01:00+00:00",
        ) == 0
        assert store.load() == [newer]
        assert service.root_allows_destructive_reconciliation("main-root") is False

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        release_older.set()
        if older_write is not None:
            older_write.join(5)
            assert not older_write.is_alive()
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


@pytest.mark.parametrize(
    ("category", "layout_mode", "album_relative", "first_disc_name"),
    [
        ("main_library_roots", "artist", "Owner/Multi Disc Album", "Disc 1"),
        ("hoarding_library_roots", None, "Multi Disc Album", "Disc 1"),
        ("new_arrivals_roots", None, "Multi Disc Album", "CD1 (Bonus)"),
    ],
    ids=["main", "hoard", "arrivals-bonus-disc"],
)
def test_live_targeted_reconciliation_preserves_untouched_disc_guest_browse(
    monkeypatch,
    tmp_path,
    category,
    layout_mode,
    album_relative,
    first_disc_name,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    music_dir = (tmp_path / "Music").resolve()
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
        "MUSIC_DIR": str(music_dir),
        "APP_NAME": "Album Haven",
        "SUPPORTED_EXTENSIONS": {".flac"},
        "IMAGE_EXTENSIONS": set(),
    }
    album = music_dir / album_relative
    changed = album / first_disc_name / "01.flac"
    untouched_guest = album / "Disc 2" / "02.flac"

    def file_entry(path: Path) -> dict[str, object]:
        return {
            "path": str(path),
            "mtime": path.stat().st_mtime,
            "size": path.stat().st_size,
            "album": "Multi Disc Album",
            "album_artist": "Owner",
            "artist": "Owner feat. Guest" if path == untouched_guest else "Owner",
            "title": path.stem,
            "track_number": 2 if path == untouched_guest else 1,
            "disc_number": 2 if path == untouched_guest else 1,
            "duration_seconds": 60,
            "year": 2026,
            "edition": "",
            "album_rating": 0,
            "library_root_id": "multi-disc-root",
            "library_root_category": {
                "main_library_roots": "main_library",
                "hoarding_library_roots": "hoard",
                "new_arrivals_roots": "new_arrivals",
            }[category],
            "exception_type": None,
        }

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        from music_app.services.library_browse_postgres import (
            PostgresLibraryBrowseRepository,
        )
        from music_app.services.library_roots_postgres import (
            PostgresLibraryRootSettingsStore,
        )
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
        from music_app.services.targeted_library_reconciliation import (
            TargetedLibraryReconciler,
        )

        changed.parent.mkdir(parents=True)
        untouched_guest.parent.mkdir(parents=True)
        changed.write_bytes(b"disc-one")
        untouched_guest.write_bytes(b"disc-two-guest")
        root_definition = {
            "id": "multi-disc-root",
            "path": str(music_dir),
            "category": category,
            **({"layout_mode": layout_mode} if layout_mode is not None else {}),
        }
        PostgresLibraryRootSettingsStore(config).save_settings(
            {
                "main_library_roots": [
                    {
                        "id": "empty-main-root",
                        "path": str(tmp_path / "Main"),
                        "layout_mode": "artist",
                    }
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
                category: [root_definition],
            }
        )
        adapter = PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect)
        adapter.save_snapshot(
            {
                str(changed): file_entry(changed),
                str(untouched_guest): file_entry(untouched_guest),
            },
            "multi-disc-root-identity",
            1.0,
            observed_library_root_ids={"multi-disc-root"},
        )
        _finish_live_startup(config)

        changed.write_bytes(b"disc-one-updated")
        result = TargetedLibraryReconciler(
            config,
            repository=adapter,
            root_definitions=[root_definition],
            metadata_reader=file_entry,
        ).reconcile(
            SimpleNamespace(
                root_id="multi-disc-root",
                paths=(changed,),
                deleted_paths=(),
                deleted_subtrees=(),
                moves=(),
            )
        )

        with isolatedPostgres._connect(setup_url) as connection:
            guest_membership = connection.execute(
                """
                select count(*) as membership_count
                from library.local_album_featured_artists
                join library.local_albums
                  on library.local_albums.id = library.local_album_featured_artists.album_id
                join library.local_artists
                  on library.local_artists.id = library.local_album_featured_artists.artist_id
                where library.local_albums.title = 'Multi Disc Album'
                  and library.local_artists.name = 'Guest'
                  and library.local_album_featured_artists.featured_kind = 'featured_track_artist'
                """
            ).fetchone()
        browse_repository = PostgresLibraryBrowseRepository(
            config,
            connect=isolatedPostgres._connect,
        )
        browse_payload = browse_repository.build_root_sidebar_payload()
        search_payload = browse_repository.build_search_payload(
            query_params={"q": "Multi Disc Album", "surface": "albums"}
        )
        guest_group = next(
            group
            for group in browse_payload["artist_groups"]
            if group["artist"] == "Guest"
        )

        assert result.affected_album_keys == ("owner::multi disc album",)
        assert int(guest_membership["membership_count"]) == 1
        assert any(
            item["name"] == "Multi Disc Album" for item in guest_group["albums"]
        )
        assert any(
            item["name"] == "Multi Disc Album"
            for group in search_payload["artist_groups"]
            for item in group["albums"]
        )

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_cd_name_search_branch_can_use_its_partial_index(monkeypatch):
    """The CD-name match must not read every file's metadata: its WHERE clause, as
    _search_preview_sql renders it, has to be servable by 0118's partial index."""
    from music_app.services.library_browse_postgres import _search_preview_sql

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    sql = _search_preview_sql(use_utf8_prefilter=True)
    branch = sql.split("-- A CD name match uses its own partial index", 1)[1].split("\n        ),", 1)[0]
    where = branch.split("from library.local_track_files", 1)[1]
    with isolatedPostgres._connect(runtime_url) as connection:
        connection.execute("set enable_seqscan = off")
        plan = "\n".join(
            row["QUERY PLAN"] for row in connection.execute(
                f"explain select library.local_track_files.track_id from library.local_track_files {where}",
                {"query_like": "%rox%", "query_utf8_prefilter": "rox"},
            ).fetchall()
        )
    assert "local_track_files_disc_subtitle_search_trgm_idx" in plan, plan


def test_live_search_finds_an_album_by_its_disc_subtitle(monkeypatch, tmp_path):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    music_dir = (tmp_path / "Music").resolve()
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
        "MUSIC_DIR": str(music_dir),
        "APP_NAME": "Album Haven",
    }

    def file_entry(path: Path, *, title: str, disc_number: int, disc_subtitle: str | None) -> dict[str, object]:
        return {
            "path": str(path),
            "mtime": 1.0,
            "size": 100,
            "album": "Live Bootlegs",
            "album_artist": "Disc Subtitle Owner",
            "artist": "Disc Subtitle Owner",
            "title": title,
            "track_number": 1,
            "disc_number": disc_number,
            "total_discs": 2,
            "disc_subtitle": disc_subtitle,
            "duration_seconds": 60,
            "year": 2015,
            "edition": "",
            "album_rating": 0,
            "library_root_id": "disc-subtitle-root",
            "library_root_category": "main_library",
            "exception_type": None,
        }

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
        from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

        PostgresLibraryRootSettingsStore(config).save_settings(
            {
                "main_library_roots": [
                    {"id": "disc-subtitle-root", "path": str(music_dir), "layout_mode": "artist"}
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
            }
        )
        album_dir = music_dir / "Disc Subtitle Owner" / "Live Bootlegs"
        first_disc = album_dir / "CD1" / "01 - Opening.flac"
        second_disc = album_dir / "CD2" / "01 - Encore.flac"
        PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect).save_snapshot(
            {
                str(first_disc): file_entry(first_disc, title="Opening", disc_number=1, disc_subtitle="Moscow 2014"),
                str(second_disc): file_entry(
                    second_disc, title="Encore", disc_number=2, disc_subtitle="V-ROX Festival 2015"
                ),
            },
            "disc-subtitle-root-identity",
            1.0,
            observed_library_root_ids={"disc-subtitle-root"},
        )
        # A full scan publishes its relation views before search is served.
        from music_app.services.relation_projection_postgres import ensure_relation_projection_ready

        assert ensure_relation_projection_ready(config, connect=isolatedPostgres._connect).get("ready")
        browse_repository = PostgresLibraryBrowseRepository(config, connect=isolatedPostgres._connect)

        def album_names(query: str) -> list[str]:
            payload = browse_repository.build_search_payload(query_params={"q": query, "surface": "albums"})
            return [item["name"] for group in payload["artist_groups"] for item in group["albums"]]

        assert album_names("V-ROX Festival 2015") == ["Live Bootlegs"]
        assert album_names("v-rox festival") == ["Live Bootlegs"]
        assert album_names("Tallinn 2016") == []

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_scan_snapshot_replaces_only_scan_owned_featured_artist_memberships(
    monkeypatch,
    tmp_path,
):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    music_dir = (tmp_path / "Music").resolve()
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
        "MUSIC_DIR": str(music_dir),
        "APP_NAME": "Album Haven",
    }

    def file_entry(
        path: Path,
        *,
        album: str,
        album_artist: str,
        artist: str,
    ) -> dict[str, object]:
        return {
            "path": str(path),
            "mtime": 1.0,
            "size": 100,
            "album": album,
            "album_artist": album_artist,
            "artist": artist,
            "title": "Track",
            "track_number": 1,
            "disc_number": 1,
            "duration_seconds": 60,
            "year": 2026,
            "edition": "",
            "album_rating": 0,
            "library_root_id": "scan-membership-root",
            "library_root_category": "main_library",
            "exception_type": None,
        }

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

        PostgresLibraryRootSettingsStore(config).save_settings(
            {
                "main_library_roots": [
                    {
                        "id": "scan-membership-root",
                        "path": str(music_dir),
                        "layout_mode": "artist",
                    }
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
            }
        )
        retained_path = music_dir / "Owner" / "Retained Album" / "01.flac"
        removed_path = music_dir / "Archived Owner" / "Removed Album" / "01.flac"
        first_snapshot = {
            str(retained_path): file_entry(
                retained_path,
                album="Retained Album",
                album_artist="Owner",
                artist="Owner feat. Old Guest",
            ),
            str(removed_path): file_entry(
                removed_path,
                album="Removed Album",
                album_artist="Archived Owner",
                artist="Archived Owner",
            ),
        }
        adapter = PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect)
        adapter.save_snapshot(
            first_snapshot,
            "scan-membership-root-identity",
            1.0,
            observed_library_root_ids={"scan-membership-root"},
        )

        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(
                """
                with bootstrap_context as (
                  select library.libraries.id as library_id
                  from app.bootstrap_owners
                  join library.libraries
                    on library.libraries.owner_account_id = app.bootstrap_owners.account_id
                  where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                ),
                curated_artist as (
                  insert into library.local_artists (
                    library_id, artist_key, name, sort_name, metadata
                  )
                  select
                    bootstrap_context.library_id,
                    'curated guest',
                    'Curated Guest',
                    'curated guest',
                    '{"source":"manual_curator"}'::jsonb
                  from bootstrap_context
                  returning library_id, id
                )
                insert into library.local_album_featured_artists (
                  library_id, album_id, artist_id, featured_kind, metadata
                )
                select
                  curated_artist.library_id,
                  library.local_albums.id,
                  curated_artist.id,
                  'featured_member',
                  '{"source":"manual_curator"}'::jsonb
                from curated_artist
                join library.local_albums
                  on library.local_albums.library_id = curated_artist.library_id
                 and library.local_albums.title = 'Retained Album'
                """
            )
            connection.execute(
                """
                update library.local_album_featured_artists
                   set metadata = '{"source":"manual_curator"}'::jsonb
                from library.local_albums, library.local_artists
                where library.local_album_featured_artists.album_id = library.local_albums.id
                  and library.local_album_featured_artists.artist_id = library.local_artists.id
                  and library.local_albums.title = 'Retained Album'
                  and library.local_artists.name = 'Owner'
                  and library.local_album_featured_artists.featured_kind = 'owner'
                """
            )

        second_snapshot = {
            str(retained_path): file_entry(
                retained_path,
                album="Retained Album",
                album_artist="Owner",
                artist="Owner feat. New Guest",
            )
        }
        adapter.save_snapshot(
            second_snapshot,
            "scan-membership-root-identity",
            2.0,
            observed_library_root_ids={"scan-membership-root"},
        )

        with isolatedPostgres._connect(setup_url) as connection:
            memberships = connection.execute(
                """
                select
                  library.local_albums.title as album_title,
                  library.local_artists.name as artist_name,
                  library.local_album_featured_artists.featured_kind,
                  library.local_album_featured_artists.metadata ->> 'source' as source
                from library.local_album_featured_artists
                join library.local_albums
                  on library.local_albums.id = library.local_album_featured_artists.album_id
                join library.local_artists
                  on library.local_artists.id = library.local_album_featured_artists.artist_id
                order by album_title, artist_name, featured_kind
                """
            ).fetchall()
            file_states = connection.execute(
                """
                select private_path, scan_cache_stale
                from library.local_track_files
                order by private_path
                """
            ).fetchall()
            from music_app.services.relation_projection_postgres import (
                build_relation_views_from_postgres_rows,
                load_relation_source_rows_sql,
            )

            relation_rows = list(connection.execute(load_relation_source_rows_sql()).fetchall())
            from music_app.services.library_browse_postgres import (
                _missing_album_projection_payloads,
                _missing_albums_sql,
            )
            missing_albums = _missing_album_projection_payloads(
                list(connection.execute(_missing_albums_sql(), {"album_key": None}).fetchall())
            )

        assert relation_rows
        assert all(
            row["library_root_id"]
            and str(row["root_path"] or "").strip()
            and str(row["private_path"] or "").strip()
            and "relative_path" in row
            for row in relation_rows
        )
        assert all(
            not Path(str(row["private_path"])).exists()
            for row in relation_rows
        )
        membership_facts = {
            (
                row["album_title"],
                row["artist_name"],
                row["featured_kind"],
                row["source"],
            )
            for row in memberships
        }
        file_state_by_path = {
            str(row["private_path"]): bool(row["scan_cache_stale"])
            for row in file_states
        }
        assert file_state_by_path[str(removed_path)] is True, file_state_by_path
        assert (
            "Retained Album",
            "Curated Guest",
            "featured_member",
            "manual_curator",
        ) in membership_facts
        assert (
            "Retained Album",
            "Owner",
            "owner",
            "manual_curator",
        ) in membership_facts
        assert not any(
            source == "runtime_scan_cache"
            for album_title, _artist, _kind, source in membership_facts
            if album_title == "Removed Album"
        )
        assert not any(artist == "Old Guest" for _album, artist, _kind, _source in membership_facts)
        assert any(artist == "New Guest" for _album, artist, _kind, _source in membership_facts)

        from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready
        from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
        from music_app.services.relation_projection_postgres import ensure_relation_projection_ready

        # The tree is the published root scope (startup publishes it in the app; these scans ran without one).
        assert ensure_relation_projection_ready(config, connect=isolatedPostgres._connect).get("ready")
        ensure_gallery_projection_ready(config, connect=isolatedPostgres._connect)
        browse_payload = PostgresLibraryBrowseRepository(
            config,
            connect=isolatedPostgres._connect,
        ).build_root_sidebar_payload()
        browse_artists = {row["artist"] for row in browse_payload["artists_sidebar"]}
        assert "New Guest" in browse_artists
        assert "Old Guest" not in browse_artists
        # Observed missing files remain discoverable as non-playable tombstones.
        assert "Archived Owner" in browse_artists
        archived_tombstones = [
            album for album in missing_albums
            if album["album_artist"] == "Archived Owner"
        ]
        assert len(archived_tombstones) == 1
        tombstone = archived_tombstones[0]
        assert tombstone["name"] == "Removed Album"
        assert tombstone["inventory_status"] == "missing"
        assert tombstone["tracks"] == []
        assert tombstone["track_count_preview"] == 0
        assert tombstone["missing_since"]
        assert "Curated Guest" in browse_artists

        relation_views = build_relation_views_from_postgres_rows(config, relation_rows)
        relation_artists = set(relation_views["artists"])
        assert "New Guest" in relation_artists
        assert "Old Guest" not in relation_artists
        assert "Archived Owner" not in relation_artists
        assert "Curated Guest" in relation_artists

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_removed_member_retains_account_access_and_scoped_admin_recovery(monkeypatch):
    import asyncio

    from fastapi import Depends, FastAPI

    from music_app.services.admin_account_creation_postgres import PostgresAdminAccountRepository
    from music_app.services.admin_member_mutation_postgres import PostgresAdminMemberMutationService
    from music_app.services.admin_members_postgres import PostgresAdminMembersService
    from music_app.services.auth_sessions_postgres import PostgresAuthSessionService
    from music_app.services.current_actor_postgres import PostgresCurrentActorResolver
    from music_app.services.policy_asgi import require_action

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}
    now = datetime.now(timezone.utc)
    try:
        isolatedPostgres.reset_application_tables(setup_url)
        isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            authority = connection.execute(
                """
                select owner.account_id, library.id as library_id
                from app.bootstrap_owners owner
                join library.libraries library on library.owner_account_id = owner.account_id
                where owner.owner_key = 'local-bootstrap-owner'
                  and library.library_kind = 'local'
                """
            ).fetchone()
            owner_id, library_id = int(authority["account_id"]), int(authority["library_id"])
            unrelated_id = int(connection.execute(
                """
                insert into app.accounts (
                  display_name, account_kind, username_display, username_normalized,
                  contact_email, contact_email_normalized
                ) values ('Unrelated', 'managed_user', 'unrelated', 'unrelated',
                          'unrelated@example.test', 'unrelated@example.test')
                returning id
                """
            ).fetchone()["id"])
            connection.execute(
                """
                insert into app.capabilities (
                  account_id, capability_key, scope_kind, scope_id, revoked_at
                ) values (%s, 'library.browse.read', 'library', %s, %s)
                """,
                (unrelated_id, library_id + 100_000, now),
            )
        sessions = PostgresAuthSessionService(config, clock=lambda: now)
        actor_session = sessions.issue_session(owner_id)
        target = PostgresAdminAccountRepository(config, clock=lambda: now).create_account(
            actor_account_id=owner_id, actor_session_id=actor_session.session_id, library_id=library_id,
            username_display="Restorable", username_normalized="restorable",
            contact_email="restorable@example.test",
            contact_email_normalized="restorable@example.test",
            capability_keys=("library.browse.read",), invitation=None,
            invitation_expires_at=None, created_at=now, request_ref="member-created",
        )
        session = sessions.issue_session(target.account_id)
        resolver = PostgresCurrentActorResolver(config, session_service=sessions)
        members = PostgresAdminMembersService(config, clock=lambda: now)
        mutations = PostgresAdminMemberMutationService(config, clock=lambda: now)

        def update(*, access, active=True, capabilities=("library.browse.read",)):
            mutations.update_account(
                actor_account_id=owner_id, actor_session_id=actor_session.session_id,
                actor_authenticated_at=now,
                library_id=library_id, target_account_id=target.account_id,
                is_active=active, current_library_access=access,
                capability_keys=capabilities, confirm_disable=not active,
                confirm_remove_access=not access, request_ref="member-updated",
            )

        update(access=False)
        roster = members.load_roster(actor_account_id=owner_id, library_id=library_id)
        assert {member.account_id for member in roster.members} == {owner_id, target.account_id}
        removed = next(member for member in roster.members if member.account_id == target.account_id)
        assert removed.membership_role is None
        assert removed.capability_keys == ()
        assert removed.active_session_count == 1
        actor = resolver.resolve(session.raw_token)
        assert actor.is_authenticated
        assert actor.current_library_id is None

        for action, expected_status in (
            ("library.browse.read", 403),
            ("account.self.profile.read", 200),
            ("auth.session.logout", 200),
        ):
            app = FastAPI()
            app.state.current_actor_resolver = resolver
            app.state.auth_policy_config = {
                "hmac": {"secret": "isolated-policy-key-" * 3, "key_version": 1}
            }

            @app.get("/protected", dependencies=[Depends(require_action(action))])
            async def protected():
                return {"ok": True}

            messages = []

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                messages.append(message)

            asyncio.run(app(
                {
                    "type": "http", "asgi": {"version": "3.0"},
                    "http_version": "1.1", "method": "GET", "scheme": "https",
                    "path": "/protected", "raw_path": b"/protected", "query_string": b"",
                    "headers": [(b"host", b"music.test"), (b"cookie", (
                        f"__Host-album_haven_session={session.raw_token}"
                    ).encode("ascii"))],
                    "client": ("127.0.0.1", 50000), "server": ("music.test", 443),
                }, receive, send,
            ))
            response = next(message for message in messages if message["type"] == "http.response.start")
            assert response["status"] == expected_status, action

        update(access=True)
        assert resolver.resolve(session.raw_token).current_library_id == library_id
        restored = next(
            member for member in members.load_roster(
                actor_account_id=owner_id, library_id=library_id,
            ).members if member.account_id == target.account_id
        )
        assert restored.membership_role == "member"
        assert restored.capability_keys == ("library.browse.read",)
        update(access=False)
        update(access=False, active=False, capabilities=())
        assert sessions.resolve_session(session.raw_token) is None
        disabled = next(
            member for member in members.load_roster(
                actor_account_id=owner_id, library_id=library_id,
            ).members if member.account_id == target.account_id
        )
        assert disabled.account_status == "Disabled"
        assert disabled.membership_role is None
        assert disabled.capability_keys == ()
    finally:
        isolatedPostgres.reset_application_tables(setup_url)


def test_live_missing_album_removal_rechecks_inventory_after_waiting_for_publisher(
    monkeypatch, tmp_path,
):
    from time import monotonic

    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
    from music_app.services.missing_album_removal_postgres import (
        MissingAlbumReappeared,
        PostgresMissingAlbumRemovalService,
    )
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    music_dir = (tmp_path / "Music").resolve()
    album_dir = music_dir / "Owner" / "Republished Album"
    album_dir.mkdir(parents=True)
    old_path = album_dir / "01 Missing.flac"
    new_path = album_dir / "02 New.flac"
    root_id = "removal-snapshot-root"
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
        "MUSIC_DIR": str(music_dir),
        "APP_NAME": "Album Haven",
    }
    removal_started = Event()
    removal_worker = None
    removal_pids = []
    outcomes = []

    def connect_removal(database_url):
        connection = isolatedPostgres._connect(database_url)
        connection.execute("set statement_timeout = '10s'")
        connection.commit()
        removal_pids.append(connection.info.backend_pid)
        removal_started.set()
        return connection

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        PostgresLibraryRootSettingsStore(config).save_settings({
            "main_library_roots": [{
                "id": root_id, "path": str(music_dir), "layout_mode": "artist",
            }],
            "hoarding_library_roots": [],
            "new_arrivals_roots": [],
        })
        PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect).save_snapshot(
            {str(old_path): {
                "path": str(old_path), "mtime": 1.0, "size": 100,
                "album": "Republished Album", "album_artist": "Owner",
                "artist": "Owner feat. Guest", "title": "Republished Track",
                "track_number": 1, "disc_number": 1, "duration_seconds": 60,
                "year": 2026, "edition": "", "album_rating": 0,
                "library_root_id": root_id, "library_root_category": "main_library",
                "exception_type": None,
            }},
            "removal-snapshot-root-identity", 1.0,
            observed_library_root_ids={root_id},
        )
        with isolatedPostgres._connect(setup_url) as connection:
            seeded = connection.execute(
                """
                select file.id as file_id, track.id as track_id,
                       album.id as album_id, album.album_key
                from library.local_track_files file
                join library.local_tracks track on track.id = file.track_id
                join library.local_albums album on album.id = track.album_id
                where file.private_path = %s
                """,
                (str(old_path),),
            ).fetchone()
            connection.execute(
                """
                update library.local_track_files
                set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true'::jsonb)
                where id = %s
                """,
                (seeded["file_id"],),
            )
            featured_before = connection.execute(
                "select artist_id from library.local_album_featured_artists "
                "where album_id = %s order by artist_id",
                (seeded["album_id"],),
            ).fetchall()
        assert featured_before
        assert not old_path.exists()

        def remove_album():
            try:
                outcomes.append(PostgresMissingAlbumRemovalService(
                    config, connect=connect_removal,
                ).confirm_removal(seeded["album_key"]))
            except BaseException as error:
                outcomes.append(error)

        with isolatedPostgres._connect(setup_url) as publisher:
            publisher.execute("set statement_timeout = '10s'")
            publisher.execute(
                "select pg_advisory_xact_lock("
                "hashtext('album-haven:local-inventory-publication'))"
            )
            removal_worker = Thread(target=remove_album)
            removal_worker.start()
            assert removal_started.wait(5), "removal did not connect"
            deadline = monotonic() + 5
            while True:
                waiting = publisher.execute(
                    "select exists(select 1 from pg_locks "
                    "where pid = %s and locktype = 'advisory' and not granted) as waiting",
                    (removal_pids[0],),
                ).fetchone()["waiting"]
                if waiting:
                    break
                assert monotonic() < deadline, "removal did not wait for the publication lock"
                Event().wait(0.01)

            new_path.write_bytes(b"newly published fixture media")
            publisher.execute(
                """
                insert into library.local_track_files (
                  track_id, library_root_id, private_path, metadata
                )
                select track_id, library_root_id, %s,
                       jsonb_set(
                         jsonb_set(metadata, '{scan_cache,stale}', 'false'::jsonb),
                         '{scan_cache,file_entry,path}', to_jsonb(%s::text)
                       )
                from library.local_track_files
                where id = %s
                """,
                (str(new_path), str(new_path), seeded["file_id"]),
            )
        removal_worker.join(15)
        assert not removal_worker.is_alive(), "removal worker did not stop"
        assert len(outcomes) == 1
        assert isinstance(outcomes[0], MissingAlbumReappeared), outcomes

        with isolatedPostgres._connect(setup_url) as connection:
            assert connection.execute(
                "select album_key from library.local_albums where id = %s",
                (seeded["album_id"],),
            ).fetchone()["album_key"] == seeded["album_key"]
            assert connection.execute(
                "select album_id from library.local_tracks where id = %s",
                (seeded["track_id"],),
            ).fetchone()["album_id"] == seeded["album_id"]
            assert connection.execute(
                "select artist_id from library.local_album_featured_artists "
                "where album_id = %s order by artist_id",
                (seeded["album_id"],),
            ).fetchall() == featured_before
            files = connection.execute(
                "select private_path, scan_cache_stale from library.local_track_files "
                "where track_id = %s",
                (seeded["track_id"],),
            ).fetchall()
            assert {row["private_path"]: row["scan_cache_stale"] for row in files} == {
                str(old_path): True, str(new_path): False,
            }
        assert new_path.is_file()
    finally:
        if removal_worker is not None:
            removal_worker.join(15)
            assert not removal_worker.is_alive(), "cannot reset while removal is running"
        isolatedPostgres.reset_application_tables(setup_url)

@pytest.mark.parametrize("existing_row", [False, True])
def test_live_appearance_fixture_restores_exact_row_or_absence_and_rolls_back(monkeypatch, existing_row):
    import shutil
    import subprocess

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    try:
        with isolatedPostgres._connect(setup_url) as connection:
            account = connection.execute("select id, username_normalized from app.accounts where account_kind = 'bootstrap_owner'").fetchone()
            account_id = account["id"]
            other_id = connection.execute("insert into app.accounts (display_name, account_kind, username_display, username_normalized, contact_email, contact_email_normalized) values ('Appearance fixture peer', 'local', 'appearance-fixture-peer', 'appearance-fixture-peer', 'appearance-fixture-peer@example.test', 'appearance-fixture-peer@example.test') returning id").fetchone()["id"]
            connection.execute("insert into app.user_appearance_preferences (account_id, client_profile, main_surface_color, revision) values (%s, 'mobile', '#ABCDEF', 9), (%s, 'desktop', '#654321', 11)", (account_id, other_id))
            if existing_row:
                connection.execute("""insert into app.user_appearance_preferences (
                    account_id, client_profile, main_surface_color, panel_background_color,
                    palette_id, panel_index, player_background_color, player_waveform_fill_color,
                    player_waveform_edge_color, waveform_recent_colors, revision, updated_at
                    ) values (%s, 'desktop', '#123456', '#234567', null, 0,
                              '#345678', '#456789', '#56789A', array['#ABCDEF'], 17, '2020-01-01T00:00:00Z')""", (account_id,))
            before = connection.execute("select to_jsonb(saved) as row from app.user_appearance_preferences saved order by account_id, client_profile").fetchall()
        node = shutil.which("node")
        assert node, "The actual Node fixture helper must be available for this integration contract."
        script = r"""
          import { promisify } from 'node:util';
          import { execFile } from 'node:child_process';
          import { captureAppearanceFixtureSnapshot } from './tests/e2e/helpers/appearanceFixture.js';
          import { resolveIsolatedE2ESetupConnection } from './tests/e2e/helpers/isolatedPostgresConnection.js';
          import { resolvePreferredPsqlCommand } from './tests/e2e/helpers/postgresClientCommand.js';
          const execute = promisify(execFile);
          const [username, accountId, corrupt] = process.argv.slice(1);
          let captured = false;
          const snapshot = await captureAppearanceFixtureSnapshot(username, {
            async execFileAsync(...args) {
              const result = await execute(...args);
              if (!captured && corrupt === 'yes') {
                const value = JSON.parse(result.stdout);
                value.row = { ...(value.row || {}), account_id: Number(accountId),
                  client_profile: 'desktop', main_surface_color: 'invalid-color' };
                result.stdout = JSON.stringify(value);
              }
              captured = true;
              return result;
            },
          });
          const connection = resolveIsolatedE2ESetupConnection(process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL);
          const env = { ...process.env };
          if (connection.password) env.PGPASSWORD = connection.password;
          await execute(resolvePreferredPsqlCommand(), ['--no-psqlrc', '--quiet',
            `--dbname=${connection.databaseTarget}`, '--set=ON_ERROR_STOP=1', '--command',
            `insert into app.user_appearance_preferences as saved (account_id, client_profile, palette_id, revision)
             values (${Number(accountId)}, 'desktop', 'graphite', 1)
             on conflict (account_id, client_profile) do update set palette_id = 'graphite',
               main_surface_color = null, panel_background_color = null, revision = saved.revision + 1`],
            { env, windowsHide: true });
          let failure;
          try { await snapshot.restore(); } catch (error) { failure = error; }
          if (corrupt === 'yes' ? !failure : failure) throw failure || new Error('Invalid restoration must fail atomically.');
        """
        for corrupt in ["no", "yes"]:
            result = subprocess.run([node, "--input-type=module", "-e", script, account["username_normalized"], str(account_id), corrupt],
                                    cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, timeout=30)
            assert result.returncode == 0, result.stderr
            with isolatedPostgres._connect(setup_url) as connection:
                after = connection.execute("select to_jsonb(saved) as row from app.user_appearance_preferences saved order by account_id, client_profile").fetchall()
            if corrupt == "no":
                assert after == before, "restore must include every column, exact revision, and prior absence"
            else:
                target = next(item["row"] for item in after if item["row"]["account_id"] == account_id and item["row"]["client_profile"] == "desktop")
                assert target["palette_id"] == "graphite", "failed insert must roll back the preceding delete"
                assert [item for item in after if item["row"]["account_id"] != account_id or item["row"]["client_profile"] != "desktop"] == [item for item in before if item["row"]["account_id"] != account_id or item["row"]["client_profile"] != "desktop"]
    finally:
        isolatedPostgres.reset_application_tables(setup_url)


@pytest.mark.parametrize("disconnect", [False, True], ids=["release", "session-disconnect"])
def test_live_tag_edit_lease_excludes_recovery_across_connections(watcher_repair_inventory, disconnect):
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository
    repository = PostgresTagEditIntentRepository(watcher_repair_inventory.config)
    lease = repository.intent_lease()
    try:
        intent_id = lease.prepare_intent(library_root_identity="lease-test-root", changes=[{"path": "isolated-track.flac", "old_values": {"title": "Old"}, "requested_values": {"title": "New"}}])
        with repository.claim_unfinished_intent(intent_id, library_root_identity="lease-test-root") as claimed:
            assert claimed is None
        if disconnect:
            lease._connection.close()
        lease.release()
        with repository.claim_unfinished_intent(intent_id, library_root_identity="lease-test-root") as claimed:
            assert claimed["id"] == intent_id
            with repository.claim_unfinished_intent(intent_id, library_root_identity="lease-test-root") as competing:
                assert competing is None
            repository.mark_terminal(intent_id, status="completed")
        with repository.claim_unfinished_intent(intent_id, library_root_identity="lease-test-root") as claimed:
            assert claimed is None
    finally:
        lease.release()


def test_live_accent_folding_migration_recomputes_stored_album_identity(monkeypatch):
    """0118 replaces duplicate_identity_text; rows stored before it must not keep
    0112's old album identity, or Problematic Files would compare stale values."""
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    _drop_application_schemas(setup_url)
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    migration = (
        Path(__file__).resolve().parents[2]
        / "migrations" / "postgres" / "0118_fold_accents_in_duplicate_identity.sql"
    ).read_text(encoding="utf-8")
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute(
            """select library.libraries.id from app.bootstrap_owners
               join library.libraries on library.libraries.owner_account_id = app.bootstrap_owners.account_id
               where app.bootstrap_owners.owner_key = 'local-bootstrap-owner' limit 1"""
        ).fetchone()["id"]
        artist_id = connection.execute(
            "insert into library.local_artists (library_id, artist_key, name) values (%s, 'a', 'A') returning id",
            (library_id,),
        ).fetchone()["id"]
        album_id = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title) values (%s, %s, 'a::b', 'B') returning id",
            (library_id, artist_id),
        ).fetchone()["id"]
        track_id = connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title) values (%s, %s, %s, 't', 'T') returning id",
            (library_id, album_id, artist_id),
        ).fetchone()["id"]
        # The pre-0118 identity kept accents; store a row under it. 0093 defined it with casefold() on
        # PostgreSQL 18 and lower() before it (casefold does not exist there).
        server_version = int(connection.execute("show server_version_num").fetchone()["server_version_num"])
        fold = "casefold" if server_version >= 180000 else "lower"
        connection.execute(f"""
            create or replace function library.duplicate_identity_text(value text)
            returns text language sql immutable parallel safe strict
            set search_path = pg_catalog, pg_temp
            as $$ select btrim(regexp_replace(normalize({fold}(value collate "und-x-icu"), NFC), '[[:space:]]+', ' ', 'g')) $$
        """)
        connection.execute(
            """insert into library.local_track_files (track_id, private_path, metadata)
               values (%s, 'C:/Music/A/B/01.flac', %s::jsonb)""",
            (track_id, '{"scan_cache": {"file_entry": {"album": "Nè Al Cielo"}}}'),
        )
        stored = connection.execute("select scan_file_album_identity from library.local_track_files").fetchone()
        assert stored["scan_file_album_identity"] == "nè al cielo"

        connection.execute(migration)

        stored = connection.execute("select scan_file_album_identity from library.local_track_files").fetchone()
        assert stored["scan_file_album_identity"] == "ne al cielo"


def test_live_duplicate_identity_folds_latin_accents_like_python(monkeypatch):
    from music_app.services.library import _duplicate_album_identity_values

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    pairs = [
        ("Non Al Denaro Non all'amore Nè Al Cielo", "Non al denaro non all'amore né al cielo", True),
        ("Fabrizio  De André", "fabrizio de andre", True),
        ("Ёлка", "Елка", False),
    ]
    with isolatedPostgres._connect(runtime_url) as connection:
        for left, right, same in pairs:
            row = connection.execute(
                "select library.duplicate_identity_text(%s) as left_identity, library.duplicate_identity_text(%s) as right_identity",
                (left, right),
            ).fetchone()
            assert (row["left_identity"] == row["right_identity"]) is same
            assert row["left_identity"] == _duplicate_album_identity_values("Artist", left, 2000)[1]
        valid = connection.execute(
            "select indisvalid from pg_index where indexrelid = 'library.local_track_files_active_duplicate_identity_idx'::regclass"
        ).fetchone()
        assert valid["indisvalid"] is True
def _seed_disc_rating_albums(fixture, albums=None):
    # One snapshot holds every album: each seed replaces the whole library.
    albums = albums or {"All the Wars": (8, 8)}
    entries = [
        entry
        for album, disc_two_ratings in albums.items()
        for entry in [
            {**fixture.entry(f"Owner/{album}/CD1/0{index}.flac", album=album),
             "track_number": index, "disc_number": 1, "disc_number_raw": "1/2", "album_rating": 5}
            for index in (1, 2)
        ] + [
            {**fixture.entry(f"Owner/{album}/CD2/0{index}.flac", album=album),
             "track_number": index, "disc_number": 2, "disc_number_raw": "2/2", "album_rating": rating}
            for index, rating in enumerate(disc_two_ratings, start=1)
        ]
    ]
    fixture.seed(*entries)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute(
            "select library_id, album_key, metadata -> 'tag_album_rating' as tag_rating"
            " from library.local_albums where title = %(title)s",
            {"title": next(iter(albums))},
        ).fetchone()


def _clear_app_ratings(fixture):
    # Publications seed missing ratings; clearing models a library from before.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from app.album_disc_ratings")
        connection.execute("delete from app.album_ratings")


def _album_rating_rows(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return [
            dict(row)
            for row in connection.execute(
                """
                select app.album_ratings.album_key, app.album_ratings.rating, app.album_ratings.provenance,
                       app.album_ratings.account_id = app.bootstrap_owners.account_id as is_owner
                from app.album_ratings
                cross join app.bootstrap_owners
                where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                order by album_key
                """
            ).fetchall()
        ]


def _disc_rating_rows(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return [
            dict(row)
            for row in connection.execute(
                """
                select app.album_disc_ratings.album_key, app.album_disc_ratings.disc_key,
                       app.album_disc_ratings.rating, app.album_disc_ratings.provenance,
                       app.album_disc_ratings.account_id = app.bootstrap_owners.account_id as is_owner
                from app.album_disc_ratings
                cross join app.bootstrap_owners
                where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                order by album_key, disc_key
                """
            ).fetchall()
        ]


def test_live_publication_seeds_only_the_owners_differing_consistent_disc_rating(
    watcher_repair_inventory,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    album = _seed_disc_rating_albums(fixture, {"All the Wars": (8, 8), "Mixed Bonus": (8, 9)})
    assert album["tag_rating"] == 5
    assert _disc_rating_rows(fixture.setup_url) == [
        {"album_key": album["album_key"], "disc_key": "2", "rating": 8,
         "provenance": "file_tag_scan", "is_owner": True},
    ]
    detail = PostgresLibraryBrowseRepository(fixture.config).build_album_detail_payload(
        album["album_key"]
    )
    assert detail["album_preference"]["rating"] == 5
    assert detail["album_preference"]["disc_ratings"] == [{"disc_key": "2", "rating": 8}]


def test_live_a_zero_tag_rating_is_not_rated(watcher_repair_inventory):
    # Production: 27 albums tagged 0 ("not rated" in foobar) showed as failed rating imports.
    fixture = watcher_repair_inventory
    fixture.seed(
        {**fixture.entry("Owner/Machine Head/01.flac", album="Machine Head"), "album_rating": 0},
        {**fixture.entry("Owner/Burn/01.flac", album="Burn"), "album_rating": 7},
    )

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        tags = {
            row["title"]: row["tag"]
            for row in connection.execute(
                "select title, metadata -> 'tag_album_rating' as tag from library.local_albums"
            ).fetchall()
        }
    assert tags == {"Machine Head": None, "Burn": 7}
    assert [(row["album_key"], row["rating"]) for row in _album_rating_rows(fixture.setup_url)] == [
        ("owner::burn", 7),
    ]


def test_live_publication_never_overwrites_an_existing_disc_rating_row(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    album = _seed_disc_rating_albums(fixture)
    _clear_app_ratings(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            """
            insert into app.album_disc_ratings (account_id, library_id, album_key, disc_key, rating, provenance)
            select account_id, %(library_id)s, %(album_key)s, '2', null, 'explicit_clear'
            from app.bootstrap_owners where owner_key = 'local-bootstrap-owner'
            """,
            {"library_id": album["library_id"], "album_key": album["album_key"]},
        )

    _seed_disc_rating_albums(fixture)

    [row] = _disc_rating_rows(fixture.setup_url)
    assert row["rating"] is None
    assert row["provenance"] == "explicit_clear"


def test_live_disc_rating_follows_an_album_key_rename(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    album = _seed_disc_rating_albums(fixture)

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # Production key adoption moves the album rating in the same statement.
        connection.execute(
            """
            with moved_album_rating as (
              update app.album_ratings set album_key = %(new_key)s
              where library_id = %(library_id)s and album_key = %(album_key)s
              returning 1
            )
            update library.local_albums set album_key = %(new_key)s
            where library_id = %(library_id)s and album_key = %(album_key)s
            """,
            {"new_key": "owner::renamed", "library_id": album["library_id"], "album_key": album["album_key"]},
        )

    assert [(row["album_key"], row["rating"]) for row in _disc_rating_rows(fixture.setup_url)] == [
        ("owner::renamed", 8),
    ]


def _find_artist_projections(value):
    if isinstance(value, dict):
        if isinstance(value.get("artist_musicbrainz"), dict):
            yield value["artist_musicbrainz"]
        for item in value.values():
            yield from _find_artist_projections(item)
    elif isinstance(value, list):
        for item in value:
            yield from _find_artist_projections(item)


def test_live_album_details_and_artist_header_show_each_album_s_musicbrainz_artist(watcher_repair_inventory):
    """Each album takes the MusicBrainz artist it certainly matches."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    # D2 S2: the proven albums now form their own groups; the undecided one keeps "Owner".
    fixture.seed(fixture.entry("Owner/North Album/01.flac", album="North Album"), fixture.entry("Owner/South Album/01.flac", album="South Album"),
                 fixture.entry("Owner/Open/01.flac", album="Open"))
    northern, southern = "00000000-0000-4000-8000-000000000a01", "00000000-0000-4000-8000-000000000a02"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        albums = {row["title"]: row for row in connection.execute(
            "select library_id, album_key, artist_id, title from library.local_albums where title in ('North Album', 'South Album')")}
        for mbid, disambiguation in ((northern, "northern band"), (southern, "southern band")):
            connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, disambiguation, refreshed_at)"
                               " values (%s, 'Twin Name', %s, now())", (mbid, disambiguation))
        for title, mbid in (("North Album", northern), ("South Album", southern)):
            connection.execute(
                "insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, tag_differs, matcher_version)"
                " values (%s, %s, %s, %s, 4)", (albums[title]["library_id"], albums[title]["album_key"], mbid, title == "South Album"))
        connection.execute(
            "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, state, decision_source,"
            " evidence_summary) values (%s, %s, 'per_album', 'automatic', 'Your albums belong to 2 MusicBrainz artists.')",
            (albums["North Album"]["library_id"], albums["North Album"]["artist_id"]))
    repository = PostgresLibraryBrowseRepository(fixture.config)

    detail = repository.build_album_detail_payload(albums["South Album"]["album_key"])
    payload = repository.build_selected_artist_payload(query_params={"artist": "Owner"})

    assert detail["musicbrainz_artist"] == {
        "artist_mbid": southern, "musicbrainz_url": f"https://musicbrainz.org/artist/{southern}",
        "canonical_name": "Twin Name", "tag_differs": True,
        "group_label": "Owner (southern band)"}
    identities = [projection["identities"] for projection in _find_artist_projections(payload) if "identities" in projection]
    assert identities and all(
        {(item["artist_mbid"], item["album_count"]) for item in found} == {(northern, 1), (southern, 1)} for found in identities)


# D2 item 3: same-name artists split per album by their MusicBrainz artist (approved b3-3).
_SPLIT_POLAND, _SPLIT_SPAIN, _SPLIT_AVLEN = (
    "6b1f0c2e-1111-4000-8000-0000000000a1", "6b1f0c2e-2222-4000-8000-0000000000a2",
    "0383dadf-2a4e-4d10-a46a-e9e041da8eb3")


def _drain(fixture):
    """The keyed journal drain the writers queue: it publishes the marked albums' split labels (0424)."""
    from music_app.services.gallery_projection_postgres import drain_journaled_relations

    drain_journaled_relations(fixture.config, connect=isolatedPostgres._connect)


def _seed_same_name_split(fixture):
    """"Owner" (per_album): Hunt proven Polish, Sol proven Spanish, Open undecided.
    "Avlen" (matched, one identity): Amber Cry carries a certain identity and is never split."""
    avlen = {**fixture.entry("Avlen/Amber Cry/01.flac", artist="Avlen", album="Amber Cry"), "album_artist": "Avlen"}
    fixture.seed(fixture.entry("Owner/Hunt/01.flac", album="Hunt"), fixture.entry("Owner/Sol/01.flac", album="Sol"),
                 fixture.entry("Owner/Open/01.flac", album="Open"), avlen)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        albums = {row["title"]: row for row in connection.execute(
            "select library_id, album_key, artist_id, title from library.local_albums")}
        for mbid, name, country in ((_SPLIT_POLAND, "Varnok", ("PL", "Poland")),
                                    (_SPLIT_SPAIN, "Varnok", ("ES", "Spain")),
                                    (_SPLIT_AVLEN, "Avlen", ("BR", "Brazil"))):
            connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                               " values (%s, %s, now())", (mbid, name))
            connection.execute("insert into integration.musicbrainz_artist_countries (artist_mbid, country_code,"
                               " country_name, provenance, observed_at) values (%s, %s, %s, 'test', now())",
                               (mbid, *country))
        for title, mbid in (("Hunt", _SPLIT_POLAND), ("Sol", _SPLIT_SPAIN), ("Amber Cry", _SPLIT_AVLEN)):
            connection.execute(
                "insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, matcher_version)"
                " values (%s, %s, %s, 5)", (albums[title]["library_id"], albums[title]["album_key"], mbid))
        for title, state, mbid in (("Hunt", "per_album", None), ("Amber Cry", "matched", _SPLIT_AVLEN)):
            connection.execute(
                "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid, state,"
                " decision_source, evidence_summary) values (%s, %s, %s, %s, 'automatic', 'test')",
                (albums[title]["library_id"], albums[title]["artist_id"], mbid, state))
    _drain(fixture)
    return albums


def _selected_album_names(payload):
    return sorted(album["name"] for group in payload["primary_artist_groups"] for album in group["albums"])


def test_live_the_tree_and_gallery_show_one_row_per_proven_same_name_artist(watcher_repair_inventory):
    from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    _seed_same_name_split(fixture)
    repository = PostgresLibraryBrowseRepository(fixture.config)
    expected = {"Avlen": 1, "Owner": 1, "Owner (Poland)": 1, "Owner (Spain)": 1}

    def counts(sidebar):
        return {item["artist"]: item["count"] for item in sidebar}

    # Every tree: the first screen before the gallery is published, then the published tree's readers.
    assert counts(repository.build_first_start_preview_payload()["artists_sidebar"]) == expected
    ensure_gallery_projection_ready(fixture.config, connect=isolatedPostgres._connect)
    assert counts(repository.build_root_sidebar_payload()["artists_sidebar"]) == expected
    assert counts(repository.build_projected_root_sidebar_payload()["artists_sidebar"]) == expected
    assert counts(repository.build_artist_tree_window_payload()["artists"]) == expected
    page = repository.build_root_startup_preview_payload(query_params={"gallery_page_size": "50"})
    assert {group["artist"]: sorted(album["name"] for album in group["albums"]) for group in page["artist_groups"]} == {
        "Avlen": ["Amber Cry"], "Owner": ["Open"], "Owner (Poland)": ["Hunt"], "Owner (Spain)": ["Sol"]}
    split_group = next(group for group in page["artist_groups"] if group["artist"] == "Owner (Poland)")
    assert (split_group["artist_musicbrainz"]["artist_mbid"], split_group["artist_musicbrainz"]["country"]) == (
        _SPLIT_POLAND, "Poland")


def _narrow_split_groups(fixture, library_id):
    from music_app.services.library_browse_postgres import _split_album_groups_cte_sql

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute(
            "with bootstrap_context as (select %s::bigint as library_id), " + _split_album_groups_cte_sql()
            + " select album_id, artist_id, group_label, artist_mbid::text from split_album_groups"
            " order by album_id", (library_id,)).fetchall()


def _relabel_split(fixture, labels):
    """Replace the seeded identities' country, type and disambiguation: {mbid: (code, name, kind, disambiguation)}."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for mbid, (code, name, kind, disambiguation) in labels.items():
            connection.execute("update integration.musicbrainz_artists set artist_kind = %s, disambiguation = %s"
                               " where mbid = %s", (kind, disambiguation, mbid))
            connection.execute("update integration.musicbrainz_artist_countries set country_code = %s, country_name = %s"
                               " where artist_mbid = %s", (code, name, mbid))


def test_live_the_narrow_split_groups_hold_exactly_the_0192_views_proven_albums(watcher_repair_inventory):
    """The browse queries read their own narrow copy of the view (the view costs ~60 ms per
    query on a full library); it must hold exactly the view's proven albums and identities."""
    fixture = watcher_repair_inventory
    albums = _seed_same_name_split(fixture)
    library_id = albums["Hunt"]["library_id"]
    narrow = _narrow_split_groups(fixture, library_id)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        view = connection.execute(
            "select local_album_id as album_id, local_artist_id as artist_id, artist_mbid::text"
            " from library.local_album_artist_groups where library_id = %s and starts_with(group_key, 'musicbrainz:')"
            " order by local_album_id", (library_id,)).fetchall()
    assert [(row["album_id"], row["artist_id"], row["artist_mbid"]) for row in narrow] == [
        tuple(row.values()) for row in view]
    assert sorted(row["group_label"] for row in narrow) == ["Owner (Poland)", "Owner (Spain)"]


def test_live_split_labels_name_the_full_country_from_its_code_and_keep_a_code_with_no_name(watcher_repair_inventory):
    """A country code shows as the country's name; display only, no data change."""
    fixture = watcher_repair_inventory
    albums = _seed_same_name_split(fixture)
    _relabel_split(fixture, {_SPLIT_POLAND: ("PL", None, "Group", None), _SPLIT_SPAIN: ("ES", None, "Group", None)})
    assert sorted(row["group_label"] for row in _narrow_split_groups(fixture, albums["Hunt"]["library_id"])) == [
        "Owner (Poland)", "Owner (Spain)"]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        stored = connection.execute("select country_code, country_name from integration.musicbrainz_artist_countries"
                                    " where artist_mbid = %s", (_SPLIT_SPAIN,)).fetchone()
    assert (stored["country_code"], stored["country_name"]) == ("ES", None), "the stored data is unchanged"
    # Negative: a code with no English name shows as the code.
    _relabel_split(fixture, {_SPLIT_SPAIN: ("QZ", None, "Group", None)})
    assert sorted(row["group_label"] for row in _narrow_split_groups(fixture, albums["Hunt"]["library_id"])) == [
        "Owner (Poland)", "Owner (QZ)"]


def test_live_split_labels_in_one_country_name_the_type_and_the_disambiguation_only_for_one_type(
    watcher_repair_inventory,
):
    """A same-name person and band are labelled by type when it differs;
    MusicBrainz's disambiguation only when the type is the same too."""
    fixture = watcher_repair_inventory
    albums = _seed_same_name_split(fixture)
    library_id = albums["Hunt"]["library_id"]
    _relabel_split(fixture, {_SPLIT_POLAND: ("US", None, "Person", "the singer"),
                             _SPLIT_SPAIN: ("US", None, "Group", "the band")})
    assert sorted(row["group_label"] for row in _narrow_split_groups(fixture, library_id)) == [
        "Owner (Band)", "Owner (Person)"]
    # Negative: the same country and the same type fall back to the disambiguation.
    _relabel_split(fixture, {_SPLIT_POLAND: ("US", None, "Group", "the 1969 band"),
                             _SPLIT_SPAIN: ("US", None, "Group", "the 1990 band")})
    assert sorted(row["group_label"] for row in _narrow_split_groups(fixture, library_id)) == [
        "Owner (the 1969 band)", "Owner (the 1990 band)"]


def test_live_split_labels_show_a_country_where_known_and_step_down_only_where_labels_collide(watcher_repair_inventory):
    """The identity with a country keeps it; the one
    without falls back to its type, then its disambiguation, stepping down only on a collision."""
    fixture = watcher_repair_inventory
    albums = _seed_same_name_split(fixture)
    library_id = albums["Hunt"]["library_id"]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from integration.musicbrainz_artist_countries where artist_mbid = %s", (_SPLIT_POLAND,))
    _relabel_split(fixture, {_SPLIT_POLAND: ("PL", None, "Group", "progressive rock band from Poland"),
                             _SPLIT_SPAIN: ("ES", None, "Group", "Spanish fusion band")})
    assert sorted(row["group_label"] for row in _narrow_split_groups(fixture, library_id)) == [
        "Owner (Band)", "Owner (Spain)"]
    # Negative: two bands with no country would both read "(Band)", so both step down to their
    # disambiguation; a type that tells them apart is kept.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from integration.musicbrainz_artist_countries where artist_mbid = %s", (_SPLIT_SPAIN,))
    assert sorted(row["group_label"] for row in _narrow_split_groups(fixture, library_id)) == [
        "Owner (Spanish fusion band)", "Owner (progressive rock band from Poland)"]
    _relabel_split(fixture, {_SPLIT_SPAIN: ("ES", None, "Person", "Spanish fusion band")})
    assert sorted(row["group_label"] for row in _narrow_split_groups(fixture, library_id)) == [
        "Owner (Band)", "Owner (Person)"]


def test_live_split_labels_show_the_musicbrainz_area_where_no_country_is_known(watcher_repair_inventory):
    """0257: a same-name band is labelled by the country name, else the area MusicBrainz gives,
    then the type."""
    fixture = watcher_repair_inventory
    albums = _seed_same_name_split(fixture)
    library_id = albums["Hunt"]["library_id"]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from integration.musicbrainz_artist_countries where artist_mbid = %s", (_SPLIT_POLAND,))
        connection.execute("update integration.musicbrainz_artists set area_name = 'Crale', artist_kind = 'Group'"
                           " where mbid = %s", (_SPLIT_POLAND,))
        connection.execute("update integration.musicbrainz_artists set area_name = 'Madrid', artist_kind = 'Group'"
                           " where mbid = %s", (_SPLIT_SPAIN,))
    assert sorted(row["group_label"] for row in _narrow_split_groups(fixture, library_id)) == [
        "Owner (Crale)", "Owner (Spain)"], "a known country wins over its own area"
    # Negative: no country and no area falls back to the type, as before.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update integration.musicbrainz_artists set area_name = null where mbid = %s", (_SPLIT_POLAND,))
    assert sorted(row["group_label"] for row in _narrow_split_groups(fixture, library_id)) == [
        "Owner (Band)", "Owner (Spain)"]


def test_live_the_plain_row_holds_only_undecided_albums_and_is_gone_when_every_album_is_matched(
    watcher_repair_inventory,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    albums = _seed_same_name_split(fixture)
    repository = PostgresLibraryBrowseRepository(fixture.config)
    sidebar = {item["artist"]: item["count"] for item in repository.build_root_sidebar_payload()["artists_sidebar"]}
    assert (sidebar.get("Owner"), sidebar.get("Owner (Poland)"), sidebar.get("Owner (Spain)")) == (1, 1, 1)
    with isolatedPostgres._connect(fixture.setup_url) as connection:  # The undecided album is matched too.
        connection.execute(
            "insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, matcher_version)"
            " values (%s, %s, %s, 5)", (albums["Open"]["library_id"], albums["Open"]["album_key"], _SPLIT_POLAND))
    _drain(fixture)
    sidebar = {item["artist"]: item["count"] for item in repository.build_root_sidebar_payload()["artists_sidebar"]}
    assert "Owner" not in sidebar
    assert (sidebar.get("Owner (Poland)"), sidebar.get("Owner (Spain)")) == (2, 1)


def test_live_selecting_a_split_row_shows_only_that_artist_and_the_plain_name_keeps_the_undecided(
    watcher_repair_inventory,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    _seed_same_name_split(fixture)
    repository = PostgresLibraryBrowseRepository(fixture.config)

    for tier in ({}, {"payload_tier": "gallery_summary"}):
        poland = repository.build_selected_artist_payload(query_params={"artist": "Owner (Poland)", **tier})
        plain = repository.build_selected_artist_payload(query_params={"artist": "Owner", **tier})
        avlen = repository.build_selected_artist_payload(query_params={"artist": "Avlen", **tier})
        assert (poland["selected_artist"], _selected_album_names(poland)) == ("Owner (Poland)", ["Hunt"]), tier
        assert (plain["selected_artist"], _selected_album_names(plain)) == ("Owner", ["Open"]), tier
        # A matched artist is never split, even with a certain identity on its album.
        assert (avlen["selected_artist"], _selected_album_names(avlen)) == ("Avlen", ["Amber Cry"]), tier
    assert poland["primary_artist_groups"][0]["artist_musicbrainz"]["artist_mbid"] == _SPLIT_POLAND
    assert "identities" in plain["primary_artist_groups"][0]["artist_musicbrainz"]


def test_live_the_artist_statements_return_the_same_rows_reading_only_their_own_split_groups(
    watcher_repair_inventory, monkeypatch,
):
    """A split artist, a matched one and both together: each artist statement returns what it returned while it
    read every split artist's groups of the library."""
    from music_app.services import library_browse_postgres as browse

    fixture = watcher_repair_inventory
    _seed_same_name_split(fixture)
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    state = {"visible_library_categories": ["main_library", "new_arrivals", "hoard"]}

    def read():
        return {(loader, tuple(options), tuple(artists)): [dict(row) for row in getattr(repository, loader)(list(artists), state, **options)]
                for artists in (["Owner"], ["Avlen"], ["Owner", "Avlen"])
                for loader, options in (("_load_selected_artist_rows", {}), ("_load_selected_artist_preview_rows", {}),
                                        ("_load_selected_artist_preview_rows", {"keep_split_groups": True}),
                                        ("_load_artist_preview_rows", {}), ("_load_artist_preview_rows", {"family_only": True}))}

    narrowed = read()
    monkeypatch.setattr(browse, "_TARGET_ARTISTS_SPLIT_FILTER", "")
    assert "target_artists.id from target_artists" not in browse._selected_artist_preview_sql()
    assert read() == narrowed
    labels = {row["artist_name"] for row in narrowed[("_load_selected_artist_preview_rows", ("keep_split_groups",), ("Owner", "Avlen"))]}
    assert {"Owner (Poland)", "Owner (Spain)", "Avlen"} <= labels, "the split rows are among those compared"


def test_live_the_artist_statements_return_the_same_rows_reading_the_artist_facts_once_per_artist(
    watcher_repair_inventory, monkeypatch,
):
    """An artist with a certain Discogs identity and one settled as a collaboration, alone and together with a split
    artist: each artist statement returns what it returned while every album row read those facts by key."""
    from music_app.services import library_browse_postgres as browse

    fixture = watcher_repair_inventory
    albums = _seed_same_name_split(fixture)
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    state = {"visible_library_categories": ["main_library", "new_arrivals", "hoard"]}
    once_per_artist = browse._artist_musicbrainz_projection_joins_sql

    def read():
        return {(loader, tuple(options), tuple(artists)): [dict(row) for row in getattr(repository, loader)(list(artists), state, **options)]
                for artists in (["Owner"], ["Avlen"], ["Owner", "Avlen"])
                for loader, options in (("_load_selected_artist_rows", {}), ("_load_selected_artist_preview_rows", {}),
                                        ("_load_selected_artist_preview_rows", {"keep_split_groups": True}),
                                        ("_load_artist_preview_rows", {}), ("_load_artist_preview_rows", {"family_only": True}))}

    def read_both_ways():
        monkeypatch.setattr(browse, "_artist_musicbrainz_projection_joins_sql", once_per_artist)
        assert "left join target_artist_facts" in browse._selected_artist_preview_sql()
        once = read()
        monkeypatch.setattr(browse, "_artist_musicbrainz_projection_joins_sql",
                            lambda **names: once_per_artist(**{**names, "target_artist_facts": False}))
        assert "left join target_artist_facts" not in browse._selected_artist_preview_sql()
        assert read() == once
        return [row for rows in once.values() for row in rows]

    avlen, owner = albums["Amber Cry"], albums["Hunt"]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("insert into integration.discogs_artists (id, name, country, refreshed_at)"
                           " values (53, 'Avlen', 'BR', now()), (54, 'Owner', 'PL', now())")
        connection.execute(
            "insert into library.local_artist_discogs_identities (library_id, local_artist_id, state, discogs_artist_id,"
            " source, genres, observed_at) values (%s, %s, 'found', 53, 'discogs_fallback', '{Rock}', now()),"
            " (%s, %s, 'found', 54, 'discogs_fallback', '{Folk}', now())",
            (avlen["library_id"], avlen["artist_id"], owner["library_id"], owner["artist_id"]))
        connection.commit()
    rows = read_both_ways()
    assert {row["artist_discogs_identity_id"] for row in rows} == {53, 54}
    assert {(row["artist_discogs_country"], tuple(row["artist_discogs_genres"])) for row in rows} == {
        ("BR", ("Rock",)), ("PL", ("Folk",))}
    assert all(row["artist_collaboration"] is None for row in rows)

    credit = [{"artist_mbid": _SPLIT_AVLEN, "name": "Avlen", "artist_name": "Avlen", "join_phrase": " & "},
              {"artist_mbid": _SPLIT_SPAIN, "name": "Varnok", "artist_name": "Varnok", "join_phrase": ""}]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_artist_musicbrainz_matches set state = 'collaboration',"
                           " artist_mbid = null, confidence = 0 where local_artist_id = %s", (avlen["artist_id"],))
        connection.execute(
            "insert into library.local_artist_musicbrainz_collaborations (library_id, local_artist_id, credit,"
            " album_evidence, status, matched_at) values (%s, %s, %s::jsonb, '[]'::jsonb, 'auto', now())",
            (avlen["library_id"], avlen["artist_id"], json.dumps(credit)))
        connection.commit()
    rows = read_both_ways()
    assert [row["artist_collaboration"] for row in rows if row["artist_collaboration"]], "a collaboration is compared"
    assert all(row["artist_collaboration"] == credit for row in rows if row["artist_collaboration"])


def test_live_album_details_and_search_carry_the_split_group(watcher_repair_inventory):
    from music_app.services.artist_labels import attach_artist_labels
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository, _root_sidebar_view_state

    fixture = watcher_repair_inventory
    albums = _seed_same_name_split(fixture)
    repository = PostgresLibraryBrowseRepository(fixture.config)

    hunt = repository.build_album_detail_payload(albums["Hunt"]["album_key"])
    angels = repository.build_album_detail_payload(albums["Amber Cry"]["album_key"])
    open_album = repository.build_album_detail_payload(albums["Open"]["album_key"])
    assert hunt["musicbrainz_artist"]["group_label"] == "Owner (Poland)"
    assert hunt["album_artist"] == "Owner", "the tag stays the tag"
    assert "group_label" not in angels["musicbrainz_artist"]
    assert "musicbrainz_artist" not in open_album

    rows = repository._load_search_rows("Owner", _root_sidebar_view_state({}))
    assert {row["album_title"]: row["artist_name"] for row in rows if row["search_partition"] == "active"} == {
        "Hunt": "Owner (Poland)", "Sol": "Owner (Spain)", "Open": "Owner"}
    # The tree, the gallery and album details show one label: the group's qualifier, for the named artists only.
    for named in ({"artists": [{"artist": "Owner (Poland)"}, {"artist": "Owner (Spain)"}, {"artist": "Owner"}]},
                  {"album": hunt, "artists": [{"artist": "Owner (Spain)"}]}):
        assert attach_artist_labels(fixture.config, named)["artist_labels"] == {
            "split_artists": {"Owner (Poland)": "Poland", "Owner (Spain)": "Spain"}}


def test_live_every_publication_seeds_missing_ratings_and_never_overwrites_the_app(
    watcher_repair_inventory,
):
    # sandbox6, 2026-10-27: a republication re-keyed albums without seeding.
    fixture = watcher_repair_inventory
    album = _seed_disc_rating_albums(fixture)

    assert _album_rating_rows(fixture.setup_url) == [
        {"album_key": album["album_key"], "rating": 5, "provenance": "file_tag_scan", "is_owner": True},
    ]
    assert _disc_rating_rows(fixture.setup_url) == [
        {"album_key": album["album_key"], "disc_key": "2", "rating": 8,
         "provenance": "file_tag_scan", "is_owner": True},
    ]

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            "update app.album_ratings set rating = null, provenance = 'explicit_clear'"
        )
        connection.execute(
            "update app.album_disc_ratings set rating = 9, provenance = 'explicit_import'"
        )
    _seed_disc_rating_albums(fixture)

    assert [(row["rating"], row["provenance"]) for row in _album_rating_rows(fixture.setup_url)] == [
        (None, "explicit_clear"),
    ]
    assert [(row["rating"], row["provenance"]) for row in _disc_rating_rows(fixture.setup_url)] == [
        (9, "explicit_import"),
    ]


def test_live_watcher_publication_imports_a_rating_tagged_outside_the_app(
    watcher_repair_inventory,
):
    # sandbox6: Portal of I was tagged in another player and only the watcher saw it.
    fixture = watcher_repair_inventory
    first = {**fixture.entry("Owner/Portal/01.flac", album="Portal"), "album_rating": None}
    second = {**fixture.entry("Owner/Portal/02.flac", album="Portal"), "track_number": 2, "album_rating": None}
    fixture.seed(first, second)
    assert _album_rating_rows(fixture.setup_url) == []

    tagged = {**second, "album_rating": 6}
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={tagged["path"]: tagged},
    )
    # Another watcher event for the untagged member keeps the album's tag rating.
    retitled = {**first, "title": "Retitled"}
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={retitled["path"]: retitled},
    )

    assert _album_rating_rows(fixture.setup_url) == [
        {"album_key": "owner::portal", "rating": 6, "provenance": "file_tag_scan", "is_owner": True},
    ]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute(
            "select metadata -> 'tag_album_rating' as tag from library.local_albums where album_key = 'owner::portal'"
        ).fetchone()["tag"] == 6


def test_live_an_app_rating_that_differs_from_the_file_tag_wins_and_is_no_problem(
    watcher_repair_inventory,
):
    """The app rating is the one shown; a differing file rating tag stays in the data for information only."""
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
        invalidate_postgres_utility_projection_cache,
    )

    fixture = watcher_repair_inventory
    _seed_disc_rating_albums(
        fixture, {"Differs": (5, 5), "Agrees": (5, 5), "Cleared": (5, 5), "Untagged": (5, 5)},
    )
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # A good cover leaves a rating mismatch as the only problem there could be.
        connection.execute(
            "update library.local_albums set cover_path = 'cover.jpg', metadata = metadata"
            " || '{\"local_cover_width\": 1200, \"local_cover_height\": 1200}'::jsonb"
        )
        connection.execute("update app.album_ratings set rating = 8 where album_key = 'owner::differs'")
        connection.execute(
            "update app.album_ratings set rating = null, provenance = 'explicit_clear'"
            " where album_key = 'owner::cleared'"
        )
        connection.execute(
            "update library.local_albums set metadata = metadata - 'tag_album_rating'"
            " where album_key = 'owner::untagged'"
        )
        connection.execute("update app.album_ratings set rating = 3 where album_key = 'owner::untagged'")
    invalidate_postgres_utility_projection_cache()
    repository = PostgresLibraryBrowseRepository(fixture.config)

    items = repository.build_problematic_files_payload()["items"]
    page = repository.build_problematic_files_page(limit=50)

    assert not {"Differs", "Agrees", "Cleared", "Untagged"} & {item["name"] for item in items}
    assert not {"Differs", "Agrees", "Cleared", "Untagged"} & {item["name"] for item in page["items"]}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute(
            "select metadata -> 'tag_album_rating' as tag from library.local_albums where album_key = 'owner::differs'"
        ).fetchone()["tag"] == 5, "the file's rating tag left the data"


def test_live_tag_save_moves_duplicate_badges_at_once_and_keeps_untouched_albums_cached(
    watcher_repair_inventory, monkeypatch,
):
    """FTC-TAGS-015: a save keeps the duplicate projections, so the next search and artist
    view stay fast. An edit that creates a duplicate pair badges both albums at once; the edit
    that breaks it clears the badge on the album left behind at once."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services.cache import persist_structural_tag_edit_for_config

    fixture = watcher_repair_inventory
    monkeypatch.setattr(browse.problematic_index, "queue_maintenance", lambda repository: None)
    browse.invalidate_postgres_utility_projection_cache()

    def tagged(relative, album):
        entry = fixture.entry(relative, artist="Twin", album=album)
        entry.update(album_artist="Twin", year=2001)
        return entry

    first = tagged("Twin/One/01.flac", "Same Release")
    second = tagged("Twin/Two/01.flac", "Other Release")
    bystander = fixture.entry("Bystander/Kept/01.flac", artist="Bystander", album="Kept")
    bystander["album_artist"] = "Bystander"
    fixture.seed(first, second, bystander)
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)

    def album_key(entry):
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            return connection.execute(
                """
                select albums.album_key from library.local_track_files files
                join library.local_tracks tracks on tracks.id = files.track_id
                join library.local_albums albums on albums.id = tracks.album_id
                where files.private_path = %(path)s and files.scan_cache_stale is false
                """,
                {"path": entry["path"]},
            ).fetchone()["album_key"]

    def badges():
        albums = [{"key": album_key(entry)} for entry in (first, second, bystander)]
        repository._attach_duplicate_sources(albums)
        return [bool(album.get("has_duplicate_files")) for album in albums]

    def save(entry, **changes):
        updated = {**entry, **changes}
        persist_structural_tag_edit_for_config(
            fixture.config, changed_paths={entry["path"]}, previous_file_entries={entry["path"]: dict(entry)},
            updated_file_entries={entry["path"]: updated}, changed_field_names=set(changes),
        )
        # The save task's finalize refreshes again after the persistence step did.
        browse.refresh_postgres_utility_projections_after_edit(
            fixture.config, track_paths={entry["path"]}, previous_entries=[dict(entry)],
        )
        entry.update(updated)

    def cached_absence_keys():
        cached = repository._get_cached_utility_projection("duplicate-absence")
        return set(cached["albums"]) if cached else set()

    def save_keeps_untouched_albums_cached(entry, **changes):
        bystander_key = album_key(bystander)
        save(entry, **changes)
        assert bystander_key in cached_absence_keys(), "The save kept the untouched album's cached absence."

    assert badges() == [False, False, False]
    save_keeps_untouched_albums_cached(second, album="Same Release")
    assert badges() == [True, True, False], "Creating a duplicate pair badges both albums at once."
    save_keeps_untouched_albums_cached(second, album="Other Release")
    assert badges() == [False, False, False], "Breaking the pair clears the remaining album's badge at once."
    browse.invalidate_postgres_utility_projection_cache()


def test_live_pool_hands_no_session_state_to_the_next_borrower(monkeypatch):
    """0.11.45 left one borrower's autocommit, and could leave its session lock, for the next one."""
    from time import monotonic, sleep

    from music_app.services import postgres_connections

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    lock_key = 611_450_045
    postgres_connections.close_pools()
    try:
        with postgres_connections.leased_connection(runtime_url) as first:
            first.autocommit = True
            first_backend = first.execute("select pg_backend_pid() as pid").fetchone()["pid"]

        with postgres_connections.leased_connection(runtime_url) as following:
            assert following.execute("select pg_backend_pid() as pid").fetchone()["pid"] == first_backend
            assert following.autocommit is False
            statement = "select pg_current_xact_id()::text as xact"
            transaction = following.execute(statement).fetchone()["xact"]
            assert following.execute(statement).fetchone()["xact"] == transaction, "one transaction, not autocommit"

        with postgres_connections.session_connection(runtime_url) as holder:
            holder.execute("select pg_advisory_lock(%s)", (lock_key,))
            # Returned without unlocking, as a failed unlock does.

        with isolatedPostgres._connect(setup_url) as observer:
            released_by = monotonic() + 5
            while not observer.execute(
                "select pg_try_advisory_lock(%s) as acquired", (lock_key,)
            ).fetchone()["acquired"]:
                assert monotonic() < released_by, "the session lock outlived its lease"
                sleep(0.05)
    finally:
        postgres_connections.close_pools()


def test_live_reconciliation_owner_replays_journaled_albums_so_tag_edits_resume(watcher_repair_inventory):
    """FTC-GALLERY-STARTUP-005Q: with the compatibility evidence missing and an old writer's album change
    journaled, readiness serves the stored relation rows and edits wait; the background owner replays the
    journaled album, after which nothing is due and readiness is healthy again."""
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import scoped_relation_projection as scoped
    from music_app.services.relation_reconciliation import RelationReconciliationOwner

    fixture = watcher_repair_inventory
    fixture.seed(
        fixture.entry("Owner/Album One/01.flac", artist="Owner", album="Album One"),
        fixture.entry("Guest/Album Two/01.flac", artist="Guest", album="Album Two"),
    )
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        freeze_legacy_copy(connection)
        connection.execute("delete from library.local_relation_compatibility_state")
        connection.execute("""
            update library.local_albums albums set artist_id = other.id
            from library.local_artists other
            where albums.id = (select max(id) from library.local_albums)
              and other.library_id = albums.library_id and other.id <> albums.artist_id
              and other.id = (select min(id) from library.local_artists where id <> albums.artist_id
                              and library_id = albums.library_id)
        """)
    assert scoped.relation_reconciliation_due(fixture.config)

    # Without compatibility evidence the normalized rows are not published either: readiness reports the
    # readable refusal and start-up hands the replay to the owner.
    with pytest.raises(relations.RelationReconciliationRequired, match="before editing tags"):
        relations.ensure_relation_projection_ready(fixture.config)

    reconciled = []
    owner = RelationReconciliationOwner(fixture.config, reconciled=lambda: reconciled.append(True))
    assert owner.run_once()

    assert not scoped.relation_reconciliation_due(fixture.config)
    assert relations.ensure_relation_projection_ready(fixture.config)["rebuild_reason"] == "healthy"


def _statement_recording_connect(connect, statements):
    """``connect`` whose connections record every statement they execute."""

    class Recording:
        def __init__(self, connection):
            self._connection = connection

        def __enter__(self):
            self._connection.__enter__()
            return self

        def __exit__(self, *exc_info):
            return self._connection.__exit__(*exc_info)

        def execute(self, query, *args, **kwargs):
            statements.append(str(query))
            return self._connection.execute(query, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._connection, name)

    return lambda database_url: Recording(connect(database_url))


def test_live_relation_snapshot_decodes_stay_on_start_up_and_saves_never_rebuild_the_whole_library(
        watcher_repair_inventory, monkeypatch):
    """FTC-GALLERY-STARTUP-005Q / FTC-TAGS-026P: the whole relation snapshot (every stored view and artist search
    row) is decoded at most once per start, twice when a replay runs, and never on a request, save, watcher or
    reconciliation-job path. A structural save's queued relation work replays its albums; it never rebuilds the
    whole library's relations."""
    import logging
    from types import SimpleNamespace

    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import scoped_relation_projection as scoped
    from music_app.services import state
    from music_app.services.relation_reconciliation import RelationReconciliationOwner

    fixture = watcher_repair_inventory
    entries = [
        fixture.entry("Owner/Album One/01.flac", artist="Owner", album="Album One"),
        fixture.entry("Guest/Album Two/01.flac", artist="Guest", album="Album Two"),
        # Guest keeps an album after the save below moves Album Two, so its artist row stays (0431 retires an
        # artist left with nothing) for the later move.
        fixture.entry("Guest/Album Three/01.flac", artist="Guest", album="Album Three"),
    ]
    fixture.seed(*entries)
    decodes = []
    snapshot_sql = relations._load_relation_projection_sql

    def counted_snapshot_sql():
        decodes.append(True)
        return snapshot_sql()

    def whole_library(*_args, **_kwargs):
        pytest.fail("a save or start-up path rebuilt the whole library's relations")

    monkeypatch.setattr(relations, "_load_relation_projection_sql", counted_snapshot_sql)
    monkeypatch.setattr(relations, "build_relation_views_from_postgres_rows", whole_library)
    monkeypatch.setattr(relations, "load_relation_source_rows_sql", whole_library)
    app = SimpleNamespace(config=fixture.config, library_state={}, logger=logging.getLogger("test"),
                          relation_projection_startup_started_at=None)

    def start_up():
        decodes.clear()
        state.ensure_runtime_relation_projection_ready(app)
        return len(decodes)

    assert start_up() <= 1, "one snapshot decode per process start"

    # A structural save (an album moves to another artist) and the relation work it queues.
    decodes.clear()
    moved = {**entries[1], "artist": "Owner", "album_artist": "Owner", "mtime": entries[1]["mtime"] + 1}
    fixture.adapter.persist_targeted_inventory_mutation(root_id="repair-main", active_file_entries={moved["path"]: moved})
    state._run_scheduled_relation_projection_rebuild(fixture.config, logging.getLogger("test"), "structural_tag_edit")
    gallery.ensure_gallery_projection_ready(fixture.config)
    assert decodes == [], "a save and its queued relation and gallery work decode no whole snapshot"

    # A start with journaled albums to replay, then the reconciliation job.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_albums set artist_id = artist_id where id = (select min(id) from library.local_albums)")
    assert start_up() <= 2, "two snapshot decodes when a replay runs"
    decodes.clear()
    RelationReconciliationOwner(fixture.config, reconciled=lambda: None).run_once()
    assert decodes == [], "with the start-up replay caught up, the reconciliation job decodes no whole snapshot"
    assert not scoped.relation_reconciliation_due(fixture.config)

    # A journaled save the job replays with the compatibility evidence current: by key, with no stored legacy
    # views decode and no compatibility views call.
    legacy_decodes, statements = [], []
    stored_legacy_views = scoped._stored_legacy_views
    monkeypatch.setattr(scoped, "_stored_legacy_views", lambda *args: legacy_decodes.append(True) or stored_legacy_views(*args))
    recording_connect = _statement_recording_connect(relations._connect, statements)
    monkeypatch.setattr(relations, "_connect", recording_connect)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # An old writer moves one album to the other artist: its trigger journals the album.
        connection.execute("""
            update library.local_albums albums set artist_id = other.id
            from library.local_artists other
            where albums.id = (select max(id) from library.local_albums)
              and other.library_id = albums.library_id and other.id <> albums.artist_id
              and other.id = (select min(id) from library.local_artists where id <> albums.artist_id
                              and library_id = albums.library_id)
        """)
    assert scoped.relation_reconciliation_plan(fixture.config) == {"action": "replay"}
    decodes.clear()
    RelationReconciliationOwner(fixture.config, reconciled=lambda: None).run_once()
    assert not scoped.relation_reconciliation_due(fixture.config), "the journaled album replayed"
    assert decodes == [] and legacy_decodes == [], "the keyed replay decodes no snapshot and no stored legacy views"
    assert not [sql for sql in statements if "local_relation_compatibility_views" in sql], (
        "the keyed replay never builds the compatibility views")

    # Missing evidence runs the backfill once for that evidence state: a failure parks it, and neither a retry
    # nor a restarted owner runs it again; its phases show in /status.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        freeze_legacy_copy(connection)
    # A database from before 0312 held that copy all along; the gallery catches up with the write that put it there.
    gallery.ensure_gallery_projection_ready(fixture.config)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from library.local_relation_compatibility_state")
    preparations, reported = [], []

    def failing_preparation(*_args, **_kwargs):
        preparations.append(True)
        raise RuntimeError("shadow check failed")

    monkeypatch.setattr(scoped, "_prepare_compatibility_in_transaction", failing_preparation)
    plan = scoped.relation_reconciliation_plan(fixture.config)
    assert plan["action"] == "backfill" and plan["attempted"] is None
    owner = RelationReconciliationOwner(fixture.config, reconciled=lambda: None, progress=reported.append)
    with pytest.raises(relations.RelationInitializationRequired, match="shadow check failed"):
        owner.run_once()
    with pytest.raises(relations.RelationInitializationRequired, match="already ran.*shadow check failed"):
        owner.run_once()
    with pytest.raises(relations.RelationInitializationRequired, match="already ran"):
        RelationReconciliationOwner(fixture.config, reconciled=lambda: None).run_once()
    assert preparations == [True], "one backfill per evidence state, not one per retry or restart"
    assert [update["state"] for update in reported][-1] == "parked"
    assert [update.get("phase") for update in reported] == [
        "Reading the published relations", "Reading the published relations"], "its phase, then where it parked"
    assert scoped.relation_reconciliation_plan(fixture.config)["attempted"]["status"] == "parked"
    # The owner's retry forgets the attempt, so the backfill may run again for the same evidence state.
    scoped.forget_compatibility_backfill_attempt(fixture.config)
    assert scoped.relation_reconciliation_plan(fixture.config)["attempted"] is None
    monkeypatch.undo()
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # The explicit initialization's outcome, for the rest of this test: evidence for the published index.
        connection.execute("update library.libraries set metadata = metadata - 'relation_compatibility_backfill'")
    scoped.prepare_relation_compatibility(fixture.config)
    assert not scoped.relation_reconciliation_due(fixture.config)
    monkeypatch.setattr(relations, "_load_relation_projection_sql", counted_snapshot_sql)
    monkeypatch.setattr(relations, "build_relation_views_from_postgres_rows", whole_library)
    monkeypatch.setattr(relations, "load_relation_source_rows_sql", whole_library)

    # The index waits for reconciliation (no compatibility evidence): a save defers its relation publication but
    # still publishes its own albums' gallery membership, by key, with no whole snapshot decode or build.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from library.local_relation_compatibility_state")
    decodes.clear()
    regrouped = {**entries[0], "artist": "Regrouped", "album_artist": "Regrouped", "mtime": entries[0]["mtime"] + 1}
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={regrouped["path"]: regrouped})
    assert decodes == [], "a deferred save publishes its gallery membership without a whole snapshot decode"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        members = {(row["album_key"], row["artist_id"]) for row in connection.execute(
            "select distinct album_key, artist_id from library.gallery_membership_entries "
            "where album_key like '%%album one'").fetchall()}
        # Under its new artist only, in every published scope: the old album key left with its old grouping.
        assert members == {("regrouped::album one", "name:regrouped")}, members
        assert connection.execute("select count(*) as n from library.local_relation_dirty_albums").fetchone()["n"], (
            "the relation publication stays journaled for the replay")

    # An index never initialized: a structural save leaves its albums journaled for the start-up owner.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from library.local_relation_projection_state")
    decodes.clear()
    moved_back = {**moved, "artist": "Guest", "album_artist": "Guest", "mtime": moved["mtime"] + 1}
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={moved_back["path"]: moved_back})
    state._run_scheduled_relation_projection_rebuild(fixture.config, logging.getLogger("test"), "structural_tag_edit")
    assert decodes == [], "a save on an uninitialized index decodes no whole snapshot and builds nothing"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select count(*) as n from library.local_relation_dirty_albums").fetchone()["n"], (
            "the save's albums stay journaled for initialization")


def test_live_artist_loose_read_shows_a_track_that_became_loose_before_the_drain(watcher_repair_inventory, monkeypatch):
    """Owner report (11-29): the artist's keyed Loose Tracks read (0300) served stored rows only, so a track that
    had just become loose was missing ("Nothing found") until the background drain wrote its row. Marked tracks
    are read fresh by key; the read never waits for, or performs, the drain."""
    from starlette.datastructures import QueryParams

    from music_app.services import library_browse_postgres as browse, loose_track_store

    fixture = watcher_repair_inventory
    album = fixture.entry("Fresh Loose/Album/01.flac", artist="Fresh Loose", album="Album")
    album["album_artist"] = "Fresh Loose"
    other = fixture.entry("Artist 000/Album 000/01.flac", artist="Artist 000", album="Album 000")
    fixture.seed(album, other)
    repository = _prepare_store(fixture)
    monkeypatch.setattr(browse.PostgresLibraryBrowseRepository, "queue_utility_projection_prewarm", lambda self, kind: None)
    monkeypatch.setattr(loose_track_store, "drain", lambda *args, **kwargs: pytest.fail("a read never drains here"))

    loose = {**album, "album": "", "exception": "Non-album rarity", "mtime": album["mtime"] + 1}
    fixture.adapter.persist_targeted_inventory_mutation(root_id="repair-main", active_file_entries={loose["path"]: loose})
    assert _marks(fixture), "the change waits for the drain"

    payload = repository.build_selected_artist_payload(
        query_params=QueryParams("surface=albums&artist=Fresh Loose&include_non_album=1"), library_state={})
    assert [track.get("title") for track in payload["non_album_tracks"]] == [loose["title"]]


@pytest.mark.parametrize("track_artists", [
    ("Odric Vale", "Senna Hollis", "Odric Vale"),
    ("Odric Vale", "Senna Hollis", "Odric Vale", "Senna Hollis"),
])
@pytest.mark.parametrize("publication", ["full-scan", "watcher"])
def test_live_joint_album_artist_credit_never_becomes_an_artist(watcher_repair_inventory, track_artists, publication):
    # ID-009 (owner, 2026-11-29): an "A / B" album credit never appears as a third artist.
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    entries = [
        {**fixture.entry(f"Cases/Shared/Joint Credit/0{index}.flac", artist=artist, album="Joint Credit"),
         "album_artist": "Odric Vale / Senna Hollis", "track_number": index}
        for index, artist in enumerate(track_artists, start=1)
    ]
    # As in one shared folder of unrelated releases: another artist's album beside it.
    neighbour = {**fixture.entry("Cases/Shared/Neighbour Record/01.flac", artist="Tamsin Oakhurst", album="Neighbour Record"),
                 "album_artist": "Tamsin Oakhurst"}
    entries.append(neighbour)
    if publication == "full-scan":
        fixture.seed(*entries)
    else:
        fixture.seed(fixture.entry("Owner/Baseline/01.flac", album="Baseline"))
        _live_reconcile(fixture, {entry["path"]: entry for entry in entries},
                        *dict.fromkeys(Path(entry["path"]).parent for entry in entries))
    _finish_live_reconciliation(fixture.config)

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        artists = {row["name"] for row in connection.execute("select name from library.local_artists").fetchall()}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        composite_entries = connection.execute("""select section, entry_key from library.local_relation_projection_entries
            where %s = any(artist_names)""", ("Odric Vale / Senna Hollis",)).fetchall()
    assert [dict(row) for row in composite_entries] == []
    expected = {"Odric Vale", "Senna Hollis", "Tamsin Oakhurst"} | ({"Owner"} if publication == "watcher" else set())
    assert artists == expected
    repository = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    assert {item["artist"] for item in repository.build_root_sidebar_payload()["artists_sidebar"]} == expected
    searched = repository.build_search_payload(query_params={"q": "Joint Credit", "surface": "albums"})
    searched_artists = {item["artist"] for item in searched["artists_sidebar"]}
    assert {"Odric Vale", "Senna Hollis"} <= searched_artists and "Odric Vale / Senna Hollis" not in searched_artists
    # A search that finds the neighbouring album lists its folder family, never the joint credit.
    neighbour_search = repository.build_search_payload(query_params={"q": "Neighbour Record", "surface": "albums"})
    assert "Odric Vale / Senna Hollis" not in {item["artist"] for item in neighbour_search["artists_sidebar"]}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        album_key = connection.execute("select album_key from library.local_albums where title = 'Joint Credit'").fetchone()["album_key"]
    detail = repository.build_album_detail_payload(album_key)
    # With equal shares each track names its own artist; an album the majority artist owns names
    # only the other artist's track.
    owner = "Odric Vale" if track_artists.count("Odric Vale") > track_artists.count("Senna Hollis") else None
    assert [row["secondary_artist"] for row in detail["track_rows"]] == [
        None if artist == owner else artist for artist in track_artists
    ]


def test_live_two_joint_credit_albums_in_one_folder_never_list_the_credit(watcher_repair_inventory):
    # ID-009, as FTC-SEARCH-NAV-052 lays the library out: an even and a majority "A / B" album
    # beside unrelated albums in one folder.
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    credit = "Odric Vale / Senna Hollis"
    entries = []
    for album, artists in (("Even Shares", ("Odric Vale", "Senna Hollis", "Odric Vale", "Senna Hollis")),
                           ("Majority Owner", ("Odric Vale", "Senna Hollis", "Odric Vale"))):
        entries += [{**fixture.entry(f"Cases/Shared/Identity/{album}/0{index}.flac", artist=artist, album=album),
                     "album_artist": credit, "track_number": index}
                    for index, artist in enumerate(artists, start=1)]
    for album, artist in (("Infinity Lantern", "Corvane Lights"), ("Neighbour Record", "Tamsin Oakhurst")):
        entries.append({**fixture.entry(f"Cases/Shared/Identity/{album}/01.flac", artist=artist, album=album),
                        "album_artist": artist})
    fixture.seed(fixture.entry("Owner/Baseline/01.flac", album="Baseline"))
    _live_reconcile(fixture, {entry["path"]: entry for entry in entries},
                    *dict.fromkeys(Path(entry["path"]).parent for entry in entries))
    _finish_live_reconciliation(fixture.config)

    repository = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    trees = {"root": [item["artist"] for item in repository.build_root_sidebar_payload()["artists_sidebar"]]}
    for query in ("infinity", "Neighbour Record", "Even Shares", "Majority Owner"):
        trees[query] = [item["artist"] for item in
                        repository.build_search_payload(query_params={"q": query, "surface": "albums"})["artists_sidebar"]]
    assert {query: credit in tree for query, tree in trees.items()} == {query: False for query in trees}


def test_live_scan_keeps_its_save_and_a_cover_saved_while_it_ran(monkeypatch, tmp_path):
    """The cover lookup runs during scans: a cover saved meanwhile must not throw the scan away."""
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    cleanup_complete = False
    music_dir = (tmp_path / "Music").resolve()
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url, "MUSIC_DIR": str(music_dir), "APP_NAME": "Album Haven"}
    album_dir = music_dir / "Scan Artist" / "Covered Album"
    old_cover = album_dir / "folder.jpg"
    new_cover = album_dir / "cover.jpg"

    def file_entry(path: Path, *, title: str, track_number: int) -> dict[str, object]:
        return {
            "path": str(path), "mtime": 1.0, "size": 100,
            "album": "Covered Album", "album_artist": "Scan Artist", "artist": "Scan Artist",
            "title": title, "track_number": track_number, "disc_number": 1, "duration_seconds": 60,
            "cover_path": str(old_cover), "cover_revision": "old-cover-sha",
            "local_cover_width": 200, "local_cover_height": 200,
            "year": 2026, "edition": "", "album_rating": 0,
            "library_root_id": "scan-root", "library_root_category": "main_library", "exception_type": None,
        }

    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)

        from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

        PostgresLibraryRootSettingsStore(config).save_settings({
            "main_library_roots": [{"id": "scan-root", "path": str(music_dir), "layout_mode": "artist"}],
            "hoarding_library_roots": [], "new_arrivals_roots": [],
        })
        first, second = album_dir / "01 First.flac", album_dir / "02 Second.flac"
        before = {
            str(first): file_entry(first, title="First", track_number=1),
            str(second): file_entry(second, title="Second", track_number=2),
        }
        adapter = PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect)
        adapter.save_snapshot(before, "scan-root-identity", 1.0, observed_library_root_ids={"scan-root"})

        # The scan starts: it records the revisions, then reads the library.
        prepared_cover = adapter.load_cover_mutation_revision()
        prepared_inventory = adapter.load_inventory_mutation_revision()
        # Meanwhile the cover lookup saves a better cover for the album.
        adapter.persist_cover_selection(
            track_paths={str(first), str(second)}, selected_cover_path=new_cover,
            cover_revision="new-cover-sha", cover_selection_origin="automatic",
            local_cover_width=1500, local_cover_height=1500,
        )
        assert adapter.load_cover_mutation_revision() == prepared_cover + 1
        # The scan read the old cover, and found a renamed track title.
        scanned = {**before, str(second): {**before[str(second)], "title": "Second (Renamed)"}}

        adapter.save_snapshot(
            scanned, "scan-root-identity", 2.0,
            expected_cover_mutation_revision=prepared_cover,
            expected_inventory_mutation_revision=prepared_inventory,
            observed_library_root_ids={"scan-root"},
        )

        saved = adapter.load_file_entries({str(first), str(second)})
        assert {entry["cover_path"] for entry in saved.values()} == {str(new_cover)}
        assert {entry["cover_revision"] for entry in saved.values()} == {"new-cover-sha"}
        assert {entry["local_cover_width"] for entry in saved.values()} == {1500}
        assert saved[str(second)]["title"] == "Second (Renamed)", "the scan's own change is saved"
        with isolatedPostgres._connect(setup_url) as connection:
            album = connection.execute(
                "select cover_path, metadata from library.local_albums where title = 'Covered Album'"
            ).fetchone()
        assert album["cover_path"] == str(new_cover)
        assert album["metadata"]["cover_revision"] == "new-cover-sha"
        assert album["metadata"]["cover_selection_origin"] == "automatic"

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_watcher_recovery_rows_are_one_upsert_per_volume_and_default_on(watcher_repair_inventory):
    from music_app.services.library_watch_recovery_postgres import LibraryWatchRecoveryRepository
    from music_app.services.ntfs_change_journal import JournalCursor

    repository = LibraryWatchRecoveryRepository(watcher_repair_inventory.config)

    assert repository.load_checkpoints() == {}
    assert repository.automatic_recovery_enabled() is True

    repository.save_checkpoint("D:", JournalCursor(2**63 + 5, 100))
    repository.save_checkpoint("N:", JournalCursor(9, 200))
    repository.save_checkpoint("D:", JournalCursor(2**63 + 5, 350))
    assert repository.save_automatic_recovery(False) is False

    assert repository.load_checkpoints() == {
        "D:": JournalCursor(2**63 + 5, 350),
        "N:": JournalCursor(9, 200),
    }
    assert repository.automatic_recovery_enabled() is False
    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        assert connection.execute(
            "select count(*) as rows from library.change_journal_checkpoints"
        ).fetchone()["rows"] == 2


def test_live_artist_tree_revision_moves_only_when_the_tree_can_change(watcher_repair_inventory):
    """Owner 2026-12-08 (Sandbox1): every inventory advance read the whole artist tree again (531 KB). The status
    poll's artist_tree_revision stays for an inventory advance that changes nothing the tree lists, and moves when
    an album's artist or title changes."""
    from music_app.services.scan_cache_persistence import _increment_inventory_mutation_revision_sql

    fixture = watcher_repair_inventory
    entries, _loose = _loose_library(fixture, 1)
    repository = _prepare_store(fixture)
    first = repository.artist_tree_status()
    assert first["artist_tree_revision"] and first["gallery_publication_revision"]

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for _move in range(5):
            connection.execute(_increment_inventory_mutation_revision_sql())
    assert repository.artist_tree_status() == first, "an inventory advance alone moved a tree revision"

    album = entries[0]
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={album["path"]: {
            **album, "album_artist": "A Tree Artist", "artist": "A Tree Artist", "mtime": album["mtime"] + 1}})
    after = repository.artist_tree_status()
    assert after["artist_tree_revision"] != first["artist_tree_revision"], (
        "an album's new artist left the tree revision as it was")
    # A waiting tree is woken by a publication, never by an edit: the edit patches the published headers.
    assert after["gallery_publication_revision"] == first["gallery_publication_revision"]


def test_live_a_lease_of_an_idle_connection_adds_no_round_trip_and_still_replaces_a_dropped_one(
    watcher_repair_inventory, monkeypatch
):
    # 12-08: every lease of a connection idle for 30 s ran an empty query first, a third statement on the
    # Problematic Files rules route. Only a connection the server ended may cost that round trip.
    import psycopg
    from music_app.services import postgres_connections

    url = watcher_repair_inventory.runtime_url
    monkeypatch.setattr(postgres_connections, "_IDLE_CHECK_SECONDS", 0.0)
    executed = []
    real_execute = psycopg.Connection.execute
    monkeypatch.setattr(psycopg.Connection, "execute",
                        lambda self, query, *args, **kwargs: executed.append(str(query)) or real_execute(self, query, *args, **kwargs))
    try:
        with postgres_connections.pooled_connection(url, workload="browse") as connection:
            first_backend = connection.execute("select pg_backend_pid() as pid").fetchone()["pid"]
        executed.clear()
        with postgres_connections.pooled_connection(url, workload="browse") as connection:
            assert connection.execute("select pg_backend_pid() as pid").fetchone()["pid"] == first_backend
        assert executed == ["select pg_backend_pid() as pid"], "a healthy idle connection is lent without a probe"

        with psycopg.connect(url, autocommit=True) as admin:
            # The server ended it while it sat idle: the call returns once the backend has exited.
            assert admin.execute("select pg_terminate_backend(%s, 5000) as ended", (first_backend,)).fetchone()[0]
        with postgres_connections.pooled_connection(url, workload="browse") as connection:
            replacement = connection.execute("select pg_backend_pid() as pid").fetchone()["pid"]
        assert replacement != first_backend, "the dropped connection is replaced instead of failing the request"
    finally:
        postgres_connections.close_pools()


def test_live_the_change_listener_notices_its_backend_ended_and_listens_again(watcher_repair_inventory):
    # 12-08: on a remote database a LISTEN connection that silently stops means the app no longer hears library
    # changes. An ended backend must surface on the listener's connection, which then listens again and hears.
    import time

    import psycopg
    from music_app.services.library_change_broker import CHANNEL, LibraryChangeBroker

    url = watcher_repair_inventory.runtime_url
    heads_read = []
    broker = LibraryChangeBroker.for_database(url, read_head=lambda: heads_read.append(1) or 1, prune=lambda: None)

    def listener_backend(admin, other_than=None):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            row = admin.execute(
                "select pid from pg_stat_activity where datname = current_database() and query = %s"
                " and pid <> pg_backend_pid() and pid is distinct from %s",
                (f"listen {CHANNEL}", other_than)).fetchone()
            if row:
                return row[0]
            time.sleep(0.1)
        raise AssertionError("no backend listens for library changes")

    broker.start()
    try:
        with psycopg.connect(url, autocommit=True) as admin:
            first = listener_backend(admin)
            assert admin.execute("select pg_terminate_backend(%s, 5000)", (first,)).fetchone()[0]
            second = listener_backend(admin, other_than=first)
            assert second != first
            deadline = time.monotonic() + 10
            while len(heads_read) < 2 and time.monotonic() < deadline:
                time.sleep(0.05)
            assert len(heads_read) == 2, "the listener read the head again once it listened again"
            admin.execute("select pg_notify(%s, %s)", (CHANNEL, "987654"))
            deadline = time.monotonic() + 10
            while broker.head != 987654 and time.monotonic() < deadline:
                time.sleep(0.05)
        assert broker.head == 987654, "the listener hears changes again after its backend ended"
    finally:
        broker.stop()


def test_live_the_change_listener_stops_at_once_and_its_notice_leaves_other_listeners_listening(watcher_repair_inventory):
    # P9-CI-031: the listener read notifies(timeout=1.0), so a stop waited up to a second for it. A stop wakes its own
    # listener with a notice on the shared channel; another process's listener hears that notice and keeps listening.
    import time

    import psycopg
    from music_app.services.library_change_broker import CHANNEL, LibraryChangeBroker
    from music_app.services import postgres_connections

    url = watcher_repair_inventory.runtime_url
    stopping = LibraryChangeBroker.for_database(url, read_head=lambda: 5, prune=lambda: None)
    other = LibraryChangeBroker.for_database(url, read_head=lambda: 5, prune=lambda: None)

    def listeners(admin):
        return {row[0] for row in admin.execute(
            "select pid from pg_stat_activity where datname = current_database() and query = %s",
            (f"listen {CHANNEL}",)).fetchall()}

    stopping.start()
    other.start()
    try:
        with psycopg.connect(url, autocommit=True) as admin:
            deadline = time.monotonic() + 20
            while len(listeners(admin)) < 2 and time.monotonic() < deadline:
                time.sleep(0.05)
            before = listeners(admin)
            assert len(before) == 2 and stopping.head == 5 and other.head == 5
            thread = stopping._thread
            stopping.stop()
            assert not thread.is_alive(), "the listener ended before stop returned"
            deadline = time.monotonic() + 10
            while len(listeners(admin)) != 1 and time.monotonic() < deadline:
                time.sleep(0.05)
            assert len(listeners(admin)) == 1, "the stopped listener's connection closed"
            assert other.head == 5 and other._thread.is_alive(), "the stop notice is no revision and ends nothing else"
            admin.execute("select pg_notify(%s, %s)", (CHANNEL, "987655"))
            deadline = time.monotonic() + 10
            while other.head != 987655 and time.monotonic() < deadline:
                time.sleep(0.05)
        assert other.head == 987655, "the other listener still hears changes"
    finally:
        stopping.stop()
        other.stop()
        postgres_connections.close_pools()


def test_live_pooled_and_session_connections_carry_tcp_keepalives(watcher_repair_inventory):
    # 12-08: a database on another machine can vanish without closing the socket. Keepalives end such a connection
    # so the lease's idle check replaces it instead of a request hanging on it.
    from music_app.services import postgres_connections

    url = watcher_repair_inventory.runtime_url
    try:
        options = []
        with postgres_connections.pooled_connection(url, workload="browse") as connection:
            options.append({o.keyword.decode(): (o.val or b"").decode() for o in connection.pgconn.info})
        with postgres_connections.session_connection(url) as connection:
            options.append({o.keyword.decode(): (o.val or b"").decode() for o in connection.pgconn.info})
    finally:
        postgres_connections.close_pools()

    for option in options:
        assert {name: option.get(name) for name in (
            "keepalives", "keepalives_idle", "keepalives_interval", "keepalives_count", "tcp_user_timeout")} == {
            "keepalives": "1", "keepalives_idle": "30", "keepalives_interval": "10", "keepalives_count": "3",
            "tcp_user_timeout": "30000"}


def test_live_a_read_lease_is_served_after_its_backend_was_ended_and_a_write_is_never_sent_twice(
    watcher_repair_inventory, monkeypatch
):
    # 12-08: a connection the server ended within the idle check's window failed its request. A first read is
    # retried once on a fresh connection; a write fails as it did, because it might have been applied.
    import psycopg
    from music_app.services import postgres_connections

    url = watcher_repair_inventory.runtime_url
    executed = []
    real_execute = psycopg.Connection.execute
    monkeypatch.setattr(psycopg.Connection, "execute",
                        lambda self, query, *args, **kwargs: executed.append(str(query)) or real_execute(self, query, *args, **kwargs))

    def lend_then_end_its_backend():
        with postgres_connections.pooled_connection(url, workload="browse") as connection:
            backend = connection.execute("select pg_backend_pid() as pid").fetchone()["pid"]
        with psycopg.connect(url, autocommit=True) as admin:
            # Every connection the pool keeps, so the next lease gets an ended one whichever it lends.
            ended = admin.execute(
                "select pid, pg_terminate_backend(pid, 5000) as ended from pg_stat_activity"
                " where datname = current_database() and usename = current_user and pid <> pg_backend_pid()"
            ).fetchall()
        assert (backend, True) in ended
        executed.clear()
        return backend

    read = "select pg_backend_pid() as pid"
    write = ("insert into app.request_origins (client_surface_class, origin_type, origin_key) "
             "select surface_key, 'pool-retry-probe', 'probe' from app.client_surface_classes limit 1")
    try:
        ended = lend_then_end_its_backend()
        with postgres_connections.pooled_connection(url, workload="browse") as connection:
            served = connection.execute(read).fetchone()["pid"]
        assert served != ended, "the read was served by a fresh connection"
        # Choosing the replacement probes (with an empty query) only a pool connection whose socket shows it ended.
        assert [statement for statement in executed if statement] == [read, read], (
            "the read reached the ended connection once, then a fresh one")

        lend_then_end_its_backend()
        with pytest.raises(psycopg.OperationalError):
            with postgres_connections.pooled_connection(url, workload="browse") as connection:
                connection.execute(write)
        assert executed == [write], "the write was sent once and its failure reached the caller"
        with psycopg.connect(url) as check:
            assert check.execute(
                "select count(*) from app.request_origins where origin_type = 'pool-retry-probe'").fetchone()[0] == 0
    finally:
        postgres_connections.close_pools()


def test_live_decoded_lengths_are_stored_per_track_file_and_dropped_when_the_file_changes(monkeypatch, tmp_path):
    """Owner rule (2026-12-08): a file whose header gives no length is measured once and stored per file."""
    import os as _os

    from music_app.services.decoded_lengths_postgres import PostgresDecodedLengths

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    media = tmp_path / "private" / "decoded-length-live.tak"
    media.parent.mkdir(parents=True)
    media.write_bytes(b"decoded-length-fixture")
    outside = tmp_path / "private" / "outside-the-library.tak"
    outside.write_bytes(b"outside")
    cleanup_complete = False
    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            library_id = int(connection.execute(
                "select id from library.libraries where name = 'Local Library'"
            ).fetchone()["id"])
            track_id = int(connection.execute(
                "insert into library.local_tracks (library_id, track_key, title)"
                " values (%s, 'decoded-length-live', 'Decoded Length Live') returning id",
                (library_id,),
            ).fetchone()["id"])
            track_file_id = int(connection.execute(
                "insert into library.local_track_files (track_id, private_path, file_size_bytes, metadata)"
                " values (%s, %s, %s, '{}'::jsonb) returning id",
                (track_id, str(media.resolve()), media.stat().st_size),
            ).fetchone()["id"])
            grants = connection.execute(
                """
                select has_table_privilege('album_haven_app', 'library.local_track_decoded_lengths', 'SELECT')
                         and has_table_privilege('album_haven_app', 'library.local_track_decoded_lengths', 'INSERT')
                         and has_table_privilege('album_haven_app', 'library.local_track_decoded_lengths', 'UPDATE')
                         as app_writes,
                       has_table_privilege('album_haven_app', 'library.local_track_decoded_lengths', 'DELETE')
                         as app_deletes
                """
            ).fetchone()
            assert grants == {"app_writes": True, "app_deletes": False}

        lengths = PostgresDecodedLengths(
            {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}, connect=isolatedPostgres._connect,
        )
        assert lengths.get(media) is None
        lengths.put(media, 1_234_567, 44_100)
        assert lengths.get(media) == (1_234_567, 44_100)

        lengths.put(outside, 10, 44_100)
        assert lengths.get(outside) is None, "a file outside the library stores nothing"

        stat = media.stat()
        _os.utime(media, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        assert lengths.get(media) is None, "a changed file is measured again"
        lengths.put(media, 7_654_321, 48_000)
        assert lengths.get(media) == (7_654_321, 48_000)

        with isolatedPostgres._connect(setup_url) as connection:
            assert connection.execute(
                "select count(*) as rows from library.local_track_decoded_lengths where track_file_id = %s",
                (track_file_id,),
            ).fetchone() == {"rows": 1}
            connection.execute("delete from library.local_track_files where id = %s", (track_file_id,))
            assert connection.execute(
                "select count(*) as rows from library.local_track_decoded_lengths"
            ).fetchone() == {"rows": 0}

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)


def test_live_a_one_file_albums_levels_are_stored_per_track_file_and_measured_again_when_the_file_changes(
        monkeypatch, tmp_path):
    """A one-file album is decoded once into its loudness, kept per file while its size and time are unchanged."""
    import os as _os

    from music_app.services.one_file_gaps import ANALYZER_VERSION, Levels
    from music_app.services.one_file_levels_postgres import PostgresOneFileLevels, file_identity

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    media = tmp_path / "private" / "Mara Dune - Saltwind.flac"
    media.parent.mkdir(parents=True)
    media.write_bytes(b"one-file-levels-fixture")
    outside = tmp_path / "private" / "outside-the-library.flac"
    outside.write_bytes(b"outside")
    cleanup_complete = False
    try:
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            library_id = int(connection.execute(
                "select id from library.libraries where name = 'Local Library'"
            ).fetchone()["id"])
            track_id = int(connection.execute(
                "insert into library.local_tracks (library_id, track_key, title)"
                " values (%s, 'one-file-levels-live', 'Saltwind') returning id",
                (library_id,),
            ).fetchone()["id"])
            track_file_id = int(connection.execute(
                "insert into library.local_track_files (track_id, private_path, file_size_bytes, metadata)"
                " values (%s, %s, %s, '{}'::jsonb) returning id",
                (track_id, str(media.resolve()), media.stat().st_size),
            ).fetchone()["id"])
            grants = connection.execute(
                """
                select has_table_privilege('album_haven_app', 'library.local_track_file_levels', 'SELECT')
                         and has_table_privilege('album_haven_app', 'library.local_track_file_levels', 'INSERT')
                         and has_table_privilege('album_haven_app', 'library.local_track_file_levels', 'UPDATE')
                         as app_writes,
                       has_table_privilege('album_haven_app', 'library.local_track_file_levels', 'DELETE')
                         as app_deletes
                """
            ).fetchone()
            assert grants == {"app_writes": True, "app_deletes": False}

        store = PostgresOneFileLevels({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}, connect=isolatedPostgres._connect)
        levels = Levels(bytes([0, 120, 200, 7] * 50))
        assert store.get(media) is None
        assert store.put(media, levels, file_identity(media)) is True
        assert store.get(media) == levels

        store.put(outside, levels, file_identity(outside))
        assert store.get(outside) is None, "a file outside the library stores nothing"

        stat = media.stat()
        _os.utime(media, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        assert store.get(media) is None, "a changed file is measured again"
        changed = Levels(bytes([9, 10]))
        measured = file_identity(media)
        _os.utime(media, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
        assert store.put(media, changed, measured) is False, "a file changed during its decode stores nothing"
        assert store.get(media) is None
        assert store.put(media, changed, file_identity(media)) is True
        assert store.get(media) == changed

        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_track_file_levels set analyzer_version = 'older'")
        assert store.get(media) is None, "levels measured another way are measured again"
        store.put(media, changed, file_identity(media))

        with isolatedPostgres._connect(setup_url) as connection:
            assert connection.execute(
                "select count(*) as rows, min(analyzer_version) as version, min(frame_count) as frames"
                " from library.local_track_file_levels where track_file_id = %s",
                (track_file_id,),
            ).fetchone() == {"rows": 1, "version": ANALYZER_VERSION, "frames": 2}
            connection.execute("delete from library.local_track_files where id = %s", (track_file_id,))
            assert connection.execute(
                "select count(*) as rows from library.local_track_file_levels"
            ).fetchone() == {"rows": 0}

        isolatedPostgres.reset_application_tables(setup_url)
        cleanup_complete = True
    finally:
        if not cleanup_complete:
            isolatedPostgres.reset_application_tables(setup_url)
