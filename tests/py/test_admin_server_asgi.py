from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi import FastAPI


def _state(**overrides):
    state = {
        "mode": "album_folders",
        "active_root": None,
        "requested_mode": None,
        "requested_root": None,
        "operation_id": None,
        "operation_state": "idle",
        "revision": 4,
        "total_count": 12,
        "completed_count": 0,
        "failed_count": 0,
        "total_bytes": 2048,
        "completed_bytes": 0,
        "cancel_requested": False,
        "failure_summary": [],
    }
    state.update(overrides)
    return state


class Repository:
    def __init__(self, state=None):
        self.state = state or _state()
        self.calls = []

    def load(self):
        self.calls.append(("load",))
        return dict(self.state)

    def request_location(self, **kwargs):
        self.calls.append(("request_location", kwargs))
        self.state.update(
            requested_mode=kwargs["mode"],
            requested_root=kwargs["root"],
            revision=kwargs["expected_revision"] + 1,
        )
        return dict(self.state)

    def begin_operation(self, *, operation_id):
        self.calls.append(("begin_operation", operation_id))
        self.state.update(operation_id=operation_id, operation_state="queued")
        return dict(self.state)

    def cancel(self, operation_id):
        self.calls.append(("cancel", operation_id))
        self.state.update(operation_state="cancel_requested", cancel_requested=True)
        return dict(self.state)

    def retry_failed(self, operation_id):
        self.calls.append(("retry_failed", operation_id))
        self.state.update(operation_state="queued", failed_count=0)
        return dict(self.state)


class Worker:
    def __init__(self, running=True):
        self.wakes = 0
        self.running = running

    def wake(self):
        self.wakes += 1


def _app(tmp_path: Path, state=None):
    from music_app.routes.admin_asgi import router

    app = FastAPI()
    repository = Repository(state)
    worker = Worker()
    app.state.generated_preview_storage_repository = repository
    app.state.generated_preview_relocation = worker
    app.state.config = {
        "_library_root_paths_snapshot": (tmp_path / "Music",),
    }
    app.include_router(router)
    return app, repository, worker


async def _request_async(app, method, path, payload=None):
    body = json.dumps(payload).encode() if payload is not None else b""
    messages = []
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    headers = [(b"host", b"music.test")]
    if payload is not None:
        headers.extend([
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ])
    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "https",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 50000),
            "server": ("music.test", 443),
        },
        receive,
        send,
    )
    start = next(item for item in messages if item["type"] == "http.response.start")
    response_body = b"".join(
        item.get("body", b"") for item in messages if item["type"] == "http.response.body"
    )
    return start["status"], json.loads(response_body) if response_body else None


def _request(*args, **kwargs):
    return asyncio.run(_request_async(*args, **kwargs))


def test_preview_storage_get_returns_owner_state_and_server_suggestion(tmp_path):
    app, repository, _worker = _app(tmp_path)

    status, payload = _request(app, "GET", "/admin/server/preview-storage")

    assert status == 200
    assert payload["mode"] == "album_folders"
    assert payload["total_count"] == 12
    assert payload["suggested_path"].endswith("Documents\\Album Haven\\Generated Previews")
    assert repository.calls == [("load",)]
    assert payload["failure_reason"] is None


# Owner (2026-12-05): got "Move album previews failed. Your attention needed" - "what is it?". The state says in
# plain words why the last file failed, without the raw error's paths, so the notice can tell the owner.
def test_preview_storage_get_says_in_plain_words_why_the_last_file_failed(tmp_path):
    cases = [
        ("[WinError 2] The system cannot find the file specified: 'C:\\\\a\\\\x.jpg'", "the file was not found"),
        ("[Errno 2] No such file or directory: '/a/x.jpg'", "the file was not found"),
        ("[WinError 3] The system cannot find the path specified: 'D:\\\\x'", "its folder was not found"),
        ("[WinError 5] Access is denied: 'C:\\\\x'", "Album Haven was not allowed to change it"),
        ("[WinError 32] The process cannot access the file because it is being used by another process",
         "another program had it open"),
        ("[Errno 28] No space left on device", "the drive is full"),
        ("A different file already exists at the preview destination.", "a different file is already in the new folder"),
        ("Published preview failed checksum verification.", "the copy did not match the original"),
        ("something unexpected", "an unexpected error"),
    ]
    for error, reason in cases:
        state = _state(operation_state="completed_with_failures", requested_mode="custom", requested_root="P",
                       failed_count=1, failure_summary=[{"item_id": 9, "error": "older"}, {"item_id": 7, "error": error}])
        app, _repository, _worker = _app(tmp_path, state)

        status, payload = _request(app, "GET", "/admin/server/preview-storage")

        assert status == 200
        assert payload["failure_reason"] == reason, error


def _failed_move_state():
    return _state(operation_state="completed_with_failures", requested_mode="custom", requested_root="P",
                  failed_count=1, failure_summary=[{"item_id": 7, "error": "Published preview failed checksum verification."}])


