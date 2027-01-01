from __future__ import annotations

from contextlib import nullcontext
import re

import pytest

from music_app.services import library_inventory_postgres as inventory_module
from music_app.services.library_inventory_postgres import (
    MAX_NON_ALBUM_CANDIDATE_LIMIT,
    PostgresLibraryInventoryRepository,
    is_library_inventory_postgres_available,
)
from music_app.services.persistence_selection import (
    create_runtime_library_inventory_repository,
    select_runtime_persistence_adapter,
)


DATABASE_URL = "postgresql://album_haven_app@localhost/album_haven_test"


class FakeCursor:
    def __init__(self, *, row=None, rows=None):
        self._row = row
        self._rows = list(rows or [])

    def fetchone(self):
        return self._row

    def fetchall(self):
        return list(self._rows)


class FakeConnection:
    def __init__(self, cursors):
        self.cursors = list(cursors)
        self.calls = []
        self.settings = []

    def __enter__(self):
        return self

    def __exit__(self, _exc_type, _exc, _traceback):
        return False

    def execute(self, sql, params=None):
        if params is None:  # a planner setting around a keyed read
            self.settings.append(sql)
            return None
        self.calls.append((sql, dict(params)))
        return self.cursors.pop(0)


def repository_for(connection):
    return PostgresLibraryInventoryRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": DATABASE_URL},
        connect=lambda database_url: (
            nullcontext(connection)
            if database_url == DATABASE_URL
            else pytest.fail(f"unexpected database URL: {database_url}")
        ),
    )


def test_support_state_is_sorted_deterministic_and_loaded_by_one_nonmultiplying_query():
    connection = FakeConnection(
        [
            FakeCursor(
                row={
                    "ignored_version_keys": ["version-z", "version-a"],
                    "manual_version_links": {
                        "child-z": "parent-z",
                        "child-a": "parent-a",
                    },
                }
            )
        ]
    )

    result = repository_for(connection).load_support_state()

    assert result == {
        "ignored_version_keys": ["version-a", "version-z"],
        "manual_version_links": {
            "child-a": "parent-a",
            "child-z": "parent-z",
        },
    }
    assert len(connection.calls) == 1
    sql, params = connection.calls[0]
    assert params == {}
    assert "ignored_version_state as" in sql
    assert "manual_version_state as" in sql
    assert "select ignored_version_keys from ignored_version_state" in sql
    assert "select manual_version_links from manual_version_state" in sql
    assert "ignored_version_state join manual_version_state" not in sql.lower()


def test_inventory_reads_reuse_caller_owned_snapshot_without_opening_connections():
    connection = FakeConnection(
        [
            FakeCursor(row={"ignored_version_keys": [], "manual_version_links": {}}),
            FakeCursor(rows=[]),
        ]
    )
    repository = PostgresLibraryInventoryRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": DATABASE_URL},
        connect=lambda _database_url: pytest.fail("caller-owned snapshot opened a second connection"),
    )

    assert repository.load_support_state(connection=connection) == {
        "ignored_version_keys": [],
        "manual_version_links": {},
    }
    assert repository.load_non_album_candidates(connection=connection) == []
    assert len(connection.calls) == 2


def test_candidate_rows_retain_raw_inventory_credits_paths_root_category_and_file_entry():
    raw_row = {
        "track_id": 41,
        "track_key": "track-41",
        "track_title": "Loose Track",
        "track_metadata": {"artist": "Raw Track Artist", "artists": ["Credit One", "Credit Two"]},
        "raw_track_album": "",
        "raw_track_album_artist": "Raw Album Artist",
        "artist_id": 7,
        "artist_name": "Catalog Artist",
        "album_id": None,
        "private_path": r"D:\\Music\\Loose Track.flac",
        "relative_path": "Loose Track.flac",
        "root_id": 3,
        "root_path": r"D:\\Music",
        "root_kind": "main",
        "library_root_category": "Loose Singles",
        "file_entry": {
            "artist": "File Credit",
            "album_artist": "File Album Credit",
            "path": r"D:\\Music\\Loose Track.flac",
        },
        "raw_file_artist": "File Credit",
        "raw_file_album_artist": "File Album Credit",
        "exception_override_payload": None,
    }
    connection = FakeConnection([FakeCursor(rows=[raw_row])])

    result = repository_for(connection).load_non_album_candidates()

    assert result == [raw_row]
    assert result[0]["track_metadata"]["artists"] == ["Credit One", "Credit Two"]
    assert result[0]["file_entry"]["album_artist"] == "File Album Credit"
    assert result[0]["private_path"] == r"D:\\Music\\Loose Track.flac"
    assert result[0]["root_path"] == r"D:\\Music"
    assert result[0]["library_root_category"] == "Loose Singles"


