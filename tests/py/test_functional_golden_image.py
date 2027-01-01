from __future__ import annotations

import datetime
import importlib.util
import json
import re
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


def _entry(value):
    """A table's (rows, checksum): a bare row count stands for rows with a checksum derived from it."""
    return tuple(value) if isinstance(value, tuple) else (value, f"sum-{value}")


class _FakeServer:
    """Records every statement per connection and answers the few catalog queries the tool makes."""

    def __init__(self, *, sessions=(0,), identity=(KEY, "ready"), inventory=None, live=None, session_rows=()):
        self.statements: list[tuple[str, str]] = []
        self.parameters: list[object] = []
        self.sessions = list(sessions)
        self.session_rows = list(session_rows)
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
        self.server.parameters.append(params)
        if "current_database(), current_user" in text:
            database = self.url.rsplit("/", 1)[1]
            return _Result([(database, self.url.split("//", 1)[1].split("@", 1)[0])])
        if "pg_stat_activity" in text and "application_name" in text:
            return _Result(self.server.session_rows)
        if "pg_stat_activity" in text:
            return _Result([(self.server.sessions.pop(0) if len(self.server.sessions) > 1 else self.server.sessions[0],)])
        if "aclexplode" in text:
            return _Result([("CONNECT", "album_haven_app_f_1"), ("TEMPORARY", "album_haven_app_f_1")])
        if "pg_db_role_setting" in text:
            return _Result([(["synchronous_commit=off"],)])
        if "from pg_catalog.pg_tables" in text:
            return _Result([tuple(name.split(".", 1)) for name in sorted(self.server.live)])
        if text.startswith("select exists (select 1 from "):
            return _Result([(False,)])
        if text.startswith("select count(*), coalesce("):
            name = text.rsplit(" from ", 1)[1].removesuffix(" as t").replace('"', "")
            return _Result([_entry(self.server.live[name])])
        if "from \"ci_golden_image\".identity" in text:
            inventory = {
                name: dict(zip(("rows", "checksum"), _entry(value))) for name, value in self.server.inventory.items()
            }
            return _Result([(*self.server.identity, json.dumps(inventory))])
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
    server = _FakeServer(sessions=(1,), session_rows=[
        (911, "album_haven_app_f_1", "", "client backend", None, None, None, None, None, None),
    ])
    with pytest.raises(RuntimeError, match="refusing to restore behind a live app"):
        image.restore(
            database_url=MIGRATOR_URL, cloner_url=CLONER_URL, variant="ready", expected_key=KEY,
            connect=server.connect,
        )
    assert not any("drop database" in text for _, text in server.statements)


def test_a_refused_restore_names_each_session_and_whether_its_client_still_runs(monkeypatch, capsys):
    monkeypatch.setattr(image, "SESSION_DRAIN_SECONDS", 0.2)
    monkeypatch.setattr(image, "_client_alive", lambda pid: pid == 4242)
    started = datetime.datetime(2026, 12, 11, 20, 18, 19, tzinfo=datetime.timezone.utc)
    server = _FakeServer(sessions=(2,), session_rows=[
        (911, "album_haven_app_f_1", "album-haven-e2e:isolated-app:4242", "client backend", started,
         None, None, None, None, None),
        (912, "album_haven_migrator_f_1", "", "client backend", started,
         "idle", "Client", "ClientRead", started, started),
    ])
    with pytest.raises(RuntimeError, match="refusing to restore behind a live app"):
        image.restore(
            database_url=MIGRATOR_URL, cloner_url=CLONER_URL, variant="ready", expected_key=KEY,
            connect=server.connect,
        )
    line = next(
        line for line in capsys.readouterr().err.splitlines()
        if line.startswith("[golden-image-live-sessions] ")
    )
    report = json.loads(line.split(" ", 1)[1])
    assert report["database"] == "album_haven_ci_f_1"
    app, migrator = report["sessions"]
    assert (app["pid"], app["role"], app["client_pid"], app["client_alive"]) == (
        911, "album_haven_app_f_1", 4242, True,
    )
    assert app["backend_start"] == started.isoformat() and app["state"] is None
    assert migrator["state"] == "idle" and "client_pid" not in migrator


def test_a_restore_reports_the_sessions_it_waited_for_once_they_have_left(monkeypatch, capsys):
    monkeypatch.setattr(image, "_client_alive", lambda pid: False)
    server = _FakeServer(sessions=(1, 0), session_rows=[
        (911, "album_haven_app_f_1", "album-haven-e2e:isolated-app:4242", "client backend",
         None, None, None, None, None, None),
    ])
    image.restore(
        database_url=MIGRATOR_URL, cloner_url=CLONER_URL, variant="ready", expected_key=KEY,
        connect=server.connect,
    )
    err = capsys.readouterr().err
    report = json.loads(next(
        line for line in err.splitlines() if line.startswith("[golden-image-drained-sessions] ")
    ).split(" ", 1)[1])
    assert report["remaining"] == 0 and report["drain_ms"] >= 0
    assert [(s["pid"], s["client_pid"], s["client_alive"]) for s in report["sessions"]] == [(911, 4242, False)]
    assert "[golden-image-live-sessions]" not in err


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


def test_verify_fails_closed_when_only_a_tables_checksum_differs():
    server = _FakeServer(
        inventory={"library.local_tracks": (4, "100")},
        live={"library.local_tracks": (4, "101")},
    )
    with pytest.raises(RuntimeError, match="library.local_tracks"):
        image.verify(database_url=MIGRATOR_URL, expected_key=KEY, connect=server.connect)


def test_inventory_checksums_rows_under_fixed_session_settings():
    server = _FakeServer(live={"library.local_tracks": (4, "100")})
    with server.connect(MIGRATOR_URL) as connection:
        assert image.live_inventory(connection) == {"library.local_tracks": {"rows": 4, "checksum": "100"}}
    texts = [text for _, text in server.statements]
    settings = [i for i, text in enumerate(texts) if "set_config" in text]
    query = next(i for i, text in enumerate(texts) if "hashtextextended(t::text, 0)" in text)
    assert len(settings) == len(image.CHECKSUM_SETTINGS) and max(settings) < query


def test_build_freezes_the_loaded_fixture_before_preparing_the_ready_image(tmp_path, monkeypatch):
    server = _FakeServer()
    monkeypatch.setattr(image, "fixture_sha256", lambda root, profile: "d" * 64)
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
    assert set(result["phase_ms"]) == {"freeze-missing", "prepare-ready-projections", "freeze-ready"}
    assert not any("_img_deploy" in text for text in texts)


