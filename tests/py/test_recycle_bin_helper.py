"""The Recycle Bin helper: its key, its two routes and its program. No real bin is asked and nothing is moved."""
from __future__ import annotations

import http.server
import importlib.util
import json
import logging
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from music_app.routes import recycle_bin_helper_asgi as routes
from music_app.services import (
    old_files_waiting, private_route_boundary, recycle_bin_helper_key as helper_key, recycle_bin_pass, replaced_files_postgres)
from music_app.services.current_actor import CurrentActor
from tests.py.asgi_testing import run_asgi_request

_SPEC = importlib.util.spec_from_file_location(
    "recycle_bin_helper", Path(__file__).resolve().parents[2] / "scripts" / "recycle_bin_helper.py")
program = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(program)

KEY, OTHER = "k" * 43, "o" * 43
FILE = {"step_id": 4, "path": "C:\\Library\\Tide Tables\\Tide Tables.ape", "volume_id": 1, "object_id": 2 ** 70,
        "size_bytes": 3, "mtime_ns": 5, "root_path": "C:\\Library"}


class _Answer:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class _Keys:
    """The key table alone: one library, its stored hash."""

    def __init__(self, key_hash=None):
        self.key_hash = key_hash

    def execute(self, sql, params=None):
        if sql == helper_key._OPENS_SQL:
            return _Answer({"library_id": 7} if params["key_hash"] == self.key_hash else None)
        if sql == helper_key._STORED_SQL:
            return _Answer({"library_id": 7, "key_hash": self.key_hash})
        assert sql == helper_key._STORE_SQL
        self.key_hash = params["key_hash"]
        return _Answer(None)


@contextmanager
def _lease(value):
    yield value


@pytest.fixture
def app(monkeypatch):
    app = FastAPI()
    app.state.config = {"ALBUM_HAVEN_MB_FILE_WRITES_ENABLED": True, "ALBUM_HAVEN_RECYCLE_BIN_ENABLED": True}
    app.state.keys = _Keys(helper_key._hash(KEY))
    monkeypatch.setattr(routes, "_connection", lambda _config: _lease(app.state.keys))
    monkeypatch.setattr(replaced_files_postgres, "cannot_be_handed", lambda config: (
        None if config["ALBUM_HAVEN_RECYCLE_BIN_ENABLED"] else "switched_off"))
    monkeypatch.setattr("music_app.services.library_roots.get_library_roots", lambda _config: [])
    monkeypatch.setattr(old_files_waiting, "_helper_seen_at", None)
    asked = app.state.asked = []

    def waiting(_connection, library_id, _roots, **options):
        asked.append((library_id, options["after"], options["again"]))
        return {"files": [dict(FILE)], "next_after": None}

    def report(_connection, library_id, *answer):
        if answer[2] == "in_bin":
            raise replaced_files_postgres.ReportRefused("the file is still in its folder")
        asked.append((library_id, *answer))

    monkeypatch.setattr(replaced_files_postgres, "waiting", waiting)
    monkeypatch.setattr(replaced_files_postgres, "report", report)
    app.include_router(routes.router)

    @app.get("/library-settings")
    def private():
        return {"private": True}

    @app.post("/api/recycle-bin/files")
    def not_the_helpers():
        return {"private": True}

    private_route_boundary.install_private_route_boundary(app)
    return app


def _ask(app, method, path, *, key=KEY, headers=None, **options):
    """(status, headers, text) of one request with the helper's ``key``."""
    headers = {**({} if key is None else {helper_key.HEADER: key}), **(headers or {})}
    status, answered, body = run_asgi_request(app, method, path, headers=headers, **options)
    return status, answered, body.decode("utf-8")


RESULT = {"step_id": 4, "path": FILE["path"], "state": "not_moved", "reason": "too_large"}


def test_the_key_opens_the_two_routes(app):
    status, headers, text = _ask(app, "GET", "/api/recycle-bin/files", query={"after": 3, "again": "true"})
    assert (status, json.loads(text)) == (200, {"files": [FILE], "next_after": None})
    assert "no-store" in headers["cache-control"]
    status, _headers, text = _ask(app, "POST", "/api/recycle-bin/results", json_body=RESULT)
    assert (status, json.loads(text)) == (200, {"recorded": True})
    assert app.state.asked == [(7, 3, True), (7, 4, FILE["path"], "not_moved", "too_large")]


@pytest.mark.parametrize("key", [None, "", OTHER, KEY + "k", "é" * 43, helper_key._hash(KEY)])
def test_no_other_key_and_no_signed_in_session_opens_them(app, monkeypatch, key):
    async def signed_in(_request):
        raise AssertionError("the helper's routes ask for no session")

    monkeypatch.setattr(private_route_boundary, "current_actor_from_request", signed_in)
    session = {"cookie": "__Host-album_haven_session=" + "s" * 43}
    for method, path, options in (("GET", "/api/recycle-bin/files", {}),
                                  ("POST", "/api/recycle-bin/results", {"json_body": RESULT})):
        status, _headers, text = _ask(app, method, path, key=key, headers=session, **options)
        assert status == 401 and "Tide Tables" not in text
    # A question that would be held is refused as well, and nobody without the key counts as a helper.
    assert _ask(app, "GET", "/api/recycle-bin/files", key=key, headers=session, query={"wait": "true"})[0] == 401
    assert app.state.asked == [] and not old_files_waiting.being_moved()


