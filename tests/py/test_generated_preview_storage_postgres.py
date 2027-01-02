from __future__ import annotations

from contextlib import contextmanager, nullcontext
from uuid import UUID

import pytest

from music_app.services.generated_preview_storage_postgres import (
    PostgresGeneratedPreviewStorageRepository,
    PreviewStorageConflict,
    serialize_preview_storage,
)


DATABASE_URL = "postgresql://album_haven_app@localhost/album_haven_test"


class FakeCursor:
    def __init__(self, *, row=None, rows=None, rowcount=1):
        self._row = row
        self._rows = list(rows or [])
        self.rowcount = rowcount

    def fetchone(self):
        return self._row

    def fetchall(self):
        return list(self._rows)


class FakeConnection:
    def __init__(self, cursors):
        self.cursors = list(cursors)
        self.calls = []
        self.events = []

    def execute(self, sql, params=None):
        self.calls.append((" ".join(sql.lower().split()), dict(params or {})))
        return self.cursors.pop(0)

    @contextmanager
    def transaction(self):
        self.events.append("transaction-enter")
        try:
            yield
        except BaseException:
            self.events.append("transaction-rollback")
            raise
        self.events.append("transaction-commit")


def repository_for(connection):
    return PostgresGeneratedPreviewStorageRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": DATABASE_URL},
        connect=lambda database_url: (
            nullcontext(connection)
            if database_url == DATABASE_URL
            else pytest.fail(f"unexpected database URL: {database_url}")
        ),
    )


def storage_row(**overrides):
    row = {
        "storage_key": 1,
        "mode": "album_folders",
        "active_root": None,
        "requested_mode": None,
        "requested_root": None,
        "operation_id": None,
        "operation_state": "idle",
        "revision": 0,
        "total_count": 0,
        "completed_count": 0,
        "failed_count": 0,
        "total_bytes": 0,
        "completed_bytes": 0,
        "cancel_requested": False,
        "failure_summary": [],
    }
    row.update(overrides)
    return row


def test_load_returns_the_singleton_storage_state():
    connection = FakeConnection([FakeCursor(row=storage_row())])

    state = repository_for(connection).load()

    assert state["mode"] == "album_folders"
    assert state["revision"] == 0
    assert "where storage_key = 1" in connection.calls[0][0]
    assert "inventory_count" in connection.calls[0][0]
    assert "inventory_bytes" in connection.calls[0][0]
    assert connection.calls[0][0].count("from app.generated_preview_inventory") == 1
    # UI-8: the summary separates re-checked previews and previews left to be regenerated.
    assert "as rechecked_count" in connection.calls[0][0]
    assert "item.status = 'skipped' and item.actual_sha256 is not null" in connection.calls[0][0]


def test_polled_state_reads_lease_the_shared_pool_while_the_move_lock_keeps_its_own_connection(monkeypatch):
    # Every library page and the Server page poll load(); a fresh connection per poll costs 100+ ms.
    # The move's session advisory lock must never sit on a pooled connection.
    from music_app.services import generated_preview_storage_postgres as module

    leased, opened = [], []
    read = FakeConnection([FakeCursor(row=storage_row())])
    lock = FakeConnection([FakeCursor(row={"acquired": True}), FakeCursor(row={"unlocked": True})])
    monkeypatch.setattr(module, "_leased_connection", lambda url: leased.append(url) or nullcontext(read))
    monkeypatch.setattr(module, "_lock_session_connect", lambda url: opened.append(url) or nullcontext(lock))
    repository = PostgresGeneratedPreviewStorageRepository({"ALBUM_HAVEN_APP_DATABASE_URL": DATABASE_URL})

    assert repository.load()["mode"] == "album_folders"
    with repository.operation_lock() as acquired:
        assert acquired is True

    assert leased == [DATABASE_URL]
    assert opened == [DATABASE_URL]
    assert "pg_advisory_unlock" in lock.calls[-1][0]


