"""Single-album edits preserve unrelated cached gallery membership."""
import re

import pytest
from music_app.services import gallery_projection_postgres as gallery
from music_app.services import library_browse_postgres as browse
from tests.py.test_root_gallery_pagination import (
    LONG_ARTIST_THEN_SHORT_ONES, long_artist_then_short_rows, walk_from_anchor,
)


def test_scoped_missing_gallery_candidates_are_filtered_before_materialization():
    sql = browse._missing_albums_sql(scoped_albums=True)
    candidate = sql.split("stale_album_candidates as materialized (", 1)[1].split("missing_albums as (", 1)[0]
    assert "unnest(%(album_keys)s::text[]) as named(album_key)" in candidate
    assert "albums.album_key = wanted.album_key" in candidate
    assert "__STALE_ALBUM_SCOPE__" not in browse._missing_albums_sql()


@pytest.mark.parametrize("build", [
    lambda: browse._root_gallery_membership_sql(candidate_albums_only=True),
    browse._exact_artist_match_sql,
    browse._selected_artist_preview_sql,
    browse._artist_preview_rows_sql,
    browse._search_preview_sql,
], ids=["membership", "exact_artist", "selected_artist_preview", "artist_preview", "search_preview"])
def test_every_named_album_read_finds_eligible_tracks_by_key(build):
    # Measured 2026-12-01: joined, the planner paired each named album with a full read of the library's files
    # (2.3 billion comparisons for 14,671 albums). Each album's tracks, then each track's files, by index.
    sql = " ".join(build().split())
    eligible = re.split(r"eligible_album_tracks as (?:not )?materialized \(", sql, maxsplit=1)[1].lstrip()
    assert eligible.startswith(
        "select candidate_track.library_id, candidate_track.album_id, candidate_track.id as track_id")
    assert "from search_candidate_album_ids join bootstrap_context" in eligible
    assert ("select keyed.* from library.local_tracks keyed "
            "where keyed.album_id = search_candidate_album_ids.album_id offset 0") in eligible
    assert ("select keyed.* from library.local_track_files keyed where keyed.track_id = candidate_track.id "
            "and keyed.scan_cache_stale is false offset 0") in eligible
    body = eligible.split(") as candidate_file", 1)[1].split("eligible_album_tracks", 1)[0]
    assert "library.local_tracks" not in body and "library.local_track_files" not in body


@pytest.mark.parametrize("named_artists", [False, True])
def test_page_and_preview_album_rows_read_no_track_or_file(named_artists):
    # root-gallery-v7: each album's eligible track count and duration ride in its membership payload.
    sql = browse._root_gallery_page_rows_sql(named_artists=named_artists)
    assert "library.local_albums.id = any(%(gallery_album_ids)s::bigint[])" in sql
    assert "select keyed.* from library.local_album_featured_artists keyed" in sql
    assert "local_tracks" not in sql and "local_track_files" not in sql


def test_incremental_rows_preserve_root_oracle_sort_and_occurrence_identity():
    rows = [
        {"artist_name": name, "album_id": index, "album_key": key,
         "album_title": title, "album_release_year": year}
        for index, (name, key, title, year) in enumerate([
            ("# Artist", "punctuation", "Last", 2020),
            ("2 Artist", "number", "First", 1999),
            ("Artist", "old", "Older", 1980),
            ("Artist", "new", "Newer", 2000),
        ], 1)
    ]
    snapshot = browse._prepare_root_gallery_snapshot(rows, [], {}, {})
    normalized = gallery.membership_rows(snapshot)
    assert [row["payload"]["album_key"] for row in sorted(
        normalized, key=lambda row: (row["artist_sort"], row["artist_id"],
                                    row["album_year"], row["album_sort"], row["album_key"])
    )] == [row["album_key"] for row in snapshot["ordered"]]
    assert all(row["artist_id"] == row["payload"]["artist_id"] for row in normalized)


