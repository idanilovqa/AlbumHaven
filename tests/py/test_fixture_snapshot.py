"""The Phase 7 harness's cheap reset (P9-CI-057): state one test leaves in the database, on disk or in the
app's memory never reaches the next test."""
from __future__ import annotations

from http.client import HTTPConnection
import importlib
from pathlib import Path
import threading
from time import monotonic

import pytest
from psycopg import sql

from tests.e2e.support import isolatedPostgres
from tests.py.test_auth_locking_live import auth_lock_inventory  # noqa: F401

SUPPORT = Path(__file__).resolve().parents[1] / "e2e" / "support"


@pytest.fixture
def snapshots(monkeypatch):
    monkeypatch.syspath_prepend(str(SUPPORT))
    return importlib.import_module("fixtureSnapshot")


def _everything(setup_url):
    """Every row of every application table and every sequence position, read independently of the snapshot."""
    schemas = list(isolatedPostgres._APPLICATION_SCHEMAS)
    with isolatedPostgres._connect(setup_url) as connection:
        tables = connection.execute(
            "select schemaname, tablename from pg_catalog.pg_tables where schemaname = any(%s)", (schemas,)).fetchall()
        state = {
            tuple(table.values()): sorted(row["value"] for row in connection.execute(
                sql.SQL("select t::text as value from {} t").format(sql.Identifier(*table.values()))).fetchall())
            for table in tables
        }
        state["sequences"] = sorted(tuple(row.values()) for row in connection.execute(
            "select schemaname, sequencename, last_value from pg_catalog.pg_sequences where schemaname = any(%s)",
            (schemas,)).fetchall())
    return state


@pytest.fixture
def seeded(auth_lock_inventory, snapshots):  # noqa: F811
    fixture = auth_lock_inventory
    snapshot = snapshots.DatabaseSnapshot(fixture.setup_url)
    try:
        snapshot.capture()
        yield fixture, snapshot
    finally:
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute(f"drop schema if exists {snapshots.SNAPSHOT_SCHEMA} cascade")