def test_request_location_is_revision_guarded_and_records_requested_target():
    connection = FakeConnection(
        [FakeCursor(row=storage_row(requested_mode="custom", requested_root="D:/previews", revision=4))]
    )

    state = repository_for(connection).request_location(
        mode="custom",
        root="D:/previews",
        expected_revision=3,
    )

    sql, params = connection.calls[0]
    assert "revision = revision + 1" in sql
    assert "revision = %(expected_revision)s" in sql
    assert "requested_mode is null" in sql
    assert "operation_state <> 'canceled'" in sql
    assert params == {
        "requested_mode": "custom",
        "requested_root": "D:/previews",
        "expected_revision": 3,
    }
    assert state["revision"] == 4
    assert connection.events == ["transaction-enter", "transaction-commit"]


def test_request_location_raises_conflict_when_revision_is_stale():
    connection = FakeConnection([FakeCursor(row=None, rowcount=0)])

    with pytest.raises(PreviewStorageConflict):
        repository_for(connection).request_location(
            mode="album_folders",
            root=None,
            expected_revision=8,
        )


def test_begin_operation_has_identity_and_bounded_counters():
    operation_id = "10e2fc89-439a-4f74-a508-97596cf20771"
    connection = FakeConnection(
        [FakeCursor(row=storage_row(operation_id=operation_id, operation_state="queued", total_count=12, total_bytes=44))]
    )

    state = repository_for(connection).begin_operation(
        operation_id=operation_id,
    )

    UUID(str(state["operation_id"]))
    sql, params = connection.calls[0]
    assert "operation_state = 'queued'" in sql
    assert "total_count = 0" in sql
    assert "total_bytes = 0" in sql
    assert params == {"operation_id": operation_id}


def test_record_inventory_upserts_only_published_preview_metadata():
    connection = FakeConnection(
        [
            FakeCursor(
                row={
                    "id": 9,
                    "album_preview_path": "D:/Music/Album/.album-haven/cover_variants/aa/aabb.jpg",
                    "managed_relative_path": "v1/cover_variants/aa/aabb.jpg",
                    "byte_count": 123,
                    "sha256": "a" * 64,
                }
            )
        ]
    )

    record = repository_for(connection).record_inventory(
        current_path="D:/Music/Album/.album-haven/cover_variants/aa/aabb.jpg",
        album_preview_path="D:/Music/Album/.album-haven/cover_variants/aa/aabb.jpg",
        managed_relative_path="v1/cover_variants/aa/aabb.jpg",
        byte_count=123,
        sha256="a" * 64,
    )

    sql, params = connection.calls[0]
    assert "insert into app.generated_preview_inventory" in sql
    assert "on conflict (managed_relative_path) do update" in sql
    assert "current_path = excluded.current_path" in sql
    # An identical preview keeps its updated_at; the row still returns for the relocation steps.
    assert "else generated_preview_inventory.updated_at" in sql and "returning *" in sql
    assert "insert into app.generated_preview_relocation_items" in sql
    assert "for update" in sql
    assert "reopened as" in sql
    assert "status = 'pending'" in sql
    assert "reconciliation_requested as" in sql
    assert "requested_mode = storage.mode" in sql
    assert "requested_root = storage.active_root" in sql
    assert "operation_id = gen_random_uuid()" in sql
    assert "operation_state = 'queued'" in sql
    assert "total_count = total_count +" in sql
    assert params["current_path"].endswith("aabb.jpg")
    assert params["byte_count"] == 123
    assert params["sha256"] == "a" * 64
    assert record["id"] == 9


def test_operation_lock_holds_one_database_advisory_lock_for_context():
    connection = FakeConnection(
        [
            FakeCursor(row={"acquired": True}),
            FakeCursor(row={"unlocked": True}),
        ]
    )

    with repository_for(connection).operation_lock() as acquired:
        assert acquired is True
        assert len(connection.calls) == 1

    assert "pg_try_advisory_lock" in connection.calls[0][0]
    assert "pg_advisory_unlock" in connection.calls[1][0]


def test_stage_inventory_adds_only_missing_items_to_active_operation():
    operation_id = "10e2fc89-439a-4f74-a508-97596cf20771"
    connection = FakeConnection([FakeCursor(row={"staged_count": 3})])

    staged = repository_for(connection).stage_inventory(operation_id=operation_id)

    sql, params = connection.calls[0]
    assert "on conflict (operation_id, inventory_id) do nothing" in sql
    assert "for update" in sql
    assert "total_count = total_count +" in sql
    assert params == {"operation_id": operation_id}
    assert staged == 3


