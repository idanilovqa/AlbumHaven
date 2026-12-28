from __future__ import annotations

from datetime import datetime

import pytest

import music_app.services.cover_lookup_tasks_postgres as cover_lookup_tasks_postgres
from music_app.services.edit_tag_timings import collect_persistence_stages
from music_app.services.cover_lookup_tasks_postgres import CoverLookupTasksPostgresAdapter


class _Cursor:
    def __init__(self, rows=()):
        self._rows = list(rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _Connection:
    def __init__(self, *, count_rows=(), page_rows=()):
        self.count_rows = list(count_rows)
        self.page_rows = list(page_rows)
        self.operations = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return None

    def execute(self, sql, params=None):
        normalized_sql = " ".join(str(sql).lower().split())
        self.operations.append((normalized_sql, params))
        if "bootstrap_context_ready" in normalized_sql:
            return _Cursor([{"bootstrap_context_ready": 1}])
        if "as active_count" in normalized_sql:
            return _Cursor(self.count_rows)
        return _Cursor(self.page_rows)


def _adapter(connection):
    return CoverLookupTasksPostgresAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://example/test"},
        connect=lambda _database_url: connection,
    )


def test_reusable_notification_read_is_scoped_and_returns_only_one_payload():
    connection = _Connection(page_rows=[{
        "task_key": "existing-task", "status": "completed",
        "metadata": {"source_payload": {"id": "existing-task"}},
    }])

    task = _adapter(connection).load_reusable_notification(
        {"C:/Music/Album/01.flac"}, manual_urls=["https://example.com/new.jpg"],
        excluded_task_ids={"busy-task"},
    )

    assert task["id"] == "existing-task"
    sql, params = connection.operations[-1]
    assert "bootstrap_context.library_id = ops.cover_lookup_tasks.library_id" in sql
    assert "ops.cover_lookup_track_path_set" in sql
    assert "md5(" in sql
    assert "= ops.cover_lookup_track_path_set(to_jsonb(%s::text[])" in sql
    assert "ops.cover_lookup_tasks.task_key = any" in sql
    assert "limit 1" in sql
    assert ["busy-task"] in params
    assert "provider_payload" in sql


@pytest.mark.parametrize("windows_paths", [False, True])
def test_reusable_notification_prefilters_with_indexed_set_then_verifies_exact_set(windows_paths):
    sql = cover_lookup_tasks_postgres._load_reusable_notification_sql(windows_paths=windows_paths)
    assert f", {str(windows_paths).lower()})" in sql
    assert "md5(ops.cover_lookup_track_path_set(" in sql
    assert "= ops.cover_lookup_track_path_set(to_jsonb(%s::text[])" in sql
    assert "jsonb_array_elements_text" not in sql


def test_notification_rows_keep_the_authoritative_album_key():
    row = cover_lookup_tasks_postgres._task_row(
        {
            "id": "lookup-task",
            "artist": "Artist",
            "album": "Album",
            "year": 2026,
            "save_generation": "save-generation-1",
            "album_payload": {"key": "artist::album::year::2026"},
        },
        source_index=0,
    )

    assert row["album_key"] == "artist::album::year::2026"
    assert row["provider_payload"]["save_generation"] == "save-generation-1"


def test_a_notification_write_names_its_connection_wait_statements_and_commit():
    with collect_persistence_stages() as stages:
        _adapter(_Connection()).upsert_notifications([({"id": "a" * 32, "status": "running"}, 1)])

    assert list(stages) == ["connection_wait", "statements", "commit"]


def test_notification_order_survives_new_activity_and_legacy_row_loading():
    original = "2026-05-17T00:01:00+00:00"
    row = cover_lookup_tasks_postgres._task_row({
        "id": "old-card", "status": "pending",
        "created_at": "2026-11-02T12:00:00+00:00",
        "notification_order_at": original,
    }, source_index=0)
    assert row["metadata"]["notification_order_at"] == original
    loaded = cover_lookup_tasks_postgres._task_from_row({
        "task_key": "old-card", "status": "completed",
        "requested_at": "2026-05-17T00:00:00+00:00", "completed_at": original,
        "metadata": {"source_payload": {"id": "old-card"}},
    })
    assert loaded["notification_order_at"] == original