def test_candidate_query_pushes_artist_and_text_scope_into_postgres():
    connection = FakeConnection([FakeCursor(rows=[])])

    repository_for(connection).load_non_album_candidates(
        artist_names=[" Radiohead ", "radiohead", "Thom Yorke"],
        query_terms=[" Kid ", "A", "kid"],
    )

    sql, params = connection.calls[0]
    normalized_sql = " ".join(sql.lower().split())
    assert "%(artist_names)s::text[]" in normalized_sql
    assert "lower(btrim(coalesce(library.local_artists.name, '')))" in normalized_sql
    assert "library.local_tracks.metadata -> 'artists'" in normalized_sql
    assert "{scan_cache,file_entry,artists}" in normalized_sql
    assert "lower(active_track_files.private_path) like any(%(artist_path_patterns)s::text[])" in normalized_sql
    assert "unnest(%(query_patterns)s::text[])" in normalized_sql
    assert "regexp_replace(" in normalized_sql
    assert (
        "coalesce(library.local_track_files.relative_path, "
        "active_track_files.private_path, '')"
    ) in normalized_sql
    assert "'^.*[\\\\/]'" in normalized_sql
    assert "library.local_track_files.relative_path, library.local_track_files.metadata" not in normalized_sql
    assert (
        "library.local_track_files.metadata #> '{scan_cache,file_entry,artists}', "
        "active_track_files.private_path"
    ) not in normalized_sql
    assert params["artist_names"] == ["radiohead", "thom yorke"]
    assert params["artist_path_patterns"] == ["%radiohead%", "%thom yorke%"]
    assert params["query_patterns"] == ["%a%", "%kid%"]


@pytest.mark.parametrize(
    ("requested_limit", "expected_limit"),
    [
        (0, 1),
        (-50, 1),
        (25, 25),
        (MAX_NON_ALBUM_CANDIDATE_LIMIT + 500, MAX_NON_ALBUM_CANDIDATE_LIMIT),
    ],
)
def test_candidate_filters_are_batched_deduplicated_bounded_and_parameterized(
    requested_limit,
    expected_limit,
):
    connection = FakeConnection([FakeCursor(rows=[])])

    repository_for(connection).load_non_album_candidates(
        track_ids=[9, "3", 9, ""],
        private_paths=[r"D:\\b.flac", "", r"D:\\a.flac", r"D:\\b.flac"],
        limit=requested_limit,
    )

    assert len(connection.calls) == 1
    # A keyed read runs with sequential scans off, for itself only.
    assert connection.settings == ["SET LOCAL enable_seqscan = off", "SET LOCAL enable_seqscan TO DEFAULT"]
    sql, params = connection.calls[0]
    assert "override_payload ? 'exception_type'" in sql
    assert "as exception_override_present" in sql
    assert params == {
        "track_ids": [3, 9],
        "track_id_count": 2,
        "private_paths": [r"D:\\a.flac", r"D:\\b.flac"],
        "private_path_count": 2,
        # The membership-problem group filter (eea310882, Problematic Files groups) is always passed, empty
        # when no group is asked for; the query only reads it for a group request.
        "membership_group_ids": [],
        "limit": expected_limit,
    }
    assert "%(membership_group_ids)s" not in sql, "no group filter without groups"
    assert "%(track_ids)s::bigint[]" in sql
    assert "%(private_paths)s::text[]" in sql
    assert "limit %(limit)s" in sql.lower()
    assert r"D:\\a.flac" not in sql


# Case 64: the loader's qualifying predicate moved, verbatim, into library.loose_track_qualifies (the case 64
# migration), which the Loose Tracks store's triggers call too. Its arguments carry the effective album in the
# shaper's order (the file's scanned album, then the track's, then the album title) and the ranked override
# (its exception type, then its payload), so an override's exception type still qualifies an album track.
_QUALIFIES_CALL = (
    "library.loose_track_qualifies( library.local_track_files.scan_file_album, "
    "library.local_tracks.metadata ->> 'album', library.local_albums.title, library.local_track_files.metadata, "
    "exception_override.exception_type, exception_override.override_payload )"
)