def test_the_key_opens_no_other_route(app):
    app.state.current_actor_resolver = SimpleNamespace(resolve=lambda _token: CurrentActor.anonymous())
    app.state.auth_policy_config = {"hmac": {"secret": "0123456789abcdef0123456789abcdef", "key_version": 7}}
    for headers in ({}, {"authorization": f"Bearer {KEY}"}):
        for method, path in (("GET", "/library-settings"), ("POST", "/api/recycle-bin/files"),
                             ("GET", "/api/recycle-bin/results")):
            assert _ask(app, method, path, headers=headers)[0] == 401
    assert private_route_boundary.RECYCLE_BIN_HELPER_ROUTES == {
        (method, route.path) for route in routes.router.routes for method in route.methods}


@pytest.mark.parametrize("switch", ["ALBUM_HAVEN_MB_FILE_WRITES_ENABLED", "ALBUM_HAVEN_RECYCLE_BIN_ENABLED"])
def test_a_server_that_may_not_change_files_names_none(app, switch):
    app.state.config[switch] = False
    _status, _headers, text = _ask(app, "GET", "/api/recycle-bin/files")
    assert json.loads(text) == {"files": [], "next_after": None} and app.state.asked == []
    assert not old_files_waiting.being_moved(), "a helper that is given nothing moves nothing"


@pytest.mark.parametrize("change,status", [
    ({"state": "in_bin", "reason": None}, 409), ({"step_id": "4"}, 400), ({"step_id": 0}, 400), ({"path": ""}, 400),
    ({"path": "a\x00b"}, 400), ({"state": None}, 400), ({"reason": 3}, 400), ({"more": 1}, 400)])
def test_a_result_that_does_not_fit_is_refused_without_naming_the_file(app, change, status):
    answered, _headers, text = _ask(app, "POST", "/api/recycle-bin/results", json_body={**RESULT, **change})
    assert answered == status and "Tide Tables" not in text


windows_only = pytest.mark.skipif(sys.platform != "win32", reason="the key file is made on Windows")


@pytest.fixture
def prepared(monkeypatch, tmp_path, caplog):
    keys, config = _Keys(), {"DATA_DIR": tmp_path, "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://none"}
    monkeypatch.setattr("music_app.services.postgres_connections.leased_connection", lambda _url: _lease(keys))
    caplog.set_level(logging.DEBUG)

    def prepare():
        helper_key.prepare_helper_key(config)
        return helper_key.helper_key_path(config)

    return keys, prepare, caplog


@windows_only
def test_the_key_is_made_once_and_only_its_hash_is_kept(prepared):
    keys, prepare, caplog = prepared
    path = prepare()
    key = path.read_text(encoding="ascii")
    assert len(key) == 43 and keys.key_hash == helper_key._hash(key)
    assert helper_key.library_for_key(keys, key) == 7
    prepare()
    assert path.read_text(encoding="ascii") == key and list(path.parent.iterdir()) == [path]
    # A file somebody changed gets a new key, and the old one opens nothing.
    path.write_text(OTHER, encoding="ascii")
    prepare()
    renewed = path.read_text(encoding="ascii")
    assert renewed not in (key, OTHER) and keys.key_hash == helper_key._hash(renewed)
    assert helper_key.library_for_key(keys, key) is None
    assert not any(secret in caplog.text for secret in (key, renewed))


@windows_only
def test_only_this_account_may_open_the_key_file(prepared):
    _keys, prepare, _caplog = prepared
    path = prepare()
    listed = subprocess.run(["icacls", str(path)], capture_output=True, text=True, check=True).stdout
    entries = [line for line in listed.replace(str(path), "").splitlines() if ":(" in line]
    [only] = entries
    assert "(F)" in only and "(I)" not in only, "one entry of its own, nothing inherited"


def test_no_key_is_made_where_no_helper_can_run(prepared, monkeypatch):
    keys, prepare, _caplog = prepared
    monkeypatch.setattr(replaced_files_postgres, "cannot_be_handed", lambda _config: "unsupported")
    assert not prepare().exists() and keys.key_hash is None


@windows_only
def test_a_key_that_cannot_be_kept_stops_no_write(prepared, monkeypatch):
    keys, prepare, caplog = prepared

    def refuse(path, _text):
        raise PermissionError(13, "refused", str(path))

    monkeypatch.setattr(helper_key, "_write_private", refuse)
    path = prepare()
    assert keys.key_hash is None and "PermissionError" in caplog.text and str(path) not in caplog.text


class _App:
    def __init__(self, *pages, refuses=()):
        self.pages, self.refuses, self.told = list(pages), refuses, []

    def files(self, after, *, again, wait):
        assert again and not wait
        self.told.append(("files", after))
        return self.pages.pop(0)

    def report(self, file, state, reason):
        self.told.append((file["step_id"], state, reason))
        return file["step_id"] not in self.refuses


