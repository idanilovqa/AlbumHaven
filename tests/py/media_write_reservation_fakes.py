"""Test-only stand-in for the Postgres media-write reservations (design 2026-12-08, step 3).

Unit and route tests whose config names a placeholder database reserve in this process, with the FIFO fairness
the Postgres queue gives; the real reservations are proven against isolated Postgres in
test_media_write_reservations_postgres.py and by tests marked ``real_media_write_reservations``.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import contextmanager
from threading import Event, Lock


class InProcessReservation:
    def __init__(
        self,
        manager: "InProcessMediaWriteReservations",
        resource_keys: frozenset[str],
    ) -> None:
        self._manager = manager
        self.resource_keys = resource_keys
        self._release_lock = Lock()
        self._released = False

    @contextmanager
    def verified_media_write(self, _raw_path, _loaded_entry, **_options):
        """No stored identities here: every write proceeds (the real check runs against Postgres)."""
        yield

    def release(self) -> None:
        with self._release_lock:
            if self._released:
                return
            self._released = True
        self._manager.release(self.resource_keys)


class _StructuralTagEditReservationWaiter:
    def __init__(
        self,
        ticket: int,
        resource_keys: frozenset[str],
        signal_grant: Callable[[], None],
    ) -> None:
        self.ticket = ticket
        self.resource_keys = resource_keys
        self.signal_grant = signal_grant
        self.granted = False


class InProcessMediaWriteReservations:
    """Fair reservations for overlapping keys, in this process: the queue the app kept before step 3."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._next_ticket = 0
        self._waiting: list[_StructuralTagEditReservationWaiter] = []
        self._active_resources: set[str] = set()

    @staticmethod
    def _normalize_resource_keys(
        resource_keys: set[str] | frozenset[str],
    ) -> frozenset[str]:
        normalized_keys = frozenset(
            str(key or "").strip()
            for key in resource_keys
            if str(key or "").strip()
        )
        if not normalized_keys:
            raise ValueError(
                "Structural tag edits require at least one reservation resource."
            )
        return normalized_keys

    @staticmethod
    def _signal_grants(
        waiters: list[_StructuralTagEditReservationWaiter],
    ) -> None:
        for waiter in waiters:
            waiter.signal_grant()

    def _grant_available_locked(
        self,
    ) -> list[_StructuralTagEditReservationWaiter]:
        granted: list[_StructuralTagEditReservationWaiter] = []
        for waiter in list(self._waiting):
            if self._active_resources & waiter.resource_keys:
                continue
            if any(
                earlier.ticket < waiter.ticket
                and bool(earlier.resource_keys & waiter.resource_keys)
                for earlier in self._waiting
            ):
                continue
            self._waiting.remove(waiter)
            self._active_resources.update(waiter.resource_keys)
            waiter.granted = True
            granted.append(waiter)
        return granted

    def _register(
        self,
        resource_keys: set[str] | frozenset[str],
        signal_grant: Callable[[], None],
    ) -> _StructuralTagEditReservationWaiter:
        normalized_keys = self._normalize_resource_keys(resource_keys)
        with self._lock:
            ticket = self._next_ticket
            self._next_ticket += 1
            waiter = _StructuralTagEditReservationWaiter(
                ticket,
                normalized_keys,
                signal_grant,
            )
            self._waiting.append(waiter)
            granted = self._grant_available_locked()
        self._signal_grants(granted)
        return waiter

    def _cancel_waiter(
        self,
        waiter: _StructuralTagEditReservationWaiter,
    ) -> None:
        with self._lock:
            if waiter in self._waiting:
                self._waiting.remove(waiter)
            elif waiter.granted:
                waiter.granted = False
                self._active_resources.difference_update(waiter.resource_keys)
            granted = self._grant_available_locked()
        self._signal_grants(granted)

    def acquire(
        self,
        resource_keys: set[str] | frozenset[str],
        *,
        caller: str = "unnamed",
        cancel_event: Event | None = None,
    ) -> InProcessReservation | None:
        granted = Event()
        waiter = self._register(resource_keys, granted.set)
        try:
            while not granted.wait(timeout=0.1):
                if cancel_event is not None and cancel_event.is_set():
                    self._cancel_waiter(waiter)
                    return None
        except BaseException:
            self._cancel_waiter(waiter)
            raise
        if cancel_event is not None and cancel_event.is_set():
            self._cancel_waiter(waiter)
            return None
        return InProcessReservation(self, waiter.resource_keys)

    async def acquire_async(
        self,
        resource_keys: set[str] | frozenset[str],
        *,
        caller: str = "unnamed",
    ) -> InProcessReservation:
        loop = asyncio.get_running_loop()
        granted = loop.create_future()

        def complete_grant() -> None:
            if not granted.done():
                granted.set_result(None)

        waiter = self._register(
            resource_keys,
            lambda: loop.call_soon_threadsafe(complete_grant),
        )
        try:
            await granted
        except BaseException:
            self._cancel_waiter(waiter)
            raise
        return InProcessReservation(self, waiter.resource_keys)

    def release(self, resource_keys: frozenset[str]) -> None:
        with self._lock:
            self._active_resources.difference_update(resource_keys)
            granted = self._grant_available_locked()
        self._signal_grants(granted)
