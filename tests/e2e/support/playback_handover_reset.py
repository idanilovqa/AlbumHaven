"""Clears what the playback handover hub remembers of the worker account between two cases of one app
process (P9-CI-031), so the account's app.playback_claims rows can be put back (worker_account_reset.py).

The hub (music_app/services/playback_handover.PlaybackHandoverHub) keeps a released holder per account and
library for RELEASED_HOLDER_SECONDS. A restored claims table under that memory would leave the app answering
from the previous case. Only the E2E harness (isolatedLibraryApp.py) builds this, on the app it serves itself,
and reaches it from its own fixture control port; nothing in music_app imports it or can switch it on.
"""
from __future__ import annotations

import asyncio
from typing import Any

RESET_TIMEOUT_SECONDS = 5
# A closed page's socket leaves the hub when the app has read its close, a moment after the page has closed.
DRAIN_SECONDS = 2
DRAIN_STEP_SECONDS = 0.05


class HandoverBusy(RuntimeError):
    """The account still has a socket or a press in flight: its pages have not all closed."""


class PlaybackHandoverReset:
    def __init__(self, hub: Any) -> None:
        self._hub = hub
        self._loop: asyncio.AbstractEventLoop | None = None

    def asgi(self, app: Any) -> Any:
        """The app as served, unchanged, but noting the event loop it runs on: the hub is only ever touched
        there, so the reset runs there too."""

        async def served(scope, receive, send):
            if self._loop is None:
                self._loop = asyncio.get_running_loop()
            await app(scope, receive, send)

        return served

    def reset(self, account_id: int) -> dict[str, int]:
        """Forgets the account's released holders. Refuses while the account still has a socket or a press in
        flight once the drain time has passed."""
        if self._loop is None:
            return {"released": 0}  # The app has served nothing yet, so the hub holds nothing.
        return asyncio.run_coroutine_threadsafe(self._reset(int(account_id)), self._loop).result(
            timeout=RESET_TIMEOUT_SECONDS)

    async def _reset(self, account_id: int) -> dict[str, int]:
        hub = self._hub
        loop = asyncio.get_running_loop()
        deadline = loop.time() + DRAIN_SECONDS
        while any(key[0] == account_id for key in (*hub._sockets, *hub._asks, *hub._asked)):
            if loop.time() >= deadline:
                raise HandoverBusy(f"account {account_id} still has a playback socket or a press in flight")
            await asyncio.sleep(DRAIN_STEP_SECONDS)
        released = [key for key in hub._released if key[0] == account_id]
        for key in released:
            del hub._released[key]
        return {"released": len(released)}
