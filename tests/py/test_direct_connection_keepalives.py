"""Connections the app opens itself, outside the pools, ask TCP for keepalives as pooled ones do (12-08).

A database on another machine can vanish without closing the socket. The change listener's LISTEN connection
would then wait for notices forever and the app would stop hearing library changes without any error."""
import re
import threading
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

from music_app.services import postgres_connections

_URL = "postgresql://album_haven_app@127.0.0.1/keepalive_contract"
_KEEPALIVES = {"keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3,
               "tcp_user_timeout": 30000}


class _Connected(Exception):
    pass


@pytest.fixture
def connect_calls(monkeypatch):
    calls = []

    def connect(*args, **kwargs):
        calls.append((args, kwargs))
        raise _Connected

    monkeypatch.setattr(psycopg, "connect", connect)
    return calls


def _change_listener(url):
    from music_app.services.library_change_broker import LibraryChangeBroker

    listen = LibraryChangeBroker.for_database(url, read_head=lambda: 0, prune=lambda: None)._listen
    next(iter(listen(threading.Event())))


def _problematic_worker(url):
    from music_app.services import problematic_index

    problematic_index._worker_connection(SimpleNamespace(_database_url=url))


def _problematic_serving_state(url):
    from music_app.services import problematic_index

    problematic_index._serving_state(url, 2)


def _module_connect(module, function="_connect"):
    def open_connection(url):
        getattr(__import__(f"music_app.services.{module}", fromlist=[function]), function)(url)

    return open_connection


_DIRECT_CONNECTIONS = {
    "change listener": _change_listener,
    "problematic worker": _problematic_worker,
    "problematic serving state": _problematic_serving_state,
    "welcome worker": _module_connect("auth_welcome_worker", "_worker_connect"),
    "preview lock session": _module_connect("generated_preview_storage_postgres", "_lock_session_connect"),
    **{module: _module_connect(module) for module in (
        "artist_family_postgres", "auth_audit_cleanup_postgres", "auth_bootstrap_postgres",
        "auth_break_glass_postgres", "auth_mail_outbox_postgres", "auth_throttle_cleanup_postgres",
        "cover_provider_outcomes_postgres", "library_operation_postgres", "relation_projection_postgres",
    )},
}


@pytest.mark.parametrize("open_connection", _DIRECT_CONNECTIONS.values(), ids=_DIRECT_CONNECTIONS.keys())
def test_a_direct_connection_asks_tcp_for_keepalives_unless_its_url_sets_its_own(connect_calls, open_connection):
    with pytest.raises(_Connected):
        open_connection(_URL)
    tuned = _URL + "?keepalives_idle=5"
    with pytest.raises(_Connected):
        open_connection(tuned)

    (plain_args, plain_kwargs), (tuned_args, tuned_kwargs) = connect_calls
    assert plain_args[0] == _URL and tuned_args[0] == tuned
    assert {name: plain_kwargs.get(name) for name in _KEEPALIVES} == _KEEPALIVES
    # A value in the URL wins over the default; the others still apply.
    assert "keepalives_idle" not in tuned_kwargs
    assert tuned_kwargs["keepalives_interval"] == 10


def test_every_direct_connection_in_the_app_asks_for_keepalives():
    # A connection added later must not miss them: each `psycopg.connect(` call names the shared settings.
    root = Path(__file__).resolve().parents[2] / "music_app"
    missing = []
    for path in sorted(root.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        for match in re.finditer(r"psycopg\.connect\((?!\))", source):  # not a docstring's `psycopg.connect()`
            call = source[match.end():match.end() + 400]
            depth, end = 1, 0
            while depth and end < len(call):
                depth += {"(": 1, ")": -1}.get(call[end], 0)
                end += 1
            if "tcp_keepalives(" not in call[:end]:
                missing.append(f"{path.relative_to(root.parent)}:{source.count(chr(10), 0, match.start()) + 1}")
    assert missing == []
    assert postgres_connections.tcp_keepalives(_URL) == _KEEPALIVES
