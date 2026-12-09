"""Playback's own threads, so starting, seeking and streaming never queue behind library work.

``asyncio.to_thread`` shares one pool with scans, cover lookups, preview relocation and every other
background job; under load a playback step waited seconds there (a reference resolution once took
7.8 s). Everything on the audible path runs here instead, and its default-workload database leases come
from playback's own pool (`playback_connections`), so a start never waits for a connection browse, cover
look-up or save work holds.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Callable, TypeVar

from music_app.services import playback_timing
from music_app.services.postgres_connections import playback_connections

_T = TypeVar("_T")
_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="playback-io")
# The audio's own reads (a song's bytes from a library drive, however slow) run apart from the steps a
# press and every heartbeat take: a drive that stalls them never holds a claim, a reference or the
# playing state another computer reads (Sandbox1, 2026-12-09: playback stuttered, and another computer
# opening the app no longer showed "Playing in another tab").
_MEDIA_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="playback-media")


def _on_playback_lane(work: Callable[[], _T]) -> _T:
    with playback_connections():
        return work()


async def run_playback_io(function: Callable[..., _T], *args: object, **kwargs: object) -> _T:
    work = partial(_on_playback_lane, partial(function, *args, **kwargs))
    if playback_timing.ENABLED:
        work = playback_timing.watched_thread_work(work)
    return await asyncio.get_running_loop().run_in_executor(_EXECUTOR, work)


async def run_playback_media_read(function: Callable[..., _T], *args: object) -> _T:
    """A read of the audio being streamed, on threads of its own; it leases no database connection."""
    return await asyncio.get_running_loop().run_in_executor(_MEDIA_EXECUTOR, partial(function, *args))