def test_candidate_query_includes_only_loose_tracks_or_meaningfully_overridden_album_tracks():
    sql = inventory_module._non_album_candidates_sql().lower()
    normalized_sql = " ".join(sql.split())
    eligible_track_file_scope = normalized_sql.split(
        "eligible_track_file_ids as (",
        1,
    )[1].split("), active_track_files as (", 1)[0]

    assert "library.local_track_files.scan_cache_stale is false" in eligible_track_file_scope
    assert "coalesce(library.local_track_files.scan_file_album, '')" in eligible_track_file_scope
    assert re.search(
        r"in\s*\(\s*'',\s*'unknown',\s*'unknown artist',\s*"
        r"'unknown album',\s*'none',\s*'null'\s*\)",
        eligible_track_file_scope,
    )
    assert " ~ " in eligible_track_file_scope
    assert _QUALIFIES_CALL in normalized_sql
    assert "nullif(btrim(ranked_exception_overrides.override_payload ->> 'exception_type'), '')" in sql
    assert "jsonb_typeof(ranked_exception_overrides.override_payload) = 'string'" in sql
    assert "then nullif(btrim(ranked_exception_overrides.override_payload #>> '{}'), '')" in sql


def test_candidate_query_does_not_treat_a_detached_track_with_a_real_album_as_non_album():
    sql = inventory_module._non_album_candidates_sql().lower()
    normalized_sql = " ".join(sql.split())
    loose_track_path = normalized_sql.split(
        "eligible_track_file_ids as (",
        1,
    )[1].split(" union ", 1)[0]

    # A detached relational album is not itself a non-album signal. The stored
    # scan projection must drive the indexed prefilter, while the effective
    # album predicate keeps the Python shaper's blank/unknown/marker semantics.
    assert "library.local_tracks.album_id is null" not in normalized_sql
    assert "library.local_track_files.scan_file_album" in normalized_sql
    assert "library.local_tracks.metadata ->> 'album'" in normalized_sql
    assert "library.local_albums.title" in normalized_sql
    assert re.search(
        r"in\s*\(\s*'',\s*'unknown',\s*'unknown artist',\s*"
        r"'unknown album',\s*'none',\s*'null'\s*\)",
        normalized_sql,
    )
    assert " ~ " in normalized_sql
    assert _QUALIFIES_CALL in normalized_sql


def test_candidate_query_excludes_stale_files_and_files_belonging_to_inactive_roots():
    sql = inventory_module._non_album_candidates_sql().lower()

    assert "library.local_track_files.scan_cache_stale is false" in sql
    assert "metadata #>> '{scan_cache,stale}'" not in sql
    assert "join library.library_roots" in sql
    assert "library.library_roots.id = active_track_files.library_root_id" in sql
    assert "library.library_roots.is_active is true" in sql
    assert "left join library.library_roots" not in sql


def test_candidate_query_keeps_reused_active_file_cte_key_only_and_rejoins_required_file_data():
    sql = inventory_module._non_album_candidates_sql().lower()
    active_file_cte = sql.split("active_track_files as (", 1)[1].split(
        "),\n        exception_candidates as (",
        1,
    )[0]
    active_file_projection = active_file_cte.split("from library.local_track_files", 1)[0]

    assert active_file_projection.split() == [
        "select",
        "library.local_track_files.id,",
        "library.local_track_files.track_id,",
        "library.local_track_files.private_path,",
        "library.local_track_files.library_root_id",
    ]
    assert "library.local_track_files.scan_cache_stale is false" in active_file_cte
    assert "metadata #>> '{scan_cache,stale}'" not in active_file_cte
    assert "library.local_track_files.private_path = any(%(private_paths)s::text[])" in active_file_cte

    assert "join library.local_track_files\n          on library.local_track_files.id = active_track_files.id" in sql
    assert "library.local_track_files.relative_path" in sql
    assert "library.local_track_files.file_size_bytes" in sql
    assert "library.local_track_files.modified_at" in sql
    assert "library.local_track_files.content_signature" in sql
    assert "library.local_track_files.metadata as track_file_metadata" in sql
    assert "library.local_track_files.metadata #> '{scan_cache,file_entry}'" in sql
    assert "jsonb_build_object" in sql
    assert "'local_album_membership_problem'" in sql
    assert "active_track_files.relative_path" not in sql
    assert "active_track_files.metadata as track_file_metadata" not in sql
    assert "active_track_files.file_entry" not in sql

    assert "partition by exception_candidates.track_file_id" in sql
    assert "exception_candidates.match_priority" in sql
    assert "exception_candidates.updated_at desc" in sql
    assert "exception_candidates.id desc" in sql
    assert "where ranked_exception_overrides.match_rank = 1" in sql
    assert "library.local_tracks.album_id is null" not in sql
    assert "library.local_track_files.scan_file_album" in sql
    assert "library.local_tracks.metadata ->> 'album'" in sql
    assert "library.local_albums.title" in sql
    assert _QUALIFIES_CALL in " ".join(sql.split())
    assert "active_track_files.private_path," in sql
    assert "active_track_files.id\n        limit %(limit)s" in sql