def test_every_notification_read_uses_the_persisted_order_key():
    sqls = [
        cover_lookup_tasks_postgres._load_notifications_sql(),
        cover_lookup_tasks_postgres._load_notification_summaries_sql(),
        cover_lookup_tasks_postgres._load_notification_summary_page_sql(
            has_cursor=True, active_only=False, has_task_ids=False,
        ),
    ]
    for sql in sqls:
        assert "notification_order_at" in sql
    upsert = cover_lookup_tasks_postgres._upsert_notification_sql()
    assert "ops.cover_lookup_tasks.metadata ->> 'notification_order_at'" in upsert
    assert "excluded.metadata || jsonb_build_object" in upsert


def test_load_notification_reads_one_full_persisted_task_by_id():
    connection = _Connection(
        page_rows=[
            {
                "task_key": "persisted-task",
                "status": "completed",
                "requested_at": datetime.fromisoformat("2026-10-25T12:00:00+00:00"),
                "completed_at": datetime.fromisoformat("2026-10-25T12:01:00+00:00"),
                "album_key": "artist|album|2026",
                "selected_cover_private_path": None,
                "provider_payload": {},
                "error_message": None,
                "metadata": {
                    "source_family": "runtime_cover_lookup_notifications_adapter",
                    "source_payload": {
                        "id": "persisted-task",
                        "track_paths": ["C:/Music/Artist/Album/01.flac"],
                        "possible_matches": [{"id": "candidate-1"}],
                    },
                },
            }
        ]
    )

    task = _adapter(connection).load_notification("persisted-task")

    assert task["id"] == "persisted-task"
    assert task["track_paths"] == ["C:/Music/Artist/Album/01.flac"]
    assert task["possible_matches"] == [{"id": "candidate-1"}]
    sql, params = connection.operations[-1]
    assert "ops.cover_lookup_tasks.task_key = %s" in sql
    assert "limit 1" in sql
    assert params == ("persisted-task",)


def test_adapter_uses_prewarmed_default_pool_when_connector_not_injected(monkeypatch):
    database_url = "postgresql://example/test"
    connection = _Connection(
        count_rows=[{"total_count": 528, "active_count": 3, "finished_count": 525}]
    )
    pool_calls = []

    def pooled_connection(actual_database_url, *, workload):
        pool_calls.append((actual_database_url, workload))
        return connection

    monkeypatch.setattr(
        cover_lookup_tasks_postgres,
        "_pooled_connection",
        pooled_connection,
        raising=False,
    )
    monkeypatch.setattr(
        cover_lookup_tasks_postgres,
        "_connect",
        lambda _database_url: pytest.fail("direct connection should not be opened"),
    )

    adapter = CoverLookupTasksPostgresAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": database_url}
    )

    assert adapter.count_notifications()["total_count"] == 528
    assert pool_calls == [(database_url, "default")]


def _row(task_id: str, timestamp: str, *, status: str = "completed"):
    return {
        "task_key": task_id,
        "effective_timestamp": datetime.fromisoformat(timestamp),
        "task_summary": {
            "id": task_id,
            "status": status,
            "artist": "Artist",
            "album_payload": {"name": "Album"},
        },
    }


def test_count_notifications_uses_one_filtered_aggregate_query():
    connection = _Connection(
        count_rows=[{
            "total_count": 528,
            "active_count": 3,
            "finished_count": 525,
            "membership_revision": "membership-v2",
        }]
    )

    counts = _adapter(connection).count_notifications()

    assert counts == {
        "total_count": 528,
        "active_count": 3,
        "finished_count": 525,
        "membership_revision": "membership-v2",
    }
    count_operations = [
        item for item in connection.operations if "as active_count" in item[0]
    ]
    assert len(count_operations) == 1
    sql, params = count_operations[0]
    assert "count(*) filter ( where" in sql
    assert "source_family" in sql
    assert "job_kind" in sql
    assert "save_remote_selection" in sql
    assert "md5(string_agg(" in sql
    assert "ops.cover_lookup_tasks.task_key" in sql
    assert params == (
        ["pending", "running"],
        ["completed", "failed", "canceled"],
        ["pending", "running"],
        ["cover_lookup_notifications", "runtime_cover_lookup_notifications_adapter"],
    )


