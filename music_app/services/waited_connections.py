"""Database connections for work whose answers are paid for: a database that is busy or away is waited for, never a reason to
lose what was asked. For background workers alone: a request must not wait like this."""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from typing import Any

from music_app.services.postgres_connections import OperationalError, pooled_connection

_LOGGER = logging.getLogger(__name__)
_FIRST_PAUSE_SECONDS, _LONGEST_PAUSE_SECONDS = 2.0, 60.0


def waited_connection(*, wait: Callable[[float], object], should_stop: Callable[[], bool],
                      connect: Callable[..., Any] = pooled_connection) -> Callable[[str], Any]:
    """A ``connect`` for the repositories that tries again until there is a connection or the app stops. Nothing was sent yet
    where none could be had, so trying again is always safe."""
    @contextmanager
    def lease(database_url: str):
        with ExitStack() as held:
            pause = _FIRST_PAUSE_SECONDS
            while True:
                try:
                    connection = held.enter_context(connect(database_url, workload="background"))
                    break
                except OperationalError as error:
                    if should_stop():
                        raise
                    _LOGGER.warning("Album research waits for the database (%s).", type(error).__name__)
                    wait(pause)
                    pause = min(2 * pause, _LONGEST_PAUSE_SECONDS)
            yield connection
    return lease


def once_more(connect: Callable[[str], Any], database_url: str, work: Callable[[Any], Any]) -> Any:
    """What ``work`` returns for a connection, in one transaction; done once more where the database broke it off: a deadlock
    (the scan may be deleting an album whose pages the same sites' counters go with, 0514) or a connection that was lost.
    ``work`` must leave the same rows when it is done twice, for the loss may come after its commit."""
    for last in (False, True):
        begun = False
        try:
            with connect(database_url) as connection, connection.transaction():
                begun = True
                return work(connection)
        except OperationalError:
            if last or not begun:
                raise


def write_kept(connect: Callable[[str], Any], database_url: str, statements: Sequence[tuple[str, Mapping[str, object]]]) -> None:
    """All of the statements or none, by ``once_more``."""
    def write(connection: Any) -> None:
        for sql, params in statements:
            connection.execute(sql, params)
    once_more(connect, database_url, write)


__all__ = ["once_more", "waited_connection", "write_kept"]