def test_candidate_query_projects_only_json_fields_consumed_by_non_album_shaper():
    sql = inventory_module._non_album_candidates_sql().lower()

    assert "library.local_tracks.metadata as track_metadata" in sql
    assert "library.local_tracks.metadata -> 'artist' as raw_track_artist" in sql
    assert "library.local_tracks.metadata -> 'year' as raw_track_year" in sql
    assert "library.local_artists.metadata as artist_metadata" not in sql
    assert "library.local_albums.metadata as album_metadata" not in sql
    assert "library.local_albums.metadata -> 'edition' as album_edition" in sql
    assert (
        "library.local_albums.metadata -> 'cover_revision' as album_cover_revision"
        in sql
    )
    assert "library.local_track_files.metadata as track_file_metadata" in sql
    assert "library.local_track_files.metadata #> '{scan_cache,file_entry}'" in sql
    assert "'local_album_membership_problem'" in sql
    assert "library.library_roots.metadata as root_metadata" not in sql


def test_candidate_query_reuses_scan_published_membership_problem_without_removed_cte():
    sql = inventory_module._non_album_candidates_sql().lower()

    assert not re.search(r"\b(from|join)\s+local_album_membership\b", sql)
    assert (
        "library.local_track_files.metadata #>> "
        "'{scan_cache,file_entry,local_album_membership_problem}'"
    ) in sql


def test_candidate_query_prefilters_active_files_through_four_indexed_eligibility_paths():
    sql = inventory_module._non_album_candidates_sql().lower()
    assert "eligible_track_file_ids as (" in sql
    eligible_cte = sql.split("eligible_track_file_ids as (", 1)[1].split(
        "),\n        active_track_files as (",
        1,
    )[0]
    eligibility_paths = eligible_cte.split("\n\n          union\n\n")

    assert len(eligibility_paths) == 4
    assert "union all" not in eligible_cte
    assert "override_payload" not in eligible_cte

    loose_track_path, scanned_exception_path, private_path_override_path, track_id_override_path = eligibility_paths
    assert "scan_cache_stale is false" in scanned_exception_path
    assert "bootstrap_context.library_id = library.local_tracks.library_id" in scanned_exception_path
    assert "{scan_cache,file_entry,exception_type}" in scanned_exception_path
    assert (
        "in ('interview', 'non-album rarity', 'non album rarity', 'custom collection')"
        in scanned_exception_path
    )
    assert "select library.local_track_files.id as track_file_id" in loose_track_path
    assert "from library.local_tracks" in loose_track_path
    assert "bootstrap_context.library_id = library.local_tracks.library_id" in loose_track_path
    assert "library.local_track_files.track_id = library.local_tracks.id" in loose_track_path
    assert "library.local_track_files.scan_cache_stale is false" in loose_track_path
    assert "library.local_track_files.scan_file_album" in loose_track_path
    assert "library.local_tracks.album_id is null" not in loose_track_path

    assert "select library.local_track_files.id as track_file_id" in private_path_override_path
    assert "from library.exception_overrides" in private_path_override_path
    assert "bootstrap_context.library_id = library.exception_overrides.library_id" in private_path_override_path
    assert "library.local_track_files.private_path = library.exception_overrides.track_key" in private_path_override_path
    assert "library.local_tracks.id = library.local_track_files.track_id" in private_path_override_path
    assert "library.local_tracks.library_id = library.exception_overrides.library_id" in private_path_override_path

    assert "select library.local_track_files.id as track_file_id" in track_id_override_path
    assert "from library.exception_overrides" in track_id_override_path
    assert "bootstrap_context.library_id = library.exception_overrides.library_id" in track_id_override_path
    assert "library.local_tracks.id = library.exception_overrides.track_id" in track_id_override_path
    assert "library.local_tracks.library_id = library.exception_overrides.library_id" in track_id_override_path
    assert "library.local_track_files.track_id = library.local_tracks.id" in track_id_override_path

    active_file_cte = sql.split("active_track_files as (", 1)[1].split(
        "),\n        exception_candidates as (",
        1,
    )[0]
    assert "join eligible_track_file_ids" in active_file_cte
    assert "eligible_track_file_ids.track_file_id = library.local_track_files.id" in active_file_cte
    assert sql.index("eligible_track_file_ids as (") < sql.index("active_track_files as (")
    assert sql.index("active_track_files as (") < sql.index("ranked_exception_overrides as (")

    assert "0 as match_priority" in sql
    assert "1 as match_priority" in sql
    assert "exception_candidates.match_priority" in sql
    assert "where ranked_exception_overrides.match_rank = 1" in sql
    assert "library.local_tracks.album_id is null" not in sql
    assert "library.local_track_files.scan_file_album" in loose_track_path
    assert _QUALIFIES_CALL in " ".join(sql.split())


