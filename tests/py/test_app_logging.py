from __future__ import annotations

import asyncio
import io
import linecache
import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
import re
import sys
import tokenize
from types import SimpleNamespace

import pytest

from music_app.services import app_logging, log_history


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_configure_app_logging_is_console_only_and_creates_no_log_directory(tmp_path):
    app = SimpleNamespace(
        config={"DATA_DIR": tmp_path},
        logger=logging.getLogger("tests.app_logging.console_only"),
    )
    root_logger = logging.getLogger()
    original_handlers = list(root_logger.handlers)
    root_logger.handlers = []

    try:
        app_logging.configure_app_logging(app)

        assert len(root_logger.handlers) == 1
        assert isinstance(root_logger.handlers[0], logging.StreamHandler)
        assert not isinstance(root_logger.handlers[0], TimedRotatingFileHandler)
        assert not any(hasattr(handler, "baseFilename") for handler in root_logger.handlers)
        assert not (tmp_path / "logs").exists()
        assert app.logger.propagate is True
    finally:
        for handler in root_logger.handlers:
            if handler not in original_handlers:
                handler.close()
        root_logger.handlers = original_handlers


@pytest.fixture
def app_log():
    """What the app's own logging setup writes for the loggers `asyncio` and `tests.app_log`; the process gets its
    logging back afterwards."""
    root_logger = logging.getLogger()
    asyncio_logger = logging.getLogger("asyncio")
    before = (root_logger.level, list(root_logger.handlers), list(asyncio_logger.filters), logging.getLogRecordFactory())
    written = io.StringIO()
    handler = logging.StreamHandler(written)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root_logger.handlers = [handler]
    asyncio_logger.filters = []
    try:
        app_logging.configure_app_logging(SimpleNamespace(config={}, logger=logging.getLogger("tests.app_log.app")))
        yield written
    finally:
        root_logger.setLevel(before[0])
        root_logger.handlers = before[1]
        asyncio_logger.filters = before[2]
        logging.setLogRecordFactory(before[3])


@pytest.fixture
def source_reads(monkeypatch):
    """The source files read for their lines, none of them cached yet."""
    reads = []
    real_open = tokenize.open
    monkeypatch.setattr(tokenize, "open", lambda name: reads.append(name) or real_open(name))
    linecache.clearcache()
    return reads


def _fail_with_a_cause():
    try:
        raise KeyError("the cause")
    except KeyError as error:
        raise RuntimeError("the failure") from error


def test_a_callback_that_fails_on_the_event_loop_is_logged_without_reading_source(app_log, source_reads):
    """asyncio logs a failed callback on the loop itself. On a cold disk, reading the source files for its traceback
    held every request for 2.2 seconds."""
    async def run():
        asyncio.get_running_loop().call_soon(_fail_with_a_cause)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(run())

    text = app_log.getvalue()
    assert source_reads == []
    assert "ERROR asyncio: Exception in callback _fail_with_a_cause()" in text
    assert text.count("Traceback (most recent call last):") == 2
    assert re.search(r'File ".*test_app_logging\.py", line \d+, in _fail_with_a_cause\n', text)
    assert "KeyError: 'the cause'" in text and "RuntimeError: the failure" in text
    assert "direct cause of the following exception" in text
    assert 'raise RuntimeError("the failure")' not in text


@pytest.mark.skipif(sys.version_info < (3, 11), reason="exception groups are new in Python 3.11")
def test_an_exception_group_logged_on_the_event_loop_reads_no_source(app_log, source_reads):
    async def run():
        try:
            try:
                _fail_with_a_cause()
            except RuntimeError as error:
                raise ExceptionGroup("several", [error])  # noqa: F821
        except Exception:
            logging.getLogger("tests.app_log").exception("The group failed.")

    asyncio.run(run())

    assert source_reads == []
    assert "The group failed." in app_log.getvalue() and "KeyError: 'the cause'" in app_log.getvalue()


def test_an_error_logged_off_the_event_loop_keeps_its_source_lines(app_log):
    try:
        _fail_with_a_cause()
    except RuntimeError:
        logging.getLogger("tests.app_log").exception("It failed.")

    assert 'raise RuntimeError("the failure") from error' in app_log.getvalue()


def test_a_record_without_an_error_is_logged_on_the_event_loop_as_before(app_log):
    async def run():
        logging.getLogger("tests.app_log").error("No error is being handled.", exc_info=True)

    asyncio.run(run())

    assert app_log.getvalue() == "ERROR tests.app_log: No error is being handled.\nNoneType: None\n"


def _connection_lost(error, message="Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)"):
    logging.getLogger("asyncio").error(message, exc_info=(type(error), error, None))