def test_freeze_takes_the_settled_ready_clone_as_the_started_image():
    server = _FakeServer(identity=(KEY, "ready"))
    result = image.freeze_started(
        database_url=MIGRATOR_URL, cloner_url=CLONER_URL, expected_key=KEY, guard_root=None, connect=server.connect,
    )
    assert result["golden_image"] == "frozen" and result["variant"] == "started"
    texts = [text for _, text in server.statements]
    identity = next(i for i, text in enumerate(texts) if 'insert into "ci_golden_image".identity' in text)
    clone = next(i for i, text in enumerate(texts) if 'database "album_haven_ci_f_1_img_started" template' in text)
    assert identity < clone
    assert server.parameters[identity][:2] == (KEY, "started")
    assert 'alter database "album_haven_ci_f_1_img_started" with allow_connections false' in texts


@pytest.mark.parametrize("variant", ["missing", "ready", "started"])
def test_an_image_is_vacuumed_and_analyzed_before_it_is_cloned(variant):
    # A TEMPLATE clone copies the source's dead rows but starts with empty statistics counters, so autovacuum
    # never visits it: an image frozen right after the Full Rescan rewrote every row ran its cases' database
    # work two to three times slower (P9-CI-033, run 49982287889).
    server = _FakeServer(live={"library.local_albums": 2, "library.local_track_files": 3})
    image.freeze_variant(
        database_url=MIGRATOR_URL, cloner_url=CLONER_URL, key=KEY, variant=variant, guard_root=None,
        connect=server.connect,
    )
    vacuum = next(i for i, (_, text) in enumerate(server.statements) if text.startswith("vacuum"))
    clone = next(i for i, (_, text) in enumerate(server.statements) if f"_img_{variant}\" template" in text)
    assert vacuum < clone
    assert server.statements[vacuum] == (
        MIGRATOR_URL, 'vacuum (analyze) "library"."local_albums", "library"."local_track_files"',
    )


def test_a_frozen_image_names_the_journal_rows_it_holds(capsys):
    class Connection:
        def execute(self, statement, *_args):
            text = statement.as_string(None) if hasattr(statement, "as_string") else str(statement)
            rows = [("2",)] if "local_relation_dirty_albums" in text else []
            return type("Result", (), {"fetchall": lambda self: rows})()

    image.report_pending_journal(Connection(), "missing")
    line = capsys.readouterr().out.strip()
    assert line.startswith("[golden-image-pending-journal] ")
    assert json.loads(line.split(" ", 1)[1]) == {
        "variant": "missing", "pending": {"library.local_relation_dirty_albums": ["2"]},
        "reason": image.PENDING_JOURNAL_REASONS["missing"],
    }


@pytest.mark.parametrize("variant", ["ready", "started"])
def test_a_settled_image_may_not_freeze_with_pending_journal_rows(variant, capsys):
    class Connection:
        def __init__(self, pending):
            self.pending = pending

        def execute(self, statement, *_args):
            text = statement.as_string(None)
            rows = [("2",)] if self.pending and "problematic_index_dirty_albums" in text else []
            return type("Result", (), {"fetchall": lambda self: rows})()

    with pytest.raises(RuntimeError, match=f"the {variant} image would freeze with pending journal rows"):
        image.report_pending_journal(Connection(True), variant)
    image.report_pending_journal(Connection(False), variant)
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1].split(" ", 1)[1])["pending"] == {}


@pytest.mark.parametrize("identity", [("c" * 64, "ready"), (KEY, "missing"), (KEY, "started")])
def test_freeze_refuses_anything_but_a_ready_clone_of_the_expected_image(identity):
    server = _FakeServer(identity=identity)
    with pytest.raises(RuntimeError, match="only a ready clone"):
        image.freeze_started(
            database_url=MIGRATOR_URL, cloner_url=CLONER_URL, expected_key=KEY, guard_root=None,
            connect=server.connect,
        )
    assert not any("_img_started" in text for _, text in server.statements)


def test_build_with_the_deploy_variant_freezes_it_between_missing_and_ready(tmp_path, monkeypatch):
    server = _FakeServer()
    monkeypatch.setattr(image, "fixture_sha256", lambda root, profile: "d" * 64)
    events: list[tuple[str, int]] = []
    result = image.build(
        database_url=MIGRATOR_URL, cloner_url=CLONER_URL, fixture_root=tmp_path,
        profile="synthetic-large-library", with_deploy=True, connect=server.connect,
        prepare_relation_projection=lambda url: events.append(("ready", len(server.statements))),
        prepare_deploy_state=lambda url: events.append(("deploy", len(server.statements))),
    )
    texts = [text for _, text in server.statements]
    clone_at = {
        variant: next(i for i, text in enumerate(texts) if f'database "album_haven_ci_f_1_img_{variant}" template' in text)
        for variant in ("missing", "deploy", "ready")
    }
    deploy_at, ready_at = (index for _, index in events)
    assert [name for name, _ in events] == ["deploy", "ready"]
    assert clone_at["missing"] < deploy_at <= clone_at["deploy"] < ready_at <= clone_at["ready"]
    assert set(result["phase_ms"]) == {
        "freeze-missing", "prepare-deploy-state", "freeze-deploy", "prepare-ready-projections", "freeze-ready",
    }


def test_the_image_key_changes_with_the_fixture_or_the_schema():
    base = image.image_key(fixture_sha256="1" * 64, migrations_sha256="2" * 64)
    assert base != image.image_key(fixture_sha256="3" * 64, migrations_sha256="2" * 64)
    assert base != image.image_key(fixture_sha256="1" * 64, migrations_sha256="4" * 64)
    assert base == image.image_key(fixture_sha256="1" * 64, migrations_sha256="2" * 64)
    assert base != image.image_key(fixture_sha256="1" * 64, migrations_sha256="2" * 64, profile="synthetic-large-library")