def test_candidate_query_selects_private_path_override_before_track_id_then_newest_and_id():
    sql = inventory_module._non_album_candidates_sql().lower()

    assert "exception_candidates as" in sql
    assert "ranked_exception_overrides as" in sql
    assert "active_track_files.private_path = library.exception_overrides.track_key" in sql
    assert "library.local_tracks.id = library.exception_overrides.track_id" in sql
    assert "0 as match_priority" in sql
    assert "1 as match_priority" in sql
    assert "union all" in sql
    assert "partition by exception_candidates.track_file_id" in sql
    precedence = "exception_candidates.match_priority"
    newest = "exception_candidates.updated_at desc"
    deterministic_tiebreaker = "exception_candidates.id desc"
    assert sql.index(precedence) < sql.index(newest) < sql.index(deterministic_tiebreaker)
    assert "where ranked_exception_overrides.match_rank = 1" in sql
    assert "on exception_override.track_file_id = active_track_files.id" in sql


def test_non_album_membership_only_scope_filters_before_the_row_limit():
    sql = " ".join(
        inventory_module._non_album_candidates_sql(
            unassigned_only=True,
            membership_problems_only=True,
        ).lower().split()
    )

    tail = sql.rsplit(" where ", 1)[1]
    membership = "metadata #>> '{scan_cache,file_entry,local_album_membership_problem}'"
    assert membership in tail
    assert tail.index(membership) < tail.index("limit %(limit)s")
    assert "exception_override.exception_type is not null" not in tail
    eligible = sql.split("eligible_track_file_ids as (", 1)[1].split("active_track_files as (", 1)[0]
    assert " union " not in eligible
    assert "join library.local_tracks membership_tracks" in eligible
    assert "membership_tracks.album_id is null" in eligible


def test_membership_group_hydration_is_unbounded_and_pushed_into_eligibility():
    sql = " ".join(
        inventory_module._non_album_candidates_sql(
            unassigned_only=True,
            membership_problems_only=True,
            membership_groups=True,
        ).lower().split()
    )

    eligible = sql.split("eligible_track_file_ids as (", 1)[1].split("active_track_files as (", 1)[0]
    assert "%(membership_group_ids)s::text[]" in eligible
    assert "btrim(roots.id::text) || chr(1)" in eligible
    assert "library.local_path_style(files.private_path)" in eligible
    assert "limit %(limit)s" not in sql


def test_membership_group_filter_preserves_projected_identity_bytes():
    connection = FakeConnection([FakeCursor(rows=[])])
    repository_for(connection).load_non_album_candidates(
        membership_problems_only=True,
        membership_group_ids=["root\x01Music/Album ", "root\x01Music/Album"],
    )

    _sql, params = connection.calls[0]
    assert params["membership_group_ids"] == [
        "root\x01Music/Album",
        "root\x01Music/Album ",
    ]


