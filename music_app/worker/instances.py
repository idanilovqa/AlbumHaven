"""`ops.worker_instances` (migration 0367): who runs background work, its roles, version and heartbeat."""

from __future__ import annotations

import json
import os
import socket
from collections.abc import Iterable, Mapping

from music_app.worker.jobs import Connect

STALE_AFTER_SECONDS = 90.0
PRUNE_AFTER_SECONDS = 24 * 3600.0


class WorkerInstances:
    def __init__(self, connect: Connect):
        self._connect = connect

    def register(self, instance_id: str, *, mode: str, roles: Iterable[str], code_version: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                insert into ops.worker_instances (instance_id, mode, pid, host, roles, code_version)
                values (%s, %s, %s, %s, %s, %s)
                on conflict (instance_id) do update set
                  mode = excluded.mode, pid = excluded.pid, host = excluded.host, roles = excluded.roles,
                  code_version = excluded.code_version, started_at = now(), heartbeat_at = now(),
                  ready_at = null, stopping_at = null
                """,
                (instance_id, mode, os.getpid(), socket.gethostname()[:255] or "localhost", list(roles), code_version),
            )
            connection.commit()

    def mark_ready(self, instance_id: str, lanes: Mapping[str, object]) -> None:
        self._update(instance_id, "ready_at = coalesce(ready_at, now()), heartbeat_at = now(), lanes = %s::jsonb", lanes)

    def heartbeat(self, instance_id: str, lanes: Mapping[str, object]) -> None:
        self._update(instance_id, "heartbeat_at = now(), lanes = %s::jsonb", lanes)

    def _update(self, instance_id: str, assignments: str, lanes: Mapping[str, object]) -> None:
        with self._connect() as connection:
            connection.execute(
                f"update ops.worker_instances set {assignments} where instance_id = %s",
                (json.dumps(dict(lanes), separators=(",", ":"), default=str), instance_id),
            )
            connection.commit()

    def mark_stopping(self, instance_id: str) -> None:
        with self._connect() as connection:
            connection.execute("update ops.worker_instances set stopping_at = now() where instance_id = %s", (instance_id,))
            connection.commit()

    def deregister(self, instance_id: str) -> None:
        with self._connect() as connection:
            connection.execute("delete from ops.worker_instances where instance_id = %s", (instance_id,))
            connection.commit()

    def live_web_versions(self) -> set[str]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                select distinct code_version from ops.worker_instances
                where mode = 'web' and stopping_at is null
                  and heartbeat_at > now() - make_interval(secs => %s)
                """,
                (STALE_AFTER_SECONDS,),
            ).fetchall()
        return {str(row["code_version"]) for row in rows}

    def live(self, *, fresh_only: bool = False) -> list[dict[str, object]]:
        """Instances with their heartbeat age, newest heartbeat first (an index range on `heartbeat_at`).

        A process killed without its graceful stop leaves its row until `prune_stale` removes it a day later:
        `fresh_only` (every reader that decides whether a worker runs) keeps only rows that heartbeated within
        `STALE_AFTER_SECONDS`; without it, /status also lists those dead rows, marked stale. Newest first, so dead
        rows never push a live one past the limit."""
        with self._connect() as connection:
            rows = connection.execute(
                """
                select instance_id, mode, pid, host, roles, code_version, lanes, started_at, ready_at, stopping_at,
                       extract(epoch from now() - heartbeat_at) as heartbeat_age_seconds
                from ops.worker_instances
                where heartbeat_at > now() - make_interval(secs => %s)
                order by heartbeat_at desc
                limit 32
                """,
                (STALE_AFTER_SECONDS if fresh_only else PRUNE_AFTER_SECONDS,),
            ).fetchall()
        return [dict(row) for row in rows]

    def prune_stale(self) -> int:
        with self._connect() as connection:
            rows = connection.execute(
                """
                delete from ops.worker_instances
                where instance_id in (
                  select instance_id from ops.worker_instances
                  where heartbeat_at < now() - make_interval(secs => %s)
                  order by heartbeat_at limit 100
                )
                returning instance_id
                """,
                (PRUNE_AFTER_SECONDS,),
            ).fetchall()
            connection.commit()
        return len(rows)
