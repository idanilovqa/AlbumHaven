"""Gallery projection must preserve the established root semantic oracle."""
import copy
from concurrent.futures import Future
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from music_app.services import library_browse_postgres as browse
from tests.py.fake_server_cursor import NamedCursors
from tests.py.test_root_gallery_pagination import (
    LONG_ARTIST_THEN_SHORT_ONES, long_artist_then_short_rows, walk_from_anchor,
)


pytestmark = pytest.mark.usefixtures("whole_alias_maps_bridge")


def membership(artist, key, *, year=2000):
    return dict(artist_name=artist, artist_id=artist, album_id=len(key),
                    album_key=key, album_title=key, album_release_year=year)


def test_gallery_snapshot_excludes_blank_album_identity():
    snapshot = browse._prepare_root_gallery_snapshot(
        [membership("#2", "various artists::")],
        [],
        {},
        {},
    )

    assert snapshot["ordered"] == []
    assert snapshot["sidebar"] == []
    assert snapshot["album_count"] == 0


def test_background_gallery_snapshot_steps_aside_for_requests_and_request_snapshot_never_pauses(monkeypatch):
    """FTC-TAGS-032P: start-up's whole-library scope preparation beside the first saves held them up to 800 ms."""
    rows = [membership(f"Artist {index}", f"album-{index}") for index in range(1000)]
    request_snapshot = browse._prepare_root_gallery_snapshot(copy.deepcopy(rows), [], {}, {})
    pauses = []
    monkeypatch.setattr(browse.foreground_requests, "pause_every", pauses.append)
    background_snapshot = browse._prepare_root_gallery_snapshot(copy.deepcopy(rows), [], {}, {}, cooperative=True)

    assert background_snapshot == request_snapshot
    # Each whole-library loop (membership rows, composite owners, names, occurrences, order, revision) counts its
    # rows from 1.
    assert pauses == [*range(1, 1001)] * 6
    pauses.clear()
    browse._prepare_root_gallery_snapshot(copy.deepcopy(rows), [], {}, {})
    assert pauses == []


def test_gallery_snapshot_matches_full_root_split_and_shared_owner_membership():
    rows = []
    for album_id, key, owner, credit_kind, members in [
        (1, "split", "Alpha / Beta", "featured_track_artist", ["Alpha alias", "Beta"]),
        (2, "shared", "Gamma / Delta", "featured_member", ["Gamma", "Delta"]),
        (3, "named", "25/17", "featured_track_artist", ["25", "17"]),
    ]:
        for artist, kind in [(owner, "owner"), *[(member, credit_kind) for member in members]]:
            rows.append(dict(membership(artist, key), album_id=album_id, featured_kind=kind))
    aliases = {"Alpha alias": "Alpha"}
    groups = browse._root_album_browse_artist_groups(
        browse._canonicalize_artist_rows(rows, aliases)
    )
    expected = [(group["artist"], album["key"]) for group in groups for album in group["albums"]]
    assert ("Alpha / Beta", "split") not in expected
    assert ("Gamma / Delta", "shared") in expected
    assert ("25/17", "named") in expected

    snapshot = browse._prepare_root_gallery_snapshot(rows, [], aliases, {})

    assert [(row["artist_name"], row["album_key"]) for row in snapshot["ordered"]] == expected
    assert snapshot["sidebar"] == browse._artists_sidebar_from_groups(groups)
    assert snapshot["album_count"] == 3
    assert snapshot["occurrence_count"] == len(expected)
    page, sidebar, count, metadata = browse._select_root_gallery_snapshot_page(
        snapshot, {"gallery_page_size": "2"}
    )
    assert [(row["artist_name"], row["album_key"]) for row in page] == expected[:2]
    assert sidebar == snapshot["sidebar"]
    assert count == 3
    continuation = browse._select_root_gallery_snapshot_page(
        snapshot, {"gallery_page_size": "2", "gallery_cursor": metadata["next_cursor"]}
    )
    assert [(row["artist_name"], row["album_key"]) for row in continuation[0]] == expected[2:4]


def test_gallery_snapshot_artist_anchor_opens_page_with_leading_context():
    rows = [
        membership("Alpha", f"alpha-{index}") for index in range(4)
    ] + [
        membership("Beta", f"beta-{index}") for index in range(3)
    ] + [
        membership("Gamma", f"gamma-{index}") for index in range(2)
    ]
    snapshot = browse._prepare_root_gallery_snapshot(rows, [], {}, {})

    page, _, _, metadata = browse._select_root_gallery_snapshot_page(
        snapshot,
        {"gallery_page_size": "3", "gallery_anchor_artist": "Beta"},
    )

    assert [item["artist_name"] for item in page] == [
        "Alpha", "Alpha", "Alpha", "Alpha", "Beta", "Beta", "Beta",
    ]
    assert metadata["anchor_artist"] == "Beta"
    assert metadata["anchor_offset"] == 4
    assert metadata["anchor_group_artist"] == "Beta"
    with pytest.raises(ValueError, match="artist anchor"):
        browse._select_root_gallery_snapshot_page(
            snapshot,
            {"gallery_page_size": "3", "gallery_anchor_artist": "Missing"},
        )


def test_gallery_anchor_metadata_targets_the_rendered_alias_group():
    alias = membership("Anthony Ventura", "alias")
    alias["artist_id"] = "shared"
    target = membership("Anthony", "target")
    target["artist_id"] = "shared"

    assert browse._root_gallery_anchor_metadata(
        [alias, target], "Anthony", 797,
    ) == {
        "anchor_artist": "Anthony",
        "anchor_offset": 797,
        "anchor_group_artist": "Anthony Ventura",
    }


def test_gallery_extraction_preserves_073f75b_golden_order_and_cursor():
    # Literal results captured from the unchanged 073f75b selector, before extraction.
    rows = [membership("Alias", "shared"), membership("Canonical", "shared"),
            membership("Featured", "shared"), membership("# Artist", "punctuation"),
            membership("Éclair", "unicode"), membership("日本語", "japanese"),
            membership("Owner feat. Guest", "compound"), membership("Wrong live owner", "lost"),
            membership("2 Artist", "numeric")]
    missing = [dict(key="lost", album_artist="Before", name="Lost", year=1990)]
    aliases = {"Alias": "Canonical", "Owner feat. Guest": "Owner"}
    state = {"gallery_scope": "all", "visible_library_categories": ["hoard", "main_library"]}
    snapshot = browse._prepare_root_gallery_snapshot(rows, missing, aliases, state)
    assert [(row["artist_name"], row["album_key"]) for row in snapshot["ordered"]] == [
        ("2 Artist", "numeric"), ("# Artist", "punctuation"), ("Before", "lost"),
        ("Canonical", "shared"), ("Featured", "shared"), ("Owner", "compound"),
        ("Éclair", "unicode"), ("日本語", "japanese"),
    ]
    assert snapshot["sidebar"] == [
        {"artist": artist, "artist_display": artist, "count": 1}
        for artist in ["2 Artist", "# Artist", "Before", "Canonical", "Featured", "Owner", "Éclair", "日本語"]
    ]
    assert snapshot["album_count"] == 7
    assert snapshot["occurrence_count"] == 8
    page = browse._select_root_gallery_snapshot_page(snapshot, {"gallery_page_size": "2"})
    assert page[3] == {
        "next_cursor": "WzEsICI3MTA3ZmNkYmQ5Y2YzODI3NDZjNTdjNDQzMjY4YmIzMWU4MjZiYzFkY2Y0MDA1ZjQ0NDY4MzlmZTUzMGE1ZDVkIiwgMl0",
        "has_more": True, "revision": "7107fcdbd9cf382746c57c443268bb31e826bc1dcf4005f4446839fe530a5d5d", "page_size": 2,
    }
    continuation = browse._select_root_gallery_snapshot_page(snapshot, {
        "gallery_page_size": "2", "gallery_cursor": page[3]["next_cursor"]})
    assert [(row["artist_name"], row["album_key"]) for row in continuation[0]] == [("Before", "lost"), ("Canonical", "shared")]