def test_membership_group_headers_group_before_the_limit():
    sql = " ".join(
        inventory_module._membership_problem_group_headers_sql(bounded=True).lower().split()
    )

    assert "tracks.album_id is null" in sql
    assert "local_album_membership_problem" in sql
    assert "group by btrim(roots.id::text) || chr(1)" in sql
    assert "fetch first %(limit)s rows with ties" in sql
    assert "root_id || '/' || folder_path" not in sql
    assert "overrides.updated_at desc" in sql
    assert "overrides.id desc" in sql
    assert sql.index("case when overrides.track_key = files.private_path") < sql.index(
        "overrides.updated_at desc"
    ) < sql.index("overrides.id desc")
    assert "case when exception_override.override_payload ? 'exception_type'" in sql
    assert "else files.metadata #>> '{scan_cache,file_entry,exception_type}'" in sql
    assert "local_album_membership_problem" in sql
    assert "))) = ''" in sql
    assert sql.index("))) = ''") < sql.index("group by btrim(roots.id::text)")
    assert (
        'lower(coalesce(album_artist, \'\') collate "und-x-icu") collate "c"'
        in sql
    )


def test_membership_group_header_and_hydration_share_physical_folder_identity():
    header_sql = " ".join(
        inventory_module._membership_problem_group_headers_sql(bounded=True).lower().split()
    )
    hydration_sql = " ".join(
        inventory_module._non_album_candidates_sql(
            unassigned_only=True,
            membership_problems_only=True,
            membership_groups=True,
        ).lower().split()
    )

    identity = "btrim(roots.id::text) || chr(1) || regexp_replace(case"
    assert identity in header_sql
    assert identity in hydration_sql
    assert "library.local_path_style(files.private_path)" in header_sql
    assert "library.local_path_style(files.private_path)" in hydration_sql
    assert "as membership_group_id" in hydration_sql
    assert "as membership_group_folder" in hydration_sql


def test_a_loose_group_shows_its_folder_as_the_path_writes_it_not_the_folded_key():
    from music_app.services.album_local_membership import physical_album_folder_display_sql

    hydration_sql = " ".join(
        inventory_module._non_album_candidates_sql(
            unassigned_only=True, membership_problems_only=True, membership_groups=True,
        ).split()
    )
    shown = " ".join(physical_album_folder_display_sql("active_track_files.private_path").split())

    assert f"{shown} as membership_group_folder" in hydration_sql
    assert "local_path_key" not in shown.split("else")[0], "The Windows folder is shown folded to lower case."


def test_complete_membership_group_headers_are_not_clamped():
    sql = " ".join(
        inventory_module._membership_problem_group_headers_sql(bounded=False).lower().split()
    )

    assert "fetch first" not in sql
    assert "limit %(limit)s" not in sql


def test_inventory_sql_has_no_musicbrainz_or_lastfm_authority_selectors():
    sql = "\n".join(
        (
            inventory_module._support_state_sql(),
            inventory_module._non_album_candidates_sql(),
        )
    ).lower()

    for forbidden in ("mbid", "musicbrainz", "lastfm", "last.fm"):
        assert forbidden not in sql


def test_non_album_candidates_read_stored_membership_without_per_row_cte_scans():
    sql = " ".join(inventory_module._non_album_candidates_sql().lower().split())
    assert "(select problem from local_album_membership" not in sql
    assert "exists (select 1 from local_album_membership" not in sql
    assert "library.local_track_files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}'" in sql


def test_non_album_candidate_query_projects_custom_collection_name():
    sql = " ".join(inventory_module._non_album_candidates_sql().lower().split())

    assert (
        "exception_override.override_payload ->> 'custom_collection_name' "
        "as custom_collection_name"
    ) in sql


def test_inventory_runtime_selection_requires_url_and_driver_and_builds_repository(monkeypatch):
    class FakePsycopg:
        @staticmethod
        def connect(*_args, **_kwargs):
            raise AssertionError("availability must not connect")

    monkeypatch.setattr(inventory_module, "psycopg", FakePsycopg())
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": DATABASE_URL,
        "PERSISTENCE_BACKENDS": {"library_inventory": "postgres"},
    }

    assert is_library_inventory_postgres_available(config) is True
    selection = select_runtime_persistence_adapter("library_inventory", config)
    repository = create_runtime_library_inventory_repository(config, connect=lambda _url: None)

    assert selection.requested_backend == "postgres"
    assert selection.effective_backend == "postgres"
    assert isinstance(repository, PostgresLibraryInventoryRepository)