def test_the_image_key_changes_with_the_app_code_that_prepared_it(tmp_path, monkeypatch):
    # The prepared image holds projections the app's own code built, so a change to music_app is a new image even
    # where a cache key would not say so. Bytecode caches are not code.
    app = tmp_path / "music_app"
    (app / "services").mkdir(parents=True)
    (app / "services" / "index.py").write_text("VERSION = 1\n", encoding="utf-8")
    monkeypatch.setattr(image, "APP_ROOT", app)
    base = image.image_key(fixture_sha256="1" * 64, migrations_sha256="2" * 64)
    (app / "__pycache__").mkdir()
    (app / "__pycache__" / "index.cpython-311.pyc").write_bytes(b"cache")
    assert image.image_key(fixture_sha256="1" * 64, migrations_sha256="2" * 64) == base
    (app / "services" / "index.py").write_text("VERSION = 2\n", encoding="utf-8")
    assert image.image_key(fixture_sha256="1" * 64, migrations_sha256="2" * 64) != base
    (app / "services" / "index.py").write_text("VERSION = 1\n", encoding="utf-8")
    (app / "services" / "moved.py").write_text("", encoding="utf-8")
    assert image.image_key(fixture_sha256="1" * 64, migrations_sha256="2" * 64) != base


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


def test_each_preparation_runs_and_exits_in_a_process_of_its_own(monkeypatch):
    calls = []

    class _Completed:
        def __init__(self, returncode):
            self.returncode = returncode

    monkeypatch.setattr(image.subprocess, "run", lambda argv, **kwargs: calls.append(argv) or _Completed(0))
    image.prepare_in_child("deploy", MIGRATOR_URL)
    assert calls[0][1:] == [
        str(IMAGE_PATH.resolve()), "--mode=prepare", "--preparation=deploy", f"--database-url={MIGRATOR_URL}",
    ]
    monkeypatch.setattr(image.subprocess, "run", lambda argv, **kwargs: _Completed(3))
    with pytest.raises(RuntimeError, match="preparation ready failed with exit code 3"):
        image.prepare_in_child("ready", MIGRATOR_URL)


def test_autovacuum_workers_never_count_as_sessions_that_block_a_clone():
    # PostgreSQL stops autovacuum workers itself for CREATE DATABASE ... TEMPLATE and DROP DATABASE.
    server = _FakeServer()
    with server.connect(CLONER_URL) as cloner:
        assert image._sessions_on(cloner, "album_haven_ci_f_1") == 0
    query = next(text for _, text in server.statements if "pg_stat_activity" in text)
    assert "usesysid is not null" in query


class _PlaybackConnection:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, query, params=None):
        return _Result(self.rows)


def test_playback_caches_are_built_for_the_listed_folders_by_the_app_writers(tmp_path, monkeypatch):
    from music_app.services import mp3_stream_map, waveform_peaks

    root = tmp_path / "media"
    listed = ["Shared/Played Album/01.mp3", "Shared/Played Album/02.flac"]
    for relative in [*listed, "Other/Album/01.mp3"]:
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_bytes(b"audio")
    rows = [(str(root / relative), str(root), relative) for relative in [*listed, "Other/Album/01.mp3"]]
    # A scanned file (the started image after its Full Rescan) has no relative path: it is the private path's.
    rows[1] = (rows[1][0], rows[1][1], None)
    monkeypatch.setattr(image.psycopg, "connect", lambda *args, **kwargs: _PlaybackConnection(rows))
    monkeypatch.setattr(image.loader, "validate_connected_identity", lambda *args: None)
    stream_maps, peaks, shut = [], [], []
    monkeypatch.setattr(mp3_stream_map, "configure_stream_map_store", lambda config: None)
    monkeypatch.setattr(mp3_stream_map, "prepare_mp3_stream_maps", lambda paths: stream_maps.extend(paths))

    class Registry:
        def __init__(self, *, cache_repository):
            assert cache_repository is not None

        async def run(self, path, *, bins):
            peaks.append((path.name, bins))

        async def shutdown(self):
            shut.append(True)

    monkeypatch.setattr(waveform_peaks, "WaveformPeaksRegistry", Registry)

    result = image.prepare_playback_caches(MIGRATOR_URL, folders=("Shared/Played Album",))

    assert [path.name for path in stream_maps] == ["01.mp3"]
    assert peaks == [("01.mp3", 280), ("01.mp3", 720), ("02.flac", 280), ("02.flac", 720)]
    assert shut == [True]
    assert result["tracks"] == 2 and result["folders"] == 1
    with pytest.raises(RuntimeError, match="hold no playable track"):
        image.prepare_playback_caches(MIGRATOR_URL, folders=("Shared/Played Album", "Gone/Album"))


def test_a_playback_cache_row_is_stale_once_its_file_changes_size_or_modified_time(tmp_path):
    kept = tmp_path / "kept.mp3"
    moved = tmp_path / "moved.mp3"
    for path in (kept, moved):
        path.write_bytes(b"audio")
    stat = kept.stat()
    rows = [
        ("mp3_stream_maps", str(kept), None, stat.st_size, stat.st_mtime_ns),
        ("local_track_waveform_peaks", str(moved), str(tmp_path), moved.stat().st_size, moved.stat().st_mtime_ns + 100),
        ("mp3_stream_maps", str(tmp_path / "gone.mp3"), None, 5, 1),
    ]
    report = image.stale_playback_caches(_PlaybackConnection(rows))
    assert report["rows"] == 3 and report["stale_count"] == 2
    assert [(entry["table"], entry["file"], entry["file_now"] is None) for entry in report["stale"]] == [
        ("local_track_waveform_peaks", "moved.mp3", False), ("mp3_stream_maps", "gone.mp3", True)]


@pytest.mark.parametrize(("variant", "refused"), [("missing", True), ("ready", True), ("started", False)])
def test_only_the_started_image_may_freeze_with_playback_caches(variant, refused):
    class Connection:
        def execute(self, statement, *_args):
            text = statement.as_string(None)
            return _Result([("mp3_stream_maps" in text,)])

    if refused:
        with pytest.raises(RuntimeError, match=rf"the {variant} image would freeze with playback cache rows: \['library.mp3_stream_maps'\]"):
            image.refuse_cold_image_caches(Connection(), variant)
    else:
        image.refuse_cold_image_caches(Connection(), variant)


@pytest.mark.parametrize(
    ("row", "complete"),
    [
        (("completed", True, True, True, 0), True),
        (("running", True, True, True, 0), False),
        ((None, True, True, True, 0), False),  # not started yet: no state row, so not done
        (("completed", False, True, True, 0), False),
        (("completed", True, False, True, 0), False),
        (("completed", True, True, False, 0), False),  # a grouping pass not ready yet
    ],
)
def test_backfills_reads_persisted_completion_so_a_backfill_not_started_is_not_done(row, complete):
    from music_app.services.one_time_grouping_passes import PASSES

    class Connection:
        def execute(self, query, params=None):
            assert "library.file_identity_backfill_state" in query
            assert "library.local_folder_file_count_backfills" in query
            assert "library.empty_album_retirement_backfill" in query
            assert "library.one_time_grouping_passes" in query
            assert params == {"passes": list(PASSES)}  # every pass the app lists, however many it gains
            assert "scan_cache_stale" in query
            return type("Result", (), {"fetchone": lambda _self: row})()

    report = image.backfills(Connection())
    assert report == {
        "golden_image": "backfills", "complete": complete, "file_identity": row[0],
        "folder_file_counts": row[1], "empty_album_retirement": row[2], "grouping_passes": row[3],
        "missing_track_files": row[4],
    }