def test_empty_gallery_preserves_073f75b_golden_cursor_revision():
    page, sidebar, count, metadata = browse._select_root_gallery_snapshot_page(
        browse._prepare_root_gallery_snapshot([], [], {}, {}), {"gallery_page_size": "2"})
    assert page == sidebar == []
    assert count == 0
    assert metadata == {"next_cursor": None, "has_more": False,
                        "revision": "d0d11bca0f82dc3bef1ba5eaa3cc6d144832fc5aa9b2081d516c76513b186bfa", "page_size": 2}


@pytest.mark.parametrize("categories", [[], ["main_library"], ["hoard", "new_arrivals"]])
def test_prepared_gallery_snapshot_pages_every_album_once_without_changing_its_inputs(categories):
    rows = [membership("Alias", "shared"), membership("Canonical", "shared"),
            membership("Featured", "shared"), membership("# Artist", "first"),
            membership("Éclair", "last", year=1998)]
    missing = [dict(key="lost", album_artist="Before", name="Lost", year=1990)]
    aliases = {"Alias": "Canonical"}
    state = {"gallery_scope": "all", "visible_library_categories": categories}
    original = copy.deepcopy((rows, missing, aliases, state))
    prepared = browse._prepare_root_gallery_snapshot(rows, missing, aliases, state)
    cursor, paged = None, []
    while True:
        params = {"gallery_page_size": "2"}
        if cursor:
            params["gallery_cursor"] = cursor
        page = browse._select_root_gallery_snapshot_page(prepared, params)
        paged += [(row["artist_name"], row["album_key"]) for row in page[0]]
        cursor = page[3]["next_cursor"]
        if not cursor:
            break
    assert paged == [(row["artist_name"], row["album_key"]) for row in prepared["ordered"]]
    assert (rows, missing, aliases, state) == original


def test_prepared_snapshot_keeps_legacy_cursor_hash_for_presentation_changes():
    rows = [membership("Artist", str(i)) for i in range(3)]
    first = browse._select_root_gallery_snapshot_page(
        browse._prepare_root_gallery_snapshot(rows, [], {}, {}), {"gallery_page_size": "1"})
    prepared = browse._prepare_root_gallery_snapshot(rows, [], {}, {
        "gallery_display_mode": "rows", "gallery_scale_percent": 75})
    second = browse._select_root_gallery_snapshot_page(prepared, {
        "gallery_page_size": "1", "gallery_cursor": first[3]["next_cursor"]})
    assert second[3]["revision"] == first[3]["revision"]
    assert second[0][0]["album_key"] == "1"


def test_projection_scope_canonicalizes_category_order_and_namespaces_builder(monkeypatch):
    from music_app.services import gallery_projection_postgres as projection
    first = {"gallery_scope": "all", "visible_library_categories": ["hoard", "main_library"]}
    changed = {**first, "gallery_display_mode": "rows", "gallery_scale_percent": 75}
    reordered_categories = {**first, "visible_library_categories": ["main_library", "hoard"]}
    repeated_categories = {**first, "visible_library_categories": ["hoard", "main_library", "hoard"]}
    scope_key = projection.gallery_projection_scope_key(first)
    assert scope_key == projection.gallery_projection_scope_key(changed)
    assert scope_key == projection.gallery_projection_scope_key(reordered_categories)
    assert scope_key == projection.gallery_projection_scope_key(repeated_categories)
    monkeypatch.setattr(projection, "BUILDER_VERSION", f"{projection.BUILDER_VERSION}-changed")
    assert scope_key != projection.gallery_projection_scope_key(first)


def test_projection_occurrences_exclude_mutable_missing_details_and_private_paths():
    from music_app.services.gallery_projection_postgres import projection_occurrences
    row = {**membership("Missing", "lost"), "artist_sort_name": "missing",
           "private_path": "private/source", "missing_album": {"key": "lost", "cover": "old"}}
    result = projection_occurrences({"ordered": [row]})
    assert result[0]["missing_album_key"] == "lost"
    assert "private_path" not in result[0]
    assert "missing_album" not in result[0]


def test_gallery_page_reads_only_the_ready_header_revision():
    from music_app.services import gallery_projection_postgres as projection

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        def fetchone(self):
            return self.rows[0] if self.rows else None

        def fetchall(self):
            return self.rows

    class Connection:
        def __init__(self):
            self.occurrence_params = []

        def execute(self, sql, params=None):
            normalized = " ".join(sql.split()).lower()
            if "from library.gallery_projection_snapshots" in normalized:
                return Cursor([{
                    "revision": "a" * 64,
                    "sidebar": [{"artist": "Artist", "count": 1}],
                    "album_count": 1,
                    "occurrence_count": 1,
                }])
            if "relation_alias_fingerprint" in normalized:
                return Cursor([{"alias_to_canonical": {}}])
            if "from library.gallery_projection_occurrences" in normalized:
                assert "revision = %(revision)s" in normalized
                self.occurrence_params.append(params)
            if "select min(ordinal) as ordinal" in normalized:
                return Cursor([{"ordinal": 0}])
            if "select min(ordinal) as first_ordinal" in normalized:
                return Cursor([{"first_ordinal": 0, "end_ordinal": 1}])
            if "select payload from library.gallery_projection_occurrences" in normalized:
                return Cursor([{"payload": membership("Artist", "album")}])
            raise AssertionError(f"Unexpected SQL: {sql}")

    connection = Connection()
    page, _sidebar, _count, _metadata = projection.load_gallery_projection_page(
        connection,
        {},
        {"gallery_page_size": "1", "gallery_anchor_artist": "Artist"},
        context={"library_id": 1, "generation": 2},
    )

    assert page[0]["album_key"] == "album"
    assert len(connection.occurrence_params) >= 3
    assert all(params["revision"] == "a" * 64 for params in connection.occurrence_params)


class _OrdinalOccurrences:
    """One stored snapshot's ordinal occurrences, answering the ordinal page's reads in Python."""

    def __init__(self, snapshot):
        self.snapshot, self.ordered = snapshot, snapshot["ordered"]

    def execute(self, sql, params=None):
        normalized = " ".join(sql.split()).lower()
        if "from library.gallery_projection_snapshots" in normalized:
            return _Rows([{key: self.snapshot[key] for key in ("revision", "sidebar", "album_count")}
                          | {"occurrence_count": len(self.ordered)}])
        if "relation_alias_fingerprint" in normalized:
            return _Rows([{"alias_to_canonical": {}}])
        if "select min(ordinal) as ordinal" in normalized:
            return _Rows([{"ordinal": next(index for index, item in enumerate(self.ordered)
                                           if item["artist_name"] == params["anchor_artist"])}])
        if "select min(ordinal) as first_ordinal" in normalized:
            artist = self.ordered[params["ordinal"]]["artist_id"]
            ordinals = [index for index, item in enumerate(self.ordered) if item["artist_id"] == artist]
            return _Rows([{"first_ordinal": ordinals[0], "end_ordinal": ordinals[-1] + 1}])
        if "select payload from library.gallery_projection_occurrences" in normalized:
            return _Rows([{"payload": item} for item in self.ordered[params["offset"]:params["end"]]])
        raise AssertionError(f"Unexpected SQL: {sql}")


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