@pytest.mark.parametrize(
    "config",
    [
        None,
        {},
        {"ALBUM_HAVEN_APP_DATABASE_URL": ""},
    ],
)
def test_inventory_runtime_selection_rejects_missing_database_url(config, monkeypatch):
    class FakePsycopg:
        connect = object()

    monkeypatch.setattr(inventory_module, "psycopg", FakePsycopg())

    assert is_library_inventory_postgres_available(config) is False
    if isinstance(config, dict):
        selected_config = dict(config)
        selected_config["PERSISTENCE_BACKENDS"] = {"library_inventory": "postgres"}
        with pytest.raises(ValueError, match="Postgres runtime persistence adapter"):
            select_runtime_persistence_adapter("library_inventory", selected_config)


def test_inventory_runtime_selection_rejects_missing_driver(monkeypatch):
    monkeypatch.setattr(inventory_module, "psycopg", None)
    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": DATABASE_URL,
        "PERSISTENCE_BACKENDS": {"library_inventory": "postgres"},
    }

    assert is_library_inventory_postgres_available(config) is False
    with pytest.raises(ValueError, match="Postgres runtime persistence adapter"):
        select_runtime_persistence_adapter("library_inventory", config)


def test_inventory_repository_rejects_missing_database_url_before_connecting():
    repository = PostgresLibraryInventoryRepository(
        {},
        connect=lambda _url: pytest.fail("missing URL must fail before connect"),
    )

    with pytest.raises(RuntimeError, match="ALBUM_HAVEN_APP_DATABASE_URL is required"):
        repository.load_support_state()


def _cte_body(sql: str, name: str) -> tuple[str, str]:
    """(the keyword after AS, the body) of CTE ``name``: the text up to the next top-level CTE or SELECT."""
    match = re.search(rf"\s{name} as (materialized )?\(", sql)
    assert match, f"no CTE {name}"
    depth, start = 1, match.end()
    for index in range(start, len(sql)):
        depth += {"(": 1, ")": -1}.get(sql[index], 0)
        if depth == 0:
            return (match.group(1) or "").strip(), sql[start:index]
    raise AssertionError(f"CTE {name} is not closed")


def test_a_drain_batch_reads_overrides_in_materialized_steps_that_no_outer_row_can_rerun():
    """Case 55: a folder batch's overrides are read once per statement. batch_keys, override_hits,
    exception_candidates and their ranking are each AS MATERIALIZED; exception_overrides is read only inside
    override_hits, one scan per branch keyed by the batch's keys as an array (no join to the keys and no lateral,
    so nothing re-scans the table per key), referring to nothing but batch_keys and bootstrap_context; nothing
    after it reads exception_overrides again."""
    sql = " ".join(inventory_module._non_album_candidates_sql(
        unassigned_only=True, membership_problems_only=True, all_roots=True, membership_folders=True,
    ).lower().split()).replace(" ( ", " (").replace(" )", ")")
    sql = "\n " + sql.replace(", ", ",\n ")
    for name in ("batch_keys", "override_hits", "exception_candidates", "ranked_exception_overrides"):
        keyword, _body = _cte_body(sql, name)
        assert keyword == "materialized", f"{name} must be AS MATERIALIZED"
    _keyword, hits = _cte_body(sql, "override_hits")
    assert hits.count("from library.exception_overrides overrides") == 2, "one scan per branch"
    assert hits.count("= any(array(select batch_keys.") == 2, "each branch keyed by the batch's array"
    assert sql.count("library.exception_overrides") == hits.count("library.exception_overrides"), (
        "exception_overrides is read only inside override_hits")
    outer = set(re.findall(r"\b([a-z_]+)\.(?:private_path|track_id|library_id)\b", hits)) - {"overrides"}
    assert outer <= {"batch_keys", "bootstrap_context"}, f"override_hits refers to an outer row: {outer}"
    assert "lateral" not in hits, "a set join of the batch keys, never a per-key lateral"