# A failed move needs the library owner only while relocation runs: Retry does nothing on a server whose relocation is
# switched off, so the state says whether it runs, and the failure itself stays reported for diagnostics.
def test_preview_storage_get_says_relocation_is_enabled_while_its_worker_runs(tmp_path):
    app, _repository, _worker = _app(tmp_path, _failed_move_state())

    status, payload = _request(app, "GET", "/admin/server/preview-storage")

    assert status == 200
    assert payload["relocation_enabled"] is True


def test_preview_storage_get_says_relocation_is_disabled_and_keeps_the_failure(tmp_path):
    app, _repository, worker = _app(tmp_path, _failed_move_state())
    worker.running = False

    status, payload = _request(app, "GET", "/admin/server/preview-storage")

    assert status == 200
    assert payload["relocation_enabled"] is False
    assert payload["operation_state"] == "completed_with_failures"
    assert payload["failed_count"] == 1
    assert payload["failure_reason"] == "the copy did not match the original"

    app.state.generated_preview_relocation = None
    status, payload = _request(app, "GET", "/admin/server/preview-storage")
    assert payload["relocation_enabled"] is False


def test_preview_relocation_worker_runs_only_between_start_and_stop():
    from music_app.services.generated_preview_relocation import GeneratedPreviewRelocationWorker

    class IdleRepository:
        def load(self):
            return {}

    worker = GeneratedPreviewRelocationWorker(IdleRepository(), refresh_seconds=0.01)
    assert worker.running is False
    worker.start()
    try:
        assert worker.running is True
    finally:
        asyncio.run(worker.stop(timeout_seconds=5))
    assert worker.running is False

    # A host may switch relocation off by never starting the worker's thread.
    class NoRelocation(GeneratedPreviewRelocationWorker):
        def start(self):
            return None

    switched_off = NoRelocation(IdleRepository())
    switched_off.start()
    assert switched_off.running is False


def test_preview_storage_put_requires_confirmation_and_uses_revision(tmp_path):
    app, repository, worker = _app(tmp_path)
    destination = tmp_path / "Previews"

    status, payload = _request(app, "PUT", "/admin/server/preview-storage", {
        "mode": "custom",
        "path": str(destination),
        "expected_revision": 4,
        "confirmed": False,
    })

    assert status == 409
    assert "confirmation" in payload["detail"].casefold()
    assert repository.calls == [("load",)]
    assert worker.wakes == 0
    assert not destination.exists()

    status, payload = _request(app, "PUT", "/admin/server/preview-storage", {
        "mode": "custom",
        "path": str(destination),
        "expected_revision": 4,
        "confirmed": True,
    })

    assert status == 202
    assert payload["requested_mode"] == "custom"
    assert payload["operation_state"] == "queued"
    assert repository.calls[2] == (
        "request_location",
        {"mode": "custom", "root": str(destination.resolve()), "expected_revision": 4},
    )
    assert repository.calls[3][0] == "begin_operation"
    assert worker.wakes == 1
    assert app.state.generated_preview_storage_policy.snapshot.requested_root == str(destination.resolve())


def test_preview_storage_put_is_noop_when_location_is_unchanged(tmp_path):
    app, repository, worker = _app(tmp_path)

    status, payload = _request(app, "PUT", "/admin/server/preview-storage", {
        "mode": "album_folders",
        "path": "",
        "expected_revision": 4,
        "confirmed": False,
    })

    assert status == 200
    assert payload["unchanged"] is True
    assert repository.calls == [("load",)]
    assert worker.wakes == 0


def test_preview_storage_put_rejects_active_operation_and_music_root(tmp_path):
    app, _repository, _worker = _app(
        tmp_path,
        _state(operation_id="10e2fc89-439a-4f74-a508-97596cf20771", operation_state="running"),
    )
    status, _payload = _request(app, "PUT", "/admin/server/preview-storage", {
        "mode": "custom",
        "path": str(tmp_path / "Elsewhere"),
        "expected_revision": 4,
        "confirmed": True,
    })
    assert status == 409

    app, repository, _worker = _app(tmp_path)
    status, payload = _request(app, "PUT", "/admin/server/preview-storage", {
        "mode": "custom",
        "path": str(tmp_path / "Music" / "Previews"),
        "expected_revision": 4,
        "confirmed": True,
    })
    assert status == 400
    assert "music root" in payload["detail"].casefold()
    assert repository.calls == [("load",)]

    app, repository, worker = _app(
        tmp_path,
        _state(
            requested_mode="custom",
            requested_root=str(tmp_path / "Pending"),
            operation_id="10e2fc89-439a-4f74-a508-97596cf20771",
            operation_state="canceled",
        ),
    )
    status, payload = _request(app, "PUT", "/admin/server/preview-storage", {
        "mode": "custom",
        "path": str(tmp_path / "Replacement"),
        "expected_revision": 4,
        "confirmed": True,
    })
    assert status == 409
    assert "resume" in payload["detail"].casefold()
    assert repository.calls == [("load",)]
    assert worker.wakes == 0