@pytest.mark.parametrize("size", range(2, 13))
@pytest.mark.parametrize("anchor", [artist for artist, _ in LONG_ARTIST_THEN_SHORT_ONES])
def test_ordinal_previous_pages_from_an_anchored_page_meet_it_without_a_gap(anchor, size):
    from music_app.services import gallery_projection_postgres as projection
    snapshot = browse._prepare_root_gallery_snapshot(long_artist_then_short_rows(), [], {}, {})
    connection = _OrdinalOccurrences(snapshot)
    shown = walk_from_anchor(lambda params: projection.load_gallery_projection_page(
        connection, {}, params, context={"library_id": 1, "generation": 2}), size, anchor)
    assert shown == [item["album_key"] for item in snapshot["ordered"]]


def test_an_ordinal_previous_cursor_whose_end_is_not_its_page_boundary_is_refused():
    from music_app.services import gallery_projection_postgres as projection
    snapshot = browse._prepare_root_gallery_snapshot(long_artist_then_short_rows(), [], {}, {})
    connection, context = _OrdinalOccurrences(snapshot), {"library_id": 1, "generation": 2}
    anchored = projection.load_gallery_projection_page(
        connection, {}, {"gallery_page_size": "5", "gallery_anchor_artist": "F Target"}, context=context)
    _, revision, offset, _, end = browse._root_gallery_cursor_token(anchored[3]["previous_cursor"])
    for forged in (end + 1, len(snapshot["ordered"]), end - 1):
        with pytest.raises(ValueError, match="Invalid gallery cursor"):
            projection.load_gallery_projection_page(connection, {}, {
                "gallery_page_size": "5", "gallery_page_direction": "previous",
                "gallery_cursor": browse._root_gallery_cursor(revision, offset, end=forged)}, context=context)


@pytest.mark.parametrize(
    ("artist", "album", "album_artist"),
    [
        ("Bella Ramsey", "Hilda: Season 2 (Original Series Soundtrack)", "Ryan Carlson"),
        ("Belle Stars", "Rain Man", "Various Artists"),
        ("Ben Del Maestro", "The Lord Of The Rings: The Return Of The King", "Various Artists"),
        ("Beny More", "Dexter: Music From The Showtime Original Series", "Various Artists"),
        ("Beny More", "Dexter: Season 5 (Music From The Showtime Original Series)", "Daniel Licht"),
    ],
)
def test_projection_occurrences_preserve_featured_track_artist_role(
    artist,
    album,
    album_artist,
):
    from music_app.services.gallery_projection_postgres import projection_occurrences

    row = {
        **membership(artist, album),
        "featured_kind": "featured_track_artist",
    }

    result = projection_occurrences({"ordered": [row]})

    assert result == [
        {
            "artist_id": artist,
            "artist_name": artist,
            "album_id": len(album),
            "album_key": album,
            "album_title": album,
            "album_release_year": 2000,
            "featured_kind": "featured_track_artist",
        }
    ]
    hydrated_album = {
        "album_artist": album_artist,
        "artist_relationship": "owned",
    }

    artist_occurrence = browse._copy_album_for_artist_occurrence(
        hydrated_album,
        result[0],
    )

    assert artist_occurrence["artist_relationship"] == "featured"
    assert artist_occurrence["album_artist"] == album_artist


def test_refresh_scheduled_during_publication_runs_once_afterward(monkeypatch):
    from music_app.services import cache, gallery_projection_postgres as projection
    submitted = []
    class Executor:
        def submit(self, action):
            future = Future()
            submitted.append((action, future))
            return future
    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", Executor())
    monkeypatch.setattr(projection, "_PENDING", {})
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-test"}
    calls = []
    def refresh(*args, **kwargs):
        calls.append("refresh")
        if len(calls) == 1:
            for _ in range(3):
                projection._schedule_gallery_projection_refresh(config)
    monkeypatch.setattr(projection, "ensure_gallery_projection_ready", refresh)
    projection._schedule_gallery_projection_refresh(config)
    submitted[0][1].set_result(submitted[0][0]())
    assert len(submitted) == 2
    submitted[1][1].set_result(submitted[1][0]())
    assert calls == ["refresh", "refresh"]
    assert projection._PENDING == {}


def test_only_a_run_that_published_advances_the_process_revision(monkeypatch):
    """Open pages reload their tree once per publication; a refresh that found the gallery
    current, or failed, gives them nothing to reload."""
    from music_app.services import cache, gallery_projection_postgres as projection
    submitted = []
    class Executor:
        def submit(self, action):
            future = Future()
            submitted.append((action, future))
            return future
    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", Executor())
    monkeypatch.setattr(projection, "_PENDING", {})
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-test"}
    before = projection.gallery_process_revision()
    for outcome in ({"built": 0}, RuntimeError("failed"), {"built": 2}, True, False):
        projection._queue(config, "probe", lambda: None)
        if isinstance(outcome, Exception):
            submitted[-1][1].set_exception(outcome)
        else:
            submitted[-1][1].set_result(outcome)
    assert projection.gallery_process_revision() == before + 2
    assert projection._PENDING == {}


def test_readonly_projection_never_connects_or_queues(monkeypatch):
    from music_app.services import gallery_projection_postgres as projection
    def forbidden(*args, **kwargs):
        pytest.fail("read-only browse attempted a write or connection")
    monkeypatch.setattr(projection, "_PENDING", {})
    config = {"SHARED_LIBRARY_BROWSE_ONLY": True, "ALBUM_HAVEN_APP_DATABASE_URL": "owned-test"}
    assert projection.ensure_gallery_projection_ready(config, connect=forbidden) == {"built": 0}
    assert projection.publish_gallery_projection(config, {"library_id": 1}, {}, {}, connect=forbidden) is False
    assert projection._schedule_gallery_projection_refresh(config, connect=forbidden) is None
    assert not projection._PENDING


def test_startup_queues_settings_prewarm_after_gallery_ready(monkeypatch):
    from music_app.services import state, gallery_projection_postgres as projection
    app = SimpleNamespace(config={"ALBUM_HAVEN_APP_DATABASE_URL": "owned-test"}, library_state={}, logger=Mock())
    events = []
    monkeypatch.setattr(
        state,
        "ensure_relation_projection_ready",
        lambda *args, **kwargs: events.append("relations") or {"ready": True},
    )

    def ensure(*args, **kwargs):
        events.append("gallery")
        return {"built": 2}

    monkeypatch.setattr(projection, "ensure_gallery_projection_ready", ensure)
    repository = Mock()
    repository.queue_settings_projection_prewarm.side_effect = lambda: events.append("settings")
    repository_type = Mock(return_value=repository)
    monkeypatch.setattr(state, "PostgresLibraryBrowseRepository", repository_type)

    assert state.ensure_runtime_relation_projection_ready(app)["ready"]

    assert events == ["relations", "gallery", "settings"]
    repository_type.assert_called_once_with(app.config)
    repository.queue_settings_projection_prewarm.assert_called_once_with()


