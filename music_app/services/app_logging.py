from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
import traceback
from pathlib import Path

from music_app.services.log_history import append_log_history

VERBOSE_LEVEL = 15
_FLUSH_LOCK = threading.Lock()
_LAST_FLUSH_AT = 0.0
_SECRET_CONFIG_KEY_PATTERN = re.compile(
    r"(?:password|secret|token|credential|authorization|cookie|api[_-]?key|database_url)",
    re.IGNORECASE,
)
_CREDENTIAL_URL_PATTERN = re.compile(
    r"\b(?P<scheme>[a-z][a-z0-9+.-]*://)(?P<credentials>[^@\s/]+)@",
    re.IGNORECASE,
)
_SECRET_ASSIGNMENT_PATTERN = re.compile(
    r"\b(?P<key>password|secret|token|credential|authorization|cookie|api[_-]?key)"
    r"\s*[:=]\s*(?P<value>[^\s,;]+)",
    re.IGNORECASE,
)


async def log_caught_off_event_loop(log, message: str, *args, error: BaseException) -> None:
    """Log a caught exception with its traceback from a worker thread: `log` is the bound logger method the
    caller would have used (`logger.warning`, `logger.exception`), with the same message and arguments.
    Formatting a traceback reads each frame's source file, which on the event loop blocks every request
    (run 51058187926: 256 ms on 16 ms of CPU); there the app's own logging leaves the source lines out.
    A cancelled caller stops waiting; the log line still lands."""
    from starlette.concurrency import run_in_threadpool

    await run_in_threadpool(log, message, *args, exc_info=error)


class _ClosedConnectionFilter(logging.Filter):
    """Drops the error Windows' Proactor loop logs when a browser resets a connection the server is closing."""

    def filter(self, record: logging.LogRecord) -> bool:
        error = record.exc_info[1] if record.exc_info else None
        return not (
            isinstance(error, ConnectionResetError)
            and getattr(error, "winerror", None) == 10054
            and record.getMessage().startswith(
                "Exception in callback _ProactorBasePipeTransport._call_connection_lost"
            )
        )


_CLOSED_CONNECTION_FILTER = _ClosedConnectionFilter()


def _leave_out_source_lines(error: traceback.TracebackException) -> None:
    pending = [error]
    while pending:
        part = pending.pop()
        # An empty line is a known one: only an unknown line is looked up in its source file.
        part.stack = traceback.StackSummary.from_list(
            [(frame.filename, frame.lineno, frame.name, "") for frame in part.stack]
        )
        linked = (part.__cause__, part.__context__, *(getattr(part, "exceptions", None) or ()))
        pending.extend(each for each in linked if each is not None)


def _log_record(*args, **kwargs) -> logging.LogRecord:
    """A log record. One with an error, made on an event loop, brings its traceback's text without source lines:
    every formatter uses `exc_text` when it is set, and otherwise reads each frame's source file, which on a cold
    disk held every request for 2.2 seconds."""
    record = logging.LogRecord(*args, **kwargs)
    if record.exc_info and record.exc_info[1] is not None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return record
        error = traceback.TracebackException(*record.exc_info, lookup_lines=False, compact=True)
        _leave_out_source_lines(error)
        record.exc_text = "".join(error.format()).rstrip("\n")
    return record


def ensure_verbose_logging_level() -> None:
    if getattr(logging, "VERBOSE", None) == VERBOSE_LEVEL:
        return
    logging.VERBOSE = VERBOSE_LEVEL  # type: ignore[attr-defined]
    logging.addLevelName(VERBOSE_LEVEL, "VERBOSE")

    def verbose(self, message, *args, **kwargs):
        if self.isEnabledFor(VERBOSE_LEVEL):
            self._log(VERBOSE_LEVEL, message, args, **kwargs)

    logging.Logger.verbose = verbose  # type: ignore[attr-defined]