def test_cleanup_failure_reopens_completed_item_and_counters():
    operation_id = "10e2fc89-439a-4f74-a508-97596cf20771"
    connection = FakeConnection([FakeCursor(row={"id": 7})])

    repository_for(connection).fail_item_cleanup(
        operation_id=operation_id,
        item_id=7,
        error="source is locked",
    )

    sql, params = connection.calls[0]
    assert "set status = 'failed'" in sql
    assert "completed_count = completed_count - 1" in sql
    assert "completed_bytes = completed_bytes - finished.actual_bytes" in sql
    assert params["last_error"] == "source is locked"


def test_claim_batch_uses_skip_locked_and_returns_item_checkpoints():
    connection = FakeConnection(
        [
            FakeCursor(
                rows=[
                    {
                        "id": 7,
                        "inventory_id": 4,
                        "source_path": "D:/album/.album-haven/cover_variants/aa/aabb.webp",
                        "target_path": "C:/previews/v1/cover_variants/aa/aabb.webp",
                        "expected_bytes": 123,
                        "expected_sha256": "a" * 64,
                        "status": "running",
                    }
                ]
            )
        ]
    )

    items = repository_for(connection).claim_batch(
        operation_id="10e2fc89-439a-4f74-a508-97596cf20771",
        limit=10,
    )

    sql, params = connection.calls[0]
    assert "for update skip locked" in sql
    assert "status = 'running'" in sql
    assert "operation_state = 'running'" in sql
    assert params["limit"] == 10
    assert items[0]["expected_sha256"] == "a" * 64


def test_recover_interrupted_items_returns_claims_to_pending():
    operation_id = "10e2fc89-439a-4f74-a508-97596cf20771"
    connection = FakeConnection([FakeCursor(rowcount=10)])

    recovered = repository_for(connection).recover_interrupted_items(
        operation_id=operation_id,
    )

    sql, params = connection.calls[0]
    assert "update app.generated_preview_relocation_items" in sql
    assert "set status = 'pending'" in sql
    assert "status = 'running'" in sql
    assert params == {"operation_id": operation_id}
    assert recovered == 10


@pytest.mark.parametrize("status", ["completed", "failed", "skipped"])
def test_complete_item_records_one_terminal_checkpoint(status):
    connection = FakeConnection([FakeCursor(row={"id": 7})])

    repository_for(connection).complete_item(
        operation_id="10e2fc89-439a-4f74-a508-97596cf20771",
        item_id=7,
        status=status,
        byte_count=123,
        sha256="a" * 64,
        error="copy failed" if status == "failed" else None,
    )

    sql, params = connection.calls[0]
    assert "update app.generated_preview_relocation_items" in sql
    assert "finished_at = now()" in sql
    assert "set current_path = finished.target_path" in sql
    assert "and %(status)s <> 'failed'" in sql
    # UI-8: a preview re-checked during the move records the checksum it moved with, and the planned bytes follow.
    assert "sha256 = case when %(status)s = 'completed' then finished.actual_sha256" in sql
    assert "total_bytes = total_bytes + case when %(status)s <> 'failed' then %(byte_count)s - finished.expected_bytes" in sql
    assert params["status"] == status


def test_finish_operation_marks_pending_items_skipped_when_canceling():
    operation_id = "10e2fc89-439a-4f74-a508-97596cf20771"
    connection = FakeConnection(
        [
            FakeCursor(row={"storage_key": 1}),
            FakeCursor(
                row=storage_row(
                    operation_id=operation_id,
                    operation_state="canceled",
                    cancel_requested=True,
                )
            )
        ]
    )

    state = repository_for(connection).finish_operation(operation_id)

    lock_sql, _params = connection.calls[0]
    sql, _params = connection.calls[1]
    assert "for update" in lock_sql
    assert "status in ('pending', 'running')" in lock_sql
    assert "set status = 'skipped'" in sql
    assert "status = 'pending'" in sql
    assert "when cancel_requested then 'canceled'" in sql
    assert state["operation_state"] == "canceled"


