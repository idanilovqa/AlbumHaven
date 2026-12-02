from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timezone
import uuid
import math

from music_app.services.listen_history_postgres import (
    SETTLED_SUBMISSION_STATES,
    UNVERIFIED_SUBMISSION_STATES,
    PendingListenEntry,
    PostgresListenHistoryAdapter,
)
from music_app.services.persistence_selection import select_runtime_persistence_adapter

_MIN_RECORDED_LISTEN_SECONDS = 10.0
# How far short of its duration a track's heard audio may fall and still have been heard to the end.
_HEARD_TO_END_TOLERANCE_SECONDS = 0.25


def load_listen_history(config: dict) -> list[dict[str, object]]:
    return _listen_history_adapter(config).load_items()


def save_listen_history(config: dict, items: list[dict[str, object]]) -> None:
    _listen_history_adapter(config).save_items(items)


def _listen_history_adapter(config: dict) -> PostgresListenHistoryAdapter:
    selection = select_runtime_persistence_adapter("listen_history", config)
    if selection.effective_backend != "postgres":
        raise ValueError(
            "File runtime persistence is not supported for listen_history; "
            "Album Haven runtime persistence is Postgres-only."
        )
    return PostgresListenHistoryAdapter(config)


def count_scrobbled_listen_history_entries(config: dict) -> int:
    return sum(1 for item in load_listen_history(config) if is_scrobbled_listen_history_entry(item))


def build_listen_history_status_counts(config: dict, *, account_id=None, library_id=None) -> dict[str, int]:
    if account_id is not None or library_id is not None:
        if any(type(value) is not int or value <= 0 for value in (account_id, library_id)):
            raise ValueError("Exact listen status scope is required")
        return _listen_history_adapter(config).scrobble_status_counts(account_id=account_id, library_id=library_id)
    items = load_listen_history(config)
    return {
        "listen_history_count": sum(1 for item in items if is_scrobbled_listen_history_entry(item)),
        "pending_scrobble_count": sum(1 for item in items if is_pending_scrobble_entry(item)),
        "too_old_scrobble_count": sum(1 for item in items if isinstance(item, dict) and not item.get("scrobbled")
                                      and item.get("scrobble_submission_state") == "too_old"),
    }


def is_scrobbled_listen_history_entry(item: object) -> bool:
    return isinstance(item, dict) and bool(item.get("scrobbled"))


def is_pending_scrobble_entry(item: object) -> bool:
    return (
        isinstance(item, dict)
        and bool(item.get("scrobble_eligible"))
        and not bool(item.get("scrobbled"))
        and bool(item.get("scrobble_retryable", True))
        and not bool(item.get("scrobble_retry_exhausted"))
        and str(item.get("scrobble_submission_state") or "") not in SETTLED_SUBMISSION_STATES
    )


def is_unverified_scrobble_entry(item: object) -> bool:
    """Whether Last.fm may or may not have recorded this listen: its submission's answer was
    unclear, or never stored. It is looked up on Last.fm before it is sent again."""
    return (
        isinstance(item, dict)
        and bool(item.get("scrobble_eligible"))
        and not bool(item.get("scrobbled"))
        and str(item.get("scrobble_submission_state") or "") in UNVERIFIED_SUBMISSION_STATES
    )


def is_meaningful_listen_session(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    if entry.get("measurement_version") == "rendered-pcm-v1":
        value = entry.get("measured_listened_seconds")
        if type(value) not in (int, float) or not math.isfinite(value):
            return False
        listened = float(value)
    else:
        listened = max(round(float(entry.get("total_listened_seconds") or 0), 3),
                       round(float(entry.get("max_contiguous_seconds") or 0), 3))
    if listened > _MIN_RECORDED_LISTEN_SECONDS:
        return True
    # A track of ten seconds or less is recorded once it was heard to its end.
    try:
        duration = float(entry.get("duration_seconds") or 0)
    except (TypeError, ValueError):
        return False
    return (0 < duration <= _MIN_RECORDED_LISTEN_SECONDS and listened > 0
            and listened >= duration - _HEARD_TO_END_TOLERANCE_SECONDS)


def append_listen_history_entry(config: dict, entry: dict[str, object], *, account_id=None,
                                library_id=None, connection=None) -> dict[str, object]:
    if entry.get("measurement_version") is not None:
        from music_app.services.measured_listen_history import append_measured
        return append_measured(_listen_history_adapter(config), entry, account_id=account_id,
                               library_id=library_id, connection=connection)
    if connection is not None:
        raise ValueError("Caller-owned connections require a measured listen")
    if account_id is not None or library_id is not None:
        raise ValueError("Scoped completions require a supported measurement version")
    items = load_listen_history(config)
    normalized = dict(entry)
    if not normalized.get("id"):
        normalized["id"] = uuid.uuid4().hex
    if not normalized.get("recorded_at"):
        normalized["recorded_at"] = datetime.now(timezone.utc).isoformat()
    items.append(normalized)
    save_listen_history(config, items)
    return normalized


def update_listen_history_entry(config: dict, entry_id: str, updates: dict[str, object], *, account_id=None, library_id=None, row_id=None) -> dict[str, object] | None:
    if row_id is not None or account_id is not None or library_id is not None:
        return _listen_history_adapter(config).update_scoped_entry(account_id=account_id, library_id=library_id, row_id=row_id, entry_id=entry_id, updates=updates)
    normalized_id = str(entry_id or "").strip()
    if not normalized_id:
        return None
    items = load_listen_history(config)
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        if str(item.get("id") or "").strip() != normalized_id:
            continue
        updated = {**item, **dict(updates)}
        items[index] = updated
        save_listen_history(config, items)
        return updated
    return None


def load_pending_scrobble_entries(
    config: dict,
    *,
    limit: int | None = 25,
    eligible: Callable[[PendingListenEntry], bool] | None = None,
    connection=None,
    include_unverified: bool = False,
):
    return _listen_history_adapter(config).load_pending_entries(
        limit=limit, eligible=eligible, connection=connection, include_unverified=include_unverified,
    )


def has_sendable_scrobbles(config: dict) -> bool:
    """Whether any connected account has a listen waiting to be sent or looked up on Last.fm."""
    return _listen_history_adapter(config).has_sendable_scrobbles()


@contextmanager
def listen_history_connection(config: dict):
    """One listen-history connection whose explicit transactions each commit when they end."""
    with _listen_history_adapter(config).connect() as connection:
        connection.autocommit = True
        yield connection


def build_measured_playback_statistics(config, *, account_id, library_id):
    """Full plays are the finished listens Last.fm would count (the scrobble rule each listen was judged
    by when it was stored), partial plays the other finished listens; listening time sums them all."""
    if any(type(value) is not int or value <= 0 for value in (account_id, library_id)):
        raise ValueError("Authenticated statistics scope is required")
    with _listen_history_adapter(config).connect() as connection:
        row = connection.execute("""select
            count(*) filter (where metadata->'source_payload'->>'scrobble_eligible' = 'true') as full_plays,
            count(*) filter (where metadata->'source_payload'->>'scrobble_eligible' is distinct from 'true') as partial_plays,
            coalesce(sum(measured_listened_seconds),0) as total_listening_seconds
            from integration.listen_history where account_id=%s and library_id=%s
              and measurement_version='rendered-pcm-v1' and finalized=true""",
            (account_id, library_id)).fetchone()
    return {"full_plays": int(row["full_plays"]), "partial_plays": int(row["partial_plays"]),
            "total_listening_seconds": float(row["total_listening_seconds"])}