def test_the_loose_tracks_build_page_bounds_every_branch_and_takes_each_branches_first_tracks():
    """Review L3: the one-time build pages its candidate tracks by id. The bound after the union made every
    page read and de-duplicate every eligible file after it (quadratic over the build). Each branch now reads
    only its first ``limit`` distinct tracks after the bound, so a page never reads the tracks after it."""
    sql = " ".join(inventory_module._non_album_candidate_track_ids_sql(count=False).split())
    branches = sql.split(" union ")
    assert len(branches) == 5
    for branch in branches:
        assert re.search(r"select distinct \S*track_id ", branch), branch
        assert re.search(r"and \S*track_id > %\(after\)s order by \S*track_id limit %\(limit\)s", branch), branch
    assert sql.endswith("from candidate_tracks order by track_id limit %(limit)s")
    count_sql = " ".join(inventory_module._non_album_candidate_track_ids_sql(count=True).split())
    assert "%(after)s" not in count_sql and "%(limit)s" not in count_sql
    assert "count(distinct track_id) as candidate_tracks" in count_sql


def test_a_failed_keyed_candidate_read_raises_its_own_error_not_the_seqscan_reset():
    """Review L4: a failed statement aborts the transaction, so resetting enable_seqscan afterwards raised
    "current transaction is aborted" and hid the original error. The failed read raises its own error and
    sends nothing more; its rollback undoes the SET LOCAL."""
    statements = []

    class AbortingConnection:
        aborted = False

        def execute(self, sql, params=None):
            statements.append(" ".join(str(sql).split()))
            if self.aborted:
                raise RuntimeError("current transaction is aborted")
            if "SET LOCAL" not in sql:
                self.aborted = True
                raise RuntimeError("the keyed candidate read failed")
            return FakeCursor(rows=[])

    repository = PostgresLibraryInventoryRepository({"ALBUM_HAVEN_APP_DATABASE_URL": DATABASE_URL})
    with pytest.raises(RuntimeError, match="keyed candidate read failed"):
        repository.load_non_album_candidates(track_ids=[1, 2], connection=AbortingConnection())
    assert statements[0] == "SET LOCAL enable_seqscan = off"
    assert len(statements) == 2


def test_a_keyed_candidate_read_resets_seqscan_once_it_succeeds():
    statements = []

    class Connection:
        def execute(self, sql, params=None):
            statements.append(" ".join(str(sql).split()))
            return FakeCursor(rows=[])

    repository = PostgresLibraryInventoryRepository({"ALBUM_HAVEN_APP_DATABASE_URL": DATABASE_URL})
    assert repository.load_non_album_candidates(track_ids=[1, 2], connection=Connection()) == []
    assert statements[0] == "SET LOCAL enable_seqscan = off"
    assert statements[-1] == "SET LOCAL enable_seqscan TO DEFAULT"
    assert len(statements) == 3


@pytest.mark.parametrize("flags", [
    {"keyed_tracks": True},
    {"membership_folders": True, "membership_problems_only": True, "unassigned_only": True},
    {"keyed_tracks": True, "filter_artists": True, "filter_query": True, "all_roots": True},
])
def test_a_batch_main_select_reads_only_its_keyed_relations(flags):
    """Review L5: a batch's main select (case 55, case 64) is built with the keyed lookups' aliases, not by
    rewriting the shared SQL's text: below its CTEs, no library table is named outside a keyed lookup."""
    sql = " ".join(inventory_module._non_album_candidates_sql(**flags).split())
    main = sql[sql.index("select batch_tracks.id as track_id,"):]
    lookups = re.findall(r"select (\w+)\.\* from library\.(\w+) \1 where \1\.id = ", main)
    assert sorted(table for _alias, table in lookups) == [
        "library_roots", "local_albums", "local_artists", "local_track_files", "local_tracks"]
    outside = re.sub(r"select (\w+)\.\* from library\.\w+ \1 where", "", main)
    assert not re.search(r"library\.(local_tracks|local_track_files|local_artists|local_albums|library_roots)\b",
                         outside), "the main select names a library table outside a keyed lookup"


def test_a_keyed_load_finds_its_files_with_one_read():
    """The probe by track returns what the later steps need, so a file is read twice: found, then its own row."""
    sql = inventory_module._non_album_candidates_sql(keyed_tracks=True, all_roots=True, unlimited=True)
    assert sql.count("from library.local_track_files") == 2