@pytest.mark.parametrize("failure", [RuntimeError, InterruptedError])
def test_startup_gallery_failure_falls_back_but_cancellation_propagates(monkeypatch, failure):
    from music_app.services import state, gallery_projection_postgres as projection, scoped_relation_projection
    app = SimpleNamespace(config={"ALBUM_HAVEN_APP_DATABASE_URL": "owned-test"}, library_state={}, logger=Mock())
    monkeypatch.setattr(state, "ensure_relation_projection_ready", lambda *args, **kwargs: {"ready": True})
    # "owned-test" names no database; the start-up reconciliation check (6fd54d8b4) is not this test's subject.
    monkeypatch.setattr(scoped_relation_projection, "relation_reconciliation_due", lambda *_args, **_kwargs: False)

    def ensure(*args, **kwargs):
        raise failure("owned test")

    monkeypatch.setattr(projection, "ensure_gallery_projection_ready", ensure)
    repository_type = Mock()
    monkeypatch.setattr(state, "PostgresLibraryBrowseRepository", repository_type)
    if failure is InterruptedError:
        with pytest.raises(InterruptedError):
            state.ensure_runtime_relation_projection_ready(app)
    else:
        assert state.ensure_runtime_relation_projection_ready(app)["ready"]
        app.logger.exception.assert_called_once_with(
            "Gallery summary preparation failed; computed browse remains available"
        )
    repository_type.assert_not_called()


def test_startup_without_database_does_not_attempt_gallery_preparation(monkeypatch):
    from music_app.services import state, gallery_projection_postgres as projection, scoped_relation_projection
    app = SimpleNamespace(config={}, library_state={}, logger=Mock())
    monkeypatch.setattr(state, "ensure_relation_projection_ready", lambda *args, **kwargs: {"ready": True})
    ensure = Mock()
    monkeypatch.setattr(projection, "ensure_gallery_projection_ready", ensure)
    # Real readiness refuses without a database; this stub's ready result stands in for it, so the
    # reconciliation check (6fd54d8b4) answers as reconciled rather than failing on the missing URL.
    monkeypatch.setattr(scoped_relation_projection, "relation_reconciliation_due", lambda *_args, **_kwargs: False)
    repository_type = Mock()
    monkeypatch.setattr(state, "PostgresLibraryBrowseRepository", repository_type)
    assert state.ensure_runtime_relation_projection_ready(app)["ready"]
    ensure.assert_not_called()
    repository_type.assert_not_called()
    app.logger.exception.assert_not_called()


def test_startup_without_ready_relations_does_not_queue_settings_prewarm(monkeypatch):
    from music_app.services import state, gallery_projection_postgres as projection
    app = SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "owned-test"},
        library_state={},
        logger=Mock(),
    )
    monkeypatch.setattr(
        state,
        "ensure_relation_projection_ready",
        lambda *args, **kwargs: {"ready": False},
    )
    ensure = Mock()
    repository_type = Mock()
    monkeypatch.setattr(projection, "ensure_gallery_projection_ready", ensure)
    monkeypatch.setattr(state, "PostgresLibraryBrowseRepository", repository_type)

    assert not state.ensure_runtime_relation_projection_ready(app)["ready"]

    ensure.assert_not_called()
    repository_type.assert_not_called()


def test_startup_cancellation_after_gallery_ready_skips_settings_prewarm(monkeypatch):
    from music_app.services import state, gallery_projection_postgres as projection
    cancel_requested = Event()
    app = SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "owned-test"},
        library_state={},
        logger=Mock(),
    )
    monkeypatch.setattr(
        state,
        "ensure_relation_projection_ready",
        lambda *args, **kwargs: {"ready": True},
    )
    monkeypatch.setattr(
        projection,
        "ensure_gallery_projection_ready",
        lambda *args, **kwargs: cancel_requested.set() or {"built": 0},
    )
    repository_type = Mock()
    monkeypatch.setattr(state, "PostgresLibraryBrowseRepository", repository_type)

    with pytest.raises(InterruptedError):
        state.ensure_runtime_relation_projection_ready(
            app,
            cancel_requested=cancel_requested,
        )

    repository_type.assert_not_called()


def test_active_scan_can_render_last_compatible_gallery_snapshot():
    from music_app.services import gallery_projection_postgres as projection

    header = {
        "source_generation": 9,
        "revision": "stale-preview",
        "sidebar": [{"artist": "Artist", "artist_display": "Artist", "count": 1}],
        "album_count": 1,
        "occurrence_count": 1,
    }

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        def fetchone(self):
            return self.rows[0] if self.rows else None

        def fetchall(self):
            return self.rows

    class Connection:
        def execute(self, sql, params=None):
            if "source_generation = %(generation)s" in sql:
                return Cursor([])
            if "order by source_generation desc" in sql:
                assert params["builder_version"] == projection.BUILDER_VERSION
                return Cursor([header])
            if "gallery_projection_occurrences" in sql:
                return Cursor([{"payload": membership("Artist", "album-1")}])
            raise AssertionError(sql)

    page, sidebar, album_count, metadata = projection.load_gallery_projection_page(
        Connection(), {}, {"gallery_page_size": "8"},
        context={"library_id": 1, "generation": 10}, allow_stale=True,
    )

    assert page == [membership("Artist", "album-1")]
    assert sidebar == header["sidebar"]
    assert album_count == 1
    assert metadata["projection_stale"] is True
    assert metadata["source_generation"] == 9


@pytest.mark.parametrize("old_builder", ["root-gallery-v1", "root-gallery-v4"])
@pytest.mark.parametrize("allow_stale", [False, True])
def test_old_gallery_builder_snapshot_uses_computed_fallback(old_builder, allow_stale):
    from music_app.services import gallery_projection_postgres as projection

    class Connection:
        def execute(self, sql, params=None):
            if "gallery_projection_snapshots" in sql:
                row = ({
                    "revision": "old",
                    "sidebar": [],
                    "album_count": 1,
                    "occurrence_count": 1,
                } if params["builder_version"] == old_builder else None)
                return SimpleNamespace(fetchone=lambda: row)
            raise AssertionError("old projection occurrences must not be loaded")

    assert projection.load_gallery_projection_page(
        Connection(), {}, {}, context={"library_id": 1, "generation": 1}, allow_stale=allow_stale,
    ) is None
    assert projection.load_gallery_projection_sidebar(
        Connection(), {}, context={"library_id": 1, "generation": 1},
    ) is None


@pytest.mark.parametrize("cancel_at", [None, "capture", "publication"])
def test_gallery_preparation_cancellation_contract(monkeypatch, cancel_at):
    from threading import Event
    from music_app.services import gallery_projection_postgres as projection
    cancellation = Event()
    if cancel_at == "capture":
        cancellation.set()
    class Connection:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            if cancel_at == "publication":
                cancellation.set()
        def execute(self, *args):
            return SimpleNamespace(fetchall=lambda: [])
    repository = SimpleNamespace(
        _connect_to_database=Connection,
        _load_relation_alias_maps=lambda **kwargs: {"alias_to_canonical": {}},
        _load_keyed_alias_maps=lambda query="", *, connection: {"alias_to_canonical": {}},
        _load_missing_album_rows=lambda **kwargs: [],
    )
    monkeypatch.setattr(browse, "PostgresLibraryBrowseRepository", lambda *args, **kwargs: repository)
    monkeypatch.setattr(projection, "gallery_projection_context", lambda connection: {"library_id": 1, "generation": 1})
    monkeypatch.setattr(projection, "_ready_header", lambda *args: None)
    published = Mock(return_value=True)
    monkeypatch.setattr(projection, "publish_gallery_projection", published)
    if cancel_at:
        with pytest.raises(InterruptedError, match="cancelled"):
            projection.ensure_gallery_projection_ready({}, cancel_requested=cancellation)
        published.assert_not_called()
    else:
        scopes = len(projection.common_gallery_scope_params())
        assert projection.ensure_gallery_projection_ready({}, cancel_requested=cancellation) == {"built": scopes}
        assert published.call_count == scopes


