"""Owned isolated-Postgres proof for durable root gallery snapshots."""
import pytest
from itertools import combinations, permutations
from time import perf_counter

from tests.py.test_isolated_postgres_live import watcher_repair_inventory
from tests.e2e.support import isolatedPostgres


def prepare(fixture):
    from music_app.services.relation_projection_postgres import ensure_relation_projection_ready
    from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready
    ensure_relation_projection_ready(fixture.config, connect=isolatedPostgres._connect)
    return ensure_gallery_projection_ready(fixture.config, connect=isolatedPostgres._connect)


def test_gallery_summary_builds_exact_page_and_invalidates_old_writer(watcher_repair_inventory):
    from music_app.services.gallery_projection_postgres import (
        ensure_gallery_projection_ready, load_gallery_projection_page,
    )
    from music_app.services import library_browse_postgres as browse

    fixture = watcher_repair_inventory
    entries = [fixture.entry("Owner/First/one.flac", album="First"),
               fixture.entry("Owner/Second/two.flac", album="Second", artist="Owner feat. Guest")]
    # Without the startup baseline (which publishes the root scopes since c72277e26), so the build is this test's.
    fixture.seed(*entries, startup_baseline=False)
    result = prepare(fixture)
    assert result["built"] > 0
    state = browse._root_sidebar_view_state({})
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        connection.execute("set transaction isolation level repeatable read, read only")
        page = load_gallery_projection_page(connection, state, {"gallery_page_size": "1"})
        assert page is not None
        assert page[2] == 2
        assert len(page[0]) == 1
        assert page[3]["has_more"] is True
    # Emulate an older writer: it knows no gallery service or revision API.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_albums set title = title || ' changed'")
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert load_gallery_projection_page(connection, state, {"gallery_page_size": "1"}) is None