@pytest.mark.parametrize(
    ("retired", "grouping", "pending"),
    [
        (True, [], []),
        (False, [], ["empty_album_retirement"]),
        (True, ["carry", "copy_labels"], ["grouping:carry", "grouping:copy_labels"]),
        (False, ["regroup"], ["empty_album_retirement", "grouping:regroup"]),
    ],
)
def test_the_passes_an_image_holds_are_named_while_pending_and_the_machines_own_backfills_are_not(
        monkeypatch, retired, grouping, pending):
    """A ready image holds every one-time pass that works on the database alone; the grouping passes are the
    app's own list at their current versions, so one added later is pending until an image holds it. The two
    backfills that read the machine's files cannot be held by a database image and are reported, not required."""
    from music_app.services import one_time_grouping_passes

    monkeypatch.setattr(one_time_grouping_passes, "pending_passes", lambda connection: list(grouping))

    class Connection:
        def execute(self, query, params=None):
            return type("Result", (), {"fetchone": lambda _self: (None, False, retired, not grouping, 0)})()

    report = image.one_time_passes(Connection(), Connection())
    assert report["golden_image"] == "one-time-passes"
    assert report["pending_in_image"] == pending
    assert report["machine_backfills_pending"] == ["file_identity", "folder_file_counts"]


def test_the_one_time_passes_mode_fails_and_names_each_pending_pass(monkeypatch, capsys):
    url = "postgresql://album_haven_migrator_p_1@127.0.0.1:5432/album_haven_ci_p_1"

    class Connected:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr(image.psycopg, "connect", lambda *args, **kwargs: Connected())
    monkeypatch.setattr(image.loader, "validate_connected_identity", lambda connection, database_url: None)
    monkeypatch.setattr(image, "one_time_passes", lambda connection, rows: {
        "golden_image": "one-time-passes", "pending_in_image": ["grouping:carry"], "machine_backfills_pending": []})
    monkeypatch.setattr(image.sys, "argv", ["tool", "--mode=one-time-passes", f"--database-url={url}"])

    with pytest.raises(SystemExit, match="one-time passes pending in the image: grouping:carry"):
        image.main()
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["pending_in_image"] == ["grouping:carry"]

    monkeypatch.setattr(image, "one_time_passes", lambda connection, rows: {
        "golden_image": "one-time-passes", "pending_in_image": [], "machine_backfills_pending": ["file_identity"]})
    assert image.main() == 0


# The performance shards' shared library image (P9-CI-047).
_TABLE_GRANT = ("table", "library.local_albums", None, "SELECT", "album_haven_app_f_1", False)
_OWNER = ("table", "library.local_albums", None, "OWNER", "album_haven_migrator_f_1", False)
_PUBLIC_EXECUTE = ("routine", "library.path_key(text)", None, "EXECUTE", "PUBLIC", False)


def _render(statement):
    return statement.as_string(None)


def test_privilege_statements_name_each_object_kind_and_grantee():
    assert _render(image.privilege_statement("grant", _TABLE_GRANT)) == (
        'grant SELECT on table library.local_albums to "album_haven_app_f_1"')
    assert _render(image.privilege_statement("revoke", _PUBLIC_EXECUTE)) == (
        "revoke EXECUTE on routine library.path_key(text) from public")
    column = ("column", "library.cover_references", "kind", "UPDATE", "album_haven_app", True)
    assert _render(image.privilege_statement("grant", column)) == (
        'grant UPDATE ("kind") on table library.cover_references to "album_haven_app" with grant option')
    default = ("default r", "album_haven_migrator_f_1 in library", None, "SELECT", "album_haven_readonly", False)
    assert _render(image.privilege_statement("grant", default)) == (
        "alter default privileges for role album_haven_migrator_f_1 in schema library grant SELECT on tables "
        'to "album_haven_readonly"')
    for refused in (
        ("default r", "album_haven_migrator_f_1 in *", None, "SELECT", "album_haven_app", False),
        ("table", "library.local_albums", None, "SELECT; drop table x", "album_haven_app", False),
        ("database", "album_haven_ci_f_1", None, "CONNECT", "album_haven_app", False),
    ):
        with pytest.raises(ValueError):
            image.privilege_statement("grant", refused)


def test_replaying_privileges_revokes_restore_defaults_and_grants_the_migrated_ones():
    class Connection:
        def __init__(self):
            self.statements = []

        def transaction(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, statement, params=None):
            if isinstance(statement, str):
                # The restored database: owner kept, the function's default PUBLIC EXECUTE, no grants.
                return _Result([_OWNER, _PUBLIC_EXECUTE])
            self.statements.append(_render(statement))
            return _Result([])

    connection = Connection()
    expected = frozenset({_TABLE_GRANT, ("table", "library.local_albums", None, "OWNER", "someone_else", False)})
    assert image.replay_privileges(connection, expected) == {"revoked": 1, "granted": 1}
    # Revokes first, then grants; an owner is verified afterwards, never changed.
    assert connection.statements == [
        "revoke EXECUTE on routine library.path_key(text) from public",
        'grant SELECT on table library.local_albums to "album_haven_app_f_1"',
    ]


def test_pg_tools_use_the_pgpass_file_and_never_the_runners_global_password(monkeypatch):
    calls = []

    class _Completed:
        returncode = 0

    monkeypatch.setattr(image.subprocess, "run", lambda argv, **kwargs: calls.append(kwargs["env"]) or _Completed())
    monkeypatch.setenv("PGPASSWORD", "runner-global")
    monkeypatch.delenv("PGPASSFILE", raising=False)
    with pytest.raises(RuntimeError, match="PGPASSFILE"):
        image.run_pg_tool(["pg_dump"])
    monkeypatch.setenv("PGPASSFILE", "job.pgpass")
    image.run_pg_tool(["pg_dump"])
    assert calls[0]["PGPASSFILE"] == "job.pgpass" and "PGPASSWORD" not in calls[0]
    _Completed.returncode = 1
    with pytest.raises(RuntimeError, match="pg_dump failed with exit code 1"):
        image.run_pg_tool(["pg_dump"])


