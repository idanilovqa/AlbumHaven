from __future__ import annotations


from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
from pathlib import Path, PureWindowsPath
from threading import Event, Lock
from types import SimpleNamespace

import pytest

from music_app.services.utils import artist_collation_key

from tests.py.test_isolated_postgres_live import watcher_repair_inventory


@pytest.fixture(autouse=True)
def _search_answers_without_the_loose_tracks_store(monkeypatch):
    """This module's fake connections do not model the Loose Tracks store, so a search answer here carries no
    loose-match flag; test_loose_track_search_match_postgres.py proves that flag on a real store."""
    from music_app.services import library_browse_postgres as browse

    monkeypatch.setattr(
        browse.PostgresLibraryBrowseRepository, "_library_loose_tracks_search_match", lambda *_args: None,
    )


def test_duplicate_reconstruction_reuses_cover_paths_without_changing_payloads(monkeypatch, tmp_path):
    from copy import deepcopy
    from music_app.services import library_browse_postgres as browse

    rows = []
    entries = {}
    covers = [str(tmp_path / "selected.jpg"), str(tmp_path / "alternate.jpg")]
    for copy_index, folder in enumerate(("Copy A", "Copy B")):
        for number in (1, 2, 3):
            path = str(tmp_path / folder / "CD1" / f"{number}.mp3")
            entry = {
                "path": path, "album": "Álbum", "album_artist": "Artist", "artist": "Guest",
                "title": f"Track {number}", "year": 2001, "disc_number": 1,
                "track_number": number, "cover_path": covers[number == 3],
                "edition": folder, "library_root_id": f"root-{copy_index}",
                "library_root_category": "main_library" if copy_index == 0 else "hoard",
            }
            entries[path] = dict(entry)
            rows.append({
                "album_key": folder, "file_private_path": path, "file_entry": entry,
                "track_key": f"track-{copy_index}-{number}", "duration_seconds": 123,
            })
    original_rows, original_entries = deepcopy(rows), deepcopy(entries)
    expected = browse._duplicate_sources_from_rows(rows, file_entries_by_path=entries)
    constructed_paths = []

    def counted_path(value):
        constructed_paths.append(str(value))
        return Path(value)

    monkeypatch.setattr(browse, "Path", counted_path)
    actual = browse._duplicate_sources_from_rows(rows, file_entries_by_path=entries)
    assert actual == expected
    assert all(result["has_duplicate_files"] for result in actual.values())
    assert len(actual["Copy A"]["duplicate_sources"]) == 2
    assert actual["Copy A"]["root_provenance"]["root_ids"] == ["root-0", "root-1"]
    assert rows == original_rows
    assert entries == original_entries
    assert sorted(constructed_paths) == sorted(covers)


@pytest.mark.parametrize("cover_type", ["path", "unhashable_pathlike"])
def test_duplicate_reconstruction_preserves_nonstring_cover_path_compatibility(cover_type, tmp_path):
    from music_app.services import library_browse_postgres as browse

    class UnhashablePathLike:
        __hash__ = None

        def __init__(self, path):
            self.path = str(path)

        def __fspath__(self):
            return self.path

    cover_paths = [tmp_path / "Selected.JPG", tmp_path / "selected.jpg"]
    supplied_covers = [
        path if cover_type == "path" else UnhashablePathLike(path)
        for path in cover_paths
    ]
    rows = []
    entries = {}
    expected_covers = {}
    for index, cover in enumerate(supplied_covers):
        track_path = str(tmp_path / f"Copy {index}" / "track.mp3")
        entry = {
            "path": track_path, "album": "Album", "album_artist": "Artist",
            "title": "Track", "year": 2001, "cover_path": cover,
        }
        entries[track_path] = entry
        expected_covers[track_path] = str(cover_paths[index])
        rows.append({
            "album_key": f"copy-{index}", "file_private_path": track_path,
            "file_entry": entry, "track_key": f"track-{index}",
        })

    actual = browse._duplicate_sources_from_rows(rows, file_entries_by_path=entries)

    assert set(actual) == {"copy-0", "copy-1"}
    for result in actual.values():
        assert result["has_duplicate_files"] is True
        assert {
            track["path"]: track["cover_path"]
            for source in result["duplicate_sources"] for track in source["tracks"]
        } == expected_covers
    assert [entry["cover_path"] for entry in entries.values()] == supplied_covers


class _EmptyAlbumRatingsService:
    def load_album_ratings(self, _album_keys, *, connection=None):
        del connection
        return {}

    def load_album_disc_ratings(self, _album_keys, *, connection=None):
        del connection
        return {}


class _NoopSearchSnapshotConnection:
    def __init__(self, inventory_state=None):
        self._inventory_state = inventory_state or {
            "ignored_version_keys": [],
            "manual_version_links": {},
            "non_album_candidates": [],
            "queries": [],
        }

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql, params=None):
        sql_text = " ".join(str(sql).split()).lower()
        if sql_text.startswith("set transaction isolation level repeatable read"):
            return _InventoryCursor()
        if "ignored_version_state as" in sql_text and "manual_version_state as" in sql_text:
            self._inventory_state["queries"].append(("support", sql_text, dict(params or {})))
            return _InventoryCursor(row={
                "ignored_version_keys": list(self._inventory_state["ignored_version_keys"]),
                "manual_version_links": dict(self._inventory_state["manual_version_links"]),
            })
        if "exception_candidates as" in sql_text and "ranked_exception_overrides as" in sql_text:
            self._inventory_state["queries"].append(("candidates", sql_text, dict(params or {})))
            return _InventoryCursor(rows=self._inventory_state["non_album_candidates"])
        return _InventoryCursor()


@pytest.fixture(autouse=True)
def default_empty_inventory_fingerprint(monkeypatch):
    import music_app.services.library_browse_postgres as browse

    original = browse._duplicate_inventory_fingerprint
    monkeypatch.setattr(browse, "_duplicate_inventory_fingerprint", lambda _connection: {})
    return original


@pytest.fixture(autouse=True)
def default_empty_relation_alias_projection(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    original_loader = PostgresLibraryBrowseRepository._load_relation_alias_maps
    monkeypatch.setattr(
        PostgresLibraryBrowseRepository,
        "_load_relation_alias_maps",
        lambda _self, **_kwargs: {"alias_to_canonical": {}, "canonical_to_aliases": {}},
    )
    bridge_keyed_alias_maps_to_whole_maps(monkeypatch)
    return original_loader


def bridge_keyed_alias_maps_to_whole_maps(monkeypatch):
    """Unit fakes hand a request whole alias maps through ``_load_relation_alias_maps``; a live database reads
    them by key (``load_keyed_alias_maps``). Whole maps answer every name the keyed reads would."""
    from music_app.services import library_browse_postgres as browse

    monkeypatch.setattr(
        browse.PostgresLibraryBrowseRepository, "_load_keyed_alias_maps",
        lambda self, query="", *, connection=None: self._load_relation_alias_maps(connection=connection),
    )


@pytest.fixture(autouse=True)
def default_empty_missing_album_projection(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    original_loader = PostgresLibraryBrowseRepository._load_missing_album_rows
    monkeypatch.setattr(
        PostgresLibraryBrowseRepository,
        "_load_missing_album_rows",
        lambda _self, *_args, **_kwargs: [],
    )
    return original_loader


def test_missing_album_detail_scopes_candidate_query_before_loading_rows(default_empty_missing_album_projection):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    calls = []
    connection = type("Connection", (), {"execute": lambda self, sql, params=None: calls.append((sql, params)) or _InventoryCursor()})()
    repository = PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture"})
    assert default_empty_missing_album_projection(repository, "owner::selected", connection=connection) == []
    assert calls[0][1] == {"album_key": "owner::selected"}
    query = " ".join(calls[0][0].lower().split())
    candidate = query.split("missing_albums as (", 1)[1].split("missing_album_featured_artists", 1)[0]
    assert "local_albums.album_key = %(album_key)s" in candidate


def test_missing_album_page_selects_compact_candidates_in_python_display_order(
    default_empty_missing_album_projection,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    calls = []

    class Connection:
        def execute(self, sql, params=None):
            calls.append((sql, dict(params or {})))
            if "having bool_and(files.scan_cache_stale)" in str(sql):
                return _InventoryCursor(rows=[
                    {"key": "z", "name": "Žebra", "album_artist": "Artist", "year": "2000"},
                    {"key": "a-umlaut", "name": "Äther", "album_artist": "Artist", "year": "2000"},
                    {"key": "a", "name": "Alpha", "album_artist": "Artist", "year": "2000"},
                ])
            return _InventoryCursor()

    repository = PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture"})

    assert default_empty_missing_album_projection(
        repository,
        limit=2,
        connection=Connection(),
    ) == []
    # The first page has a blank keyset cursor (eea310882 added keyset pages).
    assert calls[0][1] == {
        "limit": 2, "after_name": "", "after_artist": "", "after_year": "", "after_key": "",
    }
    assert calls[1][1]["album_keys"] == ["a", "a-umlaut"]


def test_missing_artist_query_scopes_candidates_without_filtering_member_files(
    default_empty_missing_album_projection,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    calls = []
    connection = type("Connection", (), {"execute": lambda self, sql, params=None: calls.append((sql, params)) or _InventoryCursor()})()
    repository = PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture"})
    assert default_empty_missing_album_projection(
        repository, artist_names=["Broadcast", "  Former   Name  "], connection=connection,
    ) == []
    assert calls[0][1]["artist_keys"] == ["broadcast", "former name"]
    query = " ".join(calls[0][0].lower().split())
    candidate = query.split("missing_albums as (", 1)[1].split("missing_album_featured_artists", 1)[0]
    assert "artist_key = any(%(artist_keys)s::text[])" in candidate
    assert "having bool_and(library.local_track_files.scan_cache_stale)" in candidate
    predicate = candidate.split("where", 1)[1].split("group by", 1)[0]
    assert "scan_cache_stale" not in predicate
    assert "root_kind" not in predicate


class _InventoryCursor:
    def __init__(self, *, row=None, rows=None):
        self._row = row
        self._rows = list(rows or [])

    def fetchone(self):
        return self._row

    def fetchall(self):
        return list(self._rows)


def _is_missing_album_query(sql):
    from music_app.services.library_browse_postgres import _missing_albums_sql

    return str(sql) == _missing_albums_sql()


class _EmptyMissingAlbumConnection:
    """No missing inventory in these otherwise fully stubbed browse fixtures."""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql, params=None):
        from music_app.services.album_release_candidates import _release_candidates_sql
        if sql == _release_candidates_sql():
            return _InventoryCursor()
        if any(marker in str(sql) for marker in (
            "transaction_timestamp() as observed_at", "select distinct albums.id as album_id",
            "requested_identities as materialized",
            "candidate_containers as materialized",
            "library.local_album_artist_identities",
            "library.local_album_musicbrainz_releases",
            "library.local_album_musicbrainz_series",
            "library.local_album_musicbrainz_correction_rows",
        )):
            return _InventoryCursor()
        from music_app.services.library_browse_postgres import _OUTSIDE_COPIES_SQL
        if sql == _OUTSIDE_COPIES_SQL:  # no copies outside the album folder in these fixtures
            return _InventoryCursor()
        assert _is_missing_album_query(sql)
        assert not params
        return _InventoryCursor()

class _InventoryAwareConnection:
    def __init__(self, delegate, state):
        self._delegate = delegate
        self._active_delegate = delegate
        self._state = state

    def __enter__(self):
        if hasattr(self._delegate, "__enter__"):
            self._active_delegate = self._delegate.__enter__()
        return self

    def __exit__(self, exc_type, exc, traceback):
        if hasattr(self._delegate, "__exit__"):
            return self._delegate.__exit__(exc_type, exc, traceback)
        return False

    def execute(self, sql, params=None):
        sql_text = " ".join(str(sql).split()).lower()
        normalized_params = dict(params or {})
        if "ignored_version_state as" in sql_text and "manual_version_state as" in sql_text:
            self._state["queries"].append(("support", sql_text, normalized_params))
            return _InventoryCursor(row={
                "ignored_version_keys": list(self._state["ignored_version_keys"]),
                "manual_version_links": dict(self._state["manual_version_links"]),
            })
        if "exception_candidates as" in sql_text and "ranked_exception_overrides as" in sql_text:
            self._state["queries"].append(("candidates", sql_text, normalized_params))
            return _InventoryCursor(rows=self._state["non_album_candidates"])
        if self._active_delegate is None:
            raise AssertionError(f"Unexpected non-inventory SQL: {sql_text[:160]}")
        return self._active_delegate.execute(sql, params)


@pytest.fixture(autouse=True)
def committed_inventory_queries_for_legacy_browse_fakes(monkeypatch):
    """Keep legacy browse fakes honest while production inventory SQL remains mandatory."""
    from music_app.services.library_inventory_postgres import PostgresLibraryInventoryRepository

    state = {
        "ignored_version_keys": [],
        "manual_version_links": {},
        "non_album_candidates": [],
        "queries": [],
    }
    original_init = PostgresLibraryInventoryRepository.__init__
    original_load_support_state = PostgresLibraryInventoryRepository.load_support_state
    original_load_non_album_candidates = PostgresLibraryInventoryRepository.load_non_album_candidates

    def inventory_init(self, config, *, connect=None):
        assert connect is not None

        def inventory_connect(database_url):
            return _InventoryAwareConnection(connect(database_url), state)

        original_init(self, config, connect=inventory_connect)

    def load_support_state(self, *, connection=None):
        if connection is None:
            return original_load_support_state(self)
        state["queries"].append(("support", "caller-owned snapshot", {}))
        return {
            "ignored_version_keys": list(state["ignored_version_keys"]),
            "manual_version_links": dict(state["manual_version_links"]),
        }

    def load_non_album_candidates(self, **kwargs):
        connection = kwargs.pop("connection", None)
        if connection is None:
            return original_load_non_album_candidates(self, **kwargs)
        state["queries"].append(("candidates", "caller-owned snapshot", dict(kwargs)))
        return list(state["non_album_candidates"])

    monkeypatch.setattr(PostgresLibraryInventoryRepository, "__init__", inventory_init)
    monkeypatch.setattr(PostgresLibraryInventoryRepository, "load_support_state", load_support_state)
    monkeypatch.setattr(
        PostgresLibraryInventoryRepository,
        "load_non_album_candidates",
        load_non_album_candidates,
    )
    return state


def _inventory_non_album_candidate(
    *,
    track_id: int,
    title: str,
    private_path: str,
    track_number: int,
    raw_artist: str = "Guest Vocalist",
    raw_album_artist: str = "Raw Album Credit",
    exception_type: str = "Non-album rarity",
):
    return {
        "track_id": track_id,
        "track_key": f"inventory-track-{track_id}",
        "track_title": f"Canonical {title}",
        "disc_number": 1,
        "track_number": track_number,
        "duration_seconds": 60 + track_id,
        "track_metadata": {"artist": "Canonical Track Artist", "year": 2004},
        "raw_track_album": "Canonical Album",
        "raw_track_album_artist": "Canonical Album Artist",
        "artist_id": 40,
        "artist_name": "Canonical Artist",
        "artist_sort_name": "Canonical Artist",
        "album_id": None,
        "album_title": None,
        "album_release_year": None,
        "album_cover_path": None,
        "album_metadata": {},
        "track_file_id": 1000 + track_id,
        "private_path": private_path,
        "relative_path": rf"Raw Album Credit\Loose\{Path(private_path).name}",
        "file_entry": {
            "year": "2004",
            "disc_number_raw": "01",
            "edition": "Raw Edition",
        },
        "raw_file_album": "!Non album",
        "raw_file_album_artist": raw_album_artist,
        "raw_file_artist": raw_artist,
        "raw_file_title": title,
        "root_id": 7,
        "library_root_category": "main_library",
        "exception_type": exception_type,
    }


def _browse_album_row(*, artist: str, album_id: int, album_key: str, title: str):
    return {
        "artist_id": album_id,
        "artist_name": artist,
        "artist_sort_name": artist,
        "album_id": album_id,
        "album_key": album_key,
        "album_title": title,
        "album_release_year": 2000 + album_id,
        "album_cover_path": None,
        "album_metadata": {"album_artist": artist, "artists": [artist]},
        "track_id": album_id * 100,
        "track_key": f"{album_key}-track",
        "track_title": f"{title} Track",
        "disc_number": 1,
        "track_number": 1,
        "duration_seconds": 90,
        "file_private_path": rf"D:\Music\{artist}\{title}\01.flac",
        "file_library_root_id": 1,
        "file_library_root_category": "main_library",
        "track_count": 1,
        "total_duration_seconds": 90,
    }


@pytest.mark.parametrize("apostrophe", ["'", "\u2019", "\u2018"])
def test_root_and_search_artist_groups_ignore_leading_punctuation_for_sorting(apostrophe):
    from music_app.services import library_browse_postgres as browse

    apostrophe_artist = f"I{apostrophe}m with Her"
    names = ["IZZ", "'Til Tuesday", apostrophe_artist, "!Air"]
    rows = [
        _browse_album_row(
            artist=artist,
            album_id=index,
            album_key=f"album-{index}",
            title=f"Album {index}",
        )
        for index, artist in enumerate(names, start=1)
    ]
    expected = ["!Air", apostrophe_artist, "IZZ", "'Til Tuesday"]

    groups = browse._root_album_browse_artist_groups(rows)
    search_names = ["'Bravo", "Alpha"]
    search_order = sorted(
        search_names,
        key=lambda artist: browse._search_artist_group_sort_key(artist, query=""),
    )

    assert [group["artist"] for group in groups] == expected
    assert search_order == ["Alpha", "'Bravo"]


def test_root_startup_sql_ignores_leading_punctuation_before_artist_limits():
    from music_app.services import library_browse_postgres as browse

    candidate_sql = browse._root_startup_preview_artist_names_sql(8)
    payload_sql = browse._root_startup_payload_sql(6)

    for sql in (candidate_sql, payload_sql):
        normalized = " ".join(sql.casefold().split())
        assert "regexp_replace(" in normalized
        assert "'^[[:punct:][:space:]]+'" in normalized
        assert normalized.count("u&'\\2018\\2019', u&'\\0027\\0027'") == 2


@pytest.mark.parametrize("guest_name", ["Guest", "Guest Alias"])
def test_exact_artist_search_recanonicalization_keeps_guest_role_and_source_identity(guest_name):
    from music_app.services import library_browse_postgres as browse

    row = _browse_album_row(
        artist="Owner", album_id=81, album_key="owner-album", title="Owner Album",
    )
    row["album_featured_artists"] = [
        {"artist_id": 1, "artist_name": "Owner", "featured_kind": "owner"},
        {"artist_id": 2, "artist_name": guest_name, "featured_kind": "featured_track_artist"},
    ]
    aliases = {"Guest Alias": "Guest"}
    expanded = browse._canonicalize_artist_rows([row], aliases)
    selected = [credit for credit in expanded if credit["artist_name"] == "Guest"]

    # Exact-artist search delegates its selected rows to the normal artist builder.
    canonical = browse._canonicalize_artist_rows(selected, aliases)

    assert [credit["artist_name"] for credit in canonical] == ["Guest"]
    assert canonical[0]["source_artist_id"] == 2
    assert canonical[0]["featured_kind"] == "featured_track_artist"
    albums = browse._root_album_browse_album_payloads(canonical, "Guest")
    assert len(albums) == 1
    assert albums[0]["artist_relationship"] == "featured"
    assert len(row["album_featured_artists"]) == 2


def test_postgres_browse_payloads_preserve_owned_and_featured_relationships_per_artist_occurrence():
    from music_app.services import library_browse_postgres as browse

    base = _browse_album_row(
        artist="Various Artists",
        album_id=81,
        album_key="various-sampler",
        title="Sampler",
    )
    base["album_metadata"] = {
        "album_artist": "Various Artists",
        "artists": ["Various Artists"],
    }
    rows = browse._canonicalize_artist_rows(
        [{
            **base,
            "album_featured_artists": [
                {
                    "artist_id": 1,
                    "artist_name": "Various Artists",
                    "artist_sort_name": "Various Artists",
                    "featured_kind": "owner",
                },
                {
                    "artist_id": 2,
                    "artist_name": "Solo One",
                    "artist_sort_name": "Solo One",
                    "featured_kind": "featured_track_artist",
                },
                {
                    "artist_id": 2,
                    "artist_name": "Solo One",
                    "artist_sort_name": "Solo One",
                    "featured_kind": "featured_track_artist",
                },
                {
                    "artist_id": 3,
                    "artist_name": "Solo Two",
                    "artist_sort_name": "Solo Two",
                    "featured_kind": "featured_track_artist",
                },
            ],
        }],
        {},
    )

    groups = browse._root_album_browse_artist_groups(rows)

    assert [(group["artist"], len(group["albums"])) for group in groups] == [
        ("Solo One", 1),
        ("Solo Two", 1),
        ("Various Artists", 1),
    ]
    relationships = {
        group["artist"]: group["albums"][0]["artist_relationship"]
        for group in groups
    }
    assert relationships == {
        "Solo One": "featured",
        "Solo Two": "featured",
        "Various Artists": "owned",
    }
    assert len({id(group["albums"][0]) for group in groups}) == 3


def test_postgres_split_release_suppresses_composite_owner_artist_group():
    from music_app.services import library_browse_postgres as browse

    base = _browse_album_row(
        artist="Aarni / Persistence In Mourning",
        album_id=85,
        album_key="aarni / persistence in mourning::aarni / persistence in mourning",
        title="Aarni / Persistence In Mourning",
    )
    base["album_metadata"] = {
        "album_artist": "Aarni / Persistence In Mourning",
        "artists": ["Aarni", "Persistence In Mourning"],
    }
    rows = browse._canonicalize_artist_rows(
        [{
            **base,
            "album_featured_artists": [
                {
                    "artist_id": 1,
                    "artist_name": "Aarni / Persistence In Mourning",
                    "artist_sort_name": "Aarni / Persistence In Mourning",
                    "featured_kind": "owner",
                },
                {
                    "artist_id": 2,
                    "artist_name": "Aarni",
                    "artist_sort_name": "Aarni",
                    "featured_kind": "featured_track_artist",
                },
                {
                    "artist_id": 3,
                    "artist_name": "Persistence In Mourning",
                    "artist_sort_name": "Persistence In Mourning",
                    "featured_kind": "featured_track_artist",
                },
            ],
        }],
        {},
    )

    groups = browse._root_album_browse_artist_groups(rows)

    assert [group["artist"] for group in groups] == ["Aarni", "Persistence In Mourning"]
    assert all(group["albums"][0]["artist_relationship"] == "owned" for group in groups)
    assert all(
        group["albums"][0]["album_artist"] == "Aarni / Persistence In Mourning"
        for group in groups
    )


def test_postgres_slash_owner_remains_when_track_artists_do_not_match_credit_members():
    from music_app.services import library_browse_postgres as browse

    base = _browse_album_row(
        artist="Project One / Project Two",
        album_id=86,
        album_key="project one / project two::shared",
        title="Shared",
    )
    base["album_metadata"] = {
        "album_artist": "Project One / Project Two",
        "artists": ["Project One / Project Two"],
    }
    rows = browse._canonicalize_artist_rows(
        [{
            **base,
            "album_featured_artists": [
                {
                    "artist_id": 1,
                    "artist_name": "Project One / Project Two",
                    "artist_sort_name": "Project One / Project Two",
                    "featured_kind": "owner",
                },
                {
                    "artist_id": 2,
                    "artist_name": "Guest One",
                    "artist_sort_name": "Guest One",
                    "featured_kind": "featured_track_artist",
                },
                {
                    "artist_id": 3,
                    "artist_name": "Guest Two",
                    "artist_sort_name": "Guest Two",
                    "featured_kind": "featured_track_artist",
                },
            ],
        }],
        {},
    )

    groups = browse._root_album_browse_artist_groups(rows)

    assert [group["artist"] for group in groups] == [
        "Guest One",
        "Guest Two",
        "Project One / Project Two",
    ]

def test_postgres_selected_full_and_preview_payloads_use_owned_precedence():
    from music_app.services import library_browse_postgres as browse

    featured = _browse_album_row(
        artist="Solo One",
        album_id=82,
        album_key="shared-release",
        title="Shared Release",
    )
    featured["album_metadata"] = {
        "album_artist": "Various Artists",
        "artists": ["Various Artists"],
    }
    featured["featured_kind"] = "featured_track_artist"
    owner = dict(featured, featured_kind="owner")

    assert browse._root_album_browse_album_payloads(
        [featured], "Solo One"
    )[0]["artist_relationship"] == "featured"
    assert browse._selected_artist_album_payloads(
        [featured], "Solo One"
    )[0]["artist_relationship"] == "featured"
    assert browse._root_album_browse_album_payloads(
        [featured, owner], "Solo One"
    )[0]["artist_relationship"] == "owned"
    assert browse._selected_artist_album_payloads(
        [featured, owner], "Solo One"
    )[0]["artist_relationship"] == "owned"


def test_selected_artist_full_album_payload_names_its_release_by_album_id():
    """INT-036: a full gallery album asks Album Details for its own track rows by its release id."""
    from music_app.services import library_browse_postgres as browse

    row = _browse_album_row(artist="Solo One", album_id=82, album_key="shared-release", title="Shared Release")
    assert browse._selected_artist_album_payloads([row], "Solo One")[0]["album_id"] == 82


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("guest_owner", ["Various Artists", "Other Composer / Guest Composer"])
def test_spirit_explicit_joint_owner_is_not_featured_and_distinct_score_remains(preview, guest_owner):
    from music_app.services import library_browse_postgres as browse

    joint = _browse_album_row(
        artist="Hans Zimmer", album_id=556,
        album_key="bryan adams / hans zimmer::spirit: stallion of the cimarron",
        title="Spirit: Stallion Of The Cimarron",
    )
    joint["album_metadata"] = {
        "album_artist": "Bryan Adams / Hans Zimmer",
        "artists": ["Bryan Adams", "Hans Zimmer"],
    }
    joint["featured_kind"] = "featured_member"
    joint_track = dict(joint, featured_kind="featured_track_artist")
    score = _browse_album_row(
        artist="Hans Zimmer", album_id=1544,
        album_key="hans zimmer::spirit: stallion of the cimarron",
        title="Spirit: Stallion Of The Cimarron",
    )
    score["featured_kind"] = "owner"
    guest = _browse_album_row(
        artist="Hans Zimmer", album_id=4673,
        album_key="various artists::rain man", title="Rain Man",
    )
    guest["album_metadata"] = {"album_artist": guest_owner}
    guest["featured_kind"] = "featured_member"
    build = browse._root_album_browse_album_payloads if preview else browse._selected_artist_album_payloads

    albums = build([joint, joint_track, score, guest], "Hans Zimmer")

    assert {album["key"]: album["artist_relationship"] for album in albums} == {
        joint["album_key"]: "owned", score["album_key"]: "owned",
        guest["album_key"]: "featured",
    }
    assert next(album for album in albums if album["key"] == joint["album_key"])["album_artist"] == "Bryan Adams / Hans Zimmer"


def test_selected_artist_album_payload_preserves_disc_total_and_subtitle():
    from music_app.services import library_browse_postgres as browse

    row = _browse_album_row(
        artist="Sherlock",
        album_id=84,
        album_key="sherlock-bonus",
        title="Sherlock",
    )
    row["disc_number"] = 2
    row["file_entry"] = {
        "disc_number_raw": "2/2",
        "total_discs": 2,
        "disc_subtitle": "Bonus",
        "album_type": "Live",
    }

    track = browse._selected_artist_album_payloads([row], "Sherlock")[0]["tracks"][0]

    assert track["disc_number"] == 2
    assert track["disc_number_raw"] == "2/2"
    assert track["total_discs"] == 2
    assert track["disc_subtitle"] == "Bonus"
    # UI-037 (owner): the Album Type round-trips into Edit Tags.
    assert track["album_type"] == "Live"


def test_an_album_track_carries_the_rate_its_scan_read_so_a_press_opens_at_it():
    # 2026-12-08: the first press of a format a browser never played was refused once (rate_mismatch).
    from music_app.services import library_browse_postgres as browse

    row = _browse_album_row(artist="Rate", album_id=85, album_key="rate-album", title="Rate")
    row["file_entry"] = {"sample_rate": "44100"}
    unscanned = _browse_album_row(artist="Rate", album_id=86, album_key="rate-unscanned", title="Unscanned")
    unscanned["file_entry"] = {}

    assert browse._selected_artist_album_payloads([row], "Rate")[0]["tracks"][0]["sample_rate"] == 44_100
    assert browse._selected_artist_album_payloads([unscanned], "Rate")[0]["tracks"][0]["sample_rate"] is None


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        # Jordsjø / Breidablik rows persisted before split detection (no is_split_album key).
        ({"album_artist": "Breidablik / Jordsjø", "artists": ["Breidablik", "Jordsjø"], "is_compilation": True, "edition": "Split"}, True),
        ({"album_artist": "Jordsjø / Breidablik", "artists": ["Jordsjø", "Breidablik"], "is_compilation": True, "edition": None}, True),
        # A collaboration credits every track to both artists, so it is not a compilation.
        ({"album_artist": "Brian Eno / David Byrne", "artists": ["Brian Eno", "David Byrne"], "is_compilation": False}, False),
        # A various-artists compilation is not credited to exactly its members.
        ({"album_artist": "Various Artists", "artists": ["A", "B", "C"], "is_compilation": True}, False),
        # The persisted scan decision always wins.
        ({"album_artist": "Breidablik / Jordsjø", "artists": ["Breidablik", "Jordsjø"], "is_compilation": True, "is_split_album": False}, False),
    ],
)
def test_split_release_facet_covers_rows_persisted_before_split_detection(metadata, expected):
    from music_app.services.library_browse_postgres import _album_is_split

    assert _album_is_split(metadata) is expected


def test_album_payloads_publish_the_split_release_facet():
    from music_app.services import library_browse_postgres as browse

    row = _browse_album_row(
        artist="Jordsjo",
        album_id=85,
        album_key="jordsjo-breidablik::split-release",
        title="Split Release",
    )
    row["album_metadata"] = {
        **row["album_metadata"],
        "is_split_album": True,
    }

    assert browse._selected_artist_album_payloads([row], "Jordsjo")[0]["is_split_album"] is True
    assert browse._root_album_browse_album_payloads([row], "Jordsjo")[0]["is_split_album"] is True


def test_postgres_featured_track_artist_remains_featured_with_member_relation():
    from music_app.services import library_browse_postgres as browse

    featured = _browse_album_row(
        artist="98 Degrees & Stevie Wonder",
        album_id=83,
        album_key="various-artists::mulan",
        title="Mulan",
    )
    featured["album_metadata"] = {
        "album_artist": "Various Artists",
        "artists": ["Various Artists"],
    }

    rows = [
        dict(featured, featured_kind="featured_member"),
        dict(featured, featured_kind="featured_track_artist"),
    ]

    assert browse._album_artist_relationship([rows[0]]) == "featured"
    assert browse._root_album_browse_album_payloads(
        rows, "98 Degrees & Stevie Wonder"
    )[0]["artist_relationship"] == "featured"
    assert browse._selected_artist_album_payloads(
        rows, "98 Degrees & Stevie Wonder"
    )[0]["artist_relationship"] == "featured"


def test_selected_artist_browse_preserves_split_albums_in_one_folder():
    from music_app.services import library_browse_postgres as browse

    rows = []
    for number, title in enumerate(("Original album", "Renamed subset"), 1):
        row = _browse_album_row(
            artist="Synthetic Artist",
            album_id=number,
            album_key=f"synthetic-artist::{title.casefold()}",
            title=title,
        )
        row["album_release_year"] = 2004
        row["file_private_path"] = rf"D:\Music\Synthetic Artist\Shared folder\{number}.flac"
        row["file_entry"] = {
            "album": title,
            "album_artist": "Synthetic Artist",
            "artist": "Synthetic Artist",
            "title": row["track_title"],
            "year": row["album_release_year"],
        }
        rows.append(row)

    albums = browse._selected_artist_album_payloads(rows, "Synthetic Artist")

    assert {album["key"] for album in albums} == {row["album_key"] for row in rows}
    assert {album["name"]: [track["title"] for track in album["tracks"]] for album in albums} == {
        row["album_title"]: [row["track_title"]] for row in rows
    }


def test_album_detail_projection_keeps_only_rejected_file_when_no_valid_source():
    from music_app.services import library_browse_postgres as browse

    row = _browse_album_row(
        artist="-",
        album_id=84,
        album_key="-::malformed-tag-album",
        title="Malformed Tag Album",
    )
    row["file_entry"] = {
        "artist": "-",
        "album_artist": "-",
        "album": "Malformed Tag Album",
        "title": "Malformed Tag Track",
        "local_album_membership_problem": "Duplicate track outside album folder",
    }

    assert browse._selected_artist_album_payloads([row], "-") == []

    payloads = browse._selected_artist_album_payloads(
        [row],
        "-",
        retain_rejected_if_empty=True,
    )

    assert len(payloads) == 1
    assert payloads[0]["key"] == "-::malformed-tag-album"
    assert [track["title"] for track in payloads[0]["tracks"]] == [
        "Malformed Tag Album Track"
    ]


def test_postgres_paged_root_occurrences_keep_relationship_and_copy_album_payload():
    from music_app.services import library_browse_postgres as browse

    membership = [
        {
            "artist_id": 1,
            "artist_name": "Various Artists",
            "album_id": 83,
            "album_key": "paged-sampler",
            "album_title": "Paged Sampler",
            "featured_kind": "owner",
        },
        {
            "artist_id": 2,
            "artist_name": "Solo One",
            "album_id": 83,
            "album_key": "paged-sampler",
            "album_title": "Paged Sampler",
            "featured_kind": "featured_track_artist",
        },
    ]
    snapshot = browse._prepare_root_gallery_snapshot(membership, [], {}, {})
    page = snapshot["ordered"]
    hydrated = {"key": "paged-sampler", "name": "Paged Sampler"}
    occurrences = [browse._copy_album_for_artist_occurrence(hydrated, row) for row in page]

    assert [album["artist_relationship"] for album in occurrences] == [
        "featured",
        "owned",
    ]
    assert occurrences[0] is not occurrences[1]
    assert occurrences[0] is not hydrated


def test_postgres_relationship_sql_covers_root_selected_preview_and_exact_search():
    import inspect

    from music_app.services import library_browse_postgres as browse

    for sql in (
        browse._root_gallery_membership_sql(),
        browse._root_album_browse_sql(),
        browse._selected_artist_sql(),
        browse._selected_artist_preview_sql(),
    ):
        assert "featured_kind" in sql

    source = inspect.getsource(browse.PostgresLibraryBrowseRepository._build_search_payload_from_snapshot)
    assert 'get("featured_kind") != "featured_track_artist"' not in source


def test_relation_alias_loader_reuses_maps_until_projection_fingerprint_changes(
    default_empty_relation_alias_projection,
):
    from music_app.services import library_browse_postgres as browse
    from music_app.services.relation_projection_postgres import (
        RELATION_PROJECTION_BUILDER_VERSION,
    )

    database_url = "postgresql://album_haven_app@localhost/relation-alias-cache-test"
    repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": database_url,
    })
    browse.invalidate_postgres_utility_projection_cache(
        database_url=database_url,
        kinds=("relation-alias-maps",),
    )
    state = {"fingerprint": "10", "canonical": "Canonical"}
    calls = []

    class Cursor:
        def __init__(self, row):
            self.row = row

        def fetchone(self):
            return self.row

    class Connection:
        def execute(self, sql, _params=None):
            normalized_sql = " ".join(str(sql).split()).lower()
            if "relation_alias_cache_identity" in normalized_sql:
                calls.append("identity")
                return Cursor({
                    "library_id": 1,
                    "relation_alias_fingerprint": state["fingerprint"],
                })
            calls.append("full")
            return Cursor({
                "library_id": 1,
                "relation_alias_fingerprint": state["fingerprint"],
                "alias_to_canonical": {"Alias": state["canonical"]},
                "canonical_to_aliases": {state["canonical"]: ["Alias"]},
                "relation_projection": {
                    "status": "ready",
                    "builder_version": RELATION_PROJECTION_BUILDER_VERSION,
                    "source_fingerprint": "same-source",
                    "built_from_fingerprint": "same-source",
                },
                "projection_structure_complete": True,
            })

    connection = Connection()
    first = default_empty_relation_alias_projection(
        repository,
        connection=connection,
    )
    second = default_empty_relation_alias_projection(
        repository,
        connection=connection,
    )

    assert first["alias_to_canonical"] == {"Alias": "Canonical"}
    assert second == first
    assert calls == ["identity", "full", "identity"]

    state.update(fingerprint="11", canonical="Updated canonical")
    third = default_empty_relation_alias_projection(
        repository,
        connection=connection,
    )

    assert third["alias_to_canonical"] == {"Alias": "Updated canonical"}
    assert calls == ["identity", "full", "identity", "identity", "full"]

    # A cache hit costs the same at any library size: the maps are shared, only the envelope is per caller.
    fourth = default_empty_relation_alias_projection(repository, connection=connection)
    fifth = default_empty_relation_alias_projection(repository, connection=connection)
    assert fourth is not fifth
    for name in ("alias_to_canonical", "canonical_to_aliases"):
        assert fourth[name] is fifth[name]
    browse.invalidate_postgres_utility_projection_cache(
        database_url=database_url,
        kinds=("relation-alias-maps",),
    )


def test_relation_alias_cache_identity_tracks_only_relation_projection_state():
    from music_app.services.library_browse_postgres import (
        _relation_alias_maps_cache_identity_sql,
    )

    sql = " ".join(_relation_alias_maps_cache_identity_sql().split()).lower()

    assert "library.libraries.xmin" not in sql
    assert "relation_alias_fingerprint" in sql
    assert "{scan_cache,relation_projection}" in sql
    assert "md5(jsonb_build_array(" not in sql
    assert "md5(coalesce( library.libraries.metadata #> '{scan_cache,relation_projection}'" in sql
    # 0312: a scoped publication leaves the marker as it was; its publication xid changes the identity.
    assert "state.last_publication_xid::text from library.local_relation_projection_state state" in sql


def test_relation_alias_query_distinguishes_missing_snapshot_from_malformed_projection():
    from music_app.services.library_browse_postgres import _relation_alias_maps_sql

    sql = " ".join(_relation_alias_maps_sql().lower().split())

    assert "as projection_snapshot_missing" in sql
    assert "jsonb_path_exists( relation_snapshot.metadata, '$.scan_cache.relation_views' )" in sql
    assert "jsonb_path_exists( relation_snapshot.metadata, '$.scan_cache.relation_projection' )" in sql


def test_family_preview_reuses_membership_snapshots_without_changing_results(monkeypatch):
    from music_app.services import library_browse_postgres as browse
    from music_app.services import selected_artist_membership as membership

    artists = ["Alpha", "Beta", "Alpha & Beta"]
    rows = [
        _browse_album_row(artist=artist, album_id=index, album_key=f"family-{index}", title=f"Album {index}")
        for index, artist in enumerate(["Alpha Alias", "Beta", "Alpha & Beta"], start=1)
    ]
    rows[-1]["album_metadata"]["artists"] = ["Alpha", "Beta"]
    aliases = {"Alpha Alias": "Alpha"}
    canonical_aliases = {"Alpha": ["Alpha", "Alpha Alias"], "Beta": ["Beta"]}
    original_builder = browse._membership_build_artist_membership_groups

    def uncached_builder(*args, **kwargs):
        kwargs.pop("matches_group_artist_for_album", None)
        return original_builder(*args, **kwargs)

    with monkeypatch.context() as reference_patch:
        reference_patch.setattr(browse, "_membership_build_artist_membership_groups", uncached_builder)
        expected = browse._selected_artist_family_groups_from_preview_rows(
            artists, rows, alias_to_canonical=aliases, canonical_to_aliases=canonical_aliases,
        )

    snapshots = []
    original_snapshot = membership._album_group_membership_snapshot

    def record_snapshot(album, alias_map):
        snapshots.append(album.key)
        return original_snapshot(album, alias_map)

    monkeypatch.setattr(membership, "_album_group_membership_snapshot", record_snapshot)
    actual = browse._selected_artist_family_groups_from_preview_rows(
        artists, rows, alias_to_canonical=aliases, canonical_to_aliases=canonical_aliases,
    )
    assert actual == expected
    assert expected
    assert len(snapshots) == len(rows)


def _partitioned_search_rows(active_rows=(), missing_rows=()):
    class SearchRows(list):
        pass

    rows = SearchRows(active_rows)
    rows.missing_album_rows = list(missing_rows)
    return rows


def test_live_0082_missing_album_removal_preserves_ready_relation_metadata(
    watcher_repair_inventory,
):
    from music_app.services.library_watch_health import (
        LibraryWatchHealthProblem,
        PostgresLibraryWatchHealthStore,
    )
    from tests.e2e.support import isolatedPostgres

    fixture = watcher_repair_inventory
    item = fixture.entry("Owner/Removed Album/song.flac", album="Removed Album")
    fixture.seed(item)
    metadata_sql = """
        select
          coalesce((metadata ->> 'inventory_mutation_revision')::bigint, 0) as revision,
          metadata #> '{scan_cache,relation_views}' is null as relation_views_copy_absent,
          encode(convert_to(coalesce(
            library.local_relation_views(id, true)::text, 'null'
          ), 'UTF8'), 'hex') as relation_views_bytes,
          encode(convert_to(coalesce(
            (metadata #> '{scan_cache,relation_projection}')::text, 'null'
          ), 'UTF8'), 'hex') as relation_projection_bytes,
          encode(convert_to(coalesce(
            (metadata #> '{scan_cache,relations_last_built}')::text, 'null'
          ), 'UTF8'), 'hex') as relations_last_built_bytes,
          metadata #>> '{scan_cache,relation_projection,status}' as readiness_status
        from library.libraries
        where library_kind = 'local'
    """
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        inventory_ids = connection.execute(
            """
            select album.id as album_id, track.id as track_id, track_file.id as file_id
            from library.local_albums album
            join library.local_tracks track on track.album_id = album.id
            join library.local_track_files track_file on track_file.track_id = track.id
            where album.album_key = 'owner::removed album'
            """
        ).fetchone()
        connection.execute(
            """
            update library.local_track_files
            set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true'::jsonb)
            where id = %s
            """,
            (inventory_ids["file_id"],),
        )
        # File-cache staleness is independent from the persisted relation
        # projection authority that this repair must preserve.
        connection.execute(
            """
            update library.libraries
            set metadata = jsonb_set(
                coalesce(metadata, '{}'::jsonb),
                '{scan_cache,relation_projection,status}',
                '"ready"'::jsonb,
                true
            )
            where library_kind = 'local'
            """
        )
        before = connection.execute(metadata_sql).fetchone()

    assert before["readiness_status"] == "ready"
    # 0312: the relation views live in their indexed rows; the library row keeps no copy of them.
    assert before["relation_views_copy_absent"] is True
    assert before["relation_views_bytes"] != "6e756c6c"
    assert before["relation_projection_bytes"] != "6e756c6c"

    health_store = PostgresLibraryWatchHealthStore(
        fixture.config,
        connect=isolatedPostgres._connect,
    )
    health_store.upsert(
        LibraryWatchHealthProblem(
            root_id="repair-main",
            state="overflow",
            detected_at="2026-10-04T00:00:00+00:00",
        )
    )
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        blocked = connection.execute(
            "select * from library.confirm_missing_album_removal(%s)",
            ("owner::removed album",),
        ).fetchone()
        blocked_counts = connection.execute(
            """
            select
              (select count(*) from library.local_albums where id = %s) as albums,
              (select count(*) from library.local_tracks where id = %s) as tracks,
              (select count(*) from library.local_track_files where id = %s) as files
            """,
            (
                inventory_ids["album_id"],
                inventory_ids["track_id"],
                inventory_ids["file_id"],
            ),
        ).fetchone()
        blocked_metadata = connection.execute(metadata_sql).fetchone()

    assert blocked["unhealthy_root_count"] == 1
    assert blocked["removed_album_count"] == 0
    assert blocked_counts == {"albums": 1, "tracks": 1, "files": 1}
    assert blocked_metadata == before

    assert health_store.clear(
        ["repair-main"],
        detected_before="2026-10-05T00:00:00+00:00",
    ) == 1
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        removed = connection.execute(
            "select * from library.confirm_missing_album_removal(%s)",
            ("owner::removed album",),
        ).fetchone()
        remaining = connection.execute(
            """
            select
              (select count(*) from library.local_albums where id = %s) as albums,
              (select count(*) from library.local_tracks where id = %s) as tracks,
              (select count(*) from library.local_track_files where id = %s) as files
            """,
            (
                inventory_ids["album_id"],
                inventory_ids["track_id"],
                inventory_ids["file_id"],
            ),
        ).fetchone()
        after = connection.execute(metadata_sql).fetchone()

    assert removed["removed_album_key"] == "owner::removed album"
    assert removed["removed_album_count"] == 1
    assert remaining == {"albums": 0, "tracks": 0, "files": 0}
    assert after["revision"] == before["revision"] + 1
    assert after["relation_views_copy_absent"] is True
    assert after["relation_views_bytes"] == before["relation_views_bytes"]
    assert after["relation_projection_bytes"] == before["relation_projection_bytes"]
    assert after["relations_last_built_bytes"] == before["relations_last_built_bytes"]
    assert after["readiness_status"] == before["readiness_status"] == "ready"


def test_live_search_missing_partition_is_scoped_to_bootstrap_library(
    watcher_repair_inventory,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from tests.e2e.support import isolatedPostgres

    fixture = watcher_repair_inventory
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        foreign_library_id = connection.execute(
            """
            insert into library.libraries (owner_account_id, name, library_kind)
            select account_id, 'Foreign Library', 'local'
            from app.bootstrap_owners
            where owner_key = 'local-bootstrap-owner'
            returning id
            """
        ).fetchone()["id"]
        artist_id = connection.execute(
            """
            insert into library.local_artists (library_id, artist_key, name, sort_name)
            values (%s, 'foreign artist', 'Foreign Artist', 'Foreign Artist')
            returning id
            """,
            (foreign_library_id,),
        ).fetchone()["id"]
        album_id = connection.execute(
            """
            insert into library.local_albums (
              library_id, artist_id, album_key, title, metadata
            ) values (
              %s, %s, 'foreign-needle', 'Foreign Needle',
              '{"album_artist":"Foreign Artist"}'::jsonb
            )
            returning id
            """,
            (foreign_library_id, artist_id),
        ).fetchone()["id"]
        connection.execute(
            """
            insert into library.local_album_featured_artists (
              library_id, album_id, artist_id, featured_kind
            ) values (%s, %s, %s, 'owner')
            """,
            (foreign_library_id, album_id, artist_id),
        )
        track_id = connection.execute(
            """
            insert into library.local_tracks (
              library_id, album_id, artist_id, track_key, title, track_number,
              duration_seconds
            ) values (%s, %s, %s, 'foreign-needle-track', 'Foreign Track', 1, 180)
            returning id
            """,
            (foreign_library_id, album_id, artist_id),
        ).fetchone()["id"]
        connection.execute(
            """
            insert into library.local_track_files (track_id, private_path, metadata)
            values (
              %s, 'C:\\Foreign\\Needle.flac',
              '{"scan_cache":{"stale":true,"stale_marked_at":"2026-10-04T00:00:00Z"}}'::jsonb
            )
            """,
            (track_id,),
        )

    repository = PostgresLibraryBrowseRepository(
        fixture.config,
        connect=isolatedPostgres._connect,
    )
    rows = repository._load_search_rows(
        "Needle",
        {"visible_library_categories": ["main_library", "hoard", "new_arrivals"]},
    )

    assert list(rows) == []
    assert rows.missing_album_rows == []


def test_live_search_filename_match_requires_the_matching_file_to_be_active(
    watcher_repair_inventory,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from tests.e2e.support import isolatedPostgres

    fixture = watcher_repair_inventory
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        library_id = connection.execute(
            """
            select library.libraries.id
            from app.bootstrap_owners
            join library.libraries
              on library.libraries.owner_account_id = app.bootstrap_owners.account_id
             and library.libraries.name = 'Local Library'
             and library.libraries.library_kind = 'local'
            where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
            """
        ).fetchone()["id"]
        artist_id = connection.execute(
            """
            insert into library.local_artists (library_id, artist_key, name, sort_name)
            values (%s, 'otherwise unmatched', 'Otherwise Unmatched', 'Otherwise Unmatched')
            returning id
            """,
            (library_id,),
        ).fetchone()["id"]
        album_id = connection.execute(
            """
            insert into library.local_albums (
              library_id, artist_id, album_key, title, metadata
            ) values (
              %s, %s, 'otherwise-unmatched', 'Otherwise Unmatched',
              '{"album_artist":"Otherwise Unmatched"}'::jsonb
            )
            returning id
            """,
            (library_id, artist_id),
        ).fetchone()["id"]
        connection.execute(
            """
            insert into library.local_album_featured_artists (
              library_id, album_id, artist_id, featured_kind
            ) values (%s, %s, %s, 'owner')
            """,
            (library_id, album_id, artist_id),
        )
        track_id = connection.execute(
            """
            insert into library.local_tracks (
              library_id, album_id, artist_id, track_key, title, track_number,
              duration_seconds
            ) values (%s, %s, %s, 'otherwise-unmatched-track', 'Otherwise Unmatched', 1, 180)
            returning id
            """,
            (library_id, album_id, artist_id),
        ).fetchone()["id"]
        connection.execute(
            """
            insert into library.local_track_files (track_id, private_path, metadata)
            values
              (
                %s, 'C:\\Music\\Needle.flac',
                '{"scan_cache":{"stale":true,"stale_marked_at":"2026-10-04T00:00:00Z"}}'::jsonb
              ),
              (
                %s, 'C:\\Music\\Other.flac',
                '{"scan_cache":{"stale":false}}'::jsonb
              )
            """,
            (track_id, track_id),
        )

    repository = PostgresLibraryBrowseRepository(
        fixture.config,
        connect=isolatedPostgres._connect,
    )
    rows = repository._load_search_rows(
        "Needle",
        {"visible_library_categories": ["main_library", "hoard", "new_arrivals"]},
    )

    assert list(rows) == []
    assert rows.missing_album_rows == []


def _exception_album_row(
    *,
    track_id: int,
    track_key: str,
    title: str,
    track_number: int,
    duration_seconds: int,
    private_path: str,
    exception_type: str = "",
):
    file_entry = {
        "path": private_path,
        "album": "Exception Album",
        "album_artist": "Exception Artist",
        "artist": "Exception Artist",
        "title": title,
        "track_number": track_number,
        "year": "2026",
    }
    if exception_type:
        file_entry["exception_type"] = exception_type
    return {
        "artist_name": "Exception Artist",
        "artist_sort_name": "Exception Artist",
        "album_id": 601,
        "album_key": "exception-artist-exception-album",
        "album_title": "Exception Album",
        "album_release_year": 2026,
        "album_cover_path": "covers/exception.jpg",
        "album_metadata": {
            "album_artist": "Exception Artist",
            "artists": ["Exception Artist"],
        },
        "track_id": track_id,
        "track_key": track_key,
        "track_title": title,
        "disc_number": 1,
        "track_number": track_number,
        "duration_seconds": duration_seconds,
        "file_private_path": private_path,
        "file_library_root_id": 9,
        "file_library_root_category": "library",
        "file_entry": file_entry,
        "separate_release_keys": [],
    }


def _stub_windows_media_root(monkeypatch):
    from music_app.services import library_browse_postgres, non_album_view_payloads

    for module in (library_browse_postgres, non_album_view_payloads):
        monkeypatch.setattr(
            module,
            "configured_library_root_paths_snapshot",
            lambda _config, **_kwargs: (Path(r"D:\Music"),),
        )


def test_compact_non_album_metadata_projection_preserves_shaper_fallbacks():
    from music_app.services.library_browse_postgres import (
        _non_album_entry_from_inventory_candidate,
    )

    entry = _non_album_entry_from_inventory_candidate(
        {
            "track_id": 41,
            "track_title": "Loose Track",
            "raw_track_artist": "Raw Track Artist",
            "raw_track_year": 2004,
            "artist_name": "Catalog Artist",
            "album_id": None,
            "album_release_year": 1999,
            "album_edition": "Deluxe",
            "album_cover_revision": 7,
            "private_path": r"D:\Music\Loose Track.flac",
            "file_entry": {},
        }
    )

    assert entry["artist"] == "Raw Track Artist"
    assert entry["year"] == 2004
    assert entry["edition"] == "Deluxe"
    assert entry["cover_revision"] == 7


def test_track_metadata_preserves_raw_semicolon_credit_for_display():
    from music_app.services.library_browse_postgres import (
        _non_album_entry_from_inventory_candidate,
    )

    entry = _non_album_entry_from_inventory_candidate(
        {
            "track_id": 42,
            "track_title": "Convince Me Otherwise",
            "track_metadata": {
                "artist": "Jason Derulo; Adam Levine",
                "artists": ["Jason Derulo", "Adam Levine"],
            },
            "artist_name": "Jason Derulo",
            "album_id": None,
            "private_path": r"D:\Music\JORDI\14.flac",
            "file_entry": {},
        }
    )

    assert entry["artist"] == "Jason Derulo; Adam Levine"


def test_album_track_metadata_preserves_raw_semicolon_credit_for_display():
    from music_app.services.library_browse_postgres import (
        _selected_artist_album_payloads,
    )

    row = _exception_album_row(
        track_id=42,
        track_key="jordi-14",
        title="Lifestyle",
        track_number=14,
        duration_seconds=180,
        private_path=r"D:\Music\JORDI\14.flac",
    )
    row["file_entry"] = {}
    row["track_artist_name"] = "Jason Derulo"
    row["track_metadata"] = {
        "artist": "Jason Derulo; Adam Levine",
        "artists": ["Jason Derulo", "Adam Levine"],
    }

    albums = _selected_artist_album_payloads([row], "Exception Artist")

    assert albums[0]["tracks"][0]["artist"] == "Jason Derulo; Adam Levine"


def test_non_album_candidate_batch_builds_normalized_alias_lookup_once(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    rows = [
        _inventory_non_album_candidate(
            track_id=index,
            title=f"Loose Track {index}",
            private_path=rf"D:\Music\Alias Artist\Loose Track {index}.flac",
            track_number=index,
            raw_album_artist="Alias Artist",
        )
        for index in (1, 2)
    ]
    original = browse_module._canonical_artist_name
    normalized_lookups = []

    def record_lookup(
        artist,
        alias_to_canonical,
        *,
        normalized_alias_to_canonical=None,
    ):
        normalized_lookups.append(normalized_alias_to_canonical)
        return original(
            artist,
            alias_to_canonical,
            normalized_alias_to_canonical=normalized_alias_to_canonical,
        )

    monkeypatch.setattr(browse_module, "_canonical_artist_name", record_lookup)

    entries = browse_module._non_album_entries_from_inventory_candidates(
        rows,
        visible_library_categories=[],
        alias_to_canonical={"Alias Artist": "Canonical Artist"},
        canonical_to_aliases={"Canonical Artist": ["Alias Artist"]},
    )

    assert len(entries) == 2
    assert len(normalized_lookups) == 2
    assert normalized_lookups[0] is normalized_lookups[1]
    assert normalized_lookups[0] == {"alias artist": "Canonical Artist"}


def test_non_album_candidate_uses_private_path_when_relative_path_is_missing():
    from music_app.services import library_browse_postgres as browse_module

    path = (
        r"N:\Music New\Folk Rock, Flamenco, etc\Начало Века"
        r"\2009 - Тебя ждала (single)\nv_helavisa_tebyazhdala_full.mp3"
    )
    row = _inventory_non_album_candidate(
        track_id=1,
        title="Тебя ждала (полная версия)",
        private_path=path,
        track_number=1,
        raw_artist="Начало Века и Хелависа",
        raw_album_artist="Начало Века и Хелависа",
        exception_type="",
    )
    row.update(relative_path="", raw_file_album="")

    entries = browse_module._non_album_entries_from_inventory_candidates(
        [row],
        visible_library_categories=[],
        alias_to_canonical={},
        canonical_to_aliases={},
        visible_artist_names=["Начало Века"],
    )

    assert [entry["path"] for entry in entries] == [path]


def test_non_album_search_does_not_match_folder_names_without_tags():
    from music_app.services import library_browse_postgres as browse

    path = r"D:\Music\Classic\Richard Wagner\Der Ring des Nibelungen\01-Das Rheingold\01.flac"
    row = _inventory_non_album_candidate(
        track_id=1,
        title="",
        private_path=path,
        track_number=1,
        raw_artist="",
        raw_album_artist="",
        exception_type="",
    )
    row.update(
        relative_path=r"Richard Wagner\Der Ring des Nibelungen\01-Das Rheingold\01.flac",
        raw_file_album="",
    )

    entries = browse._non_album_entries_from_inventory_candidates(
        [row],
        visible_library_categories=[],
        alias_to_canonical={},
        canonical_to_aliases={},
        query="Der Ring des Nibelungen",
    )

    assert entries == []


def test_inventory_backed_root_sidebar_uses_visible_non_album_candidate_scope(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    inventory = committed_inventory_queries_for_legacy_browse_fakes
    inventory["ignored_version_keys"] = ["ignored-release"]
    inventory["manual_version_links"] = {"child-release": "parent-release"}
    inventory["non_album_candidates"] = [
        _inventory_non_album_candidate(
            track_id=1,
            title="Persisted Rarity",
            private_path=r"D:\Music\Raw Album Credit\Loose\01-rarity.flac",
            track_number=1,
        )
    ]
    _stub_windows_media_root(monkeypatch)
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(inventory),
    )
    monkeypatch.setattr(
        repository,
        "_load_root_startup_rows",
        lambda _state, **_kwargs: ([], []),
    )

    payload = repository.build_root_sidebar_payload()

    assert payload["artists_sidebar"] == []
    assert payload["artist_groups"] == []
    assert payload["album_count"] == 0
    assert payload["artist_count"] == 0
    assert payload["ignored_version_keys"] == ["ignored-release"]
    assert payload["manual_version_links"] == {"child-release": "parent-release"}
    # Owner REC-007: the tree after a cleared search no longer waits for Loose Tracks;
    # the client loads them on demand, as on the paged root gallery.
    assert payload["non_album_tracks"] == []
    assert payload["non_album_tracks_deferred"] is True
    assert payload["non_album_exception_values"] == [
        "Custom Collection", "Interview", "Non-album rarity",
    ]
    assert [kind for kind, _sql, _params in inventory["queries"]] == ["support"]


def test_root_sidebar_takes_the_tree_from_a_ready_gallery_projection(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    # Owner REC-007: clearing a search recounted every file (4-6 s on 160k files).
    from music_app.services import gallery_projection_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    inventory = committed_inventory_queries_for_legacy_browse_fakes
    _stub_windows_media_root(monkeypatch)
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(inventory),
    )
    projected = [{"artist": "Beta", "artist_display": "Beta", "count": 2},
                 {"artist": "Gamma", "artist_display": "Gamma", "count": 1}]
    monkeypatch.setattr(gallery_projection_postgres, "load_gallery_projection_sidebar",
                        lambda _connection, _view_state: (projected, 3, False))
    monkeypatch.setattr(repository, "_load_root_startup_rows",
                        lambda *_args, **_kwargs: pytest.fail("a ready projection must not recount every file"))
    previewed = []
    monkeypatch.setattr(repository, "_load_root_startup_preview_rows",
                        lambda _state, *, candidate_artists, connection: previewed.append(candidate_artists) or [])

    payload = repository.build_root_sidebar_payload()

    assert payload["artists_sidebar"] == projected
    assert (payload["album_count"], payload["artist_count"]) == (3, 2)
    assert previewed == [["Beta", "Gamma"]]


def test_selected_artist_non_album_candidates_keep_raw_metadata_and_path_matching_when_scoped(
    committed_inventory_queries_for_legacy_browse_fakes,
    monkeypatch,
):
    _store_holds_loader_rows(monkeypatch)
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    inventory = committed_inventory_queries_for_legacy_browse_fakes
    inventory["non_album_candidates"] = [
        _inventory_non_album_candidate(
            track_id=1,
            title="Alias Path Rarity",
            private_path=r"D:\Music\Morse, Portnoy & George\Loose\01-rarity.flac",
            track_number=1,
            raw_album_artist="Morse, Portnoy & George",
        )
    ]
    connection = _NoopSearchSnapshotConnection(inventory)
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )

    entries = repository._load_non_album_entries(
        view_state={"visible_library_categories": []},
        alias_to_canonical={"Morse, Portnoy & George": "Neal Morse"},
        canonical_to_aliases={"Neal Morse": ["Morse, Portnoy & George"]},
        visible_artist_names=["Neal Morse", "Morse, Portnoy & George"],
        query="Neal Morse",
        connection=connection,
    )

    [(kind, sql, params)] = inventory["queries"]
    assert kind == "candidates"
    assert "artist_keys" not in params
    assert params["artist_names"] == ["Neal Morse", "Morse, Portnoy & George"]
    assert "query_terms" not in params
    assert sql == "caller-owned snapshot"
    assert [entry["title"] for entry in entries] == ["Alias Path Rarity"]


def test_non_album_tracks_are_deferred_until_explicitly_requested():
    from music_app.services.library_browse_postgres import _should_load_non_album_tracks

    assert _should_load_non_album_tracks({}) is False
    assert _should_load_non_album_tracks({"include_non_album": "0"}) is False
    assert _should_load_non_album_tracks({"include_non_album": "1"}) is True
    assert _should_load_non_album_tracks({"include_library_wide_non_album": "1"}) is True


def test_inventory_backed_loose_track_reopen_honors_explicit_empty_exception_override(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    inventory = committed_inventory_queries_for_legacy_browse_fakes
    candidate = _inventory_non_album_candidate(
        track_id=2,
        title="Cleared Rarity",
        private_path=r"D:\Music\Raw Album Credit\Loose\02-cleared.flac",
        track_number=2,
        exception_type=None,
    )
    candidate["raw_file_album"] = ""
    candidate["file_entry"]["album"] = ""
    candidate["file_entry"]["exception_type"] = "Non-album rarity"
    candidate["exception_override_present"] = True
    inventory["non_album_candidates"] = [candidate]
    _stub_windows_media_root(monkeypatch)
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(inventory),
    )
    # Loose Tracks come from their own request since REC-007 deferred them from the tree; since case 64 a read
    # shapes the store's stored candidate rows, which the background owner built.
    from music_app.services import loose_track_store

    monkeypatch.setattr(loose_track_store, "load_state", lambda _connection: {
        "status": "ready", "builder_version": loose_track_store.BUILDER_VERSION,
    })
    monkeypatch.setattr(loose_track_store, "waiting_marks", lambda _connection, **_kwargs: 0)
    monkeypatch.setattr(loose_track_store, "read_page", lambda _connection, **_kwargs: ([candidate], None, []))
    [track] = repository.build_library_loose_tracks_payload()["library_non_album_tracks"]

    assert track["exception_type"] == ""
    assert track.get("custom_collection_name", "") == ""
    assert track["reason_label"] == "Unmarked"


def _ready_loose_track_store(monkeypatch, browse, tracks, *, state=None):
    """Case 64's store as a read sees it: its state, no waiting marks, and the stored rows built into ``tracks``."""
    from music_app.services import loose_track_store

    ready = {"status": "ready", "builder_version": loose_track_store.BUILDER_VERSION}
    monkeypatch.setattr(loose_track_store, "load_state", lambda _connection: ready if state is None else state)
    monkeypatch.setattr(loose_track_store, "waiting_marks", lambda _connection, **_kwargs: 0)
    monkeypatch.setattr(loose_track_store, "marked_track_ids", lambda _connection, **_kwargs: [])
    monkeypatch.setattr(loose_track_store, "read_page", lambda _connection, **_kwargs: ([], None, []))
    monkeypatch.setattr(loose_track_store, "read_scoped_candidates", lambda _connection, _keys, **_kwargs: [])
    monkeypatch.setattr(browse, "build_non_album_track_list", lambda _entries, **_kwargs: [dict(track) for track in tracks])


def _store_holds_loader_rows(monkeypatch):
    """The Loose Tracks store holds exactly the rows the loader stand-in returns (the store is built from the
    loader): a request reads the store, and these payload tests keep their loader stand-ins."""
    from music_app.services import library_browse_postgres as browse

    def stored(self, connection, visible_artist_names, _alias_to_canonical, _canonical_to_aliases):
        scope = {} if visible_artist_names is None else {"artist_names": list(visible_artist_names)}
        return self._inventory_repository.load_non_album_candidates(
            limit=browse.MAX_NON_ALBUM_CANDIDATE_LIMIT, connection=connection, **scope,
        )

    monkeypatch.setattr(browse.PostgresLibraryBrowseRepository, "_stored_loose_candidates_in_scope", stored)


def test_artist_loose_tracks_use_snapshot_for_count_and_family_fetch(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(
            committed_inventory_queries_for_legacy_browse_fakes
        ),
    )
    tracks = [
        {"title": "Family loose", "artist": "Broadcast", "album_artist": "Broadcast",
         "path": "/music/Broadcast/Loose/family.flac",
         "display_path": "Broadcast/Loose/family.flac", "library_root_category": "main_library"},
        {"title": "Other loose", "artist": "Other", "album_artist": "Other",
         "path": "/music/Other/Loose/other.flac",
         "display_path": "Other/Loose/other.flac", "library_root_category": "main_library"},
        {"title": "Alias loose", "artist": "Morse, Portnoy & George",
         "album_artist": "Morse, Portnoy & George",
         "path": "/music/Morse, Portnoy & George/Loose/alias.flac",
         "display_path": "Morse, Portnoy & George/Loose/alias.flac",
         "library_root_category": "main_library"},
    ]
    _ready_loose_track_store(monkeypatch, browse, tracks)
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {
            "alias_to_canonical": {"Morse, Portnoy & George": "Neal Morse"},
            "canonical_to_aliases": {"Neal Morse": ["Morse, Portnoy & George"]},
        },
    )
    monkeypatch.setattr(
        repository,
        "_load_non_album_entries",
        lambda **_kwargs: pytest.fail("a ready store must avoid global candidate loading"),
    )
    monkeypatch.setattr(
        browse,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {
            "family_artists": [],
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
        },
    )

    count = repository.build_library_loose_tracks_payload(
        query_params={"artist": "Broadcast", "availability": "1"}
    )
    payload = repository.build_library_loose_tracks_payload(
        query_params={"artist": "Broadcast"}
    )
    search_payload = repository.build_library_loose_tracks_payload(
        query_params={"q": " Neal Morse "}
    )

    assert count == {"non_album_track_count": 1}
    assert [track["title"] for track in payload["non_album_tracks"]] == ["Family loose"]
    assert [track["title"] for track in search_payload["library_non_album_tracks"]] == [
        "Alias loose"
    ]


@pytest.mark.parametrize("status", ["building", "failed"])
def test_loose_tracks_show_the_rows_already_stored_while_the_store_is_not_ready(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
    status,
):
    """Owner (relayed 2026-11-22): "If at least one loose track is already indexed let that page show it",
    with a note that more may appear. While the store builds (or waits to retry a failed build), a read
    returns the rows stored so far, flagged partial; it never drains, builds or queues anything."""
    from music_app.services import library_browse_postgres as browse, loose_track_store

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(
            committed_inventory_queries_for_legacy_browse_fakes
        ),
    )
    tracks = [{"title": "Stored loose", "artist": "Broadcast", "album_artist": "Broadcast",
               "path": "/music/Broadcast/Loose/stored.flac",
               "display_path": "Broadcast/Loose/stored.flac", "library_root_category": "main_library"}]
    _ready_loose_track_store(
        monkeypatch, browse, tracks,
        state={"status": status, "builder_version": loose_track_store.BUILDER_VERSION},
    )
    reads = []
    monkeypatch.setattr(
        loose_track_store, "read_page",
        lambda _connection, *, after, limit, categories: (
            reads.append(("library", limit)) or ([{"track_id": 1}], None, [])),
    )
    monkeypatch.setattr(
        loose_track_store, "read_scoped_candidates",
        lambda _connection, _keys, *, limit: reads.append(("artist", limit)) or [{"track_id": 1}],
    )
    monkeypatch.setattr(loose_track_store, "marked_track_ids",
                        lambda *_args, **_kwargs: pytest.fail("no mark is read while the store is not ready"))
    monkeypatch.setattr(browse, "_non_album_entries_from_inventory_candidates", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(repository, "_load_relation_alias_maps",
                        lambda **_kwargs: {"alias_to_canonical": {}, "canonical_to_aliases": {}})
    monkeypatch.setattr(loose_track_store, "waiting_marks",
                        lambda *_args, **_kwargs: pytest.fail("no drain while the store is not ready"))
    monkeypatch.setattr(loose_track_store, "drain", lambda *_args, **_kwargs: pytest.fail("no drain"))
    queued = []
    monkeypatch.setattr(repository, "queue_utility_projection_prewarm", queued.append)
    monkeypatch.setattr(
        browse,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {"family_artists": [], "alias_to_canonical": {}, "canonical_to_aliases": {}},
    )

    payload = repository.build_library_loose_tracks_payload(query_params={})
    # The artist count request (the only availability request the client sends) carries the flags too.
    count = repository.build_library_loose_tracks_payload(query_params={"artist": "Broadcast", "availability": "1"})

    assert [track["title"] for track in payload["library_non_album_tracks"]] == ["Stored loose"]
    assert payload["non_album_tracks_deferred"] is False
    assert payload["non_album_tracks_partial"] is True, "the page notes that more may appear"
    assert payload.get("non_album_tracks_failed", False) is (status == "failed")
    assert count == {
        "non_album_track_count": 1, "non_album_tracks_partial": True,
        **({"non_album_tracks_failed": True} if status == "failed" else {}),
    }
    assert reads == [("library", loose_track_store.PAGE_SIZE), ("artist", browse.MAX_NON_ALBUM_CANDIDATE_LIMIT)], (
        "bounded reads of the stored rows: one page of the library-wide list, and the artist's own by its scope keys")
    assert queued == [], "a read never queues the build"


def test_an_artist_past_the_library_wide_cap_reads_its_own_loose_tracks_by_scope_key(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    """Review H1: the library-wide stored list is capped at MAX_NON_ALBUM_CANDIDATE_LIMIT rows in artist order,
    so an artist after the cap found none of its loose tracks there (count 0). An artist reads its own rows by
    their scope keys (0300's index) instead, and that GET never drains or commits."""
    from music_app.services import library_browse_postgres as browse, loose_track_store

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(
            committed_inventory_queries_for_legacy_browse_fakes
        ),
    )

    def loose(title, artist):
        return {"title": title, "artist": artist, "album_artist": artist,
                "path": f"/music/{artist}/Loose/{title}.flac", "display_path": f"{artist}/Loose/{title}.flac",
                "library_root_category": "main_library"}

    capped = [loose(f"Other {index}", "Aardvark") for index in range(browse.MAX_NON_ALBUM_CANDIDATE_LIMIT)]
    mine = loose("Zz loose", "Zz Top")
    scoped = []
    monkeypatch.setattr(loose_track_store, "load_state", lambda _connection: {
        "status": "ready", "builder_version": loose_track_store.BUILDER_VERSION,
    })
    monkeypatch.setattr(loose_track_store, "marked_track_ids", lambda _connection, **_kwargs: [])
    monkeypatch.setattr(loose_track_store, "read_candidates", lambda _connection, *, limit: capped[:limit])
    monkeypatch.setattr(loose_track_store, "read_scoped_candidates",
                        lambda _connection, keys, *, limit: scoped.append(list(keys)) or [mine])
    monkeypatch.setattr(loose_track_store, "waiting_marks",
                        lambda *_args, **_kwargs: pytest.fail("an artist read never drains inline"))
    monkeypatch.setattr(loose_track_store, "drain", lambda *_args, **_kwargs: pytest.fail("no drain on a GET"))
    monkeypatch.setattr(browse, "_non_album_entries_from_inventory_candidates",
                        lambda candidates, **_kwargs: [dict(candidate) for candidate in candidates])
    monkeypatch.setattr(browse, "configured_library_root_paths_snapshot", lambda *_args, **_kwargs: ())
    monkeypatch.setattr(browse, "build_non_album_track_list", lambda entries, **_kwargs: [dict(e) for e in entries])
    monkeypatch.setattr(repository, "_load_relation_alias_maps",
                        lambda **_kwargs: {"alias_to_canonical": {}, "canonical_to_aliases": {}})
    monkeypatch.setattr(
        browse,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {"family_artists": [], "alias_to_canonical": {}, "canonical_to_aliases": {}},
    )

    count = repository.build_library_loose_tracks_payload(query_params={"artist": "Zz Top", "availability": "1"})
    payload = repository.build_library_loose_tracks_payload(query_params={"artist": "Zz Top"})

    assert count == {"non_album_track_count": 1}
    assert [track["title"] for track in payload["non_album_tracks"]] == ["Zz loose"]
    assert len(scoped) == 2 and all(scoped), "each artist read is keyed by the artist's scope keys"


def test_loose_tracks_with_no_stored_row_keep_the_preparing_answer_while_the_store_builds(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    """With no row stored yet the existing preparing (deferred) answer stays."""
    from music_app.services import library_browse_postgres as browse, loose_track_store

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(
            committed_inventory_queries_for_legacy_browse_fakes
        ),
    )
    _ready_loose_track_store(
        monkeypatch, browse, [],
        state={"status": "building", "builder_version": loose_track_store.BUILDER_VERSION},
    )
    queued = []
    monkeypatch.setattr(repository, "queue_utility_projection_prewarm", queued.append)

    payload = repository.build_library_loose_tracks_payload(query_params={})

    assert payload["library_non_album_tracks"] == []
    assert payload["non_album_tracks_deferred"] is True
    assert "non_album_tracks_partial" not in payload
    assert queued == []


def test_the_background_loose_tracks_owner_prepares_the_store_and_a_read_never_builds(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    """Case 64 (6.5's ruling) replaces the request-built snapshot: a read never builds, and the drain it may
    queue never builds either (only the start-up owner does)."""
    from music_app.services import library_browse_postgres as browse, loose_track_store

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(
            committed_inventory_queries_for_legacy_browse_fakes
        ),
    )
    prepared = []
    monkeypatch.setattr(loose_track_store, "drain_waiting", lambda inventory, connect: prepared.append(inventory))
    monkeypatch.setattr(loose_track_store, "prepare", lambda *_args: pytest.fail("a queued drain prepared the store"))
    _ready_loose_track_store(monkeypatch, browse, [])
    monkeypatch.setattr(
        repository,
        "_load_non_album_entries",
        lambda **_kwargs: pytest.fail("no read loads the whole library's candidates"),
    )

    repository.build_library_loose_tracks_payload(query_params={"q": "Family"})
    assert prepared == []
    repository._run_utility_projection_prewarm("loose-tracks", ("loose-tracks", "key"), 0)

    assert prepared == [repository._inventory_repository]


def test_global_loose_tracks_defer_missing_snapshot_to_background_prewarm(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(
            committed_inventory_queries_for_legacy_browse_fakes
        ),
    )
    queued = []
    _ready_loose_track_store(monkeypatch, browse, [], state={})
    monkeypatch.setattr(
        repository,
        "_load_non_album_entries",
        lambda **_kwargs: pytest.fail("the request must not rebuild the global snapshot"),
    )
    monkeypatch.setattr(
        repository,
        "queue_utility_projection_prewarm",
        lambda kind: queued.append(kind),
    )

    payload = repository.build_library_loose_tracks_payload()

    assert payload["library_non_album_tracks"] == []
    assert payload["non_album_tracks_deferred"] is True
    # Case 64 (6.5's ruling): a read without a ready store answers "preparing" and queues no build.
    assert queued == []


def test_stale_artist_snapshot_queues_writer_refresh_without_global_rebuild(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(
            committed_inventory_queries_for_legacy_browse_fakes
        ),
    )
    queued = []
    invalidated = []
    cache_key = repository._utility_projection_cache_key("loose-tracks")

    def invalidate(**options):
        invalidated.append(options)
        browse._UTILITY_PROJECTION_CACHE.pop(cache_key, None)

    _ready_loose_track_store(monkeypatch, browse, [], state={})
    monkeypatch.setattr(
        repository,
        "_load_non_album_entries",
        lambda **_kwargs: pytest.fail("an artist request must not rebuild the global snapshot"),
    )
    monkeypatch.setattr(
        repository,
        "queue_utility_projection_prewarm",
        lambda kind: queued.append(kind),
    )
    monkeypatch.setattr(
        browse,
        "invalidate_postgres_utility_projection_cache",
        invalidate,
    )

    try:
        browse._UTILITY_PROJECTION_CACHE[cache_key] = {"ready": True}
        count = repository.build_library_loose_tracks_payload(
            query_params={"artist": "Broadcast", "availability": "1"}
        )
        payload = repository.build_library_loose_tracks_payload(
            query_params={"artist": "Broadcast"}
        )
    finally:
        browse._UTILITY_PROJECTION_CACHE.pop(cache_key, None)

    assert count == {
        "non_album_track_count": 0,
        "non_album_tracks_deferred": True,
    }
    assert payload["non_album_tracks"] == []
    assert payload["non_album_tracks_deferred"] is True
    # Case 64 (6.5's ruling): without a ready store an artist read neither queues a build nor drops a cache.
    assert queued == []
    assert invalidated == []


def test_browse_only_repository_does_not_refresh_or_store_stale_non_album_snapshot(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "SHARED_LIBRARY_BROWSE_ONLY": True,
        },
        connect=lambda _database_url: _NoopSearchSnapshotConnection(
            committed_inventory_queries_for_legacy_browse_fakes
        ),
    )
    _ready_loose_track_store(monkeypatch, browse, [], state={})
    monkeypatch.setattr(
        repository,
        "_load_non_album_entries",
        lambda **_kwargs: pytest.fail("browse-only mode must not rebuild the global snapshot"),
    )
    monkeypatch.setattr(
        repository,
        "queue_utility_projection_prewarm",
        lambda _kind: pytest.fail("browse-only mode must not queue a writer refresh"),
    )

    from music_app.services import loose_track_store

    monkeypatch.setattr(loose_track_store, "drain", lambda *_args, **_kwargs: pytest.fail("browse-only mode never drains"))

    assert repository.build_library_loose_tracks_payload(
        query_params={"artist": "Broadcast", "availability": "1"}
    ) == {
        "non_album_track_count": 0,
        "non_album_tracks_deferred": True,
    }
    global_payload = repository.build_library_loose_tracks_payload()
    assert global_payload["library_non_album_tracks"] == []
    assert global_payload["non_album_tracks_deferred"] is True


def test_inventory_backed_root_full_and_non_album_detail_preserve_raw_rows_and_exact_pseudo_key(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    _store_holds_loader_rows(monkeypatch)
    from music_app.services import album_details
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    inventory = committed_inventory_queries_for_legacy_browse_fakes
    inventory["ignored_version_keys"] = ["ignored-release"]
    inventory["manual_version_links"] = {"child-release": "parent-release"}
    inventory["non_album_candidates"] = [
        _inventory_non_album_candidate(
            track_id=2,
            title="Zulu Raw Title",
            private_path=r"D:\Music\Raw Album Credit\Loose\02-zulu.flac",
            track_number=2,
            raw_artist="Guest Two",
        ),
        _inventory_non_album_candidate(
            track_id=1,
            title="Alpha Raw Title",
            private_path=r"D:\Music\Raw Album Credit\Loose\01-alpha.flac",
            track_number=1,
            raw_artist="Guest One",
        ),
    ]
    inventory["non_album_candidates"][0]["duration_seconds"] = Decimal("62.75")
    _stub_windows_media_root(monkeypatch)
    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "MUSIC_DIR": r"D:\Music",
        },
        connect=lambda _database_url: _EmptyMissingAlbumConnection(),
    )
    monkeypatch.setattr(repository, "_load_root_album_browse_rows", lambda _state: [])
    monkeypatch.setattr(album_details, "_safe_scrobble_count_lookup", lambda _config, _refs: {})
    monkeypatch.setattr(
        album_details,
        "build_track_preference_overlay_lookup",
        lambda _config, **_kwargs: {},
    )

    payload = repository.build_root_album_browse_payload()

    assert payload["payload_tier"] == "full"
    assert payload["artists_sidebar"] == []
    assert payload["ignored_version_keys"] == ["ignored-release"]
    assert payload["manual_version_links"] == {"child-release": "parent-release"}
    assert payload["non_album_exception_values"] == [
        "Custom Collection", "Interview", "Non-album rarity",
    ]
    assert [track["title"] for track in payload["non_album_tracks"]] == [
        "Alpha Raw Title",
        "Zulu Raw Title",
    ]
    assert [track["reason_label"] for track in payload["non_album_tracks"]] == [
        "Non-album rarity",
        "Non-album rarity",
    ]
    assert [track["display_path"] for track in payload["non_album_tracks"]] == [
        r"Raw Album Credit\Loose\01-alpha.flac",
        r"Raw Album Credit\Loose\02-zulu.flac",
    ]
    assert payload["non_album_tracks"][1]["duration_seconds"] == 62
    assert isinstance(payload["non_album_tracks"][1]["duration_seconds"], int)
    json.dumps(payload)

    pseudo_key = "non-album::raw album credit::type::non-album rarity::"
    detail = repository.build_non_album_detail_payload(pseudo_key)

    assert detail is not None
    assert detail["key"] == pseudo_key
    assert [track["title"] for track in detail["tracks"]] == [
        "Alpha Raw Title",
        "Zulu Raw Title",
    ]
    assert [track["artist"] for track in detail["tracks"]] == ["Guest One", "Guest Two"]
    assert [row["secondary_artist"] for row in detail["track_rows"]] == ["Guest One", "Guest Two"]
    assert detail["gallery_list_block"]["album_key"] == pseudo_key
    assert detail["gallery_list_block"]["track_rows"] == detail["track_rows"]
    assert repository.build_non_album_detail_payload(
        "non-album::raw album credit::type::missing::"
    ) is None
    assert repository.build_non_album_detail_payload("ordinary-album-key") is None

    query_kinds = [kind for kind, _sql, _params in inventory["queries"]]
    assert query_kinds == ["support", "candidates", "candidates", "candidates"]
    for kind, sql, params in inventory["queries"]:
        assert "musicbrainz" not in sql
        assert "lastfm" not in sql
        if kind == "candidates":
            assert params == {
                "track_ids": [],
                "track_id_count": 0,
                "private_paths": [],
                "private_path_count": 0,
                # Problematic Files loose-track groups select by folder group (eea310882).
                "membership_group_ids": [],
                "limit": 5000,
            }


def test_selected_family_alias_chips_keep_independent_variations_with_constant_inventory_queries(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    inventory = committed_inventory_queries_for_legacy_browse_fakes
    inventory["non_album_candidates"] = [
        _inventory_non_album_candidate(
            track_id=index,
            title=f"Loose {index}",
            private_path=rf"D:\Music\Primary\Loose\{index}.flac",
            track_number=index,
            raw_album_artist="Primary Alias" if index % 2 else "Family Alias",
        )
        for index in range(1, 9)
    ]
    _stub_windows_media_root(monkeypatch)
    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "MUSIC_DIR": r"D:\Music",
        },
        connect=lambda _database_url: _NoopSearchSnapshotConnection(inventory),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    alias_maps = {
        "alias_to_canonical": {
            "Primary": "Primary",
            "Primary Alias": "Primary",
            "Family": "Family",
            "Family Alias": "Family",
        },
        "canonical_to_aliases": {
            "Primary": ["Primary", "Primary Alias"],
            "Family": ["Family", "Family Alias"],
        },
    }
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: alias_maps)
    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {"loaded": True, "family_artists": ["Family"]},
    )
    selected_calls = []
    family_calls = []
    monkeypatch.setattr(
        repository,
        "_load_selected_artist_rows",
        lambda artists, _state, **_kwargs: selected_calls.append(list(artists))
        or [_browse_album_row(artist="Primary Alias", album_id=1, album_key="primary", title="Primary")],
    )
    monkeypatch.setattr(
        repository,
        "_load_artist_preview_rows",
        lambda artists, _state, **_kwargs: family_calls.append(list(artists))
        or [_browse_album_row(artist="Family Alias", album_id=2, album_key="family", title="Family")],
    )

    phase_ms = {}
    payload = repository.build_selected_artist_payload(
        query_params={"artist": "Primary Alias"},
        _search_phase_ms=phase_ms,
    )

    assert selected_calls == [["Primary", "Primary Alias"]]
    assert family_calls == [["Primary", "Primary Alias", "Family", "Family Alias"]]
    assert payload["selected_artist"] == "Primary"
    assert [item["display_name"] for item in payload["artist_family_filters"]] == [
        "Primary",
        "Family",
    ]
    assert [item["variation_names"] for item in payload["artist_family_filters"]] == [
        ["Primary", "Primary Alias"],
        ["Family", "Family Alias"],
    ]
    assert [group["artist"] for group in payload["primary_artist_groups"]] == ["Primary"]
    assert [group["artist"] for group in payload["family_artist_groups"]] == ["Family"]
    assert payload["non_album_tracks_deferred"] is True
    assert {
        "selected_support_state",
        "selected_family_context",
        "selected_family_preview",
        "selected_duplicate_overlay",
        "selected_rating_overlay",
        "selected_remaining",
    } <= set(phase_ms)
    assert all(
        isinstance(value, (int, float)) and value >= 0
        for value in phase_ms.values()
    )
    assert [kind for kind, _sql, _params in inventory["queries"]] == ["support"]


def test_selected_collaboration_artist_keeps_distinct_family_chip_outside_primary_scope(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(
            committed_inventory_queries_for_legacy_browse_fakes
        ),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    alias_maps = {
        "alias_to_canonical": {
            "Neal Morse": "Neal Morse",
            "Neal Morse & The Resonance": "Neal Morse",
        },
        "canonical_to_aliases": {
            "Neal Morse": ["Neal Morse", "Neal Morse & The Resonance"],
        },
    }
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: alias_maps)
    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {
            "loaded": True,
            "family_artists": ["Neal Morse & The Resonance"],
        },
    )
    selected_calls = []
    monkeypatch.setattr(
        repository,
        "_load_selected_artist_rows",
        lambda artists, _state, **_kwargs: selected_calls.append(list(artists))
        or [
            _browse_album_row(
                artist="Neal Morse",
                album_id=1,
                album_key="neal-solo",
                title="Neal Solo",
            )
        ],
    )
    monkeypatch.setattr(
        repository,
        "_load_artist_preview_rows",
        lambda *_args, **_kwargs: [
            _browse_album_row(
                artist="Neal Morse & The Resonance",
                album_id=2,
                album_key="no-hill-for-a-climber",
                title="No Hill For A Climber",
            )
        ],
    )

    payload = repository.build_selected_artist_payload(query_params={"artist": "Neal Morse"})

    assert selected_calls == [["Neal Morse"]]
    assert [item["display_name"] for item in payload["artist_family_filters"]] == [
        "Neal Morse",
        "Neal Morse & The Resonance",
    ]
    assert [item["family_tag_ref"] for item in payload["artist_family_filters"]] == [
        "artist-family:nealmorse",
        "artist-family:nealmorsetheresonance",
    ]
    assert [item["variation_names"] for item in payload["artist_family_filters"]] == [
        ["Neal Morse"],
        ["Neal Morse & The Resonance"],
    ]
    assert [group["artist"] for group in payload["family_artist_groups"]] == [
        "Neal Morse & The Resonance"
    ]
    assert payload["family_artist_groups"][0]["family_tag_ref"] == (
        "artist-family:nealmorsetheresonance"
    )


@pytest.mark.parametrize("stale_reason,family", [
    ("missing_readiness_metadata", []),
    ("builder_version_changed", []),
    ("projection_not_ready", ["Neal Morse & The Resonance"]),
    ("", ["Neal Morse & The Resonance"]),
])
def test_selected_artist_shows_no_family_while_its_published_relations_are_gone(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
    stale_reason,
    family,
):
    """FTC-GALLERY-STARTUP-005Q: until start-up rebuilds a projection whose readiness is gone or from an older
    builder, the selected view shows only the artist; a journaled staleness keeps its last published family."""
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(
            committed_inventory_queries_for_legacy_browse_fakes
        ),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: {
        "alias_to_canonical": {"Neal Morse": "Neal Morse"},
        "canonical_to_aliases": {"Neal Morse": ["Neal Morse"]},
        "projection_stale_reason": stale_reason,
        "projection_structure_complete": True,
    })
    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {"loaded": True, "family_artists": ["Neal Morse & The Resonance"]},
    )
    monkeypatch.setattr(
        repository,
        "_load_selected_artist_rows",
        lambda _artists, _state, **_kwargs: [
            _browse_album_row(artist="Neal Morse", album_id=1, album_key="neal-solo", title="Neal Solo")
        ],
    )
    monkeypatch.setattr(
        repository,
        "_load_artist_preview_rows",
        lambda *_args, **_kwargs: [
            _browse_album_row(
                artist="Neal Morse & The Resonance", album_id=2, album_key="no-hill", title="No Hill For A Climber",
            )
        ],
    )

    payload = repository.build_selected_artist_payload(query_params={"artist": "Neal Morse"})

    assert payload["related_artists"] == family
    assert [group["artist"] for group in payload["family_artist_groups"]] == family


def test_inventory_backed_search_keeps_existing_selection_semantics_without_n_plus_one(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    _store_holds_loader_rows(monkeypatch)
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    inventory = committed_inventory_queries_for_legacy_browse_fakes
    inventory["non_album_candidates"] = [
        _inventory_non_album_candidate(
            track_id=index,
            title=f"Needle Loose {index}",
            private_path=rf"D:\Music\Broadcast\Loose\{index}.flac",
            track_number=index,
            raw_album_artist="Broadcast",
        )
        for index in range(1, 7)
    ]
    _stub_windows_media_root(monkeypatch)
    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "MUSIC_DIR": r"D:\Music",
        },
        connect=lambda _database_url: _NoopSearchSnapshotConnection(inventory),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(repository, "_load_exact_artist_match", lambda _query, _state, **_kwargs: "")
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda _query, _state, **_kwargs: [
            _browse_album_row(
                artist="Broadcast",
                album_id=3,
                album_key="needle-album",
                title="Needle Album",
            )
        ],
    )
    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {"loaded": True, "family_artists": []},
    )

    payload = repository.build_search_payload(
        query_params={"q": "needle", "surface": "albums", "include_non_album": "1"}
    )

    assert payload["query"] == "needle"
    assert payload["selected_artist"] == "Broadcast"
    assert payload["all_artists_active"] is False
    assert [group["artist"] for group in payload["primary_artist_groups"]] == ["Broadcast"]
    assert [track["title"] for track in payload["non_album_tracks"]] == [
        f"Needle Loose {index}" for index in range(1, 7)
    ]
    assert [kind for kind, _sql, _params in inventory["queries"]] == ["support", "candidates"]


def test_postgres_library_browse_builds_root_sidebar_payload_from_rows(monkeypatch):
    from music_app.services import covers as covers_module
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed_sql: list[str] = []
    preview_sql: list[str] = []
    queued_covers: list[tuple[str, str, int]] = []
    rating_loads: list[list[str]] = []
    connections = []
    monkeypatch.setattr(
        covers_module,
        "queue_cover_display_variant_generation",
        lambda source_path, *, cache_root, max_size: queued_covers.append(
            (Path(source_path).as_posix(), str(cache_root), max_size)
        ),
    )

    class FakeSidebarCursor(_InventoryCursor):
        def fetchall(self):
            return [
                {"artist_id": 1, "artist_name": "Broadcast", "sort_name": "Broadcast", "album_ids": [101, 102], "album_count": 2},
                {"artist_id": 2, "artist_name": "Empty Indexed Artist", "sort_name": "Empty Indexed Artist", "album_count": 0},
                {"artist_id": 3, "artist_name": "Guest Singer", "sort_name": "Guest Singer", "album_ids": [301], "album_count": 1},
                {"artist_id": 4, "artist_name": "netherland dwarf", "sort_name": "Netherland Dwarf", "album_ids": [401], "album_count": 1},
                {"artist_id": 4, "artist_name": "Netherland Dwarf", "sort_name": "Netherland Dwarf", "album_ids": [402], "album_count": 1},
            ]

    class FakePreviewCursor:
        def fetchone(self):
            return {
                "root_sidebar_rows": FakeSidebarCursor().fetchall(),
                "preview_rows": self.fetchall(),
            }

        def fetchall(self):
            return [
                {
                    "artist_id": 1,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                        "tag_album_rating": 6,
                        "tag_album_rating_source": "file_tag",
                    },
                    "track_count": 2,
                    "total_duration_seconds": 316,
                },
                {
                    "artist_id": 3,
                    "artist_name": "Guest Singer",
                    "artist_sort_name": "Guest Singer",
                    "album_id": 301,
                    "album_key": "guest-singer-solo-debut",
                    "album_title": "Solo Debut",
                    "album_release_year": 2002,
                    "album_cover_path": None,
                    "album_metadata": {"album_artist": "Guest Singer", "artists": ["Guest Singer"]},
                    "track_count": 1,
                    "total_duration_seconds": 180,
                },
                {
                    "artist_id": 4,
                    "artist_name": "Netherland Dwarf",
                    "artist_sort_name": "Netherland Dwarf",
                    "album_id": 401,
                    "album_key": "netherland-dwarf-debut",
                    "album_title": "Debut",
                    "album_release_year": 2001,
                    "album_cover_path": None,
                    "album_metadata": {"album_artist": "Netherland Dwarf", "artists": ["Netherland Dwarf"]},
                    "track_count": 1,
                    "total_duration_seconds": 210,
                },
                {
                    "artist_id": 4,
                    "artist_name": "netherland dwarf",
                    "artist_sort_name": "Netherland Dwarf",
                    "album_id": 402,
                    "album_key": "netherland-dwarf-return",
                    "album_title": "Return",
                    "album_release_year": 2003,
                    "album_cover_path": None,
                    "album_metadata": {"album_artist": "Netherland Dwarf", "artists": ["Netherland Dwarf"]},
                    "track_count": 1,
                    "total_duration_seconds": 220,
                },
            ]

    class FakeConnection:
        def __init__(self):
            self.rollback_count = 0
            self.close_count = 0

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            # Like psycopg, leaving the connection block closes the connection.
            self.close()
            return False

        def execute(self, sql, params=None):
            sql_text = str(sql)
            if sql_text.startswith("SET TRANSACTION"):
                return FakeSidebarCursor()
            if "preview_artists as (" in sql_text:
                preview_sql.append(sql_text)
                preview_sql.append(params)
                return FakePreviewCursor()
            executed_sql.append(sql_text)
            executed_sql.append(params)
            return FakeSidebarCursor()

        def rollback(self):
            self.rollback_count += 1

        def close(self):
            self.close_count += 1

    def connect(_database_url):
        connection = FakeConnection()
        connections.append(connection)
        return connection

    class FakeAlbumRatingsService:
        def load_album_ratings(self, album_keys, *, connection=None):
            del connection
            rating_loads.append(list(album_keys))
            return {
                "broadcast-tender-buttons": {
                    "rating": 9,
                    "provenance": "explicit_import",
                }
            }

    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "DATA_DIR": r"C:\AlbumHavenData",
        },
        connect=connect,
        album_ratings_service=FakeAlbumRatingsService(),
    )

    payload = repository.build_root_sidebar_payload(
        query_params={
            "gallery_display": "list",
            "gallery_scale_percent": "130",
            "category": ["main_library", "new_arrivals"],
        },
    )

    assert payload["artists_sidebar"] == [
        {"artist": "Broadcast", "artist_display": "Broadcast", "count": 2},
        {"artist": "Guest Singer", "artist_display": "Guest Singer", "count": 1},
        {"artist": "Netherland Dwarf", "artist_display": "Netherland Dwarf", "count": 2},
    ]
    assert payload["album_count"] == 5
    assert payload["artist_count"] == 3
    assert payload["selected_artist"] == ""
    assert payload["all_artists_active"] is False
    assert payload["show_all_artists_sidebar_link"] is True
    assert payload["payload_tier"] == "sidebar"
    assert payload["surface"]["active"] == "albums"
    assert payload["shell_layout"]["slots"]["main_content"]["surface_ref"] == "albums"
    assert [group["artist"] for group in payload["artist_groups"]] == [
        "Broadcast",
        "Guest Singer",
        "Netherland Dwarf",
    ]
    assert payload["primary_artist_groups"] == payload["artist_groups"]
    assert payload["family_artist_groups"] == []
    assert payload["initial_view_partial"] is True
    assert payload["persistence_backend"] == "postgres"
    assert payload["persistence_seam"] == "library_browse"
    assert payload["view_data_source"] == "postgres_library_browse"
    assert payload["query"] == ""
    assert payload["search_filter_contract"]["fields"]["genre"]["param"] == "genre"
    assert payload["search_query_contract"]["grammar"]["field_terms"]["artist"]["availability"] == "shared"
    assert payload["gallery_scope"] == "all"
    assert payload["gallery_display_mode"] == "list"
    assert payload["gallery_scale_percent"] == 130
    assert payload["visible_library_categories"] == ["main_library", "new_arrivals"]
    assert payload["manual_version_links"] == {}
    assert payload["ignored_version_keys"] == []
    assert payload["viewer_opinion_preferences"]["preference_scope"] == "viewer_scoped"
    assert payload["popularity_browse"]["read_seam"]["source_kind"] == "lastfm_popularity_projection"
    preview_albums = [
        album
        for group in payload["artist_groups"]
        for album in group["albums"]
    ]
    tender_buttons = next(
        album for album in preview_albums
        if album["key"] == "broadcast-tender-buttons"
    )
    assert rating_loads == [[
        "broadcast-tender-buttons",
        "guest-singer-solo-debut",
        "netherland-dwarf-debut",
        "netherland-dwarf-return",
    ]]
    assert tender_buttons["tag_album_rating"] == 6
    assert tender_buttons["tag_album_rating_source"] == "file_tag"
    assert tender_buttons["album_preference"]["rating"] == 9
    assert tender_buttons["album_preference"]["provenance"] == "explicit_import"
    assert tender_buttons["album_preference"]["can_edit"] is True
    assert queued_covers == [(r"covers/tender.jpg", str(Path(r"C:\AlbumHavenData") / "display-cover-cache"), 480)]
    assert len(connections) == 1
    assert connections[0].rollback_count == 1
    assert connections[0].close_count == 1
    assert len(preview_sql) == 2
    sql = preview_sql[0]
    params = preview_sql[1]
    assert params == {
        "category_count": 2,
        "visible_categories": ["main_library", "new_arrivals"],
    }
    assert "library.local_artists" in sql
    assert "library.local_albums" in sql
    assert "library.local_album_featured_artists" in sql
    assert "join library.local_albums" in sql
    assert "root_provenance,primary_category" in sql
    assert "root_provenance,categories" in sql
    assert "'main_library' = any" in sql
    assert "library.libraries" in sql
    assert "preview_artists as (" in sql
    assert "canonical_artist_rank <= 6" in sql
    assert "dense_rank() over" in sql


def test_root_startup_sql_pages_canonical_artists():
    from music_app.services.library_browse_postgres import _root_startup_payload_sql

    sql = _root_startup_payload_sql(6, artist_offset=12)
    assert "canonical_artist_rank > 12" in sql
    assert "canonical_artist_rank <= 18" in sql


def test_root_sidebar_does_not_queue_settings_work_and_closes_database(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    events: list[str] = []

    class FakeCursor(_InventoryCursor):
        def fetchall(self):
            return []

    class FakeConnection:
        def execute(self, _sql, _params=None):
            events.append("query")
            return FakeCursor()

        def rollback(self):
            events.append("rollback")

        def close(self):
            events.append("close")

    def connect(_database_url):
        events.append("connect")
        return FakeConnection()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=connect,
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        repository,
        "_load_root_startup_rows",
        lambda *_args, **_kwargs: ([], []),
    )
    monkeypatch.setattr(
        repository,
        "queue_settings_projection_prewarm",
        lambda: events.append("settings_prewarm"),
    )

    repository.build_root_sidebar_payload()

    assert "settings_prewarm" not in events
    assert events.index("query") < events.index("rollback") < events.index("close")


def test_postgres_root_sidebar_aggregates_distinct_artist_ids_through_persisted_alias_projection(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {
            "alias_to_canonical": {
                "Morse Portnoy George": "Morse Portnoy George",
                "Morse, Portnoy & George": "Morse Portnoy George",
            },
            "canonical_to_aliases": {
                "Morse Portnoy George": [
                    "Morse Portnoy George",
                    "Morse, Portnoy & George",
                ],
            },
        },
    )
    monkeypatch.setattr(
        repository,
        "_load_root_startup_rows",
        lambda _view_state, **_kwargs: (
            [
                {"artist_id": 10, "artist_name": "Morse Portnoy George", "album_ids": [101], "album_count": 1},
                {"artist_id": 20, "artist_name": "Morse, Portnoy & George", "album_ids": [202], "album_count": 1},
            ],
            [],
        ),
    )

    payload = repository.build_root_sidebar_payload()

    assert payload["artists_sidebar"] == [
        {
            "artist": "Morse Portnoy George",
            "artist_display": "Morse Portnoy George",
            "count": 2,
        }
    ]
    assert payload["artist_count"] == 1
    assert payload["album_count"] == 2


def test_postgres_root_counts_preserve_alias_deduplication_and_category_filters(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {
            "alias_to_canonical": {
                "Morse Portnoy George": "Morse Portnoy George",
                "Morse, Portnoy & George": "Morse Portnoy George",
                "Larry Morey": "Larry Morey",
            },
            "canonical_to_aliases": {
                "Morse Portnoy George": [
                    "Morse Portnoy George",
                    "Morse, Portnoy & George",
                ],
                "Larry Morey": ["Larry Morey"],
            },
        },
    )

    def root_rows(view_state, **_kwargs):
        assert view_state["gallery_display_mode"] == "list"
        assert view_state["visible_library_categories"] == [
            "main_library",
            "new_arrivals",
        ]
        return [
            {
                "artist_id": 10,
                "artist_name": "Morse Portnoy George",
                "album_ids": [101, 102],
                "album_count": 2,
            },
            {
                "artist_id": 20,
                "artist_name": "Morse, Portnoy & George",
                "album_ids": [102, 103],
                "album_count": 2,
            },
            {
                "artist_id": 30,
                "artist_name": "Larry Morey",
                "album_ids": [104],
                "album_count": 1,
            },
        ]

    monkeypatch.setattr(repository, "_load_root_sidebar_rows", root_rows)
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("count-only reads must not load unrelated support state")
        ),
    )

    payload = repository.build_root_counts_payload(
        query_params={
            "gallery_display": "list",
            "category": ["main_library", "new_arrivals"],
        },
    )

    assert payload == {
        "artist_count": 2,
        "album_count": 4,
        "show_all_artists_sidebar_link": True,
    }


def test_postgres_root_source_totals_use_ready_projection_for_every_scope(monkeypatch):
    from music_app.services import gallery_projection_postgres as projection_module
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
    )
    contexts = []
    projected_scopes = []
    monkeypatch.setattr(
        projection_module,
        "gallery_projection_context",
        lambda connection: contexts.append(connection) or {"library_id": 1},
    )

    def fake_projection(_connection, view_state, *, context):
        assert context == {"library_id": 1}
        projected_scopes.append(tuple(view_state["visible_library_categories"]))
        count = len(projected_scopes)
        return ([{"artist": str(index)} for index in range(count)], count + 10, False)

    monkeypatch.setattr(
        projection_module,
        "load_gallery_projection_sidebar",
        fake_projection,
    )

    payload = repository.build_root_source_totals_payload()

    assert len(contexts) == 1
    assert len(projected_scopes) == 7
    assert payload == {
        "pending_source_scopes": [],
        "source_totals_by_scope": {
            "": {"artist_count": 0, "album_count": 0},
            "hoard": {"artist_count": 4, "album_count": 14},
            "hoard|main_library": {"artist_count": 5, "album_count": 15},
            "hoard|main_library|new_arrivals": {"artist_count": 7, "album_count": 17},
            "hoard|new_arrivals": {"artist_count": 6, "album_count": 16},
            "main_library": {"artist_count": 1, "album_count": 11},
            "main_library|new_arrivals": {"artist_count": 3, "album_count": 13},
            "new_arrivals": {"artist_count": 2, "album_count": 12},
        },
    }


def test_postgres_root_source_totals_report_an_unpublished_scope_pending_without_counting_it(monkeypatch):
    from music_app.services import gallery_projection_postgres as projection_module
    from music_app.services import library_browse_postgres as browse_module
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
    )
    monkeypatch.setattr(
        projection_module,
        "gallery_projection_context",
        lambda _connection: {"library_id": 1},
    )

    projected_scopes = []

    def fake_projection(_connection, view_state, *, context):
        assert context == {"library_id": 1}
        scope = tuple(view_state["visible_library_categories"])
        projected_scopes.append(scope)
        if scope == ("hoard",):
            return None
        count = len(projected_scopes)
        return ([{"artist": str(index)} for index in range(count)], count + 10, False)

    monkeypatch.setattr(
        projection_module,
        "load_gallery_projection_sidebar",
        fake_projection,
    )
    # 6.5 (C, 2026-11-23): an unpublished scope is reported pending; /home-data never counts the library itself.
    for reader in ("_load_relation_alias_maps", "_read_relation_alias_maps", "_load_root_sidebar_rows",
                   "_load_missing_album_rows", "_read_missing_album_rows"):
        monkeypatch.setattr(repository, reader, lambda *_a, _reader=reader, **_k: pytest.fail(
            f"/home-data source totals ran {_reader} for an unpublished scope"))
    monkeypatch.setattr(browse_module, "_root_sidebar_sql",
                        lambda: pytest.fail("/home-data source totals counted an unpublished scope"))

    payload = repository.build_root_source_totals_payload()

    assert len(projected_scopes) == 7
    assert payload == {
        "pending_source_scopes": ["hoard"],
        "source_totals_by_scope": {
            "": {"artist_count": 0, "album_count": 0},
            "hoard|main_library": {"artist_count": 5, "album_count": 15},
            "hoard|main_library|new_arrivals": {"artist_count": 7, "album_count": 17},
            "hoard|new_arrivals": {"artist_count": 6, "album_count": 16},
            "main_library": {"artist_count": 1, "album_count": 11},
            "main_library|new_arrivals": {"artist_count": 3, "album_count": 13},
            "new_arrivals": {"artist_count": 2, "album_count": 12},
        },
    }


def test_postgres_root_sidebar_reads_one_repeatable_read_snapshot_and_rolls_it_back(
    monkeypatch, default_empty_missing_album_projection, default_empty_inventory_fingerprint,
):
    from music_app.services import library_browse_postgres as browse_module
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setattr(
        "music_app.services.library_browse_postgres._duplicate_inventory_fingerprint",
        default_empty_inventory_fingerprint,
    )

    connections = []
    read_connections = []

    class SnapshotConnection:
        info = type("Info", (), {"server_version": 180000})()

        def __init__(self):
            self.commands = []
            self.rollback_count = 0
            self.close_count = 0

        def execute(self, sql, params=None):
            self.commands.append((str(sql), dict(params or {})))
            if "to_regprocedure" in str(sql):
                return _InventoryCursor(row={"available": True})
            return _InventoryCursor()

        def rollback(self):
            self.rollback_count += 1

        def close(self):
            self.close_count += 1

    def connect(_database_url):
        connection = SnapshotConnection()
        connections.append(connection)
        return connection

    class SnapshotAlbumRatingsService:
        def load_album_ratings(self, _album_keys, *, connection=None):
            read_connections.append(connection)
            return {}

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=connect,
        album_ratings_service=SnapshotAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_missing_album_rows",
        lambda **kwargs: default_empty_missing_album_projection(repository, **kwargs),
    )

    def relation_alias_maps(*, connection):
        read_connections.append(connection)
        return {
            "alias_to_canonical": {
                "Canonical": "Canonical",
                "Alias": "Canonical",
            },
            "canonical_to_aliases": {"Canonical": ["Canonical", "Alias"]},
        }

    def support_state(*, connection):
        read_connections.append(connection)
        return {"ignored_version_keys": [], "manual_version_links": {}}

    def startup_rows(_view_state, *, connection):
        read_connections.append(connection)
        return (
            [
                {"artist_id": 10, "artist_name": "Canonical", "album_ids": [101, 102], "album_count": 2},
                {"artist_id": 20, "artist_name": "Alias", "album_ids": [102, 103], "album_count": 2},
            ],
            [
                _browse_album_row(
                    artist="Canonical",
                    album_id=101,
                    album_key="canonical-album",
                    title="Canonical Album",
                ),
            ],
        )

    monkeypatch.setattr(repository, "_load_relation_alias_maps", relation_alias_maps)
    monkeypatch.setattr(repository._inventory_repository, "load_support_state", support_state)
    monkeypatch.setattr(repository, "_load_root_startup_rows", startup_rows)

    payload = repository.build_root_sidebar_payload()

    assert len(connections) == 1
    connection = connections[0]
    assert read_connections == [connection, connection, connection, connection]
    assert connection.commands[:1] == [
        ("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY", {}),
    ]
    missing_reads = [(command, params) for command, params in connection.commands if _is_missing_album_query(command)]
    assert len(missing_reads) == 1
    assert missing_reads[0][1] == {"album_key": None}
    # Cards read stored duplicate results (FTC-TAGS-015): the snapshot never runs a
    # duplicate fingerprint, candidate, identity or source read.
    duplicate_reads = [
        command for command, _params in connection.commands
        if "transaction_timestamp() as observed_at" in command
        or command in {
            browse_module._duplicate_candidate_album_ids_for_keys_sql(),
            browse_module._duplicate_source_rows_for_album_ids_sql(),
        }
        or "files.scan_file_album as album" in command
    ]
    assert duplicate_reads == []
    assert len(connection.commands) == 3
    assert connection.rollback_count == 1
    assert connection.close_count == 1
    assert payload["artists_sidebar"] == [
        {"artist": "Canonical", "artist_display": "Canonical", "count": 3},
    ]
    assert payload["artist_count"] == 1
    assert payload["album_count"] == 3
    assert payload["gallery_page"] == {"offset": 0, "next_offset": None}


def test_postgres_root_sidebar_rolls_back_and_closes_when_snapshot_read_fails(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    class SnapshotConnection:
        def __init__(self):
            self.rollback_count = 0
            self.close_count = 0

        def execute(self, _sql, _params=None):
            return _InventoryCursor()

        def rollback(self):
            self.rollback_count += 1

        def close(self):
            self.close_count += 1

    connection = SnapshotConnection()
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {"alias_to_canonical": {}, "canonical_to_aliases": {}},
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    def fail_preview(*_args, **_kwargs):
        raise RuntimeError("startup preview read failed")

    monkeypatch.setattr(repository, "_load_root_startup_rows", fail_preview)

    with pytest.raises(RuntimeError, match="startup preview read failed"):
        repository.build_root_sidebar_payload()

    assert connection.rollback_count == 1
    assert connection.close_count == 1


def test_postgres_library_browse_omits_category_filter_for_all_visible_categories():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    captured_params: list[dict[str, object]] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {"artist_name": "Broadcast", "sort_name": "Broadcast", "album_count": 2},
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, _sql, params=None):
            if _is_missing_album_query(_sql):
                return _InventoryCursor()
            if str(_sql).startswith("SET TRANSACTION"):
                return FakeCursor()
            captured_params.append(dict(params or {}))
            if "incremental_membership" in str(_sql):
                # No gallery projection state row: the sidebar is counted live, which is the query under test.
                return type("NoRows", (), {"fetchall": lambda _self: []})()
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda database_url: FakeConnection(),
    )

    payload = repository.build_root_sidebar_payload()

    assert payload["visible_library_categories"] == ["main_library", "hoard", "new_arrivals"]
    # The gallery-projection context lookup (REC-007) runs first with no parameters and finds no projection.
    assert [params for params in captured_params if "category_count" in params] == [
        {"category_count": 0, "visible_categories": []},
    ]


@pytest.mark.parametrize("all_artists", [False, True])
def test_postgres_library_browse_builds_root_album_browse_payload_from_rows(all_artists, monkeypatch):
    _store_holds_loader_rows(monkeypatch)
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    def reject_unrequested_settings_work(_repository):
        pytest.fail("Browsing must not queue full-library settings work")

    monkeypatch.setattr(
        PostgresLibraryBrowseRepository,
        "queue_settings_projection_prewarm",
        reject_unrequested_settings_work,
    )

    executed: list[object] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                        "root_provenance": {
                            "primary_category": "main_library",
                            "categories": ["main_library", "new_arrivals"],
                        },
                    },
                    "track_count": 2,
                    "total_duration_seconds": 316,
                },
                {
                    "artist_id": 11,
                    "artist_name": "Stereolab",
                    "artist_sort_name": "Stereolab",
                    "album_id": 102,
                    "album_key": "stereolab-dots-and-loops",
                    "album_title": "Dots and Loops",
                    "album_release_year": 1997,
                    "album_cover_path": None,
                    "album_metadata": {"album_artist": "Stereolab", "artists": ["Stereolab"]},
                    "track_count": 1,
                    "total_duration_seconds": 319,
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )
    payload = repository.build_root_album_browse_payload(
        query_params={"all_artists": "1" if all_artists else "0",
            "surface": "albums",
            "gallery_display": "list",
            "gallery_scale_percent": "125",
            "category": ["main_library", "new_arrivals"],
        },
    )

    assert payload["surface"]["active"] == "albums"
    assert payload["shell_layout"]["slots"]["main_content"]["surface_ref"] == "albums"
    assert payload["query"] == ""
    assert payload["selected_artist"] == ""
    assert payload["album_count"] == 2
    assert payload["artist_count"] == 2
    assert payload["payload_tier"] == "full"
    assert payload["persistence_backend"] == "postgres"
    assert payload["persistence_seam"] == "library_browse"
    assert payload["view_data_source"] == "postgres_library_browse"
    assert payload["gallery_display_mode"] == "list"
    assert payload["gallery_scale_percent"] == 125
    assert payload["visible_library_categories"] == ["main_library", "new_arrivals"]
    assert payload["family_artist_groups"] == []
    assert payload["related_artists"] == []
    assert payload["artist_family_filters"] == []
    assert payload["related_filter_artists"] == []
    assert payload["primary_filter_active"] is False
    assert payload["all_artists_active"] is all_artists
    assert payload["listen_through_scope_candidates"] == {}
    assert payload["ignored_version_keys"] == []
    assert payload["manual_version_links"] == {}
    assert payload["non_album_tracks"] == []
    assert payload["non_album_exception_values"] == [
        "Custom Collection", "Interview", "Non-album rarity",
    ]
    assert payload["viewer_opinion_preferences"]["preference_scope"] == "viewer_scoped"
    assert payload["popularity_browse"]["read_seam"]["source_kind"] == "lastfm_popularity_projection"
    assert [item["artist"] for item in payload["artists_sidebar"]] == ["Broadcast", "Stereolab"]
    assert [item["count"] for item in payload["artists_sidebar"]] == [1, 1]
    assert [group["artist"] for group in payload["artist_groups"]] == ["Broadcast", "Stereolab"]
    assert payload["primary_artist_groups"] == []
    broadcast_album = payload["artist_groups"][0]["albums"][0]
    assert broadcast_album["name"] == "Tender Buttons"
    assert broadcast_album["track_count_preview"] == 2
    assert broadcast_album["total_duration_display"] == "5m 16s"
    assert broadcast_album["preview_only"] is True
    assert "album_ref" not in broadcast_album
    assert "artists" not in broadcast_album
    assert "release_date" not in broadcast_album
    assert broadcast_album["edition"] is None
    assert broadcast_album["root_provenance"] == {
        "primary_category": "main_library",
        "categories": ["main_library", "new_arrivals"],
    }
    assert "total_duration_seconds" not in broadcast_album
    assert "tracks" not in broadcast_album
    assert "open_directory_ref" not in broadcast_album
    assert payload["artist_groups"][0]["sections"] == []

    assert executed[1] == {
        "category_count": 2,
        "visible_categories": ["main_library", "new_arrivals"],
    }
    sql = str(executed[0])
    compact_sql = " ".join(sql.split())
    assert "library.local_artists" in sql
    assert "library.local_albums" in sql
    assert "library.local_tracks" in sql
    assert "count(distinct eligible_album_tracks.track_id)::integer as track_count" in sql
    assert "coalesce(sum(eligible_album_tracks.duration_seconds), 0)::integer as total_duration_seconds" in sql
    assert "array_remove( array_agg(distinct" not in compact_sql
    assert "library.local_tracks.title as track_title" not in sql
    assert "root_provenance,primary_category" in sql
    assert "root_provenance,categories" in sql
    assert "library.libraries" in sql


def test_postgres_root_album_browse_payload_applies_category_filter_params(monkeypatch):
    _store_holds_loader_rows(monkeypatch)
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    captured_params: list[dict[str, object]] = []

    class FakeCursor:
        def fetchall(self):
            return []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, _sql, params=None):
            if _is_missing_album_query(_sql):
                return _InventoryCursor()
            captured_params.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_root_album_browse_payload(query_params={"category": ["hoard"]})

    assert payload["album_count"] == 0
    assert payload["artist_count"] == 0
    assert payload["artist_groups"] == []
    assert payload["artists_sidebar"] == []
    assert captured_params == [{"category_count": 1, "visible_categories": ["hoard"]}]


def test_postgres_root_album_browse_groups_featured_artist_rows_by_identity_but_keeps_album_credit_text(monkeypatch):
    _store_holds_loader_rows(monkeypatch)
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed: list[object] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 40,
                    "artist_name": "guest singer",
                    "artist_sort_name": "Guest Singer",
                    "album_id": 401,
                    "album_key": "soundtrack-one",
                    "album_title": "Soundtrack One",
                    "album_release_year": 2002,
                    "album_cover_path": None,
                    "album_metadata": {
                        "album_artist": "Various Artists",
                        "artists": ["Various Artists", "Guest Singer"],
                    },
                    "track_count": 1,
                    "total_duration_seconds": 180,
                },
                {
                    "artist_id": 40,
                    "artist_name": "Guest Singer",
                    "artist_sort_name": "Guest Singer",
                    "album_id": 402,
                    "album_key": "soundtrack-two",
                    "album_title": "Soundtrack Two",
                    "album_release_year": 2004,
                    "album_cover_path": None,
                    "album_metadata": {
                        "album_artist": "Original Cast",
                        "artists": ["Original Cast", "Guest Singer"],
                    },
                    "track_count": 1,
                    "total_duration_seconds": 200,
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_root_album_browse_payload(query_params={"surface": "albums"})

    assert [group["artist"] for group in payload["artist_groups"]] == ["Guest Singer"]
    assert [album["album_artist"] for album in payload["artist_groups"][0]["albums"]] == [
        "Various Artists",
        "Original Cast",
    ]
    compact_sql = " ".join(str(executed[0]).split())
    assert "library.local_album_featured_artists.artist_id = library.local_artists.id" in compact_sql


def test_postgres_root_album_browse_payload_can_omit_sidebar(monkeypatch):
    _store_holds_loader_rows(monkeypatch)
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {"album_artist": "Broadcast", "artists": ["Broadcast"]},
                    "track_count": 2,
                    "total_duration_seconds": 316,
                    "open_directory_paths": [r"D:\Music\Broadcast\Tender Buttons"],
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, _sql, _params=None):
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_root_album_browse_payload(
        query_params={
            "surface": "albums",
            "omit_sidebar": "1",
        },
    )

    assert payload["album_count"] == 1
    assert payload["artist_count"] == 1
    assert [group["artist"] for group in payload["artist_groups"]] == ["Broadcast"]
    assert "artists_sidebar" not in payload


def test_postgres_library_browse_builds_selected_artist_payload_from_direct_membership_rows(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    def reject_unrequested_settings_work(_repository):
        pytest.fail("Browsing must not queue full-library settings work")

    monkeypatch.setattr(
        PostgresLibraryBrowseRepository,
        "queue_settings_projection_prewarm",
        reject_unrequested_settings_work,
    )

    _stub_windows_media_root(monkeypatch)
    executed: list[object] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                        "release_date": "2005-09-19",
                        "edition": "Warp",
                        "root_provenance": {
                            "primary_category": "main_library",
                            "categories": ["main_library"],
                        },
                    },
                    "track_id": 1001,
                    "track_key": "broadcast-tender-buttons-01",
                    "track_title": "I Found the F",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 145,
                    "file_private_path": r"D:\Music\Broadcast\Tender Buttons\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
                {
                    "artist_id": 10,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                        "release_date": "2005-09-19",
                        "edition": "Warp",
                        "root_provenance": {
                            "primary_category": "main_library",
                            "categories": ["main_library"],
                        },
                    },
                    "track_id": 1002,
                    "track_key": "broadcast-tender-buttons-02",
                    "track_title": "Black Cat",
                    "disc_number": 1,
                    "track_number": 2,
                    "duration_seconds": 171,
                    "file_private_path": r"D:\Music\Broadcast\Tender Buttons\02.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
                {
                    "artist_id": 10,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 102,
                    "album_key": "broadcast-noise-made-by-people",
                    "album_title": "The Noise Made by People",
                    "album_release_year": 2000,
                    "album_cover_path": None,
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                        "root_provenance": {
                            "primary_category": "main_library",
                            "categories": ["main_library"],
                        },
                    },
                    "track_id": 1003,
                    "track_key": "broadcast-noise-01",
                    "track_title": "Long Was the Year",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 215,
                    "file_private_path": r"D:\Music\Broadcast\Noise\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "MUSIC_DIR": r"D:\Music",
        },
        connect=lambda _database_url: FakeConnection(),
    )
    monkeypatch.setattr(
        repository,
        "_load_non_album_entries",
        lambda *, include_library_wide=False, **_kwargs: (
            ([], [{
                "path": r"D:\Music\Other Artist\Loose\01.flac",
                "artist": "Other Artist",
                "album_artist": "Other Artist",
                "album": "",
                "title": "Library-wide loose track",
                "track_number": 1,
                "duration_seconds": 90,
                "library_root_category": "main_library",
                "exception_type": "Custom Collection",
                "custom_collection_name": "Road trip",
            }])
            if include_library_wide
            else []
        ),
    )

    payload = repository.build_selected_artist_payload(
        query_params={
            "artist": "broadcast",
            "surface": "albums",
            "gallery_display": "list",
            "gallery_scale_percent": "125",
            "category": ["main_library"],
            "include_library_wide_non_album": "1",
        },
    )

    assert payload["selected_artist"] == "Broadcast"
    assert payload["album_count"] == 2
    assert payload["artist_count"] == 1
    assert payload["query"] == ""
    assert payload["payload_tier"] == "full"
    assert payload["persistence_backend"] == "postgres"
    assert payload["persistence_seam"] == "library_browse"
    assert payload["view_data_source"] == "postgres_library_browse"
    assert payload["gallery_display_mode"] == "list"
    assert payload["gallery_scale_percent"] == 125
    assert payload["visible_library_categories"] == ["main_library"]
    assert payload["related_artists"] == []
    assert payload["artist_family_filters"] == [{
        "family_tag_ref": "artist-family:broadcast",
        "display_name": "Broadcast",
        "variation_names": ["Broadcast"],
        "is_selected_artist": True,
    }]
    assert payload["related_filter_artists"] == []
    assert payload["primary_filter_active"] is False
    assert payload["family_artist_groups"] == []
    assert payload["non_album_tracks"] == []
    assert payload["library_non_album_tracks"][0]["title"] == "Library-wide loose track"
    assert payload["library_non_album_tracks"][0]["custom_collection_name"] == "Road trip"
    assert payload["listen_through_scope_candidates"]["artist"]["artist_ref"] == "Broadcast"
    assert payload["listen_through_scope_candidates"]["artist_family"]["selected_artist_ref"] == "Broadcast"
    assert payload["playback_context"] == {
        "kind": "artist_page",
        "end_behavior": "stop",
        "ordered_album_refs": [
            "broadcast-noise-made-by-people",
            "broadcast-tender-buttons",
        ],
        "albums": [
            {"album_ref": "broadcast-noise-made-by-people", "can_play": True},
            {"album_ref": "broadcast-tender-buttons", "can_play": True},
        ],
    }
    assert payload["artist_page"]["gallery_payload"]["artist_ref"] == "Broadcast"
    assert payload["artist_page"]["gallery_payload"]["artist_groups_field"] == "artist_groups"
    assert payload["artist_page"]["gallery_payload"]["playback_context_field"] == "playback_context"
    assert payload["artist_page"]["gallery_payload"]["listen_through_scope_candidates_field"] == (
        "listen_through_scope_candidates"
    )

    assert len(payload["artist_groups"]) == 1
    assert payload["primary_artist_groups"] == payload["artist_groups"]
    group = payload["artist_groups"][0]
    assert group["artist"] == "Broadcast"
    assert group["artist_display"] == "Broadcast"
    assert [album["name"] for album in group["albums"]] == [
        "The Noise Made by People",
        "Tender Buttons",
    ]
    first_album = group["albums"][0]
    assert first_album["key"] == "broadcast-noise-made-by-people"
    assert first_album["album_ref"] == "broadcast-noise-made-by-people"
    assert first_album["album_artist"] == "Broadcast"
    assert first_album["artists"] == ["Broadcast"]
    assert first_album["year"] == 2000
    assert first_album["root_provenance"]["primary_category"] == "main_library"
    assert first_album["library_root_id"] == 1
    assert first_album["library_root_category"] == "main_library"
    assert first_album["track_count_preview"] == 1
    assert first_album["total_duration_seconds"] == 215
    assert first_album["total_duration_display"] == "3m 35s"
    assert first_album["preview_only"] is False
    assert first_album["tracks"] == [
        {
            "key": "broadcast-noise-01",
                "track_ref": "broadcast-noise-01",
                "cue_segment_ref": None,
                "source_kind": None,
                "title": "Long Was the Year",
                "artist": "Broadcast",
                "album_artist": "Broadcast",
                "album": "The Noise Made by People",
                "secondary_credit": "",
                "genre": "",
                "year": 2000,
                "cover_path": None,
                "cover_revision": None,
                "disc_number": 1,
                "disc_number_raw": None,
            "total_discs": None,
            "disc_subtitle": None,
            "album_type": None,
            "track_number": 1,
            "duration_seconds": 215,
            "duration_display": "3m 35s",
            "sample_rate": None,
                "path": r"D:\Music\Broadcast\Noise\01.flac",
                "track_scrobble_count": 0,
                "track_preference_overlay": {"rating": None, "love_tier": None},
                "is_problematic": False,
            }
        ]
    # The folder is named by a track in it and how far up it is; the boundary sends a reference.
    assert first_album["open_directory_ref"] == [r"D:\Music\Broadcast\Noise\01.flac::0"]

    selected_query_index = next(
        index
        for index, value in enumerate(executed)
        if isinstance(value, dict) and "artist_keys" in value
    )
    assert executed[selected_query_index] == {
        "artist_keys": ["broadcast"],
        "category_count": 1,
        "visible_categories": ["main_library"],
    }
    sql = str(executed[selected_query_index - 1])
    assert "library.local_artists" in sql
    assert "library.local_albums" in sql
    assert "library.local_album_featured_artists" in sql
    assert "library.local_tracks" in sql
    assert "library.local_track_files" in sql
    assert "lower(library.local_artists.name)" not in sql
    assert "root_provenance,primary_category" in sql
    stale_predicate = "library.local_track_files.scan_cache_stale is false"
    assert sql.count(stale_predicate) == 1
    assert "metadata #>> '{scan_cache,stale}'" not in sql
    compact_sql = " ".join(sql.split())
    assert (
        "join library.local_track_files on library.local_track_files.track_id = library.local_tracks.id "
        f"and {stale_predicate}"
    ) in compact_sql
    assert "left join library.local_tracks" not in compact_sql
    # CUE logical tracks have no file row, so files are left-joined; the WHERE guard still drops
    # tracks whose only file is stale.
    assert "or ( library.local_track_files.id is not null" in compact_sql


def test_postgres_selected_artist_payload_uses_featured_artist_identity_but_keeps_album_artist_credit():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed: list[object] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Folder Artist",
                    "artist_sort_name": "Folder Artist",
                    "album_id": 101,
                    "album_key": "compilation-one",
                    "album_title": "Compilation One",
                    "album_release_year": 2024,
                    "album_cover_path": None,
                    "album_metadata": {
                        "album_artist": "Various Artists",
                        "artists": ["Folder Artist"],
                    },
                    "track_id": 1001,
                    "track_key": "compilation-one-01",
                    "track_title": "Shared Track",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 61,
                    "file_private_path": r"D:\Music\Compilations\Compilation One\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "Folder Artist", "surface": "albums"},
    )

    assert payload["selected_artist"] == "Folder Artist"
    assert payload["artist_groups"][0]["artist"] == "Folder Artist"
    assert payload["artist_groups"][0]["albums"][0]["album_artist"] == "Various Artists"
    selected_query_index = next(
        index
        for index, value in enumerate(executed)
        if isinstance(value, dict) and "artist_keys" in value
    )
    assert executed[selected_query_index]["artist_keys"] == ["folder artist"]
    compact_sql = " ".join(str(executed[selected_query_index - 1]).split())
    assert "library.local_album_featured_artists.artist_id = target_artists.id" in compact_sql
    assert "where library.local_artists.artist_key = any(%(artist_keys)s::text[])" in compact_sql
    assert "lower(library.local_artists.name)" not in compact_sql


def test_postgres_selected_artist_expands_persisted_alias_projection_and_preserves_raw_credits(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    alias_maps = {
        "alias_to_canonical": {
            "Morse Portnoy George": "Morse Portnoy George",
            "Morse, Portnoy & George": "Morse Portnoy George",
        },
        "canonical_to_aliases": {
            "Morse Portnoy George": [
                "Morse Portnoy George",
                "Morse, Portnoy & George",
            ],
        },
    }
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: alias_maps)
    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {"loaded": True, "family_artists": []},
    )
    received_scopes = []

    def load_rows(selected_artists, _view_state, **_kwargs):
        received_scopes.append(list(selected_artists))
        return [
            {
                "artist_id": 10,
                "artist_name": "Morse Portnoy George",
                "artist_sort_name": "Morse Portnoy George",
                "album_id": 101,
                "album_key": "cover-to-cover",
                "album_title": "Cover to Cover",
                "album_release_year": 2006,
                "album_cover_path": None,
                "album_metadata": {
                    "album_artist": "Morse Portnoy George",
                    "artists": ["Morse Portnoy George"],
                },
                "track_id": 1001,
                "track_key": "cover-to-cover-01",
                "track_title": "First Cover",
                "disc_number": 1,
                "track_number": 1,
                "duration_seconds": 180,
                "file_private_path": r"D:\Music\Morse Portnoy George\Cover to Cover\01.flac",
                "file_library_root_id": 1,
                "file_library_root_category": "main_library",
                "file_entry": {},
            },
            {
                "artist_id": 20,
                "artist_name": "Morse, Portnoy & George",
                "artist_sort_name": "Morse, Portnoy & George",
                "album_id": 202,
                "album_key": "cover-2-cover",
                "album_title": "Cover 2 Cover",
                "album_release_year": 2012,
                "album_cover_path": None,
                "album_metadata": {
                    "album_artist": "Morse, Portnoy & George",
                    "artists": ["Morse, Portnoy & George"],
                },
                "track_id": 2001,
                "track_key": "cover-2-cover-01",
                "track_title": "Second Cover",
                "disc_number": 1,
                "track_number": 1,
                "duration_seconds": 181,
                "file_private_path": r"D:\Music\Morse, Portnoy & George\Cover 2 Cover\01.flac",
                "file_library_root_id": 1,
                "file_library_root_category": "main_library",
                "file_entry": {},
            },
        ]

    monkeypatch.setattr(repository, "_load_selected_artist_rows", load_rows)

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "morse, portnoy & george", "surface": "albums"},
    )

    assert received_scopes == [["Morse Portnoy George", "Morse, Portnoy & George"]]
    assert payload["selected_artist"] == "Morse Portnoy George"
    assert [album["name"] for album in payload["artist_groups"][0]["albums"]] == [
        "Cover to Cover",
        "Cover 2 Cover",
    ]
    assert [album["album_artist"] for album in payload["artist_groups"][0]["albums"]] == [
        "Morse Portnoy George",
        "Morse, Portnoy & George",
    ]


@pytest.mark.parametrize("album_count", [1, 60])
def test_selected_artist_gallery_summary_avoids_track_rows_and_preserves_playback(monkeypatch, album_count):
    import json
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: {
        "alias_to_canonical": {"Broadcast": "Broadcast"},
        "canonical_to_aliases": {"Broadcast": ["Broadcast"]},
    })
    monkeypatch.setattr(
        artist_family_postgres, "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {"loaded": True, "family_artists": []},
    )
    monkeypatch.setattr(
        repository, "_load_selected_artist_rows",
        lambda *_args, **_kwargs: pytest.fail("gallery navigation loaded full track rows"),
    )
    rows = [{
        "artist_id": 10, "artist_name": "Broadcast", "album_id": 101 + index,
        "album_key": f"broadcast-tender-buttons-{index:03d}", "album_title": "Tender Buttons",
        "album_release_year": 2005, "album_cover_path": "covers/tender.jpg",
        "album_metadata": {"album_artist": "Broadcast", "artists": ["Broadcast"]},
        "track_count": 14, "total_duration_seconds": 2520,
    } for index in range(album_count)]
    monkeypatch.setattr(repository, "_load_selected_artist_preview_rows", lambda *_args, **_kwargs: rows)

    payload = repository.build_selected_artist_payload(query_params={
        "artist": "Broadcast", "payload_tier": "gallery_summary", "omit_sidebar": "1",
    })

    group = payload["primary_artist_groups"][0]
    assert payload["payload_tier"] == "full"
    album = group["albums"][0]
    assert len(group["albums"]) == album_count
    assert album["key"] == "broadcast-tender-buttons-000"
    assert album["preview_only"] is True
    assert album["track_count_preview"] == 14
    assert album["total_duration_display"] == "42m 00s"
    assert "tracks" not in album
    assert [section["section_ref"] for section in group["sections"]] == ["unclassified"]
    assert group["sections"][0]["albums"] == group["albums"]
    assert payload["playback_context"] == {
        "kind": "artist_page", "end_behavior": "stop",
        "ordered_album_refs": [row["album_key"] for row in rows],
        "albums": [{"album_ref": row["album_key"], "can_play": True} for row in rows],
    }
    assert len(json.dumps(payload).encode("utf-8")) < 500_000


@pytest.mark.parametrize("query_params", [
    {"artist": "Alias", "q": "Alias"},
    {"artist": "Alias", "payload_tier": "gallery_summary"},
])
def test_postgres_selected_artist_preview_expands_aliases_in_one_query(monkeypatch, query_params):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
    )
    alias_maps = {
        "alias_to_canonical": {"Alias": "Canonical", "Canonical": "Canonical"},
        "canonical_to_aliases": {"Canonical": ["Canonical", "Alias"]},
    }
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: alias_maps)
    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {"loaded": True, "family_artists": []},
    )
    scopes = []
    monkeypatch.setattr(
        repository,
        "_load_selected_artist_preview_rows",
        lambda artists, _state, **_kwargs: scopes.append(list(artists)) or [],
    )
    monkeypatch.setattr(
        repository,
        "_load_selected_artist_rows",
        lambda *_args, **_kwargs: pytest.fail("preview request used the full selected-artist query"),
    )
    monkeypatch.setattr(repository, "_load_search_rows", lambda *_args, **_kwargs: [])

    repository.build_selected_artist_payload(query_params=query_params)

    assert scopes == [["Canonical", "Alias"]]


def test_postgres_exact_alias_search_delegates_with_one_projection_load(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
    )
    alias_maps = {
        "alias_to_canonical": {"Alias": "Canonical"},
        "canonical_to_aliases": {"Canonical": ["Canonical", "Alias"]},
        "projection_stale_reason": "",
    }
    projection_loads = []
    delegated = []
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: projection_loads.append(True) or alias_maps,
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda *_args, **_kwargs: pytest.fail("persisted exact alias fell through to SQL exact matching"),
    )
    monkeypatch.setattr(
        repository,
        "build_selected_artist_payload",
        lambda **kwargs: delegated.append(kwargs) or {
            "primary_artist_groups": [],
            "family_artist_groups": [],
        },
    )

    repository.build_search_payload(query_params={"q": "alias", "omit_sidebar": "1"})

    assert projection_loads == [True]
    assert delegated[0]["query_params"]["artist"] == "Canonical"
    assert delegated[0]["_relation_alias_maps"] == alias_maps
    assert isinstance(delegated[0]["_connection"], _NoopSearchSnapshotConnection)


@pytest.mark.parametrize(
    ("visible_rows", "expected_selected_artist", "expected_delegations"),
    [
        (
            [
                _browse_album_row(
                    artist="Current Canonical",
                    album_id=101,
                    album_key="current-canonical::visible-album",
                    title="Visible Album",
                )
            ],
            "Current Canonical",
            1,
        ),
        ([], "", 0),
    ],
    ids=["projected-artist-visible", "projected-artist-not-visible"],
)
def test_current_projected_exact_artist_uses_category_filtered_search_rows_without_exact_sql(
    monkeypatch,
    visible_rows,
    expected_selected_artist,
    expected_delegations,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    connection = _NoopSearchSnapshotConnection()
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    alias_maps = {
        "alias_to_canonical": {"Alias": "Current Canonical"},
        "canonical_to_aliases": {
            "Current Canonical": ["Current Canonical", "Alias"],
        },
        "projection_stale_reason": "",
    }
    search_loads = []
    delegated = []
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: alias_maps)
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda *_args, **_kwargs: pytest.fail(
            "current relation projection must not run redundant exact-artist SQL"
        ),
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: search_loads.append(_kwargs)
        or _partitioned_search_rows(visible_rows),
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    monkeypatch.setattr(repository, "queue_settings_projection_prewarm", lambda: None)
    monkeypatch.setattr(
        repository,
        "build_selected_artist_payload",
        lambda **kwargs: delegated.append(kwargs)
        or {
            "selected_artist": str(kwargs["query_params"]["artist"]),
            "primary_artist_groups": [],
            "family_artist_groups": [],
        },
    )

    payload = repository.build_search_payload(
        query_params={"q": "Alias", "category": ["hoard"]},
        library_state={
            "relation_projection_ready": True,
            "relation_views": {
                "alias_to_canonical": {"Alias": "Current Canonical"},
                "canonical_to_aliases": {
                    "Current Canonical": ["Current Canonical", "Alias"],
                },
            },
        },
    )

    assert len(search_loads) == 1
    assert payload["selected_artist"] == expected_selected_artist
    assert len(delegated) == expected_delegations


def _assert_search_reloads_snapshot_when_ready_runtime_relation_maps_are_stale(
    monkeypatch,
    *,
    payload_tier=None,
):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    connection = _NoopSearchSnapshotConnection()
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    current_maps = {
        "alias_to_canonical": {
            "Alias": "Current Canonical",
            "Current Canonical": "Current Canonical",
            "Current Sibling": "Current Sibling",
        },
        "canonical_to_aliases": {
            "Current Canonical": ["Current Canonical", "Alias"],
            "Current Sibling": ["Current Sibling"],
        },
        "projection_stale_reason": "",
    }
    primary_row = _browse_album_row(
        artist="Current Canonical",
        album_id=101,
        album_key="current-canonical::current-album",
        title="Current Album",
    )
    family_row = _browse_album_row(
        artist="Current Sibling",
        album_id=102,
        album_key="current-sibling::sibling-album",
        title="Sibling Album",
    )
    projection_loads = []
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda *, connection=None: projection_loads.append(connection) or current_maps,
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda *_args, **_kwargs: "Current Canonical",
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: _partitioned_search_rows([primary_row]),
    )
    monkeypatch.setattr(
        repository,
        "_load_selected_artist_preview_rows",
        lambda *_args, **_kwargs: (
            [primary_row]
            if payload_tier == "search_preview"
            else pytest.fail("exact search discarded its current snapshot preview rows")
        ),
    )
    monkeypatch.setattr(
        repository,
        "_load_artist_preview_rows",
        lambda artists, *_args, **_kwargs: (
            [family_row] if artists == ["Current Sibling"] else []
        ),
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    prewarm_requests = []
    monkeypatch.setattr(
        repository,
        "queue_settings_projection_prewarm",
        lambda: prewarm_requests.append(True),
    )
    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {
            "loaded": True,
            "family_artists": ["Current Sibling"],
            "alias_to_canonical": current_maps["alias_to_canonical"],
            "canonical_to_aliases": current_maps["canonical_to_aliases"],
        },
    )

    query_params = {"q": "Alias"}
    if payload_tier is not None:
        query_params["payload_tier"] = payload_tier

    payload = repository.build_search_payload(
        query_params=query_params,
        library_state={
            "relation_projection_ready": True,
            "relation_views": {
                "alias_to_canonical": {"Alias": "Old Canonical"},
                "canonical_to_aliases": {
                    "Old Canonical": ["Old Canonical", "Alias"],
                },
            },
        },
    )

    assert projection_loads == [connection]
    assert payload["selected_artist"] == "Current Canonical"
    assert prewarm_requests == []
    expected_artists = ["Current Canonical", "Current Sibling"]
    assert [group["artist"] for group in payload["artist_groups"]] == expected_artists
    assert "Old Canonical" not in json.dumps(payload)


def test_search_reloads_snapshot_when_ready_runtime_relation_maps_are_stale(monkeypatch):
    _assert_search_reloads_snapshot_when_ready_runtime_relation_maps_are_stale(
        monkeypatch,
    )


def test_search_preview_reloads_snapshot_when_ready_runtime_relation_maps_are_stale(
    monkeypatch,
):
    _assert_search_reloads_snapshot_when_ready_runtime_relation_maps_are_stale(
        monkeypatch,
        payload_tier="search_preview",
    )


def test_stale_projected_exact_alias_waits_for_current_projection(monkeypatch):
    from music_app.services.library_browse_postgres import SearchProjectionPending
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    connection = _NoopSearchSnapshotConnection()
    exact_calls = []
    delegated = []
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda *, connection=None: {
            "alias_to_canonical": {"Alias": "Stale Canonical"},
            "canonical_to_aliases": {
                "Stale Canonical": ["Stale Canonical", "Alias"],
            },
            "projection_stale_reason": "source_fingerprint_changed",
        },
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda query, _state, *, connection=None: (
            exact_calls.append((query, connection)) or "Current Canonical"
        ),
    )
    monkeypatch.setattr(
        repository,
        "build_selected_artist_payload",
        lambda **kwargs: delegated.append(kwargs) or {
            "selected_artist": str(kwargs["query_params"]["artist"]),
            "primary_artist_groups": [],
            "family_artist_groups": [],
        },
    )

    with pytest.raises(SearchProjectionPending):
        repository.build_search_payload(query_params={"q": "Alias", "omit_sidebar": "1"})

    assert exact_calls == []
    assert delegated == []


def test_structurally_complete_rebuilding_projection_keeps_exact_search_available(
    monkeypatch,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    connection = _NoopSearchSnapshotConnection()
    exact_calls = []
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda *, connection=None: {
            "alias_to_canonical": {"Unrelated Alias": "Unrelated Artist"},
            "canonical_to_aliases": {
                "Unrelated Artist": ["Unrelated Artist", "Unrelated Alias"],
            },
            "projection_stale_reason": "projection_not_ready",
            "projection_structure_complete": True,
        },
    )
    monkeypatch.setattr(
        repository,
        "_artist_search_projection_is_authoritative",
        lambda **_kwargs: False,
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda query, _state, *, connection=None: (
            exact_calls.append((query, connection)) or "Overhead"
        ),
    )
    monkeypatch.setattr(
        repository,
        "build_selected_artist_payload",
        lambda **kwargs: {
            "selected_artist": str(kwargs["query_params"]["artist"]),
            "primary_artist_groups": [],
            "family_artist_groups": [],
        },
    )

    payload = repository.build_search_payload(
        query_params={"q": "Overhead", "omit_sidebar": "1"},
    )

    assert payload["selected_artist"] == "Overhead"
    assert exact_calls == [("Overhead", connection)]


def test_missing_projection_during_runtime_rebuild_keeps_current_exact_search_available(
    monkeypatch,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    connection = _NoopSearchSnapshotConnection()
    exact_calls = []
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda *, connection=None: {
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
            "projection_stale_reason": "incomplete_projection",
            "projection_structure_complete": False,
            "projection_snapshot_missing": True,
        },
    )
    monkeypatch.setattr(
        repository,
        "_artist_search_projection_is_authoritative",
        lambda **_kwargs: False,
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda query, _state, *, connection=None: (
            exact_calls.append((query, connection)) or "Ovderhead"
        ),
    )
    monkeypatch.setattr(
        repository,
        "build_selected_artist_payload",
        lambda **kwargs: {
            "selected_artist": str(kwargs["query_params"]["artist"]),
            "primary_artist_groups": [],
            "family_artist_groups": [],
        },
    )

    payload = repository.build_search_payload(
        query_params={"q": "Ovderhead", "omit_sidebar": "1"},
        library_state={
            "relation_projection_ready": False,
            "relation_projection_rebuild_reason": "not_checked",
        },
    )

    assert payload["selected_artist"] == "Ovderhead"
    assert exact_calls == [("Ovderhead", connection)]


@pytest.mark.parametrize("snapshot_missing", [True, False], ids=["no-marker", "scan-stale-marker"])
@pytest.mark.parametrize("relation_projection_ready", [False, True, None], ids=["runtime-building", "ready", "no-state"])
def test_partial_search_without_servable_relations_searches_the_inventory_while_the_runtime_owner_builds_them(
    monkeypatch, snapshot_missing, relation_projection_ready,
):
    """FTC-RELATIONS-RETRY-001 (candidate #251, PR Gates 47718887378): with no relations to serve while start-up
    readiness or its retry builds them, an album search answered 503 search_projection_pending once a second
    for 13-17 s, through the retry's 10 s backoff and its build. It now searches the inventory ungrouped, as root
    browse shows it then; without a runtime owner building them it still waits."""
    from music_app.services import library_browse_postgres as browse

    connection = _NoopSearchSnapshotConnection()
    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda *, connection=None: {
        "alias_to_canonical": {},
        "canonical_to_aliases": {},
        "projection_stale_reason": "missing_projection",
        "projection_structure_complete": False,
        "projection_snapshot_missing": snapshot_missing,
    })
    monkeypatch.setattr(repository, "_artist_search_projection_is_authoritative", lambda **_kwargs: False)
    monkeypatch.setattr(repository, "_load_exact_artist_match", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(repository, "_load_live_relation_alias_maps", lambda **_: pytest.fail(
        "Search must never rebuild global relationships"))
    search_calls = []
    monkeypatch.setattr(repository, "_load_search_rows", lambda query, _state, **kwargs: search_calls.append(
        (query, dict(kwargs["alias_to_canonical"]), dict(kwargs["canonical_to_aliases"]))) or [])
    library_state = (
        None if relation_projection_ready is None
        else {"relation_projection_ready": relation_projection_ready,
              "relation_projection_rebuild_reason": "startup_rebuild_retrying"}
    )

    if relation_projection_ready is not False:
        with pytest.raises(browse.SearchProjectionPending):
            repository.build_search_payload(query_params={"q": "Two Track", "omit_sidebar": "1"},
                                            library_state=library_state)
        assert search_calls == []
        return
    payload = repository.build_search_payload(query_params={"q": "Two Track", "omit_sidebar": "1"},
                                              library_state=library_state)

    assert search_calls == [("Two Track", {}, {})]
    assert payload.get("selected_artist") in (None, "")


@pytest.mark.parametrize(
    "stale_reason", ["source_fingerprint_changed", "projection_not_ready"]
)
@pytest.mark.parametrize("query,all_artists", [("Alias", False), ("Partial", False), ("Partial", True)])
def test_stale_search_requires_background_recovery_without_live_alias_build(monkeypatch, stale_reason, query, all_artists):
    from music_app.services import library_browse_postgres as browse
    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _: _NoopSearchSnapshotConnection(),
    )
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_: {
        "alias_to_canonical": {"Alias": "Saved canonical"},
        "canonical_to_aliases": {"Saved canonical": ["Alias"]},
        "projection_stale_reason": stale_reason,
    })
    monkeypatch.setattr(repository, "_artist_search_projection_is_authoritative", lambda **_: False)
    monkeypatch.setattr(repository, "_load_exact_artist_match", lambda *a, **k: "Alias" if query == "Alias" else "")
    monkeypatch.setattr(repository, "_load_live_relation_alias_maps", lambda **_: pytest.fail(
        "Search must never rebuild global relationships"))
    monkeypatch.setattr(repository, "_load_search_rows", lambda *args, **kwargs: pytest.fail(
        "Search must not return partial relationships while recovery is pending"))
    with pytest.raises(browse.SearchProjectionPending):
        repository.build_search_payload(query_params={"q": query, "omit_sidebar": "1", "all_artists": "1" if all_artists else "0"})


def _pending_family_browse(monkeypatch, artist_count: int):
    """Browse over a relation projection a watcher event marked stale.

    The last published projection knows two families; since it was built the
    watcher found "Kipelov Live", renamed "Ария" to "Aria Band", and deleted the
    only album of "Kipelov Band". Filler artists scale the library.
    """
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services import library_browse_postgres as browse
    from music_app.services import relation_projection_builder as builder
    from music_app.services import relation_projection_postgres as relation_projection
    from tests.py.bounded_interactions import CountingConnection, OperationCounts

    counts = OperationCounts()
    fillers = [f"Filler Artist {index:05d}" for index in range(artist_count)]
    alias_to_canonical = {
        "Кипелов": "Кипелов",
        "Kipelov": "Кипелов",
        "Kipelov Band": "Кипелов",
        "Ария": "Ария",
        "Aria": "Ария",
        **{name: name for name in fillers},
    }
    canonical_to_aliases: dict[str, list[str]] = {}
    for alias, canonical in alias_to_canonical.items():
        canonical_to_aliases.setdefault(canonical, []).append(alias)
    current_artists = [
        "Кипелов", "Kipelov", "Kipelov Live", "Aria", "Aria Band", *fillers,
    ]

    class Connection:
        def execute(self, sql, params=None):
            sql = str(sql)
            if "to_regclass('library.gallery_projection_state')" in sql:
                return _InventoryCursor(row={"installed": False})
            if "relation_alias_cache_identity" in sql:
                return _InventoryCursor(row={
                    "library_id": 1, "relation_alias_fingerprint": f"pending-{artist_count}",
                })
            if "projection_structure_complete" in sql:
                return _InventoryCursor(row={
                    "library_id": 1,
                    "relation_alias_fingerprint": f"pending-{artist_count}",
                    "alias_to_canonical": alias_to_canonical,
                    "canonical_to_aliases": canonical_to_aliases,
                    "relation_projection": {"status": "stale"},
                    "projection_structure_complete": True,
                    "projection_snapshot_missing": False,
                })
            return _InventoryCursor()

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    def builder_call(*_args, **_kwargs):
        counts.count("builder_calls")
        pytest.fail("browse must not rebuild relations on the request thread")

    for module, name in (
        (builder, "build_postgres_relation_views"),
        (builder, "build_postgres_relation_alias_views"),
        (relation_projection, "build_relation_views_from_postgres_rows"),
        (relation_projection, "ensure_relation_projection_ready"),
    ):
        monkeypatch.setattr(module, name, builder_call)
    refreshes = []
    monkeypatch.setattr(gallery, "_schedule_gallery_projection_refresh", lambda *_a, **_k: refreshes.append(1))
    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": f"postgresql://album_haven_app@localhost/pending-{artist_count}"},
        connect=lambda _url: CountingConnection(Connection(), counts),
    )
    monkeypatch.setattr(repository, "_load_live_relation_alias_maps", builder_call)
    monkeypatch.setattr(repository, "_load_root_sidebar_rows", lambda _state, *, connection=None: [
        {"artist_name": name, "album_count": 1} for name in current_artists
    ])
    return repository, counts, refreshes


def test_pending_relation_rebuild_keeps_last_families_without_request_builds(
    monkeypatch, default_empty_relation_alias_projection,
):
    """Keep last families, counted at 20 and 14,000 artists: a stale projection
    still groups its families, the watcher-found artist shows ungrouped at once,
    and no request rebuilds relations or does more statements as the library grows."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    # Read the stale projection through the real loader.
    monkeypatch.setattr(
        PostgresLibraryBrowseRepository,
        "_load_relation_alias_maps",
        default_empty_relation_alias_projection,
    )
    statements = {}
    for artist_count in (20, 14_000):
        repository, counts, refreshes = _pending_family_browse(monkeypatch, artist_count)

        sidebar = repository.build_root_startup_preview_payload(
            query_params={}, sidebar_only=True,
        )["artists_sidebar"]
        gallery_names = repository.canonical_gallery_artist_names(
            ["Kipelov", "Kipelov Band", "Kipelov Live", "Aria", "Aria Band"],
        )

        named = {
            entry["artist"]: entry["count"]
            for entry in sidebar
            if not entry["artist"].startswith("Filler Artist")
        }
        assert named == {
            # The family stays grouped under its last published name, and its
            # deleted member contributes nothing: no empty entry lingers.
            "Кипелов": 2,
            # Watcher-found, not in the last projection: visible, ungrouped.
            "Kipelov Live": 1,
            # Renamed canonical: its surviving member keeps the published
            # family name; the new name shows ungrouped until the rebuild.
            "Ария": 1,
            "Aria Band": 1,
        }
        assert len(sidebar) == len(named) + artist_count
        assert gallery_names == {
            "Kipelov": "Кипелов",
            "Kipelov Band": "Кипелов",
            "Kipelov Live": "Kipelov Live",
            "Aria": "Ария",
            "Aria Band": "Aria Band",
        }
        assert counts.builder_calls == 0
        # 6.5 (option 1): the request queues no rebuild; scans, the watcher and tag saves own the refresh.
        assert refreshes == []
        statements[artist_count] = counts.sql_statements
    assert statements[20] == statements[14_000]


def test_renamed_family_name_still_opens_its_surviving_members():
    """A stale family entry whose canonical artist was renamed away resolves
    through the same published maps to the members that still have albums."""
    from music_app.services import library_browse_postgres as browse

    alias_to_canonical = {"Ария": "Ария", "Aria": "Ария"}
    canonical_to_aliases = {"Ария": ["Ария", "Aria"]}

    assert browse._expanded_primary_artist_names(
        browse._canonical_artist_name("Ария", alias_to_canonical),
        alias_to_canonical,
        canonical_to_aliases,
    ) == ["Ария", "Aria"]


@pytest.mark.parametrize(
    ("maps", "servable"),
    [
        ({"projection_stale_reason": ""}, True),
        ({"projection_stale_reason": "projection_not_ready", "projection_structure_complete": True}, True),
        ({"projection_stale_reason": "builder_version_changed", "projection_structure_complete": True}, True),
        # Cold start: nothing was ever published, so nothing groups yet.
        ({"projection_stale_reason": "missing_projection", "projection_structure_complete": False}, False),
        ({"projection_stale_reason": "incomplete_projection", "projection_structure_complete": False}, False),
    ],
)
def test_relation_aliases_servable_while_the_last_complete_projection_awaits_rebuild(maps, servable):
    from music_app.services import library_browse_postgres as browse

    alias_maps = {"alias_to_canonical": {"Alias": "Canonical"}, **maps}
    assert browse._relation_aliases_servable(alias_maps) is servable
    assert browse._servable_root_alias_to_canonical(alias_maps) == (
        {"Alias": "Canonical"} if servable else {}
    )


@pytest.mark.parametrize(
    ("projection_case", "expected_stale_reason"),
    [
        ("current", ""),
        ("incomplete", "incomplete_projection"),
    ],
)
def test_relation_alias_loader_reports_persisted_projection_authority(
    projection_case,
    expected_stale_reason,
    default_empty_relation_alias_projection,
):
    from music_app.services.relation_projection_postgres import (
        RELATION_PROJECTION_BUILDER_VERSION,
    )
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    relation_views = {
        "artists": ["Canonical"],
        "artists_sidebar": [{"artist": "Canonical"}],
        "family_to_artists": {},
        "folder_related": {},
        "sidebar_families": [],
        "alias_to_canonical": {"Alias": "Canonical"},
        "canonical_to_aliases": {"Canonical": ["Canonical", "Alias"]},
    }
    if projection_case == "incomplete":
        relation_views.pop("artists_sidebar")
    scan_cache = {
        "relation_views": relation_views,
        "relation_projection": {
            "status": "ready",
            "builder_version": RELATION_PROJECTION_BUILDER_VERSION,
            "source_fingerprint": "same-source",
            "built_from_fingerprint": "same-source",
        },
    }
    sql_calls = []

    class ProjectionConnection:
        def execute(self, sql, params=None):
            sql_calls.append((str(sql), params))
            if "relation_alias_cache_identity" in str(sql):
                return _InventoryCursor(row={
                    "library_id": 1,
                    "relation_alias_fingerprint": "10",
                })
            return _InventoryCursor(row={
                "library_id": 1,
                "relation_alias_fingerprint": "10",
                "alias_to_canonical": relation_views["alias_to_canonical"],
                "canonical_to_aliases": relation_views["canonical_to_aliases"],
                "relation_projection": scan_cache["relation_projection"],
                "projection_structure_complete": projection_case == "current",
            })

    connection = ProjectionConnection()
    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": (
                f"postgresql://album_haven_app@localhost/app-{projection_case}"
            )
        },
        connect=lambda _database_url: connection,
    )

    result = default_empty_relation_alias_projection(
        repository,
        connection=connection,
    )

    assert result == {
        "alias_to_canonical": {"Alias": "Canonical"},
        "canonical_to_aliases": {"Canonical": ["Canonical", "Alias"]},
        "projection_stale_reason": expected_stale_reason,
        "projection_structure_complete": projection_case == "current",
        "projection_snapshot_missing": False,
    }
    assert len(sql_calls) == 2
    normalized_sql = " ".join(sql_calls[1][0].split()).lower()
    # The alias maps come from their two normalized projection sections only (search latency, 12-01).
    assert "library.local_relation_views(" not in normalized_sql
    assert "relation_snapshot as materialized" in normalized_sql
    assert "entries.section = 'alias_to_canonical'" in normalized_sql
    assert "entries.section = 'canonical_to_aliases'" in normalized_sql
    assert normalized_sql.count("'{scan_cache,relation_projection}'") == 2
    assert "projection_structure_complete" in normalized_sql
    assert "as alias_to_canonical" in normalized_sql
    assert "as canonical_to_aliases" in normalized_sql
    assert "metadata -> 'scan_cache'" not in normalized_sql
    assert "as relation_projection" in normalized_sql


def test_complete_current_relation_projection_proves_non_exact_search_without_exact_sql(
    monkeypatch,
):
    from music_app.services import library_browse_postgres as browse_module
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    connection = _NoopSearchSnapshotConnection()
    seen: list[tuple[str, object]] = []
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda *, connection=None: seen.append(("aliases", connection))
        or {
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
            "projection_stale_reason": "",
        },
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda *_args, **_kwargs: pytest.fail(
            "a complete current persisted projection proves this query has no exact artist"
        ),
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda _query, _state, *, connection=None, **_kwargs: seen.append(("search", connection))
        or [
            _browse_album_row(
                artist="Scan Artist 001",
                album_id=1,
                album_key="scan-artist-001-album-001",
                title="Album 001",
            )
        ],
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda *, connection=None: seen.append(("support", connection))
        or {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, connection=None, **_kwargs: seen.append(("family", connection))
        or {
            "family_artists": [],
            "relation_views": {},
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
        },
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    monkeypatch.setattr(repository, "queue_settings_projection_prewarm", lambda: None)

    payload = repository.build_search_payload(
        query_params={"q": "Scan Artist 00", "surface": "albums"},
    )

    assert payload["query"] == "Scan Artist 00"
    assert [group["artist"] for group in payload["artist_groups"]] == [
        "Scan Artist 001"
    ]
    assert [name for name, _active_connection in seen] == [
        "aliases",
        "support",
        "search",
        "family",
    ]
    assert all(active_connection is connection for _name, active_connection in seen)


@pytest.mark.parametrize(
    "projection_stale_reason",
    [
        "missing_projection",
        "incomplete_projection",
        "missing_readiness_metadata",
        "projection_not_ready",
        "builder_version_changed",
        "source_fingerprint_changed",
    ],
)
def test_non_current_relation_projection_waits_without_exact_artist_sql_fallback(
    monkeypatch,
    projection_stale_reason,
):
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
        SearchProjectionPending,
    )

    connection = _NoopSearchSnapshotConnection()
    exact_calls = []
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda *, connection=None: {
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
            "projection_stale_reason": projection_stale_reason,
        },
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda query, _state, *, connection=None: (
            exact_calls.append((query, connection)) or "Signal Artist"
        ),
    )
    monkeypatch.setattr(
        repository,
        "build_selected_artist_payload",
        lambda **kwargs: {
            "selected_artist": str(kwargs["query_params"]["artist"]),
            "primary_artist_groups": [],
            "family_artist_groups": [],
        },
    )

    with pytest.raises(SearchProjectionPending):
        repository.build_search_payload(
            query_params={"q": "Signal Artist", "omit_sidebar": "1"},
        )

    assert exact_calls == []


def test_exact_artist_fallback_sql_constrains_identity_before_album_expansion():
    from music_app.services.library_browse_postgres import _exact_artist_match_sql

    sql = " ".join(_exact_artist_match_sql().casefold().split())
    identity_filter = "where library.local_artists.artist_key = %(artist_key)s"
    album_expansion = "join library.local_album_featured_artists"
    track_expansion = "join eligible_album_tracks"

    assert identity_filter in sql
    assert "lower(library.local_artists.name) = lower(%(artist_name)s)" in sql
    assert sql.index(identity_filter) < sql.index(album_expansion)
    assert sql.index(identity_filter) < sql.index(track_expansion)


def test_exact_artist_sidebar_merge_excludes_unmatched_release_coartists():
    from music_app.services.library_browse_postgres import _merge_artist_groups_for_sidebar

    groups = [
        {"artist": "Bella Ramsey", "albums": [{"key": "hilda"}]},
        {"artist": "Ryan Carlson", "albums": [{"key": "hilda"}]},
        {"artist": "Orville Peck", "albums": [{"key": "hilda"}]},
    ]

    merged = _merge_artist_groups_for_sidebar(groups, [], artists=["Bella Ramsey"])

    assert [group["artist"] for group in merged] == ["Bella Ramsey"]


@pytest.mark.parametrize("outside_match", [False, True])
def test_postgres_exact_search_preserves_family_with_outside_sidebar_match(monkeypatch, outside_match):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
    )
    search_rows = [{
        "artist_id": 1,
        "artist_name": "Signal Artist",
        "artist_sort_name": "Signal Artist",
        "album_id": 10,
        "album_key": "signal-artist::signal-album",
        "album_title": "Signal Album",
        "album_metadata": {"album_artist": "Signal Artist"},
    }, {
        "artist_id": 2,
        "artist_name": "Outside Match",
        "artist_sort_name": "Outside Match",
        "album_id": 20,
        "album_key": "outside-match::signal-song",
        "album_title": "Signal Song",
        "album_metadata": {"album_artist": "Outside Match"},
    }]
    if not outside_match:
        search_rows = search_rows[:1]
    delegated = []
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {"alias_to_canonical": {}, "canonical_to_aliases": {}},
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda *_args, **_kwargs: "Signal Artist",
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: search_rows,
    )
    monkeypatch.setattr(
        repository,
        "build_selected_artist_payload",
        lambda **kwargs: delegated.append(kwargs) or {
            "selected_artist": "Signal Artist",
            "primary_artist_groups": [{"artist": "Signal Artist", "albums": []}],
            "family_artist_groups": [{"artist": "Signal Family", "albums": []}],
            "related_filter_base_primary_groups": [{"artist": "Signal Artist", "albums": []}],
            "related_filter_base_family_groups": [{"artist": "Signal Family", "albums": []}],
            "related_artists": ["Signal Family"],
            "search_context": {},
        },
    )

    # Search reads the relationships already published by reconciliation.
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **kwargs: {
        "alias_to_canonical": {'Signal Artist': 'Signal Artist'},
        "canonical_to_aliases": {'Signal Artist': ['Signal Artist']},
        "projection_stale_reason": "",
    })
    payload = repository.build_search_payload(query_params={"q": "Signal Artist"})

    preview_rows = delegated[0]["_selected_artist_preview_rows"]
    assert len(preview_rows) == 1
    assert preview_rows[0]["artist_name"] == "Signal Artist"
    assert preview_rows[0]["album_key"] == "signal-artist::signal-album"
    expected_family = ["Signal Family"]
    assert [group["artist"] for group in payload["family_artist_groups"]] == expected_family
    assert payload["related_artists"] == ["Signal Family"]
    assert [group["artist"] for group in payload["related_filter_base_family_groups"]] == [
        "Signal Family"
    ]
    assert [group["artist"] for group in payload["artist_groups"]] == [
        "Signal Artist", *expected_family,
    ]
    assert [item["artist"] for item in payload["artists_sidebar"]] == ["Signal Artist", "Signal Family"]
    assert payload["show_all_artists_sidebar_link"] is False


def test_postgres_typed_exact_search_lists_its_family_tree_alphabetically(monkeypatch):
    """Owner (11-24): a typed search's Artist Tree is alphabetical, like the direct link's."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
    )
    search_rows = [{
        "artist_id": 1,
        "artist_name": "Zephyr Lane",
        "artist_sort_name": "Zephyr Lane",
        "album_id": 10,
        "album_key": "zephyr-lane::lane-signal",
        "album_title": "Lane Signal",
        "album_metadata": {"album_artist": "Zephyr Lane"},
    }]
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: {
        "alias_to_canonical": {"Zephyr Lane": "Zephyr Lane"},
        "canonical_to_aliases": {"Zephyr Lane": ["Zephyr Lane"]},
        "projection_stale_reason": "",
    })
    monkeypatch.setattr(repository, "_load_exact_artist_match", lambda *_args, **_kwargs: "Zephyr Lane")
    monkeypatch.setattr(repository, "_load_search_rows", lambda *_args, **_kwargs: search_rows)
    # The family arrives in gallery order: the best match first, then its family.
    monkeypatch.setattr(repository, "build_selected_artist_payload", lambda **_kwargs: {
        "selected_artist": "Zephyr Lane",
        "primary_artist_groups": [{"artist": "Zephyr Lane", "albums": []}],
        "family_artist_groups": [
            {"artist": "Mira Lane", "albums": []},
            {"artist": "Amber Lane", "albums": []},
        ],
        "related_filter_base_primary_groups": [{"artist": "Zephyr Lane", "albums": []}],
        "related_filter_base_family_groups": [
            {"artist": "Mira Lane", "albums": []},
            {"artist": "Amber Lane", "albums": []},
        ],
        "related_artists": ["Mira Lane", "Amber Lane"],
        "search_context": {},
    })

    payload = repository.build_search_payload(query_params={"q": "Zephyr Lane"})

    assert [group["artist"] for group in payload["artist_groups"]] == ["Zephyr Lane", "Mira Lane", "Amber Lane"]
    assert [item["artist"] for item in payload["artists_sidebar"]] == ["Amber Lane", "Mira Lane", "Zephyr Lane"]
    assert payload["selected_artist"] == "Zephyr Lane"


@pytest.mark.parametrize("with_alias", [False, True])
def test_root_startup_preview_selects_the_canonical_sidebar_prefix(monkeypatch, with_alias):
    from music_app.services import library_browse_postgres as browse
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    names = ["東京", "Élan", "[Stömb]", "2Cellos", "10 Years", "...And Oceans", "-", "(Sandy) Alex G", "& Co", "#4", "#2"]
    expected = sorted(names, key=browse.artist_collation_key)
    aliases = {"Alias Number": "#2"} if with_alias else {}
    if with_alias:
        names.append("Alias Number")
    rows = [_browse_album_row(artist=name, album_id=index, album_key=f"album-{index}", title="Album")
            for index, name in enumerate(names, start=1)]
    for row in rows:
        row["album_count"] = 1
        row["sort_name"] = row["artist_sort_name"] = "Custom Reverse Sort"
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: {
        "alias_to_canonical": aliases, "canonical_to_aliases": {"#2": ["#2", "Alias Number"]} if with_alias else {},
    })
    monkeypatch.setattr(repository._inventory_repository, "load_support_state", lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}})
    monkeypatch.setattr(repository, "_load_root_sidebar_rows", lambda *_args, **_kwargs: rows)
    requested = []
    def preview(_view_state, *, candidate_artists=None, **_kwargs):
        requested.append(candidate_artists)
        return [row for row in rows if row["artist_name"] in (candidate_artists or names[:6])]
    monkeypatch.setattr(repository, "_load_root_startup_preview_rows", preview)
    monkeypatch.setattr(repository, "_apply_private_album_rating_overlays", lambda *_args, **_kwargs: None)

    payload = repository.build_root_startup_preview_payload()
    expected_requested = []
    for artist in expected[:6]:
        expected_requested.append(artist)
        if with_alias and artist == "#2":
            expected_requested.append("Alias Number")
    assert requested == [expected_requested]
    assert [item["artist"] for item in payload["artists_sidebar"]] == expected
    assert [group["artist"] for group in payload["artist_groups"]] == expected[:6]
    full_groups = browse._root_album_browse_artist_groups(browse._canonicalize_artist_rows(rows, aliases))
    browse._merge_missing_albums_into_artist_groups(full_groups, [], alias_to_canonical=aliases)
    assert [group["artist"] for group in full_groups] == [item["artist"] for item in payload["artists_sidebar"]]


def test_root_startup_known_artist_prefix_keeps_bounded_balanced_preview(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository, _SEARCH_PREVIEW_ALBUM_LIMIT

    repository = PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"})
    calls = []
    monkeypatch.setattr(repository, "_load_selected_artist_preview_rows", lambda *args, **kwargs: calls.append((args, kwargs)) or [])
    connection = object()
    repository._load_root_startup_preview_rows({}, candidate_artists=["#2", "-"], connection=connection)
    assert calls == [((["#2", "-"], {}), {
        "album_limit": _SEARCH_PREVIEW_ALBUM_LIMIT, "balance_across_artists": True, "connection": connection,
    })]


# 6.5: a bounded preview never schedules a refresh.
def test_root_startup_bounded_preview_avoids_complete_sidebar_and_preserves_payload_semantics(monkeypatch):
    from music_app.services import gallery_projection_postgres as gallery_projection
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    preview_row = _browse_album_row(
        artist="Broadcast",
        album_id=10,
        album_key="broadcast::tender-buttons",
        title="Tender Buttons",
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {
            "alias_to_canonical": {"Broadcast Alias": "Broadcast"},
            "canonical_to_aliases": {"Broadcast": ["Broadcast Alias"]},
            "projection_stale_reason": "missing_projection",
        },
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        repository,
        "_load_root_startup_preview_rows",
        lambda *_args, candidate_artists=None, **_kwargs: (
            [preview_row] if candidate_artists is None else pytest.fail(
                "bounded preview must select its own eligible artists"
            )
        ),
        raising=False,
    )
    monkeypatch.setattr(
        repository,
        "_load_root_sidebar_rows",
        lambda *_args, **_kwargs: pytest.fail(
            "bounded startup preview loaded the complete sidebar"
        ),
        raising=False,
    )
    monkeypatch.setattr(
        repository,
        "_load_root_startup_rows",
        lambda *_args, **_kwargs: pytest.fail("startup preview loaded the complete sidebar"),
    )
    monkeypatch.setattr(
        repository,
        "_load_missing_album_rows",
        lambda **_kwargs: pytest.fail("startup preview scanned missing albums"),
    )
    monkeypatch.setattr(
        repository,
        "_load_non_album_entries",
        lambda **_kwargs: pytest.fail("startup preview loaded non-album inventory"),
    )
    monkeypatch.setattr(
        repository,
        "queue_settings_projection_prewarm",
        lambda: pytest.fail("startup preview queued settings projections"),
    )

    rating_calls = []
    refresh_calls = []

    monkeypatch.setattr(
        gallery_projection,
        "_schedule_gallery_projection_refresh",
        lambda config, **kwargs: refresh_calls.append((config, kwargs)),
    )

    def apply_ratings(albums, *, source_rows, connection):
        rating_calls.append((albums, source_rows, connection))
        albums[0]["rating"] = 4

    monkeypatch.setattr(repository, "_apply_private_album_rating_overlays", apply_ratings)

    payload = repository.build_root_startup_preview_payload(
        library_state={
            "relation_projection_ready": True,
            "relation_views": {
                "alias_to_canonical": {},
                "canonical_to_aliases": {},
            },
        },
        bounded_gallery_only=True,
    )

    assert [group["artist"] for group in payload["artist_groups"]] == ["Broadcast"]
    assert payload["artist_groups"][0]["albums"][0]["rating"] == 4
    assert payload["primary_artist_groups"] == []
    assert [item["artist"] for item in payload["artists_sidebar"]] == ["Broadcast"]
    assert payload["artists_sidebar"][0]["count"] == 1
    assert payload["album_count"] == 1
    assert payload["artist_count"] == 1
    assert payload["initial_view_partial"] is True
    assert rating_calls and rating_calls[0][1][0]["artist_name"] == "Broadcast"
    assert refresh_calls == []


def test_root_startup_preview_loads_relation_aliases_inside_repeatable_read_snapshot(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    class EmptyCursor:
        def fetchall(self):
            return []

    class SnapshotConnection:
        def __init__(self):
            self.executed = []

        def execute(self, sql, params=None):
            self.executed.append((sql, params))
            return EmptyCursor()

        def rollback(self):
            pass

        def close(self):
            pass

    connection = SnapshotConnection()
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    relation_loads = []

    def load_relation_alias_maps(*, connection):
        relation_loads.append(connection)
        assert "REPEATABLE READ" in connection.executed[0][0]
        return {
            "alias_to_canonical": {"Database Alias": "Database Canonical"},
            "canonical_to_aliases": {"Database Canonical": ["Database Alias"]},
            "projection_stale_reason": "",
        }

    monkeypatch.setattr(repository, "_load_relation_alias_maps", load_relation_alias_maps)
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(repository, "_load_root_startup_preview_rows", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(repository, "_apply_private_album_rating_overlays", lambda *_args, **_kwargs: None)

    repository.build_root_startup_preview_payload(
        library_state={
            "relation_projection_ready": True,
            "relation_views": {
                "alias_to_canonical": {"Stale Alias": "Stale Canonical"},
                "canonical_to_aliases": {"Stale Canonical": ["Stale Alias"]},
            },
        }
    )

    assert relation_loads == [connection]


def test_root_startup_preview_ignores_stale_relation_aliases(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {
            "alias_to_canonical": {"Live Artist": "Stale Canonical"},
            "canonical_to_aliases": {
                "Stale Canonical": ["Stale Canonical", "Live Artist"]
            },
            "projection_stale_reason": "source_fingerprint_changed",
        },
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        repository,
        "_load_root_startup_preview_rows",
        lambda *_args, **_kwargs: [
            _browse_album_row(
                artist="Live Artist",
                album_id=10,
                album_key="live-artist::current-album",
                title="Current Album",
            )
        ],
    )
    monkeypatch.setattr(
        repository,
        "_apply_private_album_rating_overlays",
        lambda *_args, **_kwargs: None,
    )

    payload = repository.build_root_startup_preview_payload()

    assert [group["artist"] for group in payload["artist_groups"]] == [
        "Live Artist"
    ]
    assert "Stale Canonical" not in str(payload)


def test_root_startup_preview_sidebar_only_skips_album_preview_work(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
            "projection_stale_reason": "",
        },
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: pytest.fail(
            "sidebar-only startup must not load unrelated support state"
        ),
    )
    monkeypatch.setattr(
        repository,
        "_load_root_sidebar_rows",
        lambda *_args, **_kwargs: [
            {
                **_browse_album_row(
                    artist="Broadcast",
                    album_id=10,
                    album_key="broadcast::tender-buttons",
                    title="Tender Buttons",
                ),
                "album_ids": [10, 11],
                "album_count": 2,
            },
            {
                **_browse_album_row(
                    artist="Stereolab",
                    album_id=20,
                    album_key="stereolab::dots-and-loops",
                    title="Dots and Loops",
                ),
                "album_ids": [20],
                "album_count": 1,
            },
        ],
    )
    monkeypatch.setattr(
        repository,
        "_load_root_startup_preview_rows",
        lambda *_args, **_kwargs: pytest.fail(
            "sidebar-only startup must not load album preview rows"
        ),
    )
    monkeypatch.setattr(
        repository,
        "_apply_private_album_rating_overlays",
        lambda *_args, **_kwargs: pytest.fail(
            "sidebar-only startup must not load album rating overlays"
        ),
    )
    monkeypatch.setattr(
        browse_module,
        "_queue_display_cover_variants_for_groups",
        lambda *_args, **_kwargs: pytest.fail(
            "sidebar-only startup must not queue album cover variants"
        ),
    )

    payload = repository.build_root_startup_preview_payload(
        query_params={"gallery_page_size": "24"},
        sidebar_only=True,
    )

    assert payload["artists_sidebar"] == [
        {"artist": "Broadcast", "artist_display": "Broadcast", "count": 2},
        {"artist": "Stereolab", "artist_display": "Stereolab", "count": 1},
    ]
    assert payload["artist_count"] == 2
    assert payload["album_count"] == 3
    assert payload["show_all_artists_sidebar_link"] is True


def test_selected_artist_preview_limits_album_ids_before_track_rollups():
    from music_app.services.library_browse_postgres import (
        _SEARCH_PREVIEW_ALBUM_LIMIT,
        _selected_artist_preview_sql,
    )

    compact_sql = " ".join(
        _selected_artist_preview_sql(_SEARCH_PREVIEW_ALBUM_LIMIT).lower().split()
    )
    candidate_start = compact_sql.index("search_candidate_album_ids as materialized (")
    eligible_tracks_start = compact_sql.index("eligible_album_tracks as materialized (")
    candidate_sql = compact_sql[candidate_start:eligible_tracks_start]

    assert "limit 8" in candidate_sql
    assert compact_sql.index("limit 8") < eligible_tracks_start
    assert "join eligible_preview_album_ids" in candidate_sql
    assert "limit 8" not in " ".join(_selected_artist_preview_sql().lower().split())


def test_balanced_startup_preview_counts_shared_required_albums_once():
    from music_app.services.library_browse_postgres import (
        _SEARCH_PREVIEW_ALBUM_LIMIT,
        _selected_artist_preview_sql,
    )

    compact_sql = " ".join(
        _selected_artist_preview_sql(
            _SEARCH_PREVIEW_ALBUM_LIMIT,
            balance_across_artists=True,
        ).lower().split()
    )
    supplemental_sql = compact_sql.split(
        "supplemental_candidate_album_ids as materialized (",
        1,
    )[1].split("), search_candidate_album_ids", 1)[0]

    assert "select count(distinct (library_id, album_id)) from required_artist_albums" in supplemental_sql


def test_non_exact_search_preview_limits_album_ids_before_track_rollups():
    from music_app.services import library_browse_postgres as browse_module

    executed = []

    class Cursor:
        def fetchall(self):
            return []

    class Connection:
        def execute(self, sql, params=None):
            executed.append((str(sql), dict(params or {})))
            return Cursor()

    connection = Connection()
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )

    repository._load_search_rows(
        "needle",
        browse_module._root_sidebar_view_state({"category": ["main_library"]}),
        include_missing=False,
        connection=connection,
    )

    sql, params = executed[0]
    compact_sql = " ".join(sql.casefold().split())
    eligible_preview_start = compact_sql.index(
        "eligible_preview_album_ids as materialized ("
    )
    candidate_start = compact_sql.index("search_candidate_album_ids as materialized (")
    eligible_tracks_start = compact_sql.index("eligible_album_tracks as materialized (")
    eligible_preview_sql = compact_sql[
        eligible_preview_start:candidate_start
    ]
    candidate_sql = compact_sql[candidate_start:eligible_tracks_start]
    assert params["include_missing"] is False
    assert "join library.local_track_files" in eligible_preview_sql
    assert "library.local_track_files.scan_cache_stale is false" in eligible_preview_sql
    assert "path_override.override_payload ? 'exception_type'" in eligible_preview_sql
    assert "track_override.override_payload ? 'exception_type'" in eligible_preview_sql
    assert (
        "not in ('interview', 'non-album rarity', 'non album rarity', 'custom collection')"
        in eligible_preview_sql
    )
    assert "join eligible_preview_album_ids" in candidate_sql
    assert "limit 8" in candidate_sql
    assert eligible_preview_start < candidate_start
    assert compact_sql.index("limit 8", candidate_start) < eligible_tracks_start


def test_non_exact_search_preview_aggregates_many_credits_at_album_grain():
    from music_app.services.library_browse_postgres import (
        _SearchPreviewRows,
        _canonicalize_artist_rows,
        _search_artist_groups,
        _search_preview_sql,
    )

    compact_sql = " ".join(
        _search_preview_sql(album_limit=8).casefold().split()
    )
    matched_album_sql = compact_sql.split(
        "matched_album_rows as (",
        1,
    )[1].split(
        "), matched_album_identities as (",
        1,
    )[0]
    active_preview_sql = compact_sql.split(
        "active_preview_rows as (",
        1,
    )[1].split(
        "), missing_preview_rows as (",
        1,
    )[0]

    outer_album_sql, aggregated_credit_sql = matched_album_sql.split(
        "left join lateral (",
        1,
    )
    assert "library.local_album_featured_artists" not in outer_album_sql
    assert "library.local_album_featured_artists" in aggregated_credit_sql
    assert " limit " not in aggregated_credit_sql
    assert "jsonb_agg(" in aggregated_credit_sql
    assert "jsonb_build_object(" in aggregated_credit_sql
    assert "'artist_id'" in aggregated_credit_sql
    assert "'artist_name'" in aggregated_credit_sql
    assert "'artist_sort_name'" in aggregated_credit_sql
    assert "'featured_kind'" in aggregated_credit_sql
    assert "as album_featured_artists" in matched_album_sql
    assert "matched_album_rows.album_featured_artists" in active_preview_sql
    assert "library.local_album_featured_artists" not in active_preview_sql

    credits = [
        {
            "artist_id": artist_id,
            "artist_name": f"Featured Artist {artist_id:03d}",
            "artist_sort_name": f"Artist, Featured {artist_id:03d}",
            "featured_kind": "featured_member",
        }
        for artist_id in range(1, 97)
    ]
    album_row = _browse_album_row(
        artist="Original Album Owner",
        album_id=1,
        album_key="one-album-many-credits",
        title="One Album Many Credits",
    )
    album_row["album_metadata"] = {
        "album_artist": "Original Album Artist",
        "artists": ["Original Album Artist"],
    }
    album_row["album_featured_artists"] = credits

    query_rows = _SearchPreviewRows([album_row])
    assert len(query_rows) == 1

    credited_rows = _canonicalize_artist_rows(query_rows, {})
    assert len(credited_rows) == len(credits)
    assert {
        (
            row["artist_id"],
            row["artist_name"],
            row["artist_sort_name"],
            row["featured_kind"],
        )
        for row in credited_rows
    } == {
        (
            credit["artist_id"],
            credit["artist_name"],
            credit["artist_sort_name"],
            credit["featured_kind"],
        )
        for credit in credits
    }

    groups = _search_artist_groups(credited_rows, query="featured")
    assert len(groups) == len(credits)
    assert {
        album["album_artist"]
        for group in groups
        for album in group["albums"]
    } == {"Original Album Artist"}


def test_root_startup_preview_caps_album_ids_before_track_rollups():
    from music_app.services import library_browse_postgres as browse_module

    executions = []

    class Cursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return list(self._rows)

    class Connection:
        def execute(self, sql, params=None):
            executions.append((str(sql), dict(params or {})))
            if len(executions) == 1:
                return Cursor(
                    [
                        {"artist_name": f"Candidate Artist {index:02d}"}
                        for index in range(24)
                    ]
                )
            return Cursor([])

    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: Connection(),
    )

    repository._load_root_startup_preview_rows(
        browse_module._root_sidebar_view_state({"category": ["main_library"]}),
        connection=Connection(),
    )

    candidate_sql = " ".join(executions[0][0].casefold().split())
    preview_sql = " ".join(executions[1][0].casefold().split())
    candidate_album_start = preview_sql.index(
        "search_candidate_album_ids as materialized ("
    )
    eligible_tracks_start = preview_sql.index(
        "eligible_album_tracks as materialized ("
    )
    bounded_album_sql = preview_sql[candidate_album_start:eligible_tracks_start]
    assert "limit 6" in candidate_sql
    assert "limit 8" in bounded_album_sql
    assert preview_sql.index("limit 8", candidate_album_start) < eligible_tracks_start


def test_root_startup_preview_balances_bounded_albums_across_six_artists():
    from music_app.services import library_browse_postgres as browse_module

    executions = []

    class Cursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return list(self._rows)

    class Connection:
        def execute(self, sql, params=None):
            executions.append((str(sql), dict(params or {})))
            if len(executions) == 1:
                return Cursor(
                    [
                        {"artist_name": f"Candidate Artist {index:02d}"}
                        for index in range(24)
                    ]
                )
            return Cursor([])

    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: Connection(),
    )

    repository._load_root_startup_preview_rows(
        browse_module._root_sidebar_view_state({"category": ["main_library"]}),
        connection=Connection(),
    )

    candidate_sql = " ".join(executions[0][0].casefold().split())
    preview_sql = " ".join(executions[1][0].casefold().split())
    assert "limit 6" in candidate_sql
    assert executions[1][1]["artist_keys"] == [
        f"candidate artist {index:02d}" for index in range(6)
    ]
    assert "partition by artist_candidate_albums.artist_id" in preview_sql
    assert "where ranked_artist_candidate_albums.artist_album_rank = 1" in preview_sql
    assert "required_artist_albums" in preview_sql
    assert "supplemental_albums" in preview_sql
    assert "bounded_candidate_albums" in preview_sql
    assert "row_number() over" in preview_sql


def test_exact_alias_search_reuses_consolidated_missing_partition_with_complete_preview(
    monkeypatch,
):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    alias_maps = {
        "alias_to_canonical": {
            "Morse Portnoy George": "Morse Portnoy George",
            "Morse, Portnoy & George": "Morse Portnoy George",
        },
        "canonical_to_aliases": {
            "Morse Portnoy George": [
                "Morse Portnoy George",
                "Morse, Portnoy & George",
            ],
        },
        "projection_stale_reason": "",
    }
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    sidebar_row = _browse_album_row(
        artist="Morse Portnoy George",
        album_id=1,
        album_key="cover-to-cover",
        title="Cover to Cover",
    )
    complete_preview = [
        sidebar_row,
        _browse_album_row(
            artist="Morse, Portnoy & George",
            album_id=2,
            album_key="the-whirlwind",
            title="The Whirlwind",
        ),
    ]
    missing = _missing_browse_row(
        artist="Morse Portnoy George",
        album_id=3,
        title="Missing Canonical Album",
        category="main_library",
    )
    class SearchRows(list):
        pass

    search_rows = SearchRows(complete_preview)
    search_rows.missing_album_rows = [missing]

    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: alias_maps,
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda *_args, **_kwargs: pytest.fail(
            "The persisted alias projection must resolve the exact canonical artist."
        ),
    )
    monkeypatch.setattr(repository, "_load_search_rows", lambda *_args, **_kwargs: search_rows)
    monkeypatch.setattr(
        repository,
        "_load_missing_album_rows",
        lambda **_kwargs: pytest.fail("exact search issued a standalone missing-album query"),
    )
    monkeypatch.setattr(
        repository,
        "_load_selected_artist_preview_rows",
        lambda *_args, **_kwargs: pytest.fail(
            "complete exact search rows triggered a second selected-preview query"
        ),
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    monkeypatch.setattr(repository._inventory_repository, "load_support_state", lambda **_kwargs: {
        "ignored_version_keys": [],
        "manual_version_links": {},
    })
    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {"loaded": True, "family_artists": []},
    )

    payload = repository.build_search_payload(
        query_params={
            "q": "Morse Portnoy George",
            "surface": "albums",
            "category": ["main_library"],
        }
    )

    album_keys = {
        album["key"]
        for group in payload["primary_artist_groups"]
        for album in group["albums"]
    }
    assert album_keys == {"cover-to-cover", "the-whirlwind", "missing-3"}


def test_postgres_exact_search_without_sidebar_keeps_the_selected_preview_query(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
    )
    delegated = []
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {"alias_to_canonical": {}, "canonical_to_aliases": {}},
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda *_args, **_kwargs: "Signal Artist",
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("omit_sidebar exact search must not load the broader search projection")
        ),
    )
    monkeypatch.setattr(
        repository,
        "build_selected_artist_payload",
        lambda **kwargs: delegated.append(kwargs) or {
            "primary_artist_groups": [],
            "family_artist_groups": [],
        },
    )

    # Search reads the relationships already published by reconciliation.
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **kwargs: {
        "alias_to_canonical": {'Signal Artist': 'Signal Artist'},
        "canonical_to_aliases": {'Signal Artist': ['Signal Artist']},
        "projection_stale_reason": "",
    })
    repository.build_search_payload(
        query_params={"q": "Signal Artist", "omit_sidebar": "1"}
    )

    assert delegated[0]["_selected_artist_preview_rows"] is None

def test_postgres_family_preview_expands_family_alias_filter_with_same_maps(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
    )
    alias_maps = {
        "alias_to_canonical": {
            "Selected": "Selected",
            "Family Alias": "Family Canonical",
            "Family Canonical": "Family Canonical",
        },
        "canonical_to_aliases": {
            "Selected": ["Selected"],
            "Family Canonical": ["Family Canonical", "Family Alias"],
        },
    }
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: alias_maps)
    monkeypatch.setattr(repository, "_load_selected_artist_rows", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {
            "loaded": True,
            "family_artists": ["Selected", "Family Alias"],
        },
    )
    family_scopes = []
    monkeypatch.setattr(
        repository,
        "_load_artist_preview_rows",
        lambda artists, _state, **_kwargs: family_scopes.append(list(artists)) or [],
    )

    repository.build_selected_artist_payload(query_params={"artist": "Selected"})

    assert family_scopes == [["Family Canonical", "Family Alias"]]


def test_postgres_root_sidebar_deduplicates_shared_alias_album_ids(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {
            "alias_to_canonical": {"Alias": "Canonical", "Canonical": "Canonical"},
            "canonical_to_aliases": {"Canonical": ["Canonical", "Alias"]},
        },
    )
    monkeypatch.setattr(
        repository,
        "_load_root_startup_rows",
        lambda *_args, **_kwargs: (
            [
                {"artist_id": 1, "artist_name": "Canonical", "album_ids": [10, 20], "album_count": 2},
                {"artist_id": 2, "artist_name": "Alias", "album_ids": [20, 30], "album_count": 2},
            ],
            [],
        ),
    )

    payload = repository.build_root_sidebar_payload()

    assert payload["artists_sidebar"][0]["count"] == 3
    assert payload["album_count"] == 3


@pytest.mark.parametrize(
    ("stored_origin", "expected_origin"),
    [("user", "user"), ("automatic", "automatic"), ("unknown", None)],
)
def test_root_album_browse_payload_exposes_normalized_cover_selection_origin(
    stored_origin,
    expected_origin,
):
    from music_app.services.library_browse_postgres import (
        _root_album_browse_album_payloads,
    )

    albums = _root_album_browse_album_payloads(
        [{
            "album_id": 41,
            "album_key": "artist::album",
            "album_title": "Album",
            "album_release_year": 2026,
            "album_cover_path": "C:/Music/Artist/Album/cover.jpg",
            "album_metadata": {
                "album_artist": "Artist",
                "cover_selection_origin": stored_origin,
            },
            "track_count": 1,
            "total_duration_seconds": 120,
        }],
        "Artist",
    )

    assert albums[0]["cover_selection_origin"] == expected_origin


def test_root_album_browse_payload_excludes_blank_album_identity():
    from music_app.services.library_browse_postgres import (
        _root_album_browse_album_payloads,
    )

    albums = _root_album_browse_album_payloads(
        [{
            "album_id": 41,
            "album_key": "various artists::",
            "album_title": "Unknown Album",
            "album_release_year": 1989,
            "album_metadata": {"album_artist": "Various Artists"},
            "track_count": 34,
            "total_duration_seconds": 7560,
        }],
        "#2",
    )

    assert albums == []


@pytest.mark.parametrize("search_kind", ["automatic", "manual"])
def test_root_album_browse_payload_keeps_unseen_cover_improvement_across_search_kinds(
    search_kind,
):
    from music_app.services.library_browse_postgres import (
        _root_album_browse_album_payloads,
        _root_album_browse_sql,
    )

    albums = _root_album_browse_album_payloads(
        [{
            "album_id": 41,
            "album_key": "artist::album",
            "album_title": "Album",
            "album_release_year": 2026,
            "album_cover_path": "C:/Music/Artist/Album/cover.jpg",
            "album_metadata": {"album_artist": "Artist"},
            "cover_candidate_snapshot": {
                "search_kind": search_kind,
                "automatic_improvement_revision": 5,
                "seen_automatic_improvement_revision": 4,
            },
            "track_count": 1,
            "total_duration_seconds": 120,
        }],
        "Artist",
    )

    assert albums[0]["cover_candidate_snapshot"] == {
        "search_kind": search_kind,
        "automatic_improvement_revision": 5,
        "seen_automatic_improvement_revision": 4,
        "has_unseen_automatic_improvement": True,
    }
    assert albums[0]["album_id"] == 41
    sql = _root_album_browse_sql()
    assert "local_album_cover_candidate_snapshots" in sql
    assert sql.rfind("left join library.local_album_cover_candidate_snapshots") > sql.rfind(
        "from album_rows"
    )


def test_postgres_root_full_alias_group_deduplicates_album_and_global_count(monkeypatch):
    _store_holds_loader_rows(monkeypatch)
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _EmptyMissingAlbumConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {
            "alias_to_canonical": {"Alias": "Canonical", "Canonical": "Canonical"},
            "canonical_to_aliases": {"Canonical": ["Canonical", "Alias"]},
        },
    )
    base = {
        "album_title": "Shared",
        "album_release_year": 2020,
        "album_cover_path": None,
        "track_count": 1,
        "total_duration_seconds": 60,
        "album_metadata": {"album_artist": "Alias"},
    }
    monkeypatch.setattr(
        repository,
        "_load_root_album_browse_rows",
        lambda _state: [
            {**base, "artist_id": 1, "artist_name": "Canonical", "album_id": 10, "album_key": "shared"},
            {**base, "artist_id": 2, "artist_name": "Alias", "album_id": 10, "album_key": "shared"},
            {**base, "artist_id": 1, "artist_name": "Canonical", "album_id": 20, "album_key": "other", "album_title": "Other"},
        ],
    )

    payload = repository.build_root_album_browse_payload()

    assert payload["artist_count"] == 1
    assert payload["album_count"] == 2
    assert [album["key"] for album in payload["artist_groups"][0]["albums"]] == ["other", "shared"]


def test_postgres_root_browse_preserves_collaboration_owner_and_folds_ordinary_alias(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    alias_maps = {
        "alias_to_canonical": {
            "Neal Morse": "Neal Morse",
            "Neal Morse & The Resonance": "Neal Morse",
            "Signal": "Signal",
            "Signal Alias": "Signal",
        },
        "canonical_to_aliases": {
            "Neal Morse": ["Neal Morse", "Neal Morse & The Resonance"],
            "Signal": ["Signal", "Signal Alias"],
        },
    }
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: alias_maps)
    monkeypatch.setattr(
        repository,
        "_load_root_startup_rows",
        lambda *_args, **_kwargs: (
            [
                {"artist_id": 1, "artist_name": "Neal Morse", "album_ids": [10], "album_count": 1},
                {
                    "artist_id": 2,
                    "artist_name": "Neal Morse & The Resonance",
                    "album_ids": [20],
                    "album_count": 1,
                },
                {"artist_id": 3, "artist_name": "Signal", "album_ids": [30], "album_count": 1},
                {"artist_id": 4, "artist_name": "Signal Alias", "album_ids": [40], "album_count": 1},
            ],
            [],
        ),
    )

    sidebar_payload = repository.build_root_sidebar_payload()

    assert sidebar_payload["artists_sidebar"] == [
        {"artist": "Neal Morse", "artist_display": "Neal Morse", "count": 1},
        {
            "artist": "Neal Morse & The Resonance",
            "artist_display": "Neal Morse & The Resonance",
            "count": 1,
        },
        {"artist": "Signal", "artist_display": "Signal", "count": 2},
    ]
    assert sidebar_payload["artist_count"] == 3
    assert sidebar_payload["album_count"] == 4

    def album_row(artist_id, artist_name, album_id, album_key):
        return {
            "artist_id": artist_id,
            "artist_name": artist_name,
            "album_id": album_id,
            "album_key": album_key,
            "album_title": album_key.replace("-", " ").title(),
            "album_release_year": 2020,
            "album_cover_path": None,
            "track_count": 1,
            "total_duration_seconds": 60,
            "album_metadata": {"album_artist": artist_name},
        }

    monkeypatch.setattr(
        repository,
        "_load_root_album_browse_rows",
        lambda _state: [
            album_row(1, "Neal Morse", 10, "neal-solo"),
            album_row(2, "Neal Morse & The Resonance", 20, "resonance-collaboration"),
            album_row(3, "Signal", 30, "signal-canonical"),
            album_row(4, "Signal Alias", 40, "signal-alias"),
        ],
    )

    full_payload = repository.build_root_album_browse_payload()

    assert [group["artist"] for group in full_payload["artist_groups"]] == [
        "Neal Morse",
        "Neal Morse & The Resonance",
        "Signal",
    ]
    assert {
        group["artist"]: [album["key"] for album in group["albums"]]
        for group in full_payload["artist_groups"]
    } == {
        "Neal Morse": ["neal-solo"],
        "Neal Morse & The Resonance": ["resonance-collaboration"],
        "Signal": ["signal-alias", "signal-canonical"],
    }
    assert full_payload["artists_sidebar"] == [
        {"artist": "Neal Morse", "artist_display": "Neal Morse", "count": 1},
        {
            "artist": "Neal Morse & The Resonance",
            "artist_display": "Neal Morse & The Resonance",
            "count": 1,
        },
        {"artist": "Signal", "artist_display": "Signal", "count": 2},
    ]
    assert full_payload["artist_count"] == 3
    assert full_payload["album_count"] == 4


def test_root_startup_payload_keeps_full_library_eligibility_at_album_grain():
    from music_app.services.library_browse_postgres import _root_startup_payload_sql

    compact_sql = " ".join(_root_startup_payload_sql(6).split())
    assert "eligible_album_ids as materialized (" in compact_sql
    album_eligibility_sql = compact_sql.split(
        "eligible_album_ids as materialized (",
        1,
    )[1].split(
        "), artist_album_rows as materialized (",
        1,
    )[0]

    assert "select distinct library.local_tracks.library_id, library.local_tracks.album_id" in album_eligibility_sql
    assert "library.local_tracks.id as track_id" not in album_eligibility_sql
    assert "max(library.local_tracks.duration_seconds)" not in album_eligibility_sql
    assert "join eligible_album_ids" in compact_sql


def test_root_startup_payload_limits_track_rollups_to_matched_preview_albums():
    from music_app.services.library_browse_postgres import _root_startup_payload_sql

    compact_sql = " ".join(_root_startup_payload_sql(6).split())
    assert "preview_eligible_album_tracks as materialized (" in compact_sql
    preview_eligibility_sql = compact_sql.split(
        "preview_eligible_album_tracks as materialized (",
        1,
    )[1].split(
        "), track_rollups as (",
        1,
    )[0]

    assert "join matched_album_rows" in preview_eligibility_sql
    assert "library.local_tracks.id as track_id" in preview_eligibility_sql
    assert "max(library.local_tracks.duration_seconds) as duration_seconds" in preview_eligibility_sql
    track_rollup_sql = compact_sql.split(
        "), track_rollups as (",
        1,
    )[1].split(
        "), preview_rows as (",
        1,
    )[0]
    assert "from preview_eligible_album_tracks" in track_rollup_sql
    assert "join matched_album_rows" not in track_rollup_sql


def test_root_startup_payload_preserves_override_precedence_for_both_eligibility_tiers():
    from music_app.services.library_browse_postgres import _root_startup_payload_sql

    compact_sql = " ".join(_root_startup_payload_sql(6).lower().split())

    assert compact_sql.count("library.local_track_files.scan_cache_stale is false") == 2
    assert compact_sql.count("left join library.exception_overrides as path_override") == 2
    assert compact_sql.count("left join track_override_defaults as track_override") == 2
    assert compact_sql.count("and path_override.id is null") == 2
    assert compact_sql.count("when path_override.override_payload ? 'exception_type'") == 2
    assert compact_sql.count("when track_override.override_payload ? 'exception_type'") == 2
    assert compact_sql.count(
        "not in ('interview', 'non-album rarity', 'non album rarity', 'custom collection')"
    ) == 2


def test_root_startup_payload_keeps_canonical_ranking_and_one_snapshot_json_result():
    from music_app.services.library_browse_postgres import _root_startup_payload_sql

    compact_sql = " ".join(_root_startup_payload_sql(6).split())

    assert "dense_rank() over" in compact_sql
    assert "canonical_artist_rank <= 6" in compact_sql
    assert "canonical_artist_sort_values as (" in compact_sql
    assert "min(coalesce(nullif(visible_artists.artist_sort_name, ''), visible_artists.canonical_artist_name)) as canonical_sort_name" in compact_sql
    assert "lower(canonical_artist_sort_values.canonical_sort_name)" in compact_sql
    assert "ranked_canonical_artists.canonical_artist_name = visible_artists.canonical_artist_name" in compact_sql
    assert "limit 6" not in compact_sql
    assert "to_jsonb(root_sidebar_rows)" in compact_sql
    assert "to_jsonb(preview_rows)" in compact_sql


def test_postgres_selected_artist_payload_applies_category_filter_params():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    captured_params: list[dict[str, object]] = []

    class FakeCursor:
        def fetchall(self):
            return []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, _sql, params=None):
            captured_params.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "Broadcast", "category": ["hoard"]},
    )

    assert payload["selected_artist"] == "Broadcast"
    assert payload["album_count"] == 0
    assert payload["artist_count"] == 0
    assert payload["artist_groups"] == []
    assert next(params for params in captured_params if "artist_keys" in params) == {
        "artist_keys": ["broadcast"],
        "category_count": 1,
        "visible_categories": ["hoard"],
    }


@pytest.mark.parametrize("include_library_wide", [False, True])
def test_postgres_library_browse_builds_direct_album_search_payload(monkeypatch, include_library_wide):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed: list[object] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                    },
                    "track_id": 1001,
                    "track_key": "broadcast-tender-buttons-01",
                    "track_title": "I Found the F",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 145,
                    "file_private_path": r"D:\Music\Broadcast\Tender Buttons\01 - I Found the F.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
                {
                    "artist_id": 11,
                    "artist_name": "Tender Forever",
                    "artist_sort_name": "Tender Forever",
                    "album_id": 102,
                    "album_key": "tender-forever-no-snare",
                    "album_title": "No Snare",
                    "album_release_year": 2010,
                    "album_cover_path": None,
                    "album_metadata": {},
                    "track_id": 1002,
                    "track_key": "tender-forever-no-snare-01",
                    "track_title": "Tiny Heart",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 60,
                    "file_private_path": r"D:\Music\Tender Forever\No Snare\01 - Tiny Heart.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )

    if include_library_wide:
        def load_entries(**kwargs):
            assert kwargs["include_library_wide"] is True
            assert kwargs["query"] == "tender"
            assert kwargs["visible_artist_names"] == ["Tender Forever"]
            return [], [{"title": "Tender loose track", "artist": "Broadcast"}]
        monkeypatch.setattr(repository, "_load_non_album_entries", load_entries)
        monkeypatch.setattr("music_app.services.library_browse_postgres.build_non_album_track_list", lambda entries, **kwargs: entries)

    payload = repository.build_search_payload(
        query_params={
            "surface": "albums",
            "q": "tender",
            **({"include_non_album": "1", "include_library_wide_non_album": "1"} if include_library_wide else {}),
            "gallery_display": "list",
            "category": ["main_library"],
        },
    )

    assert payload["query"] == "tender"
    assert payload["selected_artist"] == "Tender Forever"
    assert payload["all_artists_active"] is False
    assert payload["primary_filter_active"] is False
    assert payload["payload_tier"] == "full"
    assert payload["persistence_backend"] == "postgres"
    assert payload["persistence_seam"] == "library_browse"
    assert payload["view_data_source"] == "postgres_library_browse"
    assert payload["gallery_display_mode"] == "list"
    assert payload["visible_library_categories"] == ["main_library"]
    assert payload["related_artists"] == []
    assert payload["family_artist_groups"] == []
    assert payload["artist_family_filters"] == [{
        "family_tag_ref": "artist-family:tenderforever",
        "display_name": "Tender Forever",
        "variation_names": ["Tender Forever"],
        "is_selected_artist": True,
    }]
    assert payload["related_filter_artists"] == []
    assert payload["listen_through_scope_candidates"]["artist"]["artist_ref"] == "Tender Forever"
    assert payload["listen_through_scope_candidates"]["artist_family"]["selected_artist_ref"] == "Tender Forever"
    assert payload["non_album_tracks"] == []
    if include_library_wide:
        assert payload["library_non_album_tracks"] == [{"title": "Tender loose track", "artist": "Broadcast"}]
    assert payload["album_count"] == 1
    assert payload["artist_count"] == 2
    assert [group["artist"] for group in payload["artist_groups"]] == ["Tender Forever"]
    assert payload["primary_artist_groups"] == payload["artist_groups"]
    assert [album["name"] for album in payload["artist_groups"][0]["albums"]] == ["No Snare"]
    # The best match drives the gallery and selection; the tree stays alphabetical.
    assert payload["artists_sidebar"] == [
        {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
        {"artist": "Tender Forever", "artist_display": "Tender Forever", "count": 1},
    ]
    assert payload["search_context"] == {
        "transport": "view_data",
        "response_kind": "legacy_artist_gallery",
        "committed_query": "tender",
        "result_surface": {
            "kind": "grouped_artist_results",
            "group_order": ["direct_matches", "related_matches"],
            "default_selection_behavior": "explicit_result_selection",
        },
        "result_groups": {
            "direct_matches": ["Tender Forever", "Broadcast"],
            "related_matches": [],
        },
        "search_filters": payload["search_filters"],
        "selected_artist": "Tender Forever",
        "selected_artist_source": "auto_top_match",
        "direct_match_artists": ["Tender Forever", "Broadcast"],
        "artist_name_match_artists": ["Tender Forever"],
        "related_match_artists": [],
        "artist_name_match_artists": ["Tender Forever"],
    }

    assert str(executed[0]).strip() == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    search_sql_index = next(
        index
        for index, statement in enumerate(executed)
        if isinstance(statement, str)
        and "visible_album_ids as materialized" in statement
    )
    assert executed[search_sql_index + 1] == {
        "query_like": "%tender%",
        "query_latin_like": "%tender%",
        "query_utf8_prefilter": "tender",
        "include_missing": True,
        "search_artist_keys": [],
        "category_count": 1,
        "visible_categories": ["main_library"],
    }
    sql = " ".join(str(executed[search_sql_index]).split())
    assert "visible_album_ids as materialized" in sql.lower()
    assert "matched_album_ids as materialized" in sql.lower()
    assert "lower(btrim(coalesce(library.local_albums.title, ''))) like lower(%(query_like)s)" in sql
    assert "library.fold_search_accents(library.local_artists.name) like library.fold_search_accents(%(query_like)s)" in sql
    assert (
        "library.fold_search_accents(library.local_albums.metadata ->> 'album_artist') "
        "like library.fold_search_accents(%(query_like)s)"
    ) in sql
    assert "credited_album_artist_matches as materialized" in sql.lower()
    assert "credited_raw_artist_matches as materialized" in sql.lower()
    assert (
        "library.fold_search_accents(library.local_albums.metadata ->> 'artists') "
        "like library.fold_search_accents(%(query_like)s)"
    ) in sql
    assert "lower(btrim(coalesce(library.local_tracks.title, ''))) like lower(%(query_like)s)" in sql
    assert "like lower(%(query_like)s)" in sql
    assert "regexp_replace(" in sql
    compact_sql = " ".join(sql.split())
    assert "from file_name_matches join library.local_tracks" in compact_sql
    assert "library.local_artists.id = library.local_album_featured_artists.artist_id" in compact_sql


def test_search_preview_sql_scopes_missing_candidates_to_bootstrap_library():
    from music_app.services.library_browse_postgres import _search_preview_sql

    sql = " ".join(_search_preview_sql().split()).lower()
    missing_candidates = sql.split(
        "missing_album_ids as materialized (", 1
    )[1].split("missing_album_featured_artists as (", 1)[0]

    assert "join bootstrap_context" in missing_candidates
    assert (
        "bootstrap_context.library_id = search_candidate_album_ids.library_id"
        in missing_candidates
    )


def test_search_preview_sql_matches_disc_subtitles_through_their_own_index():
    from music_app.services.library_browse_postgres import _search_preview_sql

    for use_utf8_prefilter in (False, True):
        sql = " ".join(_search_preview_sql(use_utf8_prefilter=use_utf8_prefilter).split()).lower()
        file_matches = sql.split("file_name_matches as materialized (", 1)[1].split(
            "matched_track_album_ids as materialized (", 1
        )[0]
        # A disc subtitle (CD name) finds every track on that disc. It is its own
        # branch so the file-path prefilter never hides it and it never reads every
        # file's metadata: the partial index from migration 0118 serves it.
        path_clause, subtitle_clause = file_matches.split(" union ", 1)
        assert "disc_subtitle" not in path_clause
        assert (
            "where btrim(library.local_track_files.metadata #>> "
            "'{scan_cache,file_entry,disc_subtitle}') <> ''"
        ) in subtitle_clause
        assert "like lower(%(query_like)s)" in subtitle_clause
        assert ("search_utf8_hex" in subtitle_clause) is use_utf8_prefilter


def test_search_preview_sql_does_not_match_folder_paths():
    from music_app.services.library_browse_postgres import _search_preview_sql

    sql = " ".join(_search_preview_sql().split()).lower()
    file_matches = sql.split("file_name_matches as materialized (", 1)[1].split(
        "matched_track_album_ids as materialized (", 1
    )[0]

    assert "library.local_track_files.relative_path" not in file_matches
    assert "regexp_replace(coalesce(library.local_track_files.private_path" in file_matches


def test_search_preview_sql_separates_active_and_stale_filename_matches():
    from music_app.services.library_browse_postgres import _search_preview_sql

    sql = " ".join(_search_preview_sql().split()).lower()
    filename_matches = sql.split("file_name_matches as materialized (", 1)[1].split(
        "matched_track_album_ids as materialized (", 1
    )[0]
    active_matches = sql.split("matched_track_album_ids as materialized (", 1)[1].split(
        "search_candidate_album_ids as materialized (", 1
    )[0]
    missing_matches = sql.split("missing_album_ids as materialized (", 1)[1].split(
        "missing_album_featured_artists as (", 1
    )[0]

    assert "library.local_track_files.scan_cache_stale" in filename_matches
    assert "file_name_matches.scan_cache_stale is false" in active_matches
    assert "file_name_matches.scan_cache_stale is true" in missing_matches


def test_postgres_direct_search_queues_visible_covers_before_family_and_non_album_work(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    events: list[str] = []
    queue_limits: list[int] = []
    queue_priorities: list[str] = []
    original_search_artist_groups = browse_module._search_artist_groups

    def record_search_artist_groups(rows, *, query=""):
        events.append("search_artist_groups")
        return original_search_artist_groups(rows, query=query)

    def record_cover_queue(
        _config,
        _artist_groups,
        *,
        limit=browse_module._DISPLAY_COVER_QUEUE_LIMIT,
        priority="background",
    ):
        events.append("cover_queue")
        queue_limits.append(limit)
        queue_priorities.append(priority)

    def record_family_projection(*_args, **_kwargs):
        events.append("family_projection")
        return {
            "family_artists": [],
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
        }

    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: None,
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {"alias_to_canonical": {}, "canonical_to_aliases": {}},
    )
    monkeypatch.setattr(repository, "_load_keyed_alias_maps", lambda _query, **_kwargs: {"alias_to_canonical": {}, "canonical_to_aliases": {}})
    monkeypatch.setattr(repository, "_load_exact_artist_match", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: [
            _browse_album_row(
                artist="Broadcast",
                album_id=10,
                album_key="broadcast-tender-buttons",
                title="Tender Buttons",
            )
        ],
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        repository,
        "_load_non_album_entries",
        lambda **_kwargs: events.append("non_album") or [],
    )
    monkeypatch.setattr(repository, "queue_settings_projection_prewarm", lambda: events.append("settings_prewarm"))
    monkeypatch.setattr(browse_module, "_search_artist_groups", record_search_artist_groups)
    monkeypatch.setattr(browse_module, "_queue_display_cover_variants_for_groups", record_cover_queue)
    monkeypatch.setattr(browse_module, "_selected_artist_family_context_from_state", record_family_projection)

    payload = repository._build_search_payload_from_snapshot(
        query_params={"surface": "albums", "q": "tender", "include_non_album": "1"},
        connection=_EmptyMissingAlbumConnection(),
    )

    assert payload["query"] == "tender"
    first_queue_index = events.index("cover_queue")
    assert first_queue_index == events.index("search_artist_groups") + 1
    assert first_queue_index < events.index("family_projection")
    assert first_queue_index < events.index("non_album")
    assert events.count("cover_queue") == 2
    assert queue_limits == [1, browse_module._DISPLAY_COVER_QUEUE_LIMIT]
    assert queue_priorities == ["interactive", "background"]
    assert events[-1] == "cover_queue"
    assert "settings_prewarm" not in events


def test_postgres_search_payload_groups_featured_artist_results_without_rewriting_album_artist_credit():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed: list[object] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 20,
                    "artist_name": "Guest Singer",
                    "artist_sort_name": "Guest Singer",
                    "album_id": 103,
                    "album_key": "primary-artist-collab-record",
                    "album_title": "Collab Record",
                    "album_release_year": 2024,
                    "album_cover_path": None,
                    "album_metadata": {
                        "album_artist": "Primary Artist",
                        "artists": ["Primary Artist", "Guest Singer"],
                    },
                    "track_id": 2001,
                    "track_key": "collab-record-01",
                    "track_title": "Guest Spotlight",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 180,
                    "file_private_path": r"D:\Music\Primary Artist\Collab Record\01 - Guest Spotlight.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )

    payload = repository.build_search_payload(
        query_params={"surface": "albums", "q": "guest", "category": ["main_library"]},
    )

    assert [group["artist"] for group in payload["artist_groups"]] == ["Guest Singer"]
    assert payload["artist_groups"][0]["albums"][0]["album_artist"] == "Primary Artist"
    assert payload["search_context"]["direct_match_artists"] == ["Guest Singer"]
    compact_sql = " ".join(next(
        statement
        for statement in executed
        if isinstance(statement, str)
        and "visible_album_ids as materialized" in statement
    ).split())
    assert "library.local_artists.id = library.local_album_featured_artists.artist_id" in compact_sql


def test_postgres_selected_artist_payload_prefers_family_projection_table(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services import library_browse_postgres as library_browse_postgres_module

    PostgresLibraryBrowseRepository = library_browse_postgres_module.PostgresLibraryBrowseRepository

    projection_connectors: list[object] = []

    def fake_load_selected_artist_family_projection(config, selected_artist, **kwargs):
        projection_connectors.append(kwargs.get("connect"))
        return {
            "family_artists": ["Trish Keenan", "James Cargill"],
            "relations_last_built": 0.0,
            "loaded": True,
        }

    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        fake_load_selected_artist_family_projection,
    )
    class FakeCursor:
        def fetchone(self):
            return None

        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                    },
                    "track_id": 1001,
                    "track_key": "broadcast-tender-buttons-01",
                    "track_title": "I Found the F",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 145,
                    "file_private_path": r"D:\Music\Broadcast\Tender Buttons\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                }
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            return FakeCursor()

    def fake_connect(_database_url):
        return FakeConnection()

    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "MUSIC_DIR": r"D:\Music",
        },
        connect=fake_connect,
        album_ratings_service=_EmptyAlbumRatingsService(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "broadcast", "surface": "albums"},
        library_state={"relation_views": {}},
    )

    assert payload["selected_artist"] == "Broadcast"
    assert payload["related_artists"] == []
    assert projection_connectors == [fake_connect]


def test_postgres_selected_artist_payload_builds_family_groups_from_projection_names(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda config, selected_artist, **_kwargs: {
            "family_artists": ["Trish Keenan", "James Cargill"],
            "relations_last_built": 0.0,
            "loaded": True,
        },
    )

    primary_rows = [
        {
            "artist_id": 10,
            "artist_name": "Broadcast",
            "artist_sort_name": "Broadcast",
            "album_id": 101,
            "album_key": "broadcast-tender-buttons",
            "album_title": "Tender Buttons",
            "album_release_year": 2005,
            "album_cover_path": "covers/tender.jpg",
            "album_metadata": {
                "album_artist": "Broadcast",
                "artists": ["Broadcast"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_id": 1001,
            "track_key": "broadcast-tender-buttons-01",
            "track_title": "I Found the F",
            "disc_number": 1,
            "track_number": 1,
            "duration_seconds": 145,
            "file_private_path": r"D:\Music\Broadcast\Tender Buttons\01.flac",
            "file_library_root_id": 1,
            "file_library_root_category": "main_library",
        },
    ]
    family_rows = [
        {
            "artist_id": 11,
            "artist_name": "Trish Keenan",
            "artist_sort_name": "Trish Keenan",
            "album_id": 201,
            "album_key": "trish-keenan-test-album",
            "album_title": "Test Family Album",
            "album_release_year": 2010,
            "album_cover_path": "covers/trish.jpg",
            "album_metadata": {
                "album_artist": "Trish Keenan",
                "artists": ["Trish Keenan"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_count": 8,
            "total_duration_seconds": 1800,
        },
        {
            "artist_id": 12,
            "artist_name": "James Cargill",
            "artist_sort_name": "James Cargill",
            "album_id": 202,
            "album_key": "james-cargill-test-album",
            "album_title": "Another Family Album",
            "album_release_year": 2012,
            "album_cover_path": "covers/james.jpg",
            "album_metadata": {
                "album_artist": "James Cargill",
                "artists": ["James Cargill"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_count": 6,
            "total_duration_seconds": 1500,
        },
    ]

    class FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return list(self._rows)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            if params and "artist_names" in params:
                return FakeCursor(family_rows)
            return FakeCursor(primary_rows)

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "broadcast", "surface": "albums"},
        library_state={"relation_views": {}},
    )

    assert payload["selected_artist"] == "Broadcast"
    assert payload["related_artists"] == ["Trish Keenan", "James Cargill"]
    assert [group["artist"] for group in payload["primary_artist_groups"]] == ["Broadcast"]
    assert [group["artist"] for group in payload["family_artist_groups"]] == ["Trish Keenan", "James Cargill"]
    assert payload["payload_tier"] == "full"
    assert payload["primary_artist_groups"][0]["albums"][0]["preview_only"] is False
    assert all(
        album["preview_only"] is True
        for group in payload["family_artist_groups"]
        for album in group["albums"]
    )
    assert [group["artist"] for group in payload["artist_groups"]] == [
        "Broadcast",
        "Trish Keenan",
        "James Cargill",
    ]
    assert [item["display_name"] for item in payload["artist_family_filters"]] == [
        "Broadcast",
        "Trish Keenan",
        "James Cargill",
    ]
    assert payload["listen_through_scope_candidates"]["artist"]["artist_ref"] == "Broadcast"
    assert payload["listen_through_scope_candidates"]["artist_family"]["selected_artist_ref"] == "Broadcast"


def test_postgres_selected_artist_payload_keeps_family_group_when_album_artist_style_differs(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda config, selected_artist, **_kwargs: {
            "family_artists": ["Emerson, Lake & Palmer", "Emerson, Lake & Powell"],
            "relations_last_built": 100.0,
            "loaded": True,
            "alias_to_canonical": {
                "3": "3",
                "Emerson, Lake & Palmer": "Emerson, Lake & Palmer",
                "Emerson, Lake & Powell": "Emerson, Lake & Powell",
            },
            "canonical_to_aliases": {
                "3": ["3"],
                "Emerson, Lake & Palmer": ["Emerson, Lake & Palmer"],
                "Emerson, Lake & Powell": ["Emerson, Lake & Powell"],
            },
        },
    )

    primary_rows = [
        {
            "artist_id": 3,
            "artist_name": "3",
            "artist_sort_name": "3",
            "album_id": 301,
            "album_key": "3::to-the-power-of-three",
            "album_title": "To The Power Of Three",
            "album_release_year": 1988,
            "album_cover_path": "covers/3.jpg",
            "album_metadata": {
                "album_artist": "3",
                "artists": ["3"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_id": 30101,
            "track_key": "3::to-the-power-of-three::01",
            "track_title": "Talkin' Bout",
            "disc_number": 1,
            "track_number": 1,
            "duration_seconds": 226,
            "file_private_path": r"D:\Music\3\To The Power Of Three\01.flac",
            "file_library_root_id": 1,
            "file_library_root_category": "main_library",
            "file_entry": {},
            "track_count": 8,
            "total_duration_seconds": 2267,
        },
    ]
    family_rows = [
        {
            "artist_id": 30,
            "artist_name": "Emerson, Lake & Palmer",
            "artist_sort_name": "Emerson, Lake & Palmer",
            "album_id": 401,
            "album_key": "emerson-lake-palmer::tarkus",
            "album_title": "Tarkus",
            "album_release_year": 1971,
            "album_cover_path": "covers/tarkus.jpg",
            "album_metadata": {
                "album_artist": "Emerson Lake & Palmer",
                "artists": ["Emerson, Lake & Palmer"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_count": 7,
            "total_duration_seconds": 2300,
        },
        {
            "artist_id": 30,
            "artist_name": "Emerson, Lake & Palmer",
            "artist_sort_name": "Emerson, Lake & Palmer",
            "album_id": 402,
            "album_key": "emerson-lake-palmer::trilogy",
            "album_title": "Trilogy",
            "album_release_year": 1972,
            "album_cover_path": "covers/trilogy.jpg",
            "album_metadata": {
                "album_artist": "Emerson, Lake & Palmer",
                "artists": ["Emerson, Lake & Palmer"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_count": 9,
            "total_duration_seconds": 2500,
        },
        {
            "artist_id": 31,
            "artist_name": "Emerson, Lake & Powell",
            "artist_sort_name": "Emerson, Lake & Powell",
            "album_id": 501,
            "album_key": "emerson-lake-powell::emerson-lake-powell",
            "album_title": "Emerson, Lake & Powell",
            "album_release_year": 1986,
            "album_cover_path": "covers/powell.jpg",
            "album_metadata": {
                "album_artist": "Emerson, Lake & Powell",
                "artists": ["Emerson, Lake & Powell"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_count": 8,
            "total_duration_seconds": 2200,
        },
    ]

    class FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return list(self._rows)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, _sql, params=None):
            if params and "artist_names" in params:
                return FakeCursor(family_rows)
            return FakeCursor(primary_rows)

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "3", "surface": "albums"},
        library_state={"relation_views": {}},
    )

    assert payload["selected_artist"] == "3"
    assert payload["related_artists"] == ["Emerson, Lake & Palmer", "Emerson, Lake & Powell"]
    assert [item["display_name"] for item in payload["artist_family_filters"]] == [
        "3",
        "Emerson, Lake & Palmer",
        "Emerson, Lake & Powell",
    ]
    assert [group["artist"] for group in payload["family_artist_groups"]] == [
        "Emerson, Lake & Palmer",
        "Emerson, Lake & Powell",
    ]
    assert [group["artist_display"] for group in payload["family_artist_groups"]] == [
        "Emerson, Lake & Palmer",
        "Emerson, Lake & Powell",
    ]
    assert [group["family_tag_ref"] for group in payload["family_artist_groups"]] == [
        "artist-family:emersonlakepalmer",
        "artist-family:emersonlakepowell",
    ]
    assert [len(group["albums"]) for group in payload["family_artist_groups"]] == [2, 1]
    assert [group["artist"] for group in payload["artist_groups"]] == [
        "3",
        "Emerson, Lake & Palmer",
        "Emerson, Lake & Powell",
    ]
    assert payload["album_count"] == 4


def test_postgres_selected_artist_payload_filters_family_groups_from_query_params(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda config, selected_artist, **_kwargs: {
            "family_artists": ["Trish Keenan", "James Cargill"],
            "relations_last_built": 0.0,
            "loaded": True,
            "alias_to_canonical": {
                "Broadcast": "Broadcast",
                "Trish Keenan": "Trish Keenan",
                "James Cargill": "James Cargill",
            },
            "canonical_to_aliases": {
                "Broadcast": ["Broadcast"],
                "Trish Keenan": ["Trish Keenan"],
                "James Cargill": ["James Cargill"],
            },
        },
    )

    primary_rows = [
        {
            "artist_id": 10,
            "artist_name": "Broadcast",
            "artist_sort_name": "Broadcast",
            "album_id": 101,
            "album_key": "broadcast-tender-buttons",
            "album_title": "Tender Buttons",
            "album_release_year": 2005,
            "album_cover_path": "covers/tender.jpg",
            "album_metadata": {
                "album_artist": "Broadcast",
                "artists": ["Broadcast"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_id": 1001,
            "track_key": "broadcast-tender-buttons-01",
            "track_title": "I Found the F",
            "disc_number": 1,
            "track_number": 1,
            "duration_seconds": 145,
            "file_private_path": r"D:\Music\Broadcast\Tender Buttons\01.flac",
            "file_library_root_id": 1,
            "file_library_root_category": "main_library",
        },
    ]
    family_rows = [
        {
            "artist_id": 11,
            "artist_name": "Trish Keenan",
            "artist_sort_name": "Trish Keenan",
            "album_id": 201,
            "album_key": "trish-keenan-test-album",
            "album_title": "Test Family Album",
            "album_release_year": 2010,
            "album_cover_path": "covers/trish.jpg",
            "album_metadata": {
                "album_artist": "Trish Keenan",
                "artists": ["Trish Keenan"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_count": 8,
            "total_duration_seconds": 1800,
        },
        {
            "artist_id": 12,
            "artist_name": "James Cargill",
            "artist_sort_name": "James Cargill",
            "album_id": 202,
            "album_key": "james-cargill-test-album",
            "album_title": "Another Family Album",
            "album_release_year": 2012,
            "album_cover_path": "covers/james.jpg",
            "album_metadata": {
                "album_artist": "James Cargill",
                "artists": ["James Cargill"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_count": 6,
            "total_duration_seconds": 1500,
        },
    ]

    class FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return list(self._rows)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            if params and "artist_names" in params:
                return FakeCursor(family_rows)
            return FakeCursor(primary_rows)

    def fake_connect(_database_url):
        return FakeConnection()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=fake_connect,
    )

    payload = repository.build_selected_artist_payload(
        query_params={
            "artist": "broadcast",
            "surface": "albums",
            "related_artist": ["James Cargill"],
        },
        library_state={"relation_views": {}},
    )

    assert payload["selected_artist"] == "Broadcast"
    assert payload["related_artists"] == ["Trish Keenan", "James Cargill"]
    assert [
        family_filter["display_name"]
        for family_filter in payload["artist_family_filters"]
    ] == ["Broadcast", "Trish Keenan", "James Cargill"]
    assert payload["related_filter_artists"] == ["James Cargill"]
    assert payload["primary_filter_active"] is False
    assert payload["primary_artist_groups"] == []
    assert [group["artist"] for group in payload["family_artist_groups"]] == [
        "James Cargill",
    ]
    assert [group["artist"] for group in payload["related_filter_base_primary_groups"]] == [
        "Broadcast"
    ]
    assert [group["artist"] for group in payload["related_filter_base_family_groups"]] == [
        "Trish Keenan",
        "James Cargill",
    ]
    assert [group["artist"] for group in payload["artist_groups"]] == ["James Cargill"]


def test_postgres_selected_artist_payload_primary_filter_hides_family_groups_when_no_related_artist(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda config, selected_artist, **_kwargs: {
            "family_artists": ["Trish Keenan"],
            "relations_last_built": 0.0,
            "loaded": True,
            "alias_to_canonical": {
                "Broadcast": "Broadcast",
                "Trish Keenan": "Trish Keenan",
            },
            "canonical_to_aliases": {
                "Broadcast": ["Broadcast"],
                "Trish Keenan": ["Trish Keenan"],
            },
        },
    )

    primary_rows = [
        {
            "artist_id": 10,
            "artist_name": "Broadcast",
            "artist_sort_name": "Broadcast",
            "album_id": 101,
            "album_key": "broadcast-tender-buttons",
            "album_title": "Tender Buttons",
            "album_release_year": 2005,
            "album_cover_path": "covers/tender.jpg",
            "album_metadata": {
                "album_artist": "Broadcast",
                "artists": ["Broadcast"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_id": 1001,
            "track_key": "broadcast-tender-buttons-01",
            "track_title": "I Found the F",
            "disc_number": 1,
            "track_number": 1,
            "duration_seconds": 145,
            "file_private_path": r"D:\Music\Broadcast\Tender Buttons\01.flac",
            "file_library_root_id": 1,
            "file_library_root_category": "main_library",
        },
    ]
    family_rows = [
        {
            "artist_id": 11,
            "artist_name": "Trish Keenan",
            "artist_sort_name": "Trish Keenan",
            "album_id": 201,
            "album_key": "trish-keenan-test-album",
            "album_title": "Test Family Album",
            "album_release_year": 2010,
            "album_cover_path": "covers/trish.jpg",
            "album_metadata": {
                "album_artist": "Trish Keenan",
                "artists": ["Trish Keenan"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_count": 8,
            "total_duration_seconds": 1800,
        },
    ]

    class FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return list(self._rows)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            if params and "artist_names" in params:
                return FakeCursor(family_rows)
            return FakeCursor(primary_rows)

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={
            "artist": "broadcast",
            "surface": "albums",
            "primary_filter": "1",
        },
        library_state={"relation_views": {}},
    )

    assert payload["selected_artist"] == "Broadcast"
    assert payload["related_filter_artists"] == []
    assert payload["primary_filter_active"] is True
    assert [group["artist"] for group in payload["primary_artist_groups"]] == ["Broadcast"]
    assert payload["family_artist_groups"] == []
    assert [group["artist"] for group in payload["related_filter_base_primary_groups"]] == [
        "Broadcast"
    ]
    assert [group["artist"] for group in payload["related_filter_base_family_groups"]] == [
        "Trish Keenan"
    ]
    assert [group["artist"] for group in payload["artist_groups"]] == ["Broadcast"]


def test_postgres_selected_artist_payload_does_not_repair_loaded_empty_projection_from_runtime_cache(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services import library_browse_postgres as library_browse_postgres_module

    PostgresLibraryBrowseRepository = library_browse_postgres_module.PostgresLibraryBrowseRepository

    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda config, selected_artist, **_kwargs: {
            "family_artists": [],
            "relations_last_built": 0.0,
            "loaded": True,
        },
    )
    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                    },
                    "track_id": 1001,
                    "track_key": "broadcast-tender-buttons-01",
                    "track_title": "I Found the F",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 180,
                    "file_private_path": r"D:\Music\Broadcast\Tender Buttons\01 - I Found the F.mp3",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, _sql, params=None):
            requested_artists = list((params or {}).get("artist_names") or [])
            if requested_artists == ["The Focus Group"]:
                return type("FamilyCursor", (), {
                    "fetchall": lambda self: [
                        {
                            "artist_id": 11,
                            "artist_name": "The Focus Group",
                            "artist_sort_name": "The Focus Group",
                            "album_id": 202,
                            "album_key": "the-focus-group-sketches",
                            "album_title": "Sketches and Spells",
                            "album_release_year": 2005,
                            "album_cover_path": "covers/focus-group.jpg",
                            "album_metadata": {
                                "album_artist": "The Focus Group",
                                "artists": ["The Focus Group"],
                            },
                            "track_id": 2001,
                            "track_key": "the-focus-group-sketches-01",
                            "track_title": "Intro",
                            "disc_number": 1,
                            "track_number": 1,
                            "duration_seconds": 120,
                            "file_private_path": r"D:\Music\The Focus Group\Sketches and Spells\01 - Intro.mp3",
                            "file_library_root_id": 1,
                            "file_library_root_category": "main_library",
                        },
                    ]
                })()
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "broadcast", "surface": "albums"},
        library_state={"relation_views": {}},
    )

    assert payload["selected_artist"] == "Broadcast"
    assert payload["related_artists"] == []
    assert payload["family_artist_groups"] == []
    assert [item["display_name"] for item in payload["artist_family_filters"]] == ["Broadcast"]
def test_postgres_selected_artist_payload_omit_sidebar_uses_persisted_projection_without_runtime_cache(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services import library_browse_postgres as library_browse_postgres_module

    PostgresLibraryBrowseRepository = library_browse_postgres_module.PostgresLibraryBrowseRepository

    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda config, selected_artist, **_kwargs: {
            "family_artists": [],
            "relations_last_built": 0.0,
            "loaded": True,
        },
    )
    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                    },
                    "track_id": 1001,
                    "track_key": "broadcast-tender-buttons-01",
                    "track_title": "I Found the F",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 180,
                    "file_private_path": r"D:\Music\Broadcast\Tender Buttons\01 - I Found the F.mp3",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, _sql, _params=None):
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "broadcast", "surface": "albums", "omit_sidebar": "1"},
        library_state={"relation_views": {}},
    )

    assert payload["selected_artist"] == "Broadcast"
    assert payload["related_artists"] == []
    assert payload["family_artist_groups"] == []
    assert "artists_sidebar" not in payload


def test_postgres_selected_artist_payload_preserves_query_context():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "БИ-2",
                    "artist_sort_name": "БИ-2",
                    "album_id": 101,
                    "album_key": "bi2-allitluia",
                    "album_title": "Аллилуйя",
                    "album_release_year": 2022,
                    "album_cover_path": "covers/bi2.jpg",
                    "album_metadata": {
                        "album_artist": "БИ-2",
                        "artists": ["БИ-2"],
                    },
                    "track_id": 1001,
                    "track_key": "bi2-allitluia-01",
                    "track_title": "Пекло",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 220,
                    "file_private_path": r"D:\Music\BI-2\Аллилуйя\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, _sql, params=None):
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={"surface": "albums", "q": "Ария", "artist": "БИ-2", "omit_sidebar": "1"},
        library_state={},
    )

    assert payload["query"] == "Ария"
    assert payload["selected_artist"] == "БИ-2"
    assert payload["artist_groups"] == []
    assert len(payload["primary_artist_groups"]) == 1
    assert payload["primary_artist_groups"][0]["albums"][0]["preview_only"] is True
    assert "tracks" not in payload["primary_artist_groups"][0]["albums"][0]
    assert payload["search_context"]["committed_query"] == "Ария"
    assert payload["search_context"]["selected_artist"] == "БИ-2"
    assert payload["search_context"]["selected_artist_source"] == "requested_artist"


def test_postgres_selected_artist_query_context_rebuilds_filtered_family_sidebar(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    primary_row = _browse_album_row(
        artist="Neal Morse",
        album_id=1,
        album_key="neal-morse-one",
        title="One",
    )
    family_row = _browse_album_row(
        artist="The Neal Morse Band",
        album_id=2,
        album_key="neal-morse-band-similitude",
        title="The Similitude of a Dream",
    )
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {
            "family_artists": ["The Neal Morse Band"],
            "alias_to_canonical": {
                "Neal Morse": "Neal Morse",
                "The Neal Morse Band": "The Neal Morse Band",
            },
            "canonical_to_aliases": {
                "Neal Morse": ["Neal Morse"],
                "The Neal Morse Band": ["The Neal Morse Band"],
            },
        },
    )
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        repository,
        "_load_selected_artist_preview_rows",
        lambda *_args, **_kwargs: [primary_row],
    )
    monkeypatch.setattr(
        repository,
        "_load_artist_preview_rows",
        lambda *_args, **_kwargs: [family_row],
    )

    search_calls = []

    def load_search_rows(query, _view_state, **_kwargs):
        search_calls.append(query)
        return [primary_row, family_row]

    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        load_search_rows,
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    monkeypatch.setattr(repository, "queue_settings_projection_prewarm", lambda: None)

    payload = repository.build_selected_artist_payload(
        query_params={
            "surface": "albums",
            "q": "neal morse",
            "artist": "Neal Morse",
        },
        library_state={},
    )

    assert payload["selected_artist"] == "Neal Morse"
    assert payload["primary_filter_active"] is False
    assert [group["artist"] for group in payload["family_artist_groups"]] == [
        "The Neal Morse Band"
    ]
    assert [group["artist"] for group in payload["related_filter_base_primary_groups"]] == [
        "Neal Morse"
    ]
    assert [group["artist"] for group in payload["related_filter_base_family_groups"]] == [
        "The Neal Morse Band"
    ]
    assert [item["display_name"] for item in payload["artist_family_filters"]] == [
        "Neal Morse",
        "The Neal Morse Band",
    ]
    assert [item["artist"] for item in payload["artists_sidebar"]] == [
        "Neal Morse",
        "The Neal Morse Band",
    ]
    assert payload["artist_count"] == 2
    assert payload["show_all_artists_sidebar_link"] is False
    assert search_calls == ["neal morse"]


@pytest.mark.parametrize("payload_tier", ["full", "search_preview"])
def test_legacy_search_preview_returns_all_primary_and_family_albums(monkeypatch, payload_tier):
    from music_app.services import library_browse_postgres as browse_module

    primary_rows = [
        _browse_album_row(
            artist="Neal Morse",
            album_id=album_id,
            album_key=f"neal-morse-{album_id}",
            title=f"Album {album_id}",
        )
        for album_id in range(1, 13)
    ]
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {
            "family_artists": ["The Neal Morse Band"],
            "alias_to_canonical": {"Neal Morse": "Neal Morse"},
            "canonical_to_aliases": {"Neal Morse": ["Neal Morse"]},
        },
    )
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        repository,
        "_load_non_album_entries",
        lambda **_kwargs: [],
    )
    complete_family_rows = [
        _browse_album_row(
            artist="The Neal Morse Band",
            album_id=99 + offset,
            album_key=f"family-{offset}",
            title=f"Family Album {offset}",
        )
        for offset in range(2)
    ]
    monkeypatch.setattr(
        repository,
        "_load_artist_preview_rows",
        lambda *_args, **_kwargs: complete_family_rows,
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: [complete_family_rows[0]],
    )

    payload = repository.build_selected_artist_payload(
        query_params={
            "surface": "albums",
            "q": "Morse",
            "artist": "Neal Morse",
            "payload_tier": payload_tier,
            "omit_sidebar": "1",
        },
        _relation_alias_maps={
            "alias_to_canonical": {"Neal Morse": "Neal Morse"},
            "canonical_to_aliases": {"Neal Morse": ["Neal Morse"]},
        },
        _selected_artist_preview_rows=primary_rows,
        _search_missing_album_rows=[],
        _connection=_NoopSearchSnapshotConnection(),
    )

    assert payload["payload_tier"] == "full"
    assert len(payload["primary_artist_groups"][0]["albums"]) == 12
    assert [group["artist"] for group in payload["family_artist_groups"]] == ["The Neal Morse Band"]
    assert len(payload["family_artist_groups"][0]["albums"]) == 2
    assert payload["non_album_tracks"] == []


def test_legacy_non_exact_search_preview_returns_complete_results(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    search_rows = [
        _browse_album_row(
            artist="Devin Townsend",
            album_id=album_id,
            album_key=f"devin-townsend-{album_id}",
            title=f"Devin Album {album_id}",
        )
        for album_id in range(1, 13)
    ]
    alias_maps = {
        "alias_to_canonical": {},
        "canonical_to_aliases": {"Devin Townsend": ["Devin Townsend"]},
        "projection_stale_reason": "",
    }
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {"family_artists": [], **alias_maps},
    )
    connection = _NoopSearchSnapshotConnection()
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    projection_loads = []
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda *, connection=None: projection_loads.append(connection) or alias_maps,
    )
    search_loads: list[bool] = []

    def load_search_rows(*_args, **kwargs):
        search_loads.append(bool(kwargs.get("include_missing", True)))
        return search_rows

    monkeypatch.setattr(repository, "_load_search_rows", load_search_rows)
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        repository,
        "_load_artist_preview_rows",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(
        repository,
        "_load_non_album_entries",
        lambda **_kwargs: [],
    )
    monkeypatch.setattr(
        repository,
        "queue_settings_projection_prewarm",
        lambda: None,
    )

    payload = repository.build_search_payload(
        query_params={
            "surface": "albums",
            "q": "Devin",
            "payload_tier": "search_preview",
            "omit_sidebar": "1",
        },
        library_state={
            "relation_projection_ready": True,
            "relation_views": {
                "alias_to_canonical": alias_maps["alias_to_canonical"],
                "canonical_to_aliases": alias_maps["canonical_to_aliases"],
            },
        },
    )

    assert payload["payload_tier"] == "full"
    assert payload["selected_artist"] == "Devin Townsend"
    assert len(payload["primary_artist_groups"][0]["albums"]) == 12
    assert payload["family_artist_groups"] == []
    assert payload["non_album_tracks"] == []
    assert projection_loads == [connection]
    assert search_loads == [True]


@pytest.mark.parametrize(
    ("query", "canonical_artist"),
    [
        ("Neal Morse", "Neal Morse"),
        ("Devin", "Devin Townsend"),
    ],
)
def test_postgres_search_preview_uses_ready_projection_then_selected_artist_preview(
    monkeypatch,
    query,
    canonical_artist,
):
    from music_app.services import library_browse_postgres as browse_module

    primary_rows = [
        _browse_album_row(
            artist=canonical_artist,
            album_id=album_id,
            album_key=f"selected-artist-{album_id}",
            title=f"Album {album_id}",
        )
        for album_id in range(1, 13)
    ]
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {"family_artists": [], "alias_to_canonical": {query: canonical_artist}, "canonical_to_aliases": {canonical_artist: [query, canonical_artist]}},
    )
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {"alias_to_canonical": {query: canonical_artist}, "canonical_to_aliases": {canonical_artist: [query, canonical_artist]}, "projection_stale_reason": ""},
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda *_args, **_kwargs: pytest.fail("ready projection used live exact query"),
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: primary_rows,
    )
    monkeypatch.setattr(
        repository,
        "_load_selected_artist_preview_rows",
        lambda *_args, **_kwargs: primary_rows,
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])

    payload = repository.build_search_payload(
        query_params={
            "surface": "albums",
            "q": query,
            "category": ["main_library", "new_arrivals", "hoard"],
            "payload_tier": "search_preview",
            "omit_sidebar": "1",
        },
        library_state={},
    )

    assert payload["payload_tier"] == "full"
    assert payload["selected_artist"] == canonical_artist
    assert len(payload["primary_artist_groups"][0]["albums"]) == 12


def test_legacy_search_preview_preserves_partial_results_when_projection_not_ready(
    monkeypatch,
):
    from music_app.services import library_browse_postgres as browse_module

    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_live_relation_alias_maps",
        lambda **_kwargs: pytest.fail("partial search must not rebuild global aliases"),
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda *_a, **_k: "",
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_a, **_k: [
            _browse_album_row(
                artist="Devin Townsend",
                album_id=1,
                album_key="neal-morse-one",
                title="One",
            )
        ],
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])

    payload = repository.build_search_payload(
        query_params={
            "surface": "albums",
            "q": "Devin",
            "payload_tier": "search_preview",
            "omit_sidebar": "1",
        },
        library_state={},
    )

    assert payload["selected_artist"] == "Devin Townsend"


def test_current_projected_partial_search_preview_skips_live_alias_rebuild(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    connection = _NoopSearchSnapshotConnection()
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_artist_search_projection_is_authoritative",
        lambda **_kwargs: True,
        raising=False,
    )
    monkeypatch.setattr(
        repository,
        "_load_live_relation_alias_maps",
        lambda **_kwargs: pytest.fail(
            "a current database-owned projection must prove a partial miss without rebuilding 407k rows"
        ),
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: [
            _browse_album_row(
                artist="Devin Townsend",
                album_id=1,
                album_key="devin-townsend-one",
                title="One",
            )
        ],
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {
            "family_artists": [],
            "relation_views": {},
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
        },
    )
    monkeypatch.setattr(
        browse_module,
        "_queue_display_cover_variants_for_groups",
        lambda *_args, **_kwargs: None,
    )

    payload = repository.build_search_payload(
        query_params={
            "surface": "albums",
            "q": "Devin",
            "payload_tier": "search_preview",
            "omit_sidebar": "1",
        },
        library_state={},
    )

    assert payload["query"] == "Devin"
    assert [group["artist"] for group in payload["artist_groups"]] == [
        "Devin Townsend"
    ]


@pytest.mark.parametrize(
    ("query", "artist"),
    [("Devin", "Devin Townsend"), ("Neal Morse", "Neal Morse")],
)
@pytest.mark.parametrize("preview", [True, False])
def test_matching_stale_projection_search_skips_live_alias_rebuild(
    monkeypatch, query, artist, preview
):
    from music_app.services import library_browse_postgres as browse_module

    connection = _NoopSearchSnapshotConnection()
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
            "projection_stale_reason": "projection_not_ready",
        },
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda *_args, **_kwargs: pytest.fail(
            "matching projection must not enter exact-match fallback"
        ),
    )
    monkeypatch.setattr(repository, "queue_settings_projection_prewarm", lambda: None)

    monkeypatch.setattr(
        repository,
        "_artist_search_projection_is_authoritative",
        lambda **_kwargs: True,
    )
    monkeypatch.setattr(
        repository,
        "_load_live_relation_alias_maps",
        lambda **_kwargs: pytest.fail(
            "a current database-owned projection must prove a partial miss without rebuilding 407k rows"
        ),
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: [
            _browse_album_row(
                artist=artist,
                album_id=1,
                album_key="devin-townsend-one",
                title="One",
            )
        ],
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {
            "family_artists": [],
            "relation_views": {},
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
        },
    )
    monkeypatch.setattr(
        browse_module,
        "_queue_display_cover_variants_for_groups",
        lambda *_args, **_kwargs: None,
    )

    payload = repository.build_search_payload(
        query_params={
            "surface": "albums",
            "q": query,
            "payload_tier": "search_preview" if preview else "full",
            "omit_sidebar": "1",
        },
        library_state={},
    )

    assert payload["query"] == query
    assert [group["artist"] for group in payload["artist_groups"]] == [artist]


def test_artist_search_projection_authority_uses_current_database_metadata():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed = []

    class Cursor:
        def fetchone(self):
            return {"projection_authoritative": True}

    class Connection:
        def execute(self, sql, params=None):
            executed.append((" ".join(str(sql).split()), dict(params or {})))
            return Cursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: None,
    )

    assert repository._artist_search_projection_is_authoritative(
        connection=Connection()
    ) is True
    sql, params = executed[0]
    assert "to_regclass('library.local_artist_search_projection_current')" in sql
    assert "relation_projection" in sql
    assert "source_fingerprint" in sql
    assert "built_from_fingerprint" in sql
    assert params["builder_version"]


def test_exact_projected_alias_search_expands_complete_projected_artist_scope(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {
            "alias_to_canonical": {"Morse, Portnoy & George": "Morse Portnoy George"},
            "canonical_to_aliases": {
                "Morse Portnoy George": ["Morse Portnoy George", "Morse, Portnoy & George"],
            },
            "projection_stale_reason": "",
        },
    )
    monkeypatch.setattr(
        repository,
        "_load_live_relation_alias_maps",
        lambda **_kwargs: pytest.fail("ready projected search loaded live alias maps"),
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda *_args, **_kwargs: pytest.fail("ready projection used the live exact fallback"),
    )
    selected_scopes = []

    complete_rows = [
        _browse_album_row(
            artist="Morse Portnoy George",
            album_id=1,
            album_key="canonical-owned",
            title="Canonical Owned",
        ),
        _browse_album_row(
            artist="Morse, Portnoy & George",
            album_id=2,
            album_key="alias-owned",
            title="Alias Owned",
        ),
    ]

    def load_selected_preview(selected_artists, *_args, **_kwargs):
        selected_scopes.append(list(selected_artists))
        return complete_rows

    monkeypatch.setattr(
        repository,
        "_load_selected_artist_preview_rows",
        load_selected_preview,
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: _partitioned_search_rows(complete_rows),
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        browse_module,
        "_queue_display_cover_variants_for_groups",
        lambda *_args, **_kwargs: None,
    )

    payload = repository.build_search_payload(
        query_params={
            "surface": "albums",
            "q": "Morse, Portnoy & George",
            "category": ["main_library"],
            "omit_sidebar": "1",
        },
        library_state={},
    )

    assert selected_scopes == [[
        "Morse Portnoy George",
        "Morse, Portnoy & George",
    ]]
    assert {
        album["key"]
        for group in payload["primary_artist_groups"]
        for album in group["albums"]
    } == {"canonical-owned", "alias-owned"}


def test_exact_projected_alias_search_accepts_alias_only_category_match(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    alias_row = _browse_album_row(
        artist="Morse, Portnoy & George",
        album_id=2,
        album_key="alias-only-category-match",
        title="Alias Only Category Match",
    )
    alias_row["file_library_root_category"] = "hoard"
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {
            "alias_to_canonical": {"Morse, Portnoy & George": "Morse Portnoy George"},
            "canonical_to_aliases": {
                "Morse Portnoy George": ["Morse Portnoy George", "Morse, Portnoy & George"],
            },
            "projection_stale_reason": "",
        },
    )
    monkeypatch.setattr(
        repository,
        "_load_selected_artist_preview_rows",
        lambda *_args, **_kwargs: [alias_row],
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: _partitioned_search_rows([alias_row]),
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        browse_module,
        "_queue_display_cover_variants_for_groups",
        lambda *_args, **_kwargs: None,
    )

    payload = repository.build_search_payload(
        query_params={
            "surface": "albums",
            "q": "Morse, Portnoy & George",
            "category": ["hoard"],
            "omit_sidebar": "1",
        },
        library_state={},
    )

    assert payload["selected_artist"] == "Morse Portnoy George"
    assert [
        album["key"]
        for group in payload["primary_artist_groups"]
        for album in group["albums"]
    ] == ["alias-only-category-match"]


def test_root_startup_preview_applies_eligible_file_predicate_before_candidate_limit():
    from music_app.services.library_browse_postgres import (
        _root_startup_preview_artist_names_sql,
    )

    sql = " ".join(_root_startup_preview_artist_names_sql(24).lower().split())
    limited_candidates = sql[: sql.rindex("limit 24")]

    assert "join library.local_track_files" in limited_candidates
    assert "library.local_track_files.scan_cache_stale is false" in limited_candidates
    assert "exception_type" in limited_candidates
    assert (
        "not in ('interview', 'non-album rarity', 'non album rarity', 'custom collection')"
        in limited_candidates
    )


def test_root_startup_preview_uses_scalar_library_for_ordered_early_limit():
    from music_app.services.library_browse_postgres import (
        _root_startup_preview_artist_names_sql,
    )

    sql = " ".join(_root_startup_preview_artist_names_sql(24).lower().split())

    assert "where library.local_artists.library_id = (" in sql
    assert "select library_id from bootstrap_context" in sql
    assert (
        "join bootstrap_context on bootstrap_context.library_id = "
        "library.local_artists.library_id"
    ) not in sql
    assert (
        "and exists ( select 1 from eligible_album_tracks eligible "
        "where eligible.library_id = album.library_id "
        "and eligible.album_id = album.id offset 0 ) offset 0"
    ) in sql
    assert "join eligible_album_tracks" not in sql


@pytest.mark.parametrize("selection", ["implicit", "related-only", "combined"])
def test_postgres_selected_artist_content_match_excludes_family_gallery_groups(monkeypatch, selection):
    from music_app.services import library_browse_postgres as browse_module

    matching_primary_row = _browse_album_row(
        artist="Neal Morse",
        album_id=1,
        album_key="neal-morse-transatlantic-demos",
        title="The Transatlantic Demos",
    )
    matching_family_row = _browse_album_row(
        artist="Transatlantic",
        album_id=2,
        album_key="transatlantic-smpte",
        title="SMPTe",
    )
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {
            "family_artists": ["Transatlantic"],
            "alias_to_canonical": {
                "Neal Morse": "Neal Morse",
                "Transatlantic": "Transatlantic",
            },
            "canonical_to_aliases": {
                "Neal Morse": ["Neal Morse"],
                "Transatlantic": ["Transatlantic"],
            },
        },
    )
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: [matching_primary_row, matching_family_row],
    )
    # Explicit primary selection hydrates complete rows rather than search previews.
    monkeypatch.setattr(repository, "_load_artist_preview_rows",
                        lambda *_args, **_kwargs: [matching_family_row])
    monkeypatch.setattr(repository, "_load_selected_artist_rows",
                        lambda *_args, **_kwargs: [matching_primary_row])
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    monkeypatch.setattr(repository, "queue_settings_projection_prewarm", lambda: None)

    payload = repository.build_selected_artist_payload(
        query_params={
            "surface": "albums",
            "q": "transatlantic",
            "artist": "Neal Morse",
            "omit_sidebar": "1",
            **({"related_artist": "Transatlantic"} if selection != "implicit" else {}),
            **({"primary_filter": "1"} if selection == "combined" else {}),
        },
        library_state={},
    )

    assert [
        album["name"]
        for group in payload["primary_artist_groups"]
        for album in group["albums"]
    ] == ([] if selection == "related-only" else ["The Transatlantic Demos"])
    assert [group["artist"] for group in payload["family_artist_groups"]] == (
        [] if selection == "implicit" else ["Transatlantic"]
    )
    if selection != "implicit":
        assert [album["name"] for group in payload["family_artist_groups"]
                for album in group["albums"]] == ["SMPTe"]
    assert [item["display_name"] for item in payload["artist_family_filters"]] == [
        "Neal Morse",
        "Transatlantic",
    ]


def test_postgres_selected_artist_query_context_preserves_explicit_collaboration_selection(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    collaboration_artist = "Neal Morse & The Resonance"
    selected_artist_preview_scopes: list[list[str]] = []
    canonical_row = _browse_album_row(
        artist="Neal Morse",
        album_id=1,
        album_key="neal-morse-one",
        title="One",
    )
    collaboration_row = _browse_album_row(
        artist=collaboration_artist,
        album_id=2,
        album_key="resonance-no-hill-for-a-climber",
        title="No Hill for a Climber",
    )
    family_row = _browse_album_row(
        artist="The Neal Morse Band",
        album_id=3,
        album_key="neal-morse-band-similitude",
        title="The Similitude of a Dream",
    )
    alias_maps = {
        "alias_to_canonical": {
            "Neal Morse": "Neal Morse",
            collaboration_artist: "Neal Morse",
            "The Neal Morse Band": "The Neal Morse Band",
        },
        "canonical_to_aliases": {
            "Neal Morse": ["Neal Morse", collaboration_artist],
            "The Neal Morse Band": ["The Neal Morse Band"],
        },
    }
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {
            "family_artists": ["The Neal Morse Band"],
            **alias_maps,
        },
    )
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: alias_maps)
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )

    def load_selected_artist_preview_rows(selected_artists, *_args, **_kwargs):
        selected_artist_preview_scopes.append(list(selected_artists))
        return [
            row
            for row in [canonical_row, collaboration_row]
            if row["artist_name"] in selected_artists
        ]

    monkeypatch.setattr(
        repository,
        "_load_selected_artist_preview_rows",
        load_selected_artist_preview_rows,
    )
    monkeypatch.setattr(
        repository,
        "_load_artist_preview_rows",
        lambda *_args, **_kwargs: [family_row],
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: [canonical_row, collaboration_row, family_row],
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    monkeypatch.setattr(repository, "queue_settings_projection_prewarm", lambda: None)

    payload = repository.build_selected_artist_payload(
        query_params={
            "surface": "albums",
            "q": "neal morse",
            "artist": collaboration_artist,
        },
        library_state={},
    )

    assert payload["selected_artist"] == collaboration_artist
    assert selected_artist_preview_scopes == [[collaboration_artist]]
    assert [group["artist"] for group in payload["primary_artist_groups"]] == [
        collaboration_artist
    ]
    primary_albums = payload["primary_artist_groups"][0]["albums"]
    assert [album["name"] for album in primary_albums] == ["No Hill for a Climber"]
    assert [album["key"] for album in primary_albums] == [
        "resonance-no-hill-for-a-climber"
    ]
    assert "One" not in {album["name"] for album in primary_albums}
    assert [item["artist"] for item in payload["artists_sidebar"]] == sorted(
        [collaboration_artist, "The Neal Morse Band", "Neal Morse"],
        key=artist_collation_key,
    )


def test_postgres_selected_artist_query_primary_filter_hydrates_primary_album_tracks():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed_sql: list[str] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Cosmic Cathedral",
                    "artist_sort_name": "Cosmic Cathedral",
                    "album_id": 101,
                    "album_key": "cosmic-cathedral-deep-water",
                    "album_title": "Deep Water",
                    "album_release_year": 2025,
                    "album_cover_path": r"X:\SyntheticMusic\Progressive\Neal Morse\Progressive albums\2025 - Cosmic Cathedral - Deep Water\cover.jpg",
                    "album_metadata": {
                        "album_artist": "Cosmic Cathedral",
                        "artists": ["Cosmic Cathedral"],
                    },
                    "track_id": 1001,
                    "track_key": "cosmic-cathedral-deep-water-01",
                    "track_title": "Deep Water Suite: I. Launch Out, Pt. One",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 320,
                    "file_private_path": r"X:\SyntheticMusic\Progressive\Neal Morse\Progressive albums\2025 - Cosmic Cathedral - Deep Water\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed_sql.append(str(sql))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={
            "surface": "albums",
            "q": "Neal Morse",
            "artist": "Cosmic Cathedral",
            "primary_filter": "1",
            "omit_sidebar": "1",
        },
        library_state={},
    )

    album = payload["primary_artist_groups"][0]["albums"][0]
    assert payload["query"] == "Neal Morse"
    assert payload["selected_artist"] == "Cosmic Cathedral"
    assert payload["primary_filter_active"] is True
    assert album["preview_only"] is False
    assert album["tracks"][0]["key"] == "cosmic-cathedral-deep-water-01"
    selected_artist_queries = [
        sql
        for sql in executed_sql
        if "target_artists as" in sql and "selected_artist_albums as" in sql
    ]
    assert len(selected_artist_queries) == 1
    assert "track_count" not in selected_artist_queries[0]


def test_postgres_search_payload_supports_search_scoped_all_artists():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                    },
                    "track_id": 1001,
                    "track_key": "broadcast-tender-buttons-01",
                    "track_title": "I Found the F",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 145,
                    "file_private_path": r"D:\Music\Broadcast\Tender Buttons\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
                {
                    "artist_id": 11,
                    "artist_name": "Tender Forever",
                    "artist_sort_name": "Tender Forever",
                    "album_id": 102,
                    "album_key": "tender-forever-no-snare",
                    "album_title": "No Snare",
                    "album_release_year": 2008,
                    "album_cover_path": "covers/no-snare.jpg",
                    "album_metadata": {
                        "album_artist": "Tender Forever",
                        "artists": ["Tender Forever"],
                    },
                    "track_id": 1002,
                    "track_key": "tender-forever-no-snare-01",
                    "track_title": "Tender Forever",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 171,
                    "file_private_path": r"D:\Music\Tender Forever\No Snare\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_search_payload(
        query_params={
            "surface": "albums",
            "q": "tender",
            "all_artists": "1",
            "omit_sidebar": "1",
        },
        library_state={},
    )

    assert payload["selected_artist"] == ""
    assert payload["all_artists_active"] is True
    assert payload["artist_groups"]
    assert payload["primary_artist_groups"] == []
    assert payload["family_artist_groups"] == []
    assert payload["artist_groups"][0]["albums"][0]["preview_only"] is True
    assert "artists_sidebar" not in payload
    assert payload["related_artists"] == []
    assert payload["search_context"]["selected_artist"] == ""
    assert payload["search_context"]["selected_artist_source"] == "requested_all_artists"


def test_postgres_search_payload_builds_family_groups_for_selected_artist(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    projection_connectors: list[object] = []

    def fake_load_selected_artist_family_projection(config, selected_artist, **kwargs):
        projection_connectors.append(kwargs.get("connect"))
        return {
            "family_artists": ["Stereolab"],
            "relations_last_built": 0.0,
            "loaded": True,
        }

    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        fake_load_selected_artist_family_projection,
    )

    search_rows = [
        {
            "artist_id": 11,
            "artist_name": "Stereolab",
            "artist_sort_name": "Stereolab",
            "album_id": 102,
            "album_key": "stereolab-tender-dots",
            "album_title": "Tender Dots",
            "album_release_year": 1997,
            "album_cover_path": "covers/tender-dots.jpg",
            "album_metadata": {
                "album_artist": "Stereolab",
                "artists": ["Stereolab"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_count": 1,
            "total_duration_seconds": 319,
        },
        {
            "artist_id": 10,
            "artist_name": "Broadcast",
            "artist_sort_name": "Broadcast",
            "album_id": 101,
            "album_key": "broadcast-tender-buttons",
            "album_title": "Tender Buttons",
            "album_release_year": 2005,
            "album_cover_path": "covers/tender.jpg",
            "album_metadata": {
                "album_artist": "Broadcast",
                "artists": ["Broadcast"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_count": 2,
            "total_duration_seconds": 316,
        },
    ]
    family_rows = [
        {
            "artist_id": 11,
            "artist_name": "Stereolab",
            "artist_sort_name": "Stereolab",
            "album_id": 102,
            "album_key": "stereolab-tender-dots",
            "album_title": "Tender Dots",
            "album_release_year": 1997,
            "album_cover_path": "covers/tender-dots.jpg",
            "album_metadata": {
                "album_artist": "Stereolab",
                "artists": ["Stereolab"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_count": 1,
            "total_duration_seconds": 319,
        },
        {
            "artist_id": 11,
            "artist_name": "Stereolab",
            "artist_sort_name": "Stereolab",
            "album_id": 103,
            "album_key": "stereolab-mars",
            "album_title": "Mars Audiac Quintet",
            "album_release_year": 1994,
            "album_cover_path": "covers/mars.jpg",
            "album_metadata": {
                "album_artist": "Stereolab",
                "artists": ["Stereolab"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_count": 1,
            "total_duration_seconds": 270,
        },
    ]

    class FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return list(self._rows)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            if params and "artist_names" in params:
                return FakeCursor(family_rows)
            return FakeCursor(search_rows)

    def fake_connect(_database_url):
        return FakeConnection()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=fake_connect,
    )

    payload = repository.build_search_payload(
        query_params={"surface": "albums", "q": "tender"},
        library_state={"relation_views": {}},
    )

    assert payload["selected_artist"] == "Broadcast"
    assert payload["related_artists"] == ["Stereolab"]
    assert projection_connectors == [fake_connect]
    assert [group["artist"] for group in payload["primary_artist_groups"]] == ["Broadcast"]
    assert [group["artist"] for group in payload["family_artist_groups"]] == ["Stereolab"]
    assert {
        album["key"]
        for album in payload["family_artist_groups"][0]["albums"]
    } == {"stereolab-tender-dots", "stereolab-mars"}
    assert [group["artist"] for group in payload["artist_groups"]] == ["Broadcast", "Stereolab"]
    assert [item["display_name"] for item in payload["artist_family_filters"]] == ["Broadcast", "Stereolab"]


def test_postgres_search_payload_does_not_fall_back_to_runtime_cache_relation_views(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services import library_browse_postgres as library_browse_module
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda config, selected_artist, **_kwargs: {
            "family_artists": [],
            "relations_last_built": 0.0,
            "loaded": False,
        },
    )
    class FakeCursor:
        def fetchone(self):
            return None

        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                    },
                    "track_id": 1001,
                    "track_key": "broadcast-tender-buttons-01",
                    "track_title": "I Found the F",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 145,
                    "file_private_path": r"D:\Music\Broadcast\Tender Buttons\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                }
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        },
        connect=lambda _database_url: FakeConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )

    payload = repository.build_search_payload(
        query_params={"surface": "albums", "q": "broadcast"},
        library_state={},
    )

    assert payload["selected_artist"] == "Broadcast"
    assert payload["related_artists"] == []
    assert payload["family_artist_groups"] == []
    assert [item["display_name"] for item in payload["artist_family_filters"]] == ["Broadcast"]


def test_postgres_search_payload_uses_exact_artist_fast_path(monkeypatch):
    from starlette.datastructures import QueryParams

    from music_app.services import covers as covers_module
    from music_app.services import library_browse_postgres as library_browse_postgres_module

    PostgresLibraryBrowseRepository = library_browse_postgres_module.PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "DATA_DIR": r"C:\AlbumHavenData",
        },
            connect=lambda _database_url: _NoopSearchSnapshotConnection(),
    )
    queued_covers: list[tuple[str, str, int]] = []
    event_order: list[str] = []
    monkeypatch.setattr(
        covers_module,
        "queue_cover_display_variant_generation",
        lambda source_path, *, cache_root, max_size: (
            event_order.append("queue"),
            queued_covers.append((Path(source_path).as_posix(), str(cache_root), max_size)),
        ),
    )
    delegated_calls: list[tuple[object, object]] = []
    exact_match_calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda query, view_state, **_kwargs: (
            exact_match_calls.append((query, dict(view_state or {})))
            or "Neal Morse"
        ),
    )
    search_row_calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda query, view_state, **_kwargs: (
            search_row_calls.append((query, dict(view_state or {})))
            or [
                {
                    "artist_id": 1,
                    "artist_name": "Neal Morse",
                    "artist_sort_name": "Neal Morse",
                    "album_id": 101,
                    "album_key": "neal-morse-one",
                    "album_title": "One",
                    "album_release_year": 2004,
                    "album_cover_path": "covers/neal.jpg",
                    "album_metadata": {"album_artist": "Neal Morse", "artists": ["Neal Morse"]},
                    "track_id": 1001,
                    "track_key": "neal-morse-one-01",
                    "track_title": "The Creation",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 600,
                    "file_private_path": r"D:\Music\Neal Morse\One\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
                {
                    "artist_id": 2,
                    "artist_name": "Transatlantic",
                    "artist_sort_name": "Transatlantic",
                    "album_id": 201,
                    "album_key": "transatlantic-smpte",
                    "album_title": "SMPTe",
                    "album_release_year": 2000,
                    "album_cover_path": "covers/transatlantic.jpg",
                    "album_metadata": {"album_artist": "Transatlantic", "artists": ["Transatlantic"]},
                    "track_id": 2001,
                    "track_key": "transatlantic-smpte-01",
                    "track_title": "All Of The Above",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 1800,
                    "file_private_path": r"D:\Music\Transatlantic\SMPTe\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ]
        ),
    )
    monkeypatch.setattr(
        repository,
        "build_selected_artist_payload",
        lambda *, query_params=None, library_state=None, **_kwargs: (
            event_order.append("delegate")
            or
            delegated_calls.append((dict(query_params or {}), library_state))
            or {
                "selected_artist": str((query_params or {}).get("artist") or ""),
                "query": str((query_params or {}).get("q") or ""),
                "primary_artist_groups": [
                    {
                        "artist": "Neal Morse",
                        "artist_display": "Neal Morse",
                        "albums": [{"cover_path": "covers/neal.jpg"}],
                    }
                ],
                "family_artist_groups": [
                    {
                        "artist": "Cosmic Cathedral",
                        "artist_display": "Cosmic Cathedral",
                        "albums": [{"cover_path": "covers/cosmic.jpg"}],
                    }
                ],
                "artist_groups": [],
            }
        ),
    )
    # Search reads the relationships already published by reconciliation.
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **kwargs: {
        "alias_to_canonical": {'Neal Morse': 'Neal Morse'},
        "canonical_to_aliases": {'Neal Morse': ['Neal Morse']},
        "projection_stale_reason": "",
    })
    payload = repository.build_search_payload(
        query_params=QueryParams([
            ("surface", "albums"),
            ("q", "Neal Morse"),
            ("category", "main_library"),
            ("category", "hoard"),
            ("category", "new_arrivals"),
        ]),
        library_state={"relation_views": {}},
    )

    assert payload["selected_artist"] == "Neal Morse"
    assert payload["query"] == "Neal Morse"
    assert [group["artist"] for group in payload["artist_groups"]] == ["Neal Morse", "Cosmic Cathedral"]
    # The gallery leads with the match; the tree stays alphabetical (owner, 11-24).
    assert [item["artist"] for item in payload["artists_sidebar"]] == ["Cosmic Cathedral", "Neal Morse"]
    assert payload["artist_count"] == 2
    assert queued_covers == [
        ("covers/neal.jpg", str(Path(r"C:\AlbumHavenData") / "display-cover-cache"), 480),
        ("covers/transatlantic.jpg", str(Path(r"C:\AlbumHavenData") / "display-cover-cache"), 480),
    ]
    assert "delegate" in event_order
    assert event_order.index("delegate") < event_order.index("queue")
    assert not hasattr(library_browse_postgres_module, "_prewarm_display_cover_variants_for_groups")
    assert search_row_calls == [
        (
            "Neal Morse",
            {
                "gallery_scope": "all",
                "gallery_display_mode": "cards",
                "gallery_scale_percent": 100,
                "visible_library_categories": ["main_library", "hoard", "new_arrivals"],
            },
        )
    ]
    assert exact_match_calls == []
    assert delegated_calls == [
        (
            {
                "surface": "albums",
                "q": "Neal Morse",
                "category": ["main_library", "hoard", "new_arrivals"],
                "artist": "Neal Morse",
            },
            {"relation_views": {}},
        )
    ]


def test_postgres_non_exact_best_match_sidebar_includes_projected_family(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    primary_row = _browse_album_row(
        artist="The Flower Kings",
        album_id=1,
        album_key="flower-kings-retropolis",
        title="Retropolis",
    )
    agents_row = _browse_album_row(
        artist="Agents Of Mercy",
        album_id=2,
        album_key="agents-of-mercy-black-forest",
        title="The Black Forest",
    )
    roine_row = _browse_album_row(
        artist="Roine Stolt",
        album_id=3,
        album_key="roine-stolt-hydrophonia",
        title="Hydrophonia",
    )
    unrelated_direct_match_row = _browse_album_row(
        artist="Swedish Family",
        album_id=4,
        album_key="swedish-family-flower-kings-tribute",
        title="Flower Kings Tribute",
    )
    family_artists = ["Agents Of Mercy", "Roine Stolt"]
    alias_maps = {
        "alias_to_canonical": {
            "The Flower Kings": "The Flower Kings",
            "Agents Of Mercy": "Agents Of Mercy",
            "Roine Stolt": "Roine Stolt",
        },
        "canonical_to_aliases": {
            "The Flower Kings": ["The Flower Kings"],
            "Agents Of Mercy": ["Agents Of Mercy"],
            "Roine Stolt": ["Roine Stolt"],
        },
    }
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: alias_maps,
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda *_args, **_kwargs: "",
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: [primary_row, unrelated_direct_match_row],
    )
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {
            "family_artists": family_artists,
            **alias_maps,
        },
    )
    monkeypatch.setattr(
        repository,
        "_load_artist_preview_rows",
        lambda *_args, **_kwargs: [agents_row, roine_row],
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    monkeypatch.setattr(repository, "queue_settings_projection_prewarm", lambda: None)

    payload = repository.build_search_payload(
        query_params={"surface": "albums", "q": "flower kings"},
        library_state={},
    )

    assert payload["selected_artist"] == "The Flower Kings"
    assert [group["artist"] for group in payload["primary_artist_groups"]] == [
        "The Flower Kings"
    ]
    assert [group["artist"] for group in payload["family_artist_groups"]] == family_artists
    assert [group["artist"] for group in payload["artist_groups"]] == [
        "The Flower Kings",
        *family_artists,
    ]
    assert [item["artist"] for item in payload["artists_sidebar"]] == sorted(
        ["The Flower Kings", *family_artists, "Swedish Family"],
        key=artist_collation_key,
    )
    assert payload["artist_count"] == 4
    assert payload["show_all_artists_sidebar_link"] is True


def test_postgres_search_payload_reuses_one_read_snapshot_for_every_projection(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    connection = _NoopSearchSnapshotConnection()
    seen: list[tuple[str, object]] = []

    class SnapshotAlbumRatingsService:
        def load_album_ratings(self, _album_keys, *, connection=None):
            seen.append(("ratings", connection))
            return {}

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
        album_ratings_service=SnapshotAlbumRatingsService(),
    )

    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda *, connection=None: seen.append(("aliases", connection))
        or {
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
            "projection_stale_reason": "",
        },
    )
    monkeypatch.setattr(
        repository,
        "_load_exact_artist_match",
        lambda _query, _state, *, connection=None: seen.append(("exact", connection)) or "",
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda _query, _state, *, connection=None, **_kwargs: seen.append(("search", connection))
        or [_browse_album_row(artist="Joseph", album_id=1, album_key="joseph", title="Joseph")],
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda *, connection=None: seen.append(("support", connection))
        or {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, connection=None, **_kwargs: seen.append(("family", connection))
        or {
            "family_artists": ["Joseph Family"],
            "relation_views": {},
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
        },
    )
    monkeypatch.setattr(
        repository,
        "_load_artist_preview_rows",
        lambda _artists, _state, *, connection=None, family_only=False: seen.append(("family-preview", connection)) or [],
    )
    monkeypatch.setattr(
        repository,
        "_load_non_album_entries",
        lambda **kwargs: seen.append(("non-album", kwargs.get("connection"))) or [],
    )

    payload = repository.build_search_payload(query_params={"q": "joseph", "surface": "albums"})

    assert payload["query"] == "joseph"
    assert sorted(name for name, _connection in seen) == sorted([
        "aliases",
        "search",
        "support",
        "family",
        "family-preview",
        "ratings",
    ])
    assert all(active_connection is connection for _name, active_connection in seen)


def test_exact_punctuation_artist_search_skips_the_broad_track_and_path_scan(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    punctuation_row = _browse_album_row(
        artist="***",
        album_id=1,
        album_key="punctuation-artist",
        title="Punctuation Artist",
    )
    seen_preview_scopes = []
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: {
            "alias_to_canonical": {"***": "***"},
            "canonical_to_aliases": {"***": ["***"]},
            "projection_stale_reason": "",
        },
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("punctuation-only exact artists must not run the broad search")
        ),
    )
    monkeypatch.setattr(
        repository,
        "_load_artist_preview_rows",
        lambda artists, *_args, **_kwargs: seen_preview_scopes.append(list(artists))
        or [punctuation_row],
    )
    monkeypatch.setattr(
        repository,
        "build_selected_artist_payload",
        lambda **_kwargs: {
            "selected_artist": "***",
            "primary_artist_groups": [],
            "family_artist_groups": [],
            "related_filter_base_primary_groups": [],
            "related_filter_base_family_groups": [],
            "search_context": {},
        },
    )

    payload = repository.build_search_payload(
        query_params={"q": "***", "surface": "albums"},
        library_state={},
    )

    assert seen_preview_scopes == [["***"]]
    assert [item["artist"] for item in payload["artists_sidebar"]] == ["***"]


def test_postgres_selected_artist_payload_reuses_one_read_snapshot_for_every_projection(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    connection = _NoopSearchSnapshotConnection()
    connections = []
    seen: list[tuple[str, object]] = []

    class SnapshotAlbumRatingsService:
        def load_album_ratings(self, _album_keys, *, connection=None):
            seen.append(("ratings", connection))
            return {}

    def connect(_database_url):
        connections.append(connection)
        return connection

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=connect,
        album_ratings_service=SnapshotAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda *, connection=None: seen.append(("aliases", connection))
        or {"alias_to_canonical": {}, "canonical_to_aliases": {}},
    )
    monkeypatch.setattr(
        repository,
        "_load_selected_artist_rows",
        lambda _artists, _state, *, connection=None: seen.append(("selected", connection))
        or [_browse_album_row(artist="Joseph", album_id=1, album_key="joseph", title="Joseph")],
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda *, connection=None: seen.append(("support", connection))
        or {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, connection=None, **_kwargs: seen.append(("family", connection))
        or {
            "family_artists": ["Joseph Family"],
            "relation_views": {},
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
        },
    )
    monkeypatch.setattr(
        repository,
        "_load_artist_preview_rows",
        lambda _artists, _state, *, connection=None, family_only=False: seen.append(("family-preview", connection)) or [],
    )
    monkeypatch.setattr(
        repository,
        "_load_non_album_entries",
        lambda **kwargs: seen.append(("non-album", kwargs.get("connection"))) or [],
    )

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "Joseph", "surface": "albums"},
    )

    assert payload["selected_artist"] == "Joseph"
    assert connections == [connection]
    assert sorted(name for name, _connection in seen) == sorted([
        "aliases",
        "selected",
        "support",
        "family",
        "family-preview",
        "ratings",
    ])
    assert all(active_connection is connection for _name, active_connection in seen)


def test_postgres_search_owned_snapshot_rolls_back_and_closes_on_loader_failure(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    lifecycle = []

    class FailingSnapshotConnection:
        def __enter__(self):
            lifecycle.append("enter")
            return self

        def __exit__(self, exc_type, exc, traceback):
            lifecycle.append(("exit", exc_type, str(exc)))
            lifecycle.append("closed")
            return False

        def execute(self, sql, params=None):
            lifecycle.append(("execute", str(sql).strip(), dict(params or {})))
            return _InventoryCursor()

    connection = FailingSnapshotConnection()
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )
    monkeypatch.setattr(
        repository,
        "_load_relation_alias_maps",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("alias loader failed")),
    )
    monkeypatch.setattr(repository, "_load_keyed_alias_maps", lambda _query, **_kwargs: (_ for _ in ()).throw(RuntimeError("alias loader failed")))

    with pytest.raises(RuntimeError, match="alias loader failed"):
        repository.build_search_payload(query_params={"q": "joseph"})

    assert lifecycle[0] == "enter"
    assert lifecycle[1][0] == "execute"
    assert lifecycle[1][1] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    assert lifecycle[2][0] == "exit"
    assert lifecycle[2][1] is RuntimeError
    assert lifecycle[2][2] == "alias loader failed"
    assert lifecycle[3] == "closed"


def test_postgres_search_rows_query_authoritative_database_on_every_request():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed: list[dict[str, object]] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Ария",
                    "album_id": 100,
                    "album_title": "Мания величия",
                }
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, _sql, params=None):
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/search-cache-test",
            "DATA_DIR": r"C:\AlbumHavenData",
        },
        connect=lambda _database_url: FakeConnection(),
    )
    view_state = {
        "visible_library_categories": ["main_library", "hoard", "new_arrivals"],
    }

    first_rows = repository._load_search_rows("Ария", view_state)
    second_rows = repository._load_search_rows("ария", view_state)
    filtered_rows = repository._load_search_rows(
        "Ария",
        {"visible_library_categories": ["main_library"]},
    )

    assert first_rows == second_rows
    assert filtered_rows == first_rows
    assert len(executed) == 3
    assert executed[1]["category_count"] == 0
    assert executed[1]["visible_categories"] == []
    assert [executed[0], executed[2]] == [
        {
            "query_like": "%Ария%",
            "query_latin_like": None,
            "query_utf8_prefilter": "Ария",
            "include_missing": True,
            "search_artist_keys": [],
            "category_count": 0,
            "visible_categories": [],
        },
        {
            "query_like": "%Ария%",
            "query_latin_like": None,
            "query_utf8_prefilter": "Ария",
            "include_missing": True,
            "search_artist_keys": [],
            "category_count": 1,
            "visible_categories": ["main_library"],
        },
    ]


def test_postgres_search_payload_exact_artist_match_applies_category_filter_params(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed: list[tuple[str, dict[str, object]]] = []

    class FakeCursor:
        def __init__(self, *, row=None, rows=None):
            self._row = row
            self._rows = list(rows or [])

        def fetchone(self):
            return self._row

        def fetchall(self):
            return list(self._rows)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed.append((str(sql), dict(params or {})))
            return FakeCursor(rows=[
                {
                    "artist_id": 10,
                    "artist_name": "Ария",
                    "artist_sort_name": "Ария",
                    "album_id": 101,
                    "album_key": "aria-round-loop",
                    "album_title": "Замкнутый круг",
                    "album_release_year": 1988,
                    "album_cover_path": "covers/aria.jpg",
                    "album_metadata": {
                        "album_artist": "Ария",
                        "artists": ["Ария"],
                    },
                    "track_id": 1001,
                    "track_key": "aria-round-loop-01",
                    "track_title": "Замкнутый круг",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 255,
                    "file_private_path": r"D:\Music\Ария\Замкнутый круг\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ])

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )

    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **kwargs: {
        "alias_to_canonical": {"Ария": "Ария"},
        "canonical_to_aliases": {"Ария": ["Ария"]},
        "projection_stale_reason": "",
    })
    payload = repository.build_search_payload(
        query_params={
            "surface": "albums",
            "q": "Ария",
            "category": ["main_library"],
        },
        library_state={"relation_views": {}},
    )

    assert payload["selected_artist"] == "Ария"
    assert payload["search_context"]["committed_query"] == "Ария"
    assert payload["search_context"]["selected_artist_source"] == "auto_top_match"
    assert executed
    category_queries = [params for _, params in executed if "category_count" in params]
    assert category_queries
    assert all(params["category_count"] == 1 for params in category_queries)
    assert all(params["visible_categories"] == ["main_library"] for params in category_queries)


def test_postgres_artist_identity_queries_collapse_repeated_whitespace_and_preserve_display():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed: list[tuple[str, dict[str, object]]] = []

    class FakeCursor:
        def fetchone(self):
            return {"artist_name": "Signal  Family Lead"}

        def fetchall(self):
            return []

    class FakeConnection:
        def execute(self, sql, params=None):
            executed.append((" ".join(str(sql).split()), dict(params or {})))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: None,
    )
    connection = FakeConnection()
    view_state = {"visible_library_categories": ["main_library"]}

    exact_match = repository._load_exact_artist_match(
        "Signal Family Lead",
        view_state,
        connection=connection,
    )
    repository._load_selected_artist_rows(
        [exact_match],
        view_state,
        connection=connection,
    )
    repository._load_selected_artist_preview_rows(
        [exact_match],
        view_state,
        connection=connection,
    )
    repository._load_artist_preview_rows(
        [exact_match, "Signal Family Relative"],
        view_state,
        connection=connection,
    )

    assert exact_match == "Signal  Family Lead"
    assert executed[0][1]["artist_name"] == "Signal Family Lead"
    assert executed[0][1]["artist_key"] == "signal family lead"
    assert "where library.local_artists.artist_key = %(artist_key)s" in executed[0][0]
    assert executed[1][1]["artist_keys"] == ["signal family lead"]
    assert executed[2][1]["artist_keys"] == ["signal family lead"]
    assert executed[3][1]["artist_names"] == [
        "Signal  Family Lead",
        "Signal Family Relative",
    ]
    assert executed[3][1]["artist_keys"] == [
        "signal family lead",
        "signal family relative",
    ]


def test_projected_artist_family_identity_collapses_whitespace_without_collapsing_punctuation():
    from music_app.services.library_browse_postgres import (
        _canonical_artist_name,
        _exact_projected_artist_match,
        _expanded_artist_name_list,
    )

    alias_to_canonical = {
        "Signal  Family Lead": "Signal  Family Lead",
        "Signal Family Relative": "Signal Family Relative",
        "Morse, Portnoy & George": "Morse Portnoy George",
    }
    canonical_to_aliases = {
        "Signal  Family Lead": ["Signal  Family Lead", "Signal Family Lead"],
        "Signal Family Relative": ["Signal Family Relative"],
        "Morse Portnoy George": ["Morse, Portnoy & George"],
    }

    assert (
        _exact_projected_artist_match(
            "Signal Family Lead",
            alias_to_canonical,
            canonical_to_aliases,
        )
        == "Signal  Family Lead"
    )
    assert _canonical_artist_name("Signal Family Lead", alias_to_canonical) == "Signal  Family Lead"
    assert _expanded_artist_name_list(
        ["Signal Family Lead", "Signal Family Relative"],
        alias_to_canonical,
        canonical_to_aliases,
    ) == ["Signal  Family Lead", "Signal Family Relative"]
    assert _canonical_artist_name("Morse, Portnoy & George", alias_to_canonical) == "Morse Portnoy George"
    assert _exact_projected_artist_match(
        "Morse Portnoy George",
        alias_to_canonical,
        canonical_to_aliases,
    ) == "Morse Portnoy George"
    assert not _exact_projected_artist_match(
        "Morse Portnoy & George",
        alias_to_canonical,
        canonical_to_aliases,
    )


def test_canonicalize_artist_rows_skips_normalized_lookup_for_exact_projected_keys():
    from music_app.services.library_browse_postgres import _canonicalize_artist_rows

    class CountingAliasMap(dict):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.items_calls = 0

        def items(self):
            self.items_calls += 1
            return super().items()

    alias_to_canonical = CountingAliasMap(
        {
            "Signal Family Lead": "Signal Family Lead",
            "Signal Family Relative": "Signal Family Relative",
        }
    )

    rows = _canonicalize_artist_rows(
        [
            {"artist_id": 1, "artist_name": "Signal Family Lead"},
            {"artist_id": 2, "artist_name": "Signal Family Lead"},
        ],
        alias_to_canonical,
    )

    assert [row["artist_name"] for row in rows] == [
        "Signal Family Lead",
        "Signal Family Lead",
    ]
    assert alias_to_canonical.items_calls == 0


def test_canonicalize_artist_rows_builds_normalized_alias_lookup_once_for_fallbacks():
    from music_app.services.library_browse_postgres import _canonicalize_artist_rows

    class CountingAliasMap(dict):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.items_calls = 0

        def items(self):
            self.items_calls += 1
            return super().items()

    alias_to_canonical = CountingAliasMap(
        {
            "Morse, Portnoy & George": "Morse Portnoy George",
        }
    )

    rows = _canonicalize_artist_rows(
        [
            {"artist_id": 1, "artist_name": "morse, portnoy & george"},
            {"artist_id": 2, "artist_name": "morse, portnoy & george"},
        ],
        alias_to_canonical,
    )

    assert [row["artist_name"] for row in rows] == [
        "Morse Portnoy George",
        "Morse Portnoy George",
    ]
    assert alias_to_canonical.items_calls == 1


def test_browse_connections_reuse_shared_pool_without_overriding_injected_connect(monkeypatch):
    from music_app.services import library_browse_postgres as module

    pooled_connection = object()
    raw_context = object()

    class PoolContext:
        def __enter__(self):
            return pooled_connection

        def __exit__(self, _exc_type, _exc, _traceback):
            return None

    monkeypatch.setattr(
        module,
        "_pooled_connection",
        lambda database_url, *, workload: (
            PoolContext()
            if database_url == "postgresql://browse" and workload == "browse"
            else None
        ),
    )

    default_repository = module.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://browse",
    })
    injected_repository = module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://browse"},
        connect=lambda database_url: raw_context if database_url == "postgresql://browse" else None,
    )

    with default_repository._browse_connection_context() as connection:
        assert connection is pooled_connection
    with default_repository._search_connection_context() as connection:
        assert connection is pooled_connection
    with injected_repository._browse_connection_context() as connection:
        assert connection is raw_context
    with injected_repository._search_connection_context() as connection:
        assert connection is raw_context


def test_postgres_selected_artist_payload_queues_visible_display_cover_variants(monkeypatch):
    from music_app.services import covers as covers_module
    from music_app.services import library_browse_postgres as library_browse_postgres_module

    PostgresLibraryBrowseRepository = library_browse_postgres_module.PostgresLibraryBrowseRepository
    queued_covers: list[tuple[str, str, int]] = []
    monkeypatch.setattr(
        covers_module,
        "queue_cover_display_variant_generation",
        lambda source_path, *, cache_root, max_size: queued_covers.append(
            (Path(source_path).as_posix(), str(cache_root), max_size)
        ),
    )

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 1,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                        "root_provenance": {"primary_category": "main_library", "categories": ["main_library"]},
                    },
                    "track_id": 1001,
                    "track_key": "broadcast-tender-buttons::i-found-the-f",
                    "track_title": "I Found the F",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 180,
                    "file_private_path": r"D:\Music\Broadcast\Tender Buttons\01 - I Found the F.mp3",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, _sql, params=None):
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "DATA_DIR": r"C:\AlbumHavenData",
            "MUSIC_DIR": r"D:\Music",
        },
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "broadcast", "surface": "albums"},
    )

    assert payload["selected_artist"] == "Broadcast"
    assert queued_covers == [(r"covers/tender.jpg", str(Path(r"C:\AlbumHavenData") / "display-cover-cache"), 480)]
    assert not hasattr(library_browse_postgres_module, "_prewarm_display_cover_variants_for_groups")


def test_postgres_cover_variant_queue_uses_preview_and_full_card_sizes(monkeypatch):
    from music_app.services import covers as covers_module
    from music_app.services.library_browse_postgres import _queue_display_cover_variants_for_groups

    queued_covers: list[tuple[str, str, int]] = []
    queued_recorders = []
    recorder = object()

    def queue_variant(source_path, *, cache_root, max_size, on_published=None):
        queued_covers.append(
            (Path(source_path).as_posix(), str(cache_root), max_size)
        )
        queued_recorders.append(on_published)

    monkeypatch.setattr(
        covers_module,
        "queue_cover_display_variant_generation",
        queue_variant,
    )

    _queue_display_cover_variants_for_groups(
        {
            "DATA_DIR": r"C:\AlbumHavenData",
            "_GENERATED_PREVIEW_INVENTORY_RECORDER": recorder,
        },
        [
            {
                "albums": [
                    {"cover_path": "covers/preview.jpg", "preview_only": True},
                    {"cover_path": "covers/full.jpg", "preview_only": False},
                ]
            }
        ],
    )

    assert queued_covers == [
        ("covers/preview.jpg", str(Path(r"C:\AlbumHavenData") / "display-cover-cache"), 480),
        ("covers/full.jpg", str(Path(r"C:\AlbumHavenData") / "display-cover-cache"), 480),
    ]
    # Unrevisioned previews stay in app data, outside the relocation inventory.
    assert queued_recorders == [None, None]


def test_postgres_cover_variant_queue_records_revisioned_policy_previews(monkeypatch, tmp_path):
    from music_app.services import covers as covers_module
    from music_app.services.generated_preview_storage import (
        PreviewStoragePolicy,
        PreviewStorageSnapshot,
    )
    from music_app.services.library_browse_postgres import _queue_display_cover_variants_for_groups

    queued = []
    recorder = object()
    source = tmp_path / "Artist" / "Album" / "cover.jpg"
    monkeypatch.setattr(
        covers_module,
        "queue_cover_display_variant_generation",
        lambda source_path, *, cache_root, max_size, revision=None, on_published=None: queued.append(
            (Path(cache_root), revision, on_published)
        ),
    )

    _queue_display_cover_variants_for_groups(
        {
            "DATA_DIR": str(tmp_path / "app-data"),
            "_GENERATED_PREVIEW_STORAGE_POLICY": PreviewStoragePolicy(
                PreviewStorageSnapshot(mode="album_folders")
            ),
            "_GENERATED_PREVIEW_INVENTORY_RECORDER": recorder,
        },
        [{"albums": [{"cover_path": str(source), "cover_revision": "a" * 64}]}],
    )

    assert queued == [(source.parent / ".album-haven", "a" * 64, recorder)]


def test_postgres_cover_variant_queue_deduplicates_without_consuming_limit(monkeypatch):
    from music_app.services import covers as covers_module
    from music_app.services.library_browse_postgres import _queue_display_cover_variants_for_groups

    queued_covers: list[tuple[str, str, int]] = []
    monkeypatch.setattr(
        covers_module,
        "queue_cover_display_variant_generation",
        lambda source_path, *, cache_root, max_size: queued_covers.append(
            (Path(source_path).as_posix(), str(cache_root), max_size)
        ),
    )

    _queue_display_cover_variants_for_groups(
        {"DATA_DIR": r"C:\AlbumHavenData"},
        [
            {
                "albums": [
                    {"cover_path": "covers/shared.jpg", "preview_only": True},
                    {"cover_path": "covers/shared.jpg", "preview_only": False},
                    {"cover_path": "covers/full.jpg", "preview_only": False},
                    {"cover_path": "covers/beyond-limit.jpg", "preview_only": True},
                ]
            }
        ],
        limit=2,
    )

    assert queued_covers == [
        ("covers/shared.jpg", str(Path(r"C:\AlbumHavenData") / "display-cover-cache"), 480),
        ("covers/full.jpg", str(Path(r"C:\AlbumHavenData") / "display-cover-cache"), 480),
    ]


def test_postgres_search_all_artists_cover_variant_queue_is_bounded_to_two(monkeypatch):
    from music_app.services import covers as covers_module
    from music_app.services.library_browse_postgres import (
        _queue_display_cover_variants_for_groups,
    )

    queued_covers: list[tuple[str, str, int]] = []
    monkeypatch.setattr(
        covers_module,
        "queue_cover_display_variant_generation",
        lambda source_path, *, cache_root, max_size: queued_covers.append(
            (Path(source_path).as_posix(), str(cache_root), max_size)
        ),
    )
    albums = [
        {"cover_path": "covers/artist-0.jpg", "preview_only": True},
        {"cover_path": "covers/artist-0.jpg", "preview_only": False},
        {"cover_path": "covers/artist-1.jpg", "preview_only": False},
        {"cover_path": "covers/artist-2.jpg", "preview_only": True},
    ]

    _queue_display_cover_variants_for_groups(
        {"DATA_DIR": r"C:\AlbumHavenData"},
        [{"albums": albums}],
        limit=2,
    )

    assert queued_covers == [
        ("covers/artist-0.jpg", str(Path(r"C:\AlbumHavenData") / "display-cover-cache"), 480),
        ("covers/artist-1.jpg", str(Path(r"C:\AlbumHavenData") / "display-cover-cache"), 480),
    ]
    assert all(path != "covers/artist-2.jpg" for path, _cache_root, _size in queued_covers)


def test_postgres_root_album_browse_payload_queues_visible_display_cover_variants(monkeypatch):
    _store_holds_loader_rows(monkeypatch)
    from music_app.services import covers as covers_module
    from music_app.services import library_browse_postgres as library_browse_postgres_module

    PostgresLibraryBrowseRepository = library_browse_postgres_module.PostgresLibraryBrowseRepository
    queued_covers: list[tuple[str, str, int]] = []
    monkeypatch.setattr(
        covers_module,
        "queue_cover_display_variant_generation",
        lambda source_path, *, cache_root, max_size: queued_covers.append(
            (Path(source_path).as_posix(), str(cache_root), max_size)
        ),
    )

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 1,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                        "root_provenance": {"primary_category": "main_library", "categories": ["main_library"]},
                    },
                    "track_id": 1001,
                    "track_key": "broadcast-tender-buttons::i-found-the-f",
                    "track_title": "I Found the F",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 180,
                    "file_private_path": r"D:\Music\Broadcast\Tender Buttons\01 - I Found the F.mp3",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, _sql, params=None):
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "DATA_DIR": r"C:\AlbumHavenData",
            "MUSIC_DIR": r"D:\Music",
        },
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_root_album_browse_payload(
        query_params={"surface": "albums"},
    )

    assert payload["artist_count"] == 1
    assert queued_covers == [(r"covers/tender.jpg", str(Path(r"C:\AlbumHavenData") / "display-cover-cache"), 480)]
    assert not hasattr(library_browse_postgres_module, "_prewarm_display_cover_variants_for_groups")


def test_postgres_selected_artist_preview_payload_queues_reusable_family_cover_variants(monkeypatch):
    from music_app.services import covers as covers_module
    from music_app.services import artist_family_postgres
    from music_app.services import library_browse_postgres as library_browse_postgres_module

    PostgresLibraryBrowseRepository = library_browse_postgres_module.PostgresLibraryBrowseRepository
    queued_covers: list[tuple[str, str, int]] = []
    monkeypatch.setattr(
        covers_module,
        "queue_cover_display_variant_generation",
        lambda source_path, *, cache_root, max_size: queued_covers.append(
            (Path(source_path).as_posix(), str(cache_root), max_size)
        ),
    )

    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda config, selected_artist, **_kwargs: {
            "family_artists": ["Trish Keenan"],
            "relations_last_built": 0.0,
            "loaded": True,
            "alias_to_canonical": {
                "Broadcast": "Broadcast",
                "Trish Keenan": "Trish Keenan",
            },
            "canonical_to_aliases": {
                "Broadcast": ["Broadcast"],
                "Trish Keenan": ["Trish Keenan"],
            },
        },
    )

    primary_rows = [
        {
            "artist_id": 10,
            "artist_name": "Broadcast",
            "artist_sort_name": "Broadcast",
            "album_id": 101,
            "album_key": "broadcast-tender-buttons",
            "album_title": "Tender Buttons",
            "album_release_year": 2005,
            "album_cover_path": "covers/tender.jpg",
            "album_metadata": {
                "album_artist": "Broadcast",
                "artists": ["Broadcast"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_count": 9,
            "total_duration_seconds": 1450,
        },
    ]
    family_rows = [
        {
            "artist_id": 11,
            "artist_name": "Trish Keenan",
            "artist_sort_name": "Trish Keenan",
            "album_id": 201,
            "album_key": "trish-keenan-test-album",
            "album_title": "Test Family Album",
            "album_release_year": 2010,
            "album_cover_path": "covers/trish.jpg",
            "album_metadata": {
                "album_artist": "Trish Keenan",
                "artists": ["Trish Keenan"],
                "root_provenance": {"primary_category": "main_library"},
            },
            "track_count": 8,
            "total_duration_seconds": 1800,
        },
    ]

    class FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return list(self._rows)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, _sql, params=None):
            if params and "artist_names" in params:
                return FakeCursor(family_rows)
            return FakeCursor(primary_rows)

    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "DATA_DIR": r"C:\AlbumHavenData",
            "MUSIC_DIR": r"D:\Music",
        },
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={
            "artist": "Broadcast",
            "q": "broad",
            "surface": "albums",
        },
        library_state={"relation_views": {}},
    )

    assert payload["artist_groups"] == []
    assert [group["artist"] for group in payload["primary_artist_groups"]] == ["Broadcast"]
    assert [group["artist"] for group in payload["family_artist_groups"]] == [
        "Trish Keenan"
    ]
    assert [group["artist"] for group in payload["related_filter_base_family_groups"]] == [
        "Trish Keenan"
    ]
    assert queued_covers == [
        (r"covers/tender.jpg", str(Path(r"C:\AlbumHavenData") / "display-cover-cache"), 480),
        (r"covers/trish.jpg", str(Path(r"C:\AlbumHavenData") / "display-cover-cache"), 480),
    ]
    assert not hasattr(library_browse_postgres_module, "_prewarm_display_cover_variants_for_groups")


def test_postgres_selected_artist_payload_does_not_fall_back_to_runtime_family_when_projection_is_not_loaded(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda config, selected_artist, **_kwargs: {
            "family_artists": [],
            "relations_last_built": 0.0,
            "loaded": False,
        },
    )
    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                    },
                    "track_id": 1001,
                    "track_key": "broadcast-tender-buttons-01",
                    "track_title": "I Found the F",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 145,
                    "file_private_path": r"D:\Music\Broadcast\Tender Buttons\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                }
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "Broadcast", "surface": "albums"},
        library_state={
            "relation_views": {
                "artists": ["Broadcast", "Trish Keenan", "James Cargill"],
                "folder_related": {
                    "Broadcast": {"Trish Keenan", "James Cargill"},
                },
                "alias_to_canonical": {},
                "canonical_to_aliases": {},
            },
            "relations_last_built": 456.0,
        },
    )

    assert payload["selected_artist"] == "Broadcast"
    assert payload["related_artists"] == []
    assert payload["family_artist_groups"] == []
    assert [item["display_name"] for item in payload["artist_family_filters"]] == ["Broadcast"]


def test_postgres_selected_artist_payload_uses_loaded_projection_even_when_runtime_has_superset(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda config, selected_artist, **_kwargs: {
            "family_artists": ["Neal Morse & The Resonance", "The Neal Morse Band"],
            "relations_last_built": 100.0,
            "loaded": True,
        },
    )

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Neal Morse",
                    "artist_sort_name": "Neal Morse",
                    "album_id": 101,
                    "album_key": "neal-morse",
                    "album_title": "Neal Morse",
                    "album_release_year": 1999,
                    "album_cover_path": "covers/neal.jpg",
                    "album_metadata": {
                        "album_artist": "Neal Morse",
                        "artists": ["Neal Morse"],
                    },
                    "track_id": 1001,
                    "track_key": "neal-morse-01",
                    "track_title": "Track One",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 145,
                    "file_private_path": r"D:\Music\Neal Morse\Neal Morse\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                }
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "Neal Morse", "surface": "albums"},
        library_state={
            "relation_views": {
                "artists": [
                    "Neal Morse",
                    "Neal Morse & The Resonance",
                    "The Neal Morse Band",
                    "Cosmic Cathedral",
                ],
                "folder_related": {
                    "Neal Morse": {
                        "Neal Morse & The Resonance",
                        "The Neal Morse Band",
                        "Cosmic Cathedral",
                    },
                },
                "alias_to_canonical": {},
                "canonical_to_aliases": {},
            },
            "relations_last_built": 789.0,
        },
    )

    assert payload["related_artists"] == []


def test_postgres_selected_artist_payload_suppresses_family_without_contributing_album(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda config, selected_artist, **_kwargs: {
            "family_artists": ["Ghost Family Artist"],
            "relations_last_built": 100.0,
            "loaded": True,
        },
    )

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Neal Morse",
                    "artist_sort_name": "Neal Morse",
                    "album_id": 101,
                    "album_key": "neal-morse",
                    "album_title": "Neal Morse",
                    "album_release_year": 1999,
                    "album_cover_path": "covers/neal.jpg",
                    "album_metadata": {
                        "album_artist": "Neal Morse",
                        "artists": ["Neal Morse"],
                    },
                    "track_id": 1001,
                    "track_key": "neal-morse-01",
                    "track_title": "Track One",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 145,
                    "file_private_path": r"D:\Music\Neal Morse\Neal Morse\01.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                }
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "Neal Morse", "surface": "albums"},
        library_state={
            "relation_views": {
                "artists": ["Neal Morse"],
                "folder_related": {
                    "Neal Morse": set(),
                },
                "alias_to_canonical": {},
                "canonical_to_aliases": {},
            },
            "relations_last_built": 200.0,
        },
    )

    assert payload["selected_artist"] == "Neal Morse"
    assert payload["related_artists"] == []
    assert payload["family_artist_groups"] == []


def test_postgres_album_detail_payload_loads_tracks_for_album_key(monkeypatch):
    monkeypatch.setattr("music_app.services.library_browse_postgres._require_duplicate_identity_helpers",
                        lambda _connection, _database_url: None)  # The fake has the identity helpers.
    import music_app.services.album_details as album_details_module
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed: list[object] = []
    connect_calls: list[str] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 3,
                    "artist_name": "Emerson, Lake & Palmer",
                    "artist_sort_name": "Emerson, Lake & Palmer",
                    "album_id": 301,
                    "album_key": "3::to the power of three",
                    "album_title": "To the Power of Three",
                    "album_release_year": 1988,
                    "album_cover_path": r"X:\SyntheticMusic\Progressive\ELP\cover.jpg",
                    "album_metadata": {
                        "album_artist": "Emerson, Lake & Palmer",
                        "artists": ["Emerson, Lake & Palmer"],
                        "local_cover_width": 320,
                        "local_cover_height": 320,
                        "root_provenance": {"primary_category": "main_library"},
                    },
                    "cover_candidate_snapshot": {
                        "search_kind": "automatic",
                        "automatic_improvement_revision": 3,
                        "seen_automatic_improvement_revision": 2,
                    },
                    "track_id": 7001,
                    "track_key": "elp-ttpot-01",
                    "track_title": "Talkin' Bout",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 214,
                    "file_private_path": r"X:\SyntheticMusic\Progressive\ELP\01 - Talkin' Bout.flac",
                    "file_library_root_id": 1,
                    "file_library_root_category": "main_library",
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def execute(self, sql, params=None):
            if _is_missing_album_query(sql) or any(table in str(sql) for table in (
                    "library.local_album_musicbrainz_series", "library.local_album_musicbrainz_correction_rows")):
                return _InventoryCursor()
            executed.extend([sql, params])
            return FakeCursor()

    def connect(database_url: str):
        connect_calls.append(database_url)
        return FakeConnection()

    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "MUSIC_DIR": r"X:\SyntheticMusic",
        },
        connect=connect,
    )
    album_details_module.build_scrobbled_play_count_lookup = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("Postgres album detail payload should use prehydrated scrobble counts.")
    )
    album_details_module.build_track_preference_overlay_lookup = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("Postgres album detail payload should use prehydrated track preferences.")
    )

    payload = repository.build_album_detail_payload(
        "3::to the power of three",
        client_surface_class="tv",
    )

    assert payload is not None
    assert payload["album_id"] == 301
    assert payload["key"] == "3::to the power of three"
    assert payload["preview_only"] is False
    assert payload["track_count_preview"] == 1
    assert payload["track_rows"][0]["path"] == r"X:\SyntheticMusic\Progressive\ELP\01 - Talkin' Bout.flac"
    assert payload["tracks"][0]["artist"] == "Emerson, Lake & Palmer"
    assert payload["tracks"][0]["album_artist"] == "Emerson, Lake & Palmer"
    assert payload["tracks"][0]["album"] == "To the Power of Three"
    assert payload["tracks"][0]["cover_path"] == r"X:\SyntheticMusic\Progressive\ELP\cover.jpg"
    assert payload["cover_candidate_snapshot"] == {
        "search_kind": "automatic",
        "automatic_improvement_revision": 3,
        "seen_automatic_improvement_revision": 2,
        "has_unseen_automatic_improvement": True,
    }
    assert payload["poor_art_quality"] is True
    assert "_text_problem_reason_cache" not in payload
    json.dumps(payload)
    assert payload["track_rows"][0]["track_stats"]["scrobble_count"] == 0
    assert payload["track_rows"][0]["track_preference"]["allowed_actions"]["can_rate"] is True
    assert connect_calls == ["postgresql://album_haven_app@localhost/app"]
    assert payload["gallery_list_block"]["track_rows_source"] == "inline"
    assert executed[1] == {"album_key": "3::to the power of three"}
    sql = str(executed[0])
    assert "where library.local_albums.album_key = %(album_key)s" in sql
    assert "library.local_track_files.private_path as file_private_path" in sql
    assert "coalesce(scrobble_counts.scrobble_count, 0) as track_scrobble_count" in sql
    assert "track_preferences.rating as track_preference_rating" in sql
    assert "local_album_cover_candidate_snapshots" in sql
    assert "local_membership_candidate_file_ids as materialized" in sql
    assert "local_membership_parent_index as materialized" in sql
    assert "to_regclass('library.local_track_files_active_physical_parent_idx')" in sql
    assert "join local_membership_candidate_file_ids candidate_scope" in sql
    assert "jsonb_build_object('local_album_membership_problem'" in sql


def test_album_detail_keeps_disc_folders_and_rejects_an_outside_duplicate():
    from music_app.services.library_browse_postgres import _selected_artist_album_payloads

    def row(track_id, title, track_number, path):
        return {
            "artist_id": 3,
            "artist_name": "Fixture Artist",
            "album_id": 301,
            "album_key": "fixture-artist::one",
            "album_title": "One",
            "album_release_year": 2001,
            "album_metadata": {"album_artist": "Fixture Artist", "artists": ["Fixture Artist"]},
            "track_id": track_id,
            "track_key": f"one-{track_id}",
            "track_title": title,
            "track_artist_name": "Fixture Artist",
            "disc_number": 1 if "CD1" in path else 2,
            "track_number": track_number,
            "duration_seconds": 180 + track_number,
            "file_private_path": path,
            "file_entry": {
                "album": "One",
                "album_artist": "Fixture Artist",
                "artist": "Fixture Artist",
                "title": title,
                "duration_seconds": 180 + track_number,
            },
        }

    rows = [
        row(1, "First", 1, r"X:\Music\Fixture Artist\One\CD1\01 First.flac"),
        row(2, "Second", 2, r"X:\Music\Fixture Artist\One\CD1\02 Second.flac"),
        row(3, "Third", 1, r"X:\Music\Fixture Artist\One\CD2\01 Third.flac"),
        row(4, "First", 1, r"X:\Music\Loose copies\01 First.flac"),
    ]

    payload = _selected_artist_album_payloads(rows, "Fixture Artist")[0]

    assert [track["title"] for track in payload["tracks"]] == ["First", "Second", "Third"]
    assert all("Loose copies" not in track["path"] for track in payload["tracks"])


def test_postgres_album_detail_deduplicates_header_artists_without_collapsing_distinct_credits():
    from music_app.services.library_browse_postgres import _selected_artist_album_payloads

    raw_album_artist = (
        "Frank Churchill / Leigh Harline / Larry Morey / "
        "Frank Churchill / Larry Morey"
    )
    expected_artists = ["Frank Churchill", "Leigh Harline", "Larry Morey"]
    expected_display = " / ".join(expected_artists)
    rows = [
        {
            "artist_id": 3,
            "artist_name": raw_album_artist,
            "album_id": 301,
            "album_key": "snow-white-composite-credit::snow-white-and-the-seven-dwarfs",
            "album_title": "Snow White And The Seven Dwarfs",
            "album_release_year": 1937,
            "album_metadata": {
                "album_artist": raw_album_artist,
                "artists": expected_artists,
            },
            "track_id": 7001,
            "track_key": "snow-white-01",
            "track_title": "Overture",
            "track_artist_name": expected_display,
            "disc_number": 1,
            "track_number": 1,
            "duration_seconds": 131,
            "file_private_path": r"X:\SyntheticMusic\Snow White\01 - Overture.flac",
        }
    ]

    payloads = _selected_artist_album_payloads(rows, raw_album_artist)

    assert len(payloads) == 1
    album = payloads[0]
    assert album["album_artist"] == expected_display
    assert album["artists"] == expected_artists
    assert album["tracks"][0]["artist"] == expected_display
    header_artist_keys = [
        member.strip().casefold()
        for member in str(album["album_artist"]).split("/")
        if member.strip()
    ]
    assert header_artist_keys == [artist.casefold() for artist in expected_artists]
    assert len(header_artist_keys) == len(set(header_artist_keys))


@pytest.mark.parametrize(
    ("stored_origin", "expected_origin"),
    [("user", "user"), ("automatic", "automatic"), ("unknown", None)],
)
def test_postgres_selected_album_payload_exposes_normalized_cover_selection_origin(
    stored_origin,
    expected_origin,
):
    from music_app.services.library_browse_postgres import _selected_artist_album_payloads

    rows = [{
        "artist_id": 3,
        "artist_name": "Mastodon",
        "album_id": 301,
        "album_key": "mastodon::leviathan",
        "album_title": "Leviathan",
        "album_release_year": 2004,
        "album_metadata": {
            "album_artist": "Mastodon",
            "artists": ["Mastodon"],
            "cover_selection_origin": stored_origin,
        },
        "track_id": 7001,
        "track_key": "mastodon-leviathan-01",
        "track_title": "Blood and Thunder",
        "track_artist_name": "Mastodon",
        "disc_number": 1,
        "track_number": 1,
        "duration_seconds": 228,
        "file_private_path": r"X:\SyntheticMusic\Mastodon\Leviathan\01 - Blood and Thunder.flac",
    }]

    payloads = _selected_artist_album_payloads(rows, "Mastodon")

    assert payloads[0]["cover_selection_origin"] == expected_origin


def test_postgres_selected_artist_track_payload_preserves_cached_genre():
    from music_app.services.library_browse_postgres import _selected_artist_album_payloads

    rows = [
        {
            "artist_id": 3,
            "artist_name": "Fixture Artist",
            "album_id": 301,
            "album_key": "fixture-artist::fixture-album::2000",
            "album_title": "Fixture Album",
            "album_release_year": 2000,
            "album_metadata": {
                "album_artist": "Fixture Artist",
                "artists": ["Fixture Artist"],
            },
            "track_id": 7001,
            "track_key": "fixture-track-01",
            "track_title": "Fixture Track",
            "track_artist_name": "Fixture Artist",
            "disc_number": 1,
            "track_number": 1,
            "duration_seconds": 131,
            "file_private_path": r"X:\SyntheticMusic\Fixture Artist\Fixture Album\01 - Fixture Track.flac",
            "file_entry": {
                "album": "Fixture Album",
                "album_artist": "Fixture Artist",
                "artist": "Fixture Artist",
                "title": "Fixture Track",
                "genre": "Progressive Rock",
                "year": 2000,
            },
        }
    ]

    payloads = _selected_artist_album_payloads(rows, "Fixture Artist")

    assert payloads[0]["tracks"][0]["genre"] == "Progressive Rock"


def _persisted_non_album_override_row(
    *,
    track_id: int,
    title: str,
    track_number: int,
    private_path: str,
):
    row = _exception_album_row(
        track_id=track_id,
        track_key=f"exception-album-{track_id}",
        title=title,
        track_number=track_number,
        duration_seconds=120 + track_number,
        private_path=private_path,
    )
    row["exception_type"] = "Non-album rarity"
    return row


def _selected_artist_payload_for_exception_rows(monkeypatch, rows):
    from music_app.services import library_browse_postgres as browse_module

    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(repository, "_load_selected_artist_rows", lambda *_args, **_kwargs: rows)
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {
            "family_artists": [],
            "relation_views": {},
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
        },
    )
    return repository.build_selected_artist_payload(
        query_params={"artist": "Exception Artist", "surface": "albums", "omit_sidebar": "1"},
    )


def test_selected_artist_payload_never_sends_its_loose_tracks_as_the_library_wide_list(monkeypatch):
    """Owner NEW-LOOSE-RETURN-01 (11-29 hosted FTC-LOOSE-OWNER-002): after an artist, library-wide Loose Tracks showed
    only that artist's loose track, because the artist payload sent them under library_non_album_tracks."""
    from music_app.services import library_browse_postgres as browse_module

    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    artist_loose = {"path": "D:/Music/Rarity Artist/Album/01 Rarity.mp3", "title": "Rarity"}
    library_loose = {"path": "D:/Music/Strays/01 Stray.mp3", "title": "Stray"}
    monkeypatch.setattr(repository, "_load_selected_artist_rows", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **kwargs: (
        ([artist_loose], [artist_loose, library_loose]) if kwargs.get("include_library_wide") else [artist_loose]))
    monkeypatch.setattr(browse_module, "build_non_album_track_list", lambda entries, **_kwargs: list(entries))
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {
            "family_artists": [], "relation_views": {}, "alias_to_canonical": {}, "canonical_to_aliases": {},
        },
    )
    params = {"artist": "Rarity Artist", "surface": "albums", "omit_sidebar": "1", "include_non_album": "1"}

    payload = repository.build_selected_artist_payload(query_params=params)
    assert payload["non_album_tracks"] == [artist_loose]
    assert "library_non_album_tracks" not in payload

    payload = repository.build_selected_artist_payload(
        query_params={**params, "include_library_wide_non_album": "1"})
    assert payload["library_non_album_tracks"] == [artist_loose, library_loose]


def test_postgres_track_file_entry_batch_uses_effective_persisted_exception_values(
    monkeypatch,
):
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
    )

    selected_path = r"D:\Music\Exception Artist\Exception Album\01 Rarity.flac"
    unrelated_path = r"D:\Music\Exception Artist\Exception Album\02 Other.flac"
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: None,
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    selected_row = _persisted_non_album_override_row(
        track_id=9691,
        title="Rarity",
        track_number=1,
        private_path=selected_path,
    )
    selected_row["album_metadata"]["cover_revision"] = "revision-1"
    unrelated_row = _exception_album_row(
        track_id=9692,
        track_key="exception-album-9692",
        title="Other",
        track_number=2,
        duration_seconds=122,
        private_path=unrelated_path,
    )
    monkeypatch.setattr(
        repository,
        "_load_album_rows_by_track_paths",
        lambda track_paths: (
            [selected_row, unrelated_row]
            if track_paths == {selected_path}
            else []
        ),
    )

    entries = repository.build_track_file_entries_by_paths({selected_path})

    assert set(entries) == {selected_path}
    assert entries[selected_path]["exception_type"] == "Non-album rarity"
    assert entries[selected_path]["album"] == "Exception Album"
    assert entries[selected_path]["album_artist"] == "Exception Artist"
    assert entries[selected_path]["cover_path"] == "covers/exception.jpg"
    assert entries[selected_path]["cover_revision"] == "revision-1"


def test_postgres_track_file_entry_batch_resolves_detached_non_album_paths(
    monkeypatch,
):
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
    )

    selected_path = r"D:\Music\Exception Artist\Loose\01 Rarity.flac"
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: None,
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    candidate = _inventory_non_album_candidate(
        track_id=9693,
        title="Rarity",
        track_number=1,
        private_path=selected_path,
        raw_artist="Exception Artist",
        raw_album_artist="Exception Artist",
    )
    candidate["raw_file_album"] = ""
    monkeypatch.setattr(repository, "_load_album_rows_by_track_paths", lambda _paths: [])
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_non_album_candidates",
        lambda **kwargs: [candidate]
        if kwargs.get("private_paths") == {selected_path}
        else [],
    )

    entries = repository.build_track_file_entries_by_paths({selected_path})

    assert set(entries) == {selected_path}
    assert entries[selected_path]["exception_type"] == "Non-album rarity"
    assert entries[selected_path]["album"] == ""
    assert entries[selected_path]["album_artist"] == "Exception Artist"


def test_postgres_selected_artist_payload_excludes_persisted_non_album_override_and_keeps_sibling(
    monkeypatch,
):
    from music_app.services.library_browse_postgres import _selected_artist_sql

    overridden_path = r"D:\Music\Exception Artist\Exception Album\01 Rarity.flac"
    sibling_path = r"D:\Music\Exception Artist\Exception Album\02 Album Track.flac"
    payload = _selected_artist_payload_for_exception_rows(
        monkeypatch,
        [
            _persisted_non_album_override_row(
                track_id=9701,
                title="Rarity",
                track_number=1,
                private_path=overridden_path,
            ),
            _exception_album_row(
                track_id=9702,
                track_key="exception-album-9702",
                title="Album Track",
                track_number=2,
                duration_seconds=122,
                private_path=sibling_path,
            ),
        ],
    )

    albums = payload["primary_artist_groups"][0]["albums"]
    assert [track["path"] for track in albums[0]["tracks"]] == [sibling_path]
    assert albums[0]["tracks"][0]["is_problematic"] is True
    # Album Details shows these on hover without a Problematic Files request.
    reasons = albums[0]["tracks"][0]["problem_reasons"]
    assert reasons and all(isinstance(reason, str) and reason for reason in reasons)
    assert payload["album_count"] == 1
    sql = " ".join(_selected_artist_sql().split())
    assert "library.exception_overrides" in sql
    assert "override_payload ->> 'exception_type'" in sql


def test_postgres_selected_artist_payload_omits_album_when_all_tracks_have_persisted_non_album_overrides(
    monkeypatch,
):
    first_path = r"D:\Music\Exception Artist\Exception Album\01 Rarity.flac"
    second_path = r"D:\Music\Exception Artist\Exception Album\02 Interview.flac"
    payload = _selected_artist_payload_for_exception_rows(
        monkeypatch,
        [
            _persisted_non_album_override_row(
                track_id=9711,
                title="Rarity",
                track_number=1,
                private_path=first_path,
            ),
            _persisted_non_album_override_row(
                track_id=9712,
                title="Interview",
                track_number=2,
                private_path=second_path,
            ),
        ],
    )

    assert payload["primary_artist_groups"] == []
    assert payload["artist_groups"] == []
    assert payload["album_count"] == 0


def test_postgres_selected_artist_blank_override_masks_embedded_non_album_value(
    monkeypatch,
):
    path = r"D:\Music\Exception Artist\Exception Album\01 Restored.flac"
    row = _exception_album_row(
        track_id=9713,
        track_key="exception-album-9713",
        title="Restored",
        track_number=1,
        duration_seconds=123,
        private_path=path,
        exception_type="Non-album rarity",
    )
    row["exception_type"] = ""
    row["exception_override_present"] = True

    payload = _selected_artist_payload_for_exception_rows(monkeypatch, [row])

    albums = payload["primary_artist_groups"][0]["albums"]
    assert [track["path"] for track in albums[0]["tracks"]] == [path]


def test_postgres_album_detail_payload_excludes_persisted_non_album_override_and_keeps_sibling(
    monkeypatch,
):
    monkeypatch.setattr("music_app.services.library_browse_postgres._require_duplicate_identity_helpers",
                        lambda _connection, _database_url: None)  # The fake has the identity helpers.
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
        _album_detail_sql,
    )

    overridden_path = r"D:\Music\Exception Artist\Exception Album\01 Rarity.flac"
    sibling_path = r"D:\Music\Exception Artist\Exception Album\02 Album Track.flac"
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _EmptyMissingAlbumConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_album_detail_rows",
        lambda _album_key, **_kwargs: [
            _persisted_non_album_override_row(
                track_id=9721,
                title="Rarity",
                track_number=1,
                private_path=overridden_path,
            ),
            _exception_album_row(
                track_id=9722,
                track_key="exception-album-9722",
                title="Album Track",
                track_number=2,
                duration_seconds=122,
                private_path=sibling_path,
            ),
        ],
    )

    payload = repository.build_album_detail_payload("exception-artist-exception-album")

    assert payload is not None
    assert [track["path"] for track in payload["tracks"]] == [sibling_path]
    assert payload["track_count_preview"] == 1
    sql = " ".join(_album_detail_sql().split())
    assert "library.exception_overrides" in sql
    assert "override_payload ->> 'exception_type'" in sql


def test_postgres_album_detail_blank_override_masks_embedded_non_album_value(
    monkeypatch,
):
    monkeypatch.setattr("music_app.services.library_browse_postgres._require_duplicate_identity_helpers",
                        lambda _connection, _database_url: None)  # The fake has the identity helpers.
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
    )

    path = r"D:\Music\Exception Artist\Exception Album\01 Restored.flac"
    row = _exception_album_row(
        track_id=9723,
        track_key="exception-album-9723",
        title="Restored",
        track_number=1,
        duration_seconds=123,
        private_path=path,
        exception_type="Non-album rarity",
    )
    row["exception_type"] = ""
    row["exception_override_present"] = True
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _EmptyMissingAlbumConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_album_detail_rows",
        lambda _album_key, **_kwargs: [row],
    )

    payload = repository.build_album_detail_payload(
        "exception-artist-exception-album"
    )

    assert payload is not None
    assert [track["path"] for track in payload["tracks"]] == [path]


def test_postgres_album_detail_payload_omits_album_when_all_tracks_have_persisted_non_album_overrides(
    monkeypatch,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _EmptyMissingAlbumConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_album_detail_rows",
        lambda _album_key, **_kwargs: [
            _persisted_non_album_override_row(
                track_id=9731,
                title="Rarity",
                track_number=1,
                private_path=r"D:\Music\Exception Artist\Exception Album\01 Rarity.flac",
            ),
            _persisted_non_album_override_row(
                track_id=9732,
                title="Interview",
                track_number=2,
                private_path=r"D:\Music\Exception Artist\Exception Album\02 Interview.flac",
            ),
        ],
    )

    assert repository.build_album_detail_payload("exception-artist-exception-album") is None


def test_postgres_album_projections_mark_full_scope_for_incomplete_track_order(monkeypatch):
    monkeypatch.setattr("music_app.services.library_browse_postgres._require_duplicate_identity_helpers",
                        lambda _connection, _database_url: None)  # The fake has the identity helpers.
    import music_app.services.album_details as album_details_module
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
        _problematic_album_detail_payload,
        _problematic_album_projection_payloads,
    )

    problematic_path = r"D:\Music\Neal Morse\Neal Morse Plays Pink Floyd\18 - Echoes.flac"
    healthy_path = r"D:\Music\Neal Morse\Neal Morse Plays Pink Floyd\02 - Breathe.flac"
    ignored_only_path = r"D:\Music\Neal Morse\Neal Morse Plays Pink Floyd\03 - Time.flac"

    problematic_row = _normal_problematic_product_row(
        album_key="neal-morse::neal-morse-plays-pink-floyd",
        album_title="Neal Morse Plays Pink Floyd",
    )
    problematic_row.update({
        "album_cover_path": r"D:\Music\Neal Morse\Neal Morse Plays Pink Floyd\cover.jpg",
        "album_release_year": 2023,
        "artist_name": "Neal Morse",
        "track_id": 518,
        "track_key": "neal-morse-pink-floyd-18",
        "track_title": "Echoes",
        "track_number": None,
        "file_private_path": problematic_path,
    })
    problematic_row["album_metadata"] = {
        "album_artist": "Neal Morse",
        "artists": ["Neal Morse"],
    }
    problematic_row["file_entry"] = {
        "path": problematic_path,
        "album": "Neal Morse Plays Pink Floyd",
        "album_artist": "Neal Morse",
        "artist": "Neal Morse",
        "title": "Echoes",
        "year": "2023",
        "track_number": None,
    }

    healthy_row = _normal_problematic_product_row(
        album_key="neal-morse::neal-morse-plays-pink-floyd",
        album_title="Neal Morse Plays Pink Floyd",
    )
    healthy_row.update({
        "album_cover_path": r"D:\Music\Neal Morse\Neal Morse Plays Pink Floyd\cover.jpg",
        "album_release_year": 2023,
        "artist_name": "Neal Morse",
        "track_id": 502,
        "track_key": "neal-morse-pink-floyd-02",
        "track_title": "Breathe",
        "track_number": 2,
        "file_private_path": healthy_path,
    })
    healthy_row["album_metadata"] = dict(problematic_row["album_metadata"])
    healthy_row["file_entry"] = {
        "path": healthy_path,
        "album": "Neal Morse Plays Pink Floyd",
        "album_artist": "Neal Morse",
        "artist": "Neal Morse",
        "title": "Breathe",
        "year": "2023",
        "track_number": 2,
    }

    ignored_only_row = _normal_problematic_product_row(
        album_key="neal-morse::neal-morse-plays-pink-floyd",
        album_title="Neal Morse Plays Pink Floyd",
    )
    ignored_only_row.update({
        "album_cover_path": r"D:\Music\Neal Morse\Neal Morse Plays Pink Floyd\cover.jpg",
        "album_release_year": 2023,
        "artist_name": "Neal Morse",
        "track_id": 503,
        "track_key": "neal-morse-pink-floyd-03",
        "track_title": "Time",
        "track_number": None,
        "file_private_path": ignored_only_path,
        "ignored_repair_keys": [f"{ignored_only_path}::track_number"],
    })
    ignored_only_row["album_metadata"] = dict(problematic_row["album_metadata"])
    ignored_only_row["file_entry"] = {
        "path": ignored_only_path,
        "album": "Neal Morse Plays Pink Floyd",
        "album_artist": "Neal Morse",
        "artist": "Neal Morse",
        "title": "Time",
        "year": "2023",
        "track_number": None,
    }
    projection_rows = [healthy_row, ignored_only_row, problematic_row]
    authoritative_detail = _problematic_album_detail_payload(
        _problematic_album_projection_payloads(projection_rows)[0]
    )
    assert authoritative_detail is not None
    assert set(authoritative_detail["problematic_track_paths"]) == {
        healthy_path,
        ignored_only_path,
        problematic_path,
    }

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _EmptyMissingAlbumConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_album_detail_rows",
        lambda _album_key, **_kwargs: projection_rows,
    )
    monkeypatch.setattr(
        repository,
        "_load_album_rows_by_track_paths",
        lambda _track_paths: projection_rows,
    )
    monkeypatch.setattr(
        repository,
        "_load_problematic_file_rows",
        lambda **_kwargs: projection_rows,
    )
    monkeypatch.setattr(album_details_module, "build_scrobbled_play_count_lookup", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(album_details_module, "build_track_preference_overlay_lookup", lambda *_args, **_kwargs: {})

    payload = repository.build_album_detail_payload("neal-morse::neal-morse-plays-pink-floyd")

    assert payload is not None
    tracks_by_path = {track["path"]: track for track in payload["tracks"]}
    assert tracks_by_path[problematic_path]["is_problematic"] is True
    assert tracks_by_path[healthy_path]["is_problematic"] is True
    assert tracks_by_path[ignored_only_path]["is_problematic"] is True

    structural_payloads = repository.build_album_payloads_by_track_paths(
        {problematic_path},
    )

    assert len(structural_payloads) == 1
    structural_tracks_by_path = {
        track["path"]: track
        for track in structural_payloads[0]["tracks"]
    }
    assert structural_tracks_by_path[problematic_path]["is_problematic"] is True
    assert structural_tracks_by_path[healthy_path]["is_problematic"] is True
    assert structural_tracks_by_path[ignored_only_path]["is_problematic"] is True


def test_album_detail_sql_scopes_ignored_repairs_to_requested_album_paths():
    from music_app.services.library_browse_postgres import (
        _album_detail_sql,
        _album_rows_by_track_paths_sql,
    )

    sql = " ".join(_album_detail_sql().split()).lower()
    ignored_rollup = sql.split("ignored_repair_rollup as (", 1)[1].split(") select", 1)[0]

    assert "library.local_albums.album_key = %(album_key)s" in ignored_rollup
    assert "split_part(library.ignored_repairs.repair_key, '::', 1)" in ignored_rollup
    assert "library.local_track_files.private_path" in ignored_rollup
    assert "library.ignored_repairs.repair_key ~ '::problem-album::[^:]+$'" in ignored_rollup
    assert "library.ignored_repairs.metadata ->> 'album_key'" in ignored_rollup
    assert "library.local_track_files.library_id" not in ignored_rollup
    assert "group by library.ignored_repairs.library_id" not in ignored_rollup

    structural_sql = " ".join(_album_rows_by_track_paths_sql().split()).lower()
    # Materialized (d96ee54cc): inlined, the planner reran the rollup per track row (140 s for one cover batch).
    structural_rollup = structural_sql.split("ignored_repair_rollup as materialized (", 1)[1].split(
        ") separate_release_rollup", 1
    )[0]
    assert "library.ignored_repairs.repair_key ~ '::problem-album::[^:]+$'" in structural_rollup
    assert "library.ignored_repairs.metadata ->> 'album_key'" in structural_rollup
    assert "library.local_track_files.library_id" not in structural_rollup
    assert "matched_album_ids.album_id = library.local_albums.id" in structural_rollup


def test_album_detail_sql_scopes_history_and_preferences_to_requested_album():
    from music_app.services.library_browse_postgres import _album_detail_sql

    sql = " ".join(_album_detail_sql().split()).lower()
    legacy = sql.split("legacy_scrobble_counts as (", 1)[1].split("), measured_scrobble_counts", 1)[0]
    measured = sql.split("measured_scrobble_counts as (", 1)[1].split("), scrobble_counts", 1)[0]
    preferences = sql.split("track_preferences as (", 1)[1].split("), ignored_repair_rollup", 1)[0]

    for scoped_cte in (legacy, measured, preferences):
        assert "library.local_albums.album_key = %(album_key)s" in scoped_cte


def test_album_detail_sql_excludes_tracks_without_an_active_file():
    from music_app.services.library_browse_postgres import _album_detail_sql

    sql = " ".join(_album_detail_sql().split()).lower()
    detail_joins = sql.split("from library.local_albums", 1)[1]

    assert "join library.local_tracks" in detail_joins
    assert "left join library.local_tracks" not in detail_joins
    assert (
        "join library.local_track_files on library.local_track_files.track_id = "
        "library.local_tracks.id and library.local_track_files.scan_cache_stale is false"
    ) in detail_joins
    assert "metadata #>> '{{scan_cache,stale}}'" not in detail_joins


def test_album_detail_sql_keeps_joint_credit_album_without_synthetic_owner_artist():
    from music_app.services.library_browse_postgres import _album_detail_sql

    sql = " ".join(_album_detail_sql().split()).lower()
    detail_joins = sql.split("from library.local_albums", 1)[1]

    assert (
        "left join library.local_artists on "
        "library.local_artists.library_id = library.local_albums.library_id "
        "and library.local_artists.id = library.local_albums.artist_id"
    ) in detail_joins


def test_postgres_album_detail_preserves_raw_featured_title_and_projects_track_artist_credit(monkeypatch):
    monkeypatch.setattr("music_app.services.library_browse_postgres._require_duplicate_identity_helpers",
                        lambda _connection, _database_url: None)  # The fake has the identity helpers.
    import music_app.services.album_details as album_details_module
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
        _album_detail_sql,
    )

    raw_title = "Signal (feat. Featured Voice)"
    repository = PostgresLibraryBrowseRepository(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "MUSIC_DIR": r"X:\SyntheticMusic",
        },
        connect=lambda _database_url: _EmptyMissingAlbumConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        repository,
        "_load_album_detail_rows",
        lambda _album_key, **_kwargs: [
            {
                "artist_id": 3,
                "artist_name": "Various Artists",
                "artist_sort_name": "Various Artists",
                "album_id": 301,
                "album_key": "various-artists::signals",
                "album_title": "Signals",
                "album_release_year": 2026,
                "album_cover_path": r"X:\SyntheticMusic\Various Artists\Signals\cover.jpg",
                "album_metadata": {
                    "album_artist": "Various Artists",
                    "artists": ["Solo Voice", "Featured Voice"],
                },
                "track_id": 7001,
                "track_key": "signals-01",
                "track_title": raw_title,
                "track_artist_name": "Various Artists",
                "track_metadata": {"secondaryCredit": "feat. Persisted Voice"},
                "disc_number": 1,
                "track_number": 1,
                "duration_seconds": 214,
                "file_private_path": r"X:\SyntheticMusic\Various Artists\Signals\01 - Signal.flac",
                "file_library_root_id": 1,
                "file_library_root_category": "main_library",
                "file_entry": {"artist": "Solo Voice"},
            }
        ],
    )
    monkeypatch.setattr(
        album_details_module,
        "build_scrobbled_play_count_lookup",
        lambda *_args, **_kwargs: {},
    )
    monkeypatch.setattr(
        album_details_module,
        "build_track_preference_overlay_lookup",
        lambda *_args, **_kwargs: {},
    )

    payload = repository.build_album_detail_payload("various-artists::signals")

    assert payload is not None
    assert payload["tracks"][0]["title"] == raw_title
    assert payload["tracks"][0]["artist"] == "Solo Voice"
    assert payload["track_rows"][0]["title"] == "Signal"
    assert payload["tracks"][0]["secondary_credit"] == "feat. Persisted Voice"
    assert payload["track_rows"][0]["secondary_artist"] == "feat. Persisted Voice"
    sql = " ".join(_album_detail_sql().split())
    assert "left join library.local_artists track_artists" in sql
    assert "track_artists.name as track_artist_name" in sql
    assert "library.local_tracks.metadata as track_metadata" in sql


def test_postgres_direct_search_matches_album_ids_before_fetching_all_track_rows():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed: list[object] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_id": 10,
                    "artist_name": "Broadcast",
                    "artist_sort_name": "Broadcast",
                    "album_id": 101,
                    "album_key": "broadcast-tender-buttons",
                    "album_title": "Tender Buttons",
                    "album_release_year": 2005,
                    "album_cover_path": "covers/tender.jpg",
                    "album_metadata": {
                        "album_artist": "Broadcast",
                        "artists": ["Broadcast"],
                    },
                    "track_count": 2,
                    "total_duration_seconds": 316,
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )

    payload = repository.build_search_payload(query_params={"surface": "albums", "q": "needle"})

    albums = payload["artist_groups"][0]["albums"]
    assert len(albums) == 1
    assert albums[0]["preview_only"] is True
    assert albums[0]["track_count_preview"] == 2
    assert albums[0]["total_duration_seconds"] == 316
    assert albums[0]["total_duration_display"] == "5m 16s"
    assert "tracks" not in albums[0]

    sql = next(
        statement
        for statement in executed
        if isinstance(statement, str)
        and "visible_album_ids as materialized" in statement
    )
    assert "visible_album_ids as materialized (" in sql
    assert "matched_album_ids as materialized (" in sql
    assert "from matched_album_ids" in sql
    assert "library.local_albums.id = matched_album_ids.album_id" in sql
    assert "join album_rows" not in sql
    assert "matched_album_identities as (" in sql
    assert "join matched_album_identities" in sql


def test_postgres_search_payload_preserves_aggregate_preview_rows_without_track_identity(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(repository, "_load_exact_artist_match", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: [
            {
                "artist_id": 70,
                "artist_name": "E2E Rarity Artist",
                "artist_sort_name": "E2E Rarity Artist",
                "album_id": 701,
                "album_key": "e2e-rarity-artist-two-track-rarity-fixture",
                "album_title": "Two Track Rarity Fixture",
                "album_release_year": 2026,
                "album_cover_path": None,
                "album_metadata": {
                    "album_artist": "E2E Rarity Artist",
                    "artists": ["E2E Rarity Artist"],
                },
                "track_count": 2,
                "total_duration_seconds": 316,
            }
        ],
    )

    payload = repository.build_search_payload(
        query_params={
            "surface": "albums",
            "q": "rarity fixture",
            "all_artists": "1",
            "omit_sidebar": "1",
        },
    )

    assert [group["artist"] for group in payload["artist_groups"]] == ["E2E Rarity Artist"]
    albums = payload["artist_groups"][0]["albums"]
    assert [album["name"] for album in albums] == ["Two Track Rarity Fixture"]
    assert albums[0]["track_count_preview"] == 2
    assert albums[0]["total_duration_seconds"] == 316
    assert albums[0]["total_duration_display"] == "5m 16s"


def test_postgres_direct_search_scans_each_indexed_base_table_once_before_album_expansion():
    from music_app.services.library_browse_postgres import _search_preview_sql

    sql = " ".join(_search_preview_sql().split())

    # Album title, track title, file basename, file stem, disc subtitle; artist names fold accents.
    # Delivery 2 adds, in the same indexed scans: applied MusicBrainz corrections (S4) of album
    # title and album artist and of track title and track artist, the small MusicBrainz series
    # table (S6), and one indexed scan of the few releases credited under another name than the
    # artist's main one (0275), never of the albums.
    assert sql.count("like lower(%(query_like)s)") == 11
    assert sql.count("like library.fold_search_accents(%(query_like)s)") == 4
    assert sql.count("from library.local_albums where") == (
        sql.count("from library.local_albums where lower(btrim(coalesce(")
        + sql.count("from library.local_albums where library.fold_search_accents("))
    assert sql.count("from integration.musicbrainz_releases releases") == 1
    assert sql.count("from library.local_tracks where") == 1
    assert "where lower(btrim(integration.musicbrainz_series.name)) like lower(%(query_like)s)" in sql
    assert "album_title_matches as materialized (" in sql
    assert "display_artist_matches as materialized (" in sql
    assert "credited_album_artist_matches as materialized (" in sql
    assert "credited_raw_artist_matches as materialized (" in sql
    assert "track_title_matches as materialized (" in sql
    assert "file_name_matches as materialized (" in sql
    assert "file_basename_matches as materialized (" not in sql
    assert "file_stem_matches as materialized (" not in sql
    assert "from library.local_albums where lower(btrim(coalesce(library.local_albums.title, '')))" in sql
    assert "from library.local_artists where library.fold_search_accents(library.local_artists.name)" in sql
    assert (
        "library.fold_search_accents(library.local_albums.metadata ->> 'album_artist') "
        "like library.fold_search_accents(%(query_like)s)"
    ) in sql
    assert (
        "lower(btrim(coalesce(library.local_tracks.title, ''))) "
        "like lower(%(query_like)s)"
    ) in sql
    # File names, then CD names through their own partial index.
    assert sql.count("from library.local_track_files where") == 2
    assert "matched_track_album_ids as materialized (" in sql
    assert "search_candidate_album_ids as materialized (" in sql
    assert "eligible_matched_track_album_ids as materialized (" in sql
    # Each candidate album's tracks, then their files, by index (2026-12-01: never albums x files).
    assert (
        "from search_candidate_album_ids join bootstrap_context "
        "on bootstrap_context.library_id = search_candidate_album_ids.library_id cross join lateral ( "
        "select keyed.* from library.local_tracks keyed "
        "where keyed.album_id = search_candidate_album_ids.album_id offset 0 ) as candidate_track"
    ) in sql
    assert "join album_rows" not in sql
    assert sql.count("from matched_album_ids") == 1
    assert (
        "matched_album_identities as ( select distinct "
        "matched_album_rows.library_id, matched_album_rows.album_id from matched_album_rows )"
    ) in sql
    assert "join matched_album_identities" in sql
    assert "sum(distinct library.local_tracks.duration_seconds)" not in sql


def test_album_eligibility_missing_albums_and_selected_problematic_albums_skip_inactive_roots():
    """FTC-LIBROOTS-026: a removed (inactive) root's albums, missing ones included, leave the gallery, search
    and Problematic Files."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services.library_browse_postgres import _eligible_album_tracks_cte_sql, _problematic_files_sql

    def skips_inactive(sql, file_ref, root_id=None):
        root_id = root_id or f"{file_ref}.library_root_id"
        return (f"where inactive_root.id = {root_id} and inactive_root.is_active is false"
                in " ".join(sql.split()).lower())

    # A CUE logical track has no file row: its media source's root decides.
    assert skips_inactive(_eligible_album_tracks_cte_sql(), None, root_id=(
        "coalesce(library.local_track_files.library_root_id, library.cue_media_sources.library_root_id)"))
    missing = browse._missing_albums_sql(scoped_albums=True)
    # The missing-album rows and the album's file rollup both skip a removed root's files.
    assert " ".join(missing.split()).lower().count("inactive_root.is_active is false") == 2
    assert skips_inactive(missing, "library.local_track_files")
    assert skips_inactive(browse._missing_album_order_sql(), "files")
    search = browse._search_preview_sql()
    assert skips_inactive(search, "library.local_track_files") and skips_inactive(search, "file_name_matches")
    selected = " ".join(_problematic_files_sql(candidate_summary=True, selected_album_ids=True).split()).lower()
    assert ("on selected_root.id = selected_file.library_root_id and selected_root.is_active is true") in selected


def test_album_eligibility_uses_index_addressable_override_precedence_without_or_scan():
    from music_app.services.library_browse_postgres import (
        _eligible_album_tracks_cte_sql,
        _exact_artist_match_sql,
        _search_preview_sql,
    )

    sql = " ".join(_eligible_album_tracks_cte_sql().split()).lower()

    assert "track_override_defaults as materialized (" in sql
    assert "select distinct on (" in sql
    assert "library.exception_overrides.track_id )" in sql
    assert "left join library.exception_overrides as path_override" in sql
    assert "path_override.track_key = library.local_track_files.private_path" in sql
    assert "left join track_override_defaults as track_override" in sql
    assert "track_override.track_id = library.local_tracks.id" in sql
    assert "library.local_track_files.scan_cache_stale is false" in sql
    assert "metadata #>> '{scan_cache,stale}'" not in sql
    assert (
        "when path_override.override_payload ? 'exception_type' "
        "then path_override.override_payload ->> 'exception_type'"
    ) in sql
    assert "or library.exception_overrides.track_id = library.local_tracks.id" not in sql
    assert "eligible_album_tracks as not materialized (" in " ".join(
        _exact_artist_match_sql().split()
    ).lower()
    assert "eligible_album_tracks as materialized (" in " ".join(
        _search_preview_sql().split()
    ).lower()


def test_search_deduplicates_visible_albums_and_checks_track_match_eligibility_once():
    from music_app.services.library_browse_postgres import _search_preview_sql

    sql = " ".join(_search_preview_sql().split()).lower()

    # Eligible tracks come only from visible candidates, so their albums are the visible albums
    # without a second album lookup per track.
    assert (
        "visible_album_ids as materialized ( select distinct "
        "eligible_album_tracks.library_id, eligible_album_tracks.album_id from eligible_album_tracks )"
    ) in sql
    assert "matched_track_album_ids as materialized (" in sql
    assert "eligible_matched_track_album_ids as materialized (" in sql
    assert sql.count("join eligible_album_tracks") == 1
    # Owner 2026-11-18 "love" search: joining the eligible matches to visible_album_ids again compared
    # every pair of the two lists (2.8 M pairs); they are visible already.
    assert (
        "select eligible_matched_track_album_ids.album_id "
        "from eligible_matched_track_album_ids )"
    ) in sql


def test_related_artist_preview_scopes_album_eligibility_to_the_requested_family():
    from music_app.services.library_browse_postgres import _artist_preview_rows_sql

    sql = " ".join(_artist_preview_rows_sql().split()).lower()

    target_artists_position = sql.index("target_artists as (")
    candidate_albums_position = sql.index("search_candidate_album_ids as materialized (")
    eligible_tracks_position = sql.index("eligible_album_tracks as materialized (")

    assert target_artists_position < candidate_albums_position < eligible_tracks_position
    # Each candidate album's tracks, then their files, by index (2026-12-01: never albums x files).
    assert (
        "from search_candidate_album_ids join bootstrap_context "
        "on bootstrap_context.library_id = search_candidate_album_ids.library_id cross join lateral ( "
        "select keyed.* from library.local_tracks keyed "
        "where keyed.album_id = search_candidate_album_ids.album_id offset 0 ) as candidate_track"
    ) in sql
    assert (
        "select distinct library.local_albums.library_id, "
        "library.local_albums.id as album_id from target_artists"
    ) in sql


def test_selected_artist_preview_scopes_album_eligibility_to_the_requested_artists():
    from music_app.services.library_browse_postgres import _selected_artist_preview_sql

    sql = " ".join(_selected_artist_preview_sql().split()).lower()

    target_artists_position = sql.index("target_artists as (")
    candidate_albums_position = sql.index("search_candidate_album_ids as materialized (")
    eligible_tracks_position = sql.index("eligible_album_tracks as materialized (")

    assert target_artists_position < candidate_albums_position < eligible_tracks_position
    # Each candidate album's tracks, then their files, by index (2026-12-01: never albums x files).
    assert (
        "from search_candidate_album_ids join bootstrap_context "
        "on bootstrap_context.library_id = search_candidate_album_ids.library_id cross join lateral ( "
        "select keyed.* from library.local_tracks keyed "
        "where keyed.album_id = search_candidate_album_ids.album_id offset 0 ) as candidate_track"
    ) in sql
    assert (
        "select distinct library.local_albums.library_id, "
        "library.local_albums.id as album_id from target_artists"
    ) in sql


def test_postgres_album_payloads_by_track_paths_exclude_stale_track_files_from_both_joins():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed: list[object] = []

    class FakeCursor:
        def fetchall(self):
            return []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_album_payloads_by_track_paths({r"D:\Music\Artist\Album\01.flac"})

    assert payload == []
    assert executed[1] == {"track_paths": [r"D:\Music\Artist\Album\01.flac"]}
    sql = str(executed[0])
    stale_predicate = (
        "coalesce((library.local_track_files.metadata #>> '{scan_cache,stale}')::boolean, false) is false"
    )
    assert sql.count(stale_predicate) == 2

    compact_sql = " ".join(sql.split())
    assert (
        "join library.local_track_files on library.local_track_files.track_id = library.local_tracks.id "
        f"and {stale_predicate}"
    ) in compact_sql
    assert (
        "left join library.local_track_files on library.local_track_files.track_id = library.local_tracks.id "
        f"and {stale_predicate}"
    ) in compact_sql


def test_postgres_album_payloads_by_track_paths_applies_separate_release_split_to_requested_paths():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    requested_path = r"D:\Music\Split Artist\Split Album\1999\01.flac"
    other_path = r"D:\Music\Split Artist\Split Album\2001\01.flac"
    executed: list[object] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "artist_name": "Split Artist",
                    "artist_sort_name": "Split Artist",
                    "album_id": 501,
                    "album_key": "split artist::split album",
                    "album_title": "Split Album",
                    "album_release_year": None,
                    "album_cover_path": "covers/split.jpg",
                    "album_metadata": {
                        "album_artist": "Split Artist",
                        "artists": ["Split Artist"],
                    },
                    "track_id": 9001,
                    "track_key": "split-1999-01",
                    "track_title": "1999 Track",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 120,
                    "file_private_path": requested_path,
                    "file_library_root_id": 7,
                    "file_library_root_category": "library",
                    "file_entry": {
                        "path": requested_path,
                        "album": "Split Album",
                        "album_artist": "Split Artist",
                        "artist": "Split Artist",
                        "title": "1999 Track",
                        "year": "1999",
                    },
                    "separate_release_keys": ["split artist::split album"],
                },
                {
                    "artist_name": "Split Artist",
                    "artist_sort_name": "Split Artist",
                    "album_id": 501,
                    "album_key": "split artist::split album",
                    "album_title": "Split Album",
                    "album_release_year": None,
                    "album_cover_path": "covers/split.jpg",
                    "album_metadata": {
                        "album_artist": "Split Artist",
                        "artists": ["Split Artist"],
                    },
                    "track_id": 9002,
                    "track_key": "split-2001-01",
                    "track_title": "2001 Track",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 121,
                    "file_private_path": other_path,
                    "file_library_root_id": 7,
                    "file_library_root_category": "library",
                    "file_entry": {
                        "path": other_path,
                        "album": "Split Album",
                        "album_artist": "Split Artist",
                        "artist": "Split Artist",
                        "title": "2001 Track",
                        "year": "2001",
                    },
                    "separate_release_keys": ["split artist::split album"],
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_album_payloads_by_track_paths({requested_path})

    assert executed[1] == {"track_paths": [requested_path]}
    assert "scan_cache,file_entry" in str(executed[0])
    assert payload == [
        {
            "album_id": 501,
            "key": "split artist::split album::year::1999",
            "album_ref": "split artist::split album::year::1999",
            "_persisted_album_key": "split artist::split album",
            "album_id": 501,
            "selected_covers_loaded": False,
            "name": "Split Album",
            "album_artist": "Split Artist",
            "artists": ["Split Artist"],
            "cover_path": "covers/split.jpg",
            "cover_revision": None,
            "cover_selection_origin": None,
            "local_cover_width": None,
            "local_cover_height": None,
            "remote_cover_url": None,
            "remote_cover_thumbnail_url": None,
            "remote_cover_source": None,
            "remote_cover_source_label": None,
            "remote_cover_album_url": None,
            "remote_cover_width": None,
            "remote_cover_height": None,
            "year": "1999",
            "release_date": None,
            "edition": None,
            "is_split_album": False,
            "root_provenance": {},
            "library_root_id": 7,
            "library_root_category": "library",
            "track_count_preview": 1,
            "total_duration_seconds": 120,
            "total_duration_display": "2m 00s",
                "tracks": [
                    {
                        "key": "split-1999-01",
                        "track_ref": "split-1999-01",
                        "cue_segment_ref": None,
                        "source_kind": None,
                        "title": "1999 Track",
                        "artist": "Split Artist",
                        "album_artist": "Split Artist",
                        "album": "Split Album",
                        "secondary_credit": "",
                        "genre": "",
                        "year": "1999",
                        "is_problematic": True,
                        "problem_reasons": ["Missing track number"],
                        "cover_path": "covers/split.jpg",
                        "cover_revision": None,
                        "disc_number": 1,
                        "disc_number_raw": None,
                    "total_discs": None,
                    "disc_subtitle": None,
                    "album_type": None,
                        "track_number": 1,
                        "duration_seconds": 120,
                        "duration_display": "2m 00s",
                        "sample_rate": None,
                        "path": requested_path,
                        "track_scrobble_count": 0,
                        "track_preference_overlay": {"rating": None, "love_tier": None},
                    }
                ],
                "open_directory_ref": [f"{requested_path}::0"],
                "artist_relationship": "owned",
                "is_split_album": False,
            "preview_only": False,
        }
    ]


def test_postgres_album_payloads_by_track_paths_excludes_any_custom_exception_type():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    requested_path = r"D:\Music\Exception Artist\Exception Album\01.flac"
    executed: list[object] = []

    class FakeCursor:
        def fetchall(self):
            return [
                _exception_album_row(
                    track_id=9601,
                    track_key="exception-album-01",
                    title="Exception Track",
                    track_number=1,
                    duration_seconds=121,
                    private_path=requested_path,
                    exception_type="Postgres override",
                ),
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_album_payloads_by_track_paths({requested_path})

    assert payload == []
    sql = str(executed[0])
    compact_sql = " ".join(sql.split())
    assert "library.exception_overrides" in sql
    assert "left join lateral" in compact_sql
    assert "coalesce(exception_override.override_payload, '{}'::jsonb)" in sql
    assert "library.exception_overrides.track_key = library.local_track_files.private_path" in compact_sql
    assert "library.exception_overrides.track_id = library.local_tracks.id" in compact_sql
    assert (
        "order by case "
        "when library.exception_overrides.track_key = library.local_track_files.private_path then 0 "
        "when library.exception_overrides.track_id = library.local_tracks.id then 1 "
        "else 2 end"
    ) in compact_sql
    assert "scan_cache,file_entry" in sql
    assert executed[1] == {"track_paths": [requested_path]}


def test_postgres_album_payloads_by_track_paths_excludes_exception_track_and_keeps_sibling():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    requested_path = r"D:\Synthetic Music\Exception Artist\Exception Album\01 Apply Rarity.flac"
    sibling_path = r"D:\Synthetic Music\Exception Artist\Exception Album\02 Remain Editable.flac"
    executed: list[object] = []

    class FakeCursor:
        def fetchall(self):
            return [
                _exception_album_row(
                    track_id=9601,
                    track_key="exception-album-01",
                    title="Apply Rarity",
                    track_number=1,
                    duration_seconds=121,
                    private_path=requested_path,
                    exception_type="Non-album rarity",
                ),
                _exception_album_row(
                    track_id=9602,
                    track_key="exception-album-02",
                    title="Remain Editable",
                    track_number=2,
                    duration_seconds=122,
                    private_path=sibling_path,
                ),
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_album_payloads_by_track_paths({requested_path, sibling_path})

    assert payload == [
        {
            "album_id": 601,
            "key": "exception-artist-exception-album",
            "album_ref": "exception-artist-exception-album",
            "_persisted_album_key": "exception-artist-exception-album",
            "album_id": 601,
            "selected_covers_loaded": False,
            "name": "Exception Album",
            "is_split_album": False,
            "album_artist": "Exception Artist",
            "artists": ["Exception Artist"],
            "cover_path": "covers/exception.jpg",
            "cover_revision": None,
            "cover_selection_origin": None,
            "local_cover_width": None,
            "local_cover_height": None,
            "remote_cover_url": None,
            "remote_cover_thumbnail_url": None,
            "remote_cover_source": None,
            "remote_cover_source_label": None,
            "remote_cover_album_url": None,
            "remote_cover_width": None,
            "remote_cover_height": None,
            "year": 2026,
            "release_date": None,
            "edition": None,
            "root_provenance": {},
            "library_root_id": 9,
            "library_root_category": "library",
            "track_count_preview": 1,
            "total_duration_seconds": 122,
            "total_duration_display": "2m 02s",
            "tracks": [
                {
                    "key": "exception-album-02",
                    "track_ref": "exception-album-02",
                    "cue_segment_ref": None,
                    "source_kind": None,
                    "title": "Remain Editable",
                    "artist": "Exception Artist",
                    "album_artist": "Exception Artist",
                    "album": "Exception Album",
                    "secondary_credit": "",
                    "genre": "",
                    "year": "2026",
                    "is_problematic": True,
                    "problem_reasons": ["Incomplete track order: Disc 1 missing 1"],
                    "cover_path": "covers/exception.jpg",
                    "cover_revision": None,
                    "disc_number": 1,
                    "disc_number_raw": None,
                        "total_discs": None,
                        "disc_subtitle": None,
                        "album_type": None,
                    "track_number": 2,
                    "duration_seconds": 122,
                    "duration_display": "2m 02s",
                    "sample_rate": None,
                    "path": sibling_path,
                    "track_scrobble_count": 0,
                    "track_preference_overlay": {"rating": None, "love_tier": None},
                }
            ],
                "open_directory_ref": [f"{sibling_path}::0"],
                "artist_relationship": "owned",
                "is_split_album": False,
            "preview_only": False,
        }
    ]
    sql = str(executed[0])
    compact_sql = " ".join(sql.split())
    assert "library.exception_overrides" in sql
    assert "left join lateral" in compact_sql
    assert "coalesce(exception_override.override_payload, '{}'::jsonb)" in sql
    assert "library.exception_overrides.track_key = library.local_track_files.private_path" in compact_sql
    assert "library.exception_overrides.track_id = library.local_tracks.id" in compact_sql
    assert (
        "order by case "
        "when library.exception_overrides.track_key = library.local_track_files.private_path then 0 "
        "when library.exception_overrides.track_id = library.local_tracks.id then 1 "
        "else 2 end"
    ) in compact_sql
    assert "scan_cache,file_entry" in sql
    assert executed[1] == {"track_paths": sorted([requested_path, sibling_path])}


def test_postgres_album_payloads_by_track_paths_drops_album_when_all_tracks_are_exceptions():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    requested_path = r"D:\Synthetic Music\Exception Artist\Exception Album\01 Apply Rarity.flac"

    class FakeCursor:
        def fetchall(self):
            return [
                _exception_album_row(
                    track_id=9601,
                    track_key="exception-album-01",
                    title="Apply Rarity",
                    track_number=1,
                    duration_seconds=121,
                    private_path=requested_path,
                    exception_type="Non-album rarity",
                ),
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, _sql, _params=None):
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    assert repository.build_album_payloads_by_track_paths({requested_path}) == []


def test_rejected_album_membership_duplicate_remains_a_physical_problem():
    from music_app.services.library_browse_postgres import _physical_file_problem_reasons

    reason = "Duplicate track outside album folder"
    assert reason in list(_physical_file_problem_reasons({"local_album_membership_problem": reason}))
    # Owner (2026-11-24): a copy in a folder of copied songs shows only the duplicate type.
    assert list(_physical_file_problem_reasons({
        "local_album_membership_problem": reason, "_mixed_album_folder": True,
    })) == [reason]


@pytest.mark.parametrize("changed_field,changed_value", [
    (None, None), ("edition", "Deluxe"), ("year", 2025),
    ("album_artist", "Another Artist"), ("artist", "Another Artist"),
    ("title", "Another Song"), ("duration_seconds", 240),
])
def test_mixed_folder_copy_retains_independent_album_scoped_duplicate_problem(
    changed_field, changed_value,
):
    from music_app.services.library_browse_postgres import _problematic_track_problem_rows

    base = {"album": "Album", "album_artist": "Artist", "artist": "Artist",
            "edition": "", "year": 2024, "title": "Song One", "duration_seconds": 180,
            "library_root_id": "main", "track_number": 1, "disc_number": 1}
    complete = [{**base, "path": "Artist/Album/01.mp3"},
                {**base, "path": "Artist/Album/02.mp3", "title": "Song Two", "track_number": 2}]
    mixed = {**base, "path": "Random songs/copied-song.mp3",
             "local_album_membership_problem": "Mixed album metadata in one folder",
             "_mixed_album_folder": True}
    if changed_field:
        mixed[changed_field] = changed_value
    album = {"key": "artist::album", "album_artist": "Artist", "name": "Album",
             "year": 2024, "_file_entries": [*complete, mixed], "tracks": []}
    rows = _problematic_track_problem_rows(album)
    row = next(row for row in rows if row["path"] == mixed["path"])
    assert "Mixed album metadata in one folder" in row["reasons"]
    assert ("Duplicate track outside album folder" in row["reasons"]) is (changed_field is None)
    assert {reason["reason"] for reason in row["ignorable_reasons"]} == set(row["reasons"])


def test_current_membership_classification_clears_a_stale_persisted_problem():
    from music_app.services.library_browse_postgres import _problematic_file_entry_from_row

    row = {
        "file_private_path": "Artist/Album/song.mp3",
        "local_album_membership_problem": None,
        "file_entry": {"local_album_membership_problem": "Duplicate track outside album folder"},
    }
    assert _problematic_file_entry_from_row(row)["local_album_membership_problem"] is None
    row.pop("local_album_membership_problem")
    assert _problematic_file_entry_from_row(row)["local_album_membership_problem"] == "Duplicate track outside album folder"


def test_problematic_file_entry_preserves_disc_total_and_subtitle():
    from music_app.services.library_browse_postgres import _problematic_file_entry_from_row

    row = {
        "file_private_path": "Sherlock/Album/bonus.flac",
        "disc_number": 2,
        "file_entry": {
            "disc_number_raw": "2/2",
            "total_discs": 2,
            "disc_subtitle": "Bonus",
        },
    }

    entry = _problematic_file_entry_from_row(row)

    assert entry["disc_number"] == 2
    assert entry["disc_number_raw"] == "2/2"
    assert entry["total_discs"] == 2
    assert entry["disc_subtitle"] == "Bonus"


def test_problematic_loose_tracks_group_by_folder_and_reuse_cached_paths(monkeypatch):
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
        _problematic_album_projection_payloads,
        _problematic_album_summary_payload,
        _problematic_loose_group_key,
    )

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: None,
    )
    rows = [
        {
            "album_id": None,
            "root_id": root_id,
            "membership_group_id": f"{root_id}\x01{path.rsplit('/', 1)[0]}",
            "membership_group_folder": path.rsplit("/", 1)[0],
            "private_path": path,
            "title": title,
            "file_entry": {
                "artist": artist,
                "album": album,
                "title": title,
                "local_album_membership_problem": "Missing album",
            },
        }
        for root_id, path, artist, album, title in (
            ("main", "Main/Loose/one.flac", "First Artist", "First Album", "One"),
            ("main", "Main/Loose/two.flac", "First Artist", "First Album", "Two"),
            ("downloads", "Downloads/Loose/three.flac", "Second Artist", "", "Three"),
        )
    ]
    main_key = _problematic_loose_group_key("main\x01Main/Loose")
    downloads_key = _problematic_loose_group_key(
        "downloads\x01Downloads/Loose"
    )
    assert main_key != downloads_key
    assert "Main/Loose" not in main_key
    requested_paths = []

    def load_candidates(**options):
        paths = set(options.get("private_paths") or [])
        requested_paths.append(paths)
        group_ids = set(options.get("membership_group_ids") or [])
        return [
            row for row in rows
            if (not paths or row["private_path"] in paths)
            and (
                not group_ids
                or f"{row['root_id']}\x01{row['private_path'].rsplit('/', 1)[0]}"
                in group_ids
            )
        ]

    monkeypatch.setattr(repository._inventory_repository, "load_non_album_candidates", load_candidates)
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_membership_problem_group_headers",
        lambda **_options: [
            {
                "group_id": "main\x01Main/Loose",
                "root_id": "main",
                "folder_path": "Main/Loose",
                "album_artist": "First Artist",
                "year": None,
            },
            {
                "group_id": "downloads\x01Downloads/Loose",
                "root_id": "downloads",
                "folder_path": "Downloads/Loose",
                "album_artist": "Second Artist",
                "year": None,
            },
        ],
    )
    monkeypatch.setattr(
        repository,
        "_get_cached_utility_projection",
        lambda kind, **_options: {
            "items": [{
                "key": main_key,
                "track_paths": ["Main/Loose/one.flac"],
            }],
        } if kind == "problematic-files" else None,
    )
    empty_cursor = type("Cursor", (), {"fetchall": lambda *_args: []})()
    connection = type(
        "Connection", (), {"execute": lambda *_args, **_kwargs: empty_cursor}
    )()

    result = repository._load_problematic_file_rows(
        album_key=main_key,
        connection=connection,
    )

    assert {row["album_key"] for row in result} == {main_key}
    assert {row["file_private_path"] for row in result} == {
        "Main/Loose/one.flac",
        "Main/Loose/two.flac",
    }
    assert requested_paths == [set()]

    all_rows = repository._load_problematic_file_rows(connection=connection)
    assert {row["album_key"] for row in all_rows} == {main_key, downloads_key}
    assert {row["loose_track_folder_path"] for row in all_rows} == {
        "Main/Loose",
        "Downloads/Loose",
    }
    summaries = [
        summary
        for album in _problematic_album_projection_payloads(all_rows)
        if (summary := _problematic_album_summary_payload(album)) is not None
    ]
    assert len(summaries) == 2
    main_summary = next(item for item in summaries if item["key"] == main_key)
    assert main_summary["track_count"] == 2
    assert main_summary["loose_track_folder_path"] == "Main/Loose"
    assert main_summary["loose_track_artist"] == "First Artist"
    assert main_summary["loose_track_album"] == "First Album"


def test_problematic_loose_tracks_do_not_infer_album_track_order_gaps():
    from music_app.services import library_browse_postgres as browse

    folder_key = browse._problematic_loose_group_key("main\x01Main/Loose")
    assert browse._track_order_issues({
        "key": folder_key,
        "tracks": [
            {"path": "Main/Loose/one.flac", "track_number": 1},
            {"path": "Main/Loose/three.flac", "track_number": 3},
        ],
    }) == []


def test_problematic_loose_public_key_preserves_projected_identity_bytes():
    from music_app.services import library_browse_postgres as browse

    assert browse._problematic_loose_group_key("root\x01Artist/Album ") != (
        browse._problematic_loose_group_key("root\x01Artist/Album")
    )


class _NoLooseRulesConnection:
    """The loose loader reads its groups' exclusion rules, then the pending ones, over the connection; these
    cases have none."""

    def execute(self, sql, params=None):
        assert "library.ignored_repair" in sql, "The loose loader reads only its rules over the connection."
        return self

    def fetchall(self):
        return []

@pytest.mark.parametrize(
    ("group_id", "folder_path", "old_path", "replacement_path"),
    [
        ("root-7\x01c:", "c:", r"C:\Old.flac", r"c:\New.flac"),
        ("root-7\x01", "", "/Old.flac", "/New.flac"),
        (
            "root-7\x01//server/share",
            "//server/share",
            r"\\Server\Share\Old.flac",
            r"\\SERVER\SHARE\New.flac",
        ),
        (
            "root-7\x01c:/straße",
            "c:/straße",
            r"C:\Straße\Old.flac",
            r"c:\STRAẞE\New.flac",
        ),
        (
            "root-7\x01Music/Album ",
            "Music/Album ",
            "/Music/Album /Old.flac",
            "/Music/Album /New.flac",
        ),
    ],
    ids=(
        "drive-root",
        "posix-root",
        "unc-root",
        "windows-unicode-case",
        "posix-trailing-space",
    ),
)
def test_problematic_db_loose_identity_survives_unchanged_and_replacement_paths(
    monkeypatch,
    group_id,
    folder_path,
    old_path,
    replacement_path,
):
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture/db-loose-identity",
    })
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_membership_problem_group_headers",
        lambda **_options: [{
            "group_id": group_id,
            "root_id": "root-7",
            "folder_path": folder_path,
            "album_artist": "Artist",
            "year": None,
        }],
    )

    current_path = [old_path]

    def load_candidates(**options):
        assert options["membership_group_ids"] == [group_id]
        return [{
            "album_id": None,
            "root_id": "root-7",
            "membership_group_id": group_id,
            "membership_group_folder": folder_path,
            "private_path": current_path[0],
            "title": "Track",
            "file_entry": {
                "artist": "Artist",
                "title": "Track",
                "local_album_membership_problem": "Missing album",
            },
        }]

    monkeypatch.setattr(
        repository._inventory_repository,
        "load_non_album_candidates",
        load_candidates,
    )

    rows = repository._load_problematic_loose_file_rows(
        connection=_NoLooseRulesConnection(),
        limit=None,
    )
    album = browse._problematic_album_projection_payloads(rows)[0]
    summary = browse._problematic_album_summary_payload(album)
    public_key = browse._problematic_loose_group_key(group_id)

    assert album["key"] == public_key
    assert album["_loose_group_identity"] == group_id
    assert "_loose_group_identity" not in summary


def test_problematic_loose_page_loads_canonical_headers_before_group_rows(monkeypatch):
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture",
    })
    candidates = [
        {
            "album_id": None,
            "root_id": "main",
            "membership_group_id": f"main\x01{path.rsplit('/', 1)[0]}",
            "membership_group_folder": path.rsplit("/", 1)[0],
            "private_path": path,
            "file_entry": {
                "artist": artist,
                "local_album_membership_problem": "Missing album",
            },
        }
        for path, artist in (
            ("Loose/One/01.flac", "Artist A"),
            ("Loose/One/02.flac", "Artist A"),
            ("Loose/Two/01.flac", "Artist B"),
        )
    ]
    def load_candidates(**options):
        assert options["membership_problems_only"] is True
        assert options["membership_group_ids"] == ["main\x01Loose/One", "main\x01Loose/Two"]
        return candidates

    monkeypatch.setattr(
        repository._inventory_repository,
        "load_membership_problem_group_headers",
        lambda **_options: [
            {"group_id": "main\x01Loose/One", "root_id": "main", "folder_path": "Loose/One", "album_artist": "Artist A", "year": None},
            {"group_id": "main\x01Loose/Two", "root_id": "main", "folder_path": "Loose/Two", "album_artist": "Artist B", "year": None},
        ],
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_non_album_candidates",
        load_candidates,
    )

    rows = repository._load_problematic_loose_file_rows(
        connection=_NoLooseRulesConnection(),
        limit=2,
    )

    assert len(browse._problematic_album_projection_payloads(rows)) == 2


def test_problematic_loose_page_selects_groups_in_final_problematic_order(monkeypatch):
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture",
    })
    candidates = [
        {
            "album_id": None,
            "root_id": "main",
            "membership_group_id": f"main\x01{path.rsplit('/', 1)[0]}",
            "membership_group_folder": path.rsplit("/", 1)[0],
            "private_path": path,
            "file_entry": {
                "artist": artist,
                "local_album_membership_problem": "Missing album",
            },
        }
        for path, artist in (
            ("Loose/Zulu/01.flac", "Zulu Artist"),
            ("Loose/Alpha/01.flac", "Alpha Artist"),
        )
    ]
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_membership_problem_group_headers",
        lambda **_options: [
            {"group_id": "main\x01Loose/Zulu", "root_id": "main", "folder_path": "Loose/Zulu", "album_artist": "Zulu Artist", "year": None},
            {"group_id": "main\x01Loose/Alpha", "root_id": "main", "folder_path": "Loose/Alpha", "album_artist": "Alpha Artist", "year": None},
        ],
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_non_album_candidates",
        lambda **options: [
            candidate for candidate in candidates
            if f"main\x01{candidate['private_path'].rsplit('/', 1)[0]}"
            in options["membership_group_ids"]
        ],
    )

    rows = repository._load_problematic_loose_file_rows(
        connection=_NoLooseRulesConnection(),
        limit=1,
    )

    assert {row["loose_track_artist"] for row in rows} == {"Alpha Artist"}


def test_problematic_loose_card_names_no_placeholder_artist_or_album(monkeypatch):
    """FTC-UTIL-PROBLEMS-020: an untagged loose file's card names its folder only, never "Unknown Artist"."""
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture",
    })
    candidates = [
        {
            "album_id": None,
            "root_id": "main",
            "membership_group_id": f"mainLoose/{folder}",
            "membership_group_folder": f"Loose/{folder}",
            "private_path": f"Loose/{folder}/01.flac",
            "file_entry": {**entry, "local_album_membership_problem": "Missing album"},
        }
        for folder, entry in (
            ("Untagged", {"artist": "Unknown Artist", "album_artist": "", "album": "Unknown Album"}),
            ("Artist Only", {"artist": "Loose Artist", "album": ""}),
        )
    ]
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_membership_problem_group_headers",
        lambda **_options: [
            {"group_id": f"mainLoose/{folder}", "root_id": "main", "folder_path": f"Loose/{folder}",
             "album_artist": None, "year": None}
            for folder in ("Artist Only", "Untagged")
        ],
    )
    monkeypatch.setattr(repository._inventory_repository, "load_non_album_candidates", lambda **_options: candidates)

    rows = repository._load_problematic_loose_file_rows(connection=_NoLooseRulesConnection(), limit=None)

    assert {row["loose_track_folder_path"]: (row["loose_track_artist"], row["loose_track_album"]) for row in rows} == {
        "Loose/Untagged": (None, None),
        "Loose/Artist Only": ("Loose Artist", None),
    }


def test_problematic_loose_page_hydrates_every_row_in_selected_group(monkeypatch):
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture",
    })
    candidates = [
        {
            "album_id": None,
            "root_id": "main",
            "membership_group_id": f"main\x01{path.rsplit('/', 1)[0]}",
            "membership_group_folder": path.rsplit("/", 1)[0],
            "private_path": path,
            "file_entry": {
                "artist": artist,
                "local_album_membership_problem": "Missing album",
            },
        }
        for path, artist in (
            ("Loose/Alpha/01.flac", "Alpha Artist"),
            ("Loose/Zulu/01.flac", "Zulu Artist"),
            ("Loose/Alpha/02.flac", "Alpha Artist"),
        )
    ]
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_membership_problem_group_headers",
        lambda **_options: [
            {"group_id": "main\x01Loose/Alpha", "root_id": "main", "folder_path": "Loose/Alpha", "album_artist": "Alpha Artist", "year": None},
            {"group_id": "main\x01Loose/Zulu", "root_id": "main", "folder_path": "Loose/Zulu", "album_artist": "Zulu Artist", "year": None},
        ],
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_non_album_candidates",
        lambda **options: [
            candidate for candidate in candidates
            if f"main\x01{candidate['private_path'].rsplit('/', 1)[0]}"
            in options["membership_group_ids"]
        ],
    )

    rows = repository._load_problematic_loose_file_rows(
        connection=_NoLooseRulesConnection(),
        limit=1,
    )

    assert [row["file_private_path"] for row in rows] == [
        "Loose/Alpha/01.flac",
        "Loose/Alpha/02.flac",
    ]


def test_problematic_loose_page_uses_release_year_in_final_order(monkeypatch):
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture",
    })
    candidates = [
        {
            "album_id": None,
            "root_id": "main",
            "membership_group_id": f"main\x01{path.rsplit('/', 1)[0]}",
            "membership_group_folder": path.rsplit("/", 1)[0],
            "private_path": path,
            "file_entry": {
                "artist": "Same Artist",
                "year": year,
                "local_album_membership_problem": "Missing album",
            },
        }
        for path, year in (
            ("Loose/Later/01.flac", "2002"),
            ("Loose/Earlier/01.flac", "1998"),
        )
    ]
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_membership_problem_group_headers",
        lambda **_options: [
            {"group_id": "main\x01Loose/Later", "root_id": "main", "folder_path": "Loose/Later", "album_artist": "Same Artist", "year": "2002"},
            {"group_id": "main\x01Loose/Earlier", "root_id": "main", "folder_path": "Loose/Earlier", "album_artist": "Same Artist", "year": "1998"},
        ],
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_non_album_candidates",
        lambda **options: [
            candidate for candidate in candidates
            if f"main\x01{candidate['private_path'].rsplit('/', 1)[0]}"
            in options["membership_group_ids"]
        ],
    )

    rows = repository._load_problematic_loose_file_rows(
        connection=_NoLooseRulesConnection(),
        limit=1,
    )

    assert [row["album_release_year"] for row in rows] == ["1998"]


def test_problematic_loose_page_sorts_complete_sql_tie_set_by_public_key(monkeypatch):
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture",
    })
    headers = [
        {
            "group_id": f"main\x01Loose/{folder}",
            "root_id": "main",
            "folder_path": f"Loose/{folder}",
            "album_artist": "Same Artist",
            "year": "2000",
        }
        for folder in ("Zulu", "Alpha", "Middle")
    ]
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_membership_problem_group_headers",
        lambda **options: headers if options["limit"] == 2 else pytest.fail("wrong bound"),
    )
    selected = []
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_non_album_candidates",
        lambda **options: selected.extend(options["membership_group_ids"]) or [],
    )

    repository._load_problematic_loose_file_rows(connection=_NoLooseRulesConnection(), limit=2)

    expected = [
        header["group_id"]
        for header in sorted(
            headers,
            key=lambda header: browse._problematic_summary_sort_key({
                "name": "Loose Tracks",
                "album_artist": header["album_artist"],
                "year": header["year"],
                "key": browse._problematic_loose_group_key(header["group_id"]),
            }),
        )[:2]
    ]
    assert selected == expected


def test_postgres_library_browse_builds_problematic_files_projection_from_rows():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed: list[object] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "album_id": 101,
                    "album_key": "broken-album",
                    "album_title": "Broken Album",
                    "album_release_year": None,
                    "album_cover_path": None,
                    "album_metadata": {
                        "album_artist": "Broken Artist",
                        "artists": ["Broken Artist"],
                        "root_provenance": {"primary_category": "new_arrivals"},
                    },
                    "artist_name": "Broken Artist",
                    "track_id": 1001,
                    "track_key": "broken-album-01",
                    "track_title": "First Track",
                    "disc_number": 1,
                    "track_number": None,
                    "duration_seconds": 93,
                    "file_private_path": r"D:\Music\Broken Artist\Broken Album\01.flac",
                    "file_entry": {
                        "path": r"D:\Music\Broken Artist\Broken Album\01.flac",
                        "album": "Broken Album",
                        "album_artist": "Broken Artist",
                        "artist": "Broken Artist",
                        "title": "First Track",
                        "track_number": None,
                        "disc_number": 1,
                        "year": None,
                    },
                    "ignored_repair_keys": [],
                    "separate_release_keys": [],
                    "duplicate_file_count": 1,
                },
            ]

    class FakeConnection:
        info = type("Info", (), {"server_version": 180000})()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            if _is_missing_album_query(sql):
                return _InventoryCursor()
            if "to_regprocedure" in str(sql):
                return _InventoryCursor(row={"available": True})
            executed.append(sql)
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    repository._load_problematic_loose_file_rows = lambda **_options: []
    payload = repository.build_problematic_files_payload()
    detail_payload = repository.build_problematic_file_detail_payload("broken-album")

    assert payload["count"] == 1
    assert payload["persistence_backend"] == "postgres"
    assert payload["persistence_seam"] == "library_browse"
    assert payload["view_data_source"] == "postgres_library_browse"
    item = payload["items"][0]
    assert item["key"] == "broken-album"
    assert item["name"] == "Broken Album"
    assert item["album_artist"] == "Broken Artist"
    assert "Missing year" in item["problem_reasons"]
    assert "Missing cover art" in item["problem_reasons"]
    assert "Missing track number" in item["problem_reasons"]
    assert len(item["problem_reasons"]) == len(set(item["problem_reasons"]))
    assert item["issue_count"] == len(item["problem_reasons"])
    assert item["track_count"] == 1
    assert item["track_paths"] == [r"D:\Music\Broken Artist\Broken Album\01.flac"]
    assert item["detail_loaded"] is False
    assert item["search_text"] == "First Track"
    assert "root_provenance" not in item
    assert "track_problem_rows" not in item
    assert "remote_cover_url" not in item
    assert "remote_cover_thumbnail_url" not in item

    initial_detail = payload["initial_detail"]
    assert initial_detail["key"] == item["key"]
    assert initial_detail["detail_loaded"] is True
    assert initial_detail["root_provenance"] == {"primary_category": "new_arrivals"}
    assert initial_detail["track_problem_rows"][0]["filename"] == "01.flac"
    assert initial_detail["problem_reasons"] == item["problem_reasons"]
    assert initial_detail["issue_count"] == len(initial_detail["problem_reasons"])

    album_problem_rows = initial_detail["album_problem_rows"]
    assert [row["reason"] for row in album_problem_rows] == [
        "Missing year",
        "Missing cover art",
    ]
    assert all(row["album_key"] == "broken-album" for row in album_problem_rows)
    assert len({row["row_key"] for row in album_problem_rows}) == len(album_problem_rows)
    assert all(row["row_key"] not in {row["reason"], "Broken Album"} for row in album_problem_rows)
    assert {row["row_key"] for row in album_problem_rows} == {
        "broken-album::problem-album::missing-year",
        "broken-album::problem-album::missing-cover-art",
    }
    assert all(r"D:\Music" not in row["row_key"] for row in album_problem_rows)

    track_problem_row = initial_detail["track_problem_rows"][0]
    assert [row["reason"] for row in track_problem_row["ignorable_reasons"]] == track_problem_row["reasons"]
    assert all(row["path"] == track_problem_row["path"] for row in track_problem_row["ignorable_reasons"])
    assert len({row["row_key"] for row in track_problem_row["ignorable_reasons"]}) == len(
        track_problem_row["ignorable_reasons"]
    )
    assert all(
        row["row_key"] not in {row["reason"], track_problem_row["filename"]}
        for row in track_problem_row["ignorable_reasons"]
    )
    missing_track_number_row = next(
        row
        for row in track_problem_row["ignorable_reasons"]
        if row["reason"] == "Missing track number"
    )
    assert missing_track_number_row == {
        "row_key": (
            r"D:\Music\Broken Artist\Broken Album\01.flac"
            "::problem-file::missing-track-number"
        ),
        "path": r"D:\Music\Broken Artist\Broken Album\01.flac",
        "reason": "Missing track number",
        "field": "track_number",
    }

    assert detail_payload is not None
    assert detail_payload["key"] == "broken-album"
    assert detail_payload["detail_loaded"] is True
    assert detail_payload["root_provenance"] == {"primary_category": "new_arrivals"}
    assert detail_payload["problem_reasons"] == item["problem_reasons"]
    assert detail_payload["issue_count"] == len(detail_payload["problem_reasons"])
    assert detail_payload["tracks"][0]["title"] == "First Track"
    assert detail_payload["track_problem_rows"][0]["filename"] == "01.flac"
    assert "Missing track number" in detail_payload["track_problem_rows"][0]["reasons"]
    assert detail_payload["persistence_backend"] == "postgres"
    assert detail_payload["view_data_source"] == "postgres_library_browse"

    assert str(executed[0]) == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    assert str(executed[2]) == "SET LOCAL work_mem = '16MB'"
    assert str(executed[4]) == "SET LOCAL jit = off"
    candidate_sql = str(executed[6])
    assert "library.local_albums" in candidate_sql
    assert "library.local_tracks" in candidate_sql
    assert "library.local_track_files" in candidate_sql
    assert "library.ignored_repairs" in candidate_sql
    assert "library.separate_releases" in candidate_sql
    assert "scan_file_entry_is_object" in candidate_sql
    sql_commands = [str(value) for value in executed if isinstance(value, str)]
    parameter_payloads = [value for value in executed if isinstance(value, dict)]
    assert "SET LOCAL enable_seqscan = off" in sql_commands
    assert any(
        "requested_albums as materialized" in sql
        and "candidate_album_ids" in sql
        for sql in sql_commands
    )
    assert any(
        "albums.id = any(%(album_ids)s::bigint[])" in sql
        and "library.ignored_repairs" in sql
        and "library.separate_releases" in sql
        for sql in sql_commands
    )
    from music_app.services.utils import (
        MOJIBAKE_CANDIDATE_PATTERN,
        MOJIBAKE_ENCODING_CANDIDATE_CHARS,
    )

    assert {
        "mojibake_candidate_pattern": MOJIBAKE_CANDIDATE_PATTERN,
        "encoding_candidate_chars": MOJIBAKE_ENCODING_CANDIDATE_CHARS,
    } in parameter_payloads
    assert {"album_keys": ["broken-album"]} in parameter_payloads
    assert {"album_ids": [101]} in parameter_payloads


def test_problematic_album_detail_explains_album_tag_problem_with_value_and_field():
    from music_app.services.library_browse_postgres import (
        _problematic_album_detail_payload,
    )

    detail = _problematic_album_detail_payload(
        {
            "key": "neal-morse-questions",
            "album_ref": "neal morse::?",
            "name": "?",
            "album_artist": "Neal Morse",
            "year": 2005,
            "cover_path": "covers/neal-morse-questions.jpg",
            "local_cover_width": 1000,
            "local_cover_height": 1000,
            "tracks": [],
            "_file_entries": [],
            "_ignored_repair_keys": set(),
            "_duplicate_file_counts": {},
        }
    )

    assert detail is not None
    assert detail["album_problem_rows"] == [
        {
            "row_key": "neal morse::?::problem-album::undecoded-characters",
            "album_key": "neal-morse-questions",
            "reason": "Undecoded characters",
            "display_reason": 'Undecoded characters ("?" in Album)',
        }
    ]


@pytest.mark.parametrize("kind", ["ordinary", "incomplete", "missing"])
@pytest.mark.parametrize("excluded", [False, True])
def test_problematic_summary_matches_detail_reason_order_and_exclusions(kind, excluded):
    from copy import deepcopy
    from music_app.services.library_browse_postgres import (
        _problematic_album_detail_payload,
        _problematic_album_summary_payload,
    )

    paths = ["library/a/z.flac", "library/b/same.flac", "library/c/SAME.flac", "library/d/same.flac"]
    entries = [
        {"path": path, "album": "Album", "album_artist": "Artist", "artist": "Artist",
         "title": "Track", "year": 2001, "track_number": index + 1, "disc_number": 1}
        for index, path in enumerate(paths)
    ]
    entries[0]["title"] = ""
    entries[1]["artist"] = ""
    entries[2]["year"] = None
    entries[3]["album_artist"] = ""
    if kind == "incomplete":
        entries[-1]["track_number"] = 5
    album = {
        "key": "reason-order", "album_ref": "artist::album", "name": "Album",
        "album_artist": "Artist", "year": 2001, "cover_path": "covers/album.jpg",
        "local_cover_width": 1000, "local_cover_height": 1000,
        "tracks": [{"path": entry["path"], "title": entry["title"],
                    "track_number": entry["track_number"], "disc_number": 1} for entry in entries],
        "_file_entries": entries,
        "_ignored_repair_keys": {
            "artist::album::problem-album::missing-track-artist", f"{paths[2]}::year",
        } if excluded else set(),
    }
    if kind == "missing":
        album.update(inventory_status="missing", tracks=[], _file_entries=[])

    # Independent inputs avoid allowing detail construction to prime summary caches.
    summary = _problematic_album_summary_payload(deepcopy(album))
    detail = _problematic_album_detail_payload(deepcopy(album))
    assert summary is not None and detail is not None
    reasons = list(dict.fromkeys(
        [row["reason"] for row in detail["album_problem_rows"]]
        + [reason for row in detail["track_problem_rows"] for reason in row["reasons"]]
    ))
    assert summary["problem_reasons"] == detail["problem_reasons"] == reasons
    assert summary["issue_count"] == len(reasons)
    if kind == "missing":
        assert reasons == ["Album not found"]
        assert summary["track_paths"] == []
    else:
        expected_paths = paths if kind == "incomplete" else [paths[1], paths[2], paths[3], paths[0]]
        if excluded and kind == "ordinary":
            expected_paths = [paths[3], paths[0]]
        assert [row["path"] for row in detail["track_problem_rows"]] == expected_paths
        if excluded:
            assert "Missing track artist" not in reasons
            assert "Missing year" not in reasons
        else:
            # Its four tracks sit in four unrelated folders: one album in multiple folders.
            expected = ["Album in multiple folders", "Missing track artist", "Missing year", "Missing album artist",
                        "Missing track title"]
            if kind == "ordinary":
                assert reasons == expected
            else:
                assert reasons[:2] == ["Album in multiple folders", "Missing track title"]
                assert any(reason.startswith("Incomplete track order") for reason in reasons)


def test_album_exclusion_suppresses_matching_track_reason_and_removes_summary():
    from music_app.services.library_browse_postgres import (
        _problematic_album_summary_payload,
        _problematic_track_problem_rows,
    )

    path = r"D:\Music\Neal Morse\Questions\01 The Temple.mp3"
    album = {
        "key": "neal-morse-questions",
        "album_ref": "neal morse::?",
        "name": "?",
        "album_artist": "Neal Morse",
        "year": 2005,
        "cover_path": "covers/neal-morse-questions.jpg",
        "local_cover_width": 1000,
        "local_cover_height": 1000,
        "tracks": [{"path": path, "title": "The Temple"}],
        "_file_entries": [{
            "path": path,
            "album": "?",
            "album_artist": "Neal Morse",
            "artist": "Neal Morse",
            "title": "The Temple",
            "year": 2005,
            "track_number": 1,
            "disc_number": 1,
            "_text_mojibake_candidate": False,
        }],
        "_ignored_repair_keys": {
            "neal morse::?::problem-album::undecoded-characters",
        },
        "_duplicate_file_counts": {},
    }

    track_rows = _problematic_track_problem_rows(album)

    assert track_rows == []
    assert _problematic_album_summary_payload(
        album,
        album_scope_reasons=[],
        track_problem_rows=track_rows,
    ) is None


def test_album_exclusion_suppresses_matching_track_reason_but_preserves_other_reason():
    from music_app.services.library_browse_postgres import (
        _problematic_track_problem_rows,
    )

    path = r"D:\Music\Neal Morse\Questions\01 The Temple.mp3"
    album = {
        "key": "neal-morse-questions",
        "album_ref": "neal morse::?",
        "name": "?",
        "album_artist": "Neal Morse",
        "year": 2005,
        "tracks": [{"path": path, "title": "The Temple"}],
        "_file_entries": [{
            "path": path,
            "album": "?",
            "album_artist": "Neal Morse",
            "artist": "Neal Morse",
            "title": "The Temple",
            "year": 2005,
            "track_number": None,
            "disc_number": 1,
            "_text_mojibake_candidate": False,
        }],
        "_ignored_repair_keys": {
            "neal morse::?::problem-album::undecoded-characters",
        },
    }

    track_rows = _problematic_track_problem_rows(album)

    assert len(track_rows) == 1
    assert track_rows[0]["reasons"] == ["Missing track number"]


def test_problematic_files_summary_sql_prefilters_a_safe_superset_without_changing_detail_sql():
    from music_app.services.library_browse_postgres import _problematic_files_sql

    summary_sql = " ".join(_problematic_files_sql(candidate_summary=True).split()).lower()
    detail_sql = " ".join(_problematic_files_sql().split()).lower()

    assert "album_candidate_ids as" not in summary_sql
    assert "active_candidate_source_rows as materialized" not in summary_sql
    assert "relational_file_candidate_ids as" not in summary_sql
    assert "active_candidate_rows as" not in summary_sql
    assert "active_problem_rows as materialized" in summary_sql
    assert "duplicate_album_ids as" in summary_sql
    assert "active_album_rollup as" in summary_sql
    assert "active_candidate_ids as" in summary_sql
    assert "duplicate_track_ids as" not in summary_sql
    assert "duplicate_candidate_ids as" not in summary_sql
    assert "select distinct file_year, file_album_identity, source_directory" in summary_sql
    assert "having count(*) > 1" in summary_sql
    assert "identity_candidates.file_year = candidate.file_year" in summary_sql
    assert "select album_id from duplicate_album_ids" in summary_sql
    assert "candidate_album_ids as" in summary_sql
    assert "active_file_refs as" not in summary_sql
    assert "active_file_entry_scalars as" not in summary_sql
    assert "library.local_albums.id = any(array(select album_id from candidate_album_ids))" in summary_sql
    assert "octet_length(file_album) <> length(file_album)" in summary_sql
    assert summary_sql.count("translate(") >= 4
    assert summary_sql.count("~ %(mojibake_candidate_pattern)s::text") >= 2
    assert summary_sql.count("mod(ascii(candidate_character.value), 256) = 0") >= 2
    assert "position(chr(65533)" in summary_sql
    assert "position('пїѕ'" in summary_sql
    assert "nullif(btrim(coalesce(library.local_albums.cover_path" in summary_sql
    assert "library.local_albums.metadata ->> 'local_cover_width'" in summary_sql
    assert "library.local_albums.metadata ->> 'local_cover_height'" in summary_sql
    assert "library.local_tracks.scan_title_problem_candidate is true" in summary_sql
    assert "library.local_artists.scan_name_problem_candidate is true" in summary_sql
    assert "library.local_tracks.track_number is null" in summary_sql
    assert "library.local_tracks.track_number <= 0" in summary_sql
    assert "library.local_track_files.scan_file_entry_is_object is true" in summary_sql
    assert "library.local_track_files.scan_file_text_mojibake_candidate is true" in summary_sql
    assert "library.local_track_files.scan_file_metadata_problem_candidate is true" in summary_sql
    assert "scan_file_required_text_missing_candidate" not in summary_sql
    assert "required_text_missing_album_ids as" in summary_sql
    for generated_field_name in (
        "scan_file_album",
        "scan_file_album_artist",
        "scan_file_artist",
        "scan_file_title",
    ):
        assert (
            f"coalesce(library.local_track_files.{generated_field_name}, '') "
            "!~ '[^[:space:]]'"
        ) in summary_sql
    assert "select album_id from required_text_missing_album_ids" in summary_sql
    assert "min(active_problem_rows.file_album) as min_file_album" in summary_sql
    assert "max(active_problem_rows.file_album) as max_file_album" in summary_sql
    assert "least( active_album_rollup.min_file_album" in summary_sql
    assert "greatest( active_album_rollup.max_file_album" in summary_sql
    assert "count(distinct lower(btrim(coalesce(" not in summary_sql
    assert "not coalesce((library.local_albums.metadata ->> 'is_compilation')::boolean, false)" in summary_sql
    assert "library.local_track_files.scan_file_year as file_year" in summary_sql
    assert "library.local_track_files.scan_cache_stale is false" in summary_sql
    # The shared physical-file context always enforces bootstrap/root ownership;
    # only the independent required-text candidate scan retains its fast path.
    assert "join bootstrap_context on bootstrap_context.library_id = library.local_tracks.library_id" in summary_sql
    assert "roots.library_id = library.local_tracks.library_id" in summary_sql
    assert "roots.is_active is true" in summary_sql
    assert summary_sql.count("(select count(*) = 1 from library.libraries)") == 1
    assert summary_sql.count(
        "or library.local_tracks.library_id = ("
        " select library_id from bootstrap_context )"
    ) == 1
    assert "library.ignored_repairs" in summary_sql
    summary_result_sql = summary_sql.rsplit(
        "select selected_albums.id as album_id",
        1,
    )[1]
    assert "as album_metadata" not in summary_result_sql
    assert "as file_entry" not in summary_result_sql
    assert "library.local_track_files.scan_file_album as file_album" in summary_sql
    assert "library.local_track_files.scan_file_track_number as file_track_number" in summary_sql
    assert "library.local_track_files.metadata" not in summary_sql
    assert "selected_active_track_file_rows as materialized" in summary_sql
    assert "from selected_tracks cross join lateral (" in summary_sql
    assert "library.local_track_files.track_id = selected_tracks.id" in summary_sql
    assert "offset 0 ) selected_track_file" in summary_sql
    assert "from selected_active_track_file_rows" in summary_sql
    assert "count(*) over ( partition by selected_active_track_file_rows.track_id )" in summary_sql

    assert "candidate_source_rows" not in detail_sql
    assert "candidate_album_ids" not in detail_sql
    assert (
        "where (%(album_key)s::text is null "
        "or library.local_albums.album_key = %(album_key)s::text)"
    ) in detail_sql
    assert "library.ignored_repairs" in detail_sql
    assert "library.separate_releases" in detail_sql
    assert "cross join lateral" not in detail_sql


def test_problematic_detail_membership_read_is_bounded_to_selected_physical_files():
    from music_app.services.library_browse_postgres import _problematic_files_sql

    for options in ({}, {"duplicate_candidates": True}, {"candidate_summary": True, "selected_album_ids": True}):
        sql = " ".join(_problematic_files_sql(**options).split())
        membership = sql.split("local_album_membership as materialized (", 1)[1].split("active_problem_rows as materialized", 1)[0]
        assert "join physical_scope_file_ids on physical_scope_file_ids.id = files.id" in membership
        assert sql.index("physical_scope_file_ids as materialized") < sql.index("local_album_membership as materialized")


def test_problematic_candidate_sql_groups_canonical_track_order_and_overincludes_missing_numbers():
    from music_app.services.library_browse_postgres import _problematic_files_sql

    candidate_sql = " ".join(
        _problematic_files_sql(
            candidate_summary=True,
            candidate_ids_only=True,
        ).split()
    ).lower()

    assert "active_problem_rows as materialized (" in candidate_sql
    assert "active_track_order_rollup as (" in candidate_sql
    assert "required_text_missing_album_ids as (" in candidate_sql
    assert "active_candidate_source_rows as materialized" not in candidate_sql
    # Browse consumes persisted membership instead of reclassifying the library. The fourth read is the keyed
    # identity probe for "Same file found under another path" (design 2026-12-08), one index lookup per file.
    assert candidate_sql.count("from library.local_track_files") == 4
    assert "local_album_membership as materialized" in candidate_sql
    assert "local_membership_sources as materialized" not in candidate_sql
    assert "{scan_cache,file_entry,local_album_membership_problem}" in candidate_sql
    assert "join local_album_membership membership on membership.file_id = problem.file_id" in candidate_sql
    order_rows_sql = candidate_sql.split(
        "active_problem_rows as materialized (",
        1,
    )[1].split("active_album_rollup as (", 1)[0]
    assert "library.local_tracks.track_number > 0" in order_rows_sql
    assert "as effective_track_number" in order_rows_sql
    assert "from library.local_track_files" in order_rows_sql
    assert "library.local_track_files.metadata" not in order_rows_sql
    # Physical-container identity needs the directory, not path-derived track numbers.
    assert "as source_directory" in order_rows_sql
    assert "library.local_track_files.scan_file_track_number" not in order_rows_sql
    assert "regexp_match(" not in order_rows_sql
    assert "library.local_tracks.track_number is null" in order_rows_sql
    assert "library.local_tracks.track_number <= 0" in order_rows_sql

    order_rollup_sql = candidate_sql.split(
        "active_track_order_rollup as (",
        1,
    )[1].split("candidate_album_ids as (", 1)[0]
    assert "select distinct album_id, disc_number, effective_track_number" in order_rollup_sql
    assert "group by track_numbers.album_id, track_numbers.disc_number" in order_rollup_sql
    assert "min(track_numbers.effective_track_number) <> 1" in order_rollup_sql
    assert "count(*) <> max(track_numbers.effective_track_number)" in order_rollup_sql
    assert "incomplete_track_order" in order_rollup_sql
    assert "select album_id from active_track_order_rollup where incomplete_track_order is true" in candidate_sql


def test_duplicate_candidates_select_exact_ids_before_loading_complete_containers():
    from music_app.services.library_browse_postgres import _problematic_files_sql

    sql = " ".join(_problematic_files_sql(duplicate_candidates=True).split()).lower()

    assert "where library.local_albums.id = any(%(album_ids)s::bigint[])" in sql
    assert "candidate_tracks" not in sql
    assert "candidate_files" not in sql
    assert "candidate_containers as materialized" in sql
    assert "join lateral ( select private_path, track_id" in sql


def test_duplicate_sources_only_projection_preserves_candidates_without_problem_diagnostics():
    from music_app.services.library_browse_postgres import _problematic_files_sql

    full = " ".join(_problematic_files_sql(duplicate_candidates=True).split()).lower()
    slim = " ".join(_problematic_files_sql(
        duplicate_candidates=True, duplicate_sources_only=True,
    ).split()).lower()
    for fragment in (
        "where library.local_albums.id = any(%(album_ids)s::bigint[])",
        "candidate_containers as materialized", "join lateral ( select private_path, track_id",
        "scan_cache_stale is false", "is_active is true", "bootstrap_context",
    ):
        assert fragment in full
        assert fragment in slim
    for column in (
        "album_key", "release_year", "cover_path", "artist_name", "track_key",
        "disc_number", "track_number", "duration_seconds", "file_private_path",
        "file_library_root_id", "file_library_root_category", "file_entry",
    ):
        assert column in slim
    for diagnostic in (
        "physical_file_context", "exception_overrides", "exception_source_tracks", "ignored_repairs",
        "separate_release_keys", "album_metadata",
    ):
        assert diagnostic in full
        assert diagnostic not in slim
    assert "row_number()" not in slim
    assert "ignored_versions" not in slim


def test_requested_duplicate_source_rows_use_dedicated_container_projection():
    from music_app.services.library_browse_postgres import (
        _duplicate_source_rows_for_album_ids_sql,
    )

    sql = " ".join(_duplicate_source_rows_for_album_ids_sql().split()).lower()

    assert "candidate_containers as materialized" in sql
    # Keyed from the candidate ids: each album, track and file is a per-candidate lookup.
    assert "from unnest(%(album_ids)s::bigint[]) as wanted(album_id)" in sql
    assert "where albums.id = wanted.album_id offset 0" in sql
    assert "albums.id as candidate_album_id" in sql
    assert "albums.id = tracks.album_id" in sql
    assert "tracks.album_id = files.candidate_album_id" not in sql
    assert "files.library_root_id = candidate_prefixes.library_root_id" not in sql
    assert "files.private_path >= candidate_prefixes.prefix" in sql
    assert "files.private_path < candidate_prefixes.upper_bound" in sql
    for column in (
        "album_key",
        "album_release_year",
        "album_cover_path",
        "artist_name",
        "track_key",
        "disc_number",
        "track_number",
        "duration_seconds",
        "file_private_path",
        "file_library_root_id",
        "file_library_root_category",
        "file_entry",
    ):
        assert column in sql
    for diagnostic in (
        "active_problem_rows",
        "physical_file_context",
        "exception_overrides",
        "ignored_repairs",
        "separate_releases",
        "spotify_quota_albums",
    ):
        assert diagnostic not in sql


def test_problematic_duplicate_marker_only_references_summary_candidate_cte():
    from music_app.services.library_browse_postgres import _problematic_files_sql

    summary_sql = " ".join(
        _problematic_files_sql(candidate_summary=True).casefold().split()
    )
    detail_sql = " ".join(_problematic_files_sql().casefold().split())
    duplicate_sql = " ".join(
        _problematic_files_sql(duplicate_candidates=True).casefold().split()
    )

    marker = "selected_albums.id in (select album_id from duplicate_album_ids)"
    assert f"{marker} as duplicate_candidate" in summary_sql
    assert marker not in detail_sql
    assert marker not in duplicate_sql
    assert "false as duplicate_candidate" in detail_sql
    assert "false as duplicate_candidate" in duplicate_sql


def test_exact_duplicate_candidate_lookup_keeps_requested_album_for_year_provenance():
    from music_app.services.library_browse_postgres import (
        _duplicate_candidate_album_ids_for_keys_sql,
    )

    sql = " ".join(_duplicate_candidate_album_ids_for_keys_sql().split()).lower()

    candidate_ids = sql.split("candidate_album_ids as (", 1)[1].split(") select", 1)[0]
    assert "select requested_albums.album_id" in candidate_ids
    assert "union" in candidate_ids


def test_duplicate_sources_only_projection_drives_active_file_lookup_from_selected_tracks():
    from music_app.services.library_browse_postgres import _problematic_files_sql

    sql = " ".join(
        _problematic_files_sql(
            duplicate_candidates=True,
            duplicate_sources_only=True,
        ).split()
    ).lower()

    assert "selected_active_track_file_rows as materialized (" in sql
    active_file_lookup = sql.split(
        "selected_active_track_file_rows as materialized (",
        1,
    )[1].split("), active_track_files as", 1)[0]
    assert "from selected_tracks cross join lateral (" in active_file_lookup
    assert "where files.track_id = selected_tracks.id" in active_file_lookup
    assert "offset 0 ) as selected_track_file" in active_file_lookup
    assert "from library.local_track_files files join selected_tracks" not in active_file_lookup


def test_duplicate_identity_values_match_postgres_slash_year_normalization():
    from music_app.services.library import _duplicate_album_identity_values

    assert _duplicate_album_identity_values("Straße", "Café", "2001/2002") == (
        "strasse",
        "cafe",
        2001,
    )


def test_duplicate_identity_ignores_case_and_latin_accents_but_not_cyrillic_letters():
    from music_app.services.library import _duplicate_album_identity_values

    assert _duplicate_album_identity_values(
        "Fabrizio De André", "Non Al Denaro Non all'amore Nè Al Cielo", 1971,
    ) == _duplicate_album_identity_values(
        "Fabrizio De André", "Non al denaro non all'amore né al cielo", "1971",
    )
    # Cyrillic letters are not accent variants: Ё and Е stay distinct.
    assert _duplicate_album_identity_values("Ария", "Ёлка", 1987) != _duplicate_album_identity_values(
        "Ария", "Елка", 1987,
    )


def test_requested_duplicate_identity_sql_uses_exact_indexed_domain_identity():
    from music_app.services.library_browse_postgres import (
        _duplicate_candidate_album_ids_for_keys_sql,
    )

    sql = " ".join(_duplicate_candidate_album_ids_for_keys_sql().split()).lower()

    assert "requested_albums as materialized" in sql
    assert "requested_identities as materialized" in sql
    assert "library.duplicate_identity_text(files.scan_file_album_artist)" in sql
    assert "library.duplicate_identity_text(files.scan_file_album)" in sql
    assert "from requested_identities" in sql
    assert (
        "library.duplicate_identity_year(files.scan_file_year) "
        "= requested_identities.album_year"
    ) in sql
    assert "files.scan_cache_stale is false" in sql
    assert "files.scan_file_entry_is_object is true" in sql


def test_stray_duplicate_ownership_reaches_duplicate_and_visibility_queries():
    from music_app.services.library_browse_postgres import (
        _duplicate_candidate_album_ids_for_keys_sql,
        _duplicate_source_rows_for_album_ids_sql,
        _visible_album_clause,
    )

    candidates = " ".join(
        _duplicate_candidate_album_ids_for_keys_sql().split()
    ).lower()
    sources = " ".join(_duplicate_source_rows_for_album_ids_sql().split()).lower()
    visibility = " ".join(_visible_album_clause("album").split()).lower()

    assert "stray_duplicate_of" in candidates
    assert "stray_duplicate_of" in sources
    assert "stray_duplicate_of" in visibility


def test_requested_duplicate_identity_sql_returns_only_cross_container_identities():
    from music_app.services.library_browse_postgres import (
        _duplicate_candidate_album_ids_for_keys_sql,
    )

    sql = " ".join(_duplicate_candidate_album_ids_for_keys_sql().split()).lower()

    assert "candidate_containers as materialized" in sql
    assert "join library.library_roots" in sql
    assert "roots.is_active is true" in sql
    assert "group by album_artist_identity, album_identity, album_year" in sql
    assert "having count(distinct (library_root_id, folder)) > 1" in sql


class _TagSaveRetentionConnection:
    """Answers the scoped identity-index reload of a tag save and records each read."""

    def __init__(self, rows=()):
        self.rows, self.reads = list(rows), []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params):
        self.reads.append(params)
        return self

    def fetchall(self):
        return self.rows


def _retain_after_tag_save(monkeypatch, *, revision, scope, previous_entries, rows=()):
    import music_app.services.library_browse_postgres as browse

    connection = _TagSaveRetentionConnection(rows)
    monkeypatch.setattr(browse, "_duplicate_inventory_fingerprint",
                        lambda _connection: {"fingerprint": revision, "observed_at": 2})
    monkeypatch.setattr(browse, "_edited_duplicate_scope", lambda _connection, paths: scope)
    monkeypatch.setattr(browse.PostgresLibraryBrowseRepository, "_connect_to_database", lambda self: connection)
    browse.retain_duplicate_projections_after_tag_save(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "tag-save-retention-test"},
        track_paths=["/music/edited.flac"], previous_entries=previous_entries,
    )
    return connection


@pytest.mark.parametrize("cached_revision, revision, at_most_one_behind", [
    (None, "1", True),
    (None, None, True),
    (None, "2", False),
    ("7", "8", True),
    ("8", "7", False),
])
def test_a_library_without_an_inventory_revision_counts_as_revision_zero(cached_revision, revision, at_most_one_behind):
    """FTC-TAGS-015: the first save of a library that never recorded a revision keeps its cache."""
    import music_app.services.library_browse_postgres as browse

    assert browse._fingerprint_at_most_one_save_behind(
        {"fingerprint": (1, cached_revision, "roots", 1, None, 0)},
        {"fingerprint": (1, revision, "roots", 1, None, 0)},
    ) is at_most_one_behind


@pytest.mark.parametrize("revision, kept", [
    ((1, "8", "roots", 1, None, 0), True),
    ((1, "7", "roots", 1, None, 0), True),
    ((1, "9", "roots", 1, None, 0), False),
    ((1, "8", "moved roots", 1, None, 0), False),
])
def test_tag_save_keeps_duplicate_absence_except_albums_the_edit_can_change(monkeypatch, revision, kept):
    """FTC-TAGS-015: a save keeps every cached duplicate absence the edit cannot change. It
    drops the edited album and every album holding the edited files' old or new identity, and
    drops the whole projection when anything besides this one save changed the inventory. An
    unchanged revision is the save's finalize refreshing again after its persistence step."""
    import music_app.services.library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "tag-save-retention-test"})
    browse.invalidate_postgres_utility_projection_cache()
    old, new, other = ["twin", "old release", 2001], ["twin", "new release", 2001], ["other", "kept", 2001]
    repository._set_cached_utility_projection("duplicate-absence", {
        "fingerprint": (1, "7", "roots", 1, None, 0), "observed_at": 1, "albums": {
            "edited": {"duplicate_sources": [], "_identities": [old]},
            "old-twin": {"duplicate_sources": [], "_identities": [old]},
            "new-twin": {"duplicate_sources": [], "_identities": [new]},
            "untouched": {"duplicate_sources": [], "_identities": [other]},
            "untagged": {"duplicate_sources": [], "_identities": []},
            "unknown-identity": {"duplicate_sources": []},
        },
    })
    _retain_after_tag_save(
        monkeypatch, revision=revision, scope=({11}, {"edited"}, {tuple(new)}),
        previous_entries=[{"album_artist": "Twin", "album": "Old Release", "year": 2001}],
    )
    cached = repository._get_cached_utility_projection("duplicate-absence")
    if kept:
        assert cached["fingerprint"] == revision
        assert sorted(cached["albums"]) == ["untagged", "untouched"]
    else:
        assert cached is None
    browse.invalidate_postgres_utility_projection_cache()


def test_tag_save_retention_drops_a_duplicate_projection_replaced_meanwhile(monkeypatch):
    """Review L1: a projection replaced while this save read its scope (an interleaved save's retention, say)
    was derived without this save's edits, so it may still hold the edited albums: it is dropped, not kept."""
    import music_app.services.library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "tag-save-retention-test"})
    browse.invalidate_postgres_utility_projection_cache()
    repository._set_cached_utility_projection("duplicate-absence", {
        "fingerprint": (1, "7", "roots", 1, None, 0), "observed_at": 1,
        "albums": {"untouched": {"duplicate_sources": [], "_identities": []}},
    })
    # Another save's retention, from the same cached projection: it still lists this save's edited album.
    interleaved = {"fingerprint": (1, "8", "roots", 1, None, 0), "observed_at": 3,
                   "albums": {"edited": {"duplicate_sources": [], "_identities": []}}}

    def scope_while_another_save_retains(_connection, paths):
        repository._set_cached_utility_projection("duplicate-absence", interleaved)
        return {11}, {"edited"}, set()

    monkeypatch.setattr(browse, "_edited_duplicate_scope", scope_while_another_save_retains)
    monkeypatch.setattr(browse, "_duplicate_inventory_fingerprint",
                        lambda _connection: {"fingerprint": (1, "8", "roots", 1, None, 0), "observed_at": 2})
    monkeypatch.setattr(browse.PostgresLibraryBrowseRepository, "_connect_to_database",
                        lambda self: _TagSaveRetentionConnection())
    browse.retain_duplicate_projections_after_tag_save(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "tag-save-retention-test"}, track_paths=["/x.flac"], previous_entries=[],
    )
    assert repository._get_cached_utility_projection("duplicate-absence") is None
    browse.invalidate_postgres_utility_projection_cache()


def test_watcher_edit_still_invalidates_the_duplicate_projections_whole(monkeypatch):
    import music_app.services.library_browse_postgres as browse

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "tag-save-retention-test"}
    repository = browse.PostgresLibraryBrowseRepository(config)
    monkeypatch.setattr(browse.problematic_index, "queue_maintenance", lambda repository: None)
    retained = []
    monkeypatch.setattr(browse, "retain_duplicate_projections_after_tag_save", lambda *a, **k: retained.append(k))

    def cache_both():
        for kind in browse._DUPLICATE_PROJECTION_KINDS:
            repository._set_cached_utility_projection(kind, {"fingerprint": (1,), "observed_at": 1})

    cache_both()
    browse.refresh_postgres_utility_projections_after_edit(config, track_paths=["/x.flac"])
    assert retained == []
    assert all(repository._get_cached_utility_projection(kind) is None for kind in browse._DUPLICATE_PROJECTION_KINDS)
    cache_both()
    browse.refresh_postgres_utility_projections_after_edit(config, track_paths=["/x.flac"], previous_entries=[])
    assert len(retained) == 1
    assert all(repository._get_cached_utility_projection(kind) for kind in browse._DUPLICATE_PROJECTION_KINDS)
    browse.invalidate_postgres_utility_projection_cache()


def test_inventory_fingerprint_reads_ordered_mvcc_versions_not_only_max_timestamps(
    monkeypatch, default_empty_inventory_fingerprint,
):
    import music_app.services.library_browse_postgres as browse

    monkeypatch.setattr(browse, "_duplicate_inventory_fingerprint", default_empty_inventory_fingerprint)

    class Connection:
        sql = ""

        def execute(self, sql, params):
            self.sql = " ".join(sql.split())
            return self

        def fetchone(self):
            return None

    connection = Connection()
    assert browse._duplicate_inventory_fingerprint(connection) == {}
    assert "roots.xmin::text" in connection.sql
    assert "overrides.xmin::text" in connection.sql
    assert "order by roots.id" in connection.sql
    assert "order by overrides.id" in connection.sql


def test_duplicate_inventory_fingerprint_ignores_cover_only_library_timestamp_changes(
    monkeypatch, default_empty_inventory_fingerprint,
):
    import music_app.services.library_browse_postgres as browse

    monkeypatch.setattr(
        browse,
        "_duplicate_inventory_fingerprint",
        default_empty_inventory_fingerprint,
    )

    fingerprint_row = {
        "library_id": 1,
        "updated_at": 1,
        "inventory_revision": "7",
        "root_versions": [],
        "root_count": 0,
        "override_versions": [],
        "override_count": 0,
        "observed_at": 10,
    }

    class Connection:
        def execute(self, sql, params):
            return self

        def fetchone(self):
            return dict(fingerprint_row)

    connection = Connection()
    before = browse._duplicate_inventory_fingerprint(connection)
    fingerprint_row.update(updated_at=2, observed_at=11)
    after = browse._duplicate_inventory_fingerprint(connection)

    assert after["fingerprint"] == before["fingerprint"]


def test_duplicate_absence_cache_skips_full_rows_preserves_year_provenance_and_invalidates(monkeypatch):
    import music_app.services.library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "duplicate-absence-cache-test"})
    browse.invalidate_postgres_utility_projection_cache()
    state = {"fingerprint": (1, 1, 1, 1, 1), "observed_at": 1}
    monkeypatch.setattr(browse, "_duplicate_inventory_fingerprint", lambda connection: dict(state))
    monkeypatch.setattr(browse, "_load_duplicate_candidate_album_ids", lambda *args, **kwargs: [1])
    expected_provenance = {"categories": ["main_library"], "root_ids": ["main"]}
    monkeypatch.setattr(browse, "_duplicate_sources_from_rows", lambda rows, **_kwargs: {
        "one": {"duplicate_sources": [], "_root_provenance_by_year": {2001: expected_provenance}},
        "incidental": {"duplicate_sources": []},
    })

    class Connection:
        reads = 0

        def execute(self, sql, params):
            assert sql == browse._duplicate_source_rows_for_album_ids_sql()
            assert params == {"album_ids": [1]}
            self.reads += 1
            return self

        def fetchall(self):
            return []

    connection = Connection()
    album = {"key": "one::year::2001", "_persisted_album_key": "one", "year": 2001}
    repository._attach_duplicate_sources([album], connection=connection)
    repository._attach_duplicate_sources([album], connection=connection)
    assert connection.reads == 1
    assert album["has_duplicate_files"] is False
    assert album["root_provenance"] == expected_provenance
    cached = repository._get_cached_utility_projection("duplicate-absence")
    assert set(cached["albums"]) == {"one"}
    state.update(fingerprint=(1, 2, 2, 1, 1), observed_at=2)
    repository._attach_duplicate_sources([album], connection=connection)
    assert connection.reads == 2
    browse.invalidate_postgres_utility_projection_cache()


def test_duplicate_absence_cache_skips_source_projection_when_candidates_are_empty(monkeypatch):
    import music_app.services.library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "duplicate-empty-candidate-test",
    })
    browse.invalidate_postgres_utility_projection_cache()
    fingerprint = {"fingerprint": (1,), "observed_at": 1}
    monkeypatch.setattr(
        browse,
        "_duplicate_inventory_fingerprint",
        lambda _connection: fingerprint,
    )
    monkeypatch.setattr(
        browse,
        "_load_duplicate_candidate_album_ids",
        lambda *_args, **_kwargs: [],
    )

    class Connection:
        def execute(self, _sql, _params):
            raise AssertionError("Empty duplicate candidates must not load source rows")

    album = {"key": "one", "_persisted_album_key": "one", "year": 2001}
    repository._attach_duplicate_sources([album], connection=Connection())

    assert album["has_duplicate_files"] is False
    cached = repository._get_cached_utility_projection("duplicate-absence")
    # No source rows means unknown identities: the next tag save drops this entry.
    assert cached["albums"] == {"one": {"duplicate_sources": [], "_identities": None}}
    browse.invalidate_postgres_utility_projection_cache()


def test_non_album_candidate_track_filter_is_applied_before_inventory_scans():
    from music_app.services.library_inventory_postgres import _non_album_candidates_sql

    query = " ".join(_non_album_candidates_sql().split())
    discovery = query.split("eligible_track_file_ids as (", 1)[1].split("active_track_files as (", 1)[0]
    assert discovery.count("library.local_tracks.id = any(%(track_ids)s::bigint[])") >= 2


@pytest.mark.parametrize("unrelated_count", [0, 10000])
def test_duplicate_absence_hit_copies_only_requested_entries(monkeypatch, unrelated_count):
    import music_app.services.library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "duplicate-absence-borrow-test"}
    )
    fingerprint = {"fingerprint": (1,), "observed_at": 1}
    monkeypatch.setattr(browse, "_duplicate_inventory_fingerprint", lambda _connection: fingerprint)

    class UnrelatedEntry(dict):
        def __deepcopy__(self, _memo):
            raise AssertionError("A requested album must not copy unrelated absence entries")

    provenance = {"categories": ["main_library"], "root_ids": ["main"]}
    entries = {
        str(index): UnrelatedEntry(duplicate_sources=[]) for index in range(unrelated_count)
    }
    entries["one"] = {"duplicate_sources": [], "_root_provenance_by_year": {2001: provenance}}
    cached = {**fingerprint, "albums": entries}
    cache_key = repository._utility_projection_cache_key("duplicate-absence")
    monkeypatch.setitem(browse._UTILITY_PROJECTION_CACHE, cache_key, cached)
    album = {"key": "one::year::2001", "_persisted_album_key": "one", "year": 2001}

    repository._attach_duplicate_sources([album], connection=object())

    assert album["has_duplicate_files"] is False
    assert album["root_provenance"] == provenance
    album["root_provenance"]["root_ids"].append("changed")
    assert provenance["root_ids"] == ["main"]
    assert browse._UTILITY_PROJECTION_CACHE[cache_key] is cached


def test_duplicate_absence_miss_does_not_mutate_borrowed_snapshot(monkeypatch):
    import music_app.services.library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "duplicate-absence-publication-test"}
    )
    fingerprint = {"fingerprint": (1,), "observed_at": 1}
    monkeypatch.setattr(browse, "_duplicate_inventory_fingerprint", lambda _connection: fingerprint)
    monkeypatch.setattr(browse, "_load_duplicate_candidate_album_ids", lambda *_args, **_kwargs: [1])
    provenance = {"categories": ["main_library"], "root_ids": ["main"]}
    monkeypatch.setattr(browse, "_duplicate_sources_from_rows", lambda _rows, **_kwargs: {
        "new": {"duplicate_sources": [], "_root_provenance_by_year": {2001: provenance}},
    })
    cached = {**fingerprint, "albums": {"old": {"duplicate_sources": []}}}
    cache_key = repository._utility_projection_cache_key("duplicate-absence")
    monkeypatch.setitem(browse._UTILITY_PROJECTION_CACHE, cache_key, cached)
    monkeypatch.setitem(browse._UTILITY_PROJECTION_GENERATIONS, cache_key, 0)

    class Connection:
        def execute(self, _sql, _params):
            return self

        def fetchall(self):
            return []

    album = {"key": "new::year::2001", "_persisted_album_key": "new", "year": 2001}
    repository._attach_duplicate_sources([album], connection=Connection())

    assert set(cached["albums"]) == {"old"}
    published = browse._UTILITY_PROJECTION_CACHE[cache_key]
    assert set(published["albums"]) == {"old", "new"}
    album["root_provenance"]["root_ids"].append("changed")
    assert published["albums"]["new"]["_root_provenance_by_year"][2001]["root_ids"] == ["main"]


@pytest.mark.parametrize("index_readable", [False, True])
def test_duplicate_source_attachment_defers_global_index_cache_miss(monkeypatch, index_readable):
    """Search and gallery cards read persisted duplicate results (FTC-TAGS-015) and never
    compute them: no candidate lookup, source rows or inventory rebuild on the request.
    While no index is readable a card spanning two folders is preview-only, never a
    concatenated queue."""
    from time import perf_counter

    import music_app.services.library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "indexed-duplicate-test"})
    stored = browse.encode_duplicate_result({
        "has_duplicate_files": True,
        "duplicate_sources": [{"tracks": [{"path": "/music/Artist/Original/01.flac", "year": 2001}],
                               "track_count": 1, "total_duration_seconds": 60, "total_duration_display": "1:00"}],
        "_root_provenance_by_year": {2001: {"root_ids": ["main"]}},
        "root_provenance": {"root_ids": ["main", "hoard"]},
    })
    reads = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=None):
            reads.append(" ".join(str(sql).split()))
            return type("Row", (), {"fetchone": lambda _self: {"results": {"one": stored}, "marks_waiting": False}})()

    monkeypatch.setattr(browse.problematic_index, "duplicate_results_readable", lambda _repository, **_: index_readable)
    monkeypatch.setattr(repository, "_browse_connection_context", lambda: Connection())
    for computes in ("_load_duplicate_candidate_album_ids", "_duplicate_sources_from_rows", "_duplicate_inventory_fingerprint"):
        monkeypatch.setattr(browse, computes, lambda *a, **k: (_ for _ in ()).throw(AssertionError("cards never compute duplicates")))
    album = {"key": "one", "year": 2001, "tracks": [
        {"path": "/music/Artist/Original/01.flac"}, {"path": "/music/Artist/Copy/01.flac"}]}

    started_at = perf_counter()
    repository._attach_duplicate_sources([album], indexed=True)
    elapsed_ms = (perf_counter() - started_at) * 1000

    assert elapsed_ms < 250, f"an indexed duplicate overlay must return within 250 ms; measured {elapsed_ms:.1f} ms"
    if index_readable:
        assert len(reads) == 1 and "from library.album_duplicate_results" in reads[0]
        assert album["has_duplicate_files"] is True
        assert [track["path"] for track in album["tracks"]] == ["/music/Artist/Original/01.flac"]
        assert album["root_provenance"] == {"root_ids": ["main", "hoard"]}
    else:
        assert reads == []
        assert album.get("has_duplicate_files") is None
        assert album["preview_only"] is True


def test_indexed_duplicate_overlay_counts_one_copy_of_a_loose_partial_copy_album(monkeypatch):
    """DUP-COUNT-01 (owner, 2026-12-06): ДДТ «Прекрасная Любовь» 2007 has its 15 tracks in the album folder
    and 10 of them loose in the artist folder. The compact card's stored count is all 25 track rows; the
    card and Album Details show the full copy's 15 and keep the Duplicate files marker."""
    import music_app.services.library_browse_postgres as browse

    def source(folder, numbers):
        return {
            "folder_path": folder,
            "track_count": len(numbers),
            "total_duration_seconds": 180 * len(numbers),
            "total_duration_display": browse.format_duration(180 * len(numbers)),
            "tracks": [{"path": f"{folder}/{number:02d}.flac", "title": f"Track {number}", "artist": "ДДТ",
                        "year": 2007, "edition": None} for number in numbers],
        }

    full = source("/music/ДДТ/2007 - Прекрасная любовь", list(range(1, 16)))
    loose = source("/music/ДДТ", [1, 2, 5, 6, 8, 10, 11, 12, 13, 15])
    # The partial copy comes first, as a folder name that sorts first would put it.
    stored = browse.encode_duplicate_result({"has_duplicate_files": True, "duplicate_sources": [loose, full]})
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "loose-copy-count-test"})

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=None):
            return type("Row", (), {"fetchone": lambda _self: {
                "results": {"ддт::прекрасная любовь": stored}, "marks_waiting": False}})()

    monkeypatch.setattr(browse.problematic_index, "duplicate_results_readable", lambda _repository, **_: True)
    monkeypatch.setattr(repository, "_browse_connection_context", lambda: Connection())
    card = {"key": "ддт::прекрасная любовь", "album_artist": "ДДТ", "year": 2007, "preview_only": True,
            "track_count_preview": 25, "total_duration_seconds": 25 * 180, "total_duration_display": "1:15:00"}
    detail = {"key": "ддт::прекрасная любовь", "album_artist": "ДДТ", "year": 2007, "preview_only": False,
              "tracks": [*full["tracks"], *loose["tracks"]], "track_count_preview": 25}

    repository._attach_duplicate_sources([card, detail], indexed=True)

    for album in (card, detail):
        assert album["has_duplicate_files"] is True
        assert album["track_count_preview"] == 15
        assert album["total_duration_display"] == full["total_duration_display"]
    assert "duplicate_sources" not in card and "tracks" not in card
    assert [source["track_count"] for source in detail["duplicate_sources"]] == [10, 15]
    assert [track["path"] for track in detail["tracks"]] == [track["path"] for track in full["tracks"]]


def test_saved_album_payloads_carry_the_copy_count_their_gallery_card_shows(monkeypatch):
    """DUP-COUNT-01: a save's updated albums list every track row, copies included; each carries the counted
    copy's track count and duration from the stored duplicate result, so the open page shows the gallery
    card's 15 tracks, never 25. One keyed read; nothing is attached while no stored result is readable."""
    import music_app.services.library_browse_postgres as browse

    def copy(folder, numbers):
        seconds = 200 * len(numbers)
        return {"track_count": len(numbers), "total_duration_seconds": seconds,
                "total_duration_display": browse.format_duration(seconds),
                "tracks": [{"path": f"{folder}/{n:02d}.flac", "artist": "ДДТ", "year": 2007} for n in numbers]}

    full = copy("/music/ДДТ/2007 - Прекрасная любовь", list(range(1, 16)))
    loose = copy("/music/ДДТ", [1, 2, 5, 6, 8, 10, 11, 12, 13, 15])
    stored = {"ддт::прекрасная любовь": browse._decode_duplicate_result(browse.encode_duplicate_result(
        {"has_duplicate_files": True, "duplicate_sources": [loose, full]}))}
    reads = []
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "saved-copy-count-test"})
    monkeypatch.setattr(repository, "_indexed_duplicate_results",
                        lambda keys, **options: reads.append((keys, options)) or (stored, True))
    album = {"key": "ддт::прекрасная любовь", "album_artist": "ДДТ", "year": 2007,
             "tracks": [*full["tracks"], *loose["tracks"]], "track_count_preview": 25}
    solo = {"key": "ддт::другой", "album_artist": "ДДТ", "tracks": [{"path": "/music/ДДТ/Другой/01.flac"}]}

    repository._attach_copy_track_counts([album, solo])

    # The save never evaluates the albums it just marked: that took 600-700 ms of every save (FTC-TAGS-031P/032P).
    assert reads == [(["ддт::другой", "ддт::прекрасная любовь"], {"evaluate_marks": False})]
    assert (album["copy_track_count"], album["copy_total_duration_display"]) == (15, full["total_duration_display"])
    assert len(album["tracks"]) == 25 and album["track_count_preview"] == 25, "the save's membership stays whole"
    assert (solo["copy_track_count"], solo["copy_total_duration_display"]) == (None, None)

    unread = {"key": album["key"], "tracks": album["tracks"]}
    monkeypatch.setattr(repository, "_indexed_duplicate_results", lambda keys, **_: (None, False))
    repository._attach_copy_track_counts([unread])
    assert "copy_track_count" not in unread


def test_indexed_duplicate_overlay_never_raises_a_compact_card_to_a_linked_edition_copy(monkeypatch):
    """A card's sources can include another edition's copies; its count only ever falls to a copy of its own."""
    import music_app.services.library_browse_postgres as browse

    deluxe = {"track_count": 18, "total_duration_seconds": 18, "total_duration_display": "0:18",
              "tracks": [{"path": f"/music/A/Deluxe/{n}.flac", "edition": "Deluxe", "year": 2001} for n in range(18)]}
    stored = browse.encode_duplicate_result({"has_duplicate_files": True, "duplicate_sources": [deluxe, deluxe]})
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "edition-copy-count-test"})
    monkeypatch.setattr(repository, "_indexed_duplicate_results", lambda *_a, **_k: (
        {"a::album": browse._decode_duplicate_result(stored)}, True))
    card = {"key": "a::album", "year": 2001, "preview_only": True, "track_count_preview": 12,
            "total_duration_seconds": 12, "total_duration_display": "0:12"}

    repository._attach_duplicate_sources([card], indexed=True)

    assert card["has_duplicate_files"] is True
    assert (card["track_count_preview"], card["total_duration_display"]) == (12, "0:12")


@pytest.mark.parametrize("card_count", [3, 300])
@pytest.mark.parametrize("marks, scanning", [("none", False), ("waiting", True), ("waiting", False)])
def test_a_search_reads_its_cards_duplicate_results_in_its_own_snapshot(monkeypatch, card_count, marks, scanning):
    """Search latency (owner, 12-01): the duplicate warnings of a search's cards are read by key on the
    search's own connection, beside its card rows. Counted contract: one statement for any number of cards and
    no further lease while no mark waits; during a library scan waiting marks go to the background pass. Outside
    a scan (FTC-TAGS-015, FTC-TAGS-033) the few waiting marks are evaluated once and the results read again on
    one lease, since the search's snapshot predates that evaluation."""
    from contextlib import contextmanager

    import music_app.services.library_browse_postgres as browse
    from music_app.services import problematic_index

    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "snapshot-duplicate-test"})
    counts = {"statements": 0, "leases": 0, "connections": 0, "evaluations": 0, "queued": 0}
    reads = []
    waiting = [marks == "waiting"]

    class Snapshot:
        def execute(self, sql, params=None):
            counts["statements"] += 1
            reads.append(params)
            return type("Row", (), {"fetchone": lambda _self: {"results": {}, "marks_waiting": waiting[0]}})()

    def count(key, effect=None):
        def counted(*_a, **_k):
            counts[key] += 1
            if effect:
                effect()
        return counted

    @contextmanager
    def lease():
        counts["leases"] += 1
        yield Snapshot()

    # The real readiness check, for an index this process has already seen ready.
    monkeypatch.setattr(problematic_index, "_available", lambda _repository: True)
    monkeypatch.setattr(problematic_index, "_DUPLICATES_READY", {repository._database_url})
    monkeypatch.setattr(problematic_index, "library_scan_running", lambda _url: scanning)
    monkeypatch.setattr(problematic_index, "refresh", count("evaluations", lambda: waiting.__setitem__(0, False)))
    for evaluator in ("_drain", "_drain_groups"):
        monkeypatch.setattr(problematic_index, evaluator, count("evaluations"))
    monkeypatch.setattr(problematic_index, "queue_maintenance", count("queued"))
    monkeypatch.setattr(repository, "_browse_connection_context", lease)
    monkeypatch.setattr(repository, "_connect_to_database", count("connections"))
    albums = [{"key": f"album-{index}", "tracks": []} for index in range(card_count)]

    repository._attach_duplicate_sources(albums, indexed=True, connection=Snapshot())

    evaluated = marks == "waiting" and not scanning
    assert counts == {
        "statements": 1 + evaluated, "leases": int(evaluated), "connections": 0,
        "evaluations": int(evaluated), "queued": int(marks == "waiting" and scanning),
    }
    assert reads == [{"album_keys": sorted(album["key"] for album in albums)}] * (1 + evaluated)
    assert all(album["has_duplicate_files"] is False for album in albums)
    assert all(bool(album.get("duplicate_state_pending")) is (marks == "waiting" and scanning) for album in albums)


@pytest.mark.parametrize("readable, index_in_use, marks_waiting, pending", [
    (True, True, False, False),
    (True, True, True, True),  # a large rescan's marks wait for the background pass
    (False, True, False, True),  # the results' backfill runs
    (False, False, False, False),  # a repository that keeps no index: nothing will settle
])
def test_cards_say_their_duplicate_state_is_settling_until_the_background_pass_runs(
    monkeypatch, readable, index_in_use, marks_waiting, pending,
):
    """RESCAN-DUPLICATE-MARKER: the client asks again for cards whose stored results may still change."""
    import music_app.services.library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "settling-duplicate-test"})

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=None):
            return type("Row", (), {"fetchone": lambda _self: {"results": {}, "marks_waiting": marks_waiting}})()

    monkeypatch.setattr(browse.problematic_index, "duplicate_results_readable", lambda _repository, **_: readable)
    monkeypatch.setattr(browse.problematic_index, "keeps_index", lambda _repository: index_in_use)
    monkeypatch.setattr(repository, "_browse_connection_context", lambda: Connection())
    album = {"key": "one", "tracks": []}

    repository._attach_duplicate_sources([album], indexed=True)

    assert bool(album.get("duplicate_state_pending")) is pending


@pytest.mark.parametrize("state", ["building", None, "no table"])
def test_card_reads_never_wait_for_the_duplicate_results_backfill(monkeypatch, state):
    """The backfill holds the index lock for its whole pass (26-53 s at 5,346 albums): a card
    read checks readiness before it may wait for that lock, and never fails without 0268."""
    from contextlib import nullcontext

    from music_app.services import problematic_index

    class UndefinedTable(Exception):
        sqlstate = "42P01"

    def stored_state(_connection, _library_id):
        if state == "no table":
            raise UndefinedTable()
        return state

    repository = SimpleNamespace(
        _database_url="duplicate-results-not-ready-test",
        _browse_connection_context=lambda: nullcontext(object()),
    )
    waited = []
    monkeypatch.setattr(problematic_index, "_available", lambda _repository: True)
    monkeypatch.setattr(problematic_index, "_library_id", lambda _connection: 1)
    monkeypatch.setattr(problematic_index, "_duplicate_results_state", stored_state)
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    monkeypatch.setattr(problematic_index, "refresh", lambda *_args, **kwargs: waited.append(kwargs) or True)

    assert problematic_index.duplicate_results_readable(repository) is False
    assert waited == [], "A card read must not wait for the lock the backfill holds."


@pytest.mark.parametrize("entry", ["card read", "maintenance"])
def test_index_evaluators_keep_no_session_state_on_a_pool_lease(monkeypatch, entry):
    """A request evaluates on its lease under a transaction lock it never waits for. The
    maintenance worker keeps its session lock on a connection of its own, never on a lease."""
    from contextlib import nullcontext

    from music_app.services import problematic_index

    class Connection:
        def __init__(self, autocommit):
            self.autocommit = autocommit
            self.statements = []

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def transaction(self):
            return nullcontext()

        def execute(self, sql, _params=None):
            statement = " ".join(str(sql).lower().split())
            self.statements.append(statement)
            # Another evaluator holds the marks: the request must return without waiting.
            row = None if "item_key" in statement else {"locked": "xact_lock" not in statement}
            return SimpleNamespace(fetchall=lambda: [], fetchone=lambda: row)

    class Checks(Connection):
        def execute(self, sql, _params=None):
            # One marked album and no marked loose group (case 55's second read).
            marks = [] if "problematic_loose_groups" in str(sql) else [{"album_id": 1, "marked_xid": "9"}]
            return SimpleNamespace(fetchall=lambda: marks)

    lease, own = Connection(False), Connection(True)
    repository = SimpleNamespace(
        _database_url=f"evaluator-lock-owner-{entry}",
        _config={},
        _browse_connection_context=lambda: nullcontext(Checks(False)),
        _connect_to_database=lambda: lease,
    )
    monkeypatch.setattr(problematic_index, "_available", lambda _repository: True)
    monkeypatch.setattr(problematic_index, "_library_id", lambda _connection: 1)
    monkeypatch.setattr(problematic_index, "_state", lambda *_args: "ready")
    monkeypatch.setattr(problematic_index, "_duplicate_results_state", lambda *_args: "ready")
    monkeypatch.setattr(problematic_index, "_worker_connection", lambda _repository: own, raising=False)
    monkeypatch.setattr(problematic_index, "_index_rows", lambda *_a, **_k: pytest.fail("evaluated without the lock"))

    if entry == "card read":
        assert problematic_index.refresh(repository)
        assert any("pg_try_advisory_xact_lock" in statement for statement in lease.statements)
        assert not any("pg_advisory_lock" in statement or "pg_try_advisory_lock" in statement
                       for statement in lease.statements), "A request never takes or waits for a session lock."
        assert all(statement.startswith(("set local ", "set transaction "))
                   for statement in lease.statements if statement.startswith(("set ", "reset ")))
    else:
        problematic_index._maintain(repository)
        assert lease.statements == [], "Maintenance must not occupy a pool lease."
        assert any("pg_try_advisory_lock" in statement for statement in own.statements)
        assert any("pg_advisory_unlock" in statement for statement in own.statements)
    assert lease.autocommit is False


def test_duplicate_source_attachment_uses_bounded_pg18_lookup_without_global_prewarm(monkeypatch):
    from time import perf_counter

    import music_app.services.library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "duplicate-deferred-cache-test"}
    )
    browse.invalidate_postgres_utility_projection_cache()
    fingerprint = {"fingerprint": (1, 1, 1, 1, 1), "observed_at": 1}
    monkeypatch.setattr(browse, "_duplicate_inventory_fingerprint", lambda _connection: fingerprint)
    monkeypatch.setattr(browse, "_duplicate_identity_helpers_available", lambda _connection: True)
    queued = []
    monkeypatch.setattr(repository, "queue_utility_projection_prewarm", queued.append)

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

    class Connection:
        info = type("Info", (), {"server_version": 180000})()

        def __init__(self):
            self.queries = []

        def execute(self, sql, params=None):
            self.queries.append((sql, params))
            rows = (
                [{"album_id": 7}]
                if "requested_identities as materialized" in sql
                else []
            )
            return Cursor(rows)

    album = {
        "key": "one",
        "preview_only": False,
        "tracks": [
            {"path": "C:\\Music\\Artist\\Original\\CD1\\01.flac"},
            {"path": "C:\\Music\\Artist\\Complete copy\\CD1\\01.flac"},
        ],
    }
    connection = Connection()
    started_at = perf_counter()
    repository._attach_duplicate_sources([album], connection=connection)

    elapsed_ms = (perf_counter() - started_at) * 1000

    assert queued == []
    assert any(
        "requested_identities as materialized" in str(sql)
        for sql, _params in connection.queries
    )
    assert connection.queries
    assert album["has_duplicate_files"] is False
    assert album["preview_only"] is False
    assert elapsed_ms < 250, (
        "interactive duplicate projection cache misses must return within 250 ms; "
        f"measured {elapsed_ms:.1f} ms"
    )


def test_duplicate_absence_cache_never_retains_positive_source_payloads(monkeypatch):
    import music_app.services.library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "duplicate-positive-cache-test"})
    browse.invalidate_postgres_utility_projection_cache()

    fingerprint = {"fingerprint": (1, 1, 1, 1, 1), "observed_at": 1}
    monkeypatch.setattr(browse, "_duplicate_inventory_fingerprint", lambda connection: fingerprint)
    monkeypatch.setattr(browse, "_load_duplicate_candidate_album_ids", lambda *args, **kwargs: [1])
    monkeypatch.setattr(browse, "_duplicate_sources_from_rows", lambda rows, **_kwargs: {
        "one": {"duplicate_sources": [{"tracks": [{"path": "private-source"}]}]},
    })

    class Connection:
        reads = 0

        def execute(self, sql, params):
            assert sql == browse._duplicate_source_rows_for_album_ids_sql()
            assert params == {"album_ids": [1]}
            self.reads += 1
            return self

        def fetchall(self):
            return []

    connection = Connection()
    album = {"key": "one", "preview_only": True}
    repository._attach_duplicate_sources([album], connection=connection)
    repository._attach_duplicate_sources([album], connection=connection)
    assert connection.reads == 2
    assert album["has_duplicate_files"] is True
    assert repository._get_cached_utility_projection("duplicate-absence")["albums"] == {}
    browse.invalidate_postgres_utility_projection_cache()


@pytest.mark.parametrize(("query", "matches"), [
    ("Canonical Artist", True), ("raw artist", True), ("Morning", True), ("audio", True),
    # Loose search also matches an exact year or exception type.
    ("2001", True), ("Non-album rarity", True),
    # Gallery search has no typo tolerance and never matches word fragments, so neither do loose tracks.
    ("Mornng", False), ("Rawland", False),
])
@pytest.mark.parametrize("library_wide", [False, True])
def test_non_album_search_uses_the_gallery_search_rule(monkeypatch, query, matches, library_wide):
    _store_holds_loader_rows(monkeypatch)
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "non-album-fuzzy-contract"})
    calls = []
    row = {"private_path": "/owned/audio.flac", "library_root_category": "main_library",
           "file_entry": {"artist": "Raw Artist", "album_artist": "Raw Artist", "album": "",
                          "title": "Morning", "year": 2001, "exception_type": "non album rarity"}}
    monkeypatch.setattr(repository._inventory_repository, "load_non_album_candidates",
                        lambda **kwargs: calls.append(kwargs) or [row])
    entries = repository._load_non_album_entries(
        view_state={}, alias_to_canonical={"Raw Artist": "Canonical Artist"},
        canonical_to_aliases={"Canonical Artist": ["Raw Artist"]},
        visible_artist_names=["Raw Artist"], query=query, include_library_wide=library_wide,
    )
    if library_wide:
        entries = entries[1]
    assert [entry["path"] for entry in entries] == (["/owned/audio.flac"] if matches else [])
    assert "query_terms" not in calls[0], "Exact SQL LIKE cannot prefilter canonical-alias matches"
    assert calls[0]["limit"] == browse.MAX_NON_ALBUM_CANDIDATE_LIMIT
    assert calls[0].get("artist_names") == (None if library_wide else ["Raw Artist"])


def test_selected_artist_non_album_read_is_scoped_before_candidate_payloads_are_loaded(monkeypatch):
    _store_holds_loader_rows(monkeypatch)
    import music_app.services.library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "non-album-selected-scope-test"}
    )
    browse.invalidate_postgres_utility_projection_cache()
    monkeypatch.setattr(
        browse,
        "_duplicate_inventory_fingerprint",
        lambda _connection: {"fingerprint": (1, 1, 1, 1, 1, 1, 1), "observed_at": 1},
    )
    monkeypatch.setattr(
        browse,
        "_non_album_entries_from_inventory_candidates",
        lambda rows, **_kwargs: list(rows),
    )
    calls = []
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_non_album_candidates",
        lambda **kwargs: calls.append(kwargs) or [],
    )
    from music_app.services import loose_track_store

    # No Loose Tracks store yet: scoped reads go through the loader.
    monkeypatch.setattr(loose_track_store, "load_state", lambda _connection: None)

    repository._load_non_album_entries(
        view_state={},
        alias_to_canonical={},
        canonical_to_aliases={},
        visible_artist_names=iter(["Radiohead", "Thom Yorke"]),
        query="Kid A",
        connection=_NoLooseRulesConnection(),
    )
    repository._load_non_album_entries(
        view_state={},
        alias_to_canonical={},
        canonical_to_aliases={},
        visible_artist_names=["Broadcast"],
        query="Tender Buttons",
        connection=_NoLooseRulesConnection(),
    )
    repository._load_non_album_entries(
        view_state={}, alias_to_canonical={}, canonical_to_aliases={},
        visible_artist_names=["Bright Eyes"], query="Bright Eyes",
        include_library_wide=True, connection=_NoLooseRulesConnection(),
    )

    assert calls == [
        {
            "limit": browse.MAX_NON_ALBUM_CANDIDATE_LIMIT,
            "connection": calls[0]["connection"],
            "artist_names": ["Radiohead", "Thom Yorke"],
        },
        {
            "limit": browse.MAX_NON_ALBUM_CANDIDATE_LIMIT,
            "connection": calls[1]["connection"],
            "artist_names": ["Broadcast"],
        },
        {
            "limit": browse.MAX_NON_ALBUM_CANDIDATE_LIMIT,
            "connection": calls[2]["connection"],
        },
    ]
    browse.invalidate_postgres_utility_projection_cache()


@pytest.mark.parametrize("case", ["current", "marks waiting", "too many marks", "no store yet", "still building"])
def test_selected_artist_non_album_read_uses_the_loose_track_store_by_artist_key(monkeypatch, case):
    import music_app.services.library_browse_postgres as browse
    from music_app.services import loose_track_store
    from music_app.services.library_inventory_postgres import local_inventory_identity_key

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "non-album-selected-store-test"}
    )
    browse.invalidate_postgres_utility_projection_cache()
    monkeypatch.setattr(
        browse,
        "_duplicate_inventory_fingerprint",
        lambda _connection: {"fingerprint": (1, 1, 1, 1, 1, 1, 1), "observed_at": 1},
    )
    monkeypatch.setattr(browse, "_non_album_entries_from_inventory_candidates", lambda rows, **_kwargs: list(rows))
    stored = [{"track_id": 7, "artist_name": "Broadcast"}]
    loader_calls, drains, keyed_reads = [], [], []
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_non_album_candidates",
        lambda **kwargs: loader_calls.append(kwargs) or [{"track_id": 8}],
    )
    monkeypatch.setattr(loose_track_store, "load_state", lambda _connection: None if case == "no store yet" else {
        "status": "building" if case == "still building" else "ready",
        "builder_version": loose_track_store.BUILDER_VERSION,
    })
    marked = {"marks waiting": [8], "too many marks": list(range(1, loose_track_store.INLINE_DRAIN_LIMIT + 2))}.get(case, [])
    monkeypatch.setattr(loose_track_store, "marked_track_ids", lambda _connection, **_kwargs: marked)
    monkeypatch.setattr(loose_track_store, "read_candidates", lambda *_args, **_kwargs: pytest.fail("whole-store read"))
    monkeypatch.setattr(loose_track_store, "read_scoped_candidates", lambda _connection, keys, **kwargs: (
        keyed_reads.append((sorted(keys), kwargs)) or stored
    ))
    monkeypatch.setattr(repository, "queue_utility_projection_prewarm", drains.append)

    entries = repository._load_non_album_entries(
        view_state={}, alias_to_canonical={}, canonical_to_aliases={},
        visible_artist_names=["Broadcast"], query="", connection=_NoLooseRulesConnection(),
    )

    if case in {"no store yet", "still building"}:
        # Until the store is ready at its builder version the list is empty while its start-up owner prepares
        # it: a request never runs the loader's whole-library path scan.
        assert entries == [] and keyed_reads == [] and loader_calls == []
        return
    # The artist's own rows by their scope keys, and the tracks waiting for the drain fresh by key in place of
    # their stored rows (a track that has just become loose has none); with more waiting than one inline drain
    # takes, the rows as stored while the background drain catches up. The loader's path scan never runs.
    if case == "marks waiting":
        assert entries == [*stored, {"track_id": 8}]
        assert [call["track_ids"] for call in loader_calls] == [[8]]
    else:
        assert entries == stored and loader_calls == []
    assert keyed_reads == [(
        ["a:" + local_inventory_identity_key("Broadcast"), "p:broadcast"],
        {"limit": browse.MAX_NON_ALBUM_CANDIDATE_LIMIT},
    )]
    assert drains == (["loose-tracks"] if case in {"marks waiting", "too many marks"} else [])
    browse.invalidate_postgres_utility_projection_cache()


def test_preferred_duplicate_source_uses_complete_track_artist_credits():
    import music_app.services.library_browse_postgres as browse

    plain = {
        "tracks": [
            {"title": "Veil Of Insanity", "artist": "Hypersonic"},
            {"title": "Mother Earth", "artist": "Hypersonic"},
        ]
    }
    credited = {
        "tracks": [
            {"title": "Veil Of Insanity", "artist": "Hypersonic, Adam Cook"},
            {"title": "Mother Earth", "artist": "Hypersonic"},
        ]
    }

    assert browse._preferred_duplicate_source(
        [plain, credited], album_artist="Hypersonic"
    ) is credited


def test_preferred_duplicate_source_keeps_stable_order_when_credits_tie():
    import music_app.services.library_browse_postgres as browse

    first = {"tracks": [{"artist": "Hypersonic"}]}
    second = {"tracks": [{"artist": "Hypersonic"}]}

    assert browse._preferred_duplicate_source(
        [first, second], album_artist="Hypersonic"
    ) is first


def test_album_detail_duplicate_source_exposes_featured_track_credit(monkeypatch):
    import music_app.services.library_browse_postgres as browse

    plain = {
        "tracks": [{"path": "plain-03", "artist": "Hypersonic"}],
        "track_count": 1,
        "total_duration_seconds": 180,
        "total_duration_display": "3:00",
    }
    credited = {
        "tracks": [
            {"path": "credited-03", "artist": "Hypersonic, Adam Cook"}
        ],
        "track_count": 1,
        "total_duration_seconds": 180,
        "total_duration_display": "3:00",
    }
    monkeypatch.setattr(browse, "_duplicate_inventory_fingerprint", lambda _connection: None)
    monkeypatch.setattr(browse, "_load_duplicate_candidate_album_ids", lambda *_args, **_kwargs: [1])
    monkeypatch.setattr(
        browse,
        "_duplicate_sources_from_rows",
        lambda _rows, **_kwargs: {
            "hypersonic::kaosmogonia": {
                "duplicate_sources": [plain, credited]
            }
        },
    )

    class Connection:
        def execute(self, _sql, _params):
            return self

        def fetchall(self):
            return []

    album = {
        "key": "hypersonic::kaosmogonia",
        "album_artist": "Hypersonic",
        "tracks": [
            {"path": "plain-03", "artist": "Hypersonic"},
            {"path": "credited-03", "artist": "Hypersonic, Adam Cook"},
        ],
    }

    browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "duplicate-source-credit-test"}
    )._attach_duplicate_sources([album], connection=Connection())

    assert album["tracks"] == [
        {"path": "credited-03", "artist": "Hypersonic, Adam Cook"}
    ]


def test_problematic_files_cold_path_separates_candidate_discovery_from_indexed_row_fetch():
    from music_app.services.library_browse_postgres import _problematic_files_sql

    candidate_sql = " ".join(
        _problematic_files_sql(
            candidate_summary=True,
            candidate_ids_only=True,
        ).split()
    ).lower()
    selected_rows_sql = " ".join(
        _problematic_files_sql(
            candidate_summary=True,
            selected_album_ids=True,
        ).split()
    ).lower()

    assert "candidate_album_ids as" in candidate_sql
    assert "selected_albums as" not in candidate_sql
    assert candidate_sql.endswith(
        "select candidate_album_ids.album_id from candidate_album_ids;"
    )

    assert "candidate_album_ids as" not in selected_rows_sql
    assert "library.local_albums.id = any(%(album_ids)s::bigint[])" in selected_rows_sql
    assert "library.local_track_files.scan_file_album as file_album" in selected_rows_sql
    assert "library.local_track_files.metadata #> '{scan_cache,file_entry}'" not in selected_rows_sql


def test_problematic_candidate_sql_conservatively_overincludes_only_strong_encoding_signals():
    from music_app.services.library_browse_postgres import _problematic_files_sql

    summary_sql = " ".join(_problematic_files_sql(candidate_summary=True).split()).lower()
    candidate_sql = summary_sql.split(
        "active_problem_rows as materialized (",
        1,
    )[1].split("selected_albums as", 1)[0]

    assert "ignored_repair" not in candidate_sql
    # Unicode titles conservatively widen duplicate identity candidates; they do
    # not by themselves establish a text-encoding problem.
    encoding_rows_sql = candidate_sql.split("duplicate_album_ids as (", 1)[0]
    assert "octet_length(" not in encoding_rows_sql
    assert candidate_sql.count("translate(") >= 4
    assert candidate_sql.count("~ %(mojibake_candidate_pattern)s::text") >= 2
    assert candidate_sql.count("mod(ascii(candidate_character.value), 256) = 0") >= 2
    assert "position('??'" in candidate_sql
    assert "in ('', 'unknown', 'unknown artist', 'unknown album', 'none', 'null')" in candidate_sql
    assert "library.local_track_files.scan_file_entry_is_object is true" in summary_sql
    assert "select distinct file_year, file_album_identity, source_directory" in candidate_sql
    assert "identity_candidates.file_year = candidate.file_year" in candidate_sql
    assert "relational_file_candidate_ids" not in candidate_sql
    assert "duplicate_track_ids" not in candidate_sql
    assert "duplicate_candidate_ids as" not in candidate_sql
    assert "select album_id from duplicate_album_ids" in candidate_sql


def test_problematic_candidate_sql_includes_file_years_that_differ_from_album_year():
    from music_app.services.library_browse_postgres import _problematic_files_sql

    candidate_sql = " ".join(
        _problematic_files_sql(
            candidate_summary=True,
            candidate_ids_only=True,
        ).split()
    ).lower()
    active_candidate_sql = candidate_sql.split(
        "active_candidate_ids as (",
        1,
    )[1].split("active_track_order_rollup as (", 1)[0]

    assert "library.local_albums.release_year" in active_candidate_sql
    assert "active_album_rollup.min_file_year" in active_candidate_sql
    assert "active_album_rollup.max_file_year" in active_candidate_sql
    assert "::bigint <> library.local_albums.release_year" in active_candidate_sql


def test_problematic_album_candidates_require_at_least_one_active_track_file():
    from music_app.services.library_browse_postgres import _problematic_files_sql

    candidate_sql = " ".join(
        _problematic_files_sql(
            candidate_summary=True,
            candidate_ids_only=True,
        ).split()
    ).lower()
    active_source_sql = candidate_sql.split(
        "active_problem_rows as materialized (",
        1,
    )[1].split("active_album_rollup as (", 1)[0]
    assert "library.local_track_files.scan_cache_stale is false" in active_source_sql
    assert "library.local_tracks.id = library.local_track_files.track_id" in active_source_sql
    active_candidate_sql = candidate_sql.split(
        "active_candidate_ids as (",
        1,
    )[1].split("active_track_order_rollup as (", 1)[0]
    assert "library.local_albums.id = active_album_rollup.album_id" in active_candidate_sql
    candidate_album_sql = candidate_sql.split(
        "candidate_album_ids as (",
        1,
    )[1]
    assert "from active_candidate_ids" in candidate_album_sql


def test_problematic_candidate_safe_superset_keeps_exact_python_output_in_parity_with_all_rows():
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads,
        _problematic_album_summary_payload,
    )

    def healthy_row(album_id, album_key, album_title, artist="Product Artist"):
        row = _normal_problematic_product_row(album_key=album_key, album_title=album_title)
        row.update({
            "album_id": album_id,
            "album_release_year": 2001,
            "album_cover_path": rf"D:\Music\{artist}\{album_title}\cover.jpg",
            "artist_name": artist,
            "album_metadata": {
                "album_artist": artist,
                "artists": [artist],
                "local_cover_width": 1000,
                "local_cover_height": 1000,
            },
        })
        row["file_entry"] = {
            **row["file_entry"],
            "album": album_title,
            "album_artist": artist,
            "artist": artist,
            "year": "2001",
            "track_number": 1,
        }
        return row

    healthy_ascii = healthy_row(201, "healthy", "Healthy Album")
    healthy_unicode = healthy_row(202, "unicode", "Björk Album", artist="Björk")
    healthy_cyrillic = healthy_row(205, "cyrillic", "Здоровый альбом", artist="Исполнитель")
    missing_track_number = healthy_row(203, "problem", "Problem Album")
    missing_track_number["track_number"] = None
    missing_track_number["file_entry"]["track_number"] = None
    ignored_track_number = healthy_row(204, "ignored", "Ignored Album")
    ignored_track_number["track_number"] = None
    ignored_track_number["file_entry"]["track_number"] = None
    ignored_path = ignored_track_number["file_private_path"]
    ignored_track_number["ignored_repair_keys"] = [f"{ignored_path}::track_number"]

    all_rows = [healthy_ascii, healthy_unicode, healthy_cyrillic, missing_track_number, ignored_track_number]
    candidate_rows = [healthy_unicode, missing_track_number, ignored_track_number]

    def exact_summaries(rows):
        summaries = [
            summary
            for album in _problematic_album_projection_payloads(rows)
            if (summary := _problematic_album_summary_payload(album)) is not None
        ]
        return sorted(
            [(summary["key"], summary["problem_reasons"]) for summary in summaries],
            key=lambda item: item[0],
        )

    assert exact_summaries(candidate_rows) == exact_summaries(all_rows)
    assert exact_summaries(all_rows) == [("problem", ["Missing track number"])]


def test_problematic_projection_marks_only_file_years_that_differ_from_album_year():
    from music_app.services.library_browse_postgres import (
        _problematic_album_detail_payload,
        _problematic_album_projection_payloads,
        _problematic_album_summary_payload,
    )

    rows = []
    for track_number, file_year in ((1, 1990), (2, 1990), (3, 1999)):
        row = _normal_problematic_product_row(
            album_key="studio-records-2",
            album_title="Studio Records2",
        )
        track_path = rf"D:\Music\Product Artist\Studio Records2\{track_number:02d}.flac"
        row.update(
            {
                "album_release_year": 1999,
                "album_cover_path": r"D:\Music\Product Artist\Studio Records2\cover.jpg",
                "album_metadata": {
                    "album_artist": "Product Artist",
                    "artists": ["Product Artist"],
                    "local_cover_width": 1000,
                    "local_cover_height": 1000,
                },
                "track_id": 500 + track_number,
                "track_key": f"studio-track-{track_number}",
                "track_title": f"Studio Track {track_number}",
                "track_number": track_number,
                "file_private_path": track_path,
                "file_entry": {
                    **row["file_entry"],
                    "path": track_path,
                    "album": "Studio Records2",
                    "title": f"Studio Track {track_number}",
                    "year": file_year,
                    "track_number": track_number,
                },
            }
        )
        rows.append(row)

    album = _problematic_album_projection_payloads(rows)[0]
    summary = _problematic_album_summary_payload(album)
    detail = _problematic_album_detail_payload(album)

    assert summary is not None
    assert "Year mismatch" in summary["problem_reasons"]
    assert detail is not None
    mismatched_paths = [
        rows[0]["file_private_path"],
        rows[1]["file_private_path"],
    ]
    matching_path = rows[2]["file_private_path"]
    assert detail["problematic_track_paths"] == mismatched_paths
    assert matching_path not in detail["problematic_track_paths"]
    assert [row["path"] for row in detail["track_problem_rows"]] == mismatched_paths
    assert {
        tuple(problem_row["reasons"])
        for problem_row in detail["track_problem_rows"]
    } == {("Year mismatch",)}


@pytest.mark.parametrize(
    ("field_name", "reason"),
    [
        ("album", "Missing album"),
        ("album_artist", "Missing album artist"),
        ("artist", "Missing track artist"),
        ("title", "Missing track title"),
    ],
)
@pytest.mark.parametrize("blank_value", ["", "\t\n"])
@pytest.mark.parametrize("compact_row", [False, True])
def test_problematic_projection_preserves_explicit_blank_required_file_tags(
    field_name,
    reason,
    blank_value,
    compact_row,
):
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads,
        _problematic_album_summary_payload,
    )

    row = _normal_problematic_product_row()
    row.update({
        "album_release_year": 2001,
        "album_cover_path": r"D:\Music\Product Artist\Product Album\cover.jpg",
    })
    row["file_entry"]["year"] = "2001"
    row["file_entry"][field_name] = blank_value
    if compact_row:
        file_entry = row.pop("file_entry")
        row.update({
            "file_entry_is_object": True,
            "file_album": file_entry["album"],
            "file_album_artist": file_entry["album_artist"],
            "file_artist": file_entry["artist"],
            "file_title": file_entry["title"],
            "file_year": file_entry["year"],
            "file_track_number": file_entry["track_number"],
            "file_text_mojibake_candidate": False,
        })

    album = _problematic_album_projection_payloads([row])[0]
    summary = _problematic_album_summary_payload(album)

    assert summary is not None
    assert reason in summary["problem_reasons"]


def test_problematic_projection_preserves_an_explicit_empty_scan_entry():
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads,
        _problematic_album_summary_payload,
    )

    full_row = _normal_problematic_product_row()
    full_row.update({
        "album_release_year": 2001,
        "album_cover_path": r"D:\Music\Product Artist\Product Album\cover.jpg",
        "file_entry": {},
    })
    compact_row = _normal_problematic_product_row()
    compact_row.pop("file_entry")
    compact_row.update({
        "album_release_year": 2001,
        "album_cover_path": r"D:\Music\Product Artist\Product Album\cover.jpg",
        "file_entry_is_object": True,
        "file_album": None,
        "file_album_artist": None,
        "file_artist": None,
        "file_title": None,
        "file_year": None,
        "file_track_number": None,
        "file_text_mojibake_candidate": False,
    })

    def problem_reasons(row):
        album = _problematic_album_projection_payloads([row])[0]
        summary = _problematic_album_summary_payload(album)
        assert summary is not None
        return summary["problem_reasons"]

    expected_reasons = {
        "Missing album",
        "Missing album artist",
        "Missing track artist",
        "Missing track title",
        "Missing year",
        "Missing track number",
    }
    assert set(problem_reasons(full_row)) == expected_reasons
    assert set(problem_reasons(compact_row)) == expected_reasons


@pytest.mark.parametrize(
    ("value", "detect_encoding"),
    [
        ("пїЅ", True),
        ("??", True),
        ("Unknown Album", True),
        ("Ordinary title", False),
    ],
)
def test_problematic_fast_text_reason_preserves_shared_classifier_semantics(
    value,
    detect_encoding,
):
    from music_app.routes.api_rules_helpers import text_problem_reason
    from music_app.services.library_browse_postgres import _text_problem_reason_fast

    assert _text_problem_reason_fast(
        "Album",
        value,
        detect_encoding=detect_encoding,
    ) == text_problem_reason(
        "Album",
        value,
        detect_encoding=detect_encoding and not value.isascii(),
    )


def test_postgres_problematic_album_by_track_paths_applies_separate_release_split_to_requested_paths():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    requested_path = r"D:\Music\Problem Artist\Problem Album\1999\01.flac"
    other_path = r"D:\Music\Problem Artist\Problem Album\2001\01.flac"
    executed: list[object] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "album_id": 701,
                    "album_key": "problem artist::problem album",
                    "album_title": "Problem Album",
                    "album_release_year": None,
                    "album_cover_path": None,
                    "album_metadata": {
                        "album_artist": "Problem Artist",
                        "artists": ["Problem Artist"],
                    },
                    "artist_name": "Problem Artist",
                    "track_id": 1701,
                    "track_key": "problem-1999-01",
                    "track_title": "Problem 1999",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 90,
                    "file_private_path": requested_path,
                    "file_entry": {
                        "path": requested_path,
                        "album": "Problem Album",
                        "album_artist": "Problem Artist",
                        "artist": "Problem Artist",
                        "title": "Problem 1999",
                        "track_number": 1,
                        "disc_number": 1,
                        "year": "1999",
                    },
                    "ignored_repair_keys": [],
                    "separate_release_keys": ["problem artist::problem album"],
                    "duplicate_file_count": 1,
                },
                {
                    "album_id": 701,
                    "album_key": "problem artist::problem album",
                    "album_title": "Problem Album",
                    "album_release_year": None,
                    "album_cover_path": None,
                    "album_metadata": {
                        "album_artist": "Problem Artist",
                        "artists": ["Problem Artist"],
                    },
                    "artist_name": "Problem Artist",
                    "track_id": 1702,
                    "track_key": "problem-2001-01",
                    "track_title": "Problem 2001",
                    "disc_number": 1,
                    "track_number": 1,
                    "duration_seconds": 91,
                    "file_private_path": other_path,
                    "file_entry": {
                        "path": other_path,
                        "album": "Problem Album",
                        "album_artist": "Problem Artist",
                        "artist": "Problem Artist",
                        "title": "Problem 2001",
                        "track_number": 1,
                        "disc_number": 1,
                        "year": "2001",
                    },
                    "ignored_repair_keys": [],
                    "separate_release_keys": ["problem artist::problem album"],
                    "duplicate_file_count": 1,
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    repository._load_problematic_loose_file_rows = lambda **_options: []
    detail_payload = repository.build_problematic_album_payload_by_track_paths({requested_path})

    assert detail_payload is not None
    assert detail_payload["key"] == "problem artist::problem album::year::1999"
    assert detail_payload["year"] == "1999"
    assert [track["path"] for track in detail_payload["tracks"]] == [requested_path]
    assert "Missing cover art" in detail_payload["problem_reasons"]
    assert "Inconsistent year" not in detail_payload["problem_reasons"]
    # Only the requested files' album is read, never every library file.
    assert any("scan_cache,file_entry" in str(sql) for sql in executed[::2])
    assert any(isinstance(params, dict) and set(params.get("album_ids") or ()) == {701} for params in executed)
    assert {"album_key": None} not in executed


def test_selected_artist_family_context_prefers_up_to_date_persisted_projection_without_syncing_on_read(monkeypatch):
    from music_app.services import artist_family_postgres as artist_family_postgres_module
    from music_app.services.library_browse_postgres import _selected_artist_family_context_from_state

    monkeypatch.setattr(
        artist_family_postgres_module,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {
            "family_artists": ["Broadcast"],
            "relations_last_built": 100.0,
            "loaded": True,
        },
    )
    context = _selected_artist_family_context_from_state(
        "Mono",
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
    )

    assert context["family_artists"] == ["Broadcast"]


def test_selected_artist_family_context_uses_canonical_projection_for_explicit_collaboration(monkeypatch):
    from music_app.services import artist_family_postgres as artist_family_postgres_module
    from music_app.services.library_browse_postgres import _selected_artist_family_context_from_state

    collaboration_artist = "Neal Morse & The Resonance"
    alias_to_canonical = {
        "Neal Morse": "Neal Morse",
        collaboration_artist: "Neal Morse",
        "The Neal Morse Band": "The Neal Morse Band",
    }
    canonical_to_aliases = {
        "Neal Morse": ["Neal Morse", collaboration_artist],
        "The Neal Morse Band": ["The Neal Morse Band"],
    }
    projection_artists = []

    def load_projection(_config, selected_artist, **_kwargs):
        projection_artists.append(selected_artist)
        return {
            "family_artists": [collaboration_artist, "The Neal Morse Band"],
            "relations_last_built": 100.0,
            "loaded": True,
            "alias_to_canonical": alias_to_canonical,
            "canonical_to_aliases": canonical_to_aliases,
        }

    monkeypatch.setattr(
        artist_family_postgres_module,
        "load_selected_artist_family_projection",
        load_projection,
    )

    context = _selected_artist_family_context_from_state(
        collaboration_artist,
        config={
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"
        },
        alias_to_canonical=alias_to_canonical,
        canonical_to_aliases=canonical_to_aliases,
    )

    assert projection_artists == ["Neal Morse"]
    assert context["family_artists"] == ["Neal Morse", "The Neal Morse Band"]


def test_selected_artist_family_context_keeps_loaded_projection_without_runtime_repair(monkeypatch):
    from music_app.services import artist_family_postgres as artist_family_postgres_module
    from music_app.services.library_browse_postgres import _selected_artist_family_context_from_state

    monkeypatch.setattr(
        artist_family_postgres_module,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {
            "family_artists": ["Morse Portnoy George"],
            "relations_last_built": 0.0,
            "loaded": True,
        },
    )
    context = _selected_artist_family_context_from_state(
        "Neal Morse",
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
    )

    assert context["family_artists"] == ["Morse Portnoy George"]


def test_selected_artist_family_context_reuses_caller_alias_maps(monkeypatch):
    from music_app.services import artist_family_postgres as artist_family_postgres_module
    from music_app.services.library_browse_postgres import _selected_artist_family_context_from_state

    loader_kwargs = []

    def fake_load_selected_artist_family_projection(*_args, **kwargs):
        loader_kwargs.append(kwargs)
        return {
            "family_artists": ["The Neal Morse Band"],
            "relations_last_built": 0.0,
            "loaded": True,
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
        }

    monkeypatch.setattr(
        artist_family_postgres_module,
        "load_selected_artist_family_projection",
        fake_load_selected_artist_family_projection,
    )
    alias_to_canonical = {
        "Neal Morse": "Neal Morse",
        "The Neal Morse Band": "The Neal Morse Band",
    }
    canonical_to_aliases = {
        "Neal Morse": ["Neal Morse"],
        "The Neal Morse Band": ["The Neal Morse Band"],
    }

    context = _selected_artist_family_context_from_state(
        "Neal Morse",
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        alias_to_canonical=alias_to_canonical,
        canonical_to_aliases=canonical_to_aliases,
    )

    assert loader_kwargs[0]["include_alias_maps"] is False
    assert context["alias_to_canonical"] is alias_to_canonical
    assert context["canonical_to_aliases"] is canonical_to_aliases
    assert context["alias_to_canonical"] == alias_to_canonical
    assert context["canonical_to_aliases"] == canonical_to_aliases


def test_selected_artist_family_context_keeps_loaded_projection_when_runtime_state_missing(monkeypatch):
    from music_app.services import artist_family_postgres as artist_family_postgres_module
    from music_app.services import library_browse_postgres as browse_module
    from music_app.services.library_browse_postgres import _selected_artist_family_context_from_state

    monkeypatch.setattr(
        artist_family_postgres_module,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {
            "family_artists": ["Morse Portnoy George"],
            "relations_last_built": 0.0,
            "loaded": True,
        },
    )
    context = _selected_artist_family_context_from_state(
        "Neal Morse",
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
    )

    assert context["family_artists"] == ["Morse Portnoy George"]
def test_selected_artist_family_context_does_not_refresh_loaded_empty_projection_when_runtime_entry_is_missing(monkeypatch):
    from music_app.services import artist_family_postgres as artist_family_postgres_module
    from music_app.services import library_browse_postgres as browse_module
    from music_app.services.library_browse_postgres import _selected_artist_family_context_from_state

    refresh_calls = []

    monkeypatch.setattr(
        artist_family_postgres_module,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {
            "family_artists": [],
            "relations_last_built": 50.0,
            "loaded": True,
        },
    )

    context = _selected_artist_family_context_from_state(
        "Neal Morse",
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
    )

    assert refresh_calls == []
    assert context["family_artists"] == []


def test_selected_artist_family_context_does_not_use_cached_relation_views_when_loaded_projection_is_empty(monkeypatch):
    from music_app.services import artist_family_postgres as artist_family_postgres_module
    from music_app.services import library_browse_postgres as browse_module
    from music_app.services.library_browse_postgres import _selected_artist_family_context_from_state

    monkeypatch.setattr(
        artist_family_postgres_module,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {
            "family_artists": [],
            "relations_last_built": 50.0,
            "loaded": True,
        },
    )
    context = _selected_artist_family_context_from_state(
        "Neal Morse",
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
    )

    assert context["family_artists"] == []
def test_selected_artist_family_context_does_not_rebuild_partial_relation_views_when_projection_missing(monkeypatch):
    from music_app.services import artist_family_postgres as artist_family_postgres_module
    from music_app.services.library_browse_postgres import _selected_artist_family_context_from_state

    monkeypatch.setattr(
        artist_family_postgres_module,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {
            "family_artists": [],
            "relations_last_built": 0.0,
            "loaded": False,
        },
    )

    library_state = {
        "albums": [object()],
        "relations_last_built": 10.0,
        "relation_views": {
            "artists": ["Mono", "Broadcast"],
            "alias_to_canonical": {
                "Mono": "Mono",
                "Broadcast": "Broadcast",
            },
            "canonical_to_aliases": {
                "Mono": ["Mono"],
                "Broadcast": ["Broadcast"],
            },
            "folder_related": {"Other Artist": {"Guest Artist"}},
        },
    }

    context = _selected_artist_family_context_from_state(
        "Mono",
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
    )

    assert context["family_artists"] == []


def test_load_selected_artist_family_projection_builds_alias_maps_from_postgres_artist_rows():
    from music_app.services.artist_family_postgres import load_selected_artist_family_projection

    executed_sql: list[str] = []

    class FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return list(self._rows)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            compact_sql = " ".join(str(sql).split())
            executed_sql.append(compact_sql)
            if params and "relationship_source" in params:
                return FakeCursor(
                    [
                        {
                            "selected_artist_key": "neal morse",
                            "selected_artist_name": "Neal Morse",
                            "family_artist_name": "The Neal Morse Band",
                            "family_artist_key": "the neal morse band",
                            "relations_last_built": 12.5,
                        },
                        {
                            "selected_artist_key": "neal morse",
                            "selected_artist_name": "Neal Morse",
                            "family_artist_name": "The Neal Morse Band",
                            "family_artist_key": "the neal morse band",
                            "relations_last_built": 11.0,
                        },
                    ]
                )
            if params and "artist_keys" in params:
                return FakeCursor(
                    [
                        {"artist_key": "neal morse", "alias_artist_name": "Neal Morse"},
                        {
                            "artist_key": "neal morse",
                            "alias_artist_name": "Neal Morse & The Resonance",
                        },
                        {
                            "artist_key": "the neal morse band",
                            "alias_artist_name": "The Neal Morse Band",
                        },
                    ]
                )
            raise AssertionError(f"Unexpected SQL params: {params!r}")

    projection = load_selected_artist_family_projection(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        "Neal Morse",
        connect=lambda _database_url: FakeConnection(),
    )

    assert projection["loaded"] is True
    assert projection["relations_last_built"] == 12.5
    assert projection["family_artists"] == ["The Neal Morse Band"]
    assert projection["alias_to_canonical"] == {
        "Neal Morse": "Neal Morse",
        "Neal Morse & The Resonance": "Neal Morse",
        "The Neal Morse Band": "The Neal Morse Band",
    }
    assert projection["canonical_to_aliases"] == {
        "Neal Morse": ["Neal Morse", "Neal Morse & The Resonance"],
        "The Neal Morse Band": ["The Neal Morse Band"],
    }
    assert all("scan_cache,relation_views" not in sql for sql in executed_sql)
    assert all("library.libraries.metadata" not in sql for sql in executed_sql)


def test_load_selected_artist_family_projection_reuses_caller_owned_snapshot():
    from music_app.services.artist_family_postgres import load_selected_artist_family_projection

    calls = []

    class FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return list(self._rows)

    class FakeConnection:
        def execute(self, _sql, params=None):
            calls.append(dict(params or {}))
            if "relationship_source" in (params or {}):
                return FakeCursor([
                    {
                        "selected_artist_key": "joseph",
                        "selected_artist_name": "Joseph",
                        "family_artist_name": "Joseph Family",
                        "family_artist_key": "joseph family",
                        "relations_last_built": 1.0,
                    }
                ])
            return FakeCursor([
                {"artist_key": "joseph", "alias_artist_name": "Joseph"},
                {"artist_key": "joseph family", "alias_artist_name": "Joseph Family"},
            ])

    connection = FakeConnection()
    projection = load_selected_artist_family_projection(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        "Joseph",
        connection=connection,
        connect=lambda _database_url: pytest.fail("caller-owned snapshot opened a second connection"),
    )

    assert projection["loaded"] is True
    assert projection["family_artists"] == ["Joseph Family"]
    assert len(calls) == 3


def test_load_selected_artist_family_projection_can_skip_alias_queries():
    from music_app.services.artist_family_postgres import load_selected_artist_family_projection

    calls = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "selected_artist_key": "neal morse",
                    "selected_artist_name": "Neal Morse",
                    "family_artist_name": "The Neal Morse Band",
                    "family_artist_key": "the neal morse band",
                    "relations_last_built": 1.0,
                }
            ]

    class FakeConnection:
        def execute(self, _sql, params=None):
            calls.append(dict(params or {}))
            if "relationship_source" not in (params or {}):
                raise AssertionError("alias query should be skipped")
            return FakeCursor()

    projection = load_selected_artist_family_projection(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        "Neal Morse",
        connection=FakeConnection(),
        include_alias_maps=False,
    )

    assert projection["family_artists"] == ["The Neal Morse Band"]
    assert projection["alias_to_canonical"] == {}
    assert projection["canonical_to_aliases"] == {}
    assert len(calls) == 1


def test_load_selected_artist_family_projection_does_not_swallow_caller_connection_failure():
    from music_app.services.artist_family_postgres import load_selected_artist_family_projection

    class FailingCallerConnection:
        def execute(self, _sql, params=None):
            raise RuntimeError("caller transaction failed")

    with pytest.raises(RuntimeError, match="caller transaction failed"):
        load_selected_artist_family_projection(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
            "Joseph",
            connection=FailingCallerConnection(),
            connect=lambda _database_url: pytest.fail("caller-owned read opened another connection"),
        )


def test_load_selected_artist_family_projection_sql_selects_target_artist_name():
    from music_app.services.artist_family_postgres import (
        _load_selected_artist_family_projection_sql,
    )

    sql = " ".join(_load_selected_artist_family_projection_sql().split())

    assert "select library.local_artists.id, library.local_artists.name, library.local_artists.artist_key from library.local_artists" in sql
    assert "target_artist.name as selected_artist_name" in sql
    assert "and library.local_artist_family_links.source_family = %(relationship_source)s" not in sql
    assert "select * from library.local_artist_family_links_current" in sql
    assert "select * from library.local_artist_family_links where source_family <> 'folder_derived_runtime'" in sql
    assert "family_links.library_id = (select library_id from bootstrap_context)" in sql
    assert "case when family_links.source_family = %(relationship_source)s then 0 else 1 end" in sql


def _normal_problematic_product_row(*, album_key="product-album", album_title="Product Album"):
    track_path = rf"D:\Music\Product Artist\{album_title}\01.flac"
    return {
        "album_id": 101,
        "album_key": album_key,
        "album_title": album_title,
        "album_release_year": None,
        "album_cover_path": None,
        "album_metadata": {
            "album_artist": "Product Artist",
            "artists": ["Product Artist"],
        },
        "artist_name": "Product Artist",
        "track_id": 501,
        "track_key": "product-track",
        "track_title": "Product Track",
        "disc_number": 1,
        "track_number": 1,
        "duration_seconds": 180,
        "file_private_path": track_path,
        "file_entry": {
            "path": track_path,
            "album": album_title,
            "album_artist": "Product Artist",
            "artist": "Product Artist",
            "title": "Product Track",
            "year": None,
            "track_number": 1,
        },
        "ignored_repair_keys": [],
        "separate_release_keys": [],
        "duplicate_file_count": 1,
    }


# Owner, 2026-12-01: several files of one track in one folder (same disc, number and title, durations within
# the copy tolerance) are duplicate copies even without a shared track key; beyond the tolerance they are not.
@pytest.mark.parametrize("track_key, copy_duration_shift, is_duplicate", [
    ("product-track", 0, True), ("", 0, True), ("", 3, False),
])
def test_problematic_same_track_files_keep_duplicate_reason_scoped_to_album(track_key, copy_duration_shift, is_duplicate):
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads,
        _problematic_album_summary_payload,
        _problematic_album_detail_payload,
    )

    duplicate = _normal_problematic_product_row()
    duplicate["track_key"] = track_key
    duplicate["duplicate_file_count"] = 2
    second = {**duplicate, "file_private_path": duplicate["file_private_path"].replace("01.flac", "copy.flac"),
              "duration_seconds": duplicate["duration_seconds"] + copy_duration_shift}
    second["file_entry"] = {**duplicate["file_entry"], "path": second["file_private_path"]}
    sibling = _normal_problematic_product_row(album_key="other", album_title="Other")
    sibling.update(album_id=102, track_id=502, track_key="other-track")
    albums = _problematic_album_projection_payloads([duplicate, second, sibling])
    assert len(albums) == 2
    for album, expected in zip(albums, (is_duplicate, False)):
        assert album["has_duplicate_files"] is expected
        for payload in (_problematic_album_summary_payload(album), _problematic_album_detail_payload(album)):
            assert ("Duplicate files" in payload["problem_reasons"]) is expected


def test_problematic_duplicate_count_does_not_leak_between_separated_years():
    from music_app.services.library_browse_postgres import _problematic_album_projection_payloads

    rows = []
    for year in (2001, 2002):
        row = _normal_problematic_product_row()
        row["album_release_year"] = year
        row["duplicate_file_count"] = 2
        row["separate_release_keys"] = ["product artist::product album"]
        row["file_private_path"] = rf"D:\Music\Product Artist\Product Album {year}\01.flac"
        row["file_entry"].update(path=row["file_private_path"], year=str(year))
        rows.append(row)
    albums = _problematic_album_projection_payloads(rows)
    assert len(albums) == 2
    assert all(not album["has_duplicate_files"] for album in albums)


def test_problematic_duplicate_candidate_requires_confirmed_sources():
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads,
        _problematic_album_summary_payload,
    )

    row = _normal_problematic_product_row()
    row["duplicate_candidate"] = True

    album = _problematic_album_projection_payloads([row])[0]
    summary = _problematic_album_summary_payload(album)

    assert summary is not None
    assert "Duplicate files" not in summary["problem_reasons"]


def _healthy_problematic_order_rows(
    track_numbers,
    *,
    disc_numbers=None,
    filename_numbers=None,
    file_track_numbers=None,
):
    track_numbers = list(track_numbers)
    disc_numbers = list(
        [1] * len(track_numbers) if disc_numbers is None else disc_numbers
    )
    filename_numbers = list(
        track_numbers if filename_numbers is None else filename_numbers
    )
    file_track_numbers = list(
        filename_numbers if file_track_numbers is None else file_track_numbers
    )
    rows = []
    for index, (track_number, disc_number, filename_number, file_track_number) in enumerate(
        zip(
            track_numbers,
            disc_numbers,
            filename_numbers,
            file_track_numbers,
            strict=True,
        ),
        start=1,
    ):
        row = _normal_problematic_product_row()
        row.update(
            {
                "album_release_year": 2001,
                "album_cover_path": r"D:\Music\Product Artist\Product Album\cover.jpg",
                "album_metadata": {
                    "album_artist": "Product Artist",
                    "artists": ["Product Artist"],
                    "local_cover_width": 1000,
                    "local_cover_height": 1000,
                },
                "track_id": 500 + index,
                "track_key": f"product-track-{index}",
                "track_title": f"Product Track {index}",
                "disc_number": disc_number,
                "track_number": track_number,
                "file_private_path": (
                    rf"D:\Music\Product Artist\Product Album\{int(filename_number):02d} - "
                    f"Product Track {index}.flac"
                ),
            }
        )
        row["file_entry"] = {
            **row["file_entry"],
            "path": row["file_private_path"],
            "title": row["track_title"],
            "year": "2001",
            "disc_number": disc_number,
            "track_number": file_track_number,
        }
        rows.append(row)
    return rows


@pytest.mark.parametrize(
    ("track_numbers", "expected_reasons"),
    [
        ([3, 4, 5], ["Incomplete track order: Disc 1 missing 1, 2"]),
        ([1, 3, 4], ["Incomplete track order: Disc 1 missing 2"]),
        ([1, 2, 3], []),
    ],
)
def test_problematic_album_reports_incomplete_canonical_track_order(
    track_numbers,
    expected_reasons,
):
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads,
        _problematic_album_reasons,
    )

    album = _problematic_album_projection_payloads(
        _healthy_problematic_order_rows(track_numbers)
    )[0]

    assert _problematic_album_reasons(album) == expected_reasons


def _semantic_problematic_release_rows(
    track_numbers,
    *,
    album_id,
    album_key,
    year=1988,
    separate_release_keys=None,
):
    rows = _healthy_problematic_order_rows(track_numbers)
    for index, row in enumerate(rows, start=1):
        track_number = track_numbers[index - 1]
        row["album_id"] = album_id
        row["album_key"] = album_key
        row["album_title"] = "Studio Records"
        row["album_release_year"] = year
        row["album_cover_path"] = r"D:\Music\Product Artist\Studio Records\cover.jpg"
        row["album_metadata"] = {
            "album_artist": "Product Artist",
            "artists": ["Product Artist"],
            "local_cover_width": 1000,
            "local_cover_height": 1000,
        }
        row["artist_id"] = 77
        row["artist_name"] = "Product Artist"
        row["track_id"] = album_id * 100 + index
        row["track_key"] = f"{album_key}-track-{index}"
        row["track_title"] = f"Studio Track {track_number}"
        row["file_private_path"] = (
            rf"D:\Music\Product Artist\Studio Records\{track_number:02d} - "
            f"Studio Track {track_number}.flac"
        )
        row["file_entry"] = {
            **row["file_entry"],
            "path": row["file_private_path"],
            "album": "Studio Records",
            "album_artist": "Product Artist",
            "artist": "Product Artist",
            "title": row["track_title"],
            "year": str(year),
            "track_number": track_number,
        }
        row["separate_release_keys"] = list(separate_release_keys or [])
    return rows


def test_album_details_preserve_persisted_base_and_year_split_identities(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    base = "product artist::studio records"
    split = f"{base}::year::2014"
    base_rows = _semantic_problematic_release_rows(
        list(range(1, 18)), album_id=501, album_key=base,
        year=2004, separate_release_keys=[base],
    )
    split_rows = _semantic_problematic_release_rows(
        [18], album_id=502, album_key=split,
        year=2014, separate_release_keys=[base],
    )
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection({}),
    )
    loaded = []

    def load_rows(key, **_kwargs):
        loaded.append(key)
        return {base: base_rows, split: split_rows}.get(key, [])

    monkeypatch.setattr(repository, "_load_missing_album_rows", lambda **_kwargs: [])
    monkeypatch.setattr(repository, "_load_album_detail_rows", load_rows)
    monkeypatch.setattr(repository, "_attach_duplicate_sources", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(repository, "_apply_private_album_rating_overlays", lambda *_args, **_kwargs: None)

    for key, album_id, rows in [(base, 501, base_rows), (split, 502, split_rows)]:
        loaded.clear()
        payload = repository.build_album_detail_payload(key)
        assert payload is not None, "every persisted gallery identity must open its own album details"
        assert loaded == [key], "a durable year-suffixed identity must be resolved before legacy fallback"
        assert payload["key"] == key
        assert payload["album_id"] == album_id
        assert payload["track_count_preview"] == len(rows)
        assert {track["path"] for track in payload["track_rows"]} == {
            row["file_private_path"] for row in rows
        }


def test_album_details_keep_legacy_virtual_year_resolution_isolated(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    base = "product artist::studio records"
    older = _semantic_problematic_release_rows(
        [1, 2], album_id=501, album_key=base,
        year=2004, separate_release_keys=[base],
    )
    newer = _semantic_problematic_release_rows(
        [3], album_id=501, album_key=base,
        year=2014, separate_release_keys=[base],
    )
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection({}),
    )
    monkeypatch.setattr(repository, "_load_missing_album_rows", lambda **_kwargs: [])
    monkeypatch.setattr(
        repository,
        "_load_album_detail_rows",
        lambda key, **_kwargs: older + newer if key == base else [],
    )
    monkeypatch.setattr(repository, "_attach_duplicate_sources", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(repository, "_apply_private_album_rating_overlays", lambda *_args, **_kwargs: None)

    payload = repository.build_album_detail_payload(f"{base}::year::2014")
    assert payload is not None
    assert payload["key"] == f"{base}::year::2014"
    assert payload["track_count_preview"] == 1
    assert [track["path"] for track in payload["track_rows"]] == [newer[0]["file_private_path"]]
    assert repository.build_album_detail_payload(f"{base}::year::2015") is None
    assert repository.build_album_detail_payload(base) is None, "an ambiguous virtual base cannot select the first year"


def test_problematic_projection_keeps_explicit_separate_release_years_distinct():
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads,
    )

    separate_release_key = "product artist::studio records"
    rows = [
        *_semantic_problematic_release_rows(
            [1, 2],
            album_id=501,
            album_key="product-artist::studio-records::1988",
            year=1988,
            separate_release_keys=[separate_release_key],
        ),
        *_semantic_problematic_release_rows(
            [1, 2],
            album_id=502,
            album_key="product-artist::studio-records::1992",
            year=1992,
            separate_release_keys=[separate_release_key],
        ),
    ]

    albums = _problematic_album_projection_payloads(rows)

    assert [(album["year"], len(album["tracks"])) for album in albums] == [
        ("1988", 2),
        ("1992", 2),
    ]


def test_problematic_detail_exposes_missing_numbers_and_all_tracks_for_incomplete_order():
    from music_app.services.library_browse_postgres import (
        _problematic_album_detail_payload,
        _problematic_album_projection_payloads,
    )

    album = _problematic_album_projection_payloads(
        _semantic_problematic_release_rows(
            [3, 4, 5],
            album_id=601,
            album_key="product-artist::studio-records",
        )
    )[0]

    detail = _problematic_album_detail_payload(album)

    assert detail is not None
    assert detail["track_order_issues"] == [
        {
            "disc_number": 1,
            "missing_track_numbers": [1, 2],
        }
    ]
    assert detail["problematic_track_paths"] == [
        track["path"] for track in detail["tracks"]
    ]
    assert [row["path"] for row in detail["track_problem_rows"]] == [
        track["path"] for track in detail["tracks"]
    ]
    assert all(
        "Incomplete track order: Disc 1 missing 1, 2" in row["reasons"]
        for row in detail["track_problem_rows"]
    )


def test_problematic_detail_track_preserves_persisted_exception_override_for_tag_editing():
    from music_app.services.library_browse_postgres import (
        _problematic_album_detail_payload,
        _problematic_album_projection_payloads,
        _problematic_files_sql,
    )

    rarity_row = _normal_problematic_product_row(
        album_key="exception-artist::exception-album",
        album_title="Exception Album",
    )
    rarity_row.update({
        "exception_type": "Non-album rarity",
        "exception_override_present": True,
        "track_number": 1,
    })
    rarity_row["file_entry"] = {
        **rarity_row["file_entry"],
        "exception_type": None,
        "track_number": 1,
    }
    sibling_row = {
        **rarity_row,
        "track_id": 2,
        "track_key": "exception-album-track-3",
        "track_title": "Problematic Sibling",
        "track_number": 3,
        "file_private_path": r"D:\Music\Product Artist\Exception Album\03.flac",
        "exception_type": None,
        "exception_override_present": False,
        "file_entry": {
            **rarity_row["file_entry"],
            "path": r"D:\Music\Product Artist\Exception Album\03.flac",
            "title": "Problematic Sibling",
            "track_number": 3,
        },
    }

    albums = _problematic_album_projection_payloads([rarity_row, sibling_row])
    detail = _problematic_album_detail_payload(albums[0])

    assert detail is not None
    tracks_by_path = {track["path"]: track for track in detail["tracks"]}
    assert tracks_by_path[rarity_row["file_private_path"]]["exception_type"] == "Non-album rarity"
    for candidate_summary in (False, True):
        sql = " ".join(
            _problematic_files_sql(candidate_summary=candidate_summary).split()
        )
        assert "library.exception_overrides" in sql
        assert "override_payload ->> 'exception_type' as exception_type" in sql
        assert "as exception_override_present" in sql
    assert [row["path"] for row in detail["track_problem_rows"]] == [
        track["path"] for track in detail["tracks"]
    ]
    assert all(
        "Incomplete track order: Disc 1 missing 1, 2" in row["reasons"]
        for row in detail["track_problem_rows"]
    )


def test_problematic_album_checks_track_order_per_disc():
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads,
        _problematic_album_reasons,
    )

    album = _problematic_album_projection_payloads(
        _healthy_problematic_order_rows(
            [1, 2, 1, 2],
            disc_numbers=[1, 1, 2, 2],
        )
    )[0]

    assert _problematic_album_reasons(album) == []


@pytest.mark.parametrize("missing_cover", [False, True])
def test_spotify_quota_problem_survives_album_projection_with_or_without_cover(missing_cover):
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads, _problematic_album_reasons,
        _problematic_album_summary_payload, _problematic_album_detail_payload,
    )
    rows = _healthy_problematic_order_rows([1, 2])
    for row in rows:
        row["spotify_cover_quota_exceeded"] = True
        if missing_cover:
            row["album_cover_path"] = None
    album = _problematic_album_projection_payloads(rows)[0]
    reasons = _problematic_album_reasons(album)
    assert "Spotify cover search quota exceeded" in reasons
    assert ("Missing cover art" in reasons) is missing_cover
    for payload in (_problematic_album_summary_payload(album), _problematic_album_detail_payload(album)):
        assert "Spotify cover search quota exceeded" in payload["problem_reasons"]


@pytest.mark.parametrize(
    ("filename_numbers", "expected_incomplete_order"),
    [
        ([1, 2, 3], False),
        ([1, 3, 4], True),
    ],
)
def test_problematic_album_uses_leading_filename_number_without_positive_canonical_number(
    filename_numbers,
    expected_incomplete_order,
):
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads,
        _problematic_album_reasons,
    )

    album = _problematic_album_projection_payloads(
        _healthy_problematic_order_rows(
            [None] * len(filename_numbers),
            filename_numbers=filename_numbers,
            file_track_numbers=[None] * len(filename_numbers),
        )
    )[0]

    reasons = _problematic_album_reasons(album)
    assert "Missing track number" in reasons
    incomplete_order_reasons = [
        reason
        for reason in reasons
        if reason.startswith("Incomplete track order:")
    ]
    assert bool(incomplete_order_reasons) is expected_incomplete_order
    if expected_incomplete_order:
        assert incomplete_order_reasons == [
            "Incomplete track order: Disc 1 missing 2"
        ]


def test_problematic_album_prefers_positive_canonical_number_over_filename_number():
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads,
        _problematic_album_reasons,
    )

    album = _problematic_album_projection_payloads(
        _healthy_problematic_order_rows(
            [1, 2, 3],
            filename_numbers=[1, 3, 5],
        )
    )[0]

    assert _problematic_album_reasons(album) == []


def test_problematic_album_reads_dot_delimited_filename_number_when_canonical_is_blank():
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads,
        _problematic_album_reasons,
    )

    rows = _healthy_problematic_order_rows(
        [None, None],
        filename_numbers=[1, 3],
        file_track_numbers=[None, None],
    )
    paths = [
        r"D:\Music\Product Artist\Product Album\01. Открытие.mp3",
        r"D:\Music\Product Artist\Product Album\03. Конвейер.mp3",
    ]
    for row, path in zip(rows, paths, strict=True):
        row["file_private_path"] = path
        row["file_entry"]["path"] = path

    album = _problematic_album_projection_payloads(rows)[0]

    assert set(_problematic_album_reasons(album)) == {
        "Incomplete track order: Disc 1 missing 2",
        "Missing track number",
    }


def test_album_scope_ignore_suppresses_same_label_file_problem():
    from music_app.services.library_browse_postgres import (
        _problem_identity_row_key,
        _problematic_album_detail_payload,
        _problematic_album_projection_payloads,
        _problematic_album_summary_payload,
    )

    row = _healthy_problematic_order_rows([1])[0]
    row["album_release_year"] = None
    row["file_entry"]["year"] = None
    album = _problematic_album_projection_payloads([row])[0]
    album["_ignored_repair_keys"] = {
        _problem_identity_row_key(
            album["album_ref"],
            "Missing year",
            scope="album",
        )
    }

    summary = _problematic_album_summary_payload(album)
    detail = _problematic_album_detail_payload(album)

    assert summary is None
    assert detail is None


def test_final_file_scope_ignore_removes_reason_from_summary_without_hiding_album_scope():
    from music_app.services.library_browse_postgres import (
        _problem_identity_row_key,
        _problematic_album_detail_payload,
        _problematic_album_projection_payloads,
        _problematic_album_summary_payload,
    )

    row = _normal_problematic_product_row()
    row["album_release_year"] = 2001
    row["track_number"] = None
    row["file_entry"]["year"] = "2001"
    row["file_entry"]["track_number"] = None
    album = _problematic_album_projection_payloads([row])[0]
    album["_ignored_repair_keys"] = {
        _problem_identity_row_key(
            row["file_private_path"],
            "Missing track number",
            scope="file",
        )
    }

    summary = _problematic_album_summary_payload(album)
    detail = _problematic_album_detail_payload(album)

    assert summary is not None
    assert summary["problem_reasons"] == ["Missing cover art"]
    assert summary["issue_count"] == 1
    assert "Missing track number" not in summary["problem_reasons"]
    assert detail is not None
    assert detail["problem_reasons"] == ["Missing cover art"]
    assert detail["issue_count"] == 1
    assert [row["reason"] for row in detail["album_problem_rows"]] == [
        "Missing cover art",
    ]
    assert detail["track_problem_rows"] == []


@pytest.mark.parametrize("case", ["complete", "incomplete", "multi_disc", "missing_number", "missing_text", "year_mismatch", "encoding"])
@pytest.mark.parametrize("ignore_scope", [None, "album", "file", "legacy"])
def test_problematic_summary_reason_rows_match_full_repair_rows(case, ignore_scope):
    from music_app.services import library_browse_postgres as browse

    numbers = [1, 3, 4] if case == "incomplete" else [1, 2, 3]
    discs = [1, 2, 2] if case == "multi_disc" else None
    if case == "missing_number":
        numbers = [1, None, 3]
    rows = _healthy_problematic_order_rows(
        numbers, disc_numbers=discs,
        filename_numbers=[1, 2, 3] if case == "missing_number" else None,
    )
    rows[-1]["file_entry"]["year"] = None
    if case == "missing_text":
        rows[0]["file_entry"]["title"] = ""
    elif case == "year_mismatch":
        rows[0]["file_entry"]["year"] = "1999"
    elif case == "encoding":
        rows[0]["file_entry"]["title"] = "Caf\u00c3\u00a9"
    album = browse._problematic_album_projection_payloads(rows)[0]
    path = rows[-1]["file_private_path"]
    if ignore_scope == "legacy":
        album["_ignored_repair_keys"] = {f"{path}::year"}
    elif ignore_scope:
        owner = album["album_ref"] if ignore_scope == "album" else path
        album["_ignored_repair_keys"] = {
            browse._problem_identity_row_key(owner, "Missing year", scope=ignore_scope)
        }
    full_rows = browse._problematic_track_problem_rows(album)
    compact_rows = browse._problematic_track_problem_rows(album, include_repair_metadata=False)
    assert compact_rows == [
        {key: row[key] for key in ("path", "filename", "reasons")}
        for row in full_rows
    ]
    assert browse._problematic_album_summary_payload(album) == browse._problematic_album_summary_payload(
        album, track_problem_rows=full_rows,
    )


@pytest.mark.parametrize(
    ("override", "persisted", "scanned", "expected"),
    [
        (True, None, "Non-album rarity", ""),
        (True, "Non-album rarity", None, "Non-album rarity"),
        (False, "Non-album rarity", None, ""),
        (False, None, "Non-album rarity", "Non-album rarity"),
        (None, None, "Non-album rarity", "Non-album rarity"),
        (None, "Non-album rarity", None, "Non-album rarity"),
    ],
)
def test_problematic_projection_resolves_each_file_exception_once(
    monkeypatch, override, persisted, scanned, expected,
):
    from music_app.services import library_browse_postgres as browse

    rows = _healthy_problematic_order_rows([1, 2, 3])
    for row in rows:
        row["exception_override_present"] = override
        row["exception_type"] = persisted
        row["file_entry"]["exception_type"] = scanned
    original = browse._effective_row_exception_type
    calls = []

    def observed(row):
        calls.append(row["file_private_path"])
        return original(row)

    monkeypatch.setattr(browse, "_effective_row_exception_type", observed)
    album = browse._problematic_album_projection_payloads(rows)[0]
    assert [track["exception_type"] for track in album["tracks"]] == [expected] * 3
    assert [entry["exception_type"] for entry in album["_file_entries"]] == [expected] * 3
    assert calls == [row["file_private_path"] for row in rows]


@pytest.mark.parametrize(
    "path",
    [
        "z/track.flac", r"C:\Music\track.flac", "C:track.flac",
        "z/track.flac/", "z/track.flac/.", "z/..", ".", "/",
        "C:\\", "C:", r"\\server\share", "\\\\server\\share\\",
        r"\\server\share\track.flac", "z/.hidden", "z/track.",
    ],
)
def test_problematic_compact_filenames_preserve_native_paths_and_reason_order(monkeypatch, path):
    from os.path import basename
    from music_app.services import library_browse_postgres as browse

    rows = _healthy_problematic_order_rows([1, 2, 3])
    paths = [path, "a/Other.flac", "m/third.flac"]
    for row, track_path in zip(rows, paths, strict=True):
        row["file_private_path"] = track_path
        row["file_entry"]["path"] = track_path
    rows[0]["file_entry"]["title"] = ""
    rows[1]["file_entry"]["year"] = None
    rows[2]["file_entry"]["artist"] = ""
    album = browse._problematic_album_projection_payloads(rows)[0]
    full = browse._problematic_track_problem_rows(album)
    original_path = browse.Path
    assert all(row["filename"] == original_path(row["path"]).name for row in full)
    path_calls = []

    def observed_path(value):
        path_calls.append(value)
        return original_path(value)

    monkeypatch.setattr(browse, "Path", observed_path)
    compact = browse._problematic_track_problem_rows(album, include_repair_metadata=False)
    assert all(row["filename"] == original_path(row["path"]).name for row in compact)
    assert compact == [{key: row[key] for key in ("path", "filename", "reasons")} for row in full]
    assert path_calls == [value for value in paths if basename(value) in ("", ".")]


def test_problematic_summary_omits_unused_repair_identity_materialization(monkeypatch):
    from music_app.services import library_browse_postgres as browse

    rows = _healthy_problematic_order_rows([1, 2, 3])
    for row in rows:
        row["file_entry"]["year"] = None
    album = browse._problematic_album_projection_payloads(rows)[0]
    calls = []
    original = browse._problem_identity_row_key

    def record_identity(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(browse, "_problem_identity_row_key", record_identity)
    full_rows = browse._problematic_track_problem_rows(album)
    full_count = len(calls)
    calls.clear()
    compact_rows = browse._problematic_track_problem_rows(album, include_repair_metadata=False)
    assert len(calls) == full_count - sum(len(row["reasons"]) for row in full_rows)
    assert all("ignorable_reasons" not in row and "file_type" not in row for row in compact_rows)
    assert all("ignorable_reasons" in row and "file_type" in row for row in full_rows)


def test_problematic_summary_search_text_includes_track_titles_without_heavy_detail_arrays():
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads,
        _problematic_album_summary_payload,
    )

    row = _normal_problematic_product_row(
        album_key="neal-morse::neal-morse-plays-pink-floyd",
        album_title="Neal Morse Plays Pink Floyd",
    )
    row.update({
        "track_title": "Echoes - Live at Morsefest",
        "track_number": None,
    })
    row["file_entry"] = {
        **row["file_entry"],
        "title": "Echoes - Live at Morsefest",
        "track_number": None,
    }

    album = _problematic_album_projection_payloads([row])[0]
    summary = _problematic_album_summary_payload(album)

    assert summary is not None
    assert "Echoes - Live at Morsefest" in summary["search_text"]
    assert summary["track_count"] == 1
    assert summary["track_paths"] == [
        r"D:\Music\Product Artist\Neal Morse Plays Pink Floyd\01.flac",
    ]
    assert "tracks" not in summary
    assert "track_problem_rows" not in summary
    assert "repair_preview_rows" not in summary
    assert "problematic_track_paths" not in summary
    assert album["tracks"][0]["title"] == "Echoes - Live at Morsefest"


def test_problematic_summary_skips_repairs_for_rows_rejected_by_persisted_mojibake_prefilter(
    monkeypatch,
):
    from music_app.services import library_browse_postgres as module

    row = _normal_problematic_product_row()
    row.update(
        {
            "file_entry": None,
            "file_entry_is_object": True,
            "file_album": "Product Album",
            "file_album_artist": "Product Artist",
            "file_artist": "宇多田ヒカル",
            "file_title": "光",
            "file_year": None,
            "file_track_number": 1,
            "file_text_mojibake_candidate": False,
        }
    )

    def unexpected_repair_probe(_entry):
        raise AssertionError(
            "Rows rejected by the persisted mojibake prefilter must not run text repair analysis."
        )

    monkeypatch.setattr(module, "build_text_repairs_for_entry", unexpected_repair_probe)

    album = module._problematic_album_projection_payloads([row])[0]
    summary = module._problematic_album_summary_payload(album)

    assert summary is not None
    assert "Encoding problem" not in summary["problem_reasons"]


def test_problematic_projection_reuses_text_classification_only_within_one_call(monkeypatch):
    from music_app.services import library_browse_postgres as module

    rows = []
    for album_id, album_key, album_title in (
        (101, "first-album", "First Album"),
        (102, "second-album", "Second Album"),
    ):
        row = _normal_problematic_product_row(
            album_key=album_key,
            album_title=album_title,
        )
        row.update(
            {
                "album_id": album_id,
                "track_id": album_id + 500,
                "track_key": f"{album_key}-track",
            }
        )
        rows.append(row)

    calls = []

    def observed_reason(label, value, *, detect_encoding=True):
        calls.append((label, value, detect_encoding))
        return None

    monkeypatch.setattr(module, "_text_problem_reason_fast", observed_reason)

    def classify_projection():
        albums = module._problematic_album_projection_payloads(rows)
        assert len(albums) == 2
        for album in albums:
            module._cached_problematic_text_reason(
                album,
                "Track title",
                "Shared Track",
                detect_encoding=True,
            )
            module._cached_problematic_text_reason(
                album,
                "Track title",
                "Shared Track",
                detect_encoding=False,
            )
            module._cached_problematic_text_reason(
                album,
                "Album",
                "Shared Track",
                detect_encoding=True,
            )

    classify_projection()
    classify_projection()

    expected_calls = {
        ("Track title", "Shared Track", True),
        ("Track title", "Shared Track", False),
        ("Album", "Shared Track", True),
    }
    assert set(calls) == expected_calls
    assert len(calls) == 2 * len(expected_calls)
    assert all(calls.count(expected) == 2 for expected in expected_calls)


class _ProblematicSnapshotConnectionStub:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql, params=None):
        # The read lays the waiting Ignore intents over the loaded rows (none here).
        if _is_missing_album_query(sql) or "library.ignored_repair_intents" in str(sql):
            return _InventoryCursor()
        assert str(sql) in {
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",
            "SET LOCAL work_mem = '16MB'",
            "SET LOCAL jit = off",
        }
        assert not params
        return None


def test_compact_summary_preserves_morse_portnoy_george_separate_release_years_and_first_detail():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    persisted_key = "morse portnoy george::cover to cover"
    release_key = "morse portnoy george::cover to cover"
    full_rows = []
    compact_rows = []
    for index, year in enumerate((2006, 2012), start=1):
        row = _normal_problematic_product_row(
            album_key=persisted_key,
            album_title="Cover to Cover",
        )
        row.update({
            "album_id": 900,
            "artist_name": "Morse Portnoy George",
            "album_metadata": {
                "album_artist": "Morse Portnoy George",
                "artists": ["Morse Portnoy George"],
            },
            "track_id": 9000 + index,
            "track_key": f"cover-{year}",
            "file_private_path": rf"D:\Music\Morse Portnoy George\Cover to Cover\{year}\01.flac",
            "separate_release_keys": [release_key],
        })
        row["file_entry"] = {
            **row["file_entry"],
            "path": row["file_private_path"],
            "album": "Cover to Cover",
            "album_artist": "Morse Portnoy George",
            "artist": "Morse Portnoy George",
            "year": str(year),
        }
        full_rows.append(row)
        compact = {
            key: value
            for key, value in row.items()
            if key not in {"album_metadata", "file_entry"}
        }
        compact.update({
            "album_artist": "Morse Portnoy George",
            "album_artists": '["Morse Portnoy George"]',
            "album_root_provenance": (
                '{"primary_category":"main_library","categories":["main_library"]}'
            ),
            "file_album": "Cover to Cover",
            "file_album_artist": "Morse Portnoy George",
            "file_artist": "Morse Portnoy George",
            "file_title": row["track_title"],
            "file_year": str(year),
            "file_track_number": "1",
        })
        compact_rows.append(compact)

    requested = []
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _ProblematicSnapshotConnectionStub(),
    )

    def load_rows(album_key=None, **_kwargs):
        requested.append(album_key)
        return compact_rows if album_key is None else full_rows

    repository._load_problematic_file_rows = load_rows
    payload = repository._build_problematic_files_payload_uncached()

    assert [item["key"] for item in payload["items"]] == [
        f"{release_key}::year::2006",
        f"{release_key}::year::2012",
    ]
    assert payload["initial_detail"]["key"] == f"{release_key}::year::2006"
    assert payload["initial_detail"]["root_provenance"] == {
        "primary_category": "main_library",
        "categories": ["main_library"],
    }
    assert requested == [None]


def test_compact_problematic_summary_rows_preserve_full_projection_classifier_parity():
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads,
        _problematic_album_summary_payload,
    )

    def healthy_row(key, title, *, artist="Product Artist"):
        row = _normal_problematic_product_row(album_key=key, album_title=title)
        row["album_id"] = abs(hash(key))
        row["album_release_year"] = 2001
        row["album_cover_path"] = rf"D:\Music\{artist}\{title}\cover.jpg"
        row["artist_name"] = artist
        row["album_metadata"] = {
            "album_artist": artist,
            "artists": [artist],
            "local_cover_width": 1000,
            "local_cover_height": 1000,
        }
        row["file_entry"].update({
            "album": title,
            "album_artist": artist,
            "artist": artist,
            "year": "2001",
        })
        return row

    def compact(row):
        metadata = row["album_metadata"]
        file_entry = row["file_entry"]
        result = {key: value for key, value in row.items() if key not in {"album_metadata", "file_entry"}}
        result.update({
            "album_artist": metadata.get("album_artist"),
            "album_artists": metadata.get("artists"),
            "album_is_compilation": metadata.get("is_compilation"),
            "album_local_cover_width": metadata.get("local_cover_width"),
            "album_local_cover_height": metadata.get("local_cover_height"),
            "album_release_date": metadata.get("release_date"),
            "album_edition": metadata.get("edition"),
            "album_rating": metadata.get("album_rating"),
            "file_album": file_entry.get("album"),
            "file_album_artist": file_entry.get("album_artist"),
            "file_artist": file_entry.get("artist"),
            "file_title": file_entry.get("title"),
            "file_year": file_entry.get("year"),
            "file_track_number": file_entry.get("track_number"),
            "file_entry_is_object": isinstance(file_entry, dict),
        })
        return result

    swap_title = "Broken Encoding".encode("utf-16le").decode("utf-16be")
    full_rows = [
        healthy_row("marker", "Broken??Album"),
        healthy_row("dense", "\u00a8\u00a8\u00a8abc"),
        healthy_row("swap", swap_title),
        healthy_row("accented", "Fran\u00e7ois d\u00e9j\u00e0 vu", artist="Beyonc\u00e9"),
        healthy_row("cyrillic", "\u041c\u0443\u0437\u044b\u043a\u0430\u043b\u044c\u043d\u044b\u0439 \u0430\u043b\u044c\u0431\u043e\u043c", artist="\u0410\u0440\u0442\u0438\u0441\u0442"),
        healthy_row("greek", "\u039c\u03bf\u03c5\u03c3\u03b9\u03ba\u03cc \u03ac\u03bb\u03bc\u03c0\u03bf\u03c5\u03bc"),
        healthy_row("kana", "\u30ab\u30bf\u30ab\u30ca"),
        healthy_row("emoji", "Album \U0001f3b8"),
        healthy_row("cjk", "\u76f8\u5bfe\u6027\u7406\u8ad6"),
        healthy_row("missing-track", "Missing Track"),
        healthy_row("duplicate", "Duplicate"),
        healthy_row("ignored", "Ignored"),
        healthy_row("split", "Separate Release"),
        healthy_row("no-scan-entry", "No Scan Entry"),
    ]
    by_key = {row["album_key"]: row for row in full_rows}
    by_key["missing-track"]["track_number"] = None
    by_key["missing-track"]["file_entry"]["track_number"] = None
    by_key["duplicate"]["duplicate_file_count"] = 2
    by_key["ignored"]["track_number"] = None
    by_key["ignored"]["file_entry"]["track_number"] = None
    ignored_path = by_key["ignored"]["file_private_path"]
    by_key["ignored"]["ignored_repair_keys"] = [f"{ignored_path}::track_number"]
    split = by_key["split"]
    split["separate_release_keys"] = ["product artist::separate release"]
    split["file_entry"]["year"] = "2002"
    by_key["no-scan-entry"]["file_entry"] = {}

    def summaries(rows):
        return sorted(
            (
                summary["key"],
                summary["problem_reasons"],
                summary["has_encoding_repairs"],
                summary["track_paths"],
            )
            for album in _problematic_album_projection_payloads(rows)
            if (summary := _problematic_album_summary_payload(album)) is not None
        )

    assert summaries([compact(row) for row in full_rows]) == summaries(full_rows)


def test_problematic_files_summary_embeds_only_the_first_sorted_album_detail():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    zulu_row = _normal_problematic_product_row(
        album_key="z-album",
        album_title="Zulu Album",
    )
    alpha_row = _normal_problematic_product_row(
        album_key="a-album",
        album_title="Alpha Album",
    )
    alpha_row["album_id"] = 102
    alpha_row["track_id"] = 502
    alpha_row["track_key"] = "alpha-track"
    alpha_row["album_metadata"]["cover_revision"] = "alpha-cover-revision"
    alpha_row["album_metadata"]["root_provenance"] = {
        "primary_category": "new_arrivals",
    }
    loaded_rows = [zulu_row, alpha_row]
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _ProblematicSnapshotConnectionStub(),
    )
    requested_album_keys = []

    def load_rows(album_key=None, **_kwargs):
        requested_album_keys.append(album_key)
        return loaded_rows

    repository._load_problematic_file_rows = load_rows

    payload = repository._build_problematic_files_payload_uncached()

    assert [item["key"] for item in payload["items"]] == ["a-album", "z-album"]
    assert requested_album_keys == [None]
    first_summary, remaining_summary = payload["items"]
    initial_detail = payload["initial_detail"]
    assert first_summary["key"] == initial_detail["key"] == "a-album"
    assert first_summary["detail_loaded"] is False
    assert "track_problem_rows" not in first_summary
    assert "repair_preview_rows" not in first_summary
    assert "problematic_track_paths" not in first_summary
    assert initial_detail["detail_loaded"] is True
    assert initial_detail["cover_revision"] == "alpha-cover-revision"
    assert initial_detail["root_provenance"] == {
        "primary_category": "new_arrivals",
    }
    assert initial_detail["track_problem_rows"][0]["filename"] == "01.flac"
    assert initial_detail["problematic_track_paths"] == [
        r"D:\Music\Product Artist\Alpha Album\01.flac"
    ]
    assert remaining_summary["detail_loaded"] is False
    assert "track_problem_rows" not in remaining_summary
    assert "repair_preview_rows" not in remaining_summary
    assert "problematic_track_paths" not in remaining_summary


def test_problematic_full_payload_materializes_duplicate_sources_only_for_initial_detail(monkeypatch):
    from music_app.services import library as library_module
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    def duplicate_rows(album_key, album_title, album_id, track_id, track_key):
        base = _normal_problematic_product_row(
            album_key=album_key,
            album_title=album_title,
        )
        base.update({
            "album_id": album_id,
            "album_release_year": 2001,
            "track_id": track_id,
            "track_key": track_key,
            "duplicate_file_count": 2,
        })
        rows = []
        for copy_name in ("Copy A", "Copy B"):
            path = rf"D:\Music\Product Artist\{album_title} {copy_name}\01.flac"
            rows.append({
                **base,
                "file_private_path": path,
                "file_entry": {
                    **base["file_entry"],
                    "path": path,
                    "year": "2001",
                },
            })
        return rows

    loaded_rows = [
        *duplicate_rows("z-album", "Zulu Album", 101, 501, "zulu-track"),
        *duplicate_rows("a-album", "Alpha Album", 102, 502, "alpha-track"),
    ]
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _ProblematicSnapshotConnectionStub(),
    )
    repository._load_problematic_file_rows = lambda **_kwargs: loaded_rows
    built_folders = []
    real_builder = library_module._build_album_duplicate_source_payload

    def track_builder(**kwargs):
        built_folders.append(kwargs["folder_path"])
        return real_builder(**kwargs)

    monkeypatch.setattr(library_module, "_build_album_duplicate_source_payload", track_builder)

    payload = repository._build_problematic_files_payload_uncached()

    assert [item["key"] for item in payload["items"]] == ["a-album", "z-album"]
    assert all("Duplicate files" in item["problem_reasons"] for item in payload["items"])
    assert payload["initial_detail"]["key"] == "a-album"
    assert len(payload["initial_detail"]["duplicate_sources"]) == 2
    assert sorted(built_folders) == [
        r"D:\Music\Product Artist\Alpha Album Copy A",
        r"D:\Music\Product Artist\Alpha Album Copy B",
    ]


def test_problematic_files_bounded_filter_metadata_lists_only_present_reasons():
    """Owner decision (2026-11-16): a problem type no listed album has is never offered."""
    from music_app.services import library_browse_postgres as browse

    assert browse._problematic_filter_reason_types([]) == []
    assert browse._problematic_filter_reason_types([
        {"problem_reasons": ["Missing year", "Incomplete track order: Disc 1 missing 2"]},
        {"problem_reasons": ["Missing year"]},
    ]) == ["Incomplete track order", "Missing year"]


def test_problematic_missing_compact_candidates_aggregate_all_files_before_reportability():
    from music_app.services import library_browse_postgres as browse

    sql = " ".join(browse._missing_album_order_sql().lower().split())
    full_sql = " ".join(browse._missing_albums_sql().lower().split())

    assert "exception_overrides" in sql
    assert "stale_album_candidates as materialized" in sql
    assert "from stale_album_candidates join library.local_albums" in sql
    assert "having bool_and(files.scan_cache_stale)" in sql
    # Owner 2026-11-18: New Arrivals albums are reported missing like every other source.
    assert "new_arrivals" not in sql and "new_arrivals" not in full_sql
    assert "and bool_or(lower(btrim(coalesce(" in sql
    assert "not in ('interview', 'non-album rarity', 'non album rarity', 'custom collection')" in sql
    assert "order by case when overrides.track_key" in sql
    assert "overrides.updated_at desc, overrides.id desc limit 1" in sql
    assert "order by case when overrides.track_key" in full_sql
    assert "overrides.updated_at desc, overrides.id desc limit 1" in full_sql


def test_problematic_active_header_discovery_is_bounded_before_mapping():
    from music_app.services import library_browse_postgres as browse

    sql = " ".join(browse._problematic_files_sql(
        candidate_summary=True,
        candidate_ids_page=True,
    ).lower().split())

    assert "candidate_album_ids as" in sql
    assert "library.local_albums.id = any(" in sql
    assert "order by" in sql
    assert sql.endswith("limit %(limit)s::integer;")
    candidate_cte = sql.split("candidate_album_ids as (", 1)[1].split(
        "select library.local_albums.id as album_id", 1
    )[0]
    # Thirteen bounded sources, each with three sort keys: CUE problem albums are one of them, a file found
    # under another path is another (2026-12-08), an album in two or more folders another, and the copies the
    # stored duplicate results hold another.
    assert candidate_cte.count("limit %(limit)s::integer") == 13
    assert candidate_cte.count("join library.local_albums candidate_album") == 13
    assert "from library.album_duplicate_results results" in candidate_cte
    assert "(select album_id from cue_problem_album_ids) candidate_source" in candidate_cte
    assert "select active_candidate_ids.album_id from active_candidate_ids union" not in candidate_cte
    assert candidate_cte.count('collate "und-x-icu")') == 39
    assert (
        'lower(coalesce(candidate_album.title, \'\') collate "und-x-icu") collate "c"'
        in candidate_cte
    )
    assert (
        "lower(coalesce(nullif(candidate_album.metadata ->> 'album_artist', ''), "
        'candidate_artist.name, \'\') collate "und-x-icu") collate "c"'
        in candidate_cte
    )
    assert (
        'lower(coalesce(candidate_album.album_key, \'\') collate "und-x-icu") collate "c"'
        in candidate_cte
    )


def test_problematic_candidate_source_union_cutoff_uses_fixed_unicode_lowering():
    from music_app.services import library_browse_postgres as browse

    sql = " ".join(browse._problematic_files_sql(
        candidate_summary=True,
        candidate_ids_page=True,
    ).lower().split())
    final_cutoff = sql.rsplit("select library.local_albums.id as album_id", 1)[1]

    assert 'array(select album_id from candidate_album_ids)' in final_cutoff
    assert (
        'lower(coalesce(library.local_albums.title, \'\') collate "und-x-icu") collate "c"'
        in final_cutoff
    )
    assert (
        "lower(coalesce(nullif(library.local_albums.metadata ->> 'album_artist', ''), "
        'library.local_artists.name, \'\') collate "und-x-icu") collate "c"'
        in final_cutoff
    )
    assert (
        'lower(coalesce(library.local_albums.album_key, \'\') collate "und-x-icu") collate "c"'
        in final_cutoff
    )
    assert final_cutoff.endswith('limit %(limit)s::integer;')


def test_problematic_search_hydrates_selected_albums_with_index_scans():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    class EmptyCursor:
        def fetchall(self):
            return []

    class RecordingConnection:
        def __init__(self):
            self.commands = []

        def execute(self, sql, params=None):
            self.commands.append((str(sql), params))
            return EmptyCursor()

    repository = PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
    })
    connection = RecordingConnection()

    repository._load_problematic_file_rows(connection=connection, album_ids=[101, 102])

    assert connection.commands[0] == ("SET LOCAL enable_seqscan = off", None)


@pytest.mark.parametrize("scope", ["album ids", "loose group key"])
def test_problematic_album_reads_end_their_seqscan_setting_with_the_read(scope):
    """Review M3: sequential scans are off for the selected albums' reads only. The SET LOCAL otherwise held
    to the end of the transaction, so the detail request's later reads (missing albums, aliases, mixed
    folders) were planned without sequential scans too."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    class Connection:
        def __init__(self):
            self.commands = []

        def execute(self, sql, params=None):
            self.commands.append(" ".join(str(sql).split()))
            return self

        def fetchall(self):
            return []

        def fetchone(self):
            return None

    repository = PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
    })
    repository._load_problematic_loose_file_rows = lambda **_options: []
    connection = Connection()

    from music_app.services.library_browse_postgres import _problematic_loose_group_key

    repository._load_problematic_file_rows(connection=connection, **(
        {"album_ids": [101, 102]} if scope == "album ids" else {"album_key": _problematic_loose_group_key("group")}
    ))

    assert connection.commands[0] == "SET LOCAL enable_seqscan = off"
    assert connection.commands[-1] == "SET LOCAL enable_seqscan TO DEFAULT"
    assert connection.commands.count("SET LOCAL enable_seqscan TO DEFAULT") == 1

    # The Problematic Files page overlay's approved statement budget has no room for the reset.
    connection.commands.clear()
    repository._load_problematic_file_rows(connection=connection, album_ids=[101], leave_seqscan_off=True)
    assert connection.commands[0] == "SET LOCAL enable_seqscan = off"
    assert "SET LOCAL enable_seqscan TO DEFAULT" not in connection.commands


def test_a_loose_group_the_index_does_not_list_never_reads_the_whole_library(monkeypatch):
    """Review M4: while the problematic index can be read, it alone answers a loose-track group's detail. A
    group it does not list (resolved since the page was shown) has no detail; it never falls back to reading
    every loose group's header in the library."""
    from music_app.services import library_browse_postgres as browse, problematic_index

    repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
    })
    key = browse._problematic_loose_group_key("root-1\x01Artist/Loose")
    indexed = {}
    monkeypatch.setattr(problematic_index, "refresh", lambda _repository: True)
    monkeypatch.setattr(problematic_index, "indexed_loose_group_detail",
                        lambda _repository, item_key: indexed.get(item_key), raising=False)
    monkeypatch.setattr(repository, "_browse_connection_context",
                        lambda: pytest.fail("a resolved loose group read beyond the index"))

    assert repository.build_problematic_file_detail_payload(key) is None
    indexed[key] = {"key": key, "detail_loaded": True}
    assert repository.build_problematic_file_detail_payload(key) == indexed[key]


def test_problematic_search_does_not_match_problem_reason_text():
    from music_app.services.library_browse_postgres import (
        _problematic_summary_matches_query,
    )

    assert not _problematic_summary_matches_query(
        {
            "name": "( )",
            "album_artist": "Sigur Rós",
            "problem_reasons": ["Poor art quality"],
        },
        "art",
    )


def test_problematic_summary_searches_only_tracks_shown_as_problematic():
    from music_app.services.library_browse_postgres import (
        _problematic_album_summary_payload,
    )

    summary = _problematic_album_summary_payload(
        {
            "key": "album",
            "name": "Album",
            "album_artist": "Artist",
            "tracks": [
                {"path": "/clean.flac", "title": "Hidden Art Match"},
                {"path": "/problem.flac", "title": "Visible Problem Track"},
            ],
        },
        album_scope_reasons=[],
        track_problem_rows=[
            {
                "path": "/problem.flac",
                "filename": "problem.flac",
                "reasons": ["Missing track number"],
            }
        ],
    )

    assert summary is not None
    assert summary["search_text"] == "Visible Problem Track"


def test_opened_rules_are_rebuilt_after_a_library_change_instead_of_on_the_next_click(monkeypatch):
    """Settings > Rules took ~2 s on the shared library: every watcher change left it cold."""
    from music_app.services import library_browse_postgres as browse

    database_url = "postgresql://album_haven_app@localhost/rules-rewarm"
    cache_key = (database_url, "rules")
    timers, prewarmed = [], []

    class RecordingTimer:
        def __init__(self, delay, function, args):
            timers.append((function, args))
            self.daemon = False

        def start(self):
            pass

    monkeypatch.setattr(browse, "Timer", RecordingTimer)
    monkeypatch.setattr(browse.PostgresLibraryBrowseRepository, "queue_utility_projection_prewarm",
                        lambda self, kind: prewarmed.append(kind))
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": database_url})
    repository._allow_background_prewarm = True
    monkeypatch.setattr(repository, "_load_utility_rules_rows", lambda: [])
    try:
        repository.build_utility_rules_payload()
        browse.invalidate_postgres_utility_projection_cache(database_url=database_url, kinds=["rules"])
        assert cache_key not in browse._UTILITY_PROJECTION_CACHE
        assert len(timers) == 1
        timers[0][0](*timers[0][1])
        assert prewarmed == ["rules"]
    finally:
        for registry in (browse._UTILITY_PROJECTION_CACHE, browse._UTILITY_PROJECTION_REWARM,
                         browse._UTILITY_PROJECTION_GENERATIONS):
            registry.pop(cache_key, None)
        browse._UTILITY_PROJECTION_REWARM_PENDING.discard(cache_key)


def test_problematic_files_search_requires_a_query():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"})
    with pytest.raises(ValueError):
        repository.build_problematic_files_search("   ")


def test_problematic_files_summary_and_initial_detail_share_one_repeatable_read_snapshot():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    database_rows = [_normal_problematic_product_row()]
    connections = []

    class FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return list(self._rows)

    class SnapshotConnection:
        def __init__(self):
            self.snapshot_rows = list(database_rows)
            self.commands = []

        def __enter__(self):
            connections.append(self)
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            self.commands.append((str(sql), dict(params or {})))
            if str(sql).startswith("SET"):
                return FakeCursor([])
            if "mojibake_candidate_pattern" in (params or {}):
                database_rows.clear()
            return FakeCursor(self.snapshot_rows)

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/snapshot"},
        connect=lambda _database_url: SnapshotConnection(),
    )
    repository._load_problematic_loose_file_rows = lambda **_options: []

    payload = repository.build_problematic_files_payload()

    assert len(connections) == 1
    assert connections[0].commands[0][0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    assert connections[0].commands[1][0] == "SET LOCAL work_mem = '16MB'"
    assert connections[0].commands[2][0] == "SET LOCAL jit = off"
    assert payload["items"][0]["key"] == payload["initial_detail"]["key"] == "product-album"
    assert database_rows == []


def test_problematic_album_projection_keeps_null_track_numbers_last():
    from music_app.services.library_browse_postgres import _problematic_album_projection_payloads

    numbered_track = _normal_problematic_product_row()
    numbered_track["track_key"] = "numbered-track"
    numbered_track["track_title"] = "Numbered Track"
    numbered_track["track_number"] = 2
    numbered_track["file_private_path"] = r"D:\Music\Product Artist\Product Album\02.flac"
    numbered_track["file_entry"] = {
        **numbered_track["file_entry"],
        "path": numbered_track["file_private_path"],
        "title": numbered_track["track_title"],
        "track_number": 2,
    }
    null_track_number = _normal_problematic_product_row()
    null_track_number["track_key"] = "null-track-number"
    null_track_number["track_title"] = "Alphabetically First But Unnumbered"
    null_track_number["track_number"] = None
    null_track_number["file_private_path"] = r"D:\Music\Product Artist\Product Album\unknown-track.flac"
    null_track_number["file_entry"] = {
        **null_track_number["file_entry"],
        "path": null_track_number["file_private_path"],
        "title": null_track_number["track_title"],
        "track_number": None,
    }
    null_disc_number = _normal_problematic_product_row()
    null_disc_number["track_key"] = "null-disc-number"
    null_disc_number["track_title"] = "Unnumbered Disc"
    null_disc_number["disc_number"] = None
    null_disc_number["track_number"] = 1
    null_disc_number["file_private_path"] = r"D:\Music\Product Artist\Product Album\unknown-disc.flac"
    null_disc_number["file_entry"] = {
        **null_disc_number["file_entry"],
        "path": null_disc_number["file_private_path"],
        "title": null_disc_number["track_title"],
        "disc_number": None,
        "track_number": 1,
    }

    albums = _problematic_album_projection_payloads([
        null_disc_number,
        null_track_number,
        numbered_track,
    ])

    assert [track["key"] for track in albums[0]["tracks"]] == [
        "numbered-track",
        "null-track-number",
        "null-disc-number",
    ]


def test_postgres_library_browse_ignores_e2e_seed_env_and_queries_product_tables(monkeypatch):
    from music_app.services import library_browse_postgres as module
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    with module._UTILITY_PROJECTION_CACHE_LOCK:
        module._UTILITY_PROJECTION_CACHE.clear()
        module._UTILITY_PROJECTION_PREWARM_INFLIGHT.clear()
    monkeypatch.setenv("ALBUM_HAVEN_E2E_PROBLEMATIC_SEED_KEY", "problematic-files-small")
    executed: list[tuple[str, dict[str, object]]] = []

    class FakeCursor:
        def fetchall(self):
            return [_normal_problematic_product_row()]

    class FakeConnection:
        info = type("Info", (), {"server_version": 180000})()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            if _is_missing_album_query(sql):
                return _InventoryCursor()
            if "to_regprocedure" in str(sql):
                return _InventoryCursor(row={"available": True})
            executed.append((str(sql), dict(params or {})))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    # Loose-track groups have their own query; this product row is an album row.
    repository._load_problematic_loose_file_rows = lambda **_options: []
    payload = repository.build_problematic_files_payload()
    detail_payload = repository.build_problematic_file_detail_payload("product-album")

    assert payload["count"] == 1
    assert payload["items"][0]["key"] == "product-album"
    assert payload["persistence_backend"] == "postgres"
    assert detail_payload is not None
    assert detail_payload["key"] == "product-album"
    assert detail_payload["detail_loaded"] is True
    # Each album read also reads the pending ignored-repair intents laid over its rows (deadlock part 3).
    pending_reads = [sql for sql, _params in executed if "library.ignored_repair_intents" in sql]
    assert len(pending_reads) == 2
    executed[:] = [entry for entry in executed if "library.ignored_repair_intents" not in entry[0]]
    # The detail's album MusicBrainz artist rides its keyed album read (e6afb7ee4), not a statement of its own.
    musicbrainz_reads = [entry for entry in executed if "identity.artist_mbid" in entry[0]]
    assert [params for _sql, params in musicbrainz_reads] == [{"album_ids": [101]}]
    assert "albums.id = any(%(album_ids)s::bigint[])" in musicbrainz_reads[0][0]
    assert len(executed) == 8
    assert all(
        "library.local_track_files" in sql
        for sql, _params in executed
        if not sql.startswith("SET")
    )
    assert all("e2e_problematic_file_fixture_seeds" not in sql for sql, _params in executed)
    assert executed[0][0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    assert executed[1][0] == "SET LOCAL work_mem = '16MB'"
    assert executed[2][0] == "SET LOCAL jit = off"
    assert executed[3][1]["mojibake_candidate_pattern"]
    # The album-scoped detail reads keep the planner on their indexes (754510f36), and only those reads.
    assert executed[4][0] == "SET LOCAL enable_seqscan = off"
    assert executed[-1][0] == "SET LOCAL enable_seqscan TO DEFAULT"
    assert any(
        "requested_albums as materialized" in sql
        and "candidate_album_ids" in sql
        and params == {"album_keys": ["product-album"]}
        for sql, params in executed
    )
    assert any(
        "albums.id = any(%(album_ids)s::bigint[])" in sql
        and params == {"album_ids": [101]}
        for sql, params in executed
    )


class _NoPendingIntentsCursor:
    def fetchall(self):
        return []


def test_postgres_library_browse_builds_utility_rules_projection_from_rows():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    executed: list[object] = []

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "album_id": 101,
                    "album_key": "ignored-album",
                    "album_title": "Ignored Album",
                    "album_release_year": 1999,
                    "album_cover_path": "covers/ignored.jpg",
                    "album_metadata": {
                        "album_artist": "Canonical Artist",
                        "artists": ["Canonical Artist"],
                        "edition": "Deluxe",
                    },
                    "ignored_version_key": "ignored-album",
                    "ignored_repair_key": r"D:\Music\Artist\Album\01.flac::album_artist",
                    "file_private_path": r"D:\Music\Artist\Album\01.flac",
                    "file_entry": {
                        "path": r"D:\Music\Artist\Album\01.flac",
                        "album": "Problem Album",
                        "album_artist": "Problem Alias",
                        "artist": "Problem Alias",
                        "title": "Problem Track",
                        "year": "2001",
                    },
                    "alias_to_canonical": {"Problem Alias": "Canonical Artist"},
                },
                {
                    "album_id": 101,
                    "album_key": "ignored-album",
                    "album_title": "Ignored Album",
                    "album_release_year": 1999,
                    "album_cover_path": "covers/ignored.jpg",
                    "album_metadata": {"album_artist": "Canonical Artist"},
                    "ignored_version_key": None,
                    "ignored_repair_key": (
                        "ignored-album::problem-album::missing-cover-art"
                    ),
                    "file_private_path": r"D:\Music\Artist\Album\01.flac",
                    "file_entry": {
                        "path": r"D:\Music\Artist\Album\01.flac",
                        "album": "Problem Album",
                        "album_artist": "Problem Alias",
                        "artist": "Problem Alias",
                        "title": "Problem Track",
                        "year": "2001",
                    },
                    "alias_to_canonical": {"Problem Alias": "Canonical Artist"},
                },
                {
                    "album_id": 101,
                    "album_key": "ignored-album",
                    "album_title": "Ignored Album",
                    "album_release_year": 1999,
                    "album_cover_path": "covers/ignored.jpg",
                    "album_metadata": {"album_artist": "Canonical Artist"},
                    "ignored_version_key": None,
                    "ignored_repair_key": (
                        r"D:\Music\Artist\Album\02.flac::problem-file::missing-year"
                    ),
                    "file_private_path": r"D:\Music\Artist\Album\02.flac",
                    "file_entry": {
                        "path": r"D:\Music\Artist\Album\02.flac",
                        "album": "Problem Album",
                        "album_artist": "Problem Alias",
                        "artist": "Problem Alias",
                        "title": "Second Problem Track",
                        "year": "",
                    },
                    "alias_to_canonical": {"Problem Alias": "Canonical Artist"},
                },
                {
                    "album_id": 202,
                    "album_key": "base::year::2026",
                    "album_title": "Delimiter Album",
                    "album_release_year": 2026,
                    "album_cover_path": "covers/delimiter.jpg",
                    "album_metadata": {"album_artist": "Delimiter Artist"},
                    "ignored_version_key": None,
                    "ignored_repair_key": (
                        "base::year::2026::problem-album::missing-cover-art"
                    ),
                    "file_private_path": None,
                    "file_entry": {
                        "album": "Delimiter Album",
                        "album_artist": "Delimiter Artist",
                    },
                    "alias_to_canonical": {},
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            if "library.ignored_repair_intents" in sql:
                # No Ignore is pending (deadlock part 3's intents, read first).
                return _NoPendingIntentsCursor()
            executed.append(sql)
            executed.append(dict(params or {}))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_utility_rules_payload()

    assert payload["ok"] is True
    assert payload["ignored_version_keys"] == ["ignored-album"]
    assert payload["persistence_backend"] == "postgres"
    assert payload["persistence_seam"] == "library_browse"
    assert payload["view_data_source"] == "postgres_library_browse"
    version_rule, problem_rule = payload["rules"]
    assert version_rule["key"] == "version-exceptions"
    assert version_rule["count"] == 1
    assert version_rule["albums"][0]["key"] == "ignored-album"
    assert version_rule["albums"][0]["name"] == "Ignored Album"
    assert version_rule["albums"][0]["album_artist"] == "Canonical Artist"
    assert version_rule["albums"][0]["edition"] == "Deluxe"
    assert problem_rule["key"] == "problem-ignores"
    assert problem_rule["title"] == "Problem exclusions"
    assert problem_rule["description"] == "Album or file problems excluded from Problematic Files."
    assert problem_rule["count"] == 4
    assert len(problem_rule["album_items"]) == 2
    assert len(problem_rule["file_items"]) == 2
    assert problem_rule["count"] == len(problem_rule["album_items"]) + len(problem_rule["file_items"])

    album_items = {item["row_key"]: item for item in problem_rule["album_items"]}
    album_item = album_items["ignored-album::problem-album::missing-cover-art"]
    assert album_item["row_key"] == "ignored-album::problem-album::missing-cover-art"
    assert album_item["album"] == "Problem Album"
    assert album_item["problem_reason"] == "Missing cover art"
    delimiter_key = "base::year::2026::problem-album::missing-cover-art"
    delimiter_item = album_items[delimiter_key]
    assert delimiter_item["scope"] == "album"
    assert delimiter_item["album"] == "Delimiter Album"
    assert delimiter_item["problem_reason"] == "Missing cover art"
    assert delimiter_item["row_key"] == delimiter_key
    assert delimiter_item["path"] == ""

    file_items = {item["row_key"]: item for item in problem_rule["file_items"]}
    legacy_key = r"D:\Music\Artist\Album\01.flac::album_artist"
    file_key = r"D:\Music\Artist\Album\02.flac::problem-file::missing-year"
    assert file_items[legacy_key]["problem_reason"] == "Artist name variant differs from canonical"
    assert file_items[file_key]["filename"] == "02.flac"
    assert file_items[file_key]["album"] == "Problem Album"
    assert file_items[file_key]["problem_reason"] == "Missing year"
    assert {item["row_key"] for item in problem_rule["items"]} == {
        album_item["row_key"],
        delimiter_key,
        legacy_key,
        file_key,
    }

    sql = str(executed[0])
    assert "library.ignored_versions" in sql
    assert "library.ignored_repairs" in sql
    assert "library.local_albums" in sql
    assert "library.local_track_files" in sql
    assert "scan_cache,file_entry" in sql
    assert "::problem-album::" in sql
    assert "split_part(library.ignored_repairs.repair_key, '::', 2)" not in sql
    assert "split_part(library.ignored_repairs.repair_key, '::', 1)" not in sql
    assert any(
        delimiter_aware_parser in sql
        for delimiter_aware_parser in ("regexp_match(", "regexp_replace(", "substring(", "reverse(")
    ), "album exclusion SQL must identify the problem-album suffix from the right"


def test_known_problem_reason_identity_does_not_encode_unused_fallback(monkeypatch):
    from music_app.services import library_browse_postgres as module

    def reject_encoding(_reason):
        raise AssertionError("Known reason identities must not encode an unused fallback.")

    monkeypatch.setattr(module, "_encoded_problem_reason_identity", reject_encoding)
    for reason, code in module._PROBLEM_REASON_IDENTITY_CODES.items():
        assert module._problem_reason_identity_code(f"  {reason}  ") == code


def test_unknown_problem_reason_identity_encodes_normalized_reason_once(monkeypatch):
    from music_app.services import library_browse_postgres as module

    reason = "Unexpected embedded cuesheet marker"
    original = module._encoded_problem_reason_identity
    expected = original(reason)
    calls = []

    def record_encoding(value):
        calls.append(value)
        return original(value)

    monkeypatch.setattr(module, "_encoded_problem_reason_identity", record_encoding)
    assert module._problem_reason_identity_code(f"  {reason}  ") == expected
    assert module._decoded_problem_reason_identity(expected) == reason
    assert calls == [reason]


@pytest.mark.parametrize("scope", ["album", "file"])
def test_empty_problem_ignore_set_does_not_build_identity(monkeypatch, scope):
    from music_app.services import library_browse_postgres as module

    def reject_identity(*_args, **_kwargs):
        raise AssertionError("An empty ignore set cannot contain any reason identity.")

    monkeypatch.setattr(module, "_problem_identity_row_key", reject_identity)
    assert module._problem_reason_is_ignored(
        set(), "fixture-track.flac", "Missing year", scope=scope, legacy_field="year"
    ) is False


@pytest.mark.parametrize("scope", ["album", "file"])
@pytest.mark.parametrize("reason", ["Missing year", "Unexpected embedded cuesheet marker"])
def test_nonempty_problem_ignore_set_preserves_exact_and_legacy_matching(scope, reason):
    from music_app.services import library_browse_postgres as module

    path = "fixture-track.flac"
    identity = module._problem_identity_row_key(path, reason, scope=scope)
    assert module._problem_reason_is_ignored({identity}, path, reason, scope=scope)
    assert module._problem_reason_is_ignored(
        {f"{path}::year"}, path, reason, scope=scope, legacy_field="year"
    )
    assert not module._problem_reason_is_ignored(
        {f"{path}::year"}, path, reason, scope=scope
    )
    assert not module._problem_reason_is_ignored(
        {identity}, "different-track.flac", reason, scope=scope, legacy_field="year"
    )


def test_problem_exclusion_identity_round_trips_exact_visible_reasons_into_rules():
    from music_app.services import library_browse_postgres as module

    path = r"D:\Music\Artist\Album\03 Third.flac"
    visible_reasons = (
        "Incomplete track order: Disc 1 missing 2, 4",
        "Unexpected embedded cuesheet marker",
    )
    row_keys: list[str] = []

    for reason in visible_reasons:
        row_key = module._problem_identity_row_key(path, reason, scope="file")
        repeated_row_key = module._problem_identity_row_key(path, reason, scope="file")
        rules_item = module._utility_problem_ignore_payload(
            {
                "ignored_repair_key": row_key,
                "file_private_path": path,
                "file_entry": {
                    "path": path,
                    "album": "Exact Reason Album",
                    "album_artist": "Exact Reason Artist",
                    "title": "Third",
                },
                "alias_to_canonical": {},
            }
        )

        assert repeated_row_key == row_key
        assert rules_item["row_key"] == row_key
        assert rules_item["scope"] == "file"
        assert rules_item["path"] == path
        assert rules_item["problem_reason"] == reason
        row_keys.append(row_key)

    assert row_keys[0] != row_keys[1]
    assert module._problem_identity_row_key(
        path,
        "Another unknown visible reason",
        scope="file",
    ) not in row_keys


def test_targeted_problem_ignore_projection_returns_full_canonical_item_with_durable_owner():
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.services.problem_exclusions import ProblemExclusionItem

    durable_album_key = "product artist::studio records"
    projected_identity = f"{durable_album_key}::year::1988"
    row_key = f"{projected_identity}::problem-album::undecoded-characters"
    track_path = "C:/Music/Product Artist/Studio Records/01.flac"
    executed: list[tuple[str, dict[str, object]]] = []

    class FakeCursor:
        def fetchall(self):
            return [{
                "row_kind": "problem_ignore",
                "album_id": 701,
                "album_key": durable_album_key,
                "album_title": "?",
                "album_release_year": 1988,
                "album_cover_path": None,
                "album_metadata": {"album_artist": "Product Artist"},
                "artist_name": "Product Artist",
                "ignored_version_key": None,
                "ignored_repair_key": row_key,
                "file_private_path": None,
                "file_entry": None,
                "alias_to_canonical": {},
                "legacy_repair_keys": [f"{track_path}::album"],
            }]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            executed.append((str(sql), dict(params or {})))
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    items = repository.resolve_problem_exclusion_items((
        ProblemExclusionItem(
            row_key=row_key,
            scope="album",
            album_key=durable_album_key,
        ),
    ))

    assert items == [{
        "row_key": row_key,
        "scope": "album",
        "path": "",
        "filename": "",
        "field": "problem-album",
        "album": "?",
        "artist": "Product Artist",
        "year": "1988",
        "problem_reason": "Undecoded characters",
        "album_group_key": "Product Artist :: ?",
        "target_missing": False,
        "missing_name": "",
        "album_key": durable_album_key,
        "legacy_row_keys": [f"{track_path}::album"],
    }]
    assert len(executed) == 1
    sql, params = executed[0]
    normalized_sql = " ".join(sql.split()).lower()
    assert "library.local_albums" in normalized_sql
    assert "library.ignored_versions" not in normalized_sql
    assert "library.ignored_repairs.repair_key = any" not in normalized_sql
    assert "album_key = any(%(album_keys)s::text[])" in normalized_sql
    assert params == {"album_keys": [durable_album_key], "file_paths": []}


@pytest.mark.parametrize('scope', ['file', 'album'])
def test_structured_encoding_exclusion_suppresses_generated_suggestion(scope):
    from music_app.services.library_browse_postgres import (
        _problem_identity_row_key,
        _problematic_album_detail_payload,
        _problematic_album_projection_payloads,
    )

    row = _healthy_problematic_order_rows([1])[0]
    row['file_entry']['artist'] = 'JosÃ©'
    row['album_cover_path'] = None
    album = _problematic_album_projection_payloads([row])[0]
    initial = _problematic_album_detail_payload(album)
    assert initial is not None
    proposal = next(item for item in initial['suggested_edits'] if item['field'] == 'artist')
    target = proposal['path'] if scope == 'file' else album['album_ref']
    album['_ignored_repair_keys'] = {_problem_identity_row_key(target, 'Encoding problem', scope=scope)}
    detail = _problematic_album_detail_payload(album)
    assert detail is not None, 'unrelated missing cover still keeps the album visible'
    assert not any(item['id'] == proposal['id'] for item in detail['suggested_edits'])


def test_postgres_problem_detail_exposes_reviewable_edition_title_proposal():
    from music_app.services.library_browse_postgres import (
        _problematic_album_detail_payload,
        _problematic_album_projection_payloads,
    )

    row = _healthy_problematic_order_rows([1])[0]
    row["album_title"] = "300 (The Collector's Edition)"
    row["file_entry"] = {
        **row["file_entry"],
        "album": "300 (The Collector's Edition)",
        "edition": "",
    }
    album = _problematic_album_projection_payloads([row])[0]

    detail = _problematic_album_detail_payload(album)

    assert detail is not None
    proposal = next(
        item for item in detail["suggested_edits"]
        if item["field"] == "album_edition"
    )
    assert proposal["updates"] == {
        "album": "300",
        "edition": "The Collector's Edition",
    }


def test_split_release_album_exclusion_round_trips_unsplit_postgres_album_identity_into_rules():
    from music_app.services.library_browse_postgres import (
        _problematic_album_detail_payload,
        _problematic_album_projection_payloads,
    )

    durable_album_key = "product artist::studio records"
    source_rows = _semantic_problematic_release_rows(
        [1, 2],
        album_id=701,
        album_key=durable_album_key,
        year=1988,
        separate_release_keys=[durable_album_key],
    )
    for source_row in source_rows:
        source_row["album_cover_path"] = None
        source_row["album_metadata"] = {
            "album_artist": "Product Artist",
            "artists": ["Product Artist"],
        }
    split_album = _problematic_album_projection_payloads(source_rows)[0]
    split_detail = _problematic_album_detail_payload(split_album)
    assert split_detail is not None
    split_exclusion = next(
        row
        for row in split_detail["album_problem_rows"]
        if row["reason"] == "Missing cover art"
    )
    split_key = "product artist::studio records::year::1988"
    assert split_album["key"] == split_key
    assert source_rows[0]["album_key"] == durable_album_key
    assert split_exclusion["row_key"] == (
        f"{split_key}::problem-album::missing-cover-art"
    )
    assert split_exclusion["album_key"] == durable_album_key


def test_postgres_library_browse_uses_saved_key_when_ignored_version_row_has_no_album_match():
    from music_app.services import library_browse_postgres as module
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    with module._UTILITY_PROJECTION_CACHE_LOCK:
        module._UTILITY_PROJECTION_CACHE.clear()
        module._UTILITY_PROJECTION_PREWARM_INFLIGHT.clear()

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "album_id": None,
                    "album_key": None,
                    "album_title": None,
                    "album_release_year": None,
                    "album_cover_path": None,
                    "album_metadata": None,
                    "ignored_version_key": "helloween",
                    "ignored_repair_key": None,
                    "artist_name": None,
                    "file_private_path": None,
                    "file_entry": None,
                    "alias_to_canonical": {},
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, _sql, params=None):
            return FakeCursor()

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_utility_rules_payload()

    assert payload["rules"][0]["albums"] == [{
        "key": "helloween",
        "album_ref": "helloween",
        "name": "Helloween",
        "album_artist": "",
        "year": "",
        "edition": "",
        "tracks": [],
    }]


def test_postgres_library_browse_settings_prewarm_omits_obsolete_duplicate_identity_index(monkeypatch):
    from music_app.services import library_browse_postgres as module

    submissions = []

    class RecordingExecutor:
        def submit(self, *args):
            submissions.append(args)

    monkeypatch.setattr(module, "_UTILITY_PROJECTION_PREWARM_EXECUTOR", RecordingExecutor())
    maintained = []
    monkeypatch.setattr(module.problematic_index, "queue_maintenance", maintained.append)
    with module._UTILITY_PROJECTION_CACHE_LOCK:
        module._UTILITY_PROJECTION_CACHE.clear()
        module._UTILITY_PROJECTION_PREWARM_INFLIGHT.clear()
    repository = module.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        "ALBUM_HAVEN_UTILITY_PROJECTION_PREWARM_ENABLED": True,
    })

    repository.queue_settings_projection_prewarm()

    # Problematic Files has no cached list since its persisted index (owner 2026-11-19):
    # settings hand it to the index maintenance instead of a list prewarm.
    assert [submission[1] for submission in submissions] == [
        "loose-tracks",
        "rules",
    ]
    assert maintained == [repository]


def test_loose_tracks_prewarm_drains_the_store_and_caches_nothing(monkeypatch):
    """Case 64 (6.5's ruling) replaces the cached snapshot and its invalidation re-warm: the loose-tracks
    background job drains the store's waiting marks (never a build: only the start-up owner builds) and caches
    nothing, so every later queue reaches the drain."""
    from music_app.services import library_browse_postgres as module, loose_track_store

    repository = module.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
    })
    cache_key = repository._utility_projection_cache_key("loose-tracks")
    prepared = []
    monkeypatch.setattr(loose_track_store, "drain_waiting", lambda inventory, connect: prepared.append(inventory))
    monkeypatch.setattr(
        repository,
        "build_library_loose_tracks_payload",
        lambda **_kwargs: pytest.fail("the background job never goes through a read"),
    )

    try:
        module._UTILITY_PROJECTION_GENERATIONS[cache_key] = 0
        repository._run_utility_projection_prewarm("loose-tracks", cache_key, 0)

        assert prepared == [repository._inventory_repository]
        assert cache_key not in module._UTILITY_PROJECTION_CACHE
        assert cache_key not in module._UTILITY_PROJECTION_REWARM
    finally:
        with module._UTILITY_PROJECTION_CACHE_LOCK:
            module._UTILITY_PROJECTION_CACHE.pop(cache_key, None)
            module._UTILITY_PROJECTION_GENERATIONS.pop(cache_key, None)
            module._UTILITY_PROJECTION_REWARM.pop(cache_key, None)
            module._UTILITY_PROJECTION_REWARM_PENDING.discard(cache_key)


def test_postgres_library_browse_keeps_required_loose_track_refresh_when_optional_prewarm_is_disabled(monkeypatch):
    from music_app.services import library_browse_postgres as module

    submissions = []

    class RecordingExecutor:
        def submit(self, *args):
            submissions.append(args)

    monkeypatch.setattr(module, "_UTILITY_PROJECTION_PREWARM_EXECUTOR", RecordingExecutor())
    repository = module.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        "ALBUM_HAVEN_UTILITY_PROJECTION_PREWARM_ENABLED": False,
    })

    repository.queue_settings_projection_prewarm()
    repository.queue_utility_projection_prewarm("problematic-files")

    assert [submission[1] for submission in submissions] == ["loose-tracks"]


def test_browse_only_settings_prewarm_never_queues_loose_track_writer(monkeypatch):
    from music_app.services import library_browse_postgres as module

    submissions = []

    class RecordingExecutor:
        def submit(self, *args):
            submissions.append(args)

    monkeypatch.setattr(module, "_UTILITY_PROJECTION_PREWARM_EXECUTOR", RecordingExecutor())
    with module._UTILITY_PROJECTION_CACHE_LOCK:
        module._UTILITY_PROJECTION_CACHE.clear()
        module._UTILITY_PROJECTION_PREWARM_INFLIGHT.clear()
    repository = module.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        "ALBUM_HAVEN_UTILITY_PROJECTION_PREWARM_ENABLED": True,
        "SHARED_LIBRARY_BROWSE_ONLY": True,
    })

    repository.queue_settings_projection_prewarm()

    # Problematic Files has no list prewarm since its persisted index (owner 2026-11-19).
    assert [submission[1] for submission in submissions] == ["rules"]


def test_postgres_library_browse_disables_background_utility_projection_prewarm_by_default(monkeypatch):
    import music_app.services.library_browse_postgres as module

    submissions = []

    class RecordingExecutor:
        def submit(self, *args):
            submissions.append(args)

    monkeypatch.setattr(module, "_UTILITY_PROJECTION_PREWARM_EXECUTOR", RecordingExecutor())
    with module._UTILITY_PROJECTION_CACHE_LOCK:
        module._UTILITY_PROJECTION_CACHE.clear()
        module._UTILITY_PROJECTION_PREWARM_INFLIGHT.clear()
    repository = module.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
    })

    repository.queue_settings_projection_prewarm()
    repository.queue_utility_projection_prewarm("problematic-files")
    repository.queue_utility_projection_prewarm("rules")

    # Only the required Loose Tracks snapshot writer runs by default (c4bcaaab1): a
    # request never builds that snapshot, so without it Loose Tracks would stay empty.
    assert [submission[1] for submission in submissions] == ["loose-tracks"]


def test_postgres_library_browse_caches_utility_rules_payload_per_database_url():
    from music_app.services import library_browse_postgres as module

    with module._UTILITY_PROJECTION_CACHE_LOCK:
        module._UTILITY_PROJECTION_CACHE.clear()
        module._UTILITY_PROJECTION_PREWARM_INFLIGHT.clear()

    executed = {"count": 0}

    class FakeCursor:
        def fetchall(self):
            return [
                {
                    "album_id": 101,
                    "album_key": "ignored-album",
                    "album_title": "Ignored Album",
                    "album_release_year": 1999,
                    "album_cover_path": "covers/ignored.jpg",
                    "album_metadata": {
                        "album_artist": "Canonical Artist",
                        "artists": ["Canonical Artist"],
                    },
                    "ignored_version_key": "ignored-album",
                    "ignored_repair_key": "",
                    "file_private_path": None,
                    "file_entry": None,
                    "alias_to_canonical": {},
                },
            ]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, _params=None):
            if "library.ignored_repair_intents" in sql:
                # No Ignore is pending (deadlock part 3's intents, read first).
                return _NoPendingIntentsCursor()
            executed["count"] += 1
            return FakeCursor()

    repository = module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    first_payload = repository.build_utility_rules_payload()
    second_payload = repository.build_utility_rules_payload()

    assert executed["count"] == 1
    assert first_payload["ignored_version_keys"] == ["ignored-album"]
    assert second_payload == first_payload
    assert second_payload is not first_payload


def test_shared_legacy_invalidators_refresh_postgres_problematic_and_rules_projections(monkeypatch):
    from music_app.services import library_browse_postgres as module
    from music_app.services.problematic_albums import invalidate_problematic_albums_payload_cache
    from music_app.services.utility_rules import invalidate_utility_rules_payload_cache

    module.invalidate_postgres_utility_projection_cache()
    current = {"problem": "problem-1", "rule": "rule-1"}
    calls = {"problem": 0, "rule": 0}
    repository = module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/invalidation"},
        connect=lambda _database_url: None,
    )

    def build_problematic():
        calls["problem"] += 1
        return {"items": [{"key": current["problem"]}], "count": 1}

    def load_rules():
        calls["rule"] += 1
        return [{"rule": current["rule"]}]

    monkeypatch.setattr(repository, "_build_problematic_files_payload_uncached", build_problematic)
    monkeypatch.setattr(repository, "_load_utility_rules_rows", load_rules)
    monkeypatch.setattr(
        module,
        "_utility_rules_projection_payload",
        lambda rows: {"ok": True, "rule": rows[0]["rule"]},
    )

    assert repository.build_problematic_files_payload()["items"][0]["key"] == "problem-1"
    assert repository.build_utility_rules_payload()["rule"] == "rule-1"
    current.update(problem="problem-2", rule="rule-2")
    invalidate_problematic_albums_payload_cache({})
    assert repository.build_problematic_files_payload()["items"][0]["key"] == "problem-2"
    assert repository.build_utility_rules_payload()["rule"] == "rule-2"

    current.update(problem="problem-3", rule="rule-3")
    invalidate_utility_rules_payload_cache({})
    assert repository.build_problematic_files_payload()["items"][0]["key"] == "problem-3"
    assert repository.build_utility_rules_payload()["rule"] == "rule-3"
    assert calls == {"problem": 3, "rule": 3}


def test_postgres_utility_projection_cache_reuses_payload_until_explicit_invalidation(monkeypatch):
    from music_app.services import library_browse_postgres as module

    database_url = "postgresql://album_haven_app@localhost/no-expiry-cache"
    build_count = 0
    repository = module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": database_url},
        connect=lambda _database_url: None,
    )
    # Problematic Files has no cached list since its persisted index (owner
    # 2026-11-19); the Rules list is the cached utility projection.
    module.invalidate_postgres_utility_projection_cache(
        database_url=database_url,
        kinds=("rules",),
    )
    assert not hasattr(module, "_UTILITY_PROJECTION_CACHE_TTL_SECONDS")

    def load_rows():
        nonlocal build_count
        build_count += 1
        return [{"rule": f"payload-{build_count}"}]

    monkeypatch.setattr(repository, "_load_utility_rules_rows", load_rows)
    monkeypatch.setattr(module, "_utility_rules_projection_payload", lambda rows: {"rule": rows[0]["rule"]})

    assert repository.build_utility_rules_payload()["rule"] == "payload-1"
    assert repository.build_utility_rules_payload()["rule"] == "payload-1"
    assert build_count == 1

    module.invalidate_postgres_utility_projection_cache(
        database_url=database_url,
        kinds=("rules",),
    )
    assert repository.build_utility_rules_payload()["rule"] == "payload-2"
    assert build_count == 2

def test_postgres_utility_projection_invalidation_is_scoped_by_database_url_and_kind():
    from music_app.services import library_browse_postgres as module

    database_a = "postgresql://album_haven_app@localhost/cache-a"
    database_b = "postgresql://album_haven_app@localhost/cache-b"
    keys = {
        (database_a, "problematic-files"),
        (database_a, "rules"),
        (database_b, "problematic-files"),
        (database_b, "rules"),
    }
    with module._UTILITY_PROJECTION_CACHE_LOCK:
        module._UTILITY_PROJECTION_CACHE.clear()
        module._UTILITY_PROJECTION_GENERATIONS.clear()
        for key in keys:
            module._UTILITY_PROJECTION_CACHE[key] = {"key": key}
            module._UTILITY_PROJECTION_GENERATIONS[key] = 4

    module.invalidate_postgres_utility_projection_cache(
        database_url=database_a,
        kinds=("problematic-files",),
    )

    with module._UTILITY_PROJECTION_CACHE_LOCK:
        assert (database_a, "problematic-files") not in module._UTILITY_PROJECTION_CACHE
        assert module._UTILITY_PROJECTION_GENERATIONS[(database_a, "problematic-files")] == 5
        assert module._UTILITY_PROJECTION_GENERATIONS[(database_a, "rules")] == 4
        assert module._UTILITY_PROJECTION_GENERATIONS[(database_b, "problematic-files")] == 4
        assert module._UTILITY_PROJECTION_GENERATIONS[(database_b, "rules")] == 4
        assert set(module._UTILITY_PROJECTION_CACHE) == keys - {(database_a, "problematic-files")}


def test_utility_rules_invalidation_during_load_rejects_stale_cache_commit(monkeypatch):
    from music_app.services import library_browse_postgres as module

    database_url = "postgresql://album_haven_app@localhost/rules-generation-race"
    cache_key = (database_url, "rules")
    old_load_started = Event()
    release_old_load = Event()
    current_rule = "old"
    load_count = 0
    repository = module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": database_url},
        connect=lambda _database_url: None,
    )
    with module._UTILITY_PROJECTION_CACHE_LOCK:
        module._UTILITY_PROJECTION_CACHE.pop(cache_key, None)
        module._UTILITY_PROJECTION_GENERATIONS.pop(cache_key, None)

    def load_rows():
        nonlocal load_count
        load_count += 1
        rule = current_rule
        if load_count == 1:
            old_load_started.set()
            assert release_old_load.wait(timeout=2)
        return [{"rule": rule}]

    monkeypatch.setattr(repository, "_load_utility_rules_rows", load_rows)
    monkeypatch.setattr(
        module,
        "_utility_rules_projection_payload",
        lambda rows: {"ok": True, "rule": rows[0]["rule"]},
    )

    with ThreadPoolExecutor(max_workers=1) as executor:
        stale_load = executor.submit(repository.build_utility_rules_payload)
        assert old_load_started.wait(timeout=2)
        module.invalidate_postgres_utility_projection_cache(
            database_url=database_url,
            kinds=("rules",),
        )
        current_rule = "fresh"
        release_old_load.set()
        assert stale_load.result(timeout=2)["rule"] == "old"

    with module._UTILITY_PROJECTION_CACHE_LOCK:
        assert cache_key not in module._UTILITY_PROJECTION_CACHE
    assert repository.build_utility_rules_payload()["rule"] == "fresh"
    assert load_count == 2


def test_postgres_library_browse_problematic_detail_ignores_e2e_fixture_file(monkeypatch, tmp_path):
    monkeypatch.setattr("music_app.services.library_browse_postgres._require_duplicate_identity_helpers",
                        lambda _connection, _database_url: None)  # The fake has the identity helpers.
    from music_app.services import library_browse_postgres as module

    tmp_path.mkdir(parents=True, exist_ok=True)
    fixture_path = tmp_path / "problematic-fixture.json"
    fixture_path.write_text(json.dumps({
        "summary": {
            "items": [
                {
                    "key": "fixture-album",
                    "name": "Fixture Album",
                    "album_artist": "Fixture Artist",
                    "problem_reasons": ["Missing year"],
                    "track_paths": [r"D:\Music\Fixture Artist\Fixture Album\01.flac"],
                    "tracks": [{"path": r"D:\Music\Fixture Artist\Fixture Album\01.flac", "title": "Track One"}],
                    "detail_loaded": False,
                },
            ],
            "count": 1,
        },
        "details": {},
    }), encoding="utf-8")
    monkeypatch.setenv("ALBUM_HAVEN_E2E_PROBLEMATIC_FIXTURE_PATH", str(fixture_path))

    class FakeCursor:
        def fetchall(self):
            return [_normal_problematic_product_row()]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            assert "e2e_problematic_file_fixture_seeds" not in str(sql)
            return FakeCursor()

    repository = module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    payload = repository.build_problematic_file_detail_payload("product-album")

    assert payload is not None
    assert payload["key"] == "product-album"
    assert payload["name"] == "Product Album"
    assert payload["detail_loaded"] is True
    assert payload["problematic_track_paths"] == [r"D:\Music\Product Artist\Product Album\01.flac"]


def test_postgres_library_browse_empty_product_rows_ignore_empty_e2e_fixture(monkeypatch, tmp_path):
    from music_app.services import library_browse_postgres as module

    fixture_path = tmp_path / "problematic-fixture-empty.json"
    fixture_path.write_text(json.dumps({
        "summary": {
            "items": [],
            "count": 0,
        },
    }), encoding="utf-8")
    monkeypatch.setenv("ALBUM_HAVEN_E2E_PROBLEMATIC_FIXTURE_PATH", str(fixture_path))

    class FakeCursor:
        def fetchall(self):
            return []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            assert "e2e_problematic_file_fixture_seeds" not in str(sql)
            return FakeCursor()

    repository = module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: FakeConnection(),
    )

    assert repository.build_problematic_files_payload() == {
        "items": [],
        "initial_detail": None,
        "count": 0,
        "persistence_backend": "postgres",
        "persistence_seam": "library_browse",
        "view_data_source": "postgres_library_browse",
        # Without the persisted index the list is evaluated, uncached (owner 2026-11-19).
        "projection_cache_status": "evaluated",
    }


def _album_rating_overlay_test_row(
    *, artist: str, album_id: int, album_key: str, title: str, tag_album_rating: int
) -> dict[str, object]:
    row = _browse_album_row(
        artist=artist,
        album_id=album_id,
        album_key=album_key,
        title=title,
    )
    row["album_metadata"] = {
        **dict(row["album_metadata"]),
        "tag_album_rating": tag_album_rating,
    }
    return row


class _RecordingAlbumRatingsService:
    instances: list["_RecordingAlbumRatingsService"] = []

    def __init__(self, config, *, connect=None):
        self.config = config
        self.connect = connect
        self.load_calls: list[list[str]] = []
        self.disc_load_calls: list[list[str]] = []
        self.__class__.instances.append(self)

    def load_album_ratings(self, album_keys, *, connection=None):
        del connection
        normalized_keys = [str(album_key) for album_key in album_keys]
        self.load_calls.append(normalized_keys)
        return {
            "numeric-album": {"rating": 8, "provenance": "explicit_import"},
            "cleared-album": {"rating": None, "provenance": "explicit_clear"},
        }

    def load_album_disc_ratings(self, album_keys, *, connection=None):
        del connection
        self.disc_load_calls.append([str(album_key) for album_key in album_keys])
        return {"numeric-album": [{"disc_key": "bonus disc", "rating": 5}]}


def _rating_overlay_test_rows() -> list[dict[str, object]]:
    return [
        _album_rating_overlay_test_row(
            artist="Rating Artist",
            album_id=101,
            album_key="numeric-album",
            title="Numeric Album",
            tag_album_rating=4,
        ),
        _album_rating_overlay_test_row(
            artist="Rating Artist",
            album_id=102,
            album_key="cleared-album",
            title="Cleared Album",
            tag_album_rating=6,
        ),
        _album_rating_overlay_test_row(
            artist="Rating Artist",
            album_id=103,
            album_key="missing-album",
            title="Missing Album",
            tag_album_rating=9,
        ),
    ]


def _install_recording_album_ratings_service(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    _RecordingAlbumRatingsService.instances = []
    monkeypatch.setattr(
        browse_module,
        "PostgresAlbumRatingsService",
        _RecordingAlbumRatingsService,
        raising=False,
    )


def _assert_single_album_rating_batch() -> None:
    assert len(_RecordingAlbumRatingsService.instances) == 1
    assert len(_RecordingAlbumRatingsService.instances[0].load_calls) == 1
    assert set(_RecordingAlbumRatingsService.instances[0].load_calls[0]) == {
        "numeric-album",
        "cleared-album",
        "missing-album",
    }


def _assert_album_rating_overlay_contract(
    payload: dict[str, object],
    *,
    expect_gallery_summary: bool = False,
) -> None:
    albums = {
        album["key"]: album
        for group in payload["artist_groups"]
        for album in group["albums"]
    }

    assert albums["numeric-album"]["album_preference"]["rating"] == 8
    assert albums["numeric-album"]["album_preference"]["can_edit"] is True
    assert albums["numeric-album"]["tag_album_rating"] == 4
    assert albums["numeric-album"]["tag_album_rating_source"] == "file_tag"

    assert albums["cleared-album"]["album_preference"]["rating"] is None
    assert albums["cleared-album"]["album_preference"]["can_edit"] is True
    assert albums["cleared-album"]["tag_album_rating"] == 6
    assert albums["cleared-album"]["tag_album_rating_source"] == "file_tag"

    assert albums["missing-album"]["album_preference"]["rating"] is None
    assert albums["missing-album"]["album_preference"]["can_edit"] is False
    assert albums["missing-album"]["tag_album_rating"] == 9
    assert albums["missing-album"]["tag_album_rating_source"] == "file_tag"
    if expect_gallery_summary:
        for album in albums.values():
            assert album["gallery_list_block"]["summary"]["album_preference"] == album[
                "album_preference"
            ]


def test_private_album_rating_overlay_keeps_gallery_summary_in_sync():
    from music_app.services import library_browse_postgres as browse_module
    from music_app.services.listen_through import default_album_preference_overlay

    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: None,
        album_ratings_service=_RecordingAlbumRatingsService({}, connect=None),
    )
    album = {
        "key": "numeric-album",
        "gallery_list_block": {
            "summary": {
                "album_preference": default_album_preference_overlay(),
            },
        },
    }

    repository._apply_private_album_rating_overlays([album])

    assert album["album_preference"]["rating"] == 8
    assert album["album_preference"]["provenance"] == "explicit_import"
    assert album["gallery_list_block"]["summary"]["album_preference"] == album[
        "album_preference"
    ]
    assert (
        album["gallery_list_block"]["summary"]["album_preference"]
        is not album["album_preference"]
    )


@pytest.mark.parametrize("categories", [("hoard",), ("new_arrivals",), ("hoard", "new_arrivals")])
def test_root_album_browse_nonduplicate_retains_source_provenance(categories):
    from music_app.services.library_browse_postgres import (
        _duplicate_provenance_for_projected_album,
        _root_album_browse_album_payloads,
    )
    from music_app.services.library_roots import (
        build_root_provenance_payload,
        summarize_root_provenance_payloads,
    )

    provenance = summarize_root_provenance_payloads([
        build_root_provenance_payload(f"root-{category}", category)
        for category in categories
    ])
    row = _browse_album_row(
        artist="Source Artist", album_id=104, album_key="source-album",
        title="Source Album",
    )
    row["album_metadata"] = {
        **dict(row["album_metadata"]),
        "root_provenance": provenance,
        "library_root_category": provenance["primary_category"],
    }

    album = _root_album_browse_album_payloads([row], "Source Artist")[0]

    assert album.get("root_provenance") == provenance
    assert album.get("library_root_category") == provenance["primary_category"]
    # Nonduplicate enrichment has only per-year provenance; the ordinary card
    # must retain its persisted summary without borrowing another year's roots.
    assert _duplicate_provenance_for_projected_album(album, {
        "duplicate_sources": [],
        "_root_provenance_by_year": {1999: {"categories": ["main_library"]}},
    }) == provenance
    assert "tracks" not in album
    assert "open_directory_ref" not in album


def test_root_album_browse_payload_deduplicates_repeated_composite_album_artist_credit():
    from music_app.services.library_browse_postgres import (
        _root_album_browse_album_payloads,
    )

    repeated_credit = (
        "Frank Churchill / Leigh Harline / Larry Morey / "
        "Frank Churchill / Larry Morey"
    )
    row = _album_rating_overlay_test_row(
        artist="Larry Morey",
        album_id=104,
        album_key=f"{repeated_credit.casefold()}::snow-white-and-the-seven-dwarfs",
        title="Snow White And The Seven Dwarfs",
        tag_album_rating=8,
    )
    row["album_metadata"] = {
        **dict(row["album_metadata"]),
        "album_artist": repeated_credit,
        "edition": "Fixture Edition",
    }

    albums = _root_album_browse_album_payloads([row], "Larry Morey")

    assert albums[0]["album_artist"] == "Frank Churchill / Leigh Harline / Larry Morey"
    assert albums[0]["edition"] == "Fixture Edition"
    assert albums[0]["key"] == (
        f"{repeated_credit.casefold()}::snow-white-and-the-seven-dwarfs"
    )


def test_artist_tree_payload_deduplicates_display_without_changing_selection_identity():
    from music_app.services.library_browse_postgres import (
        _artists_sidebar_from_groups,
        _root_sidebar_aggregate,
        _search_artist_groups,
        _selected_artist_primary_groups,
    )

    repeated_credit = (
        "Frank Churchill / Leigh Harline / Larry Morey / "
        "Frank Churchill / Larry Morey"
    )
    display_credit = "Frank Churchill / Leigh Harline / Larry Morey"
    albums = [{"name": "Snow White And The Seven Dwarfs"}]

    groups = _selected_artist_primary_groups(
        repeated_credit,
        albums,
        use_preview_albums=True,
        alias_to_canonical={},
        canonical_to_aliases={},
    )
    sidebar = _artists_sidebar_from_groups(groups)

    assert groups[0]["artist"] == repeated_credit
    assert groups[0]["artist_display"] == display_credit
    assert sidebar == [
        {
            "artist": repeated_credit,
            "artist_display": display_credit,
            "count": 1,
        }
    ]
    clean_search_row = _album_rating_overlay_test_row(
        artist=display_credit,
        album_id=104,
        album_key=f"{repeated_credit.casefold()}::snow-white-and-the-seven-dwarfs",
        title="Snow White And The Seven Dwarfs",
        tag_album_rating=8,
    )
    clean_search_row["artist_id"] = 550
    repeated_search_row = _album_rating_overlay_test_row(
        artist=repeated_credit,
        album_id=104,
        album_key=f"{repeated_credit.casefold()}::snow-white-and-the-seven-dwarfs",
        title="Snow White And The Seven Dwarfs",
        tag_album_rating=8,
    )
    repeated_search_row["artist_id"] = 551
    search_groups = _search_artist_groups(
        [clean_search_row, repeated_search_row],
        query="Snow White",
    )

    assert len(search_groups) == 1
    assert len(search_groups[0]["albums"]) == 1
    assert search_groups[0]["artist"] == display_credit
    assert search_groups[0]["artist_display"] == display_credit

    displays, _sort_values, counts, album_count = _root_sidebar_aggregate([
        {
            "artist_id": 550,
            "artist_name": display_credit,
            "sort_name": display_credit.casefold(),
            "album_ids": [104],
            "album_count": 1,
        },
        {
            "artist_id": 551,
            "artist_name": repeated_credit,
            "sort_name": repeated_credit.casefold(),
            "album_ids": [104],
            "album_count": 1,
        },
    ])

    assert list(displays.values()) == [display_credit]
    assert list(counts.values()) == [1]
    assert album_count == 1


def test_root_album_browse_family_preview_retains_matched_artist_identity():
    from music_app.services.library_browse_postgres import (
        _root_album_browse_album_payloads,
    )

    row = _album_rating_overlay_test_row(
        artist="Дубинин & Холстинин",
        album_id=5096,
        album_key="витальный-дубинин-feat-владимир-холстинин::авария",
        title="Авария",
        tag_album_rating=9,
    )
    row["album_metadata"] = {
        **dict(row["album_metadata"]),
        "album_artist": "Виталий Дубинин feat Владимир Холстинин",
        "artists": ["Виталий Дубинин feat Владимир Холстинин"],
    }

    albums = _root_album_browse_album_payloads(
        [row],
        "",
        include_artist_members=True,
    )

    assert albums[0]["artists"] == [
        "Виталий Дубинин feat Владимир Холстинин",
        "Дубинин & Холстинин",
    ]


def test_family_group_restores_filter_identity_without_losing_split_release_display_credit():
    from music_app.services.library_browse_postgres import (
        _restore_selected_artist_family_group_labels,
    )

    groups = _restore_selected_artist_family_group_labels(
        [{
            "artist": "IR8 / Sexoturica",
            "artist_display": "IR8 / Sexoturica",
            "albums": [{"name": "IR8 vs Sexoturica"}],
        }],
        ["IR8"],
        alias_to_canonical={"IR8 / Sexoturica": "IR8"},
    )

    assert groups == [{
        "artist": "IR8 / Sexoturica",
        "artist_display": "IR8 / Sexoturica",
        "albums": [{"name": "IR8 vs Sexoturica"}],
    }]


def test_family_group_restores_preferred_punctuation_for_ordinary_alias():
    from music_app.services.library_browse_postgres import (
        _restore_selected_artist_family_group_labels,
    )

    groups = _restore_selected_artist_family_group_labels(
        [{
            "artist": "Emerson Lake & Palmer",
            "artist_display": "Emerson Lake & Palmer / Emerson, Lake & Palmer",
            "albums": [{"name": "Brain Salad Surgery"}],
        }],
        ["Emerson, Lake & Palmer"],
        alias_to_canonical={"Emerson Lake & Palmer": "Emerson, Lake & Palmer"},
    )

    assert groups == [{
        "artist": "Emerson, Lake & Palmer",
        "artist_display": "Emerson, Lake & Palmer",
        "albums": [{"name": "Brain Salad Surgery"}],
    }]


def test_family_group_filter_uses_relationship_identity_for_collaboration_display():
    from music_app.services.library_browse_postgres import (
        _selected_artist_family_group_filter_key,
    )

    filter_key = _selected_artist_family_group_filter_key(
        {"artist": "IR8 / Sexoturica"},
        {},
        iter(["IR8", "IR8 / Sexoturica"]),
    )

    assert filter_key == "ir8"


def test_family_group_exposes_collaboration_relationship_identity_as_variation():
    from music_app.services.library_browse_postgres import (
        _expose_selected_artist_family_group_filter_variations,
    )

    groups = _expose_selected_artist_family_group_filter_variations(
        [{
            "artist": "IR8 / Sexoturica",
            "artist_display": "IR8 / Sexoturica",
            "variation_names": ["IR8 / Sexoturica"],
            "albums": [{"name": "IR8 vs Sexoturica"}],
        }],
        {"IR8 / Sexoturica": "IR8"},
        ["IR8"],
    )

    assert groups == [{
        "artist": "IR8 / Sexoturica",
        "artist_display": "IR8 / Sexoturica",
        "variation_names": ["IR8 / Sexoturica", "IR8"],
        "albums": [{"name": "IR8 vs Sexoturica"}],
    }]


def test_postgres_root_browse_batch_loads_private_album_rating_overlays(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    _install_recording_album_ratings_service(monkeypatch)
    monkeypatch.setattr(
        browse_module,
        "_queue_display_cover_variants_for_groups",
        lambda *_args, **_kwargs: None,
    )
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _EmptyMissingAlbumConnection(),
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        repository,
        "_load_root_album_browse_rows",
        lambda _state: _rating_overlay_test_rows(),
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])

    payload = repository.build_root_album_browse_payload()

    _assert_album_rating_overlay_contract(payload)
    _assert_single_album_rating_batch()


def test_postgres_selected_artist_batch_loads_private_album_rating_overlays(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    _install_recording_album_ratings_service(monkeypatch)
    monkeypatch.setattr(
        browse_module,
        "_queue_display_cover_variants_for_groups",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        browse_module,
        "_selected_artist_family_context_from_state",
        lambda *_args, **_kwargs: {
            "family_artists": [],
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
        },
    )
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        repository,
        "_load_selected_artist_rows",
        lambda *_args, **_kwargs: _rating_overlay_test_rows(),
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "Rating Artist"},
    )

    _assert_album_rating_overlay_contract(payload)
    _assert_single_album_rating_batch()


def test_postgres_search_batch_loads_private_album_rating_overlays(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    class SearchConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params=None):
            assert (
                str(sql).startswith("SET TRANSACTION")
                or "select distinct albums.id as album_id" in str(sql)
                or sql == browse_module._problematic_files_sql(duplicate_candidates=True)
                or sql == browse_module._problematic_files_sql(
                    duplicate_candidates=True,
                    duplicate_sources_only=True,
                )
                or sql == browse_module._duplicate_candidate_album_ids_for_keys_sql()
            )
            return _InventoryCursor()

    _install_recording_album_ratings_service(monkeypatch)
    monkeypatch.setattr(
        browse_module,
        "_queue_display_cover_variants_for_groups",
        lambda *_args, **_kwargs: None,
    )
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: SearchConnection(),
    )
    monkeypatch.setattr(
        repository, "_load_keyed_alias_maps",
        lambda _query, **_kwargs: {"alias_to_canonical": {}, "canonical_to_aliases": {}},
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}},
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: _rating_overlay_test_rows(),
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])

    payload = repository.build_search_payload(
        query_params={"q": "album", "all_artists": "1"},
    )

    _assert_album_rating_overlay_contract(payload, expect_gallery_summary=True)
    _assert_single_album_rating_batch()


def test_postgres_album_detail_batch_loads_private_rating_and_keeps_tag_rating(monkeypatch):
    monkeypatch.setattr("music_app.services.library_browse_postgres._require_duplicate_identity_helpers",
                        lambda _connection, _database_url: None)  # The fake has the identity helpers.
    import music_app.services.album_details as album_details_module
    from music_app.services import library_browse_postgres as browse_module

    _install_recording_album_ratings_service(monkeypatch)
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _EmptyMissingAlbumConnection(),
    )
    detail_row = _album_rating_overlay_test_row(
        artist="Rating Artist",
        album_id=101,
        album_key="numeric-album",
        title="Numeric Album",
        tag_album_rating=4,
    )
    monkeypatch.setattr(
        repository,
        "_load_album_detail_rows",
        lambda _album_key, **_kwargs: [detail_row],
    )
    monkeypatch.setattr(
        album_details_module,
        "build_scrobbled_play_count_lookup",
        lambda *_args, **_kwargs: {},
    )
    monkeypatch.setattr(
        album_details_module,
        "build_track_preference_overlay_lookup",
        lambda *_args, **_kwargs: {},
    )

    payload = repository.build_album_detail_payload("numeric-album")

    assert payload is not None
    assert payload["album_preference"]["rating"] == 8
    assert payload["album_preference"]["can_edit"] is True
    assert payload["tag_album_rating"] == 4
    assert payload["tag_album_rating_source"] == "file_tag"
    assert len(_RecordingAlbumRatingsService.instances) == 1
    assert _RecordingAlbumRatingsService.instances[0].load_calls == [["numeric-album"]]
    assert payload["album_preference"]["disc_ratings"] == [{"disc_key": "bonus disc", "rating": 5}]
    assert _RecordingAlbumRatingsService.instances[0].disc_load_calls == [["numeric-album"]]


KEYED_ELIGIBILITY_SURFACES = frozenset(
    {"selected artist preview", "related artist preview", "exact artist match", "search"})


def test_root_startup_gallery_and_search_sql_exclude_supported_non_album_exceptions_before_rollups():
    from music_app.services.library_browse_postgres import (
        _root_album_browse_sql,
        _root_sidebar_sql,
        _root_startup_payload_sql,
        _selected_artist_preview_sql,
        _artist_preview_rows_sql,
        _exact_artist_match_sql,
        _search_preview_sql,
    )

    surfaces = {
        "root sidebar": _root_sidebar_sql(),
        "root gallery": _root_album_browse_sql(),
        "startup preview": _root_startup_payload_sql(12),
        "selected artist preview": _selected_artist_preview_sql(),
        "related artist preview": _artist_preview_rows_sql(),
        "exact artist match": _exact_artist_match_sql(),
        "search": _search_preview_sql(),
    }

    for surface, sql in surfaces.items():
        compact_sql = " ".join(sql.lower().split())
        assert "library.exception_overrides" in compact_sql, surface
        assert "not in ('interview', 'non-album rarity', 'non album rarity', 'custom collection')" in compact_sql, surface
        # Surfaces reading named albums find their files by key (candidate_file); the others join them.
        files = "candidate_file" if surface in KEYED_ELIGIBILITY_SURFACES else "library.local_track_files"
        assert f"{files}.private_path" in compact_sql, surface


@pytest.fixture
def missing_album_browse_repository(monkeypatch):
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        artist_family_postgres, "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {"loaded": True, "family_artists": []},
    )
    monkeypatch.setattr(repository, "queue_settings_projection_prewarm", lambda: None)
    return repository


def _missing_browse_row(*, album_id, title, category, artist="Broadcast", stale=True):
    row = _browse_album_row(
        artist=artist, album_id=album_id, album_key=f"missing-{album_id}", title=title,
    )
    row.update({
        "file_library_root_category": category,
        "file_scan_cache_stale": stale,
        "file_stale_marked_at": "2026-09-08T18:00:00+00:00" if stale else None,
    })
    row["album_metadata"]["root_provenance"] = {
        "primary_category": category, "categories": [category],
    }
    return row


@pytest.mark.parametrize(
    ("categories", "visible", "expected"),
    [
        # Owner 2026-11-18: a New Arrivals album that reaches this list was touched, so it stays.
        (["new_arrivals"], [], True),
        (["main_library"], [], True),
        (["hoard"], [], True),
        ([None], [], True),
        (["new_arrivals", "hoard"], ["new_arrivals"], True),
        (["new_arrivals", "hoard"], ["hoard"], True),
        (["new_arrivals", "hoard"], [], True),
    ],
)
def test_missing_album_retention_in_every_source(categories, visible, expected):
    from music_app.services import library_browse_postgres as library_browse

    rows = [
        _missing_browse_row(album_id=2, title="Deleted", category=category)
        for category in categories
    ]
    result = library_browse._missing_album_projection_payloads(
        rows, view_state={"visible_library_categories": visible},
    )
    assert bool(result) is expected


def test_deleted_arrivals_do_not_make_surviving_hoard_album_missing():
    from music_app.services import library_browse_postgres as library_browse

    rows = [
        _missing_browse_row(album_id=2, title="Kept", category="new_arrivals"),
        _missing_browse_row(album_id=2, title="Kept", category="hoard", stale=False),
    ]
    assert library_browse._missing_album_projection_payloads(rows) == []


@pytest.mark.parametrize("outside_match", ["album", "track", "artist"])
def test_exact_artist_search_sidebar_keeps_direct_artist_album_and_track_matches(
    monkeypatch, missing_album_browse_repository, outside_match,
):
    repository = missing_album_browse_repository
    active = _browse_album_row(artist="Broadcast", album_id=1, album_key="active", title="Active")
    matching = _missing_browse_row(album_id=2, title="Lost Album", category="main_library", artist="Other Artist")
    matching[{"album": "album_title", "track": "track_title", "artist": "artist_name"}[outside_match]] = "Broadcast Collaboration"
    matching["search_album_title_match"] = outside_match == "album"
    matching["search_matched_track_artist_ids"] = [matching["artist_id"]] if outside_match == "track" else []
    if outside_match == "artist":
        matching["artist_sort_name"] = "Broadcast Collaboration"
        matching["album_metadata"].update({
            "album_artist": "Broadcast Collaboration", "artists": ["Broadcast Collaboration"],
        })
    excluded = _missing_browse_row(album_id=3, title="Broadcast Excluded", category="hoard", artist="Excluded Artist")
    unrelated = _missing_browse_row(album_id=4, title="Unrelated", category="main_library", artist="Unrelated Artist")
    monkeypatch.setattr(repository, "_load_exact_artist_match", lambda *_args, **_kwargs: "Broadcast")
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: _partitioned_search_rows(
            [active], [matching, excluded, unrelated]
        ),
    )
    monkeypatch.setattr(repository, "build_selected_artist_payload", lambda **_kwargs: {
        "selected_artist": "Broadcast", "primary_artist_groups": [{"artist": "Broadcast", "albums": [{"key": "active"}]}],
        "family_artist_groups": [], "search_context": {},
    })

    # Search reads the relationships already published by reconciliation.
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **kwargs: {
        "alias_to_canonical": {'Broadcast': 'Broadcast'},
        "canonical_to_aliases": {'Broadcast': ['Broadcast']},
        "projection_stale_reason": "",
    })
    payload = repository.build_search_payload(query_params={"q": "Broadcast", "category": ["main_library"]})

    expected = {"Broadcast", "Broadcast Collaboration" if outside_match == "artist" else "Other Artist"}
    assert {row["artist"] for row in payload["artists_sidebar"]} == expected
    assert payload["artist_count"] == len(expected)
    assert payload["show_all_artists_sidebar_link"] is True
    assert payload["selected_artist"] == "Broadcast"


@pytest.mark.parametrize("own_track", [False, True])
def test_reloaded_exact_artist_search_builds_the_typed_search_tree(
    monkeypatch, missing_album_browse_repository, own_track,
):
    # A reload opens the selected artist with its query: its tree must be the typed search's.
    repository = missing_album_browse_repository
    active = _browse_album_row(artist="Broadcast", album_id=1, album_key="active", title="Active")
    # Only a file name on another band's album names the searched band, and that track is
    # credited to another artist (an accented spelling of the band) unless it is the band's own.
    other = _browse_album_row(artist="Other Band", album_id=2, album_key="other", title="Open Orbit")
    other["search_matched_track_artist_ids"] = [other["artist_id"] if own_track else 99]
    other["search_album_title_match"] = False
    for loader in ("_load_selected_artist_rows", "_load_selected_artist_preview_rows"):
        monkeypatch.setattr(repository, loader, lambda *_args, **_kwargs: [active])
    monkeypatch.setattr(
        repository, "_load_search_rows", lambda *_args, **_kwargs: _partitioned_search_rows([active, other]),
    )
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **kwargs: {
        "alias_to_canonical": {"Broadcast": "Broadcast", "Other Band": "Other Band"},
        "canonical_to_aliases": {"Broadcast": ["Broadcast"], "Other Band": ["Other Band"]},
        "projection_stale_reason": "",
    })
    params = {"q": "Broadcast", "category": ["main_library"]}

    typed = repository.build_search_payload(query_params=params)
    reloaded = repository.build_selected_artist_payload(query_params={**params, "artist": "Broadcast"})

    expected = ["Broadcast", "Other Band"] if own_track else ["Broadcast"]
    assert [row["artist"] for row in typed["artists_sidebar"]] == expected
    assert reloaded["artists_sidebar"] == typed["artists_sidebar"]
    assert reloaded["artist_count"] == typed["artist_count"] == len(expected)
    assert reloaded["show_all_artists_sidebar_link"] is typed["show_all_artists_sidebar_link"]


@pytest.mark.parametrize("query, matched_ids, title_match, expected_extra", [
    ("Ария", [2], False, True),
    ("Ария", [], True, True),
    ("Bella Ramsey", [1], False, False),
    ("Neal Morse", [1], False, False),
])
def test_exact_artist_search_keeps_rendered_family_and_own_matches_without_sibling_credit_leakage(
    monkeypatch, missing_album_browse_repository, query, matched_ids, title_match, expected_extra,
):
    repository = missing_album_browse_repository
    family_artist = "Transatlantic" if query == "Neal Morse" else "Family Only"
    primary = _browse_album_row(artist=query, album_id=1, album_key="primary", title="Primary")
    extra = _browse_album_row(artist="БИ-2", album_id=2, album_key="other", title="Аллилуйя")
    extra.update(search_matched_track_artist_ids=matched_ids, search_album_title_match=title_match)
    extra["album_featured_artists"] = [
        {"artist_id": 2, "artist_name": "БИ-2", "featured_kind": "owner"},
        {"artist_id": 3, "artist_name": "Unrelated Soundtrack Artist", "featured_kind": "featured_track_artist"},
    ]
    monkeypatch.setattr(repository, "_load_exact_artist_match", lambda *_args, **_kwargs: query)
    monkeypatch.setattr(repository, "_load_search_rows", lambda *_args, **_kwargs: _partitioned_search_rows([primary, extra], []))
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **kwargs: {
        "alias_to_canonical": {query: query}, "canonical_to_aliases": {query: [query]}, "projection_stale_reason": "",
    })
    monkeypatch.setattr(repository, "build_selected_artist_payload", lambda **kwargs: {
        "selected_artist": query, "primary_artist_groups": [{"artist": query, "albums": [{"key": "primary"}]}],
        "family_artist_groups": [{"artist": family_artist, "albums": [{"key": "family"}]}], "search_context": {},
    })
    payload = repository.build_search_payload(query_params={"q": query})
    expected = {query, family_artist, *(["БИ-2"] if expected_extra else [])}
    assert {row["artist"] for row in payload["artists_sidebar"]} == expected
    assert payload["artist_count"] == len(expected)
    assert payload["family_artist_groups"][0]["artist"] == family_artist
    assert payload["selected_artist"] == query
    assert payload["show_all_artists_sidebar_link"] is expected_extra


def test_search_preview_carries_eligible_track_identity_for_sidebar_matching():
    from music_app.services.library_browse_postgres import _search_preview_sql
    sql = _search_preview_sql()
    assert "as search_matched_track_artist_ids" in sql
    assert "as search_album_title_match" in sql
    assert "eligible_album_tracks.track_id = matched_track_album_ids.track_id" in sql


def test_selected_artist_loose_tracks_are_scoped_and_ready_in_initial_payload(
    monkeypatch, missing_album_browse_repository,
):
    repository = missing_album_browse_repository
    calls = []
    monkeypatch.setattr(repository, "_load_missing_album_rows", lambda **kwargs: [])
    monkeypatch.setattr(repository, "_load_selected_artist_rows", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **kwargs: calls.append(kwargs) or [])
    payload = repository.build_selected_artist_payload(
        query_params={"artist": "Broadcast", "omit_sidebar": "1", "include_non_album": "1", "payload_tier": "gallery_summary"},
        _relation_alias_maps={
            "alias_to_canonical": {"Former Name": "Broadcast"},
            "canonical_to_aliases": {"Broadcast": ["Former Name"]},
        },
    )
    assert payload["non_album_tracks_deferred"] is False
    assert len(calls) == 1
    assert set(calls[0]["visible_artist_names"]) == {"Broadcast", "Former Name"}
    assert calls[0]["include_library_wide"] is False


def test_selected_artist_passes_expanded_owner_scope_to_missing_loader(
    monkeypatch, missing_album_browse_repository,
):
    repository = missing_album_browse_repository
    calls = []
    monkeypatch.setattr(repository, "_load_missing_album_rows", lambda **kwargs: calls.append(kwargs) or [])
    monkeypatch.setattr(repository, "_load_selected_artist_rows", lambda *_args, **_kwargs: [])
    repository.build_selected_artist_payload(
        query_params={"artist": "Broadcast", "omit_sidebar": "1"},
        _relation_alias_maps={
            "alias_to_canonical": {"Former Name": "Broadcast"},
            "canonical_to_aliases": {"Broadcast": ["Former Name"]},
        },
    )
    assert len(calls) == 1
    assert set(calls[0].get("artist_names", [])) == {"Broadcast", "Former Name"}
    assert calls[0]["connection"] is not None


@pytest.mark.parametrize("category", ["main_library", "hoard", "new_arrivals"])
def test_selected_artist_missing_albums_respect_category_with_active_albums(
    monkeypatch, missing_album_browse_repository, category,
):
    repository = missing_album_browse_repository
    active = _browse_album_row(artist="Broadcast", album_id=1, album_key="active", title="Active")
    active["file_library_root_category"] = category
    missing = [
        _missing_browse_row(album_id=index, title=f"Missing {value}", category=value)
        for index, value in enumerate(["main_library", "hoard", "new_arrivals"], start=2)
    ]
    monkeypatch.setattr(repository, "_load_selected_artist_rows", lambda *_args, **_kwargs: [active])
    monkeypatch.setattr(repository, "_load_missing_album_rows", lambda **_kwargs: missing)

    payload = repository.build_selected_artist_payload(
        query_params={"artist": "Broadcast", "category": [category], "omit_sidebar": "1"},
    )

    albums = [album for group in payload["primary_artist_groups"] for album in group["albums"]]
    expected_missing = next(row["album_key"] for row in missing if row["file_library_root_category"] == category)
    expected = {"active", expected_missing}
    assert {album["key"] for album in albums} == expected
    assert payload["album_count"] == len(expected)
    assert next(album for album in albums if album["key"] == expected_missing)["inventory_status"] == "missing"


@pytest.mark.parametrize(
    ("query", "primary_filter", "expected_missing"),
    [
        ("AMBIENT", False, {"missing-2"}),
        ("Broadcast", False, {"missing-2", "missing-3"}),
        ("AMBIENT", True, {"missing-2", "missing-3"}),
        ("Needle Session.flac", False, {"missing-2"}),
        ("Needle%Session", False, {"missing-2", "missing-3"}),
        ("Needle_Session", False, {"missing-2", "missing-3"}),
        (r"Needle\%Session", False, {"missing-3"}),
        ("PrivateOnlyFolder", False, set()),
    ],
)
def test_selected_artist_missing_albums_follow_active_search_scope(
    monkeypatch, missing_album_browse_repository, query, primary_filter, expected_missing,
):
    repository = missing_album_browse_repository
    active = _browse_album_row(artist="Broadcast", album_id=1, album_key="active", title="Ambient Active")
    missing = [
        _missing_browse_row(album_id=2, title="Ambient Missing", category="main_library"),
        _missing_browse_row(album_id=3, title="Unrelated Missing", category="main_library"),
        _missing_browse_row(album_id=4, title="Ambient Excluded", category="hoard"),
    ]
    missing[0]["file_private_path"] = r"D:\PrivateOnlyFolder\Needle Session.flac"
    missing[1]["file_private_path"] = r"D:\PrivateOnlyFolder\Needle%Session.flac"
    for loader in ("_load_selected_artist_rows", "_load_selected_artist_preview_rows"):
        monkeypatch.setattr(repository, loader, lambda *_args, **_kwargs: [active])
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: _partitioned_search_rows([active], missing),
    )
    monkeypatch.setattr(
        repository,
        "_load_missing_album_rows",
        lambda **_kwargs: pytest.fail("query search used the standalone missing loader"),
    )

    payload = repository.build_selected_artist_payload(query_params={
        "artist": "Broadcast", "q": query, "category": ["main_library"],
        "primary_filter": "1" if primary_filter else "0", "omit_sidebar": "1",
    })

    albums = [album for group in payload["primary_artist_groups"] for album in group["albums"]]
    assert {album["key"] for album in albums} == {"active", *expected_missing}
    assert payload["album_count"] == 1 + len(expected_missing)
    assert "PrivateOnlyFolder" not in json.dumps([
        album for album in albums if album.get("inventory_status") == "missing"
    ])


@pytest.mark.parametrize("surface", ["counts", "sidebar", "albums"])
def test_root_missing_album_categories_keep_counts_and_cards_consistent(
    monkeypatch, missing_album_browse_repository, surface,
):
    repository = missing_album_browse_repository
    active = _browse_album_row(artist="Broadcast", album_id=1, album_key="active", title="Active")
    aggregate = [{"artist_id": 1, "artist_name": "Broadcast", "album_ids": [1], "album_count": 1}]
    missing = [
        _missing_browse_row(album_id=2, title="Visible Missing", category="main_library"),
        _missing_browse_row(album_id=3, title="Hidden Missing", category="hoard", artist="Other Artist"),
        # Filtering the active Hoard file first would wrongly classify this album as missing.
        _missing_browse_row(album_id=4, title="Partly Available", category="main_library"),
        _missing_browse_row(album_id=4, title="Partly Available", category="hoard", stale=False),
    ]
    monkeypatch.setattr(repository, "_load_missing_album_rows", lambda **_kwargs: missing)
    monkeypatch.setattr(repository, "_load_root_sidebar_rows", lambda *_args, **_kwargs: aggregate)
    monkeypatch.setattr(repository, "_load_root_startup_rows", lambda *_args, **_kwargs: (aggregate, [active]))
    monkeypatch.setattr(repository, "_load_root_album_browse_rows", lambda *_args, **_kwargs: [active])
    method = {
        "counts": repository.build_root_counts_payload,
        "sidebar": repository.build_root_sidebar_payload,
        "albums": repository.build_root_album_browse_payload,
    }[surface]

    payload = method(query_params={"category": ["main_library"]})

    assert payload["album_count"] == 2
    assert payload["artist_count"] == 1
    if surface != "counts":
        assert [(row["artist"], row["count"]) for row in payload["artists_sidebar"]] == [("Broadcast", 2)]
        assert {
            album["key"] for group in payload["artist_groups"] for album in group["albums"]
        } == {"active", "missing-2"}


def test_missing_album_search_wildcard_nonmatch_stays_bounded():
    from music_app.services.library_browse_postgres import _missing_album_projection_payloads

    row = _missing_browse_row(album_id=2, title="a" * 300, category="main_library")

    assert _missing_album_projection_payloads([row], query="%a" * 40 + "z") == []


@pytest.mark.parametrize("surface", ["counts", "sidebar", "albums"])
def test_missing_album_alias_uses_canonical_group_without_changing_credit(
    monkeypatch, missing_album_browse_repository, surface,
):
    repository = missing_album_browse_repository
    active = _browse_album_row(artist="Canonical", album_id=1, album_key="active", title="Active")
    aggregate = [{"artist_id": 1, "artist_name": "Canonical", "album_ids": [1], "album_count": 1}]
    missing = _missing_browse_row(album_id=2, title="Missing", category="main_library", artist="Alias")
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: {
        "alias_to_canonical": {"Alias": "Canonical"},
        "canonical_to_aliases": {"Canonical": ["Alias"]},
    })
    monkeypatch.setattr(repository, "_load_missing_album_rows", lambda **_kwargs: [missing])
    monkeypatch.setattr(repository, "_load_root_sidebar_rows", lambda *_args, **_kwargs: aggregate)
    monkeypatch.setattr(repository, "_load_root_startup_rows", lambda *_args, **_kwargs: (aggregate, [active]))
    monkeypatch.setattr(repository, "_load_root_album_browse_rows", lambda *_args, **_kwargs: [active])

    payload = {
        "counts": repository.build_root_counts_payload,
        "sidebar": repository.build_root_sidebar_payload,
        "albums": repository.build_root_album_browse_payload,
    }[surface](query_params={"category": ["main_library"]})

    assert payload["artist_count"] == 1
    assert payload["album_count"] == 2
    if surface != "counts":
        assert [(row["artist"], row["count"]) for row in payload["artists_sidebar"]] == [("Canonical", 2)]
        assert [group["artist"] for group in payload["artist_groups"]] == ["Canonical"]
        album = next(album for album in payload["artist_groups"][0]["albums"] if album["key"] == "missing-2")
        assert album["album_artist"] == "Alias"
        assert album["artists"] == ["Alias"]


@pytest.mark.parametrize("all_artists", [False, True])
@pytest.mark.parametrize("query", ["Canonical", "Other Alias"])
def test_missing_album_search_matches_canonical_and_alias_artist_names(
    monkeypatch, missing_album_browse_repository, all_artists, query,
):
    repository = missing_album_browse_repository
    missing = _missing_browse_row(album_id=2, title="Missing", category="main_library", artist="Alias")
    excluded = _missing_browse_row(album_id=3, title="Hidden", category="hoard", artist="Alias")
    unrelated = _missing_browse_row(album_id=4, title="Unrelated", category="main_library", artist="Unrelated")
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: {
        "alias_to_canonical": {"Alias": "Canonical", "Other Alias": "Canonical"},
        "canonical_to_aliases": {"Canonical": ["Alias", "Other Alias"]},
    })
    monkeypatch.setattr(repository, "_load_exact_artist_match", lambda *_args, **_kwargs: "Canonical")
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: _partitioned_search_rows(
            missing_rows=[missing, excluded, unrelated]
        ),
    )

    payload = repository.build_search_payload(query_params={
        "q": query, "all_artists": "1" if all_artists else "0", "category": ["main_library"],
    })

    assert [(row["artist"], row["count"]) for row in payload["artists_sidebar"]] == [("Canonical", 1)]
    assert payload["album_count"] == 1
    assert payload["artist_count"] == 1
    albums = [album for group in payload["artist_groups"] for album in group["albums"]]
    assert [album["key"] for album in albums] == ["missing-2"]
    assert albums[0]["album_artist"] == "Alias"
    assert albums[0]["artists"] == ["Alias"]
    assert albums[0]["tracks"] == []
    assert albums[0]["_file_entries"] == []
    assert "file_private_path" not in json.dumps(payload)


@pytest.mark.parametrize("all_artists", [False, True])
@pytest.mark.parametrize("query", ["Needle Album", "Needle Track", "Needle File"])
def test_general_search_retains_matching_missing_albums(
    monkeypatch, missing_album_browse_repository, all_artists, query,
):
    repository = missing_album_browse_repository
    missing = _missing_browse_row(album_id=2, title="Needle Album", category="main_library", artist="Alias")
    missing["track_title"] = "Needle Track"
    missing["file_private_path"] = "C:/Private Directory/Needle File.flac"
    excluded = _missing_browse_row(album_id=3, title="Needle Album", category="hoard")
    unrelated = _missing_browse_row(album_id=4, title="Other Album", category="main_library")
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: {
        "alias_to_canonical": {"Alias": "Canonical"},
        "canonical_to_aliases": {"Canonical": ["Alias"]},
    })
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: _partitioned_search_rows(
            missing_rows=[missing, excluded, unrelated]
        ),
    )

    payload = repository.build_search_payload(query_params={
        "q": query, "all_artists": "1" if all_artists else "0", "category": ["main_library"],
    })

    assert payload["album_count"] == 1
    assert payload["artist_count"] == 1
    assert [(row["artist"], row["count"]) for row in payload["artists_sidebar"]] == [("Canonical", 1)]
    assert [group["artist"] for group in payload["artist_groups"]] == ["Canonical"]
    album = payload["artist_groups"][0]["albums"][0]
    assert album["key"] == "missing-2"
    assert album["album_artist"] == "Alias"
    assert album["inventory_status"] == "missing"
    assert album["tracks"] == []
    assert album["_file_entries"] == []
    assert "Private Directory" not in json.dumps(payload)


@pytest.mark.parametrize("credit_source", ["metadata", "persisted_membership"])
def test_selected_artist_missing_album_search_preserves_featured_artist_matches(
    monkeypatch, missing_album_browse_repository, credit_source,
):
    repository = missing_album_browse_repository
    active = _browse_album_row(
        artist="Primary Artist", album_id=1, album_key="active-collaboration", title="Active Collaboration",
    )
    active["album_metadata"]["artists"] = ["Primary Artist", "Guest Singer"]
    collaboration = _missing_browse_row(
        artist="Primary Artist", album_id=2, title="Missing Collaboration", category="main_library",
    )
    if credit_source == "metadata":
        collaboration["album_metadata"]["artists"] = ["Primary Artist", "Guest Singer"]
    else:
        collaboration["album_featured_artist_names"] = ["Guest Singer"]
    unrelated = _missing_browse_row(
        artist="Primary Artist", album_id=3, title="Unrelated Solo Album", category="main_library",
    )
    monkeypatch.setattr(
        repository,
        "_load_search_rows",
        lambda *_args, **_kwargs: _partitioned_search_rows(
            [active], [collaboration, unrelated]
        ),
    )

    payload = repository.build_selected_artist_payload(query_params={
        "artist": "Primary Artist", "q": "Guest Singer", "category": ["main_library"],
        "primary_filter": "0", "omit_sidebar": "1",
    })

    albums = [album for group in payload["primary_artist_groups"] for album in group["albums"]]
    assert {album["key"] for album in albums} == {"active-collaboration", "missing-2"}
    assert payload["album_count"] == 2
    missing = next(album for album in albums if album["key"] == "missing-2")
    assert missing["album_artist"] == "Primary Artist"
    assert missing["artists"] == collaboration["album_metadata"]["artists"]
    assert "album_featured_artist_names" not in missing
    assert missing["tracks"] == []
    assert missing["_file_entries"] == []


@pytest.mark.parametrize(
    ("query", "expected_keys"),
    [
        ("Signal Family Lead", ["signal family lead"]),
        ("Signal  Family Lead", ["signal family lead"]),
        ("Signal Family Alias", ["signal family alias", "signal family lead"]),
        ("Unrelated", []),
        ("Signal%Lead", ["signal family lead"]),
        ("Signal_Family Lead", []),
    ],
)
def test_full_search_artist_keys_share_collapsed_identity_without_rewriting_display(query, expected_keys):
    from music_app.services import library_browse_postgres as browse_module

    class Cursor:
        def fetchall(self):
            return []

    class Connection:
        def execute(self, _sql, params):
            self.params = params
            return Cursor()

    connection = Connection()
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
    )
    canonical = "Signal  Family Lead"
    aliases = [canonical, "Signal  Family Alias"] if "Alias" in query else [canonical]
    repository._load_search_rows(
        query,
        browse_module._root_sidebar_view_state({"category": ["main_library", "new_arrivals", "hoard"]}),
        alias_to_canonical={alias: canonical for alias in aliases},
        canonical_to_aliases={canonical: aliases},
        include_missing=True,
        connection=connection,
    )
    assert connection.params["search_artist_keys"] == expected_keys
    assert connection.params["query_like"] == f"%{query}%"


def test_active_only_search_preview_skips_missing_artist_key_expansion(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    class Cursor:
        def fetchall(self):
            return []

    class Connection:
        def __init__(self):
            self.params = None

        def execute(self, _sql, params=None):
            self.params = dict(params or {})
            return Cursor()

    connection = Connection()
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
    )
    monkeypatch.setattr(
        browse_module,
        "_missing_album_search_artist_keys",
        lambda *_args, **_kwargs: pytest.fail(
            "active-only search preview expanded missing-album artist keys"
        ),
    )

    repository._load_search_rows(
        "Devin",
        browse_module._root_sidebar_view_state({"category": ["main_library"]}),
        include_missing=False,
        connection=connection,
    )

    assert connection.params["search_artist_keys"] == []


@pytest.mark.parametrize(
    ("query", "expected_prefilter_query", "expects_prefilter"),
    [
        ("Студийные записи", "Студийные записи", True),
        ("a", None, False),
        ("Signal%Lead", None, False),
        ("Signal_Lead", None, False),
    ],
)
def test_search_preview_uses_locale_independent_prefilter_only_for_literal_queries(
    query, expected_prefilter_query, expects_prefilter
):
    from music_app.services import library_browse_postgres as browse_module

    class Cursor:
        def fetchall(self):
            return []

    class Connection:
        def execute(self, sql, params):
            self.sql = str(sql)
            self.params = dict(params)
            return Cursor()

    connection = Connection()
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
    )

    repository._load_search_rows(
        query,
        browse_module._root_sidebar_view_state(
            {"category": ["main_library", "new_arrivals", "hoard"]}
        ),
        include_missing=False,
        connection=connection,
    )

    normalized_sql = " ".join(connection.sql.casefold().split())
    assert connection.params.get("query_utf8_prefilter") == expected_prefilter_query
    assert (
        "library.search_utf8_hex(lower(btrim(coalesce(library.local_tracks.title, ''))))"
        in normalized_sql
    ) is expects_prefilter
    assert (
        "library.search_utf8_hex(lower(coalesce(library.local_track_files.private_path, '')))"
        in normalized_sql
    ) is expects_prefilter


@pytest.mark.parametrize(
    ("query", "expects_path_prefilter"),
    [
        ("neal morse", False),
        ("Neal Morsé", False),
        ("Студийные записи", True),
        ("Björk", True),
        ("ab", True),
    ],
)
def test_search_preview_matches_file_names_through_their_name_index_when_the_query_has_trigrams(
    query, expects_path_prefilter
):
    """Neal Morse search (owner, 2026-12-09): the UTF-8 hex prefilter over the whole path matched every file under
    a matching folder, and its hex trigrams are common to almost every path, so it read posting lists that grow with
    the library (1.6k pages for 612 files on the owner's library). A query with three ASCII letters or digits in a
    row has trigrams in every locale, so the file-name trigram indexes serve it; any other query keeps the prefilter."""
    from music_app.services import library_browse_postgres as browse_module

    class Cursor:
        def fetchall(self):
            return []

    class Connection:
        def execute(self, sql, params):
            self.sql = str(sql)
            self.params = dict(params)
            return Cursor()

    connection = Connection()
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
    )

    repository._load_search_rows(
        query,
        browse_module._root_sidebar_view_state({"category": ["main_library"]}),
        include_missing=False,
        connection=connection,
    )

    normalized_sql = " ".join(connection.sql.casefold().split())
    assert connection.params.get("query_utf8_prefilter") == query
    assert "library.search_utf8_hex(lower(btrim(coalesce(library.local_tracks.title, ''))))" in normalized_sql
    assert (
        "library.search_utf8_hex(lower(coalesce(library.local_track_files.private_path, '')))"
        in normalized_sql
    ) is expects_path_prefilter


def test_search_preview_loader_partitions_active_and_missing_rows_from_one_execute():
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
        _root_sidebar_view_state,
    )

    active = {"search_partition": "active", "album_id": 1, "album_key": "active-1"}
    missing = {"search_partition": "missing", "album_id": 2, "album_key": "missing-2"}
    duplicate_missing = {
        "search_partition": "missing",
        "album_id": 1,
        "album_key": "active-1",
    }

    class Cursor:
        def fetchall(self):
            return [active, missing, duplicate_missing]

    class Connection:
        def __init__(self):
            self.executions = []

        def execute(self, sql, params=None):
            self.executions.append((str(sql), dict(params or {})))
            return Cursor()

    connection = Connection()
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: connection,
    )

    rows = repository._load_search_rows(
        "Needle",
        _root_sidebar_view_state({"category": ["main_library"]}),
        connection=connection,
    )

    assert len(connection.executions) == 1
    assert list(rows) == [active]
    assert rows.missing_album_rows == [missing]


def test_search_preview_loader_skips_utf8_prefilter_before_helper_migration(monkeypatch):
    import music_app.services.library_browse_postgres as browse
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
        _root_sidebar_view_state,
    )

    class Cursor:
        def __init__(self, row=None):
            self.row = row

        def fetchone(self):
            return self.row

        def fetchall(self):
            return []

    class Connection:
        def __init__(self):
            self.search_sql = ""
            self.rolled_back = False
            self.helper_attempts = 0

        def execute(self, sql, _params=None):
            normalized = " ".join(str(sql).casefold().split())
            if "library.search_utf8_hex" in normalized:
                self.helper_attempts += 1
                error = RuntimeError(
                    "function library.search_utf8_hex(text) does not exist"
                )
                error.sqlstate = "42883"
                raise error
            self.search_sql = normalized
            return Cursor()

        def rollback(self):
            self.rolled_back = True

    monkeypatch.setattr(browse, "_SEARCH_UTF8_FALLBACK_DATABASES", set())
    connection = Connection()
    repository = PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
    })

    repository._load_search_rows(
        "Needle",
        _root_sidebar_view_state({"category": ["main_library"]}),
        connection=connection,
    )
    repository._load_search_rows(
        "Needle",
        _root_sidebar_view_state({"category": ["main_library"]}),
        connection=connection,
    )

    assert "library.search_utf8_hex" not in connection.search_sql
    assert connection.rolled_back is True
    assert connection.helper_attempts == 1


def test_search_preview_sql_shares_candidates_for_active_and_missing_partitions():
    from music_app.services.library_browse_postgres import _search_preview_sql

    sql = " ".join(_search_preview_sql().casefold().split())

    assert "'active'::text as search_partition" in sql
    assert "'missing'::text as search_partition" in sql
    assert "library.local_albums.title" in sql
    assert "library.local_artists.name" in sql
    assert "library.local_albums.metadata ->> 'album_artist'" in sql
    assert "library.local_artists.artist_key = any(%(search_artist_keys)s::text[])" in sql
    assert "jsonb_array_elements_text" in sql
    assert "library.local_album_featured_artists" in sql
    assert "library.local_tracks.title" in sql
    assert "library.local_track_files.private_path" in sql
    assert "search_raw_artist" in sql
    assert "regexp_replace(coalesce(library.local_track_files.private_path" in sql
    assert "'\\.[^.]*$'" in sql
    assert "%(query_like)s" in sql
    assert sql.count("search_candidate_album_ids as materialized") == 1
    assert "missing_album_ids as materialized" in sql
    assert "from search_candidate_album_ids" in sql
    assert "library.local_track_files.scan_cache_stale is true" in sql
    assert "keyed.track_id = candidate_track.id and keyed.scan_cache_stale is false offset 0" in sql
    assert "library.library_roots.root_kind" in sql
    assert "missing_album_featured_artists" in sql
    assert "file_private_path" in sql
    assert "like lower(%(query_like)s) escape ''" in sql


@pytest.mark.parametrize("all_artists", [False, True])
def test_search_reuses_consolidated_missing_partition_without_standalone_load(
    monkeypatch, missing_album_browse_repository, all_artists,
):
    repository = missing_album_browse_repository
    active = _browse_album_row(
        artist="Canonical",
        album_id=1,
        album_key="active-needle",
        title="Active Needle",
    )
    missing = _missing_browse_row(
        artist="Alias",
        album_id=2,
        title="Missing Needle",
        category="main_library",
    )

    class SearchRows(list):
        pass

    rows = SearchRows([active])
    rows.missing_album_rows = [missing]
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: {
        "alias_to_canonical": {"Alias": "Canonical"},
        "canonical_to_aliases": {"Canonical": ["Alias"]},
        "projection_stale_reason": "",
    })
    monkeypatch.setattr(repository, "_load_search_rows", lambda *_args, **_kwargs: rows)
    monkeypatch.setattr(
        repository,
        "_load_missing_album_rows",
        lambda **_kwargs: pytest.fail("search issued a standalone missing-album query"),
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])

    payload = repository.build_search_payload(query_params={
        "q": "Needle",
        "all_artists": "1" if all_artists else "0",
        "category": ["main_library"],
    })

    assert payload["album_count"] == 2
    assert {group["artist"] for group in payload["artist_groups"]} == {"Canonical"}
    assert {
        album["key"]
        for group in payload["artist_groups"]
        for album in group["albums"]
    } == {"active-needle", "missing-2"}
    assert "Private" not in json.dumps(payload)

@pytest.mark.parametrize("family_artist, aliases, expected_primary", [
    ("Neal Morse", {}, ["Deep Water"]),
    ("Neal", {"Neal": ["Neal Morse"]}, ["Deep Water"]),
    ("Unrelated Artist", {}, []),
])
def test_postgres_requested_related_artist_keeps_albums_under_artist_name_query(monkeypatch, family_artist, aliases, expected_primary):
    from music_app.services import library_browse_postgres as browse_module

    cosmic = _browse_album_row(artist="Cosmic Cathedral", album_id=10, album_key="cosmic-deep-water", title="Deep Water")
    neal = _browse_album_row(artist="Neal Morse", album_id=11, album_key="neal-one", title="One")
    monkeypatch.setattr(browse_module, "_selected_artist_family_context_from_state", lambda *_args, **_kwargs: {
        "family_artists": [family_artist], "alias_to_canonical": {"Neal Morse": family_artist} if aliases else {}, "canonical_to_aliases": aliases,
    })
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(repository._inventory_repository, "load_support_state", lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}})
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: {
        "alias_to_canonical": {"Neal Morse": family_artist} if aliases else {},
        "canonical_to_aliases": aliases,
    })
    monkeypatch.setattr(repository, "_load_search_rows", lambda *_args, **_kwargs: [neal])
    monkeypatch.setattr(repository, "_load_selected_artist_preview_rows", lambda *_args, **_kwargs: [cosmic])
    monkeypatch.setattr(repository, "_load_artist_preview_rows", lambda *_args, **_kwargs: [neal])
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    monkeypatch.setattr(repository, "queue_settings_projection_prewarm", lambda: None)
    payload = repository.build_selected_artist_payload(query_params={
        "surface": "albums", "q": "Neal Morse", "artist": "Cosmic Cathedral", "omit_sidebar": "1",
        "gallery_scope": "all", "category": ["main_library", "new_arrivals", "hoard"],
    }, library_state={})
    assert payload["selected_artist"] == "Cosmic Cathedral"
    assert payload["search_context"]["committed_query"] == "Neal Morse"
    assert [album["name"] for group in payload["primary_artist_groups"] for album in group["albums"]] == expected_primary
    assert [album["name"] for group in payload["family_artist_groups"] for album in group["albums"]] == (["One"] if expected_primary else [])


@pytest.mark.parametrize("search_artist", ["Simone Simons", "Simone Alias"])
def test_selected_artist_query_family_excludes_guest_albums_without_broadening_search(monkeypatch, search_artist):
    from music_app.services import library_browse_postgres as browse_module

    primary = _browse_album_row(artist="Ayreon", album_id=31, album_key="ayreon-own", title="Ayreon Album")
    owned = _browse_album_row(artist="Simone Simons", album_id=32, album_key="simone-own", title="Simone Album")
    shared = _browse_album_row(artist="Simone Simons", album_id=33, album_key="shared", title="Genuine Shared Release")
    shared["album_metadata"] = {"album_artist": "Simone Simons / Shared Partner", "artists": ["Simone Simons", "Shared Partner"]}
    guest = _browse_album_row(artist="Simone Simons", album_id=34, album_key="charlotte-obsession", title="The Obsession")
    guest["album_metadata"] = {"album_artist": "Charlotte Wessels", "artists": ["Charlotte Wessels"]}
    unmatched = _browse_album_row(artist="Simone Simons", album_id=35, album_key="unmatched", title="Outside Search Scope")
    for row in (owned, shared, guest, unmatched):
        row["artist_id"] = 2
    aliases = {"Simone Alias": "Simone Simons"} if search_artist != "Simone Simons" else {}
    canonical_aliases = {"Simone Simons": ["Simone Alias"]} if aliases else {}
    search_rows = [{**row, "artist_name": search_artist} for row in (owned, shared, guest)]
    monkeypatch.setattr(browse_module, "_selected_artist_family_context_from_state", lambda *_args, **_kwargs: {
        "family_artists": ["Simone Simons"], "alias_to_canonical": aliases, "canonical_to_aliases": canonical_aliases,
    })
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(repository._inventory_repository, "load_support_state", lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}})
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: {"alias_to_canonical": aliases, "canonical_to_aliases": canonical_aliases})
    # The real payload builder canonicalizes these rows: artist_id becomes None,
    # while source_artist_id retains the identity used by fresh family rows.
    monkeypatch.setattr(repository, "_load_search_rows", lambda *_args, **_kwargs: search_rows)
    monkeypatch.setattr(repository, "_load_selected_artist_preview_rows", lambda *_args, **_kwargs: [primary])
    family_loads = []

    def load_family_rows(artists, view_state, **kwargs):
        family_loads.append((list(artists), kwargs.get("family_only")))
        return [owned, shared, unmatched]

    monkeypatch.setattr(repository, "_load_artist_preview_rows", load_family_rows)
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    monkeypatch.setattr(repository, "queue_settings_projection_prewarm", lambda: None)
    payload = repository.build_selected_artist_payload(query_params={
        "surface": "albums", "q": "Simone Simons", "artist": "Ayreon", "omit_sidebar": "1",
        "related_artist": "Simone Simons",
        "gallery_scope": "all", "category": ["main_library", "new_arrivals", "hoard"],
    }, library_state={})

    family_albums = {album["key"] for group in payload["family_artist_groups"] for album in group["albums"]}
    assert family_albums == {"simone-own", "shared"}
    assert len(family_loads) == 1
    assert set(family_loads[0][0]) == {"Simone Simons", *canonical_aliases.get("Simone Simons", [])}
    assert family_loads[0][1] is True
    assert payload["selected_artist"] == "Ayreon"
    assert payload["search_context"]["committed_query"] == "Simone Simons"


@pytest.mark.parametrize("raw_album,expected", [("", ""), (None, "Inferred Album")])
def test_track_inventory_preserves_raw_blank_album_before_inferred_membership(monkeypatch, raw_album, expected):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    track_path = "C:/Music/Artist/Inferred Album/02 - Song.mp3"
    file_entry = {"path": track_path}
    if raw_album is not None:
        file_entry["album"] = raw_album
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://test/isolated"},
        connect=lambda _url: None,
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(repository, "_load_album_rows_by_track_paths", lambda _paths: [{
        "file_private_path": track_path, "album_title": "Inferred Album",
        "track_title": "Song", "file_entry": file_entry,
    }])

    entries = repository.build_track_file_entries_by_paths({track_path})
    assert entries[track_path]["album"] == expected


class _CountingAliasMap(dict):
    def __init__(self, values):
        super().__init__(values)
        self.iterations = 0

    def items(self):
        self.iterations += 1
        return super().items()


def test_expanded_artist_batch_reuses_first_match_lookup_without_changing_output():
    from music_app.services import library_browse_postgres as browse_module
    from music_app.services.library_inventory_postgres import local_inventory_identity_key

    aliases = {
        "Signal  Lead": "First",
        "signal lead": "Second",
        "Ghost": None,
        "Guest": "Guest Canonical",
        "Morse, Portnoy & George": "Credit Canonical",
    }
    reverse = {"First": ["First Alias", " first  alias "], "Second": ["Second Alias"]}
    artists = ["SIGNAL LEAD", "signal lead", "GHOST", "Unknown", "GUEST", "Morse Portnoy & George"]
    expected = []
    seen = set()
    for artist in artists:
        for value in browse_module._expanded_artist_names(artist, aliases, reverse):
            key = local_inventory_identity_key(value)
            if key not in seen:
                seen.add(key)
                expected.append(value)
    assert expected == ["First", "First Alias", "Second", "Second Alias", "GHOST", "Unknown", "Guest Canonical", "Morse Portnoy & George"]

    counted = _CountingAliasMap(aliases)
    assert browse_module._expanded_artist_name_list(artists, counted, reverse) == expected
    assert counted.iterations == 1, "Normalized misses must share one first-match lookup per batch"
    counted["Signal  Lead"] = "Fresh First"
    assert browse_module._expanded_artist_name_list(["SIGNAL LEAD"], counted, reverse) == ["Fresh First"]
    assert counted.iterations == 2, "A later batch must see changed aliases rather than a global cache"

    exact = _CountingAliasMap(aliases)
    assert browse_module._expanded_artist_name_list([], exact, reverse) == []
    assert browse_module._expanded_artist_name_list(["signal lead", "Guest"], exact, reverse) == ["Second", "Second Alias", "Guest Canonical"]
    assert exact.iterations == 0, "Empty and exact-only batches do not need a fallback map"
    assert browse_module._expanded_artist_name_list(["Ghost"], exact, reverse) == ["Ghost"]
    assert exact.iterations == 1, "An exact key mapped to None must retain normalized fallback semantics"


def test_non_album_visible_alias_expansion_preserves_separate_collision_precedence(monkeypatch):
    from music_app.services import library_browse_postgres as browse_module

    aliases = _CountingAliasMap({"Signal  Lead": "First", "signal lead": "Second"})
    lookups = []
    original = browse_module._canonical_artist_name

    def record_lookup(artist, alias_to_canonical, *, normalized_alias_to_canonical=None):
        lookups.append(normalized_alias_to_canonical)
        return original(artist, alias_to_canonical, normalized_alias_to_canonical=normalized_alias_to_canonical)

    monkeypatch.setattr(browse_module, "_canonical_artist_name", record_lookup)
    rows = [
        _inventory_non_album_candidate(
            track_id=index, title=f"Loose {index}", private_path=rf"D:\Music\SIGNAL LEAD\Loose {index}.flac",
            track_number=index, raw_album_artist="SIGNAL LEAD",
        )
        for index in (1, 2)
    ]
    entries = browse_module._non_album_entries_from_inventory_candidates(
        rows, visible_library_categories=[], alias_to_canonical=aliases, canonical_to_aliases={},
        visible_artist_names=["SIGNAL LEAD", "Other Visible", "Third Visible"],
    )
    assert len(entries) == 2
    assert [entry["album_artist"] for entry in entries] == ["Second", "Second"]
    assert aliases.iterations == 2, "Build each distinct collision-policy lookup only once"
    assert len(lookups) == 5
    assert lookups[0] is lookups[1] is lookups[2]
    assert lookups[0]["signal lead"] == "First"
    assert lookups[3] is lookups[4]
    assert lookups[3]["signal lead"] == "Second"
    assert lookups[0] is not lookups[3]


@pytest.mark.parametrize("roles", [
    ("owner", "featured_member", "featured_track_artist"),
    ("featured_track_artist",),
])
def test_exact_artist_full_search_passes_guest_rows_for_featured_on_classification(monkeypatch, missing_album_browse_repository, roles):
    repository = missing_album_browse_repository
    rows = []
    for album_id, role in enumerate(roles, 1):
        row = _browse_album_row(artist='Control Signal Lead', album_id=album_id, album_key=role, title=role)
        row['album_featured_artists'] = [{
            'artist_id': 2, 'artist_name': 'Control Signal Partner',
            'artist_sort_name': 'Control Signal Partner', 'featured_kind': role,
        }]
        rows.append(row)
    monkeypatch.setattr(repository, '_load_exact_artist_match', lambda *_args, **_kwargs: 'Control Signal Partner')
    monkeypatch.setattr(repository, '_load_search_rows', lambda *_args, **_kwargs: rows)
    selected_rows = []

    def selected_payload(**kwargs):
        selected_rows.extend(kwargs['_selected_artist_preview_rows'])
        return {'selected_artist': 'Control Signal Partner', 'primary_artist_groups': [],
                'family_artist_groups': [], 'search_context': {}}

    monkeypatch.setattr(repository, 'build_selected_artist_payload', selected_payload)
    # Search reads the relationships already published by reconciliation.
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **kwargs: {
        "alias_to_canonical": {'Control Signal Partner': 'Control Signal Partner'},
        "canonical_to_aliases": {'Control Signal Partner': ['Control Signal Partner']},
        "projection_stale_reason": "",
    })
    repository.build_search_payload(query_params={'q': 'Control Signal Partner'})
    assert [row['album_key'] for row in selected_rows] == list(roles)

def test_root_startup_membership_materializes_shared_eligibility_once():
    from music_app.services import library_browse_postgres as browse
    sql = browse._root_gallery_membership_sql()
    assert browse._eligible_album_tracks_cte_sql(materialized=True, aggregate_tracks=False) in sql
    assert 'eligible_album_tracks as not materialized' not in sql


def test_postgres_cover_variant_queue_uses_local_revision_cache(monkeypatch):
    from music_app.services import covers as covers_module
    from music_app.services.library_browse_postgres import _queue_display_cover_variants_for_groups

    queued: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        covers_module,
        "queue_cover_display_variant_generation",
        lambda source_path, *, cache_root, max_size, revision: queued.append(
            (str(source_path), str(cache_root), revision)
        ),
    )

    _queue_display_cover_variants_for_groups(
        {"DATA_DIR": r"C:\AlbumHavenData"},
        [{"albums": [{"cover_path": r"N:\Music\Artist\Album\cover.jpg", "cover_revision": "d" * 64}]}],
        limit=1,
    )

    assert queued == [
        (
            r"N:\Music\Artist\Album\cover.jpg",
            str(Path(r"C:\AlbumHavenData") / "display-cover-cache"),
            "d" * 64,
        )
    ]


@pytest.mark.parametrize("mode", ["album_folders", "custom"])
def test_postgres_cover_variant_queue_honors_storage_policy_without_revision(monkeypatch, tmp_path, mode):
    from music_app.services import covers as covers_module
    from music_app.services.generated_preview_storage import preview_storage_policy_from_mapping
    from music_app.services.library_browse_postgres import (
        _queue_display_cover_variants_for_groups,
    )

    queued: list[tuple[str, str, str | None]] = []
    monkeypatch.setattr(
        covers_module,
        "queue_cover_display_variant_generation",
        lambda source_path, *, cache_root, max_size, revision=None, **_kwargs: queued.append(
            (str(source_path), str(cache_root), revision)
        ),
    )

    policy = preview_storage_policy_from_mapping({
        "mode": mode, "active_root": str(tmp_path / "ssd"),
    })

    _queue_display_cover_variants_for_groups(
        {
            "DATA_DIR": r"C:\AlbumHavenData",
            "_GENERATED_PREVIEW_STORAGE_POLICY": policy,
        },
        [{"albums": [{"cover_path": r"N:\Music\Artist\Album\Art\Front.jpg"}]}],
        limit=1,
    )

    assert queued == [
        (
            r"N:\Music\Artist\Album\Art\Front.jpg",
            str(policy.write_cache_root(Path(r"N:\Music\Artist\Album\Art\Front.jpg"))),
            None,
        )
    ]


def test_live_search_alias_fallback_uses_compact_source_without_full_projection(monkeypatch):
    from music_app.services import relation_projection_postgres as projection
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    def reject_full_work(*args, **kwargs):
        pytest.fail('cold search must not load full joined relation source or build family projections')
    monkeypatch.setattr(projection, 'load_relation_source_rows_sql', reject_full_work)
    monkeypatch.setattr(projection, 'build_relation_views_from_postgres_rows', reject_full_work)
    queries = []
    class Connection:
        def execute(self, sql):
            queries.append(sql)
            return self
        def fetchall(self):
            return [dict(album_id=1, owner_artist_name='Artist', album_artist='Artist',
                         member_artist_name='Artist')]
    repository = PostgresLibraryBrowseRepository(
        {'ALBUM_HAVEN_APP_DATABASE_URL': 'postgresql://unused'},
        connect=lambda _: Connection(),
    )
    result = repository._load_live_relation_alias_maps(connection=Connection())
    assert result['alias_to_canonical'] == {'Artist': 'Artist'}
    assert result['canonical_to_aliases'] == {'Artist': ['Artist']}
    assert result['projection_stale_reason'] == 'live_fallback'
    assert len(queries) == 1


def test_live_compact_alias_source_matches_full_join_for_multiroot_inventory(watcher_repair_inventory):
    from music_app.services import relation_projection_builder as builder
    from music_app.services import relation_projection_postgres as projection
    from tests.e2e.support import isolatedPostgres

    fixture = watcher_repair_inventory
    entries = [fixture.entry(f'Collective/Album/{index:02}.flac',
                             artist=('Owner', 'Guest', 'Owner feat. Guest')[index % 3])
               for index in range(12)]
    entries.append(fixture.entry('Other/Album/01.flac', root=1, artist='OWNER', album='Other'))
    fixture.seed(*entries)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute('update library.local_track_files set relative_path = %s where private_path = %s',
                           ('../invalid.flac', entries[0]['path']))
        connection.execute("update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true'::jsonb) where private_path = %s",
                           (entries[1]['path'],))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        full_rows = list(connection.execute(projection.load_relation_source_rows_sql()).fetchall())
        compact_rows = list(connection.execute(projection.load_relation_alias_source_rows_sql()).fetchall())
    assert len(compact_rows) < len(full_rows), (
        'compact source must avoid the full source membership/location fanout'
    )
    expected = builder.build_postgres_relation_views(full_rows)
    actual = builder.build_postgres_relation_alias_views(compact_rows)
    for key in ('alias_to_canonical', 'canonical_to_aliases', 'artists_sidebar'):
        assert actual[key] == expected[key]


def _reconcile_watched_track(fixture, observed, *, siblings=(), config=None):
    """The live watcher's commit for one observed track (targeted reconciliation).
    It also rereads the track's album folder, so the siblings' tags are its tags."""
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    by_path = {str(Path(entry['path']).resolve()): entry for entry in (*siblings, observed)}
    result = TargetedLibraryReconciler(
        config or fixture.config,
        repository=fixture.adapter,
        root_definitions=fixture.roots,
        metadata_reader=lambda path: {**by_path[str(Path(path).resolve())], 'path': str(path)},
        wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(
        root_id=fixture.roots[0]['id'], paths=(Path(observed['path']),),
        deleted_paths=(), deleted_subtrees=(), moves=(),
    ))
    assert result.revision > 0


def _run_queued_projection_refresh(fixture):
    """The background refresh a watcher commit queues."""
    from music_app.services import gallery_projection_postgres as gallery
    from tests.e2e.support import isolatedPostgres

    gallery.ensure_gallery_projection_ready(fixture.config, connect=isolatedPostgres._connect)


def _published_relation_projection(fixture):
    from music_app.services import relation_projection_postgres as projections
    from tests.e2e.support import isolatedPostgres

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return projections._relation_projection_scan_cache_from_row(
            connection.execute(projections._load_relation_projection_sql()).fetchone()
        )


def _forbid_full_relation_rebuild(monkeypatch, message):
    from music_app.services import relation_projection_postgres as projections
    from music_app.services import scan_cache_persistence as persistence

    def unexpected(*args, **kwargs):
        pytest.fail(message)

    for module in (persistence, projections):
        for name in ('build_relation_views_from_postgres_rows', 'replace_artist_family_projection_in_transaction',
                     'replace_artist_search_projection_in_transaction'):
            monkeypatch.setattr(module, name, unexpected)


def _damage_current_artist_search_projection(connection, search_state):
    # Search reads the current-semantics entries (migration 0111), not the legacy table.
    if search_state == 'missing':
        connection.execute('delete from library.local_artist_search_projection_current_entries')
    else:
        connection.execute(
            "update library.local_artist_search_projection_current_entries "
            "set canonical_artist_name = canonical_artist_name || ' (stale)'"
        )


@pytest.mark.parametrize('search_state', ['ready', 'missing', 'stale'])
@pytest.mark.parametrize('change', ['unchanged', 'cover_only'])
def test_live_watcher_event_without_relation_changes_keeps_published_families(
    watcher_repair_inventory, monkeypatch, default_empty_relation_alias_projection, change, search_state,
):
    """A watcher event that leaves relation inputs alone (a rescan of an unchanged
    track, or a new folder cover) keeps the published families and their publication
    marker, and nothing rebuilds relations: not the watcher's commit, not the refresh
    it queues. A damaged artist search stays reported for start-up reconciliation."""
    from music_app.services import relation_projection_postgres as projections
    from tests.e2e.support import isolatedPostgres

    fixture = watcher_repair_inventory
    _read_real_relation_alias_maps(monkeypatch, default_empty_relation_alias_projection)
    album, split, repository = _seed_typo_family(fixture)
    before = _published_relation_projection(fixture)
    sidebar_before = _sidebar_counts(repository.build_projected_root_sidebar_payload())
    if search_state != 'ready':
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            _damage_current_artist_search_projection(connection, search_state)
    observed, siblings, config = split[1], split, fixture.config
    if change == 'cover_only':
        # Not the split folder: a cover shared by two albums is ambiguous and dropped.
        observed, siblings = album('Rhapsody of Fire/Other/01.flac', 'Rhapsody of Fire', 'Other Album'), ()
        Path(observed['path']).with_name('cover.jpg').write_bytes(b'cover fixture')
        config = {**fixture.config, 'IMAGE_EXTENSIONS': {'.jpg'}}
    _forbid_full_relation_rebuild(monkeypatch, 'a watcher event with unchanged relation inputs must not rebuild relations')

    def assert_families_kept():
        current = _published_relation_projection(fixture)
        assert not projections.relation_projection_stale_reason(current)
        # The commit published its own album: nothing waits in the journal for a later drain.
        assert not current['normalized_relation_dirty']
        assert current['relation_views'] == before['relation_views']
        assert current['relation_projection'] == before['relation_projection']
        assert current['relations_last_built'] == before['relations_last_built']
        published = repository._load_relation_alias_maps()
        assert published['alias_to_canonical'].get('Rhapsody of Fyre') == 'Rhapsody of Fire'
        # A damaged search is never masked: it stays reported until start-up reconciles it.
        assert bool(projections.artist_search_projection_stale_reason(current)) is (search_state != 'ready')

    _reconcile_watched_track(fixture, observed, siblings=siblings, config=config)
    assert_families_kept()
    _run_queued_projection_refresh(fixture)
    assert_families_kept()
    if change == 'cover_only':
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            cover = connection.execute(
                "select cover_path from library.local_albums where title = 'Other Album'"
            ).fetchone()['cover_path']
        assert Path(cover).name == 'cover.jpg'
    assert _sidebar_counts(repository.build_projected_root_sidebar_payload()) == sidebar_before


@pytest.mark.parametrize('search_state', ['missing', 'stale'])
def test_live_damaged_search_stays_reported_until_startup_reconciliation(
    watcher_repair_inventory, monkeypatch, default_empty_relation_alias_projection, search_state,
):
    """A damaged artist search is not repaired behind the user's back: after a watcher
    event, readiness serves the stored relation rows and asks for reconciliation
    (FTC-GALLERY-STARTUP-005Q) without rebuilding; start-up's explicit reconciliation
    then repairs search and keeps the families."""
    from music_app.services import relation_projection_postgres as projections
    from music_app.services.scoped_relation_projection import initialize_scoped_relation_projection
    from tests.e2e.support import isolatedPostgres

    fixture = watcher_repair_inventory
    _read_real_relation_alias_maps(monkeypatch, default_empty_relation_alias_projection)
    _album, split, repository = _seed_typo_family(fixture)
    before = _published_relation_projection(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        _damage_current_artist_search_projection(connection, search_state)
    with monkeypatch.context() as patch:
        _forbid_full_relation_rebuild(patch, 'only start-up reconciliation may rebuild a damaged search')
        _reconcile_watched_track(fixture, split[1], siblings=split)
        served = projections.ensure_relation_projection_ready(fixture.config, connect=isolatedPostgres._connect)
    assert served['rebuild_reason'] == 'reconciliation_required'
    assert projections.artist_search_projection_stale_reason(_published_relation_projection(fixture))

    initialize_scoped_relation_projection(fixture.config, connect=isolatedPostgres._connect)

    after = _published_relation_projection(fixture)
    assert not projections.relation_projection_readiness_stale_reason(after)
    assert after['relation_views'] == before['relation_views']
    assert repository._load_relation_alias_maps()['alias_to_canonical'].get('Rhapsody of Fyre') == 'Rhapsody of Fire'


def test_live_watcher_artist_change_patches_families_at_once_without_a_rebuild(
    watcher_repair_inventory, monkeypatch, default_empty_relation_alias_projection,
):
    """The watcher patches the changed album's relations in its own transaction:
    the new artist shows at once, the publication marker stays, and neither the
    commit nor the refresh it queues rebuilds the library's relations."""
    from music_app.services import relation_projection_postgres as projections
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from tests.e2e.support import isolatedPostgres

    fixture = watcher_repair_inventory
    _read_real_relation_alias_maps(monkeypatch, default_empty_relation_alias_projection)
    entry = fixture.entry('Owner/Album/01.flac')
    fixture.seed(entry)
    projections.ensure_relation_projection_ready(fixture.config, connect=isolatedPostgres._connect)
    _run_queued_projection_refresh(fixture)
    before = _published_relation_projection(fixture)
    repository = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    _forbid_full_relation_rebuild(monkeypatch, 'a one-album watcher change must not rebuild relations')

    _reconcile_watched_track(fixture, {**entry, 'artist': 'Guest', 'album_artist': 'Guest'})

    patched = _published_relation_projection(fixture)
    assert not projections.relation_projection_readiness_stale_reason(patched)
    assert patched['relation_projection'] == before['relation_projection']
    assert 'Guest' in json.dumps(patched['relation_views'])
    assert 'Guest' in repository._load_relation_alias_maps()['alias_to_canonical']
    _run_queued_projection_refresh(fixture)
    sidebar = _sidebar_counts(repository.build_projected_root_sidebar_payload())
    assert sidebar.get('Guest') == 1
    assert 'Owner' not in sidebar


def test_live_targeted_publication_keeps_another_writers_album_change_queued(
    watcher_repair_inventory, monkeypatch,
):
    from contextlib import contextmanager
    from tests.e2e.support import isolatedPostgres

    fixture = watcher_repair_inventory
    entry = fixture.entry('Owner/Album/01.flac')
    other = fixture.entry('Other/Second/01.flac', artist='Other', album='Second')
    fixture.seed(entry, other)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        library_id, other_album_id = connection.execute(
            "select tracks.library_id, tracks.album_id from library.local_track_files files "
            "join library.local_tracks tracks on tracks.id=files.track_id where files.private_path=%s",
            (other['path'],),
        ).fetchone().values()
    journaled = []
    real_connect = fixture.adapter._connect

    class AnotherWriterJournalsMidPublication:
        """Commit another album's journal row right after the publication reads the journal."""

        def __init__(self, connection):
            self._connection = connection

        def __getattr__(self, name):
            return getattr(self._connection, name)

        def execute(self, sql, params=None):
            result = self._connection.execute(sql, params)
            if not journaled and 'local_relation_dirty_albums' in str(sql) and 'album_id>0' in str(sql):
                journaled.append(True)
                with isolatedPostgres._connect(fixture.setup_url) as writer:
                    writer.execute('select library.mark_relation_album_dirty(%s,%s)', (library_id, other_album_id))
            return result

    @contextmanager
    def connect(url):
        with real_connect(url) as connection:
            yield AnotherWriterJournalsMidPublication(connection)

    monkeypatch.setattr(fixture.adapter, '_connect', connect)
    result = fixture.adapter.persist_targeted_inventory_mutation(
        root_id=fixture.roots[0]['id'], active_file_entries={entry['path']: {**entry, 'title': 'Renamed'}},
    )

    assert journaled == [True]
    assert result['inventory_mutation_revision'] > 0
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        queued = connection.execute(
            'select album_id from library.local_relation_dirty_albums where library_id=%s', (library_id,),
        ).fetchall()
    assert [row['album_id'] for row in queued] == [other_album_id]


def _read_real_relation_alias_maps(monkeypatch, real_loader):
    """These live tests read the published projection, not the module's empty stub."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setattr(PostgresLibraryBrowseRepository, "_load_relation_alias_maps", real_loader)


def _seed_typo_family(fixture):
    """"Rhapsody of Fyre" shares an album folder with the more frequent
    "Rhapsody of Fire", so the relation builder makes it a family alias."""
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services import relation_projection_postgres as projections
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from tests.e2e.support import isolatedPostgres

    def album(relative, artist, title):
        return {**fixture.entry(relative, artist=artist, album=title), 'album_artist': artist}

    split = [
        album('Rhapsody of Fire/Split/01.flac', 'Rhapsody of Fire', 'Fire Album'),
        album('Rhapsody of Fire/Split/02.flac', 'Rhapsody of Fyre', 'Fyre Album'),
    ]
    fixture.seed(*split, album('Rhapsody of Fire/Other/01.flac', 'Rhapsody of Fire', 'Other Album'))
    projections.ensure_relation_projection_ready(fixture.config, connect=isolatedPostgres._connect)
    gallery.ensure_gallery_projection_ready(fixture.config, connect=isolatedPostgres._connect)
    repository = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    published = repository._load_relation_alias_maps()
    assert not published['projection_stale_reason']
    assert published['alias_to_canonical'].get('Rhapsody of Fyre') == 'Rhapsody of Fire'
    return album, split, repository


def _sidebar_counts(payload):
    return {entry['artist']: entry['count'] for entry in payload['artists_sidebar']}


def test_live_watcher_event_keeps_families_and_groups_the_found_artist_at_once(
    watcher_repair_inventory, monkeypatch, default_empty_relation_alias_projection,
):
    """Keep last families: after a watcher event, browse keeps the family
    grouped, and the watcher-found artist joins it at once, without waiting
    for a background relation rebuild."""
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services import relation_projection_postgres as projections
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler
    from tests.e2e.support import isolatedPostgres

    fixture = watcher_repair_inventory
    _read_real_relation_alias_maps(monkeypatch, default_empty_relation_alias_projection)
    album, split, repository = _seed_typo_family(fixture)
    # The watcher finds a new artist in the family's album folder.
    found = album('Rhapsody of Fire/Split/03.flac', 'Rhapsody of Fira', 'Fira Album')
    by_path = {str(Path(entry['path']).resolve()): entry for entry in (*split, found)}
    result = TargetedLibraryReconciler(
        fixture.config,
        repository=fixture.adapter,
        root_definitions=fixture.roots,
        metadata_reader=lambda path: {**by_path[str(Path(path).resolve())], 'path': str(path)},
        wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(
        root_id=fixture.roots[0]['id'], paths=(Path(found['path']),),
        deleted_paths=(), deleted_subtrees=(), moves=(),
    ))
    assert result.revision > 0

    # The watcher pass patched the album's relations in its own transaction
    # (owner 2026-11-21): no rebuild is pending, the family keeps its members,
    # and the found artist joins it at once without a reload.
    patched = repository._load_relation_alias_maps()
    assert not patched['projection_stale_reason']
    assert patched['alias_to_canonical'].get('Rhapsody of Fyre') == 'Rhapsody of Fire'
    assert patched['alias_to_canonical'].get('Rhapsody of Fira') == 'Rhapsody of Fire'
    assert repository.canonical_gallery_artist_names(['Rhapsody of Fyre', 'Rhapsody of Fira']) == {
        'Rhapsody of Fyre': 'Rhapsody of Fire', 'Rhapsody of Fira': 'Rhapsody of Fire',
    }
    assert _sidebar_counts(repository.build_root_startup_preview_payload(
        query_params={}, sidebar_only=True,
    )) == {'Rhapsody of Fire': 4}

    # The queued background gallery refresh publishes the same families
    # without rebuilding relations.
    def unexpected_rebuild(*args, **kwargs):
        pytest.fail('patched relations must not be rebuilt by the background gallery refresh')

    monkeypatch.setattr(projections, 'ensure_relation_projection_ready', unexpected_rebuild)
    gallery.ensure_gallery_projection_ready(fixture.config, connect=isolatedPostgres._connect)

    refreshed = repository._load_relation_alias_maps()
    assert not refreshed['projection_stale_reason']
    assert refreshed['alias_to_canonical'].get('Rhapsody of Fira') == 'Rhapsody of Fire'
    assert _sidebar_counts(repository.build_projected_root_sidebar_payload()) == {'Rhapsody of Fire': 4}


def test_live_album_move_keeps_families_without_a_pending_rebuild(
    watcher_repair_inventory, monkeypatch, default_empty_relation_alias_projection,
):
    """An in-app album move patches relations like a watcher event; browse
    keeps the family grouped and the moved album counted."""
    import shutil

    fixture = watcher_repair_inventory
    _read_real_relation_alias_maps(monkeypatch, default_empty_relation_alias_projection)
    album, split, repository = _seed_typo_family(fixture)
    main = Path(fixture.roots[0]['path'])
    source = main / 'Rhapsody of Fire' / 'Split'
    destination = main / 'Rhapsody of Fire' / 'Split (Moved)'
    shutil.move(str(source), str(destination))
    moved_entries = {
        entry['path']: entry
        for entry in (
            album(f"Rhapsody of Fire/Split (Moved)/{Path(original['path']).name}",
                  original['artist'], original['album'])
            for original in split
        )
    }

    persisted = fixture.adapter.persist_moved_album_inventory(
        root_id=fixture.roots[0]['id'],
        active_file_entries=moved_entries,
        moves=({
            'source_path': str(source), 'destination_path': str(destination),
            'source_root_id': fixture.roots[0]['id'], 'destination_root_id': fixture.roots[0]['id'],
            'is_directory': True,
        },),
    )
    assert persisted['inventory_mutation_revision'] > 0

    # The move patches the moved album's relations in its own transaction
    # (owner 2026-11-21), so the family stays grouped with no rebuild pending.
    patched = repository._load_relation_alias_maps()
    assert not patched['projection_stale_reason']
    assert patched['alias_to_canonical'].get('Rhapsody of Fyre') == 'Rhapsody of Fire'
    assert _sidebar_counts(repository.build_root_startup_preview_payload(
        query_params={}, sidebar_only=True,
    )) == {'Rhapsody of Fire': 3}


def test_postgres_cover_state_batch_uses_narrow_indexed_path_query():
    from music_app.services import library_browse_postgres as browse_module

    selected_path = r"D:\Music\Artist\Album\01 Song.flac"
    executed: dict[str, object] = {}

    class Cursor:
        def fetchall(self):
            return [
                {
                    "file_private_path": selected_path,
                    "album_cover_path": r"D:\Music\Approved Covers\cover.jpg",
                    "album_metadata": {"cover_revision": "revision-1"},
                    "file_entry": {
                        "remote_cover_url": "https://images.example/cover.jpg",
                    },
                }
            ]

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc, _traceback):
            return False

        def execute(self, sql, params):
            executed["sql"] = " ".join(str(sql).split()).lower()
            executed["params"] = params
            return Cursor()

    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: Connection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )

    entries = repository.build_cover_state_entries_by_paths({selected_path})

    assert entries == {
        selected_path: {
            "cover_path": r"D:\Music\Approved Covers\cover.jpg",
            "cover_revision": "revision-1",
            "remote_cover_url": "https://images.example/cover.jpg",
            "path": selected_path,
        }
    }
    assert executed["params"] == {"track_paths": [selected_path]}
    sql = str(executed["sql"])
    assert "library.local_track_files.private_path = any(%(track_paths)s::text[])" in sql
    assert "join library.local_albums" in sql
    assert "matched_album_ids" not in sql
    assert "ignored_repair_rollup" not in sql
    assert "library.ignored_repairs" not in sql


def test_album_detail_payload_by_id_resolves_current_key_before_loading(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    class Cursor:
        def fetchone(self):
            return {"album_key": "overhead::telepathic minds"}

    class Connection:
        def __init__(self):
            self.calls = []

        def execute(self, statement, params):
            self.calls.append((statement, params))
            return Cursor()

    class ConnectionContext:
        def __init__(self, connection):
            self.connection = connection

        def __enter__(self):
            return self.connection

        def __exit__(self, _exc_type, _exc, _traceback):
            return False

    connection = Connection()
    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: ConnectionContext(connection),
    )
    loaded = []
    monkeypatch.setattr(
        repository,
        "_build_album_detail_payload_with_connection",
        lambda album_key, *, client_surface_class, connection: loaded.append(
            (album_key, client_surface_class, connection)
        ) or {"album_id": 14674, "key": album_key},
    )

    payload = repository.build_album_detail_payload_by_id(14674)

    assert payload == {"album_id": 14674, "key": "overhead::telepathic minds"}
    assert connection.calls[0][1] == {"album_id": 14674}
    assert loaded == [("overhead::telepathic minds", None, connection)]


def test_search_artist_tree_is_alphabetical_while_ranked_groups_choose_the_match():
    from music_app.services import library_browse_postgres as browse

    ranked = [{"artist": name, "albums": [{}]} for name in (
        "Lost Frequencies", "Lostprophets", "T", "IQ", "M", "VA", "Oak", "Sia", "Ten", "ABBA",
    )]
    assert browse._top_search_selected_artist(ranked, query="lost") == "Lost Frequencies"
    assert [item["artist"] for item in browse._artists_sidebar_from_groups(ranked, alphabetical=True)] == [
        "ABBA", "IQ", "Lost Frequencies", "Lostprophets", "M", "Oak", "Sia", "T", "Ten", "VA",
    ]
    assert [item["artist"] for item in browse._artists_sidebar_from_groups(ranked)][:2] == ["Lost Frequencies", "Lostprophets"]


@pytest.mark.parametrize("category", ["main_library", "hoard", "new_arrivals"])
def test_deleted_albums_stay_as_missing_cards_until_confirmed(category):
    """Owner 2026-11-18: every source keeps a deleted album's missing card. An
    untouched New Arrivals album is auto-removed before it reaches this list."""
    from music_app.services import library_browse_postgres as library_browse

    rows = [_missing_browse_row(album_id=7, title="F♯ A♯ ∞", category=category)]
    payloads = library_browse._missing_album_projection_payloads(rows)
    assert [(payload["key"], payload["inventory_status"]) for payload in payloads] == [("missing-7", "missing")]


def test_gallery_cover_prewarm_leaves_previews_a_running_move_has_not_reached(monkeypatch, tmp_path):
    """Gallery payloads during a reverse move must not regenerate a preview at the
    destination while it still waits in the source root to be moved."""
    from music_app.services import covers as covers_module
    from music_app.services.covers import build_cover_variant_base_path
    from music_app.services.generated_preview_storage import (
        PreviewStoragePolicy,
        PreviewStorageSnapshot,
    )
    from music_app.services.library_browse_postgres import _queue_display_cover_variants_for_groups

    revision = "b" * 64
    custom_root = tmp_path / "Generated Previews"
    waiting = tmp_path / "Waiting" / "Album" / "cover.jpg"
    fresh = tmp_path / "Fresh" / "Album" / "cover.jpg"
    pending = build_cover_variant_base_path(
        waiting, cache_root=custom_root / "v1", max_size=480, revision=revision
    ).with_suffix(".jpg")
    pending.parent.mkdir(parents=True)
    pending.write_bytes(b"not yet moved")
    queued = []
    monkeypatch.setattr(
        covers_module,
        "queue_cover_display_variant_generation",
        lambda source_path, **kwargs: queued.append((Path(source_path), Path(kwargs["cache_root"]))),
    )
    policy = PreviewStoragePolicy(
        PreviewStorageSnapshot(
            mode="custom", active_root=custom_root, requested_mode="album_folders", operation_state="running",
        )
    )

    _queue_display_cover_variants_for_groups(
        {"_GENERATED_PREVIEW_STORAGE_POLICY": policy},
        [{"albums": [
            {"cover_path": str(waiting), "cover_revision": revision},
            {"cover_path": str(fresh), "cover_revision": revision},
        ]}],
    )

    assert queued == [(fresh, fresh.parent / ".album-haven")]


def _cte_body(sql: str, name: str) -> str:
    start = sql.index(f"{name} as")
    depth = 0
    for index in range(sql.index("(", start), len(sql)):
        depth += {"(": 1, ")": -1}.get(sql[index], 0)
        if depth == 0:
            return sql[start:index]
    raise AssertionError(f"unterminated CTE {name}")


@pytest.mark.parametrize("candidate_options", [
    {}, {"candidate_ids_only": True},
])
def test_problematic_candidate_sql_reads_stored_path_projection_at_library_scale(candidate_options):
    """Cold Problematic Files took 30-40 s at 160k files: every request re-ran
    path regular expressions per file and sorted every file for distinct counts."""
    from music_app.services.library_browse_postgres import _problematic_files_sql

    sql = _problematic_files_sql(
        candidate_summary=True, path_columns=True, **candidate_options,
    )
    active_rows = _cte_body(sql, "active_problem_rows")
    assert "regexp_replace" not in active_rows
    assert "local_path_key(" not in active_rows
    assert "duplicate_identity_text(" not in active_rows
    for column in (
        "scan_physical_parent", "scan_source_directory", "scan_physical_album_container",
        "scan_path_key_present", "scan_file_album_identity",
    ):
        assert f"library.local_track_files.{column}" in active_rows
    duplicates = _cte_body(sql, "duplicate_album_ids")
    assert "file_album_identity" in duplicates
    # The broad non-ASCII year superset made all 14.6k albums of the owner's
    # library candidates (and duplicate checks) for minutes per full load. It
    # remains only as the duplicate fallback for servers without casefold();
    # the reasons it used to hide are prefiltered explicitly below.
    assert sql.count("octet_length(file_album) <> length(file_album)") == 1
    assert "server_version_num')::integer < 180000" in duplicates
    rollup = _cte_body(sql, "active_album_rollup")
    assert "count(active_problem_rows.file_year) < count(*) as has_blank_year" in rollup
    assert "active_album_rollup.has_blank_year" in sql
    # parse_edition_title superset: bracketed edition, издание, or remaster.
    assert "file_album ~ '[])]$'" in sql
    assert "position('издание' in file_album) > 0" in sql
    for cte in ("strict_candidate_folders", "duplicate_album_ids", "active_track_order_rollup"):
        assert "count(distinct" not in _cte_body(sql, cte)
    # A join on the union re-scanned every candidate per album (5 s at 9k candidates).
    assert "join candidate_album_ids" not in sql
    if not candidate_options.get("candidate_ids_only"):
        assert "any(array(select album_id from candidate_album_ids))" in sql


def test_problematic_candidate_sql_keeps_inline_paths_before_projection_migration():
    from music_app.services.library_browse_postgres import _problematic_files_sql

    sql = _problematic_files_sql(candidate_summary=True, candidate_ids_only=True)
    active_rows = _cte_body(sql, "active_problem_rows")
    assert "scan_physical_parent" not in active_rows
    assert "library.local_path_key(library.local_track_files.private_path) <> ''" in active_rows


def test_problematic_page_rows_stay_scoped_to_the_selected_albums():
    """The first Problematic Files page loads rows for about 50 albums, yet on the
    real 160k-file library it took 3.1 s: the planner sorted every track to join
    the mis-estimated album CTE, hashed every track to scope folder files, and
    rebuilt the folder-context hash once per selected file."""
    from music_app.services.library_browse_postgres import _problematic_files_sql

    sql = _problematic_files_sql(
        candidate_summary=True, selected_album_ids=True, path_columns=True,
    )

    assert "where library.local_tracks.album_id = any(array(select id from selected_albums))" in _cte_body(
        sql, "selected_tracks"
    )
    scope = _cte_body(sql, "physical_scope_file_ids")
    lateral = scope[scope.index("join lateral"):]
    assert "join library.local_tracks scoped_tracks" in lateral
    assert lateral.index("join library.local_tracks scoped_tracks") < lateral.index(") scoped_files on true")
    assert "physical_file_context" not in _cte_body(sql, "selected_track_file_rows")
    assert "from selected_track_file_rows\n          join physical_file_context" in _cte_body(
        sql, "selected_active_track_file_rows"
    )


def test_relation_alias_query_reads_only_the_two_alias_sections():
    """Search latency (owner, 12-01): a cache miss built all seven relation sections through
    library.local_relation_views (640 ms on a 6k-artist library) to use two of them."""
    from music_app.services.library_browse_postgres import _relation_alias_maps_sql

    sql = " ".join(_relation_alias_maps_sql().split())
    assert "relation_snapshot as materialized (" in sql
    assert "library.local_relation_views(" not in sql
    assert sql.count("from library.local_relation_projection_entries entries") == 2
    assert "entries.section = 'alias_to_canonical'" in sql
    assert "entries.section = 'canonical_to_aliases'" in sql
    assert "from relation_snapshot limit 1" in sql


def test_problematic_detail_for_track_path_reads_only_that_track_album(monkeypatch):
    """Album Details' Problematic Files icon opened nothing on a large library: it
    waited for the complete list. The track lookup reads only the track's album."""
    from contextlib import contextmanager
    from types import SimpleNamespace
    from music_app.services import library_browse_postgres as browse

    track_path = r"D:\Music\Art Zoyd\Musique pour l'Odyssée\02.flac"
    executed = []

    class Connection:
        def execute(self, sql, params):
            executed.append(params)
            return SimpleNamespace(fetchall=lambda: [{"album_id": 42}])

    @contextmanager
    def connection_context():
        yield Connection()

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _url: Connection(),
    )
    loaded_ids = []
    monkeypatch.setattr(repository, "_browse_connection_context", connection_context)
    monkeypatch.setattr(
        repository, "_load_problematic_file_rows",
        lambda album_ids=None, **_kwargs: loaded_ids.append(album_ids) or ["rows"],
    )
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: {"alias_to_canonical": {}})
    monkeypatch.setattr(browse, "_problematic_album_projection_payloads", lambda rows: [
        {"key": "art zoyd::musique pour l'odyssée::year::1979", "tracks": [{"path": "other.flac"}]},
        {"key": "art zoyd::musique pour l'odyssée", "tracks": [{"path": track_path}]},
    ])
    monkeypatch.setattr(browse, "_problematic_album_detail_payload", lambda album: {"key": album["key"]})

    assert repository.build_problematic_file_detail_payload_for_track_path(track_path) == {
        "key": "art zoyd::musique pour l'odyssée",
    }
    # The track's album, then that album's MusicBrainz blocks (keyed by its id; no track credits a name here).
    assert executed == [{"path": track_path}, {"album_id": 42, "credit_keys": []}]
    assert loaded_ids == [[42]]
    assert repository.build_problematic_file_detail_payload_for_track_path("  ") is None


def test_title_only_search_selects_the_artist_owning_the_most_matching_albums():
    # Owner choice (2026-11-05): "Divine Comedy" names no artist; its three
    # compilations belong to Colossus Project, while track artists appear on
    # all three too and sort first alphabetically.
    from music_app.services import library_browse_postgres as browse

    # Search lists the same three compilations under every credited artist.
    compilations = [{"name": f"Divine Comedy, Part {part}", "album_artist": "Colossus Project"} for part in ("I", "II", "III")]
    groups = [{"artist": name, "albums": compilations} for name in ("Armalite", "CAP", "Colossus Project")]
    groups.append({"artist": "Nemo", "albums": [{"name": "Divine Comedy Live", "album_artist": "Nemo"}]})
    assert browse._top_search_selected_artist(groups, query="Divine Comedy") == "Colossus Project"
    # An owner known by an alias still owns its albums.
    aliased = [{**album, "album_artist": "The Colossus Project"} for album in compilations]
    assert browse._top_search_selected_artist(
        [*groups[:2], {"artist": "Colossus Project", "albums": aliased}], query="Divine Comedy",
        canonical_to_aliases={"Colossus Project": ["The Colossus Project"]},
    ) == "Colossus Project"
    # A query naming an artist, or one of its aliases, keeps the ranked best match.
    assert browse._top_search_selected_artist(groups, query="Armalite") == "Armalite"
    assert browse._top_search_selected_artist(
        groups, query="Armored Lite", canonical_to_aliases={"Armalite": ["Armored Lite"]},
    ) == "Armalite"
    # Equal ownership keeps the existing order.
    tied = [{"artist": "CAP", "albums": [{"album_artist": "CAP"}]}, {"artist": "Nemo", "albums": [{"album_artist": "Nemo"}]}]
    assert browse._top_search_selected_artist(tied, query="Divine Comedy") == "CAP"
    # Owner (2026-11-09): "tender" matched only a track on a various-artists
    # compilation, so no artist owns it and none is selected.
    assert browse._top_search_selected_artist(groups[:2], query="Divine Comedy") == ""
    christmas = [{"name": "The Best Christmas Album In The World Ever", "album_artist": "Various Artists"}]
    assert browse._top_search_selected_artist([{"artist": "Broadcast", "albums": christmas}], query="tender") == ""


def test_a_refreshed_search_keeps_the_artist_it_had_selected_while_that_artist_still_matches():
    # BUGFIX-04: a tag save splits an album, so its two owners tie and the search would now select
    # the other one; the refresh asks to keep the artist the search had selected.
    from music_app.services import library_browse_postgres as browse

    tied = [
        {"artist": "Solo Voice", "albums": [{"name": "Featured Signal Collection Split", "album_artist": "Solo Voice"}]},
        {"artist": "Various Artists", "albums": [{"name": "Featured Signal Collection", "album_artist": "Various Artists"}]},
    ]
    assert browse._top_search_selected_artist(tied, query="Featured Signal Collection") == "Solo Voice"
    assert browse._top_search_selected_artist(
        tied, query="Featured Signal Collection", kept_artist="various artists",
    ) == "Various Artists"
    # An artist that no longer matches the search is not kept.
    assert browse._top_search_selected_artist(
        tied, query="Featured Signal Collection", kept_artist="Gone Artist",
    ) == "Solo Voice"

def test_a_display_correction_is_a_problematic_file_until_written():
    from music_app.services.library_browse_postgres import _physical_file_problem_reasons

    assert list(_physical_file_problem_reasons({"text_corrections": {
        "artist": {"original": "??", "corrected": "A", "kind": "lost_characters"},
        "album_artist": {"original": "\u00c3\u00a9", "corrected": "\u00e9", "kind": "decoded"}}})) == [
        "Track artist unreadable \u2014 using album artist", "Encoding problem"]
    assert list(_physical_file_problem_reasons({})) == []


def test_loose_track_search_normalizes_the_alias_map_once_per_request_not_per_track():
    # Owner (11-17): main search took 2-9 s; py-spy showed the loose-tracks filter re-normalizing the whole
    # artist alias map for every loose track whose artist is not an exact alias key.
    from music_app.services import library_browse_postgres as browse_module

    aliases = _CountingAliasMap({f"Alias {index}": f"Artist {index}" for index in range(50)})
    tracks = [
        {"path": f"C:/Music/Loose/{index}.mp3", "title": f"Song {index}", "artist": f"unlisted artist {index}",
         "album_artist": "", "library_category": "main_library"}
        for index in range(300)
    ]

    browse_module._filter_non_album_snapshot_tracks(
        tracks,
        visible_library_categories=["main_library"],
        alias_to_canonical=aliases,
        canonical_to_aliases={},
        query="song",
    )

    assert aliases.iterations <= 1, f"alias map normalized {aliases.iterations} times"


def test_cover_lookup_track_path_reads_lease_the_shared_browse_pool(monkeypatch):
    """Cover Look Up spent 150-350 ms per open on two fresh connections around queries under 2 ms."""
    from contextlib import contextmanager

    import music_app.services.library_browse_postgres as browse

    leases = []

    class _Rows:
        def fetchall(self):
            return []

    class _Connection:
        def execute(self, _sql, params):
            assert params == {"track_paths": ["N:/Album/01.flac"]}
            return _Rows()

    @contextmanager
    def pooled(_database_url, *, workload):
        leases.append(workload)
        yield _Connection()

    def fresh_connection(_database_url):
        raise AssertionError("a Cover Look Up read opened a fresh connection")

    monkeypatch.setattr(browse, "_pooled_connection", pooled)
    monkeypatch.setattr(browse, "_connect", fresh_connection)
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused/db"})

    assert repository.build_cover_state_entries_by_paths({"N:/Album/01.flac"}) == {}
    assert repository.build_album_payloads_by_track_paths({"N:/Album/01.flac"}) == []
    assert leases == ["browse", "browse"]


def test_display_cover_variant_queue_contract_probes_a_fixed_cover_count_at_production_page_size(tmp_path, monkeypatch):
    _measure_display_cover_variant_queue(tmp_path, monkeypatch, "py:routes/web_asgi.py#index")


@pytest.mark.parametrize("route", ["albums_page", "loose_tracks_page"])
def test_page_alias_contract_serves_the_index_and_its_fixed_cover_probe_count(tmp_path, monkeypatch, route):
    """GET /albums and GET /loose-tracks are the index page itself; they carry its measured probe count."""
    import asyncio

    from music_app.routes import web_asgi

    served = []

    async def index(request):
        served.append(request)
        return "index page"

    monkeypatch.setattr(web_asgi, "index", index)
    request = object()
    assert asyncio.run(getattr(web_asgi, route)(request)) == "index page"
    assert served == [request], "the alias does nothing but serve the index"
    _measure_display_cover_variant_queue(tmp_path, monkeypatch, f"py:routes/web_asgi.py#{route}")


def _measure_display_cover_variant_queue(tmp_path, monkeypatch, interaction_id):
    from music_app.services import covers
    from music_app.services import library_browse_postgres as browse
    from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    queued: list[Path] = []
    monkeypatch.setattr(covers, "queue_cover_display_variant_generation", lambda source, **_kwargs: queued.append(source))

    def run(album_count: int) -> OperationCounts:
        folder = tmp_path / f"covers-{album_count}"
        folder.mkdir()
        albums = []
        for index in range(album_count):
            cover = folder / f"{index:04d}.jpg"
            cover.write_bytes(b"cover")
            albums.append({"cover_path": str(cover), "cover_revision": f"{index:064x}"})
        groups = [{"albums": albums[start:start + 10]} for start in range(0, album_count, 10)]
        # A running preview move: each probed cover checks the move's source root.
        moving_policy = SimpleNamespace(
            relocation_source_root=lambda _source: tmp_path / "previews-being-moved",
            write_cache_root=lambda _source: tmp_path / "previews",
        )
        queued.clear()
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers,)):
            browse._queue_display_cover_variants_for_groups(
                {"DATA_DIR": str(tmp_path / "data"), "_GENERATED_PREVIEW_STORAGE_POLICY": moving_policy},
                groups,
            )
        assert len(queued) == browse._DISPLAY_COVER_QUEUE_LIMIT
        return counts

    small, production = measure_scale_pair(
        interaction_id=interaction_id,
        small=20,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 0, "stat_calls": 6, "open_calls": 0, "media_parses": 0},
        growth=("stat_calls", 0),
    )
    assert small == production


def _record_browse_connections(monkeypatch):
    """Route the repository's pool and fresh connections to empty fakes; return the opened kinds."""
    from contextlib import contextmanager

    import music_app.services.gallery_projection_postgres as gallery_projection
    import music_app.services.library_browse_postgres as browse

    opened = []

    class _Cursor:
        def fetchall(self):
            return []

        def fetchone(self):
            return None

    class _Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def execute(self, *_args):
            return _Cursor()

        def rollback(self):
            return None

        def close(self):
            return None

    @contextmanager
    def pooled(_database_url, *, workload):
        opened.append(f"pool:{workload}")
        yield _Connection()

    def fresh(_database_url):
        opened.append("fresh")
        return _Connection()

    monkeypatch.setattr(browse, "_pooled_connection", pooled)
    monkeypatch.setattr(browse, "_connect", fresh)
    monkeypatch.setattr(gallery_projection, "load_gallery_projection_sidebar", lambda *_a, **_k: ([], 0, False))
    monkeypatch.setattr(gallery_projection, "gallery_projection_context", lambda _connection: None)
    return browse, opened


@pytest.mark.parametrize(
    ("read", "expected"),
    [
        # Short request reads: a fresh connection cost 150-500 ms against queries of a few ms.
        (lambda repo: repo.build_selected_artist_payload(query_params={"artist": "Owner"}), "pool:browse"),
        (lambda repo: repo.build_projected_root_sidebar_payload(), "pool:browse"),
        (lambda repo: repo.build_root_sidebar_payload(), "pool:browse"),
        (lambda repo: repo.build_library_loose_tracks_payload(), "pool:browse"),
        (lambda repo: repo._load_relation_alias_maps(), "pool:browse"),
        (lambda repo: repo._load_missing_album_rows(album_key="owner::album"), "pool:browse"),
        (lambda repo: repo._load_problematic_file_rows(album_key="owner::album"), "pool:browse"),
        (lambda repo: repo._load_utility_rules_rows(), "pool:browse"),
        # Writes and whole-library reads keep their own connection so they cannot starve the pool.
        (lambda repo: repo.build_root_sidebar_payload(query_params={"gallery_offset": "50"}), "fresh"),
        (lambda repo: repo.build_root_counts_payload(), "fresh"),
        (lambda repo: repo._load_problematic_file_rows(candidate_summary=False), "fresh"),
        (lambda repo: repo._build_problematic_files_payload_uncached(), "fresh"),
        (lambda repo: repo._load_root_album_browse_rows({}), "fresh"),
    ],
    ids=[
        "selected-artist", "projected-root-sidebar", "root-sidebar-first-page", "loose-tracks-request",
        "relation-alias-maps", "missing-album-by-key", "problematic-album-rows",
        "utility-rules", "root-sidebar-later-page", "root-counts",
        "problematic-whole-library-rows", "problematic-complete-list",
        "root-album-browse-rows",
    ],
)
def test_short_browse_reads_lease_the_pool_and_long_or_writing_ones_do_not(
    monkeypatch, read, expected, default_empty_relation_alias_projection, default_empty_missing_album_projection,
):
    from uuid import uuid4

    browse, opened = _record_browse_connections(monkeypatch)
    monkeypatch.setattr(browse, "_require_duplicate_identity_helpers", lambda _connection, _url: None)
    monkeypatch.setattr(
        browse.PostgresLibraryBrowseRepository, "_load_relation_alias_maps", default_empty_relation_alias_projection,
    )
    monkeypatch.setattr(
        browse.PostgresLibraryBrowseRepository, "_load_missing_album_rows", default_empty_missing_album_projection,
    )
    # Projection caches are keyed by database URL; a fresh one keeps every read uncached.
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": f"postgresql://unused/{uuid4().hex}"})
    monkeypatch.setattr(repository, "queue_utility_projection_prewarm", lambda _kind: None)

    read(repository)

    assert opened and set(opened) == {expected}


def test_root_source_totals_lease_the_browse_pool(monkeypatch):
    """The totals only read published scope headers (no whole-library recount since 6.5's C ruling): a short
    read, so they lease the shared browse pool like the other short reads."""
    browse, opened = _record_browse_connections(monkeypatch)
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused/totals"})

    with pytest.raises(browse.GalleryProjectionPending):
        repository.build_root_source_totals_payload()

    assert opened == ["pool:browse"]


def test_root_source_totals_never_reach_a_connection_open_per_scope(tmp_path):
    """BI-05 (6.5, hosted run 45209596512): /home-data's source totals walk seven scopes on one connection, but
    the per-scope fallback called readers that open a connection of their own when none is passed (the alias
    maps on a browse lease, the sidebar rows on a fresh connection). The freeze guard cannot tell which branch
    runs, so the loop reaches only readers that take the caller's connection."""
    import importlib.util
    import shutil
    import sys

    repo = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "bounded_interaction_discovery", repo / "scripts" / "ci" / "bounded_interaction_discovery.py",
    )
    discovery = sys.modules.get(spec.name) or importlib.util.module_from_spec(spec)
    if spec.name not in sys.modules:
        sys.modules[spec.name] = discovery
        spec.loader.exec_module(discovery)
    for name in ("music_app/routes/api_read_asgi_routes.py", "music_app/services/library_browse_postgres.py",
                 "music_app/services/postgres_connections.py", "music_app/services/gallery_projection_postgres.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(repo / name, tmp_path / name)

    hazards = [
        (hazard["operation"], hazard["line"])
        for hazard in discovery.analyze_python_repository(tmp_path)["hazards"]
        if hazard["rule"] == "BI-05" and hazard["function"].endswith(".build_root_source_totals_payload")
    ]

    assert hazards == []


@pytest.mark.parametrize("query, found", [
    # Loose search also matches an exact year, exception type or collection name, any case.
    ("2001", True),
    ("non-album rarity", True),
    ("CUSTOM COLLECTION", True),
    # The rest of the Gallery rule is kept: the whole query inside a field, no typo or word matching.
    ("Mornng", False),
    ("Non-album rarty", False),
    ("Collection Custom", False),
    ("1999", False),
])
def test_loose_track_search_also_matches_an_exact_year_exception_type_or_collection(query, found):
    from music_app.services import library_browse_postgres as browse_module

    rarity = {"path": "/music/Generic/a.flac", "title": "Morning", "year": 2001, "exception_type": "non album rarity"}
    collection = {"path": "/music/Generic/b.flac", "title": "Morning", "year": "", "exception_type": "Custom Collection"}

    matched = [entry["path"] for entry in (rarity, collection)
               if browse_module._non_album_entry_matches_query(entry, query)]

    expected = {"2001": [rarity["path"]], "non-album rarity": [rarity["path"]],
                "CUSTOM COLLECTION": [collection["path"]]}
    assert matched == (expected[query] if found else [])


def test_visible_album_clause_and_membership_sql_keep_their_exact_default_text():
    """6.5 (11-23): the header batch passes column references to _visible_album_clause; its default text,
    and the membership queries built from it, stay byte-identical."""
    import hashlib

    from music_app.services import library_browse_postgres as browse

    def digest(text):
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    assert digest(browse._visible_album_clause("album")) == "97445fc2d17b87f4"
    assert digest(browse._visible_album_clause("library.local_albums")) == "1bbd452d9d7a4220"
    # FTC-LIBROOTS-026 (11-29): the shared eligibility skips files under an inactive (removed) root.
    # CUE logical tracks (no file row) are eligible through an active CUE program and media source, and
    # their media source's root decides whether they are shown. Both membership forms file a split name's
    # proven albums under their labels (MusicBrainz D2 S2).
    assert digest(browse._root_gallery_membership_sql())[:12] == "81a4b5447a47"
    # 12-09: the candidate albums' tracks are read by album alone, never beside a library_id predicate.
    assert digest(browse._root_gallery_membership_sql(candidate_albums_only=True))[:12] == "b7bc09036d57"


def test_rules_projection_marks_rules_whose_target_is_gone_and_names_failed_changes():
    """Owner (11-24): a rule whose album or file is no longer in the library is marked, with the name it can
    show; a change the library could not apply is listed with its name and reason, not among the rules."""
    from music_app.services.library_browse_postgres import _utility_rules_projection_payload

    gone_path = r"C:\Music\Gone\03 Song.flac"
    here_path = r"C:\Music\Here\01 Here.flac"
    base = {"row_kind": "problem_ignore", "ignored_version_key": None, "album_metadata": {}, "alias_to_canonical": {}}
    rows = [
        {**base, "ignored_repair_key": f"{gone_path}::problem-file::missing-year", "source_kind": "rule",
         "album_id": None, "file_private_path": None, "file_entry": None},
        {**base, "ignored_repair_key": "gone artist::gone album::problem-album::missing-cover-art", "source_kind": "rule",
         "album_id": None, "album_key": None, "file_private_path": None, "file_entry": None},
        {**base, "ignored_repair_key": f"{here_path}::problem-file::missing-year", "source_kind": "rule",
         "album_id": 7, "album_key": "here::album", "album_title": "Here Album", "file_private_path": here_path,
         "file_entry": {"path": here_path, "album": "Here Album", "album_artist": "Here", "title": "Here"}},
        {**base, "ignored_repair_key": f"{here_path}::problem-file::missing-cover-art", "source_kind": "failed",
         "album_id": 7, "album_key": "here::album", "album_title": "Here Album", "file_private_path": here_path,
         "file_entry": {"path": here_path, "album": "Here Album", "album_artist": "Here", "title": "Here"},
         "failure": "the database refused it", "failure_kind": "error", "failed_at": "2026-11-24T18:00:00Z"},
    ]

    payload = _utility_rules_projection_payload(rows)

    rule = next(rule for rule in payload["rules"] if rule["key"] == "problem-ignores")
    items = {item["row_key"]: item for item in rule["items"]}
    assert set(items) == {rows[0]["ignored_repair_key"], rows[1]["ignored_repair_key"], rows[2]["ignored_repair_key"]}
    assert items[rows[0]["ignored_repair_key"]]["target_missing"] is True
    # Rules from before names were kept: the file's folder and name, or the album's normalized key.
    assert items[rows[0]["ignored_repair_key"]]["missing_name"] == "Gone/03 Song.flac"
    assert items[rows[1]["ignored_repair_key"]]["target_missing"] is True
    assert items[rows[1]["ignored_repair_key"]]["missing_name"] == "gone artist::gone album"
    assert items[rows[2]["ignored_repair_key"]].get("target_missing") is False
    # A rule that kept the name the user saw shows that name once its target is gone.
    named = _utility_rules_projection_payload([{**rows[1], "rule_label": "Gone Artist – Gone Album"}])
    [named_item] = next(rule for rule in named["rules"] if rule["key"] == "problem-ignores")["items"]
    assert named_item["missing_name"] == "Gone Artist – Gone Album"
    [failed] = payload["failed_ignored_repairs"]
    assert failed["row_key"] == rows[3]["ignored_repair_key"]
    assert (failed["filename"], failed["problem_reason"], failed["failure_kind"]) == ("01 Here.flac", "Missing cover art", "error")


def test_problematic_files_never_lists_an_album_for_its_exception_tracks_alone():
    """Owner, 2026-11-30: Interview and Non-album rarity tracks are intentional, so an album is listed only for a
    real problem with a stated reason (or a repair); its exception tracks alone list nothing and show no "!"."""
    from music_app.services import library_browse_postgres as browse

    def album(**changes):
        entry = {"path": "/m/01.mp3", "title": "T1", "artist": "Various Artists", "album": "Outtakes",
                 "album_artist": "Various Artists", "year": 2026, "track_number": 1, "exception_type": "Interview"}
        return {"key": "various::outtakes", "name": "Outtakes", "album_artist": "Various Artists", "year": 2026,
                "cover_path": "/c.png", "local_cover_width": 1200, "local_cover_height": 1200,
                "tracks": [{"path": "/m/01.mp3", "title": "T1", "track_number": 1, "disc_number": 1,
                            "exception_type": "Interview", "artist": "Various Artists"}],
                "_file_entries": [entry], "_ignored_repair_keys": set(), "_separate_release_keys": set(),
                "_duplicate_file_counts": {}, **changes}

    assert browse._problematic_album_summary_payload(album()) is None
    listed = browse._problematic_album_summary_payload(album(cover_path=None))
    assert listed["problem_reasons"] == ["Missing cover art"]
    assert listed["track_paths"] == ["/m/01.mp3"]


@pytest.mark.parametrize(("metadata", "expected"), [
    ({"split_release": True, "is_split_album": True}, True),
    ({"split_release": False, "is_split_album": True}, False),
    # A scan before the consecutive-halves rule recorded per-track ownership only: no split release.
    ({"is_split_album": True, "album_artist": "Odric Vale / Senna Hollis",
      "artists": ["Odric Vale", "Senna Hollis"], "is_compilation": True}, False),
    ({"is_split_album": False, "release_type": "split"}, True),
    # A row from before split detection (the IR8 / Sexoturica fixture): a compilation credited "A / B" to
    # exactly its two artists.
    ({"album_artist": "IR8 / Sexoturica", "artists": ["IR8", "Sexoturica"], "is_compilation": True}, True),
])
def test_split_release_flag_for_the_family_heading(metadata, expected):
    from music_app.services.library_browse_postgres import _album_is_split_release

    assert _album_is_split_release(metadata) is expected


# Follow-on branch features (CUE, search attribution, collections tree, MusicBrainz artist pages).


def test_selected_artist_album_payload_projects_pathless_cue_track():
    from music_app.services import library_browse_postgres as browse

    row = _browse_album_row(
        artist="Artist", album_id=86, album_key="artist-cue", title="CUE Album",
    )
    row.update(
        file_private_path=None,
        file_entry={},
        cue_segment_ref="cue:logical",
        cue_source_kind="external",
        duration_seconds=2,
        cue_metadata_correction={"title": "Corrected title", "artist": "Corrected artist"},
        cue_effective_start_frame=75,
        cue_effective_end_frame=300,
    )

    track = browse._selected_artist_album_payloads([row], "Artist")[0]["tracks"][0]

    assert track["path"] is None
    assert track["cue_segment_ref"] == "cue:logical"
    assert track["source_kind"] == "external"
    assert track["title"] == "Corrected title"
    assert track["artist"] == "Corrected artist"
    assert track["duration_seconds"] == 3


def test_non_album_candidate_sql_batches_shared_track_overlays():
    from music_app.services.library_inventory_postgres import _non_album_candidates_sql

    sql = " ".join(_non_album_candidates_sql().split()).lower()

    assert "app.bootstrap_owners.account_id as account_id" in sql
    assert "active_track_keys as" in sql
    assert "legacy_scrobble_counts as" in sql
    assert "measured_scrobble_counts as" in sql
    assert "track_scrobble_counts as" in sql
    assert "select distinct track_id from active_track_files" in sql
    assert "union all" in sql
    assert "or ( integration.listen_history.source_family" not in sql
    assert "left join track_scrobble_counts" in sql
    # One keyed, fenced preference probe per candidate.
    assert "left join lateral ( select preferences.track_key, preferences.rating, preferences.love_tier "         "from app.track_preferences preferences" in sql
    assert "and preferences.track_key = library.local_tracks.track_key" in sql
    assert ") track_preference on true" in sql
    assert "track_scrobble_count" in sql
    assert "track_preference_overlay" in sql


def test_non_album_candidate_projects_shared_track_overlays_into_the_entry():
    from music_app.services.library_browse_postgres import (
        _non_album_entry_from_inventory_candidate,
    )

    entry = _non_album_entry_from_inventory_candidate({
        "private_path": r"D:\Music\Guest\Loose\song.flac",
        "file_entry": {"title": "Song", "artist": "Guest"},
        "track_preference_overlay": {"rating": 4, "love_tier": "loved"},
        "track_scrobble_count": 23,
        "track_popularity": {"is_visible": True, "scrobble_count": 4200},
    })

    assert entry["track_preference_overlay"] == {"rating": 4, "love_tier": "loved"}
    assert entry["track_scrobble_count"] == 23
    assert entry["track_popularity"] == {"is_visible": True, "scrobble_count": 4200}


@pytest.mark.parametrize("album_artist, credits, expected", [
    # gold, album 417777: Bobby Goldsboro's name matches; CSS and Mud only share the compilation.
    ("Various Artists", [("Bobby Goldsboro", "featured_track_artist", True),
                         ("CSS", "featured_track_artist", False), ("Mud", "featured_track_artist", False)],
     {"Bobby Goldsboro"}),
    # A matching track: its own artist is found, and the album's owner.
    ("Various Artists", [("Various Artists", "owner", True), ("Contrarian", "featured_track_artist", True),
                         ("B612", "featured_track_artist", False)],
     {"Various Artists", "Contrarian"}),
    # Only the album's title matches and no artist owns it: the album is still found, under its album artist.
    ("Various Artists", [("Daal", "featured_track_artist", False)], {"Various Artists"}),
    # A split's composite owner stays folded into its artists, also when only one of them matched.
    ("Alpha / Bravo", [("Alpha / Bravo", "owner", True), ("Alpha", "featured_track_artist", True),
                       ("Bravo", "featured_track_artist", False)],
     {"Alpha"}),
    # A split found only through its joint credit still shows, under the artists that credit folds into.
    ("Alpha / Bravo", [("Alpha / Bravo", "owner", True), ("Alpha", "featured_track_artist", False),
                       ("Bravo", "featured_track_artist", False)],
     {"Alpha", "Bravo"}),
])
def test_a_search_finds_an_artist_only_through_what_is_theirs(album_artist, credits, expected):
    # Owner 2026-11-22: "fix the bug in the search that allows them to be found, when they are not matching on
    # anything - soi this does not happen on any other queries".
    from music_app.services.library_browse_postgres import _canonicalize_artist_rows, _search_artist_groups

    row = _browse_album_row(artist=album_artist, album_id=1, album_key="shared", title="Shared Album")
    row["album_featured_artists"] = [
        {"artist_id": index, "artist_name": name, "artist_sort_name": name, "featured_kind": kind,
         "found_by_search": found}
        for index, (name, kind, found) in enumerate(credits, 1)
    ]

    groups = _search_artist_groups(_canonicalize_artist_rows([row], {}), query="any query")

    assert {group["artist"] for group in groups} == expected


def test_the_search_query_records_which_artist_each_match_belongs_to():
    from music_app.services.library_browse_postgres import _search_preview_sql

    sql = " ".join(_search_preview_sql().casefold().split())
    found = sql.split("search_found_artists as materialized (", 1)[1].split("), matched_album_rows as (", 1)[0]
    # Their name or alias, their own matching track, and their shared album's title.
    assert "from display_artist_matches" in found
    assert "unnest(eligible_matched_track_album_ids.matched_artist_ids)" in found
    assert "from album_title_matches" in found and "featured_kind = 'featured_member'" in found
    # FTC-ARTIST-FAMILY-015: "keep an album-title search visible under its selected featured performer". A shared
    # release's title finds its performers; a compilation's title does not find everyone on it.
    title_match = found.split("from album_title_matches", 1)[1]
    assert "'is_compilation'" in title_match and "'various artists'" in title_match
    # FTC-SEARCH-NAV-031: an owned soundtrack the scan infers to be a compilation (Ryan Carlson's Hilda) still
    # finds its track performers by title, as on main; only an album nobody owns is limited to its members.
    title_condition = title_match.split(") as found", 1)[0]
    assert (
        "'is_compilation' is distinct from 'true' or library.local_albums.artist_id is not null"
        in title_condition
    )
    assert "'found_by_search'" in sql
    assert "library.local_tracks.artist_id" in sql.split("track_title_matches as materialized (", 1)[1].split(")", 1)[0]


@pytest.mark.parametrize("selected, family_albums", [("Zulu", ["Evening"]), ("Alpha", [])])
def test_a_search_opened_by_url_shows_what_typing_it_shows(monkeypatch, selected, family_albums):
    # Owner 2026-11-22: "opened by url search results should be the same as if I did the search myself". Typing
    # selects the first artist found and shows their related artists; the URL names that artist and dropped them.
    from music_app.services import library_browse_postgres as browse_module

    found = [
        _browse_album_row(artist="Alpha", album_id=1, album_key="alpha-remixes", title="Remixes"),
        _browse_album_row(artist="Zulu", album_id=2, album_key="zulu-remixes", title="More Remixes"),
    ]
    for row_id, row in enumerate(found, 1):
        row["artist_id"] = row_id
    related = _browse_album_row(artist="Bravo", album_id=3, album_key="bravo-evening", title="Evening")
    related["artist_id"] = 3
    maps = {"alias_to_canonical": {}, "canonical_to_aliases": {}}
    monkeypatch.setattr(browse_module, "_selected_artist_family_context_from_state",
                        lambda *_args, **_kwargs: {"family_artists": ["Bravo"], **maps})
    repository = browse_module.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(repository._inventory_repository, "load_support_state",
                        lambda **_kwargs: {"ignored_version_keys": [], "manual_version_links": {}})
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: maps)
    monkeypatch.setattr(repository, "_load_search_rows", lambda *_args, **_kwargs: found)
    monkeypatch.setattr(repository, "_load_artist_preview_rows", lambda *_args, **_kwargs: [related])
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_kwargs: [])
    monkeypatch.setattr(repository, "_attach_duplicate_sources", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(repository, "queue_settings_projection_prewarm", lambda: None)
    params = {"surface": "albums", "q": "remixes"}

    def shown(payload, field):
        return [album["name"] for group in payload[field] for album in group["albums"]]

    by_url = repository.build_selected_artist_payload(query_params={**params, "artist": selected}, library_state={})

    assert shown(by_url, "family_artist_groups") == family_albums
    if selected == "Zulu":
        typed = repository.build_search_payload(query_params=params, library_state={})
        assert typed["selected_artist"] == selected
        for field in ("primary_artist_groups", "family_artist_groups"):
            assert shown(by_url, field) == shown(typed, field)
        assert by_url["album_count"] == typed["album_count"]
        assert by_url["artists_sidebar"] == typed["artists_sidebar"]


def test_cue_source_failure_is_one_problematic_file_reason():
    from music_app.services import library_browse_postgres as browse

    assert browse._problematic_album_scope_reasons({
        "key": "cue-album",
        "_cue_source_problem": True,
        "cover_path": "cover.jpg",
        "year": 2026,
        "name": "Album",
        "album_artist": "Artist",
        "_ignored_repair_keys": set(),
        "_file_entries": [],
    }) == ["Invalid CUE"]
    sql = " ".join(browse._problematic_files_sql(candidate_summary=True).split()).casefold()
    assert "cue_problem_album_ids" in sql
    assert "as cue_source_status" in sql
    assert "cue_source_problems" not in browse._selected_artist_sql()
    assert "cue_source_problems" not in browse._album_detail_sql()


def test_album_sql_projects_active_cue_tracks_and_hides_their_whole_image_rows():
    from music_app.services import library_browse_postgres as browse

    detail_sql = " ".join(browse._album_detail_sql().split()).casefold()
    eligible_sql = " ".join(browse._eligible_album_tracks_cte_sql().split()).casefold()
    selected_sql = " ".join(browse._selected_artist_sql().split()).casefold()
    startup_sql = " ".join(browse._root_startup_payload_sql(6).split()).casefold()

    for sql in (detail_sql, eligible_sql, selected_sql, startup_sql):
        assert "left join library.local_track_files" in sql
        assert "library.cue_track_segments" in sql
        assert "library.cue_programs" in sql
        assert "library.cue_media_sources" in sql
        assert "is_active is true" in sql
        assert "is_valid is true" in sql
        assert "active_cue_program.library_id = active_cue_media.library_id" in sql
    for sql in (detail_sql, selected_sql):
        assert "case when library.cue_programs.id is null then library.local_track_files.metadata" in sql
    assert "c.base_program_id = library.cue_programs.id" in selected_sql
    assert "cue_segment_ref" in detail_sql
    assert "cue_source_kind" in detail_sql
    assert "not exists" in detail_sql


def test_problematic_projection_uses_cue_corrected_track_position():
    from music_app.services.library_browse_postgres import (
        _problematic_album_projection_payloads,
    )

    row = _normal_problematic_product_row(
        album_key="cue-artist::cue-album",
        album_title="CUE Album",
    )
    row.update(
        file_private_path=r"D:\Music\CUE Artist\CUE Album\album.flac",
        track_key="cue-track-1",
        track_title="Logical track",
        disc_number=1,
        track_number=1,
        cue_metadata_correction={"disc_number": 2, "track_number": 7},
    )

    track = _problematic_album_projection_payloads([row])[0]["tracks"][0]

    assert track["disc_number"] == 2
    assert track["track_number"] == 7


def test_album_musicbrainz_artist_carries_known_discogs_artist_page() -> None:
    from music_app.services import library_browse_postgres as browse

    class Rows:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class Connection:
        def __init__(self, discogs_id):
            self.discogs_id = discogs_id
            self.sql = ""

        def execute(self, sql, params):
            self.sql = sql
            return Rows([{"artist": {"mbid": "0d2b2d0a-0000-4000-8000-000000000001", "canonical_name": "Dreamscape",
                                     "disambiguation": None, "discogs_artist_id": self.discogs_id,
                                     "tag_differs": False, "split": False}}])

    connection = Connection(12345)
    known = browse._album_musicbrainz_artist(connection, 7)
    assert "artist.discogs_artist_id" in connection.sql
    assert known["musicbrainz_url"] == "https://musicbrainz.org/artist/0d2b2d0a-0000-4000-8000-000000000001"
    assert known["discogs_url"] == "https://www.discogs.com/artist/12345"
    assert "discogs_url" not in browse._album_musicbrainz_artist(Connection(None), 7)


def test_searched_custom_collection_tree_counts_only_matching_tracks(monkeypatch):
    # Owner 2026-11-17: a search narrows the Custom Collections tree to collections with a matching track,
    # counted from the searched Loose Tracks themselves, without the plain grouped query.
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    tracks = [
        {"path": "D:/Loose/a.mp3", "title": "Night Drive", "exception_type": "Custom Collection",
         "custom_collection_name": "Car"},
        {"path": "D:/Loose/c.mp3", "title": "Night Song", "exception_type": "Custom Collection",
         "custom_collection_name": "Home"},
        {"path": "D:/Loose/d.mp3", "title": "Night Talk", "exception_type": "Interview"},
    ]
    reads = []

    def read_loose_tracks(*, query_params=None, phase_ms=None):
        reads.append(dict(query_params))
        return {"library_non_album_tracks": tracks, "non_album_tracks_deferred": False}

    repository = PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})
    monkeypatch.setattr(repository, "_connect_to_database", lambda: pytest.fail("a search must not run the plain catalog query"))
    monkeypatch.setattr(repository, "_read_library_loose_tracks", read_loose_tracks)

    payload = repository.build_custom_collection_catalog_payload(query_params={"q": "night", "artist": "Someone"})

    assert reads == [{"q": "night"}], "the tree ignores the Artist tree selection"
    assert payload["custom_collections"] == [{"name": "Car", "count": 1}, {"name": "Home", "count": 1}]
    assert payload["loose_tracks_count"] == 3
    assert payload["interviews_count"] == 1


@pytest.mark.parametrize("store_answer", [
    {"library_non_album_tracks": [], "non_album_tracks_deferred": True},
    {"library_non_album_tracks": [{"path": "D:/Loose/a.mp3"}], "non_album_tracks_partial": True},
])
def test_searched_custom_collection_tree_is_deferred_until_the_loose_tracks_store_can_answer(monkeypatch, store_answer):
    # Owner 2026-11-21: a search's tree never shows the unsearched catalog's counts.
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})
    monkeypatch.setattr(repository, "_connect_to_database", lambda: pytest.fail("no plain catalog query"))
    monkeypatch.setattr(repository, "_read_library_loose_tracks", lambda **_options: store_answer)

    payload = repository.build_custom_collection_catalog_payload(query_params={"q": "night"})

    assert payload == {
        "custom_collections": [], "loose_tracks_count": None, "interviews_count": None,
        "deferred": True, "query": "night",
    }


def test_plain_custom_collection_tree_counts_interviews_from_the_loose_tracks_store(monkeypatch):
    # Owner 2026-11-21: Interviews are a Loose Tracks category listed under All Loose Tracks with their own count.
    from music_app.services import library_browse_postgres as browse

    class Cursor:
        def fetchall(self):
            return [{"collection_name": "Car", "exception_type": "Custom Collection",
                     "library_root_category": "main_library", "track_count": 2}]

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self, _sql, *_args):
            return Cursor()

    from music_app.services import loose_track_store

    tallied = []
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})
    monkeypatch.setattr(repository, "_connect_to_database", lambda: Connection())
    monkeypatch.setattr(loose_track_store, "load_state", lambda _connection: {
        "status": "ready", "builder_version": loose_track_store.BUILDER_VERSION,
    })
    monkeypatch.setattr(loose_track_store, "read_totals", lambda _connection, *, categories: tallied.append(categories) or [
        {"exception_type": "Interview", "collection_name": "", "tracks": 2, "duration_seconds": 120.0},
        {"exception_type": "Non-album rarity", "collection_name": "", "tracks": 1, "duration_seconds": 60.0},
    ])
    monkeypatch.setattr(repository, "_read_library_loose_tracks",
                        lambda **_options: pytest.fail("the plain tree never reads the Loose Tracks list"))

    payload = repository.build_custom_collection_catalog_payload(query_params={"category": ["main_library"]})

    assert payload == {
        "custom_collections": [{"name": "Car", "count": 2}],
        "loose_tracks_count": 3,
        "interviews_count": 2,
    }
    assert tallied == [["main_library"]], "the counts are the tallies of the shown sources"


def test_typed_search_and_artist_urls_list_family_sections_in_one_order(
    monkeypatch,
    committed_inventory_queries_for_legacy_browse_fakes,
):
    """SEARCH-URL-SAME-01 (a search opened by URL shows what typing it shows) and main's FTC-SEARCH-NAV-028 (an
    artist's family sections keep their order with and without its search): the typed search that picks the artist,
    the artist page and the artist page with the search all list the family in the artist page's own order, never the
    Artist Tree's alphabetical order (owner 2026-11-24)."""
    from music_app.services import artist_family_postgres
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        connect=lambda _database_url: _NoopSearchSnapshotConnection(
            committed_inventory_queries_for_legacy_browse_fakes
        ),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    selected_album = _browse_album_row(artist="ДДТ", album_id=1, album_key="ddt-remixes", title="Ремиксы")
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: {
        "alias_to_canonical": {name: name for name in ("ДДТ", "Revenko Band", "Юрий Шевчук")},
        "canonical_to_aliases": {name: [name] for name in ("ДДТ", "Revenko Band", "Юрий Шевчук")},
    })
    monkeypatch.setattr(
        artist_family_postgres,
        "load_selected_artist_family_projection",
        lambda *_args, **_kwargs: {"loaded": True, "family_artists": ["Revenko Band", "Юрий Шевчук"]},
    )
    monkeypatch.setattr(repository, "_load_exact_artist_match", lambda _query, _state, **_kwargs: "")
    monkeypatch.setattr(repository, "_load_search_rows", lambda _query, _state, **_kwargs: [selected_album])
    monkeypatch.setattr(repository, "_load_selected_artist_rows", lambda _artists, _state, **_kwargs: [selected_album])
    monkeypatch.setattr(repository, "_load_artist_preview_rows", lambda *_args, **_kwargs: [
        _browse_album_row(artist="Юрий Шевчук", album_id=2, album_key="shevchuk", title="Шевчук"),
        _browse_album_row(artist="Revenko Band", album_id=3, album_key="revenko", title="Revenko"),
    ])

    def family_sections(payload):
        return [group["artist"] for group in payload["family_artist_groups"]]

    typed = repository.build_search_payload(query_params={"q": "ремиксы", "surface": "albums"})
    artist_page = repository.build_selected_artist_payload(query_params={"artist": "ДДТ"})
    search_url = repository.build_selected_artist_payload(query_params={"artist": "ДДТ", "q": "ремиксы"})

    assert typed["selected_artist"] == "ДДТ"
    assert family_sections(artist_page) == ["Юрий Шевчук", "Revenko Band"]
    assert family_sections(search_url) == family_sections(artist_page)
    assert family_sections(typed) == family_sections(artist_page)


def test_loose_tracks_shown_for_some_sources_list_only_those_sources_tracks():
    """Paging (owner, 2026-12-08): the page's counts are the tallies of the shown sources, so its rows follow
    the same sources. A built Loose Tracks row names its source as ``library_category``; the filter read only
    ``library_root_category`` and took every row for the main library."""
    from music_app.services import library_browse_postgres as browse

    tracks = [
        {"path": "/m/main.flac", "artist": "A", "library_category": "main_library"},
        {"path": "/m/hoard.flac", "artist": "A", "library_category": "hoard"},
    ]

    def shown(categories):
        return [track["path"] for track in browse._filter_non_album_snapshot_tracks(
            tracks, visible_library_categories=categories)]

    assert shown(["main_library"]) == ["/m/main.flac"]
    assert shown(["hoard"]) == ["/m/hoard.flac"]
    assert shown([]) == ["/m/main.flac", "/m/hoard.flac"]