@pytest.mark.parametrize("fails", [False, True])
def test_full_scan_refresh_scheduled_only_after_successful_commit(monkeypatch, fails):
    from music_app.services import cache, gallery_projection_postgres as projection
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    order = []
    adapter = object.__new__(PostgresScanCacheAdapter)
    adapter._connect = Mock()
    def save(*args, **kwargs):
        order.append("commit")
        if fails:
            raise RuntimeError("publication rejected")
        return {"ready": True}
    monkeypatch.setattr(adapter, "save_snapshot", save)
    monkeypatch.setattr(cache, "_select_runtime_scan_cache_adapter", lambda config: adapter)
    monkeypatch.setattr(projection, "_schedule_gallery_projection_refresh", lambda *args, **kwargs: order.append("refresh"))
    if fails:
        with pytest.raises(RuntimeError):
            cache.save_cache_to_disk_for_config({}, {}, "root", 1)
        assert order == ["commit"]
    else:
        assert cache.save_cache_to_disk_for_config({}, {}, "root", 1) == {"ready": True}
        assert order == ["commit", "refresh"]


@pytest.mark.parametrize("size", [8, 50])
@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize("deleted_occurrence", [None, "stale", "current"])
def test_ready_page_bounds_hydration_and_bypasses_membership_work(monkeypatch, size, missing, deleted_occurrence):
    from music_app.services import gallery_projection_postgres as projection
    from tests.py.test_library_browse_postgres import _browse_album_row, _EmptyAlbumRatingsService
    rows = [_browse_album_row(artist="Artist", album_id=i, album_key=f"album-{i}", title=f"Album {i}")
            for i in range(1, 102)]
    snapshot = browse._prepare_root_gallery_snapshot(rows, [], {}, browse._root_sidebar_view_state({}))
    if missing:
        for row in snapshot["ordered"]:
            row["missing_album_key"] = row["album_key"]
            row["album_id"] = None
    else:
        for row in snapshot["ordered"]:
            row["album_key"] = f"legacy-{row['album_key']}"
    if deleted_occurrence:
        rows.clear()
    calls = []
    class Connection:
        def execute(self, sql, params=None):
            calls.append((sql, params))
            if "gallery_album_ids" in (params or {}):
                result = [row for row in rows if row["album_id"] in params["gallery_album_ids"]]
            elif sql == browse._PAGE_ARTIST_FACTS_SQL:
                assert len(params["facts_album_ids"]) == size
                result = []
            elif sql == browse._relation_alias_maps_sql():
                result = [{"alias_to_canonical": {}, "canonical_to_aliases": {}}]
            else:
                assert sql.startswith(("SET TRANSACTION", "SET LOCAL enable_seqscan"))
                result = []
            return type("Cursor", (), {"fetchall": lambda self: result})()
        def rollback(self):
            calls.append(("rollback", None))
        def close(self):
            calls.append(("close", None))
    connection = Connection()
    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-test"}, connect=lambda _: connection,
        album_ratings_service=_EmptyAlbumRatingsService())
    monkeypatch.setattr(projection, "gallery_projection_context", lambda connection: {"library_id": 1})
    load_options = []
    def load_projection(connection, state, params, **kwargs):
        load_options.append(kwargs)
        page = browse._select_root_gallery_snapshot_page(snapshot, params)
        page[3]["projection_stale"] = deleted_occurrence == "stale"
        return page
    monkeypatch.setattr(projection, "load_gallery_projection_page", load_projection)
    refresh = Mock()
    monkeypatch.setattr(projection, "_schedule_gallery_projection_refresh", refresh)
    def forbidden(*args, **kwargs):
        pytest.fail("ready page recomputed whole membership or alias readiness")
    monkeypatch.setattr(repository, "_load_relation_alias_maps", forbidden)
    # The page reads its artists' aliases by key (owner, 12-04); these artists have none.
    monkeypatch.setattr(repository, "_load_keyed_alias_maps",
                        lambda _query="", *, connection: {"alias_to_canonical": {}, "canonical_to_aliases": {}})
    monkeypatch.setattr(browse, "_prepare_root_gallery_snapshot", forbidden)
    missing_calls = []
    def load_missing(*, album_keys, connection):
        missing_calls.append(album_keys)
        if deleted_occurrence:
            return []
        return [{"key": key, "name": key, "album_artist": "Artist"} for key in album_keys]
    monkeypatch.setattr(repository, "_load_missing_album_rows", load_missing if missing else forbidden)
    if missing:
        monkeypatch.setattr(browse, "_missing_album_projection_payloads", lambda rows, **kwargs: rows)
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **kwargs: [])
    monkeypatch.setattr(repository._inventory_repository, "load_support_state", lambda **kwargs:
                        {"ignored_version_keys": [], "manual_version_links": {}})
    monkeypatch.setattr(browse, "_queue_display_cover_variants_for_groups", lambda *args: None)
    if deleted_occurrence:
        expected_error = browse.GalleryProjectionPending if deleted_occurrence == "stale" else ValueError
        expected_message = "Gallery is being prepared" if deleted_occurrence == "stale" else "restart required"
        with pytest.raises(expected_error, match=expected_message):
            repository.build_root_startup_preview_payload(
                query_params={"gallery_page_size": str(size)},
                library_state={"scan_in_progress": True},
            )
        # 6.5 option 1: a stale common-scope page waits for its owners (startup, scans, the watcher, tag
        # saves); a request never schedules the refresh.
        assert refresh.call_count == 0
        assert calls[-2:] == [("rollback", None), ("close", None)]
        return
    payload = repository.build_root_startup_preview_payload(
        query_params={"gallery_page_size": str(size)},
        library_state={"scan_in_progress": True},
    )
    assert payload["album_count"] == 101
    assert sum(len(group["albums"]) for group in payload["artist_groups"]) == size
    hydrated = [params["gallery_album_ids"] for _, params in calls if params and "gallery_album_ids" in params]
    if missing:
        assert not hydrated
        assert len(missing_calls) == 1 and len(missing_calls[0]) == size
    else:
        assert len(hydrated) == 1 and len(hydrated[0]) == size
    assert load_options == [{"context": {"library_id": 1}, "allow_stale": True, "include_sidebar": True}]
    assert calls[-2:] == [("rollback", None), ("close", None)]


def test_startup_projection_probe_can_defer_refresh_work(monkeypatch):
    from music_app.services import gallery_projection_postgres as projection
    from tests.py.test_library_browse_postgres import _EmptyAlbumRatingsService

    class Cursor:
        def fetchall(self):
            return []

    class Connection:
        def execute(self, _sql, _params=None):
            return Cursor()

        def rollback(self):
            pass

        def close(self):
            pass

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-test"},
        connect=lambda _url: Connection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        projection, "gallery_projection_context", lambda _connection: {"library_id": 1}
    )
    monkeypatch.setattr(
        projection, "load_gallery_projection_page", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        projection,
        "_schedule_gallery_projection_refresh",
        lambda *_args, **_kwargs: pytest.fail(
            "startup projection probe queued foreground-competing work"
        ),
    )

    with pytest.raises(browse.GalleryProjectionPending):
        repository.build_root_startup_preview_payload(
            query_params={"gallery_page_size": "8"},
        )