def test_interrupt_stale_notifications_atomically_terminalizes_active_rows():
    connection = _Connection(
        page_rows=[{"task_key": "orphaned-task"}],
    )
    stale_before = datetime.fromisoformat("2026-10-17T17:45:00+00:00")
    completed_at = datetime.fromisoformat("2026-10-17T18:00:00+00:00")

    interrupted = _adapter(connection).interrupt_stale_notifications(
        stale_before=stale_before,
        completed_at=completed_at,
    )

    assert interrupted == {"orphaned-task"}
    sql, params = connection.operations[-1]
    assert "update ops.cover_lookup_tasks" in sql
    assert "status = 'failed'" in sql
    assert "source_family" in sql
    assert "candidate_updated_at" in sql
    assert "greatest(" in sql
    assert "'message', %s::text" in sql
    assert "returning ops.cover_lookup_tasks.task_key" in sql
    assert ["pending", "running"] in params
    assert stale_before in params
    assert completed_at in params


def test_load_notification_summary_page_returns_newest_first_page_and_counts():
    rows = [
        _row("newest", "2026-10-17T18:00:02+00:00"),
        _row("middle", "2026-10-17T18:00:01+00:00"),
        _row("oldest", "2026-10-17T18:00:00+00:00"),
    ]
    connection = _Connection(
        count_rows=[{"total_count": 3, "active_count": 0, "finished_count": 3}],
        page_rows=rows,
    )

    page = _adapter(connection).load_notification_summary_page(
        limit=2, cursor=None, active_only=False
    )

    assert [item["id"] for item in page["items"]] == ["newest", "middle"]
    assert page["next_cursor"]
    assert page["counts"] == {
        "total_count": 3,
        "active_count": 0,
        "finished_count": 3,
        "membership_revision": "",
    }
    page_sql, page_params = connection.operations[-1]
    assert "offset %s" not in page_sql
    assert "job_kind" in page_sql
    assert "order by coalesce(" in page_sql
    assert "ops.cover_lookup_tasks.task_key desc" in page_sql
    assert page_params[-1] == 3


def test_duplicate_timestamp_cursor_uses_timestamp_and_task_key():
    timestamp = "2026-10-17T18:00:00+00:00"
    first_connection = _Connection(
        count_rows=[{"total_count": 3, "active_count": 0, "finished_count": 3}],
        page_rows=[
            _row("task-c", timestamp),
            _row("task-b", timestamp),
            _row("task-a", timestamp),
        ],
    )
    first_page = _adapter(first_connection).load_notification_summary_page(
        limit=2, cursor=None, active_only=False
    )

    second_connection = _Connection(
        count_rows=[{"total_count": 3, "active_count": 0, "finished_count": 3}],
        page_rows=[_row("task-a", timestamp)],
    )
    second_page = _adapter(second_connection).load_notification_summary_page(
        limit=2, cursor=first_page["next_cursor"], active_only=False
    )

    assert [item["id"] for item in second_page["items"]] == ["task-a"]
    page_sql, page_params = second_connection.operations[-1]
    assert (
        "ops.cover_lookup_tasks.requested_at), ops.cover_lookup_tasks.task_key) "
        "< (%s::timestamptz, %s)"
    ) in page_sql
    assert page_params[-3:-1] == (timestamp, "task-b")


def test_active_only_page_filters_pending_and_running_and_caps_limit_at_50():
    connection = _Connection(
        count_rows=[{"total_count": 4, "active_count": 2, "finished_count": 2}],
        page_rows=[_row("running", "2026-10-17T18:00:00+00:00", status="running")],
    )

    page = _adapter(connection).load_notification_summary_page(
        limit=500, cursor=None, active_only=True
    )

    assert [item["id"] for item in page["items"]] == ["running"]
    page_sql, page_params = connection.operations[-1]
    assert "status = any(%s::text[])" in page_sql
    assert page_params[0] == [
        "cover_lookup_notifications",
        "runtime_cover_lookup_notifications_adapter",
    ]
    assert page_params[-2] == ["pending", "running"]
    assert page_params[-1] == 51


def test_active_page_also_returns_requested_mounted_terminal_tasks():
    connection = _Connection(
        count_rows=[{"total_count": 3, "active_count": 1, "finished_count": 2}],
        page_rows=[
            _row("running", "2026-10-17T18:00:02+00:00", status="running"),
            _row("mounted-terminal", "2026-10-17T18:00:01+00:00"),
        ],
    )

    page = _adapter(connection).load_notification_summary_page(
        limit=50,
        cursor=None,
        active_only=True,
        task_ids=("mounted-terminal",),
    )

    assert [item["id"] for item in page["items"]] == ["running", "mounted-terminal"]
    page_sql, page_params = connection.operations[-1]
    assert "ops.cover_lookup_tasks.status = any(%s::text[])" in page_sql
    assert "ops.cover_lookup_tasks.task_key = any(%s::text[])" in page_sql
    assert " or " in page_sql
    assert page_params[-3] == ["pending", "running"]
    assert page_params[-2] == ["mounted-terminal"]
    assert page_params[-1] == 52


