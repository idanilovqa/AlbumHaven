"""Wakes lanes on `NOTIFY album_haven_jobs, '<kind>'` (migration 0367), and in the web process hands
`NOTIFY album_haven_web, '<json>'` announcements from the worker (a committed batch's inventory revision) to
the runner's announcement handlers.

LISTEN is session state, so it runs on a `session_connection` lease (never reused, BI-15). A lost or
broken connection only delays jobs until the lanes' 5 s poll (and an announcement until the next one); the
listener reconnects with back-off.
"""

from __future__ import annotations

import threading

CHANNEL = "album_haven_jobs"
WEB_CHANNEL = "album_haven_web"
_RECONNECT_DELAYS = (1.0, 5.0, 30.0, 60.0)


class JobNotificationListener:
    def __init__(self, runner, database_url: str):
        self._runner = runner
        self._database_url = database_url
        self._channels = tuple(
            channel for channel, wanted in ((CHANNEL, runner.claims_jobs()), (WEB_CHANNEL, bool(runner.announcements)))
            if wanted
        )
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="albumhaven-worker-listen", daemon=True)
        self.listening = threading.Event()

    def start(self) -> "JobNotificationListener":
        self._thread.start()
        return self

    def stop(self, timeout_seconds: float = 5.0) -> None:
        self._stop.set()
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