def test_gallery_summary_cover_only_change_and_rollback_keep_revision(watcher_repair_inventory):
    from music_app.services.gallery_projection_postgres import (
        ensure_gallery_projection_ready, load_gallery_projection_page,
    )
    from music_app.services import library_browse_postgres as browse
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Owner/Album/one.flac"))
    prepare(fixture)
    state = browse._root_sidebar_view_state({})
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        before = load_gallery_projection_page(connection, state, {"gallery_page_size": "1"})
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""update library.local_track_files set metadata =
            jsonb_set(metadata, '{scan_cache,file_entry,cover_preview}', '"derived-preview"'::jsonb)
        """)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_albums set title = 'rolled back'")
        connection.rollback()
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        after = load_gallery_projection_page(connection, state, {"gallery_page_size": "1"})
    assert after is not None
    assert after[3]["revision"] == before[3]["revision"]


def test_gallery_summary_all_scopes_preserve_pages_and_cross_path_cursors(watcher_repair_inventory):
    from music_app.services import library_browse_postgres as browse
    from music_app.services import gallery_projection_postgres as projection
    fixture = watcher_repair_inventory
    entries = [fixture.entry(f"Owner/Album {i}/track.flac", album=f"Album {i}", root=i % 2)
               for i in range(60)]
    entries += [fixture.entry("Guest/Shared/track.flac", album="Shared", artist="Owner feat. Guest")]
    start = perf_counter()
    fixture.seed(*entries)
    seed_seconds = perf_counter() - start
    prepare(fixture)
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    scopes = [{"gallery_scope": "new_arrivals"}]
    for count in range(1, 4):
        for categories in combinations(("main_library", "new_arrivals", "hoard"), count):
            scopes.extend({"category": list(order)} for order in permutations(categories))
    for params in scopes:
        state = browse._root_sidebar_view_state(params)
        if "category" in params:
            assert state["visible_library_categories"] == params["category"]
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            connection.execute("set transaction isolation level repeatable read, read only")
            context = projection.gallery_projection_context(connection)
            aliases = repository._load_relation_alias_maps(connection=connection)
            rows = connection.execute(browse._root_gallery_membership_sql(), browse._root_sidebar_params(state)).fetchall()
            missing = browse._missing_album_projection_payloads(repository._load_missing_album_rows(connection=connection), view_state=state)
            snapshot = browse._prepare_root_gallery_snapshot(rows, missing, browse._root_browse_alias_to_canonical(aliases["alias_to_canonical"]), state)
        assert projection.publish_gallery_projection(fixture.config, context, state, snapshot, connect=isolatedPostgres._connect)
        for size in (8, 50):
            page_params = {"gallery_page_size": str(size)}
            while True:
                expected = browse._select_root_gallery_snapshot_page(snapshot, page_params)
                with isolatedPostgres._connect(fixture.runtime_url) as connection:
                    connection.execute("set transaction isolation level repeatable read, read only")
                    actual = projection.load_gallery_projection_page(connection, state, page_params)
                cursor, expected_cursor = actual[3]["next_cursor"], expected[3]["next_cursor"]
                assert (*actual[:3], {**actual[3], "next_cursor": None}) == (
                    *expected[:3], {**expected[3], "next_cursor": None})
                if not cursor:
                    assert expected_cursor is None
                    break
                # The persisted page's cursor (e01e5fcbe, M7) adds the key of its next entry, read by key on the
                # order index; its offset is the computed snapshot's.
                token = browse._root_gallery_cursor_token(cursor)
                assert token[:3] == browse._root_gallery_cursor_token(expected_cursor)
                following = snapshot["ordered"][token[2]]
                assert token[3] == [following["artist_id"], following["album_key"]]
                # The computed snapshot's keyless cursor cannot resume a persisted page without counting.
                with isolatedPostgres._connect(fixture.runtime_url) as connection:
                    with pytest.raises(ValueError, match="restart required"):
                        projection.load_gallery_projection_page(
                            connection, state, {**page_params, "gallery_cursor": expected_cursor})
                # The persisted-page cursor is consumed by the unchanged selector.
                page_params["gallery_cursor"] = cursor
    print(f"gallery seed {len(entries)} entries: {seed_seconds:.3f}s")


def test_ready_missing_album_page_hydrates_current_bounded_details(watcher_repair_inventory, monkeypatch):
    from music_app.services import library_browse_postgres as browse
    from music_app.services import gallery_projection_postgres as projection
    fixture = watcher_repair_inventory
    fixture.seed(*(fixture.entry(f"Owner/Lost {i}/track.flac", album=f"Lost {i}") for i in range(12)))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true'::jsonb)")
    prepare(fixture)
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    keys = []
    original = repository._load_missing_album_rows
    def bounded(*args, **kwargs):
        assert kwargs.get("album_keys") and len(kwargs["album_keys"]) == 8
        keys.extend(kwargs["album_keys"])
        return original(*args, **kwargs)
    monkeypatch.setattr(repository, "_load_missing_album_rows", bounded)
    monkeypatch.setattr(browse, "_queue_display_cover_variants_for_groups", lambda *args: None)
    payload = repository.build_root_startup_preview_payload(query_params={"gallery_page_size": "8"})
    assert payload["album_count"] == 12
    assert len(keys) == len(set(keys)) == 8
    assert sum(len(group["albums"]) for group in payload["artist_groups"]) == 8


def _recording_connect(statements):
    """Connects as the app does, recording each statement the request sends."""
    class Recording:
        def __init__(self, connection):
            self._connection = connection

        def __enter__(self):
            self._connection.__enter__()
            return self

        def __exit__(self, *args):
            return self._connection.__exit__(*args)

        def execute(self, query, *args, **kwargs):
            statements.append(str(getattr(query, "as_string", lambda _c: query)(self._connection)))
            return self._connection.execute(query, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._connection, name)

    return lambda url: Recording(isolatedPostgres._connect(url))


def test_root_sidebar_serves_its_stale_projected_scope_without_recounting_the_library(
        watcher_repair_inventory, monkeypatch):
    # FTC-GALLERY-STARTUP-005Q: while the relation projection rebuilt, an edit had moved the gallery generation
    # past the scope's header, so the sidebar recounted every file (2.3 s) where the page served the header.
    from music_app.services import library_browse_postgres as browse
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Owner/First/one.flac", album="First"),
                 fixture.entry("Other/Second/two.flac", album="Second", artist="Other"),
                 startup_baseline=False)
    prepare(fixture)
    monkeypatch.setattr(browse, "_queue_display_cover_variants_for_groups", lambda *args: None)
    ready = browse.PostgresLibraryBrowseRepository(
        fixture.config, connect=isolatedPostgres._connect).build_root_sidebar_payload()
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_albums set title = title || ' changed'")
    statements = []
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=_recording_connect(statements))

    payload = repository.build_root_sidebar_payload()

    assert [item["artist"] for item in payload["artists_sidebar"]] == ["Other", "Owner"]
    assert payload["artists_sidebar"] == ready["artists_sidebar"]
    assert (payload["album_count"], payload["artist_count"]) == (2, 2)
    assert statements and not [sql for sql in statements if "root_sidebar_rows" in sql]
    # FTC-GALLERY-NAV-035: the deferred root tree reads the same stale header; pending would wait on a
    # publication revision that a keyed republish never moves. A selected page's embedded tree stays current only
    # (FTC-GALLERY-STARTUP-005Q) and names the sidebar follow-up instead.
    with pytest.raises(browse.GalleryProjectionPending):
        repository.build_projected_root_sidebar_payload()
    tree = repository.build_projected_root_sidebar_payload(allow_stale=True)
    assert tree["artists_sidebar"] == ready["artists_sidebar"]
    assert (tree["album_count"], tree["artist_count"]) == (2, 2)


def test_tree_revision_moves_once_when_the_headers_fall_behind_and_once_when_they_catch_up(
        watcher_repair_inventory, monkeypatch):
    # Owner 2026-12-17 ("all recs"): after an edit the Artists tree shows its last published list at once and
    # updates in place when the rebuild finishes. The status's tree revision tells an open tree to read again: it
    # was the generation, which the catch-up never moves, so an open tree kept the last published list.
    from music_app.services import gallery_membership_catch_up as catch_up
    from music_app.services import library_browse_postgres as browse
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Owner/First/one.flac", album="First"),
                 fixture.entry("Other/Second/two.flac", album="Second", artist="Other"),
                 startup_baseline=False)
    prepare(fixture)
    monkeypatch.setattr(browse, "_queue_display_cover_variants_for_groups", lambda *args: None)
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    published = repository.artist_tree_status()["artist_tree_revision"]

    # Every header behind the generation, with a gap the change log no longer covers (as a restore leaves it).
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.gallery_membership_headers set source_generation = 0")
        connection.execute("""update library.gallery_membership_change_log_state state
            set covered_from_generation = projection.generation from library.gallery_projection_state projection
            where projection.library_id = state.library_id""")
        connection.execute("delete from library.gallery_membership_change_log")
    behind = repository.artist_tree_status()["artist_tree_revision"]
    assert behind != published, "published headers behind the generation kept the tree revision"
    assert repository.artist_tree_status()["artist_tree_revision"] == behind, "a status poll alone moved it"

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert catch_up.catch_up_lagging_headers(connection, fixture.config)["queued"]
        connection.commit()
    while catch_up.run_catch_up_batch(fixture.config, repository._connect_to_database, batch_albums=1):
        assert repository.artist_tree_status()["artist_tree_revision"] == behind, "a catch-up batch moved it"
    caught_up = repository.artist_tree_status()["artist_tree_revision"]
    # A tree that applied the lagging revision reads once more: the published list is complete again.
    assert caught_up != behind, "the headers caught up and the tree revision stayed"
    assert caught_up == published, "nothing was edited, so the published generation is unchanged"


def test_tree_revision_moves_when_headers_are_published_again_at_the_same_generation(watcher_repair_inventory):
    # PR Gates 50033046739, FTC phone 'gallery counts retain the family-name column': the page showed the tree
    # published at start-up; the relation rebuild then published the headers again at the same generation, and the
    # tree revision (the generation alone) stayed, so the page kept the first list.
    from music_app.services import library_browse_postgres as browse
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Owner/First/one.flac", album="First"),
                 fixture.entry("Other/Second/two.flac", album="Second", artist="Other"),
                 startup_baseline=False)
    prepare(fixture)
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    def generation():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return connection.execute("select generation from library.gallery_projection_state").fetchone()["generation"]
    first, first_generation = repository.artist_tree_status(), generation()
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from library.gallery_membership_headers")
    prepare(fixture)
    again = repository.artist_tree_status()
    assert generation() == first_generation, "the rebuild moved the generation"
    assert again["gallery_publication_revision"] != first["gallery_publication_revision"]
    assert again["artist_tree_revision"] != first["artist_tree_revision"], "a publication kept the tree revision"
    assert repository.artist_tree_status()["artist_tree_revision"] == again["artist_tree_revision"]


def test_root_sidebar_answers_pending_until_its_scope_is_published(watcher_repair_inventory, monkeypatch):
    from music_app.services import library_browse_postgres as browse
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Owner/First/one.flac", album="First"), startup_baseline=False)
    statements = []
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=_recording_connect(statements))

    with pytest.raises(browse.GalleryProjectionPending):
        repository.build_root_sidebar_payload()
    assert not [sql for sql in statements if "root_sidebar_rows" in sql]


def _publication_revision(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute(
            "select publication_revision from library.gallery_projection_state").fetchone()["publication_revision"]


def test_publication_revision_moves_once_per_publishing_statement_and_never_for_edits_or_patches(
        watcher_repair_inventory):
    # Owner 2026-12-16 ("All recs"): a tree waiting on a scope not yet published asks again when a header is
    # published, never on a timer. Only inserting headers publishes; an edit or a keyed patch never does.
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Owner/First/one.flac", album="First"),
                 fixture.entry("Other/Second/two.flac", album="Second", artist="Other"),
                 startup_baseline=False)
    before = _publication_revision(fixture)

    prepare(fixture)
    published = _publication_revision(fixture)
    assert published > before, "publishing the scopes left the publication revision as it was"

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_albums set title = title || ' changed'")
    assert _publication_revision(fixture) == published, "an edit's invalidation moved the publication revision"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # The shape of every keyed patch and catch-up: headers updated in place.
        connection.execute("update library.gallery_membership_headers set source_generation = source_generation")
    assert _publication_revision(fixture) == published, "patching headers in place moved the publication revision"

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""
            insert into library.gallery_membership_headers
            select library_id, encode(sha256(convert_to(scope_key || copy, 'UTF8')), 'hex'), source_generation,
              builder_version, revision, view_state, album_count, occurrence_count
            from (select * from library.gallery_membership_headers limit 1) header
            cross join (values ('a'), ('b')) copies(copy)
        """)
    assert _publication_revision(fixture) == published + 1, "one statement publishing two headers is one move"


def test_pending_root_tree_carries_the_publication_revision_read_before_the_miss(
        watcher_repair_inventory, monkeypatch):
    from music_app.services import library_browse_postgres as browse
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Owner/First/one.flac", album="First"), startup_baseline=False)
    monkeypatch.setattr(browse, "_queue_display_cover_variants_for_groups", lambda *args: None)
    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    waiting = repository.artist_tree_status()["gallery_publication_revision"]

    for build in (repository.build_root_sidebar_payload, repository.build_projected_root_sidebar_payload):
        with pytest.raises(browse.GalleryProjectionPending) as pending:
            build()
        assert str(pending.value.publication_revision) == waiting

    prepare(fixture)
    assert repository.artist_tree_status()["gallery_publication_revision"] != waiting
    assert [item["artist"] for item in repository.build_root_sidebar_payload()["artists_sidebar"]] == ["Owner"]