def _page(*steps, after=None):
    return {"files": [{"step_id": step} for step in steps], "next_after": after}


def test_each_waiting_file_is_taken_once_and_its_result_told():
    app = _App(_page(1, 2, after=2), _page(5, 6), refuses={6})
    results = {1: ("in_bin", None), 2: ("not_moved", "in_use"), 5: None, 6: ("gone", None)}
    counted = recycle_bin_pass.run(app, lambda file: results[file["step_id"]])
    assert app.told == [("files", 0), (1, "in_bin", None), (2, "not_moved", "in_use"), ("files", 2),
                        (6, "gone", None)]
    assert counted == {"in_bin": 1, "not_moved": 1, "left for later": 1, "not recorded": 1}


def test_a_list_that_does_not_go_on_ends_the_run():
    with pytest.raises(recycle_bin_pass.PassStopped):
        recycle_bin_pass.run(_App(_page(after=0)), lambda _file: None)


@pytest.mark.parametrize("address", ["http://192.0.2.7:5000", "http://music.test", "ftp://127.0.0.1", "127.0.0.1:5000",
                                     "http://127.0.0.1.music.test", "http://name@127.0.0.1", "http://127.0.0.1/x"])
def test_the_key_is_sent_to_this_computer_only(address):
    with pytest.raises(program.HelperFailed):
        program.Server(address, KEY)


@pytest.fixture
def listening():
    seen, answers = [], []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def _answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append((self.command, self.path, self.headers.get(helper_key.HEADER), body))
            status, headers, payload = answers.pop(0)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        do_GET = do_POST = _answer

        def log_message(self, *_args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", seen, answers
    server.shutdown()
    server.server_close()


def test_the_program_speaks_the_routes_own_words_and_follows_no_redirect(listening):
    address, seen, answers = listening
    server = program.Server(address, KEY)
    answers += [(200, {}, _page()), (200, {}, {"recorded": True}), (409, {}, {}),
                (302, {"Location": f"{address}/elsewhere"}, {}), (401, {}, {})]
    assert server.files(3, again=True, wait=False) == _page()
    assert server.report(FILE, "not_moved", "too_large") is True
    assert server.report(FILE, "in_bin", None) is False
    with pytest.raises(program.HelperFailed, match="302"):
        server.files(0, again=False, wait=True)
    with pytest.raises(program.HelperFailed, match="does not take this key"):
        server.files(0, again=False, wait=True)
    assert [(method, path, key) for method, path, key, _body in seen] == [
        ("GET", "/api/recycle-bin/files?after=3&again=true&wait=false", KEY), *[("POST", "/api/recycle-bin/results", KEY)] * 2,
        *[("GET", "/api/recycle-bin/files?after=0&again=false&wait=true", KEY)] * 2]
    assert json.loads(seen[1][3]) == RESULT


@windows_only
def test_the_program_starts_without_the_app_and_names_neither_key_nor_folder(listening, tmp_path):
    address, _seen, answers = listening
    answers.append((401, {}, {}))
    key_file = tmp_path / "helper.key"
    key_file.write_text(KEY, encoding="ascii")
    done = subprocess.run([sys.executable, _SPEC.origin, "--server", address, "--key-file", str(key_file),
                           "--once"],
                          capture_output=True, text=True, timeout=60)
    assert (done.returncode, done.stdout) == (1, "")
    assert done.stderr.strip() == "The Recycle Bin helper stopped: the app does not take this key."
    loaded = subprocess.run([sys.executable, "-c", "import importlib.util, sys\n"
                             f"spec = importlib.util.spec_from_file_location('helper', {_SPEC.origin!r})\n"
                             "module = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(module)\n"
                             "assert module.recycle_bin.take and module.recycle_bin_pass.keep_running\n"
                             "assert 'config' not in sys.modules and 'fastapi' not in sys.modules"],
                            capture_output=True, text=True, timeout=60)
    assert loaded.returncode == 0, loaded.stderr


@windows_only
def test_the_staying_program_asks_again_with_the_key_as_its_file_holds_it_now(listening, tmp_path, monkeypatch, capsys):
    """The app came back with a new key: the helper reads it and goes on, saying once why it waited."""
    address, seen, answers = listening
    answers += [(401, {}, {}), (401, {}, {}), (200, {}, _page()), (200, {}, _page())]
    key_file = tmp_path / "helper.key"
    key_file.write_text(OTHER, encoding="ascii")

    class _Stop:
        waited = 0

        def is_set(self):
            return not answers

        def wait(self, _seconds):
            self.waited += 1
            if self.waited == 2:
                key_file.write_text(KEY, encoding="ascii")

    monkeypatch.setattr(program.threading, "Event", _Stop)
    assert program.main(["--server", address, "--key-file", str(key_file)]) == 0
    assert [key for _method, _path, key, _body in seen] == [OTHER, OTHER, KEY, KEY]
    said = capsys.readouterr()
    assert said.out == "" and said.err == "The Recycle Bin helper waits: the app does not take this key.\n"
