"""`ops.worker_instances` (migrations 0367, 0460): who runs background work, its roles, version and heartbeat, and
which processes stopped without their graceful stop."""

from __future__ import annotations

import json
import os
import socket
from collections.abc import Iterable, Mapping

from music_app.worker.jobs import Connect
from music_app.worker.process_identity import current_process_started_at, same_process

STALE_AFTER_SECONDS = 90.0
# A pid probe counts only once a row has missed two 15 s heartbeats: a row that still heartbeats is alive, whatever
# the probe says (another machine with this host name, another pid namespace).
PROBE_AFTER_SECONDS = 30.0
PRUNE_AFTER_SECONDS = 24 * 3600.0
# Rows one unclean-stop check examines; the next maintenance pass takes the rest.
UNCLEAN_STOP_CHECK_LIMIT = 32


class WorkerInstances:
    def __init__(self, connect: Connect):
        self._connect = connect

    def register(self, instance_id: str, *, mode: str, roles: Iterable[str], code_version: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                insert into ops.worker_instances (instance_id, mode, pid, host, roles, code_version, process_started_at)
                values (%s, %s, %s, %s, %s, %s, %s)
                on conflict (instance_id) do update set
                  mode = excluded.mode, pid = excluded.pid, host = excluded.host, roles = excluded.roles,
                  code_version = excluded.code_version, process_started_at = excluded.process_started_at,
                  started_at = now(), heartbeat_at = now(), ready_at = null, stopping_at = null,
                  unclean_stop_at = null
                """,
                (instance_id, mode, os.getpid(), _host(), list(roles), code_version, current_process_started_at()),
            )
            connection.commit()

    def mark_ready(self, instance_id: str, lanes: Mapping[str, object]) -> None:
        self._update(instance_id, "ready_at = coalesce(ready_at, now()), heartbeat_at = now(), lanes = %s::jsonb", lanes)

    def heartbeat(self, instance_id: str, lanes: Mapping[str, object]) -> None:
        # A worker that heartbeats is running: a mark left while it was stalled (sleep, a pause) no longer holds.
        self._update(instance_id, "heartbeat_at = now(), unclean_stop_at = null, lanes = %s::jsonb", lanes)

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
                where mode = 'web' and stopping_at is null and unclean_stop_at is null
                  and heartbeat_at > now() - make_interval(secs => %s)
                """,
                (STALE_AFTER_SECONDS,),
            ).fetchall()
        return {str(row["code_version"]) for row in rows}

    def live(self, *, fresh_only: bool = False) -> list[dict[str, object]]:
        """Instances with their heartbeat age, newest heartbeat first (an index range on `heartbeat_at`).

        A process killed without its graceful stop leaves its row until `prune_stale` removes it a day later:
        `fresh_only` (every reader that decides whether a worker runs) keeps only rows that heartbeated within
        `STALE_AFTER_SECONDS` and were not found stopped; without it, /status also lists those dead rows, marked
        stale, with `unclean_stop_at`. Newest first, so dead rows never push a live one past the limit."""
        with self._connect() as connection:
            rows = connection.execute(
                """
                select instance_id, mode, pid, host, roles, code_version, lanes, started_at, ready_at, stopping_at,
                       unclean_stop_at, extract(epoch from now() - heartbeat_at) as heartbeat_age_seconds
                from ops.worker_instances
                where heartbeat_at > now() - make_interval(secs => %s) and (not %s or unclean_stop_at is null)
                order by heartbeat_at desc
                limit 32
                """,
                (STALE_AFTER_SECONDS if fresh_only else PRUNE_AFTER_SECONDS, fresh_only),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_unclean_stops(self, own_instance_id: str, *, limit: int = UNCLEAN_STOP_CHECK_LIMIT) -> list[str]:
        """Marks the rows whose process stopped without its graceful stop (owner Q57, 2026-12-21), so readers no
        longer count them. A row of this host that has missed two heartbeats is gone when its pid is gone or
        belongs to a process with another OS start time: its running jobs' leases end now, and the next
        `recover_expired_leases` queues them again. A row of any host whose heartbeat is older than
        `STALE_AFTER_SECONDS` may only be stalled: it is marked, but its leases run out on their own, and its next
        heartbeat clears the mark. Bounded: at most `limit` rows, by the open-row heartbeat index, one pid probe
        each."""
        host = _host()
        with self._connect() as connection:
            rows = connection.execute(
                """
                select instance_id, host, pid, process_started_at,
                       heartbeat_at < now() - make_interval(secs => %s) as heartbeat_stale
                from ops.worker_instances
                where unclean_stop_at is null and instance_id <> %s
                  and heartbeat_at < now() - make_interval(secs => %s)
                  and (host = %s or heartbeat_at < now() - make_interval(secs => %s))
                order by heartbeat_at
                limit %s
                """,
                (STALE_AFTER_SECONDS, own_instance_id, PROBE_AFTER_SECONDS, host, STALE_AFTER_SECONDS, int(limit)),
            ).fetchall()
            gone = {
                str(row["instance_id"]) for row in rows
                if row["host"] == host and not same_process(int(row["pid"]), row["process_started_at"])
            }
            stopped = [str(row["instance_id"]) for row in rows if row["heartbeat_stale"] or str(row["instance_id"]) in gone]
            if not stopped:
                return []
            marked = connection.execute(
                """
                update ops.worker_instances set unclean_stop_at = now()
                where instance_id = any(%s) and unclean_stop_at is null
                returning instance_id
                """,
                (stopped,),
            ).fetchall()
            marked_ids = [str(row["instance_id"]) for row in marked]
            ended = [instance_id for instance_id in marked_ids if instance_id in gone]
            if ended:
                connection.execute(
                    """
                    update ops.background_jobs set lease_expires_at = now() - interval '1 millisecond', updated_at = now()
                    where state = 'running' and lease_owner = any(%s)
                    """,
                    (ended,),
                )
            connection.commit()
        return marked_ids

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


def _host() -> str:
    return socket.gethostname()[:255] or "localhost"