@pytest.mark.parametrize(
    "cursor",
    [
        "not-base64!",
        "e30",  # {}
        "eyJ0aW1lc3RhbXAiOiJub3QtYS10aW1lIiwidGFza19rZXkiOiJ4In0",
        "eyJ0aW1lc3RhbXAiOiIyMDI2LTEwLTE3VDE4OjAwOjAwIiwidGFza19rZXkiOiJ4In0",
        "eyJ0aW1lc3RhbXAiOiIyMDI2LTEwLTE3VDE4OjAwOjAwKzAwOjAwIiwidGFza19rZXkiOiIifQ",
    ],
)
def test_notification_summary_page_rejects_malformed_cursor(cursor):
    with pytest.raises(ValueError, match="cursor"):
        _adapter(_Connection()).load_notification_summary_page(
            limit=50, cursor=cursor, active_only=False
        )


def test_notification_summary_page_items_omit_tracks_and_local_paths():
    row = _row("compact", "2026-10-17T18:00:00+00:00")
    row["task_summary"].update(
        {
            "track_paths": ["C:/Music/Artist/Album/01.flac"],
            "selected_cover_private_path": "C:/Music/Artist/Album/cover.jpg",
            "album_payload": {
                "album_id": 41,
                "name": "Album",
                "cover_path": "C:/Music/Artist/Album/cover.jpg",
                "cover_revision": "cover-revision-41",
                "tracks": [{"path": "C:/Music/Artist/Album/01.flac"}],
            },
        }
    )
    connection = _Connection(
        count_rows=[{"total_count": 1, "active_count": 0, "finished_count": 1}],
        page_rows=[row],
    )

    page = _adapter(connection).load_notification_summary_page(
        limit=50, cursor=None, active_only=False
    )

    item = page["items"][0]
    assert "track_paths" not in item
    assert "selected_cover_private_path" not in item
    assert "cover_path" not in item.get("album_payload", {})
    assert "tracks" not in item.get("album_payload", {})
    assert item["album_payload"]["album_id"] == 41
    assert item["album_payload"]["cover_preview_url"] == (
        "/cover?path=C%3A/Music/Artist/Album/cover.jpg&size=480&v=cover-revision-41"
    )
    page_sql = connection.operations[-1][0]
    assert "'tracks'" not in page_sql
    assert "album_payload -> 'cover_path'" in page_sql
    assert "'album_id', coalesce(" in page_sql
    assert "album_payload -> 'id'" in page_sql
    assert "album_payload -> 'album_id'" in page_sql


def test_notification_summary_page_prefers_current_user_cover_and_names_the_shown_candidate_with_sizes():
    row = _row("angels", "2026-10-17T18:00:00+00:00")
    row["task_summary"].update(
        {
            "current_user_cover_path": "C:/Music/Black Obelisk/Angels/selected.jpg",
            "current_user_cover_revision": "current-user-revision",
            "best_candidate": {"id": "angels-best", "preview_url": "https://images.example/angels-best.jpg",
                               "width": 1200, "height": 1200},
            "current_cover_width": 600,
            "current_cover_height": 600,
        }
    )
    connection = _Connection(
        count_rows=[{"total_count": 1, "active_count": 0, "finished_count": 1}],
        page_rows=[row],
    )

    page = _adapter(connection).load_notification_summary_page(
        limit=50, cursor=None, active_only=False
    )

    item = page["items"][0]
    assert "current_user_cover_path" not in item
    assert "current_user_cover_revision" not in item
    assert item["current_user_cover_preview_url"] == (
        "/cover?path=C%3A/Music/Black%20Obelisk/Angels/selected.jpg"
        "&size=480&v=current-user-revision"
    )
    # The card applies the suggestion rule: it needs the shown candidate's size and the current cover's.
    assert item["best_candidate"]["preview_url"] == "https://images.example/angels-best.jpg"
    assert (item["current_cover_width"], item["current_cover_height"]) == (600, 600)
    page_sql = connection.operations[-1][0]
    assert "left join library.local_albums as current_album_by_id" in page_sql
    assert "current_album_by_id.id = identity.album_id" in page_sql
    assert "identity.album_key is null or current_album_by_id.album_key = identity.album_key" in page_sql
    assert "left join library.local_albums as current_album_by_key" in page_sql
    assert "current_album_by_key.album_key = identity.album_key" in page_sql
    assert "current_album_by_id.id is null" in page_sql
    assert "current_album.metadata ->> 'cover_selection_origin' = 'user'" in page_sql
    assert "as identity(album_id, album_key)" in page_sql
    assert "album_payload ->> 'key'" in page_sql
    assert "from library.local_albums as album" not in page_sql
    assert "with ordinality as candidates(candidate, ordinal)" in page_sql
    assert "'width', candidate -> 'width'" in page_sql
    assert "'current_cover_width', current_album.metadata -> 'local_cover_width'" in page_sql
    assert page_sql.count(
        "coalesce(candidate ->> 'art_kind', 'cover') = 'cover'"
    ) == 1