def test_the_restore_list_leaves_out_only_the_extension_and_the_library_schema_it_lives_in():
    lines = {
        "5; 2615 16390 SCHEMA - library album_haven_migrator_f_1": False,
        "6; 2615 16391 SCHEMA - library_archive album_haven_migrator_f_1": True,
        "4; 2615 16392 SCHEMA - app album_haven_migrator_f_1": True,
        "2; 3079 16385 EXTENSION - pg_trgm": False,
        "4493; 0 0 COMMENT - EXTENSION pg_trgm": False,
        "215; 1259 16400 TABLE library extension_notes album_haven_migrator_f_1": True,
        "; Archive created at 2026-12-21": True,
    }
    for line, kept in lines.items():
        assert (image._SKIPPED_DUMP_ENTRY.match(line) is None) is kept, line


def _write_library_image(root, *, key=KEY, migrations="c" * 64, inventory=None, kind="prepared"):
    inventory = inventory or {"library.local_albums": {"rows": 2, "checksum": "sum-2"}}
    for variant in image.LIBRARY_IMAGE_KINDS[kind]:
        (root / variant).mkdir(parents=True)
        (root / variant / "toc.dat").write_bytes(b"toc")
    manifest = {"version": 2, "kind": kind, "key": key, "migrationsSha256": migrations,
                "variants": {variant: {"inventory": inventory} for variant in image.LIBRARY_IMAGE_KINDS[kind]}}
    (root / image.LIBRARY_IMAGE_MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")


def _library_image_restore(monkeypatch, tmp_path, *, live=None, key=KEY, restored_privileges=None, media_root=None,
                           kind="prepared", manifest_key=KEY, server=None, real_keys=False, real_freeze=False):
    """restore_library_image on a recording fake: every catalog read is the migrated database's. With real_keys the
    checkout's keys come from image_key and library_image_key themselves; with real_freeze each variant is frozen
    into the given server's images."""
    _write_library_image(tmp_path / "image", key=manifest_key, kind=kind)
    pgbin = tmp_path / "bin"
    pgbin.mkdir()
    (pgbin / ("pg_restore.exe" if image.sys.platform == "win32" else "pg_restore")).write_bytes(b"")
    server = server or _FakeServer()
    calls = {"tools": [], "frozen": [], "frozen_keys": [], "settled": 0}
    privileges = frozenset({_OWNER, _TABLE_GRANT})
    reads = iter([privileges, restored_privileges or privileges] * 2)
    monkeypatch.setattr(image, "fixture_sha256", lambda root, profile: "d" * 64)
    if not real_keys:
        monkeypatch.setattr(image, "image_key", lambda **kwargs: key)
        monkeypatch.setattr(image, "library_image_key", lambda kind, **kwargs: key)
    monkeypatch.setattr(image, "migration_ledger_sha256", lambda connection: "c" * 64)
    monkeypatch.setattr(image, "object_privileges", lambda connection: next(reads))
    monkeypatch.setattr(image, "replay_privileges", lambda connection, expected: {"revoked": 0, "granted": 1})
    monkeypatch.setattr(image, "installed_extensions", lambda connection: (("pg_trgm", "library"),))
    monkeypatch.setattr(image, "live_inventory", lambda connection: live or {
        "library.local_albums": {"rows": 2, "checksum": "sum-2"}})
    monkeypatch.setattr(image.loader, "settle_database_maintenance",
                        lambda url, connect: calls.__setitem__("settled", calls["settled"] + 1))
    freeze = image.freeze_variant

    def freeze_variant(**kwargs):
        calls["frozen"].append(kwargs["variant"])
        calls["frozen_keys"].append(kwargs["key"])
        if real_freeze:
            freeze(**kwargs)

    monkeypatch.setattr(image, "freeze_variant", freeze_variant)
    # The image stores this runner's media root unless a test says otherwise (preloadedFixturePaths).
    stored = (tmp_path / "media").resolve(strict=False) if media_root is None else media_root
    monkeypatch.setattr(image, "stored_media_root", lambda connection: stored)
    # The live advance is proven on a real server (test_functional_golden_image_xids_postgres.py).
    monkeypatch.setattr(image, "advance_server_past_image_xids", lambda connection, variant: (
        calls.setdefault("advanced", []).append(variant) or {"xid_gap": 7, "xids_used": 8, "advance_ms": 1}))

    def run_tool(arguments):
        calls["tools"].append(arguments)
        listing = next((argument.split("=", 1)[1] for argument in arguments if argument.startswith("--file=")), None)
        if listing:
            Path(listing).write_text(
                "2; 3079 16385 EXTENSION - pg_trgm\n5; 2615 16390 SCHEMA - library m\n"
                "6; 1259 16400 TABLE library local_albums m\n", encoding="utf-8")
        use_list = next((argument.split("=", 1)[1] for argument in arguments if argument.startswith("--use-list=")), None)
        if use_list:
            calls["restore_list"] = Path(use_list).read_text(encoding="utf-8")

    result = None
    error = None
    try:
        result = image.restore_library_image(
            database_url=MIGRATOR_URL, cloner_url=CLONER_URL, dump_root=tmp_path / "image", pgbin=pgbin,
            fixture_root=tmp_path, profile="synthetic-large-library", variants=image.LIBRARY_IMAGE_KINDS[kind][-1:],
            kind=kind, connect=server.connect, run_tool=run_tool,
        )
    except RuntimeError as caught:
        error = caught
    return server, calls, result, error


def test_a_shard_restores_the_library_image_and_freezes_it_as_its_ready_image(monkeypatch, tmp_path):
    server, calls, result, error = _library_image_restore(monkeypatch, tmp_path)
    assert error is None
    # The restore moves this server past the image's stamped transaction ids and says by how much.
    assert calls["advanced"] == ["ready"]
    assert {key: result["variants"]["ready"][key] for key in ("xid_gap", "xids_used", "advance_ms")} == {
        "xid_gap": 7, "xids_used": 8, "advance_ms": 1}
    cloner = [text for url, text in server.statements if url == CLONER_URL]
    assert 'drop database "album_haven_ci_f_1"' in cloner
    assert 'create database "album_haven_ci_f_1" owner "album_haven_migrator_f_1" template template0' in cloner
    # The database grants and settings the migrated job database held come back from the maintenance login.
    assert cloner.index('grant CONNECT on database "album_haven_ci_f_1" to "album_haven_app_f_1"') > cloner.index(
        'create database "album_haven_ci_f_1" owner "album_haven_migrator_f_1" template template0')
    assert any("prepare_0083" in text or "create extension if not exists pg_trgm" in text
               for url, text in server.statements if url == MIGRATOR_URL)
    listing, restoring = calls["tools"]
    assert "--list" in listing
    assert {"--no-owner", "--no-privileges", "--exit-on-error", "--jobs=4"} <= set(restoring)
    assert calls["restore_list"] == "6; 1259 16400 TABLE library local_albums m\n"
    assert calls["settled"] == 1 and calls["frozen"] == ["ready"]
    assert result["key"] == KEY and set(result["variants"]["ready"]["phase_ms"]) == {
        "recreate-database", "prepare-extensions", "pg-restore", "reapply-privileges", "vacuum-analyze", "verify",
        "freeze"}


def test_a_library_image_of_another_fixture_migration_set_or_builder_is_refused_before_any_drop(monkeypatch, tmp_path):
    server, calls, _result, error = _library_image_restore(monkeypatch, tmp_path, key="e" * 64)
    assert "another fixture, migration set or preparation code" in str(error)
    assert not any("drop database" in text for _url, text in server.statements)
    assert calls["tools"] == [] and calls["frozen"] == []


@pytest.mark.parametrize(("case", "message"), [
    ("inventory", "the restored ready image differs from its dump inventory: library.local_albums"),
    ("privileges", "restored privileges or owners differ from the migrated database"),
])
def test_a_restored_library_image_that_differs_fails_the_shard_without_freezing(monkeypatch, tmp_path, case, message):
    changed = {"live": {"library.local_albums": {"rows": 3, "checksum": "sum-3"}}} if case == "inventory" else {
        "restored_privileges": frozenset({_OWNER})}
    _server, calls, _result, error = _library_image_restore(monkeypatch, tmp_path, **changed)
    assert message in str(error)
    assert calls["frozen"] == []


def test_a_restored_library_image_under_another_runners_media_root_fails_the_shard_without_freezing(monkeypatch, tmp_path):
    # Run 50980247423: an image built on the image job's runner stored that runner's random fixture folder, and
    # every app start from it rewrote every stored path until the start timed out. The restore refuses it instead.
    other = (tmp_path / "album-haven-fixtures-0123456789abcdef" / "media").resolve(strict=False)
    _server, calls, _result, error = _library_image_restore(monkeypatch, tmp_path, media_root=other)
    assert f"stores its media under {other}, not this runner's {(tmp_path / 'media').resolve(strict=False)}" in str(error)
    assert calls["frozen"] == []


def test_the_stored_media_root_is_the_root_above_a_tracks_relative_path(tmp_path):
    from tests.e2e.support.preloadedFixturePaths import stored_media_root

    root = (tmp_path / "album-haven-fixtures-production-calibration" / "media").resolve(strict=False)

    class Connection:
        def __init__(self, row):
            self.row = row

        def execute(self, statement):
            assert "from library.local_track_files" in statement
            return self

        def fetchone(self):
            return self.row

    assert stored_media_root(Connection((str(root / "Artist" / "Album" / "01.mp3"), "Artist/Album/01.mp3"))) == root
    assert stored_media_root(Connection(None)) is None
    with pytest.raises(RuntimeError, match="invalid relative media path"):
        stored_media_root(Connection((str(root / "x.mp3"), "../x.mp3")))


@pytest.mark.parametrize("variants", [(), ("ready", "deploy"), ("ready", "ready"), ("missing", "ready")])
def test_library_image_restores_take_dumped_variants_ending_with_ready(tmp_path, variants):
    with pytest.raises(ValueError, match="ending with ready"):
        image.restore_library_image(
            database_url=MIGRATOR_URL, cloner_url=CLONER_URL, dump_root=tmp_path, pgbin=tmp_path,
            fixture_root=tmp_path, profile="synthetic-large-library", variants=variants,
        )


def test_a_library_image_manifest_must_hold_both_variants_with_their_dumps_and_inventories(tmp_path):
    _write_library_image(tmp_path)
    assert image.read_library_image_manifest(tmp_path)["key"] == KEY
    (tmp_path / "deploy" / "toc.dat").unlink()
    with pytest.raises(ValueError, match="variant deploy has no dump"):
        image.read_library_image_manifest(tmp_path)


def test_the_image_job_dumps_ready_then_deploy_with_their_inventories(monkeypatch, tmp_path):
    pgbin = tmp_path / "bin"
    pgbin.mkdir()
    (pgbin / ("pg_dump.exe" if image.sys.platform == "win32" else "pg_dump")).write_bytes(b"")
    server = _FakeServer(identity=(KEY, "ready"))
    restored = []

    def restore(**kwargs):
        restored.append(kwargs["variant"])
        server.identity = (KEY, kwargs["variant"])
        server.live = {"library.local_albums": 1}

    monkeypatch.setattr(image, "restore", restore)
    tools = []
    output = tmp_path / "image"
    monkeypatch.setattr(image, "fixture_sha256", lambda root, profile: "d" * 64)
    monkeypatch.setattr(image, "library_image_key", lambda kind, **kwargs: KEY)
    result = image.dump_library_image(
        database_url=MIGRATOR_URL, cloner_url=CLONER_URL, output=output, pgbin=pgbin, expected_key=KEY,
        fixture_root=tmp_path, profile="synthetic-large-library", connect=server.connect, run_tool=tools.append,
    )
    assert restored == ["deploy"]
    assert [next(a for a in argv if a.startswith("--file=")) for argv in tools] == [
        f"--file={output / 'ready'}", f"--file={output / 'deploy'}"]
    assert {"--format=directory", "--jobs=4", "--compress=1", "--no-owner", "--no-privileges",
            "--exclude-schema=ci_golden_image"} <= set(tools[0])
    manifest = json.loads((output / image.LIBRARY_IMAGE_MANIFEST).read_text(encoding="utf-8"))
    assert manifest["key"] == KEY and manifest["version"] == 2 and manifest["kind"] == "prepared"
    assert manifest["variants"]["ready"]["inventory"] == {"library.local_albums": {"rows": 2, "checksum": "sum-2"}}
    assert manifest["variants"]["deploy"]["inventory"] == {"library.local_albums": {"rows": 1, "checksum": "sum-1"}}
    assert result["rows"] == {"ready": 2, "deploy": 1}
    with pytest.raises(RuntimeError, match="not empty"):
        image.dump_library_image(
            database_url=MIGRATOR_URL, cloner_url=CLONER_URL, output=output, pgbin=pgbin, expected_key=KEY,
            fixture_root=tmp_path, profile="synthetic-large-library", connect=server.connect, run_tool=tools.append,
        )


@pytest.mark.parametrize("variants", [(), ("ready",), ("missing", "missing"), ("deploy", "missing")])
def test_a_raw_library_image_restores_only_its_missing_variant(tmp_path, variants):
    with pytest.raises(ValueError, match="raw library image restores take distinct variants of .* ending with missing"):
        image.restore_library_image(
            database_url=MIGRATOR_URL, cloner_url=CLONER_URL, dump_root=tmp_path, pgbin=tmp_path,
            fixture_root=tmp_path, profile="synthetic-large-library", variants=variants, kind="raw",
        )


def test_a_library_image_is_read_only_as_the_kind_it_was_dumped_as(tmp_path):
    raw, prepared = tmp_path / "raw", tmp_path / "prepared"
    _write_library_image(raw, kind="raw")
    _write_library_image(prepared)
    assert set(image.read_library_image_manifest(raw, "raw")["variants"]) == {"missing"}
    with pytest.raises(ValueError, match="is not a prepared image"):
        image.read_library_image_manifest(raw)
    with pytest.raises(ValueError, match="is not a raw image"):
        image.read_library_image_manifest(prepared, "raw")


def test_the_image_job_dumps_the_raw_image_from_its_missing_image_under_its_app_free_key(monkeypatch, tmp_path):
    _app_root(monkeypatch, tmp_path)
    monkeypatch.setattr(image, "fixture_sha256", lambda root, profile: "d" * 64)
    pgbin = tmp_path / "bin"
    pgbin.mkdir()
    (pgbin / ("pg_dump.exe" if image.sys.platform == "win32" else "pg_dump")).write_bytes(b"")
    server = _FakeServer(identity=(KEY, "deploy"))
    restored = []

    def restore(**kwargs):
        restored.append(kwargs["variant"])
        server.identity = (KEY, kwargs["variant"])

    monkeypatch.setattr(image, "restore", restore)
    tools = []
    output = tmp_path / "raw"
    result = image.dump_library_image(
        database_url=MIGRATOR_URL, cloner_url=CLONER_URL, output=output, pgbin=pgbin, expected_key=KEY,
        fixture_root=tmp_path, profile="synthetic-large-library", kind="raw", connect=server.connect,
        run_tool=tools.append,
    )
    assert restored == ["missing"]
    assert [next(a for a in argv if a.startswith("--file=")) for argv in tools] == [f"--file={output / 'missing'}"]
    manifest = json.loads((output / image.LIBRARY_IMAGE_MANIFEST).read_text(encoding="utf-8"))
    assert manifest["kind"] == "raw" and set(manifest["variants"]) == {"missing"}
    # The job database holds the checkout's key (KEY); the dump is stored under the raw image's own key.
    raw_key = image.library_image_key("raw", fixture_sha256="d" * 64, migrations_sha256=image.migration_ledger_sha256(
        _FakeConnection(server, MIGRATOR_URL)), profile="synthetic-large-library")
    assert manifest["key"] == raw_key == result["key"] != KEY
    assert result["kind"] == "raw"


def test_build_from_a_restored_raw_image_prepares_it_without_freezing_missing_again(tmp_path, monkeypatch):
    server = _FakeServer(identity=(KEY, "missing"))
    monkeypatch.setattr(image, "fixture_sha256", lambda root, profile: "d" * 64)
    monkeypatch.setattr(image, "image_key", lambda **_kwargs: KEY)
    prepared = []
    result = image.build(
        database_url=MIGRATOR_URL, cloner_url=CLONER_URL, fixture_root=tmp_path,
        profile="synthetic-large-library", with_deploy=True, connect=server.connect, from_library_image=True,
        prepare_relation_projection=lambda url: prepared.append("ready"),
        prepare_deploy_state=lambda url: prepared.append("deploy"),
    )
    texts = [text for _, text in server.statements]
    assert prepared == ["deploy", "ready"]
    assert not any('"album_haven_ci_f_1_img_missing" template' in text for text in texts)
    assert all(any(f'"album_haven_ci_f_1_img_{variant}" template' in text for text in texts) for variant in ("deploy", "ready"))
    assert set(result["phase_ms"]) == {
        "restored-missing", "prepare-deploy-state", "freeze-deploy", "prepare-ready-projections", "freeze-ready",
    }


@pytest.mark.parametrize("identity", [("c" * 64, "missing"), (KEY, "ready")])
def test_build_from_a_raw_image_refuses_a_database_that_does_not_hold_it(tmp_path, monkeypatch, identity):
    server = _FakeServer(identity=identity)
    monkeypatch.setattr(image, "fixture_sha256", lambda root, profile: "d" * 64)
    monkeypatch.setattr(image, "image_key", lambda **_kwargs: KEY)
    with pytest.raises(RuntimeError, match="does not hold this checkout's restored raw library image"):
        image.build(
            database_url=MIGRATOR_URL, cloner_url=CLONER_URL, fixture_root=tmp_path,
            profile="synthetic-large-library", connect=server.connect, from_library_image=True,
            prepare_relation_projection=lambda url: None,
        )


def _app_root(monkeypatch, tmp_path):
    app = tmp_path / "music_app"
    app.mkdir()
    (app / "index.py").write_text("VERSION = 1\n", encoding="utf-8")
    monkeypatch.setattr(image, "APP_ROOT", app)
    return app / "index.py"


def test_the_raw_library_image_key_leaves_out_the_app_code_and_the_prepared_one_keeps_it(monkeypatch, tmp_path):
    # Loading the raw image runs only SQL, so its cache key leaves music_app out; its key must too, or every app
    # change fails a raw cache hit's restore (run 51384142381). A prepared image was built by the app's own code.
    code = _app_root(monkeypatch, tmp_path)
    keys = {"fixture_sha256": "1" * 64, "migrations_sha256": "2" * 64, "profile": "synthetic-large-library"}
    raw, prepared, checkout = (image.library_image_key("raw", **keys), image.library_image_key("prepared", **keys),
                               image.image_key(**keys))
    assert prepared == checkout != raw
    code.write_text("VERSION = 2\n", encoding="utf-8")
    assert image.library_image_key("raw", **keys) == raw
    assert image.library_image_key("prepared", **keys) != prepared and image.image_key(**keys) != checkout
    assert image.library_image_key("raw", **{**keys, "fixture_sha256": "3" * 64}) != raw
    assert image.library_image_key("raw", **{**keys, "migrations_sha256": "4" * 64}) != raw
    assert image.library_image_key("raw", **{**keys, "profile": image.FUNCTIONAL_PROFILE}) != raw
    with pytest.raises(ValueError, match="unknown library image kind"):
        image.library_image_key("started", **keys)


class _ImageServer(_FakeServer):
    """A fake whose job database and image databases each carry the identity last written or cloned into them,
    so freeze, restore and verify read what an earlier step froze."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.images: dict[str, tuple[str, str]] = {}

    def connect(self, url, autocommit=False):
        return _ImageConnection(self, url)


class _ImageConnection(_FakeConnection):
    _CLONE = re.compile(r'^create database "([^"]+)" template "([^"]+)"')

    def execute(self, statement, params=None):
        text = statement if isinstance(statement, str) else statement.as_string(None)
        job = "album_haven_ci_f_1"
        if "insert into" in text and "identity" in text:
            self.server.identity = tuple(params[:2])
        clone = self._CLONE.match(text)
        if clone:
            target, source = clone.groups()
            identity = self.server.identity if source == job else self.server.images[source]
            if target == job:
                self.server.identity = identity
            else:
                self.server.images[target] = identity
        return super().execute(statement, params)


def _prepared_build(server, tmp_path, **kwargs):
    return image.build(
        database_url=MIGRATOR_URL, cloner_url=CLONER_URL, fixture_root=tmp_path, profile="synthetic-large-library",
        with_deploy=True, connect=server.connect, prepare_relation_projection=lambda url: None,
        prepare_deploy_state=lambda url: None, **kwargs,
    )


def _restore_and_verify(server, variant, key):
    image.restore(database_url=MIGRATOR_URL, cloner_url=CLONER_URL, variant=variant, expected_key=key,
                  connect=server.connect)
    return image.verify(database_url=MIGRATOR_URL, expected_key=key, connect=server.connect)


def test_a_functional_build_restores_and_verifies_missing_with_the_key_it_returned(monkeypatch, tmp_path):
    # validate-functional-shards.cjs, run-performance-playwright.cjs and run-performance-shard.ps1 restore every
    # variant, missing included, with the one key the build returned.
    _app_root(monkeypatch, tmp_path)
    monkeypatch.setattr(image, "fixture_sha256", lambda root, profile: "d" * 64)
    server = _ImageServer(identity=("0" * 64, "none"))
    built = _prepared_build(server, tmp_path)
    for variant in ("missing", "deploy", "ready"):
        assert _restore_and_verify(server, variant, built["key"])["variant"] == variant


def test_a_raw_library_image_restores_across_an_app_change_and_the_shard_builds_and_restores_from_it(
        monkeypatch, tmp_path):
    code = _app_root(monkeypatch, tmp_path)
    monkeypatch.setattr(image, "fixture_sha256", lambda root, profile: "d" * 64)
    monkeypatch.setattr(image, "migration_ledger_sha256", lambda connection: "c" * 64)
    keys = {"fixture_sha256": "d" * 64, "migrations_sha256": "c" * 64, "profile": "synthetic-large-library"}
    dumped_under = image.library_image_key("raw", **keys)
    code.write_text("VERSION = 2\n", encoding="utf-8")
    server = _ImageServer(identity=("0" * 64, "none"))
    _server, calls, restored, error = _library_image_restore(
        monkeypatch, tmp_path, kind="raw", manifest_key=dumped_under, server=server, real_keys=True,
        real_freeze=True)
    assert error is None
    # The restored missing image carries this checkout's key, the one build, restore and verify read.
    checkout = image.image_key(**keys)
    assert calls["frozen_keys"] == [checkout] and restored["key"] == checkout
    assert image.verify(database_url=MIGRATOR_URL, expected_key=restored["key"], connect=server.connect)["variant"] == (
        "missing")
    built = _prepared_build(server, tmp_path, from_library_image=True)
    assert built["key"] == checkout
    for variant in ("ready", "missing", "deploy"):
        assert _restore_and_verify(server, variant, built["key"])["variant"] == variant


def test_a_prepared_library_image_from_before_an_app_change_is_refused(monkeypatch, tmp_path):
    code = _app_root(monkeypatch, tmp_path)
    monkeypatch.setattr(image, "fixture_sha256", lambda root, profile: "d" * 64)
    monkeypatch.setattr(image, "migration_ledger_sha256", lambda connection: "c" * 64)
    keys = {"fixture_sha256": "d" * 64, "migrations_sha256": "c" * 64, "profile": "synthetic-large-library"}
    dumped_under = image.library_image_key("prepared", **keys)
    code.write_text("VERSION = 2\n", encoding="utf-8")
    server, calls, _result, error = _library_image_restore(
        monkeypatch, tmp_path, manifest_key=dumped_under, real_keys=True)
    assert "another fixture, migration set or preparation code" in str(error)
    assert not any("drop database" in text for _url, text in server.statements) and calls["frozen"] == []


class _XidConnection:
    """Answers require_server_past_image_xids: one journal column, this server's transaction, and whether a row is
    at or past it."""

    def __init__(self, current, stamped):
        self.current, self.stamped, self.statements = current, stamped, []

    def execute(self, statement, params=None):
        text = statement if isinstance(statement, str) else statement.as_string(None)
        self.statements.append((text, params))
        if "pg_attribute" in text:
            return _Result([("library", "problematic_index_dirty_albums", "marked_xid")])
        if "pg_current_xact_id" in text:
            return _Result([(self.current,)])
        return _Result([(any(xid >= int(params[0]) for xid in self.stamped),)])


@pytest.mark.parametrize(("current", "stamped", "refused"), [(2000, [1213], False), (1213, [1213], True), (900, [1213], True), (900, [], False)])
def test_a_restored_image_must_carry_only_transaction_ids_this_server_has_passed(current, stamped, refused):
    connection = _XidConnection(current, stamped)
    if refused:
        with pytest.raises(RuntimeError, match=r"library\.problematic_index_dirty_albums\.marked_xid; its journal rows would never drain"):
            image.require_server_past_image_xids(connection, "missing")
    else:
        image.require_server_past_image_xids(connection, "missing")
    assert connection.statements[0][1] == (image.IMAGE_SCHEMA,)