def test_cancel_and_retry_are_idempotent_state_transitions():
    cancel_connection = FakeConnection(
        [FakeCursor(row=storage_row(operation_state="cancel_requested", cancel_requested=True))]
    )
    retry_connection = FakeConnection(
        [FakeCursor(row=storage_row(operation_state="queued", failed_count=0))]
    )

    canceled = repository_for(cancel_connection).cancel(
        "10e2fc89-439a-4f74-a508-97596cf20771"
    )
    retried = repository_for(retry_connection).retry_failed(
        "10e2fc89-439a-4f74-a508-97596cf20771"
    )

    assert canceled["cancel_requested"] is True
    assert retried["operation_state"] == "queued"
    assert "in ('queued', 'running', 'cancel_requested')" in cancel_connection.calls[0][0]
    assert "item.status in ('failed', 'skipped')" in retry_connection.calls[0][0]
    # A preview the move skipped was counted as completed: Retry takes that count back before moving it again.
    assert "completed_count = completed_count - (select item_count from counted_skips)" in retry_connection.calls[0][0]
    assert "where status = 'skipped' and actual_sha256 is not null" in retry_connection.calls[0][0]


def test_retry_resumes_canceled_items_before_another_destination_can_replace_them():
    operation_id = "10e2fc89-439a-4f74-a508-97596cf20771"
    connection = FakeConnection(
        [FakeCursor(row=storage_row(operation_id=operation_id, operation_state="queued"))]
    )

    state = repository_for(connection).retry_failed(operation_id)

    sql, _params = connection.calls[0]
    assert "item.status in ('failed', 'skipped')" in sql
    assert "operation_state in ('completed_with_failures', 'failed', 'canceled')" in sql
    assert state["operation_state"] == "queued"


def test_retry_can_finalize_canceled_operation_after_last_item_completed():
    operation_id = "10e2fc89-439a-4f74-a508-97596cf20771"
    connection = FakeConnection(
        [FakeCursor(row=storage_row(operation_id=operation_id, operation_state="queued"))]
    )

    repository_for(connection).retry_failed(operation_id)

    sql, _params = connection.calls[0]
    assert "or storage.operation_state = 'canceled'" in sql


def test_non_owner_serialization_never_exposes_server_paths():
    state = storage_row(
        active_root="C:/private/previews",
        requested_root="D:/private/previews",
    )

    public = serialize_preview_storage(state, include_paths=False)
    owner = serialize_preview_storage(state, include_paths=True)

    assert "active_root" not in public
    assert "requested_root" not in public
    assert owner["active_root"] == "C:/private/previews"
    assert owner["requested_root"] == "D:/private/previews"


def test_covered_source_paths_lists_where_the_moves_previews_came_from():
    """Owner (11-09): the move cleans the album folders its previews came from."""
    connection = FakeConnection([FakeCursor(rows=[{"source_path": "N:/Music/Album/.album-haven/cover_variants/ab/1.jpg"}])])

    paths = repository_for(connection).covered_source_paths(operation_id="10e2fc89-439a-4f74-a508-97596cf20771")

    assert paths == ["N:/Music/Album/.album-haven/cover_variants/ab/1.jpg"]
    sql, params = connection.calls[0]
    assert "select distinct source_path from app.generated_preview_relocation_items" in sql
    assert params == {"operation_id": "10e2fc89-439a-4f74-a508-97596cf20771"}


def test_an_identical_inventory_upsert_keeps_updated_at_and_a_change_moves_it():
    # Real Postgres: an unchanged preview leaves its row's value as it was (P9-CI-033, owner-approved).
    import os
    import time

    import psycopg
    from psycopg.rows import dict_row

    from tests.e2e.support import isolatedPostgres

    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs are not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    repository = PostgresGeneratedPreviewStorageRepository({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url})
    relative = f"v1/cover_variants/ab/ab{os.getpid():x}{time.monotonic_ns():x}.jpg"
    preview = {
        "current_path": f"D:/Music/Album/.album-haven/cover_variants/{relative[-30:]}",
        "album_preview_path": f"D:/Music/Album/.album-haven/cover_variants/{relative[-30:]}",
        "managed_relative_path": relative,
        "byte_count": 123,
        "sha256": "b" * 64,
    }

    def updated_at():
        with psycopg.connect(setup_url, row_factory=dict_row) as connection:
            return connection.execute(
                "select updated_at from app.generated_preview_inventory where managed_relative_path = %s",
                (relative,),
            ).fetchone()["updated_at"]

    try:
        first = repository.record_inventory(**preview)
        recorded = updated_at()
        time.sleep(0.05)
        again = repository.record_inventory(**preview)
        assert again["id"] == first["id"] and updated_at() == recorded
        time.sleep(0.05)
        repository.record_inventory(**{**preview, "byte_count": 124})
        assert updated_at() > recorded
    finally:
        with psycopg.connect(setup_url) as connection:
            connection.execute("delete from app.generated_preview_inventory where managed_relative_path = %s", (relative,))
            connection.commit()