def configure_app_logging(app) -> None:
    ensure_verbose_logging_level()
    logging.setLogRecordFactory(_log_record)
    logging.getLogger("asyncio").addFilter(_CLOSED_CONNECTION_FILTER)

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    root_logger = logging.getLogger()
    root_logger.setLevel(VERBOSE_LEVEL)

    has_console_handler = any(
        isinstance(handler, logging.StreamHandler)
        and not isinstance(handler, logging.FileHandler)
        for handler in root_logger.handlers
    )
    if not has_console_handler:
        console_handler = logging.StreamHandler()
        console_handler.setLevel(VERBOSE_LEVEL)
        console_handler.setFormatter(formatter)
        root_logger.addHandler(console_handler)

    app.logger.handlers.clear()
    app.logger.setLevel(VERBOSE_LEVEL)
    app.logger.propagate = True


def flush_log_handlers(logger: logging.Logger | None = None) -> None:
    target_logger = logger or logging.getLogger()
    seen_handlers: set[int] = set()
    current: logging.Logger | None = target_logger
    while current is not None:
        for handler in current.handlers:
            handler_id = id(handler)
            if handler_id in seen_handlers:
                continue
            seen_handlers.add(handler_id)
            try:
                handler.flush()
            except Exception:
                pass
        if not current.propagate:
            break
        current = current.parent


def flush_log_handlers_debounced(logger: logging.Logger | None = None, *, min_interval_seconds: float = 2.0) -> None:
    global _LAST_FLUSH_AT
    interval = max(0.1, float(min_interval_seconds or 2.0))
    now = time.monotonic()
    with _FLUSH_LOCK:
        if now - _LAST_FLUSH_AT < interval:
            return
        flush_log_handlers(logger)
        _LAST_FLUSH_AT = now


def _normalize_log_value(value: object) -> object:
    if value is None:
        return ""
    if isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple, set)):
        return [_normalize_log_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _normalize_log_value(item) for key, item in value.items()}
    return str(value)


def _safe_history_write_error_message(exc: Exception, config: dict) -> str:
    message = str(exc)
    for key, value in config.items():
        if not _SECRET_CONFIG_KEY_PATTERN.search(str(key)):
            continue
        secret_value = str(value or "")
        if secret_value:
            message = message.replace(secret_value, "[redacted]")
    message = _CREDENTIAL_URL_PATTERN.sub(
        lambda match: f"{match.group('scheme')}[redacted]@",
        message,
    )
    return _SECRET_ASSIGNMENT_PATTERN.sub(
        lambda match: f"{match.group('key')}=[redacted]",
        message,
    )


def log_app_message(logger: logging.Logger, action: str, *, level: str = "info", **fields) -> dict:
    """Writes the event to the application log only; never touches log history,
    so it is safe on the event loop. Returns the logged payload."""
    payload = {"action": action}
    for key, value in fields.items():
        payload[str(key)] = _normalize_log_value(value)

    message = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    level_number = int(getattr(logging, str(level or "info").upper(), logging.INFO))
    logger.log(level_number, message)
    return payload


def log_app_message_event(config: dict, logger: logging.Logger, action: str, *, level: str = "info", **fields) -> None:
    """`log_app_event` without its log-history branch, for code that logs per
    item or per provider call: one history write opens one database
    connection, so those events go to the application log only."""
    del config
    log_app_message(logger, action, level=level, **fields)


def log_app_event(
    config: dict,
    logger: logging.Logger,
    action: str,
    *,
    level: str = "info",
    history: bool = False,
    history_scope=None,
    **fields,
) -> None:
    """Writes the event to the application log and, with `history`, to log
    history, which opens a database connection."""
    payload = log_app_message(logger, action, level=level, **fields)
    level_name = str(level or "info").upper()

    if history:
        try:
            append_log_history(config, {**payload, "level": level_name.lower()}, scope=history_scope)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Log history write failed action=%r error_type=%s error=%s; "
                "primary event retained without transient history capture.",
                action,
                type(exc).__name__,
                _safe_history_write_error_message(exc, config),
            )