def _contaminate(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # Changed: rows many others reference. Removed: a seeded account with its membership. Added: an account.
        connection.execute("update app.accounts set is_active = false, disabled_at = now(), "
                           "disabled_reason = 'left behind' where id = %s", (fixture.owner_id,))
        connection.execute("update library.libraries set name = 'Left behind' where id = %s", (fixture.library_id,))
        connection.execute("delete from library.library_memberships where account_id = %s", (fixture.target_id,))
        connection.execute("delete from app.accounts where id = %s", (fixture.target_id,))
        connection.execute("""insert into app.accounts (display_name, account_kind, username_display,
            username_normalized, contact_email, contact_email_normalized) values
            ('Left', 'managed_user', 'left', 'left', 'left@example.test', 'left@example.test')""")
        # Kept by a migration, so emptying the owned tables would leave it changed.
        connection.execute("update app.generated_preview_storage set revision = 41")


def test_live_restore_removes_everything_a_test_left_and_a_second_one_writes_nothing(seeded):
    fixture, snapshot = seeded
    before = _everything(fixture.setup_url)
    _contaminate(fixture)
    assert _everything(fixture.setup_url) != before

    assert snapshot.restore() >= 4

    assert _everything(fixture.setup_url) == before
    assert snapshot.restore() == 0


def test_live_restore_refuses_a_database_it_cannot_prove_equal(seeded, snapshots):
    fixture, snapshot = seeded
    accounts = next(table["oid"] for table in snapshot._tables if table["table_name"] == "accounts")
    snapshot._checksums[accounts] = "0:0"

    with pytest.raises(snapshots.SnapshotMismatch, match="^app.accounts still differed after 3 passes$"):
        snapshot.restore()


def test_live_restore_names_the_table_whose_repair_the_database_refused(seeded, snapshots, monkeypatch):
    fixture, snapshot = seeded
    _contaminate(fixture)
    insert = snapshots._insert_missing_rows

    def refuse_memberships(connection, table):
        if table["table_name"] == "library_memberships":
            connection.execute("select 1 / 0")
        insert(connection, table)

    monkeypatch.setattr(snapshots, "_insert_missing_rows", refuse_memberships)
    with pytest.raises(snapshots.SnapshotMismatch, match="^library.library_memberships failed with DivisionByZero$"):
        snapshot.restore()


def test_every_fallback_is_counted_in_the_log_and_the_job_summary(tmp_path, snapshots, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    report = snapshots.ResetReport()

    report.restored()
    assert not summary.exists() and capsys.readouterr().out == "", "a restored fixture reports nothing"
    report.reseeded("app.accounts still differed after 3 passes")
    report.restored()
    report.reseeded("library.library_memberships failed with ForeignKeyViolation")

    lines = [
        "Fixture reset fallback 1 (reset 2): seeded from scratch because app.accounts still differed after 3 passes",
        "Fixture reset fallback 2 (reset 4): seeded from scratch because "
        "library.library_memberships failed with ForeignKeyViolation",
    ]
    assert capsys.readouterr().out.splitlines() == lines
    assert summary.read_text(encoding="utf-8").splitlines() == [f"- {line}" for line in lines]


def test_files_a_test_added_changed_or_removed_are_put_back(tmp_path, snapshots):
    media = tmp_path / "media"
    (media / "Album").mkdir(parents=True)
    for name in ("kept.mp3", "changed.mp3", "removed.mp3"):
        (media / "Album" / name).write_bytes(name.encode())
    snapshot = snapshots.FileSnapshot(media, tmp_path / "copy")
    snapshot.capture()
    before = snapshots._stamps(media)

    (media / "Album" / "changed.mp3").write_bytes(b"other bytes")
    (media / "Album" / "removed.mp3").unlink()
    (media / "New").mkdir()
    (media / "New" / "cover.jpg").write_bytes(b"left behind")

    assert snapshot.restore() == 3
    assert snapshots._stamps(media) == before
    assert (media / "Album" / "changed.mp3").read_bytes() == b"changed.mp3"
    assert snapshot.restore() == 0


# Stands in for the app: reports its process and a value held only in memory, and serves when told to.
STUB_APP = """
import os, pathlib, sys, time
log = pathlib.Path(os.environ["STUB_LOG"])
served_before = 0
def note(event):
    with log.open("a") as out: out.write(f"{event} {os.getpid()} {served_before}\\n")
note("preloaded")
ready = sys.stdin.readline().strip()
if ready:
    note("serving")
    served_before += 1
    pathlib.Path(ready).touch()
    time.sleep(60)
else:
    note("discarded")
"""


def test_every_reset_serves_from_a_new_process_that_waits_for_the_restored_fixture(tmp_path, monkeypatch, snapshots):
    launcher = importlib.import_module("phase7AuthApp")
    stub, log = tmp_path / "stub.py", tmp_path / "log.txt"
    stub.write_text(STUB_APP)
    monkeypatch.setattr(launcher, "__file__", str(stub))
    monkeypatch.setenv("STUB_LOG", str(log))
    events = lambda: [line.split() for line in log.read_text().splitlines()]  # noqa: E731
    app = launcher._ServedApp(0, "stub", prepare=False)
    try:
        app.start()
        first = events()[-1]
        app.preload()
        assert app.serving(), "a preloaded successor leaves the served app alone"
        assert app.stop()
        while len(events()) < 3:
            launcher.threading.Event().wait(0.02)
        assert events()[-1][0] == "preloaded", "the successor waits: nothing serves while the fixture is restored"
        app.start()
        second = events()[-1]
        assert [first[0], second[0]] == ["serving", "serving"]
        assert first[1] != second[1] and second[2] == "0", "no state in the first process's memory survives"
        app.preload()
        app.discard_preloaded()
        assert events()[-1][0] == "discarded" and app.serving()
    finally:
        app.discard_preloaded()
        if app.process is not None:
            app.process.kill()
            app.process.wait()


@pytest.fixture
def reset_server(snapshots):
    """The harness's real control server; the test supplies what one reset does."""
    launcher = importlib.import_module("phase7AuthApp")
    state = launcher.CaptureState()
    server = launcher._ControlServer(("127.0.0.1", 0), state)
    launcher._start_thread(server, "reset-test-control")
    try:
        yield launcher, state, server
    finally:
        server.shutdown()
        server.server_close()


def _request_reset(server):
    connection = HTTPConnection(*server.server_address, timeout=30)
    connection.request("POST", "/reset", body=b"")
    return connection


def _status(connection):
    try:
        return connection.getresponse().status
    finally:
        connection.close()


def _wait_until(condition):
    deadline = monotonic() + 10
    while not condition():
        assert monotonic() < deadline, "the expected state never came"
        threading.Event().wait(0.01)


def _requests_accepted(server, count):
    return lambda: server._pending_requests == count


def test_a_second_reset_waits_for_the_first(reset_server):
    _, state, server = reset_server
    release, events = threading.Event(), []

    def reset():
        events.append("start")
        assert release.wait(10)
        events.append("end")

    state.reset_fixture = reset
    first = _request_reset(server)
    _wait_until(lambda: events == ["start"])
    second = _request_reset(server)
    _wait_until(_requests_accepted(server, 2))
    threading.Event().wait(0.2)
    assert events == ["start"], "the second reset must not run beside the first"

    release.set()
    assert [_status(first), _status(second)] == [200, 200]
    assert events == ["start", "end", "start", "end"]


def test_a_waiting_reset_whose_client_has_gone_does_not_run(reset_server):
    _, state, server = reset_server
    release, resets = threading.Event(), []

    def reset():
        resets.append("run")
        assert release.wait(10)

    state.reset_fixture = reset
    first = _request_reset(server)
    _wait_until(lambda: resets == ["run"])
    gone = _request_reset(server)
    _wait_until(_requests_accepted(server, 2))
    gone.close()
    threading.Event().wait(0.1)

    release.set()
    assert _status(first) == 200
    _wait_until(_requests_accepted(server, 0))
    assert resets == ["run"]
    assert _status(_request_reset(server)) == 200, "the next client's reset still runs"
    assert resets == ["run", "run"]


def test_a_failed_reset_leaves_the_waiting_one_a_clean_start(tmp_path, monkeypatch, reset_server):
    launcher, state, server = reset_server
    stub, log = tmp_path / "stub.py", tmp_path / "log.txt"
    stub.write_text(STUB_APP)
    monkeypatch.setattr(launcher, "__file__", str(stub))
    monkeypatch.setenv("STUB_LOG", str(log))
    events = lambda kind: [line.split()[1] for line in log.read_text().splitlines() if line.startswith(kind)]  # noqa: E731
    app = launcher._ServedApp(0, "stub", prepare=False)
    restoring, release, restores = threading.Event(), threading.Event(), []

    def restore():
        restores.append("run")
        if len(restores) == 1:
            restoring.set()
            assert release.wait(10)
            raise RuntimeError("the first restore broke")
        assert events("discarded") == events("preloaded")[1:2], "the failed reset's own next process has ended"
        return "restored"

    state.reset_fixture = lambda: launcher._reset_served_fixture([app], restore, state.reset_in_progress)
    try:
        app.start()
        first = _request_reset(server)
        assert restoring.wait(10)
        second = _request_reset(server)
        _wait_until(_requests_accepted(server, 2))
        release.set()

        assert _status(first) == 500
        assert _status(second) == 200
        assert restores == ["run", "run"]
        assert app.serving() and app.preloaded is None and not state.reset_in_progress.is_set()
        assert len(set(events("serving"))) == 2, "the second reset serves from a new process"
    finally:
        app.discard_preloaded()
        if app.process is not None:
            app.process.kill()
            app.process.wait()


def test_the_harness_does_not_expect_an_app_between_a_failed_reset_and_the_next(snapshots):
    launcher = importlib.import_module("phase7AuthApp")
    in_progress = threading.Event()

    def broken():
        raise RuntimeError("the restore broke")

    with pytest.raises(RuntimeError, match="the restore broke"):
        launcher._reset_served_fixture([], broken, in_progress)
    assert in_progress.is_set(), "otherwise the harness ends itself before the waiting reset can start an app"
    launcher._reset_served_fixture([], lambda: "restored", in_progress)
    assert not in_progress.is_set()