def test_preview_storage_put_wakes_recovery_if_operation_start_is_interrupted(tmp_path):
    app, repository, worker = _app(tmp_path)
    destination = tmp_path / "Previews"

    def fail_to_begin(*, operation_id):
        repository.calls.append(("begin_operation", operation_id))
        raise RuntimeError("interrupted")

    repository.begin_operation = fail_to_begin
    status, payload = _request(app, "PUT", "/admin/server/preview-storage", {
        "mode": "custom",
        "path": str(destination),
        "expected_revision": 4,
        "confirmed": True,
    })

    assert status == 503
    assert "could not be started" in payload["detail"]
    assert repository.state["requested_mode"] == "custom"
    assert worker.wakes == 1


def test_preview_storage_put_rejects_stale_revision_before_touching_path(tmp_path):
    app, repository, worker = _app(tmp_path)
    destination = tmp_path / "Stale destination"

    status, payload = _request(app, "PUT", "/admin/server/preview-storage", {
        "mode": "custom",
        "path": str(destination),
        "expected_revision": 3,
        "confirmed": True,
    })

    assert status == 409
    assert "revision" in payload["detail"].casefold()
    assert not destination.exists()
    assert repository.calls == [("load",)]
    assert worker.wakes == 0


def test_preview_storage_cancel_and_retry_wake_worker(tmp_path):
    operation_id = "10e2fc89-439a-4f74-a508-97596cf20771"
    app, repository, worker = _app(
        tmp_path,
        _state(operation_id=operation_id, operation_state="running", failed_count=2),
    )

    cancel_status, cancel_payload = _request(
        app, "POST", "/admin/server/preview-storage/cancel", {}
    )
    retry_status, retry_payload = _request(
        app, "POST", "/admin/server/preview-storage/retry", {}
    )

    assert cancel_status == 202
    assert cancel_payload["operation_state"] == "cancel_requested"
    assert retry_status == 202
    assert retry_payload["operation_state"] == "queued"
    assert ("cancel", operation_id) in repository.calls
    assert ("retry_failed", operation_id) in repository.calls
    assert worker.wakes == 2


class RecoveryRepository:
    def __init__(self, enabled=True, fail=False):
        self.enabled, self.fail, self.saved = enabled, fail, []

    def automatic_recovery_enabled(self):
        if self.fail:
            raise RuntimeError("database unavailable")
        return self.enabled

    def save_automatic_recovery(self, enabled):
        if self.fail:
            raise RuntimeError("database unavailable")
        self.saved.append(enabled)
        self.enabled = enabled
        return enabled


def _recovery_app(tmp_path: Path, repository, supervisor_status=None):
    from types import SimpleNamespace

    app, _repository, _worker = _app(tmp_path)
    app.state.library_watch_recovery_repository = repository
    app.state.library_watch_supervisor = (
        SimpleNamespace(status=supervisor_status) if supervisor_status else None
    )
    return app


def test_library_watch_recovery_reports_the_switch_and_watcher_status(tmp_path):
    app = _recovery_app(tmp_path, RecoveryRepository(enabled=False), "recovering")

    status, body = asyncio.run(_request_async(app, "GET", "/admin/server/library-watch-recovery"))

    assert status == 200
    assert body == {"automatic_recovery": False, "watcher_status": "recovering"}


def test_library_watch_recovery_saves_only_a_boolean_switch(tmp_path):
    repository = RecoveryRepository()
    app = _recovery_app(tmp_path, repository)

    for payload in ({}, {"automatic_recovery": "no"}, {"automatic_recovery": False, "extra": 1}):
        status, _body = asyncio.run(_request_async(app, "PUT", "/admin/server/library-watch-recovery", payload))
        assert status == 400
    status, body = asyncio.run(
        _request_async(app, "PUT", "/admin/server/library-watch-recovery", {"automatic_recovery": False})
    )

    assert status == 200
    assert body == {"automatic_recovery": False, "watcher_status": "not_supervised"}
    assert repository.saved == [False]


def test_library_watch_recovery_reports_an_unavailable_database_plainly(tmp_path):
    app = _recovery_app(tmp_path, RecoveryRepository(fail=True))

    get_status, get_body = asyncio.run(_request_async(app, "GET", "/admin/server/library-watch-recovery"))
    put_status, put_body = asyncio.run(
        _request_async(app, "PUT", "/admin/server/library-watch-recovery", {"automatic_recovery": True})
    )

    assert (get_status, get_body) == (503, {"detail": "The library watcher setting is temporarily unavailable."})
    assert (put_status, put_body) == (503, {"detail": "The library watcher setting could not be saved."})