def test_selected_startup_sidebar_uses_only_current_gallery_projection(monkeypatch):
    from music_app.services import gallery_projection_postgres as projection
    from tests.py.test_library_browse_postgres import _EmptyAlbumRatingsService

    events = []

    class Connection:
        def execute(self, sql, _params=None):
            events.append(str(sql))
            return None

        def rollback(self):
            events.append("rollback")

        def close(self):
            events.append("close")

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-test"},
        connect=lambda _url: Connection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(projection, "gallery_projection_context", lambda _connection: {"library_id": 1})
    monkeypatch.setattr(
        projection,
        "load_gallery_projection_sidebar",
        lambda _connection, _state, **_kwargs: (
            [
                {"artist": "Broadcast", "artist_display": "Broadcast", "count": 2},
                {"artist": "Stereolab", "artist_display": "Stereolab", "count": 1},
            ],
            3,
            2,
        ),
        raising=False,
    )
    # The live root sidebar query is gone (audit 2026-12-09 H2); the payload comes from the projection alone.
    payload = repository.build_projected_root_sidebar_payload(
        query_params={"category": ["main_library"]},
    )

    assert payload == {
        "artists_sidebar": [
            {"artist": "Broadcast", "artist_display": "Broadcast", "count": 2},
            {"artist": "Stereolab", "artist_display": "Stereolab", "count": 1},
        ],
        "artists_sidebar_start": 0,
        "artist_count": 2,
        "album_count": 3,
        "show_all_artists_sidebar_link": True,
    }
    # One read-only snapshot, then the lease ends. Since f9a7873e9 the sidebar reads through the browse
    # connection context: a pooled lease is reset by the pool, and an owned connection is closed, which
    # discards the read-only transaction (no explicit rollback).
    assert events == ["SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY", "close"]


