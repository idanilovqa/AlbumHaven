from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
IMAGE_PATH = REPO_ROOT / "scripts" / "ci" / "functional-golden-image.py"
MIGRATOR_URL = "postgresql://album_haven_migrator_f_1@127.0.0.1:5432/album_haven_ci_f_1"
CLONER_URL = "postgresql://album_haven_cloner_f_1@127.0.0.1:5432/postgres"
KEY = "b" * 64


def _load_image():
    spec = importlib.util.spec_from_file_location("functional_golden_image", IMAGE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


image = _load_image()


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _FakeServer:
    """Records every statement per connection and answers the few catalog queries the tool makes."""

    def __init__(self, *, sessions=(0,), identity=(KEY, "ready"), inventory=None, live=None):
        self.statements: list[tuple[str, str]] = []
        self.sessions = list(sessions)
        self.identity = identity
        self.inventory = inventory or {"library.local_albums": 2}
        self.live = live or dict(self.inventory)

    def connect(self, url, autocommit=False):
        return _FakeConnection(self, url)


class _FakeConnection:
    def __init__(self, server, url):
        self.server = server
        self.url = url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def transaction(self):
        return self

    def execute(self, statement, params=None):
        text = statement if isinstance(statement, str) else statement.as_string(None)
        self.server.statements.append((self.url, text))
        if "current_database(), current_user" in text:
            database = self.url.rsplit("/", 1)[1]
            return _Result([(database, self.url.split("//", 1)[1].split("@", 1)[0])])
        if "pg_stat_activity" in text:
            return _Result([(self.server.sessions.pop(0) if len(self.server.sessions) > 1 else self.server.sessions[0],)])
        if "aclexplode" in text:
            return _Result([("CONNECT", "album_haven_app_f_1"), ("TEMPORARY", "album_haven_app_f_1")])
        if "pg_db_role_setting" in text:
            return _Result([(["synchronous_commit=off"],)])
        if "from pg_catalog.pg_tables" in text:
            return _Result([tuple(name.split(".", 1)) for name in sorted(self.server.live)])
        if text.startswith("select count(*) from"):
            name = text.removeprefix("select count(*) from ").replace('"', "")
            return _Result([(self.server.live[name],)])
        if "from \"ci_golden_image\".identity" in text:
            return _Result([(*self.server.identity, json.dumps(self.server.inventory))])
        if "schema_migrations" in text:
            return _Result([("0001_x.sql", "abc")])
        return _Result([])


@pytest.mark.parametrize("url", [
    "postgresql://album_haven_cloner_f_2@127.0.0.1:5432/postgres",
    "postgresql://album_haven_cloner_f_1@db.example.test:5432/postgres",
    "postgresql://album_haven_cloner_f_1@127.0.0.1:5432/album_haven_ci_f_1",
    "postgresql://album_haven_cloner_f_1:secret@127.0.0.1:5432/postgres",
    "postgresql://album_haven_migrator_f_1@127.0.0.1:5432/postgres",
])
def test_the_cloner_login_is_only_the_jobs_own_loopback_maintenance_login(url):
    with pytest.raises(ValueError):
        image.validate_cloner_url(url, "f_1")
    assert image.validate_cloner_url(CLONER_URL, "f_1") == CLONER_URL


def test_restore_refuses_while_a_session_still_uses_the_job_database(monkeypatch):
    monkeypatch.setattr(image, "SESSION_DRAIN_SECONDS", 0.2)
    server = _FakeServer(sessions=(1,))
    with pytest.raises(RuntimeError, match="refusing to restore behind a live app"):
        image.restore(
            database_url=MIGRATOR_URL, cloner_url=CLONER_URL, variant="ready", expected_key=KEY,
            connect=server.connect,
        )
    assert not any("drop database" in text for _, text in server.statements)


def test_restore_clones_the_variant_and_carries_database_grants_and_settings():
    server = _FakeServer(identity=(KEY, "missing"))
    result = image.restore(
        database_url=MIGRATOR_URL, cloner_url=CLONER_URL, variant="missing", expected_key=KEY,
        connect=server.connect,
    )
    texts = [text for _, text in server.statements]
    drop = texts.index('drop database "album_haven_ci_f_1"')
    clone = texts.index(
        'create database "album_haven_ci_f_1" template "album_haven_ci_f_1_img_missing" '
        'owner "album_haven_migrator_f_1" strategy file_copy'
    )
    revoke = texts.index('revoke all on database "album_haven_ci_f_1" from public')
    assert drop < clone < revoke
    assert texts[revoke + 1:revoke + 4] == [
        'grant CONNECT on database "album_haven_ci_f_1" to "album_haven_app_f_1"',
        'grant TEMPORARY on database "album_haven_ci_f_1" to "album_haven_app_f_1"',
        "alter database \"album_haven_ci_f_1\" set \"synchronous_commit\" = 'off'",
    ]
    assert result["golden_image"] == "restored" and result["variant"] == "missing"
    # The cloner's login reaches only the maintenance database: every cloner statement runs there.
    assert {url for url, text in server.statements if "database" in text and "current_database" not in text} == {CLONER_URL}


def test_restore_rejects_a_clone_of_another_image_or_variant():
    for identity in (("c" * 64, "missing"), (KEY, "ready")):
        server = _FakeServer(identity=identity)
        with pytest.raises(RuntimeError, match="expected golden image identity"):
            image.restore(
                database_url=MIGRATOR_URL, cloner_url=CLONER_URL, variant="missing", expected_key=KEY,
                connect=server.connect,
            )


def test_verify_names_every_table_that_differs_from_the_image_inventory():
    server = _FakeServer(
        inventory={"library.local_albums": 2, "library.local_tracks": 4},
        live={"library.local_albums": 2, "library.local_tracks": 5},
    )
    with pytest.raises(RuntimeError, match="library.local_tracks"):
        image.verify(database_url=MIGRATOR_URL, expected_key=KEY, connect=server.connect)
    assert image.verify(
        database_url=MIGRATOR_URL, expected_key=KEY, connect=_FakeServer().connect,
    ) == {"golden_image": "verified", "variant": "ready", "tables": 1}


def test_build_freezes_the_loaded_fixture_before_preparing_the_ready_image(tmp_path, monkeypatch):
    server = _FakeServer()
    monkeypatch.setattr(image, "fixture_sha256", lambda root: "d" * 64)
    order: list[str] = []
    prepared: list[str] = []

    def prepare(url):
        order.append(f"prepare:{len(server.statements)}")
        prepared.append(url)

    result = image.build(
        database_url=MIGRATOR_URL, cloner_url=CLONER_URL, fixture_root=tmp_path,
        connect=server.connect, prepare_relation_projection=prepare,
    )
    texts = [text for _, text in server.statements]
    missing = next(i for i, text in enumerate(texts) if 'database "album_haven_ci_f_1_img_missing" template' in text)
    ready = next(i for i, text in enumerate(texts) if 'database "album_haven_ci_f_1_img_ready" template' in text)
    prepare_at = int(order[0].split(":")[1])
    assert missing < prepare_at <= ready
    assert prepared == [MIGRATOR_URL]
    assert 'alter database "album_haven_ci_f_1_img_missing" with allow_connections false' in texts
    assert 'alter database "album_haven_ci_f_1_img_ready" with allow_connections false' in texts
    assert result["golden_image"] == "built" and len(result["key"]) == 64
    assert set(result["phase_ms"]) == {"identity", "clone-missing", "prepare-ready-projections", "clone-ready"}


def test_the_image_key_changes_with_the_fixture_or_the_schema():
    base = image.image_key(fixture_sha256="1" * 64, migrations_sha256="2" * 64)
    assert base != image.image_key(fixture_sha256="3" * 64, migrations_sha256="2" * 64)
    assert base != image.image_key(fixture_sha256="1" * 64, migrations_sha256="4" * 64)
    assert base == image.image_key(fixture_sha256="1" * 64, migrations_sha256="2" * 64)


def test_touched_reports_only_the_application_tables_written_since_the_clone():
    class Server(_FakeServer):
        def connect(self, url, autocommit=False):
            connection = _FakeConnection(self, url)
            original = connection.execute

            def execute(statement, params=None):
                text = statement if isinstance(statement, str) else statement.as_string(None)
                if "pg_stat_user_tables" in text:
                    assert params == (list(image.APPLICATION_SCHEMAS),)
                    return _Result([("library", "local_albums", 0, 3, 0), ("app", "auth_sessions", 1, 0, 0)])
                return original(statement, params)

            connection.execute = execute
            return connection

    assert image.touched(database_url=MIGRATOR_URL, connect=Server().connect) == {
        "golden_image": "touched",
        "tables": {
            "library.local_albums": {"inserted": 0, "updated": 3, "deleted": 0},
            "app.auth_sessions": {"inserted": 1, "updated": 0, "deleted": 0},
        },
    }