def test_the_apps_logging_drops_only_a_browsers_closed_connection(app_log):
    """Windows' Proactor loop logs an error when a browser resets a connection the server is closing."""
    app_logging.configure_app_logging(SimpleNamespace(config={}, logger=logging.getLogger("tests.app_log.app")))
    assert len(logging.getLogger("asyncio").filters) == 1
    reset = ConnectionResetError(10054, "connection reset")
    reset.winerror = 10054
    other_reset = ConnectionResetError(10053, "connection aborted")
    other_reset.winerror = 10053

    _connection_lost(reset)
    assert app_log.getvalue() == ""

    _connection_lost(reset, "Exception in callback another_callback()")
    _connection_lost(other_reset)
    _connection_lost(RuntimeError("failed"))
    assert app_log.getvalue().count("ERROR asyncio: ") == 3


@pytest.mark.parametrize(
    "history_error",
    [
        PermissionError("history database unavailable password=hunter2"),
        RuntimeError("history serializer failed token=secret-token"),
    ],
    ids=["permission-error", "unexpected-error"],
)
def test_log_app_event_keeps_primary_event_when_scoped_history_append_fails(
    monkeypatch,
    caplog,
    history_error,
):
    logger = logging.getLogger("tests.app_logging.transient_feed_failure")
    config = {
        "DATABASE_URL": "postgresql://album_haven:do-not-leak@example.test/album_haven",
    }

    def fail_transient_feed_append(_config, _payload, *, scope):
        assert scope.library_id == 9
        raise history_error

    monkeypatch.setattr(app_logging, "append_log_history", fail_transient_feed_append)

    with caplog.at_level(logging.INFO):
        app_logging.log_app_event(
            config,
            logger,
            "Library indexing failed",
            level="error",
            history=True,
            history_scope=log_history.HistoryScope(library_id=9),
            scan_id="scan-14",
        )

    primary_records = [
        record
        for record in caplog.records
        if record.name == logger.name and record.levelno == logging.ERROR
    ]
    assert len(primary_records) == 1
    assert primary_records[0].getMessage() == (
        '{"action": "Library indexing failed", "scan_id": "scan-14"}'
    )

    warning_records = [
        record
        for record in caplog.records
        if record.name == app_logging.__name__ and record.levelno == logging.WARNING
    ]
    assert len(warning_records) == 1
    warning_message = warning_records[0].getMessage()
    assert "log history" in warning_message.lower()
    assert "Library indexing failed" in warning_message
    assert type(history_error).__name__ in warning_message
    assert config["DATABASE_URL"] not in warning_message
    assert "do-not-leak" not in warning_message
    assert "hunter2" not in warning_message
    assert "secret-token" not in warning_message


def test_log_app_event_history_forwards_scope_without_filesystem(tmp_path, monkeypatch):
    logger = logging.getLogger("tests.app_logging.scoped_history")
    config = {"DATA_DIR": tmp_path}
    scope = log_history.HistoryScope(library_id=9)
    captured = []
    monkeypatch.setattr(app_logging, "append_log_history",
                        lambda config, payload, *, scope: captured.append((dict(payload), scope)))
    app_logging.log_app_event(config, logger, "Library indexing completed",
                              history=True, history_scope=scope, scan_id="scan-local")
    assert captured == [({"action": "Library indexing completed", "scan_id": "scan-local", "level": "info"}, scope)]
    assert not list(tmp_path.rglob("*"))


def test_production_python_surface_has_no_emit_to_file_routing_hint():
    offenders: list[str] = []

    for source_path in sorted((REPO_ROOT / "music_app").rglob("*.py")):
        if "emit_to_file" in source_path.read_text(encoding="utf-8"):
            offenders.append(str(source_path.relative_to(REPO_ROOT)))

    assert offenders == []


def test_provider_events_reach_the_application_log_but_never_open_log_history(monkeypatch, caplog):
    """Cover provider searches log per query, candidate and probe; a pasted
    album link's expansion runs them once per URL. Each history write opens a
    database connection, so provider events never write history."""
    import logging

    from music_app.services import app_logging, cover_manual_links, cover_provider_runtime

    writes = []
    monkeypatch.setattr(app_logging, "append_log_history", lambda *args, **kwargs: writes.append(args))
    logger = logging.getLogger("provider-events-test")
    with caplog.at_level(logging.INFO, logger="provider-events-test"):
        for index in range(50):
            cover_provider_runtime.log_provider_event({"DATA_DIR": "unused"}, logger, "Probe rejected candidate", level="info", index=index)
    assert writes == []
    assert len([record for record in caplog.records if "Probe rejected candidate" in record.getMessage()]) == 50
    # The pasted-link expansion hands the provider helpers this logger.
    assert "cover_provider_runtime.log_provider_event" in __import__("inspect").getsource(cover_manual_links)