@pytest.mark.parametrize("relations", ["ready", "cold", "pending"])
def test_pending_relation_rebuild_publishes_last_families_then_rebuilt_families(monkeypatch, relations):
    """Keep last families: a pending rebuild publishes the gallery at once with
    the last published aliases (the watcher-found artist visible, ungrouped),
    then again once the rebuilt relations change the source generation. A cold
    start with no published projection still waits for the rebuild."""
    from contextlib import contextmanager
    from threading import Event
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services import relation_projection_postgres as relation_projection

    family = {"Kipelov": "Кипелов"}
    rebuilt_family = {**family, "Kipelov Live": "Кипелов"}
    membership_rows = [
        dict(membership(artist, key), album_id=album_id)
        for album_id, (artist, key) in enumerate([
            ("Кипелов", "kipelov::a"),
            ("Kipelov", "kipelov::b"),
            # Found by the watcher after the last relation build.
            ("Kipelov Live", "kipelov::c"),
        ], start=1)
    ]
    store = SimpleNamespace(
        generation=1,
        aliases={
            "ready": {"alias_to_canonical": rebuilt_family, "projection_stale_reason": ""},
            "cold": {"alias_to_canonical": {}, "projection_stale_reason": "missing_projection"},
            "pending": {
                "alias_to_canonical": family,
                "projection_stale_reason": "projection_not_ready",
                "projection_structure_complete": True,
            },
        }[relations],
        published={},
        events=[],
    )

    class Connection:
        def execute(self, *_args):
            return SimpleNamespace(fetchall=lambda: list(membership_rows))

    class Repository:
        def __init__(self, config, *, connect):
            pass

        def _load_relation_alias_maps(self, connection=None):
            return dict(store.aliases)

        def _load_keyed_alias_maps(self, query="", *, connection):
            return dict(store.aliases)

        def _load_missing_album_rows(self, connection=None):
            return []

        @contextmanager
        def _connect_to_database(self):
            yield Connection()

    def rebuild(_config, **_kwargs):
        store.events.append("rebuild")
        store.aliases = {"alias_to_canonical": rebuilt_family, "projection_stale_reason": ""}
        # The relation publication is a gallery source change.
        store.generation += 1

    def publish(_config, context, state, snapshot, **_kwargs):
        store.events.append("publish")
        store.published[(gallery.gallery_projection_scope_key(state), context["generation"])] = snapshot["sidebar"]
        return True

    monkeypatch.setattr(browse, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(relation_projection, "ensure_relation_projection_ready", rebuild)
    monkeypatch.setattr(gallery, "gallery_projection_context", lambda _connection: {
        "library_id": 1, "generation": store.generation,
    })
    monkeypatch.setattr(gallery, "_ready_header", lambda _connection, context, state: (
        (gallery.gallery_projection_scope_key(state), context["generation"]) in store.published
    ))
    monkeypatch.setattr(gallery, "publish_gallery_projection", publish)

    result = gallery.ensure_gallery_projection_ready(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture"}, cancel_requested=Event(),
    )

    root_scope = gallery.gallery_projection_scope_key(browse._root_sidebar_view_state({}))
    grouped = [{"artist": "Кипелов", "artist_display": "Кипелов", "count": 3}]
    every_scope = ["publish"] * len(gallery.common_gallery_scope_params())
    if relations == "ready":
        assert store.events == every_scope
        assert store.published[(root_scope, 1)] == grouped
    elif relations == "cold":
        assert store.events == ["rebuild", *every_scope]
        assert (root_scope, 1) not in store.published
        assert store.published[(root_scope, 2)] == grouped
    else:
        assert store.events == [*every_scope, "rebuild", *every_scope]
        # Before the rebuild: the family stays grouped and the new artist shows.
        assert sorted(store.published[(root_scope, 1)], key=lambda entry: entry["artist"]) == [
            {"artist": "Kipelov Live", "artist_display": "Kipelov Live", "count": 1},
            {"artist": "Кипелов", "artist_display": "Кипелов", "count": 2},
        ]
        # After the background publication the new artist joins its family.
        assert store.published[(root_scope, 2)] == grouped
    assert result == {"built": store.events.count("publish")}


def test_failed_refresh_still_runs_the_trailing_demand_queued_behind_it(monkeypatch):
    """PR #159 review H4: the trailing refresh was queued by a later change, so it runs after a failure."""
    from concurrent.futures import Future
    from music_app.services import cache
    from music_app.services import gallery_projection_postgres as gallery

    submitted = []

    class Executor:
        def submit(self, action):
            future = Future()
            submitted.append(future)
            return future

    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", Executor())
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://failed-refresh-fixture"}
    first = gallery._schedule_gallery_projection_refresh(config)
    assert gallery._schedule_gallery_projection_refresh(config) is None
    first.set_exception(RuntimeError("temporary repair failure"))
    assert len(submitted) == 2
    assert gallery._schedule_gallery_projection_refresh(config) is None  # coalesces into the running follow-up
    submitted[1].set_result({"built": 1})
    assert len(submitted) == 3
    submitted[2].set_result({"built": 0})
    assert (config["ALBUM_HAVEN_APP_DATABASE_URL"], "refresh") not in gallery._PENDING


def test_a_failed_queued_run_still_runs_its_latest_trailing_follow_up(monkeypatch):
    from concurrent.futures import Future
    from music_app.services import cache
    from music_app.services import gallery_projection_postgres as gallery

    submitted = []

    class Executor:
        def submit(self, action):
            future = Future()
            submitted.append((action, future))
            return future

    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", Executor())
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://failed-refresh-fixture"}
    old, middle, latest = object(), object(), object()
    first = gallery._queue(config, "refresh", old, trailing=True)
    assert gallery._queue(config, "refresh", middle, trailing=True) is None
    assert gallery._queue(config, "refresh", latest, trailing=True) is None
    first.set_exception(RuntimeError("temporary refresh failure"))
    assert [action for action, future in submitted] == [old, latest]
    submitted[1][1].set_result(True)
    assert (config["ALBUM_HAVEN_APP_DATABASE_URL"], "refresh") not in gallery._PENDING


def test_gallery_snapshot_anchor_resolves_published_artist_alias():
    snapshot = browse._prepare_root_gallery_snapshot(
        [membership("Artist alias", "album-one")], [],
        {"Artist alias": "Canonical artist"}, {},
    )
    page, _, _, metadata = browse._select_root_gallery_snapshot_page(
        snapshot, {"gallery_page_size": "3", "gallery_anchor_artist": "Artist alias"},
    )
    assert page[0]["artist_name"] == "Canonical artist"
    assert metadata["anchor_artist"] == "Artist alias"
    assert metadata["anchor_group_artist"] == "Canonical artist"


@pytest.mark.parametrize("stale", [False, True])
def test_persisted_gallery_anchor_resolves_published_artist_alias(monkeypatch, stale):
    from music_app.services import gallery_projection_postgres as projection
    header = {"source_generation": 1, "revision": "r1", "sidebar": [],
              "album_count": 1, "occurrence_count": 1}
    monkeypatch.setattr(projection, "_ready_header", lambda *_args, **_kwargs: None if stale else header)
    monkeypatch.setattr(projection, "_latest_compatible_header", lambda *_args, **_kwargs: header)
    displayed_artist = "Artist alias" if stale else "Canonical artist"

    class Cursor:
        def __init__(self, rows): self.rows = rows
        def fetchone(self): return self.rows[0] if self.rows else None
        def fetchall(self): return self.rows

    class Connection:
        def execute(self, sql, params=None):
            if "canonical_to_aliases" in sql:
                assert not stale, "Do not apply current aliases to an older snapshot"
                return Cursor([{"alias_to_canonical": {"Artist alias": "Canonical artist"}}])
            if "min(ordinal) as ordinal" in sql:
                return Cursor([{"ordinal": 0 if params["anchor_artist"] == displayed_artist else None}])
            if "first_ordinal" in sql:
                return Cursor([{"first_ordinal": 0, "end_ordinal": 1}])
            if "select payload" in sql:
                return Cursor([{"payload": membership(displayed_artist, "album-one")}])
            raise AssertionError(sql)

    page, _, _, metadata = projection.load_gallery_projection_page(
        Connection(), {}, {"gallery_page_size": "3", "gallery_anchor_artist": "Artist alias"},
        context={"library_id": 1, "generation": 2 if stale else 1}, allow_stale=stale,
    )
    assert page[0]["artist_name"] == displayed_artist
    assert metadata["anchor_artist"] == "Artist alias"
    assert metadata["anchor_group_artist"] == displayed_artist



def test_builder_bump_serves_the_previous_builders_snapshot_from_its_own_scope(monkeypatch):
    from music_app.services import gallery_projection_postgres as projection

    monkeypatch.setattr(projection, "BUILDER_VERSION", "root-gallery-next")
    monkeypatch.setattr(projection, "SERVABLE_PREVIOUS_BUILDER_VERSIONS", ("root-gallery-previous",))
    previous_scope = projection.gallery_projection_scope_key({}, "root-gallery-previous")
    header = {"source_generation": 9, "revision": "b" * 64, "album_count": 1, "occurrence_count": 1,
              "sidebar": [{"artist": "Artist", "artist_display": "Artist", "count": 1}]}
    header_versions, occurrence_scopes = [], []

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        def fetchone(self):
            return self.rows[0] if self.rows else None

        def fetchall(self):
            return self.rows

    class Connection:
        def execute(self, sql, params=None):
            if "source_generation = %(generation)s" in sql:
                return Cursor([])
            if "order by source_generation desc" in sql:
                header_versions.append(params["builder_version"])
                assert params["scope_key"] == projection.gallery_projection_scope_key({}, params["builder_version"])
                return Cursor([header] if params["builder_version"] == "root-gallery-previous" else [])
            if "gallery_projection_occurrences" in sql:
                occurrence_scopes.append(params["scope_key"])
                return Cursor([{"payload": membership("Artist", "album-1")}])
            raise AssertionError(sql)

    context = {"library_id": 1, "generation": 10}
    page, sidebar, _count, metadata = projection.load_gallery_projection_page(
        Connection(), {}, {"gallery_page_size": "8"}, context=context, allow_stale=True)

    assert header_versions == ["root-gallery-next", "root-gallery-previous"]
    assert occurrence_scopes == [previous_scope]
    assert page == [membership("Artist", "album-1")] and sidebar == header["sidebar"]
    assert metadata["projection_stale"] is True
    # The tree serves the previous builder's sidebar for the current library generation, and once an edit has
    # moved the generation past it only to a caller that allows a stale tree.
    assert projection.load_gallery_projection_sidebar(Connection(), {}, context=context) is None
    assert projection.load_gallery_projection_sidebar(Connection(), {}, context=context, allow_stale=True) == (
        header["sidebar"], 1, 1)
    current = {**context, "generation": header["source_generation"]}
    assert projection.load_gallery_projection_sidebar(Connection(), {}, context=current) == (header["sidebar"], 1, 1)


def test_builder_bump_serves_the_previous_builders_membership_from_its_own_scope(monkeypatch):
    """The incremental membership path: a previous builder's header serves its own scope's entries."""
    from music_app.services import gallery_projection_postgres as projection

    monkeypatch.setattr(projection, "BUILDER_VERSION", "root-gallery-next")
    monkeypatch.setattr(projection, "SERVABLE_PREVIOUS_BUILDER_VERSIONS", ("root-gallery-previous",))
    previous_scope = projection.gallery_projection_scope_key({}, "root-gallery-previous")
    header = {"source_generation": 9, "revision": "b" * 64, "album_count": 1, "occurrence_count": 1,
              "sidebar": [{"artist": "Artist", "artist_display": "Artist", "count": 1}]}
    header_versions, entry_scopes = [], []

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        def fetchone(self):
            return self.rows[0] if self.rows else None

        def fetchall(self):
            return self.rows

    class Connection:
        def execute(self, sql, params=None):
            if "from library.gallery_membership_headers header" in sql:
                if "source_generation = %(generation)s" in sql:
                    return Cursor([])
                header_versions.append(params["builder_version"])
                assert params["scope_key"] == projection.gallery_projection_scope_key({}, params["builder_version"])
                return Cursor([header] if params["builder_version"] == "root-gallery-previous" else [])
            if "from library.gallery_membership_entries" in sql:
                entry_scopes.append(params["scope_key"])
                return Cursor([{"artist_id": "1", "album_key": "album-1", "payload": membership("Artist", "album-1")}])
            if "select revision from library.gallery_membership_headers" in sql:
                assert params["scope_key"] == previous_scope
                return Cursor([{"revision": header["revision"]}])
            raise AssertionError(sql)

    context = {"library_id": 1, "generation": 10, "incremental_membership": True}
    page, sidebar, _count, metadata = projection.load_gallery_projection_page(
        Connection(), {}, {"gallery_page_size": "8"}, context=context, allow_stale=True)

    assert header_versions == ["root-gallery-next", "root-gallery-previous"]
    assert entry_scopes and set(entry_scopes) == {previous_scope}
    assert page == [membership("Artist", "album-1")] and sidebar == header["sidebar"]
    assert metadata["projection_stale"] is True


def _bump_builder(monkeypatch, projection):
    monkeypatch.setattr(projection, "BUILDER_VERSION", "root-gallery-next")
    monkeypatch.setattr(projection, "SERVABLE_PREVIOUS_BUILDER_VERSIONS", ("root-gallery-previous",))


def test_builder_bump_serves_the_previous_builders_artist_tree_window(monkeypatch):
    """The tree window answers from the previous builder's header, as the page does, until the running one's is
    published; it is pending only when neither is."""
    from music_app.services import gallery_artist_tree, gallery_projection_postgres as projection

    _bump_builder(monkeypatch, projection)
    running, previous = (projection.gallery_projection_scope_key(browse._root_sidebar_view_state({}), version)
                         for version in ("root-gallery-next", "root-gallery-previous"))
    context = {"library_id": 1, "generation": 10, "publication_revision": 4, "incremental_membership": True}
    monkeypatch.setattr(projection, "gallery_projection_context", lambda _connection: context)
    published, asked = {previous}, []

    def header(_connection, _library_id, scope_key):
        asked.append(scope_key)
        if scope_key not in published:
            raise browse.GalleryProjectionPending("Gallery is being prepared.")
        return {"artist_count": 3, "revision": "b" * 64}

    monkeypatch.setattr(gallery_artist_tree, "artist_tree_header", header)
    monkeypatch.setattr(gallery_artist_tree, "artist_tree_window", lambda _connection, _library_id, scope_key, **_kw: (
        asked.append(scope_key) or []))
    assert browse._read_artist_tree_window(object(), {"start": "0", "size": "10"})["artist_count"] == 3
    assert asked == [running, previous, previous]
    published.clear()
    with pytest.raises(browse.GalleryProjectionPending) as pending:
        browse._read_artist_tree_window(object(), {"start": "0", "size": "10"})
    assert pending.value.publication_revision == 4


def test_builder_bump_previews_the_previous_builders_entries_and_retires_them_only_with_the_last_scope(monkeypatch):
    from music_app.services import gallery_projection_postgres as projection

    _bump_builder(monkeypatch, projection)
    states = [browse._root_sidebar_view_state(params) for params in projection.common_gallery_scope_params()]
    keys = {version: [projection.gallery_projection_scope_key(state, version) for state in states]
            for version in ("root-gallery-next", "root-gallery-previous")}
    entry = membership("Artist", "album-1")
    calls = []

    class Connection:
        def execute(self, sql, params=None):
            calls.append((" ".join(sql.split()), params))
            rows = ([{"payload": entry}] if params.get("scope_key") in keys["root-gallery-previous"]
                    else [{"published": True}] if "patch_gallery_membership" in sql else [])
            return type("Cursor", (), {"fetchall": lambda _self: rows, "fetchone": lambda _self: rows[0]})()

    context = {"library_id": 1, "generation": 10, "incremental_membership": True}
    assert projection.load_gallery_projection_preview_entries(
        Connection(), states[0], ["Artist"], per_artist=2, context=context) == [entry]
    assert [params["scope_key"] for _sql, params in calls] == [
        keys["root-gallery-next"][0], keys["root-gallery-previous"][0]]

    calls.clear()
    snapshot = {"revision": "a" * 64, "sidebar": [], "album_count": 0, "ordered": []}
    assert projection._publish_gallery_projection_on_connection(Connection(), context, states[0], snapshot) is True
    retire_sql, retire_params = calls[-1]
    assert "library.retire_other_gallery_builders" in retire_sql and "where not exists" in retire_sql
    assert retire_params["previous_keys"] == keys["root-gallery-previous"]
    assert retire_params["running_keys"] == keys["root-gallery-next"]


def test_a_refresh_queued_during_a_run_runs_after_it_whether_or_not_the_run_failed(monkeypatch):
    """A change committed during a running refresh is published by the run after it (FTC-SEARCH-NAV-033);
    a failed run never drops it, and only a run that built something advances the publication revision."""
    from music_app.services import cache, gallery_projection_postgres as projection
    submitted, events = [], []

    class Executor:
        def submit(self, action):
            future = Future()
            submitted.append((action, future))
            return future

    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", Executor())
    monkeypatch.setattr(projection, "_PENDING", {})
    monkeypatch.setattr(projection, "_PROCESS_REVISION", 0)
    monkeypatch.setattr(projection, "ensure_gallery_projection_ready",
                        lambda *args, **kwargs: events.append("run") or {"built": 1})
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-test"}

    projection.schedule_full_gallery_projection_refresh(config)
    projection.schedule_full_gallery_projection_refresh(config)
    assert len(submitted) == 1, "the second call waits for the run already going"
    submitted[0][0]()
    submitted[0][1].set_exception(RuntimeError("refresh failed"))
    assert len(submitted) == 2, "a failed run still starts the run that includes the later change"
    assert projection.gallery_process_revision() == 0
    submitted[1][1].set_result(submitted[1][0]())
    assert events == ["run", "run"]
    assert projection.gallery_process_revision() == 1
    assert not projection._PENDING


def test_a_refresh_without_a_database_queues_nothing(monkeypatch):
    from music_app.services import gallery_projection_postgres as projection
    monkeypatch.setattr(projection, "_PENDING", {})
    assert projection.schedule_full_gallery_projection_refresh({"ALBUM_HAVEN_APP_DATABASE_URL": ""}) is None
    assert not projection._PENDING


def test_status_revision_is_the_committed_one_and_each_watcher_change_queues_its_drain(monkeypatch):
    """A watcher change publishes its albums or journals them for the keyed drain, so /status reports the
    committed revision at once and no change waits for a whole-library refresh."""
    from music_app.services import state
    drains = []
    monkeypatch.setattr(state, "queue_journaled_relation_drain", lambda config, **_options: drains.append(config))
    for name in ("invalidate_problematic_albums_payload_cache", "invalidate_utility_rules_payload_cache",
                 "invalidate_postgres_utility_projection_cache", "library_browse_postgres_is_effective"):
        monkeypatch.setattr(state, name, lambda *args, **kwargs: False)
    library_state = {"inventory_mutation_revision": 4}
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-test"}

    state.invalidate_targeted_library_projections(library_state, config, revision=5, affected_album_keys=("a",))
    state.invalidate_targeted_library_projections(library_state, config, revision=6, affected_album_keys=("b",))

    assert library_state["inventory_mutation_revision"] == 6
    assert state.status_inventory_mutation_revision(library_state) == 6
    assert drains == [config, config]


def test_full_relation_publication_reads_missing_albums_once_for_every_header(monkeypatch):
    """PR #159 review L7: one complete snapshot per header, sharing one read of the missing-album rows."""
    from types import SimpleNamespace

    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services import library_browse_postgres as browse

    headers = [{"scope_key": key, "view_state": {"scope": key}, "source_generation": 3} for key in ("a", "b", "c")]
    loads, patched = [], []

    class Connection(NamedCursors):
        def execute(self, sql, params=None):
            text = " ".join(str(sql).split())
            rows = []
            if "from library.gallery_membership_headers" in text:
                rows = headers
            elif "patch_gallery_membership" in text:
                patched.append(params["scope_key"])
                rows = [{"published": True}]
            return SimpleNamespace(fetchall=lambda: list(rows), fetchone=lambda: rows[0] if rows else None)

    class Repository:
        def __init__(self, _config):
            pass

        def _load_missing_album_rows(self, *, connection):
            loads.append(connection)
            return []

    monkeypatch.setattr(gallery, "gallery_projection_context",
                        lambda _c: {"library_id": 1, "generation": 4, "incremental_membership": True})
    monkeypatch.setattr(gallery, "_refresh_all_stray_duplicate_ownership", lambda _c: None)
    monkeypatch.setattr(browse, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(browse, "_root_browse_alias_to_canonical", lambda aliases: aliases)
    monkeypatch.setattr(browse, "_root_gallery_membership_sql", lambda: "select membership")
    monkeypatch.setattr(browse, "_root_sidebar_params", lambda state: {})
    monkeypatch.setattr(browse, "_missing_album_projection_payloads", lambda rows, view_state: [])
    monkeypatch.setattr(browse, "_prepare_root_gallery_snapshot",
                        lambda rows, missing, aliases, state: {"ordered": [], "revision": "r"})
    monkeypatch.setattr(gallery, "membership_rows", lambda snapshot: [])

    gallery.finish_full_relation_publication(Connection(), {}, {"alias_to_canonical": {}})

    assert patched == ["a", "b", "c"]
    assert len(loads) == 1
