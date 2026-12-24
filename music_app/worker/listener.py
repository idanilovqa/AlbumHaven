"""Wakes lanes on `NOTIFY album_haven_jobs, '<kind>'` (migration 0367), and in the web process hands
`NOTIFY album_haven_web, '<json>'` announcements from the worker (a committed batch's inventory revision) to
the runner's announcement handlers.

LISTEN is session state, so it runs on a `session_connection` lease (never reused, BI-15). A lost or
broken connection only delays jobs until the lanes' 5 s poll (and an announcement until the next one); the
listener reconnects with back-off.

A stop sends one notice on a channel the listener hears, so its loop sees the stop when asked rather than at
the end of `notifies`' timeout (up to 1 s of every shutdown). Any other process that hears the notice ignores it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

CHANNEL = "album_haven_jobs"
WEB_CHANNEL = "album_haven_web"
_RECONNECT_DELAYS = (1.0, 5.0, 30.0, 60.0)
# A stop's notice. On the jobs channel it names no job kind, so no lane wakes; on the web channel it is an
# announcement of a kind no handler takes.
STOP_PAYLOAD = "listener-stop"
STOP_ANNOUNCEMENT = '{"kind": "listener-stop"}'
# How long a stop waits for a pooled connection to send its notice; the join that follows still bounds the stop.
WAKE_CHECKOUT_SECONDS = 0.5


def _stop_notice(database_url: str, channel: str) -> Callable[[], object]:
    payload = STOP_ANNOUNCEMENT if channel == WEB_CHANNEL else STOP_PAYLOAD

    def wake() -> None:
        # Sent from a pooled connection: the listener's own is only ever read by its thread.
        from music_app.services.postgres_connections import pooled_connection

        with pooled_connection(database_url, checkout_timeout_seconds=WAKE_CHECKOUT_SECONDS) as connection:
            connection.execute("select pg_notify(%s, %s)", (channel, payload))

    return wake


class JobNotificationListener:
    def __init__(self, runner, database_url: str):
        self._runner = runner
        self._database_url = database_url
        self._channels = tuple(
            channel for channel, wanted in ((CHANNEL, runner.claims_jobs()), (WEB_CHANNEL, bool(runner.announcements)))
            if wanted
        )
        self._wake = _stop_notice(database_url, self._channels[0]) if self._channels else None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="albumhaven-worker-listen", daemon=True)
        self.listening = threading.Event()

    def start(self) -> "JobNotificationListener":
        self._thread.start()
        return self

    def stop(self, timeout_seconds: float = 5.0) -> None:
        self._stop.set()
        # Only a listener inside its LISTEN wait needs the notice: one that is connecting or backing off after a
        # lost connection sees the stop by itself.
        if self._wake is not None and self.listening.is_set() and self._thread.is_alive():
            try:
                self._wake()
            except Exception:
                self._runner.logger.debug("Background job listener could not be woken for its stop.", exc_info=True)
        self._thread.join(timeout_seconds)

    def _run(self) -> None:
        from music_app.services.postgres_connections import session_connection

        failures = 0
        while not self._stop.is_set():
            try:
                with session_connection(self._database_url) as connection:
                    connection.autocommit = True
                    for channel in self._channels:
                        connection.execute(f"listen {channel}")
                    self.listening.set()
                    failures = 0
                    # A notification that arrived before LISTEN is picked up by this wake-up.
                    self._runner.wake_all()
                    while not self._stop.is_set():
                        for notification in connection.notifies(timeout=1.0, stop_after=64):
                            if self._stop.is_set():
                                break
                            if notification.channel == WEB_CHANNEL:
                                self._runner.announced(str(notification.payload or ""))
                            else:
                                self._runner.wake_kind(str(notification.payload or ""))
                    connection.execute("unlisten *")
            except Exception:
                self.listening.clear()
                if self._stop.is_set():
                    return
                delay = _RECONNECT_DELAYS[min(failures, len(_RECONNECT_DELAYS) - 1)]
                failures += 1
                self._runner.logger.warning("Background job listener lost its connection; retrying in %.0f s.", delay,
                                            exc_info=True)
                self._stop.wait(delay)
