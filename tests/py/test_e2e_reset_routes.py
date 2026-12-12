"""The in-place E2E reset routes exist only in a harness-created app with the token set (P9-CI-031)."""

from __future__ import annotations

import pytest

from music_app.routes.e2e_reset_asgi import (
    E2E_QUIESCE_PATH,
    E2E_RESET_PATHS,
    E2E_RESET_TOKEN_ENV,
    E2E_RESET_TOKEN_HEADER,
    E2E_RESUME_PATH,
)
from music_app.services import process_state_registry
from tests.py.asgi_testing import collect_route_methods, decode_json, run_asgi_request


TOKEN = "e2e-reset-test-token"


def _app(monkeypatch, *, token: str | None, allow: bool):
    from music_app import create_asgi_app

    if token is None:
        monkeypatch.delenv(E2E_RESET_TOKEN_ENV, raising=False)
    else:
        monkeypatch.setenv(E2E_RESET_TOKEN_ENV, token)
    return create_asgi_app(allow_e2e_reset=allow)


@pytest.mark.parametrize("allow", [False, True])
def test_the_reset_routes_are_absent_without_the_token(monkeypatch, allow):
    app = _app(monkeypatch, token=None, allow=allow)

    assert not E2E_RESET_PATHS & set(collect_route_methods(app))
    for path in sorted(E2E_RESET_PATHS):
        status, _headers, _body = run_asgi_request(
            app, "POST", path, headers={E2E_RESET_TOKEN_HEADER: TOKEN},
        )
        assert status == 404


def test_the_reset_routes_serve_exactly_their_named_paths(monkeypatch):
    app = _app(monkeypatch, token=TOKEN, allow=True)

    assert {path for path in collect_route_methods(app) if path.startswith("/__e2e/")} == E2E_RESET_PATHS


def test_a_production_start_refuses_while_the_token_is_set(monkeypatch):
    with pytest.raises(RuntimeError, match=f"{E2E_RESET_TOKEN_ENV} is set: Album Haven refuses to start"):
        _app(monkeypatch, token=TOKEN, allow=False)


def test_every_launcher_creates_the_app_without_allowing_the_reset():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    for launcher in ("app.py", "start_https.py"):
        assert "allow_e2e_reset" not in (root / launcher).read_text(encoding="utf-8")


@pytest.mark.parametrize("supplied", [None, "", "wrong-token", TOKEN + "x"])
def test_a_reset_request_without_the_exact_token_is_forbidden(monkeypatch, supplied):
    app = _app(monkeypatch, token=TOKEN, allow=True)
    headers = {} if supplied is None else {E2E_RESET_TOKEN_HEADER: supplied}

    for path in (E2E_QUIESCE_PATH, E2E_RESUME_PATH):
        status, _headers, _body = run_asgi_request(app, "POST", path, headers=headers)
        assert status == 403
    assert not getattr(app.state, "e2e_reset_quiesced", False)


def test_quiesce_then_resume_empties_the_registered_process_state(monkeypatch):
    app = _app(monkeypatch, token=TOKEN, allow=True)
    owned = {"rows": ["stale"]}
    monkeypatch.setattr(process_state_registry, "_RESETS", {})
    process_state_registry.register_process_state("test.owned", owned["rows"].clear)
    headers = {E2E_RESET_TOKEN_HEADER: TOKEN}

    status, _headers, body = run_asgi_request(app, "POST", E2E_RESUME_PATH, headers=headers)
    assert status == 409
    assert owned["rows"] == ["stale"]

    status, _headers, body = run_asgi_request(app, "POST", E2E_QUIESCE_PATH, headers=headers)
    assert status == 200
    assert decode_json(body)["status"] == "quiesced"

    status, _headers, body = run_asgi_request(app, "POST", E2E_RESUME_PATH, headers=headers)
    assert status == 200
    assert decode_json(body) == {"status": "resumed", "reset": ["test.owned"]}
    assert owned["rows"] == []
    assert app.state.e2e_reset_quiesced is False


def test_quiesce_and_resume_contract_does_no_library_database_or_filesystem_work(monkeypatch):
    """Both routes do a fixed amount of work whatever the library holds: they drain the executors,
    stop and restart the watcher, and run the registered resets; they read no file and no row."""
    import psycopg

    from music_app.services import postgres_connections
    from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    app = _app(monkeypatch, token=TOKEN, allow=True)
    headers = {E2E_RESET_TOKEN_HEADER: TOKEN}
    monkeypatch.setattr(process_state_registry, "_RESETS", {})
    process_state_registry.register_process_state("test.owned", lambda: None)

    def run(albums: int) -> OperationCounts:
        counts = OperationCounts()
        app.state.library_state = {"albums": [{"album_id": index} for index in range(albums)]}

        def counted(original, metric):
            def call(*args, **kwargs):
                counts.count(metric)
                return original(*args, **kwargs)
            return call

        with monkeypatch.context() as patch, count_filesystem_and_media(monkeypatch, counts):
            patch.setattr(psycopg, "connect", counted(psycopg.connect, "sql_statements"))
            for name in ("pooled_connection", "leased_connection", "session_connection"):
                patch.setattr(postgres_connections, name, counted(getattr(postgres_connections, name), "pool_leases"))
            for path in (E2E_QUIESCE_PATH, E2E_RESUME_PATH):
                status, _headers, _body = run_asgi_request(app, "POST", path, headers=headers)
                assert status == 200
        return counts

    for interaction_id in (
        "py:routes/e2e_reset_asgi.py#quiesce_for_e2e_reset",
        "py:routes/e2e_reset_asgi.py#resume_after_e2e_reset",
    ):
        measure_scale_pair(
            interaction_id=interaction_id,
            small=1,
            large=40_000,
            run=run,
            budgets={"filesystem_enumerations": 0, "stat_calls": 0, "open_calls": 0,
                     "sql_statements": 0, "pool_leases": 0},
            growth=("stat_calls", 0),
        )