def test_gallery_patch_reads_only_affected_album_membership(monkeypatch):
    calls = []
    state = {"gallery_scope": "all", "visible_library_categories": []}

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

        def fetchone(self):
            return self.rows[0] if self.rows else None

    scope_key = gallery.gallery_projection_scope_key(state)

    class Connection:
        def execute(self, sql, params=None, **_options):
            calls.append((sql, params))
            # 6.5 (11-23): every header is patched in one statement; a refusal is that header's false.
            if "patch_gallery_membership" in sql:
                return Cursor([{"scope_key": patch["scope_key"], "published": True} for patch in params["patches"].obj])
            if "gallery_membership_headers" in sql:
                return Cursor([{"scope_key": scope_key,
                                "view_state": state, "revision": "a" * 64, "source_generation": 7}])
            if "local_relation_projection_entries" in sql:
                assert params == {'library_id': 1, 'names': ['New Artist', 'guest alias', 'missing alias']}
                assert "entry_key=wanted.name" in sql
                return Cursor([{'entry_key': 'guest alias', 'payload': 'Guest Canonical'},
                               {'entry_key': 'missing alias', 'payload': 'Missing Canonical'}])
            if "jsonb_to_recordset(%(headers)s)" in sql:
                # Every header's visible albums in one statement, over the candidate rows' albums only.
                assert [header["scope_key"] for header in params["headers"].obj] == [scope_key]
                assert params["gallery_album_ids"] == [18]
                return Cursor([{"scope_key": scope_key, "album_id": 18}])
            assert sql == "scoped-membership"
            assert params["gallery_album_ids"] == [17, 18]
            return Cursor([{"artist_name": "New Artist", "album_id": 18,
                            "album_key": "new artist::new", "album_title": "New",
                            "album_release_year": 2020},
                {"artist_name": "guest alias", "album_id": 18,
                 "album_key": "new artist::new", "album_title": "New", "album_release_year": 2020}])

    class Repository:
        def __init__(self, *_args, **_kwargs):
            pass

        def _read_missing_album_rows(self, connection, *, album_keys):
            assert album_keys == ["new artist::new", "old artist::old"]
            return [{'key': 'old artist::old', 'album_artist': 'missing alias', 'name': 'Old', 'year': 1980}]

    def membership_query(*, candidate_albums_only=False):
        assert candidate_albums_only, "patch must never load full-library memberships"
        return "scoped-membership"

    monkeypatch.setattr(browse, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(browse, "_missing_album_projection_payloads", lambda rows, **_kwargs: rows)
    monkeypatch.setattr(browse, "_root_gallery_membership_sql", membership_query)
    monkeypatch.setattr(gallery, "gallery_projection_context", lambda _connection: {
        "library_id": 1, "generation": 8, "incremental_membership": True,
    })
    count = gallery.patch_gallery_membership_in_transaction(
        Connection(), {}, affected_album_ids=[17, 18],
        affected_album_keys=["old artist::old", "new artist::new"],
        alias_to_canonical={"New Artist": "New Artist"}, expected_generation=7,
    )
    assert count == 1
    published = next(params for sql, params in calls if "patch_gallery_membership" in sql)
    assert [patch["expected_generation"] for patch in published["patches"].obj] == [7]
    assert published["generation"] == 8
    assert published["affected_album_keys"] == ["new artist::new", "old artist::old"]

    patched_rows = published["patches"].obj[0]["rows"]
    assert {row['payload']['artist_name'] for row in patched_rows} == {'New Artist', 'Guest Canonical', 'Missing Canonical'}

def test_gallery_patch_does_not_promote_a_stale_baseline(monkeypatch):
    """A header at another generation than the expected baseline is never patched: the publication refuses
    before any membership work (the header query loads every header; each one's generation is checked)."""
    state = {"gallery_scope": "all", "visible_library_categories": []}

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

    class Connection:
        def execute(self, sql, params=None):
            assert "gallery_membership_headers" in sql and "source_generation" in sql, (
                "a stale baseline reached membership work")
            return Cursor([{"scope_key": gallery.gallery_projection_scope_key(state), "view_state": state,
                            "revision": "a" * 64, "source_generation": 6}])

    monkeypatch.setattr(gallery, "gallery_projection_context", lambda _: {
        "library_id": 1, "generation": 8, "incremental_membership": True,
    })
    with pytest.raises(RuntimeError, match="baseline is unavailable"):
        gallery.patch_gallery_membership_in_transaction(
            Connection(), {}, affected_album_ids=[17], affected_album_keys=["old"],
            alias_to_canonical={}, expected_generation=7,
        )


class _MembershipTables:
    """One revision's membership tables, answering the page's keyset reads in Python; every statement is kept."""

    def __init__(self, snapshot):
        self.revision = snapshot["revision"]
        self.entries = sorted(gallery.membership_rows(snapshot), key=self._order)
        self.artists = []
        for entry in self.entries:
            if not self.artists or self.artists[-1]["artist_id"] != entry["artist_id"]:
                self.artists.append({"artist_id": entry["artist_id"], "artist_name": entry["payload"]["artist_name"],
                                     "occurrence_count": 0})
            self.artists[-1]["occurrence_count"] += 1
        self.statements = []
        self.artist_limits = []

    @staticmethod
    def _order(entry):
        return (entry["artist_sort"], entry["artist_id"], entry["album_year"], entry["album_sort"], entry["album_key"])

    def execute(self, sql, params=None):
        self.statements.append(sql)
        params = params or {}
        if "local_artist_search_projection" in sql:
            return _Rows([])
        if "first_ordinal" in sql:
            index = next((i for i, artist in enumerate(self.artists)
                          if artist["artist_name"] == params["artist_name"]), None)
            if index is None:
                return _Rows([])
            artist = self.artists[index]
            return _Rows([{"artist_id": artist["artist_id"], "group_count": artist["occurrence_count"],
                           "first_ordinal": sum(a["occurrence_count"] for a in self.artists[:index])}])
        if "as preceding" in sql:
            target = next(entry for entry in self.entries
                          if (entry["artist_id"], entry["album_key"]) == (params["artist_id"], params["album_key"]))
            return _Rows([{"found": True, "preceding": sum(
                1 for entry in self.entries
                if entry["artist_id"] == target["artist_id"] and self._order(entry) < self._order(target))}])
        if "select artist_id, occurrence_count from library.gallery_membership_artists" in sql:
            self.artist_limits.append(params["limit"])
            ids =[artist["artist_id"] for artist in self.artists]
            if params["artist_id"] is None:
                rows = self.artists
            elif " desc" in sql:
                rows = list(reversed(self.artists[:ids.index(params["artist_id"])]))
            else:
                rows = self.artists[ids.index(params["artist_id"]):]
            return _Rows([dict(row) for row in rows[:params["limit"]]])
        if "select artist_id, album_key, payload from library.gallery_membership_entries" in sql:
            start = 0 if params["artist_id"] is None else next(
                index for index, entry in enumerate(self.entries)
                if entry["artist_id"] == params["artist_id"] and params["album_key"] in (None, entry["album_key"]))
            return _Rows([{"artist_id": entry["artist_id"], "album_key": entry["album_key"], "payload": entry["payload"]}
                          for entry in self.entries[start:start + params["limit"]]])
        if "gallery_membership_headers" in sql:
            return _Rows([{"revision": self.revision}])
        raise AssertionError(sql)


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


def _gallery_snapshot(state):
    rows = [{"artist_name": artist, "album_id": index, "album_key": f"{artist}-{index}",
             "album_title": f"Album {index}", "album_release_year": 2000}
            for artist, count in [("Alpha", 4), ("Beta", 3), ("Gamma", 2), ("Delta", 1), ("Epsilon", 3)]
            for index in range(count)]
    return browse._prepare_root_gallery_snapshot(rows, [], {}, state)


def _cursor_position(cursor):
    """A cursor's revision, offset and a previous page's end: the incremental membership's also carries its
    entry's key."""
    if cursor is None:
        return None
    token = browse._root_gallery_cursor_token(cursor)
    return (*token[1:3], *token[4:])


def _comparable(page):
    rows, sidebar, album_count, metadata = page
    return rows, sidebar, album_count, {
        key: _cursor_position(value) if key in {"next_cursor", "previous_cursor"} else value
        for key, value in metadata.items()
    }


@pytest.mark.parametrize("params", [
    {"gallery_page_size": "3"},
    {"gallery_page_size": "3", "gallery_anchor_artist": "Beta"},
    {"gallery_page_size": "3", "gallery_anchor_artist": "Epsilon"},
    {"gallery_page_size": "2", "gallery_page_direction": "previous", "gallery_anchor_artist": "Gamma"},
])
def test_incremental_pages_match_existing_anchor_and_cursor_contract(params):
    """Every page the incremental membership serves, following its own cursors both ways, is the computed
    snapshot's page: same rows, sidebar and counts, and cursors at the same revision and offset."""
    state = {"gallery_scope": "all", "visible_library_categories": []}
    snapshot = _gallery_snapshot(state)
    header = {**snapshot, "source_generation": 7}
    tables = _MembershipTables(snapshot)

    def pages(request, direction):
        # As the client asks: a previous page names its direction, a next page does not.
        follow = {key: value for key, value in params.items() if key != "gallery_page_direction"}
        if direction == "previous_cursor":
            follow["gallery_page_direction"] = "previous"
        while request is not None:
            actual = gallery._load_membership_page(tables, {"library_id": 1}, state, request, header)
            expected_request = dict(request)
            if request.get("gallery_cursor"):
                revision, offset, *end = _cursor_position(request["gallery_cursor"])
                expected_request["gallery_cursor"] = browse._root_gallery_cursor(
                    revision, offset, end=end[0] if end else None)
            expected = browse._select_root_gallery_snapshot_page(snapshot, expected_request)
            assert _comparable(actual) == _comparable(expected)
            yield actual
            cursor = actual[3].get(direction)
            request = {**follow, "gallery_cursor": cursor} if cursor else None

    forward = list(pages(dict(params), "next_cursor"))
    backward = list(pages(dict(params), "previous_cursor"))
    assert len(backward) > 1 or backward[0][3].get("previous_cursor") is None
    seen = [row["album_key"] for page in forward for row in page[0]]
    assert seen == [row["album_key"] for row in snapshot["ordered"]][-len(seen):], "next pages walk to the end once"


@pytest.mark.parametrize("size", range(2, 13))
@pytest.mark.parametrize("anchor", [artist for artist, _ in LONG_ARTIST_THEN_SHORT_ONES])
def test_incremental_previous_pages_from_an_anchored_page_meet_it_without_a_gap(anchor, size):
    state = {"gallery_scope": "all", "visible_library_categories": []}
    snapshot = browse._prepare_root_gallery_snapshot(long_artist_then_short_rows(), [], {}, state)
    tables = _MembershipTables(snapshot)
    shown = walk_from_anchor(lambda params: gallery._load_membership_page(
        tables, {"library_id": 1}, state, params, {**snapshot, "source_generation": 7}), size, anchor)
    assert shown == [item["album_key"] for item in snapshot["ordered"]]


def test_an_incremental_previous_cursor_whose_end_is_not_its_page_boundary_is_refused():
    state = {"gallery_scope": "all", "visible_library_categories": []}
    snapshot = browse._prepare_root_gallery_snapshot(long_artist_then_short_rows(), [], {}, state)
    tables, header = _MembershipTables(snapshot), {**snapshot, "source_generation": 7}
    params = {"gallery_page_size": "5"}
    anchored = gallery._load_membership_page(
        tables, {"library_id": 1}, state, {**params, "gallery_anchor_artist": "F Target"}, header)
    _, revision, offset, key, end = browse._root_gallery_cursor_token(anchored[3]["previous_cursor"])
    tables.artist_limits.clear()
    for forged in (end + 1, len(snapshot["ordered"]), end - 1):
        with pytest.raises(ValueError, match="Invalid gallery cursor"):
            gallery._load_membership_page(tables, {"library_id": 1}, state, {
                **params, "gallery_page_direction": "previous",
                "gallery_cursor": browse._root_gallery_cursor(revision, offset, tuple(key), end=forged)}, header)
    assert tables.artist_limits and max(tables.artist_limits) <= 5, "a forged end never reads past one page"


def test_a_group_bounded_page_from_a_mid_artist_cursor_starts_at_that_artist():
    """A plain page's cursor can name an entry inside an artist; a group-bounded request with it starts at that
    artist's first entry, as the computed snapshot does, counting back within that one artist only."""
    state = {"gallery_scope": "all", "visible_library_categories": []}
    snapshot = _gallery_snapshot(state)
    header = {**snapshot, "source_generation": 7}
    tables = _MembershipTables(snapshot)
    cursor = gallery._load_membership_page(
        tables, {"library_id": 1}, state, {"gallery_page_size": "2"}, header)[3]["next_cursor"]
    assert browse._root_gallery_cursor_token(cursor)[3] == ["name:alpha", "Alpha-2"], "a mid-artist entry"
    request = {"gallery_page_size": "2", "gallery_page_direction": "previous", "gallery_cursor": cursor}
    actual = gallery._load_membership_page(tables, {"library_id": 1}, state, request, header)
    expected = browse._select_root_gallery_snapshot_page(
        snapshot, {**request, "gallery_cursor": browse._root_gallery_cursor(snapshot["revision"], 2)})
    assert _comparable(actual) == _comparable(expected)
    assert actual[0][0]["album_key"] == "Alpha-0"


def test_deep_incremental_pages_read_by_key_never_by_offset():
    """Review M7: a page deep in the gallery starts at its cursor's key (a keyset read of the order index), so
    no statement skips rows with an OFFSET, and each page runs the same statements however deep it is."""
    state = {"gallery_scope": "all", "visible_library_categories": []}
    snapshot = _gallery_snapshot(state)
    header = {**snapshot, "source_generation": 7}
    tables = _MembershipTables(snapshot)
    request, statements = {"gallery_page_size": "2"}, []
    while request is not None:
        before = len(tables.statements)
        metadata = gallery._load_membership_page(tables, {"library_id": 1}, state, request, header)[3]
        statements.append(len(tables.statements) - before)
        cursor = metadata["next_cursor"]
        request = {"gallery_page_size": "2", "gallery_cursor": cursor} if cursor else None
    assert len(statements) == 7
    assert all(" offset " not in " ".join(sql.split()).lower() + " " for sql in tables.statements)
    assert set(statements) == {2}, "one keyed entry read and the revision check per page"


def test_a_page_without_its_sidebar_never_aggregates_the_artists():
    """Review M7: the sidebar aggregates every artist of the scope; a page sent without it (omit_sidebar, as
    every cursor page is) never reads it."""
    statements = []

    class Connection:
        def execute(self, sql, params=None):
            statements.append(sql)
            return _Rows([{"source_generation": 1, "revision": "a" * 64, "album_count": 0,
                           "occurrence_count": 0, "sidebar": None}])

    header = gallery._membership_header(Connection(), {"library_id": 1, "generation": 1}, {}, include_sidebar=False)
    assert header["sidebar"] is None
    assert all("gallery_membership_artists" not in sql for sql in statements)
    gallery._membership_header(Connection(), {"library_id": 1, "generation": 1}, {})
    assert "gallery_membership_artists" in statements[-1], "a page that shows the sidebar still reads it"


def test_incremental_page_rejects_a_concurrent_membership_change():
    class Cursor:
        def fetchall(self):
            return []

        def fetchone(self):
            return {"revision": "b" * 64}

    class Connection:
        def execute(self, *_args):
            return Cursor()

    with pytest.raises(browse.GalleryProjectionPending, match="being updated"):
        gallery._load_membership_page(Connection(), {"library_id": 1}, {}, {}, {
            "revision": "a" * 64, "occurrence_count": 0, "album_count": 0, "sidebar": [],
        })


@pytest.mark.parametrize("message", [
    "Gallery artist boundary is unavailable.", "Gallery membership page is incomplete.",
])
@pytest.mark.parametrize("changed", [True, False])
def test_membership_read_failure_is_retryable_only_when_revision_changed(monkeypatch, message, changed):
    def read(*_args, **_kwargs):
        raise ValueError(message)

    class Connection:
        def execute(self, *_args):
            return type("Cursor", (), {"fetchone": lambda _: {
                "revision": ("b" if changed else "a") * 64,
            }})()

    monkeypatch.setattr(gallery, "_read_membership_page", read)
    error = browse.GalleryProjectionPending if changed else ValueError
    with pytest.raises(error, match="being updated" if changed else message):
        gallery._load_membership_page(Connection(), {"library_id": 1}, {}, {}, {
            "revision": "a" * 64,
        })


def test_shared_browse_initialization_is_explicit_and_requires_migration(monkeypatch):
    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    calls = []
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated", "SHARED_LIBRARY_BROWSE_ONLY": True}
    monkeypatch.setattr(gallery, "_membership_installed", lambda _: False)
    monkeypatch.setattr(gallery, "gallery_projection_context", lambda _: {"library_id": 1, "generation": 1})
    monkeypatch.setattr(gallery, "_ready_header", lambda *_: {"revision": "a" * 64})
    monkeypatch.setattr(gallery, "_ensure_gallery_projection_ready", lambda *args, **kwargs: calls.append(kwargs) or {"built": 2})
    with pytest.raises(RuntimeError, match="migration is not installed"):
        gallery.initialize_gallery_membership(config, connect=lambda _: Connection())
    assert calls == []
    monkeypatch.setattr(gallery, "_membership_installed", lambda _: True)
    assert gallery.initialize_gallery_membership(config, connect=lambda _: Connection()) == {"built": 2}
    assert calls[0]["allow_shared_seed"] is True
    assert config["SHARED_LIBRARY_BROWSE_ONLY"] is True
    monkeypatch.setattr(gallery, "_ready_header", lambda *_: None)
    with pytest.raises(RuntimeError, match="startup is not ready"):
        gallery.initialize_gallery_membership(config, connect=lambda _: Connection())


def test_writer_startup_refreshes_stray_duplicate_ownership_for_every_album(monkeypatch):
    from music_app.services import scoped_relation_projection as relations

    class Connection:
        def execute(self, sql, params):
            assert "from library.local_albums" in sql
            assert params == (7,)
            return type("Cursor", (), {"fetchall": lambda _: [{"id": 2}, {"id": 4}]})()

    refreshed = []
    monkeypatch.setattr(gallery, "gallery_projection_context", lambda _: {"library_id": 7})
    monkeypatch.setattr(
        relations,
        "_refresh_stray_duplicate_ownership",
        lambda _connection, library_id, album_ids: refreshed.append((library_id, list(album_ids))),
    )

    gallery._refresh_all_stray_duplicate_ownership(Connection())

    assert refreshed == [(7, [2, 4])]


def test_duplicate_ownership_compares_complete_equal_album_tracklists():
    from music_app.services import scoped_relation_projection as relations

    captured = []

    class Connection:
        def execute(self, sql, params):
            captured.append((" ".join(sql.split()).lower(), params))
            return type("Cursor", (), {"fetchall": lambda _: []})()

    relations._refresh_stray_duplicate_ownership(Connection(), 7, [11, 12])

    sql, params = captured[0]
    assert params["album_ids"] == [11, 12]
    assert "source.artist_identity=small.artist_identity" in sql
    assert "source.release_year is not distinct from small.release_year" in sql
    assert "source_sizes.track_count = small_sizes.track_count" in sql
    assert "source.id < small.id" in sql
    assert "row_number() over (" in sql
    assert "source_track.track_position=stray_track.track_position" in sql
    assert "starts_with(source_track.title_identity, stray_track.title_identity || ' (')" in sql
    assert "abs(source_track.duration_seconds-stray_track.duration_seconds) <= 3" in sql


@pytest.mark.parametrize("shared", [True, False])
def test_shared_gallery_refresh_replays_dirty_keys_without_a_full_build(monkeypatch, shared):
    from music_app.services import scoped_relation_projection as relations

    calls = []
    monkeypatch.setattr(relations, "ensure_pending_relation_projection_ready",
                        lambda *_args, **_kwargs: calls.append("dirty-replay") or {"initialized": True, "updated": True})
    monkeypatch.setattr(gallery, "ensure_gallery_projection_ready",
                        lambda *_args, **_kwargs: pytest.fail("shared refresh must not build the full gallery"))

    def queue(_config, _key, action, **options):
        assert options["allow_shared"] is True
        return action()

    monkeypatch.setattr(gallery, "_queue", queue)
    assert gallery._schedule_gallery_projection_refresh({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated", "SHARED_LIBRARY_BROWSE_ONLY": shared,
    }, incremental_membership=True) == {"initialized": True, "updated": True}
    assert calls == ["dirty-replay"]


@pytest.mark.parametrize("present", [False, True])
def test_shared_custom_scope_is_seeded_at_startup_not_rebuilt_when_stale(monkeypatch, present):
    """A shared reader's custom Sources scope is seeded once, by startup with every scope (6e6b25199): startup
    is not ready without its header, and a later shared refresh replays journaled keys without rebuilding it."""
    from music_app.services import scoped_relation_projection as relations

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    custom = gallery.gallery_projection_scope_key({"gallery_scope": "all", "visible_library_categories": ["hoard"]})
    assert custom in {gallery.gallery_projection_scope_key(browse._root_sidebar_view_state(params))
                      for params in gallery.common_gallery_scope_params()}
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated", "SHARED_LIBRARY_BROWSE_ONLY": True}

    def connect(_url):
        return Connection()

    calls = []
    monkeypatch.setattr(gallery, "_membership_installed", lambda _: True)
    monkeypatch.setattr(gallery, "gallery_projection_context", lambda _: {"library_id": 1, "generation": 3})
    monkeypatch.setattr(gallery, "_ready_header", lambda _connection, _context, state: (
        None if not present and gallery.gallery_projection_scope_key(state) == custom else {"revision": "a" * 64}))
    monkeypatch.setattr(gallery, "_ensure_gallery_projection_ready",
                        lambda *_args, **options: calls.append(options) or {"built": 1})
    if present:
        assert gallery.initialize_gallery_membership(config, connect=connect) == {"built": 1}
    else:
        with pytest.raises(RuntimeError, match="startup is not ready"):
            gallery.initialize_gallery_membership(config, connect=connect)
    assert calls == [{"connect": connect, "allow_shared_seed": True}]

    monkeypatch.setattr(relations, "ensure_pending_relation_projection_ready",
                        lambda *_args, **_kwargs: {"initialized": True, "updated": False})
    monkeypatch.setattr(gallery, "_queue", lambda _config, _key, action, **_options: action())
    monkeypatch.setattr(gallery, "ensure_gallery_projection_ready",
                        lambda *_args, **_kwargs: pytest.fail("a stale shared scope is never rebuilt"))
    assert gallery._schedule_gallery_projection_refresh(
        config, connect=connect, incremental_membership=True,
    ) == {"initialized": True, "updated": False}
    assert len(calls) == 1


def test_stray_ownership_returns_only_its_input_albums_and_those_it_changed():
    """PR #159 review H5: same-title albums whose ownership did not change are not republished by every save."""
    from music_app.services import scoped_relation_projection as relations

    captured = []

    class Connection:
        def execute(self, sql, params):
            captured.append(" ".join(sql.split()).lower())
            return type("Cursor", (), {"fetchall": lambda _: [{"id": 11}, {"id": 30}]})()

    assert relations._refresh_stray_duplicate_ownership(Connection(), 7, [11, 12]) == {11, 30}
    final_select = captured[0].rsplit(")", 1)[-1]
    assert "scoped_albums" not in final_select, final_select
    assert "select unnest(%(album_ids)s::bigint[]) as id union select id from changed" in captured[0]
    # The owner a stray joins or leaves lists it among its duplicates, so it is republished too (SMALL-SOUNDTRACK-GUEST).
    assert "union select owner_id from changed where owner_id is not null" in final_select
    assert "union select previous_owner_id from changed where previous_owner_id is not null" in final_select


def _joining_future(monkeypatch):
    """Preparations whose result() signals that a second caller is waiting on them."""
    import threading
    from concurrent.futures import Future

    joined = threading.Event()

    class JoinedFuture(Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout)

    monkeypatch.setattr(gallery, "Future", JoinedFuture)
    return joined


def test_startup_rechecks_after_joining_a_refresh_that_published_nothing(monkeypatch):
    # FTC-OPS-016: a scan that began before startup built the scopes queues the post-snapshot refresh while the
    # relations are not servable, so it publishes nothing. Startup joins that preparation, then, as the scopes'
    # owner, checks again and builds what is still missing in its own background preparation.
    import threading

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated-race"}
    refresh_started, release_refresh = threading.Event(), threading.Event()
    published = {"scopes": 0}
    calls = []

    def prepare(*_args, source_snapshot, **_kwargs):
        calls.append(threading.current_thread().name)
        if threading.current_thread().name == "refresh":
            source_snapshot["token"] = (1, {"status": "stale"})
            refresh_started.set()
            release_refresh.wait(5)
            return {"built": 0}  # the relations were stale: nothing published
        published["scopes"] = 8
        return {"built": 8}

    monkeypatch.setattr(gallery, "_ensure_gallery_projection_ready", prepare)
    # The relations were rebuilt after the refresh started: the library is no longer at its snapshot.
    monkeypatch.setattr(gallery, "_current_gallery_source_token", lambda *_args: (1, {"status": "ready"}))
    joined = _joining_future(monkeypatch)
    refresh = threading.Thread(target=gallery.ensure_gallery_projection_ready, args=(config,), name="refresh")
    refresh.start()
    assert refresh_started.wait(5)
    results = []
    startup = threading.Thread(name="startup", target=lambda: results.append(
        gallery.ensure_gallery_projection_ready(config)))
    startup.start()
    assert joined.wait(5)  # startup is waiting on the refresh's preparation
    release_refresh.set()
    refresh.join(5)
    startup.join(5)

    assert results == [{"built": 8}]
    assert calls == ["refresh", "startup"]
    assert published["scopes"] == 8


def test_a_refresh_queued_after_a_scan_rebuilds_what_the_running_preparation_left_behind(monkeypatch):
    # FTC-OPS-016 (hosted, 2026-12-01): startup's preparation read the library before the scan's final
    # publication and published its scopes a generation behind; the scan's refresh joined it. The library is no
    # longer at the snapshot startup started from, so the joiner checks again once it ends and builds what is
    # still missing; a later check with every scope current builds nothing.
    import threading

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated-join"}
    started, release = threading.Event(), threading.Event()
    current = {"scopes": 0}
    calls = []

    def prepare(*_args, source_snapshot, **_kwargs):
        calls.append(threading.current_thread().name)
        source_snapshot["token"] = (1, None)
        if threading.current_thread().name == "startup":
            started.set()
            release.wait(5)
            return {"built": 6}  # a generation behind: the scan published meanwhile
        built, current["scopes"] = 8 - current["scopes"], 8
        return {"built": built}

    monkeypatch.setattr(gallery, "_ensure_gallery_projection_ready", prepare)
    monkeypatch.setattr(gallery, "_current_gallery_source_token", lambda *_args: (2, None))  # the scan published
    joined = _joining_future(monkeypatch)
    owner =threading.Thread(target=gallery.ensure_gallery_projection_ready, args=(config,), name="startup")
    owner.start()
    assert started.wait(5)
    results = []
    joiner = threading.Thread(name="refresh", target=lambda: results.append(gallery.ensure_gallery_projection_ready(config)))
    joiner.start()
    assert joined.wait(5)
    release.set()
    owner.join(5)
    joiner.join(5)

    assert calls == ["startup", "refresh"] and results == [{"built": 8}]
    assert gallery.ensure_gallery_projection_ready(config) == {"built": 0}