def test_notification_summary_page_keeps_current_album_cover_as_last_preview_fallback():
    row = _row("kuryokhin", "2026-10-18T18:00:00+00:00")
    row["task_summary"].update(
        {
            "current_cover_path": "C:/Music/Aquarium/Kuryokhin/cover.jpg",
            "current_cover_revision": "current-cover-revision",
        }
    )
    connection = _Connection(
        count_rows=[{"total_count": 1, "active_count": 0, "finished_count": 1}],
        page_rows=[row],
    )

    page = _adapter(connection).load_notification_summary_page(
        limit=50, cursor=None, active_only=False
    )

    item = page["items"][0]
    assert "current_cover_path" not in item
    assert "current_cover_revision" not in item
    assert item["current_cover_preview_url"] == (
        "/cover?path=C%3A/Music/Aquarium/Kuryokhin/cover.jpg"
        "&size=480&v=current-cover-revision"
    )
    page_sql = connection.operations[-1][0]
    assert "'current_cover_path', current_album.cover_path" in page_sql
    assert "'current_cover_revision', current_album.metadata ->> 'cover_revision'" in page_sql


def test_unpaged_notification_summaries_do_not_expose_current_user_cover_paths():
    row = _row("revelations", "2026-10-17T18:00:00+00:00")
    row["task_summary"].update(
        {
            "current_user_cover_path": "C:/Music/Susanne/Revelations/selected.jpg",
            "current_user_cover_revision": "revelations-user-revision",
        }
    )
    connection = _Connection(page_rows=[row])

    items = _adapter(connection).load_notification_summaries()

    assert "current_user_cover_path" not in items[0]
    assert "current_user_cover_revision" not in items[0]
    assert items[0]["current_user_cover_preview_url"].endswith(
        "&v=revelations-user-revision"
    )
def test_terminal_notification_queries_exclude_albums_without_current_files():
    from music_app.services import cover_lookup_tasks_postgres as repository

    joins = repository._current_notification_album_joins_sql()
    queries = (
        repository._load_notification_summaries_sql(),
        repository._count_notifications_sql(),
        repository._load_notification_summary_page_sql(
            has_cursor=False,
            active_only=False,
        ),
    )

    assert "scan_cache_stale is false" in joins
    assert "has_active_tracks" in joins
    for query in queries:
        assert "current_album.has_active_tracks" in query
        assert "status in ('pending', 'running')" in query


def test_notification_reads_detoast_metadata_once_per_row():
    # Each raw `metadata` reference decompresses the whole TOASTed document again;
    # sandbox2's 27 notifications made the page projection take ~350 ms that way.
    queries = (
        cover_lookup_tasks_postgres._load_notification_summaries_sql(),
        cover_lookup_tasks_postgres._count_notifications_sql(),
        cover_lookup_tasks_postgres._load_notification_summary_page_sql(
            has_cursor=True, active_only=True, has_task_ids=True,
        ),
    )
    for query in queries:
        assert query.count("ops.cover_lookup_tasks.metadata") == 3, query
        assert "ops.cover_lookup_tasks.metadata ? 'source_family'" in query
        assert "ops.cover_lookup_tasks.metadata ->> 'source_family' = any(" in query
        assert "(select ops.cover_lookup_tasks.metadata #> '{}' offset 0)" in query
