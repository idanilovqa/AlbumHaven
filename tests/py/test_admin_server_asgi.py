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
            "path": path.partition("?")[0],
            "raw_path": path.encode(),
            "query_string": path.partition("?")[2].encode(),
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


def test_album_research_reports_each_keys_month_and_never_a_key(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from decimal import Decimal

    from music_app.services import album_research_ledger_postgres as ledger
    from music_app.services.album_research_postgres import AlbumResearchPostgresRepository

    from music_app.services import ai_notices, ai_runs

    waiting = {"unmatched": True, "doubtful_matches": False, "extra_tracks": True, "second_search": False, "genres": True, "genres_checking": True,
               "genres_checked": 400, "genres_waiting": 11, "groups": {name: {"albums": 9, "again": 2} for name in ("unmatched", "doubtful_matches", "extra_tracks", "genres")},
               "free_waiting": {"discogs": 5}, "without_lengths": 2, "discogs_matched": 6, "discogs_open": 7,
               "page_lists": [{"site": "lists.example", "state": "loading", "files_total": 3, "files_read": 1}]}
    monkeypatch.setattr(ai_notices.AiNotices, "open", lambda self, account_id, *, now: [{"message": "Limit reached."}])
    monkeypatch.setattr(AlbumResearchPostgresRepository, "__init__", lambda self, config: None)
    monkeypatch.setattr(AlbumResearchPostgresRepository, "settings", lambda self: {
        **waiting, "albums_waiting": 8, "tags_waiting": 2, "open_after": {"2": 10}})
    monkeypatch.setattr(ai_runs.AiRuns, "enabled", lambda self: True)
    monkeypatch.setattr(ai_runs.AiRuns, "recent", lambda self: [{
        "id": 4, "kind": "albums", "state": "running", "item_limit": 12, "items": 12, "finished": 3, "cost_limit_usd": Decimal(20),
        "used_usd": Decimal("1.5"), "held_usd": 0, "approved_at": None, "ended_at": None}])

    class Ledger:
        def __init__(self, config):
            pass

        def month(self, keys, *, now):
            return [{"provider": keys[0].provider, "slot": keys[0].slot, "spent_usd": Decimal("12.5"), "call_count": 3,
                     "paused_reason": "capped", "paused_until": datetime(2027, 1, 1, tzinfo=timezone.utc)}]

        def average_costs(self, tasks):
            return {"deep_search": Decimal("0.5")}

    monkeypatch.setattr(ledger, "ResearchLedger", Ledger)
    monkeypatch.setattr("music_app.services.ai_first_runs.FirstRuns.states", lambda self: {"unmatched": {"state": "none"}})
    app, *_rest = _app(tmp_path)
    status, body = asyncio.run(_request_async(app, "GET", "/admin/server/album-research"))
    assert body.pop("plans")[2] == {"kind": "deep_search", "waiting": 10, "low_usd": 0.5, "high_usd": 0.5, "measured": True, "least_limit_usd": None}
    runs = [{"kind": "albums", "state": "running", "item_limit": 12, "items": 12, "finished": 3, "cost_limit_usd": 20.0, "used_usd": 1.5, "held_usd": 0}]
    assert (status, body) == (200, {**waiting, "enabled": True, "automatic": False, "first_runs": {"unmatched": {"state": "none"}}, "runs": runs, "notices": ["Limit reached."], "cap_usd": 200.0, "keys": []})

    app.state.config = {**app.state.config, "ALBUM_HAVEN_CLAUDE_API_KEY_1": "fixture-secret"}
    status, body = asyncio.run(_request_async(app, "GET", "/admin/server/album-research"))

    assert status == 200 and "fixture-secret" not in json.dumps(body)
    assert body["keys"] == [{"name": "Claude key 1", "spent_usd": 12.5, "call_count": 3, "paused_reason": "capped",
                             "paused_until": "2027-01-01T00:00:00+00:00"}]


def test_what_research_did_on_the_web_is_read_for_one_album_by_its_key(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from music_app.services.album_research_postgres import AlbumResearchPostgresRepository

    asked = []
    step = {"round": 1, "provider": "claude", "query": "amber", "links": ["https://a.example/"], "url": None, "opened": None}
    monkeypatch.setattr(AlbumResearchPostgresRepository, "__init__", lambda self, config: None)
    monkeypatch.setattr(AlbumResearchPostgresRepository, "steps", lambda self, key: asked.append(key) or [
        {**step, "asked_at": datetime(2026, 12, 20, tzinfo=timezone.utc)}])
    app, *_rest = _app(tmp_path)

    def get(query):
        return asyncio.run(_request_async(app, "GET", "/admin/server/album-research/steps" + query))
    assert get("?album_key=amber%3A%3Acedar") == (200, {"steps": [{**step, "asked_at": "2026-12-20T00:00:00+00:00"}]})
    assert asked == ["amber::cedar"] and get("")[0] == 400
    monkeypatch.setattr(AlbumResearchPostgresRepository, "steps", lambda self, key: 1 / 0)
    assert get("?album_key=a")[0] == 503


def test_an_ai_notice_is_marked_seen_for_the_admin_who_saw_it(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from music_app.services import ai_notices

    seen = []
    monkeypatch.setattr(ai_notices.AiNotices, "mark_seen", lambda self, key, account_id: seen.append((key, account_id)))
    app, *_rest = _app(tmp_path)

    @app.middleware("http")
    async def as_admin(request, call_next):
        request.state.current_actor = SimpleNamespace(account_id=7)
        return await call_next(request)

    def post(payload):
        return asyncio.run(_request_async(app, "POST", "/admin/server/ai-notices/seen", payload))
    for payload in ({}, {"key": 5}, {"key": ""}, {"key": "k" * 65}, {"key": "capped:2026-12", "account_id": 9}):
        assert post(payload)[0] == 400
    assert not seen
    assert post({"key": "capped:2026-12"})[0] == 200
    assert seen == [("capped:2026-12", 7)]

    monkeypatch.setattr(ai_notices.AiNotices, "mark_seen", lambda self, *_arguments: 1 / 0)
    assert post({"key": "capped:2026-12"}) == (503, {"detail": "The AI notice could not be saved."})


def test_album_research_saves_only_a_boolean_setting_and_says_when_it_could_not(tmp_path, monkeypatch):
    from datetime import timedelta
    from types import SimpleNamespace

    from music_app.services.ai_runs import AiRuns
    from music_app.services.album_research_postgres import AlbumResearchPostgresRepository

    saved, scheduled = [], []
    monkeypatch.setattr(AlbumResearchPostgresRepository, "__init__", lambda self, config: None)
    monkeypatch.setattr(AlbumResearchPostgresRepository, "save_settings",
                        lambda self, before=(), **values: (saved.append(values), scheduled.append(before)))
    app, *_rest = _app(tmp_path)

    @app.middleware("http")
    async def as_owner(request, call_next):
        request.state.current_actor = SimpleNamespace(account_id=7)
        return await call_next(request)

    def put(payload):
        return asyncio.run(_request_async(app, "PUT", "/admin/server/album-research", payload))
    for payload in ({}, {"doubtful_matches": "yes"}, {"doubtful_matches": True, "extra": 1}, {"extra_tracks": 1},
                    {"enabled": 1}, {"enabled": True, "extra_tracks": True}):
        assert put(payload)[0] == 400
    assert put({"doubtful_matches": True}) == (200, {"doubtful_matches": True}) and saved == [{"doubtful_matches": True}]
    assert put({"extra_tracks": True}) == (200, {"extra_tracks": True}) and saved[1:] == [{"extra_tracks": True}]
    assert put({"second_search": True}) == (200, {"second_search": True}) and saved.pop() == {"second_search": True}
    assert put({"genres": True}) == (200, {"genres": True}) and saved.pop() == {"genres": True}

    monkeypatch.setattr(AiRuns, "switch", lambda self, enabled, before=(): (saved.append(enabled), scheduled.append(before)))
    assert put({"enabled": True}) == (200, {"enabled": True}) and saved[2:] == [True]
    assert scheduled == [[]] * 5, "nothing starts by itself on this server"

    app.state.config = {**app.state.config, "ALBUM_HAVEN_AI_AUTOMATIC_RUNS_ENABLED": True}
    assert put({"genres": True})[0] == 200 and scheduled[-1][0][1]["groups"] == [], "no key could pay for it"
    app.state.config = {**app.state.config, "ALBUM_HAVEN_CLAUDE_API_KEY_1": "fixture-secret"}
    assert put({"doubtful_matches": True, "second_search": True})[0] == 200
    ((_sql, params),) = scheduled[-1]
    assert (params["groups"], params["account_id"], params["starts_at"] - params["now"]) == (["doubtful_matches"], 7, timedelta(hours=1))
    assert put({"enabled": True})[0] == 200 and len(scheduled[-1][0][1]["groups"]) == 4
    assert put({"second_search": True})[0] == 200 and scheduled[-1] == []

    monkeypatch.setattr(AlbumResearchPostgresRepository, "save_settings", lambda self, **_options: 1 / 0)
    assert put({"doubtful_matches": True}) == (503, {"detail": "The album research setting could not be saved."})


def test_album_research_reports_an_unavailable_database_plainly(tmp_path, monkeypatch):
    from music_app.services import album_research_ledger_postgres as ledger

    def unavailable(config):
        raise RuntimeError("private detail")

    monkeypatch.setattr(ledger, "ResearchLedger", unavailable)
    app, *_rest = _app(tmp_path)
    app.state.config = {**app.state.config, "ALBUM_HAVEN_CLAUDE_API_KEY_1": "fixture-secret"}

    status, body = asyncio.run(_request_async(app, "GET", "/admin/server/album-research"))

    assert status == 503 and "private" not in json.dumps(body)


def test_cover_checks_report_the_switch_what_waits_and_what_it_would_cost(tmp_path, monkeypatch):
    from music_app.services.ai_runs import NotApproved
    from music_app.services import cover_judgment_postgres as covers
    from music_app.services.cover_judgment_cost import ExistingCovers

    saved = []
    existing = ExistingCovers(albums=40, unread=4, unjudged=30, unjudged_unproven=20, wrong=10, wrong_unproven=5, answered=200, answered_wrong=20)
    monkeypatch.setattr(covers, "cover_check_settings", lambda _config: {
        "enabled": bool(saved and saved[-1]), "missing": 149, "unsettled": 10, "asked": 1, "existing": existing, "approval": None,
        "existing_pass": {"rule_version": 1, "walked": 150, "total": 4000, "completed_at": None}})
    monkeypatch.setattr(covers, "approve_cover_checks", lambda _config, **scope: saved.append(scope))
    monkeypatch.setattr(covers, "stop_cover_checks", lambda _config: saved.append(None))
    app, *_rest = _app(tmp_path)
    keys = {"ALBUM_HAVEN_CLAUDE_API_KEY_1": "fixture-secret", "MUSICBRAINZ_ENRICHMENT_ENABLED": True}

    status, body = asyncio.run(_request_async(app, "GET", "/admin/server/cover-checks"))
    assert status == 200 and body["available"] is body["enabled"] is False and body["missing"] == 149
    assert 149 * 0.01 < body["expected_usd"] < 149 * 0.02 < body["highest_usd"]
    # Each group's part, which add up to the whole but for the cents they are rounded to.
    parts = body["expected_by_group"]
    assert set(parts) == {"missing", "unsettled", "asked", "existing"} and parts["missing"] > parts["unsettled"] > parts["asked"] > 0 < parts["existing"]
    assert abs(sum(parts.values()) - body["expected_usd"]) <= 0.03
    assert body["existing"] == {"albums": 40, "unread": 4, "unjudged": 30, "unjudged_unproven": 20, "wrong": 10, "wrong_unproven": 5,
                                "answered": 200, "answered_wrong": 20, "wrong_share": 0.1}
    # How far the walk over existing covers has come, which starts by itself.
    assert body["existing_pass"] == {"rule_version": 1, "walked": 150, "total": 4000, "completed_at": None}

    assert body["offer"]["albums"] == 200 and body["offer"]["cost_limit_usd"] > body["expected_usd"]

    scope = {"albums": 160, "cost_limit_usd": 60}
    # Never on without the number of albums and the cost limit.
    for payload in ({}, {"enabled": "yes"}, {"enabled": True}, {"enabled": True, "albums": 160}, {"enabled": True, **scope, "extra": 1},
                    {"enabled": True, **scope, "albums": 0}, {"enabled": True, **scope, "albums": True}, {"enabled": False, **scope}):
        assert asyncio.run(_request_async(app, "PUT", "/admin/server/cover-checks", payload))[0] == 400
    # An approval stored without a key would start paid checks as soon as one is set.
    assert asyncio.run(_request_async(app, "PUT", "/admin/server/cover-checks", {"enabled": True, **scope}))[0] == 409 and saved == []
    app.state.config = {**app.state.config, **keys}
    status, body = asyncio.run(_request_async(app, "PUT", "/admin/server/cover-checks", {"enabled": True, **scope}))
    assert (status, body["enabled"], saved) == (200, True, [scope])

    def refused(_config, **_scope):
        raise NotApproved("AI is switched off.")
    with monkeypatch.context() as while_ai_is_off:
        while_ai_is_off.setattr(covers, "approve_cover_checks", refused)
        assert asyncio.run(_request_async(app, "PUT", "/admin/server/cover-checks", {"enabled": True, **scope})) == (
            409, {"detail": "Nothing was started: AI is off."})
    status, body = asyncio.run(_request_async(app, "PUT", "/admin/server/cover-checks", {"enabled": False}))
    assert (status, body["enabled"], saved[-1]) == (200, False, None)


def test_covers_of_other_editions_are_approved_like_cover_checks(tmp_path, monkeypatch):
    from music_app.services import edition_covers_postgres as editions

    saved = []
    waiting = {"enabled": False, "albums": 12, "pictures": 19, "being_read": 3, "expected_usd": 0.04, "approval": None,
               "offer": {"albums": 12, "cost_limit_usd": 1}}
    monkeypatch.setattr(editions, "edition_cover_settings", lambda _config: waiting)
    monkeypatch.setattr(editions, "approve_edition_covers", lambda _config, **scope: saved.append(scope))
    monkeypatch.setattr(editions, "stop_edition_covers", lambda _config: saved.append(None))
    app, *_rest = _app(tmp_path)
    path, scope = "/admin/server/edition-covers", {"albums": 12, "cost_limit_usd": 1}

    assert asyncio.run(_request_async(app, "GET", path)) == (200, {**waiting, "has_key": False, "available": False})
    assert asyncio.run(_request_async(app, "PUT", path, {"enabled": True}))[0] == 400
    assert asyncio.run(_request_async(app, "PUT", path, {"enabled": True, **scope}))[0] == 409 and saved == []
    app.state.config = {**app.state.config, "ALBUM_HAVEN_CLAUDE_API_KEY_1": "fixture-secret", "MUSICBRAINZ_ENRICHMENT_ENABLED": True}
    status, body = asyncio.run(_request_async(app, "PUT", path, {"enabled": True, **scope}))
    assert (status, body["available"], saved) == (200, True, [scope])
    assert asyncio.run(_request_async(app, "PUT", path, {"enabled": False}))[0] == 200 and saved[-1] is None

    monkeypatch.setattr(editions, "edition_cover_settings", lambda _config: 1 / 0)
    assert asyncio.run(_request_async(app, "GET", path))[0] == 503


def test_title_translations_start_only_as_approved_and_with_a_key(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from music_app.services import title_translations
    from music_app.services.ai_runs import NotApproved

    saved = []
    waiting = {"enabled": False, "available": False, "waiting": 40, "expected_usd": 0.01, "approval": None,
               "offer": {"albums": 40, "cost_limit_usd": 1}}

    class Titles:
        def __init__(self, _config):
            pass

        def state(self):
            return waiting

        def approve(self, **scope):
            saved.append(scope)

        def stop(self):
            saved.append(None)

        def exclude(self, languages):
            if "xxx" in languages:
                raise ValueError("Unknown language.")
            saved.append(languages)

    monkeypatch.setattr(title_translations, "TitleTranslations", Titles)
    app, *_rest = _app(tmp_path)

    @app.middleware("http")
    async def as_admin(request, call_next):
        request.state.current_actor = SimpleNamespace(account_id=7)
        return await call_next(request)
    path, scope = "/admin/server/title-translations", {"albums": 40, "cost_limit_usd": 1}

    assert asyncio.run(_request_async(app, "GET", path)) == (200, waiting)
    for payload in ({}, {"enabled": True}, {"enabled": True, "albums": 40}, {"enabled": True, **scope, "albums": 0},
                    {"enabled": True, **scope, "albums": 10_001}, {"enabled": True, **scope, "cost_limit_usd": True},
                    {"enabled": False, **scope}):
        assert asyncio.run(_request_async(app, "PUT", path, payload))[0] == 400
    # An approval stored without a key would start paid questions as soon as one is set.
    assert asyncio.run(_request_async(app, "PUT", path, {"enabled": True, **scope}))[0] == 409 and saved == []
    app.state.config = {**app.state.config, "ALBUM_HAVEN_CLAUDE_API_KEY_1": "fixture-secret"}
    assert asyncio.run(_request_async(app, "PUT", path, {"enabled": True, **scope}))[0] == 200
    assert saved == [{**scope, "account_id": 7}]
    assert asyncio.run(_request_async(app, "PUT", path, {"enabled": False}))[0] == 200 and saved[-1] is None

    # The languages left out are saved as a whole list, with or without a key.
    for payload in ({}, {"excluded": "rus"}, {"excluded": [1]}, {"excluded": ["xxx"]}, {"excluded": [], "enabled": True}):
        assert asyncio.run(_request_async(app, "PUT", f"{path}/languages", payload))[0] == 400
    assert asyncio.run(_request_async(app, "PUT", f"{path}/languages", {"excluded": ["rus", "jpn"]})) == (200, waiting)
    assert saved[-1] == ["rus", "jpn"]
    assert asyncio.run(_request_async(app, "PUT", f"{path}/languages", {"excluded": []}))[0] == 200 and saved[-1] == []

    def refused(self, **_scope):
        raise NotApproved("AI is off.")
    monkeypatch.setattr(Titles, "approve", refused)
    assert asyncio.run(_request_async(app, "PUT", path, {"enabled": True, **scope})) == (
        409, {"detail": "Nothing was started: AI is off, or no title waits."})
    monkeypatch.setattr(Titles, "state", lambda self: 1 / 0)
    assert asyncio.run(_request_async(app, "GET", path)) == (
        503, {"detail": "The title translation setting is temporarily unavailable."})


def test_cover_checks_report_an_unavailable_database_plainly(tmp_path, monkeypatch):
    from music_app.services import cover_judgment_postgres as covers

    def unavailable(*_values, **_scope):
        raise RuntimeError("private detail")

    monkeypatch.setattr(covers, "cover_check_settings", unavailable)
    monkeypatch.setattr(covers, "stop_cover_checks", unavailable)
    app, *_rest = _app(tmp_path)
    for method, payload in (("GET", None), ("PUT", {"enabled": False})):
        status, body = asyncio.run(_request_async(app, method, "/admin/server/cover-checks", *([payload] if payload else [])))
        assert status == 503 and "private" not in json.dumps(body)


def test_start_now_names_one_group_and_is_refused_while_no_search_may_start_by_itself(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from music_app.services import ai_first_runs

    asked = []
    monkeypatch.setattr(ai_first_runs, "pooled_connection", lambda *_args: 1 / 0)
    app, *_rest = _app(tmp_path)

    @app.middleware("http")
    async def as_owner(request, call_next):
        request.state.current_actor = SimpleNamespace(account_id=7)
        return await call_next(request)

    def post(payload):
        return asyncio.run(_request_async(app, "POST", "/admin/server/ai-first-runs", payload))
    for wrong in ({}, {"group": "covers"}, {"group": ["unmatched"]}, {"group": "unmatched", "more": 1}):
        assert post(wrong)[0] == 400
    app.state.config = {**app.state.config, "ALBUM_HAVEN_CLAUDE_API_KEY_1": "fixture-secret"}
    assert post({"group": "unmatched"})[0] == 409, "the server setting is off"

    def start_now(self, group, *, account_id, now):
        asked.append((group, account_id))
        return True
    monkeypatch.setattr(ai_first_runs.FirstRuns, "start_now", start_now)
    app.state.config = {**app.state.config, "ALBUM_HAVEN_AI_AUTOMATIC_RUNS_ENABLED": True}
    assert post({"group": "unmatched"}) == (200, {"group": "unmatched"}) and asked == [("unmatched", 7)]
    monkeypatch.setattr(ai_first_runs.FirstRuns, "start_now", lambda self, *_args, **_options: 1 / 0)
    assert post({"group": "unmatched"}) == (503, {"detail": "The search could not be started."})


def test_the_free_searches_are_repeated_without_ai_or_a_key(tmp_path, monkeypatch):
    from music_app.services.album_research_postgres import AlbumResearchPostgresRepository

    app, *_rest = _app(tmp_path)
    app.state.config = {**app.state.config, "ALBUM_HAVEN_APP_DATABASE_URL": "unused"}

    def post():
        return asyncio.run(_request_async(app, "POST", "/admin/server/album-research/free-steps", {}))
    monkeypatch.setattr(AlbumResearchPostgresRepository, "search_free_again", lambda self: 12)
    assert post() == (200, {"albums": 12})
    monkeypatch.setattr(AlbumResearchPostgresRepository, "search_free_again", lambda self: 1 / 0)
    assert post() == (503, {"detail": "The free searches could not be started again."})


def test_a_site_left_out_is_tried_again_only_by_its_own_name(tmp_path, monkeypatch):
    from music_app.services.album_page_lists_postgres import AlbumPageListStore

    app, *_rest = _app(tmp_path)
    app.state.config = {**app.state.config, "ALBUM_HAVEN_APP_DATABASE_URL": "unused"}
    asked = []

    def post(body):
        return asyncio.run(_request_async(app, "POST", "/admin/server/album-research/page-lists/try-again", body))
    monkeypatch.setattr(AlbumPageListStore, "try_again", lambda self, site: not asked.append(site))
    assert post({"site": "musify.club"}) == (200, {"site": "musify.club", "tried": True}) and asked == ["musify.club"]
    assert post({"site": "other.example"})[0] == post({})[0] == 400 and len(asked) == 1
    monkeypatch.setattr(AlbumPageListStore, "try_again", lambda self, _site: 1 / 0)
    assert post({"site": "musify.club"}) == (503, {"detail": "The site could not be tried again."})


def test_an_ai_run_starts_only_as_the_owner_approved_it(tmp_path, monkeypatch):
    from decimal import Decimal
    from types import SimpleNamespace

    from music_app.services.ai_runs import AiRuns
    from music_app.services.album_research_postgres import AlbumResearchPostgresRepository

    started, stopped = [], []

    def start(self, kind, **scope):
        started.append((kind, scope))
        return None if scope["item_limit"] == 99 else 1
    monkeypatch.setattr(AiRuns, "start", start)
    monkeypatch.setattr(AiRuns, "stop", lambda self, kind: stopped.append(kind))
    monkeypatch.setattr(AlbumResearchPostgresRepository, "__init__", lambda self, config: None)
    monkeypatch.setattr(AlbumResearchPostgresRepository, "add_waiting", lambda self, group=None: ("sql", {"group": group}))
    app, *_rest = _app(tmp_path)

    @app.middleware("http")
    async def as_owner(request, call_next):
        request.state.current_actor = SimpleNamespace(account_id=7)
        return await call_next(request)

    def post(payload, path=""):
        return asyncio.run(_request_async(app, "POST", f"/admin/server/ai-runs{path}", payload))
    run = {"kind": "albums", "item_limit": 12, "cost_limit_usd": 40}
    for wrong in ({}, {"kind": "albums"}, {**run, "kind": "covers"}, {**run, "kind": ["albums"]}, {**run, "item_limit": 0}, {**run, "item_limit": True},
                  {**run, "cost_limit_usd": 1.5}, {**run, "cost_limit_usd": -1}, {**run, "more": 1},
                  {**run, "group": "genres"}, {**run, "group": None}, {**run, "group": ["unmatched"]}, {**run, "kind": "tags", "group": "unmatched"}):
        assert post(wrong)[0] == 400
    assert post(run)[0] == 409  # No key.
    app.state.config = {**app.state.config, "ALBUM_HAVEN_CLAUDE_API_KEY_1": "fixture-secret"}
    status, body = post({**run, "cost_limit_usd": 1})
    assert status == 400 and "at least $" in body["detail"] and not started

    assert post(run) == (200, run)
    assert started == [("albums", {"item_limit": 12, "cost_limit_usd": Decimal(40), "account_id": 7, "items": (("sql", {"group": None}),)})]
    one_group = {**run, "group": "extra_tracks"}
    assert post(one_group) == (200, one_group) and started[-1][1]["items"] == (("sql", {"group": "extra_tracks"}),)
    assert post({**run, "item_limit": 99})[0] == 409
    assert post({"kind": "x"}, "/stop")[0] == 400 and post({"kind": "albums"}, "/stop")[0] == 200 and stopped == ["albums"]