def test_a_move_stages_only_previews_that_change_place_and_records_what_was_moved():
    # Real Postgres: one file written with \ and with / is no move, as when a preview is recorded.
    import os
    from uuid import uuid4

    import psycopg
    from psycopg.rows import dict_row

    from tests.e2e.support import isolatedPostgres

    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs are not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    repository = PostgresGeneratedPreviewStorageRepository({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url})
    operation_id, mark = str(uuid4()), uuid4().hex
    root = f"D:\\Previews {mark}"
    in_place = [f"v1/cover_variants/ab/{mark}{number}.jpg" for number in range(3)]
    elsewhere = f"v1/cover_variants/ab/{mark}9.jpg"

    def execute(sql, params=()):
        with psycopg.connect(setup_url, row_factory=dict_row) as connection:
            cursor = connection.execute(sql, params)
            return cursor.fetchall() if cursor.description else []

    def begin(current_operation):
        execute(
            "update app.generated_preview_storage set mode = 'custom', active_root = %s, requested_mode = 'custom',"
            " requested_root = %s, operation_id = %s, operation_state = 'queued', total_count = 0, completed_count = 0,"
            " failed_count = 0, total_bytes = 0, completed_bytes = 0, cancel_requested = false where storage_key = 1",
            (root, root, current_operation),
        )

    def record(relative, current_path):
        execute(
            "insert into app.generated_preview_inventory"
            " (current_path, album_preview_path, managed_relative_path, byte_count, sha256) values (%s, %s, %s, 123, %s)",
            (current_path, f"D:/Music/{relative}", relative, "b" * 64),
        )

    (before,) = execute("select * from app.generated_preview_storage where storage_key = 1")
    # Other tests' previews would count as moves to this test's folder.
    assert execute("select count(*) as rows from app.generated_preview_inventory") == [{"rows": 0}]
    try:
        for relative in in_place:
            record(relative, f"{root}/{relative}".replace("/", "\\"))
        begin(operation_id)
        assert repository.stage_inventory(operation_id=operation_id) == 0
        assert repository.claim_batch(operation_id=operation_id, limit=10) == []
        state = repository.finish_operation(operation_id)
        assert (state["operation_state"], state["total_count"], state["requested_mode"]) == ("completed", 0, None)
        assert execute(
            "select 1 from app.generated_preview_relocation_items where operation_id = %s", (operation_id,)) == []

        record(elsewhere, f"D:\\Music\\{mark}.jpg")
        second_operation = str(uuid4())
        begin(second_operation)
        assert repository.stage_inventory(operation_id=second_operation) == 1
        (claimed,) = repository.claim_batch(operation_id=second_operation, limit=10)
        assert claimed["target_path"] == f"{root}/{elsewhere}"
        repository.complete_item(
            operation_id=second_operation, item_id=claimed["id"], status="completed", byte_count=124, sha256="c" * 64,
            error=None,
        )
        assert execute(
            "select current_path, byte_count, sha256 from app.generated_preview_inventory where managed_relative_path = %s",
            (elsewhere,),
        ) == [{"current_path": f"{root}/{elsewhere}", "byte_count": 124, "sha256": "c" * 64}]
    finally:
        execute("delete from app.generated_preview_inventory where managed_relative_path like %s", (f"%{mark}%",))
        columns = [name for name in before if name not in ("storage_key", "failure_summary")]
        execute(
            f"update app.generated_preview_storage set {', '.join(f'{name} = %s' for name in columns)} where storage_key = 1",
            [before[name] for name in columns],
        )
