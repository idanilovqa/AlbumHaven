from __future__ import annotations

import datetime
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
        (("completed", True, 0), True),
        (("running", True, 0), False),
        ((None, True, 0), False),  # not started yet: no state row, so not done
        (("completed", False, 0), False),
    ],
)
def test_backfills_reads_persisted_completion_so_a_backfill_not_started_is_not_done(row, complete):
    class Connection:
        def execute(self, query, params=None):
            assert "library.file_identity_backfill_state" in query
            assert "library.local_folder_file_count_backfills" in query
            assert "scan_cache_stale" in query
            return type("Result", (), {"fetchone": lambda _self: row})()

    report = image.backfills(Connection())
    assert report == {
        "golden_image": "backfills", "complete": complete, "file_identity": row[0],
        "folder_file_counts": row[1], "missing_track_files": row[2],
    }
