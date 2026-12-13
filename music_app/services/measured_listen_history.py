"""Atomic scoped rendered-frame sessions in the existing listen ledger."""
from datetime import datetime, timezone
from contextlib import contextmanager, nullcontext
import hashlib
import json
import math
import uuid

VERSION = "rendered-pcm-v1"
SOURCE = "rendered_local_listen_session"
_SERVER_FIELDS = {
    "id", "recorded_at", "scrobbled", "scrobble_error", "scrobble_retryable",
    "scrobble_reauthentication_required", "scrobble_submission_state",
    "scrobble_retry_count", "scrobble_retry_exhausted", "last_scrobble_attempt_at",
    "scrobbled_at", "sync_problem", "scrobble_verification_failures", "last_scrobble_verification_at",
    # The reload handoff that ended the listen's latest part, and the parts of a continued listen.
    "handoff_id", "listen_parts",
}
# A listen joins the account's most recent one when it plays the same track on the same device from
# within this many seconds of where that one stopped (owner decision 2026-12-11)...
CONTINUATION_POSITION_TOLERANCE_SECONDS = 5.0
# ...and it follows that one's reload handoff, or starts within this many seconds of that one's end.
CONTINUATION_GAP_SECONDS = 120.0
CREDENTIAL_UNAVAILABLE = "Account-scoped Last.fm credential is unavailable"
_HANDOFF_FINGERPRINT_DOMAIN = b"album-haven:playback-handoff-completion:v1:json\0"
NO_HANDOFF_COMPLETION_DIGEST = hashlib.sha256(
    b"album-haven:playback-handoff-completion:v1:null"
).digest()


class MeasuredListenError(ValueError):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def _is_nonnegative_number(value):
    if type(value) not in (int, float) or value < 0:
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def validate_playback_completion(entry):
    """Reject malformed measured-completion JSON before any coercion."""
    if not isinstance(entry, dict):
        raise MeasuredListenError("Invalid playback completion")

    string_fields = (
        "path", "track_ref", "title", "track", "artist", "album", "album_artist",
        "albumArtist", "cover_path", "track_number", "trackNumber", "started_at",
        "ended_at", "completion_reason", "measurement_version", "device_id", "session_id",
        "library_track_id", "canonical_track_id", "canonical_release_id",
        "client_kind", "origin_type", "origin_id", "clientId", "clientSurface",
        "claimToken",
    )
    numeric_fields = (
        "duration_seconds", "duration", "started_at_unix", "timestamp",
        "total_listened_seconds",
        "max_contiguous_seconds",
    )
    measurement_fields = ("measured_listened_seconds", "max_measured_contiguous_seconds")
    boolean_fields = (
        "finalized", "finished_fully", "skipped", "scrobble_eligible", "scrobbled",
    )
    if any(key in entry and type(entry[key]) is not str for key in string_fields):
        raise MeasuredListenError("Invalid playback completion")
    if any(key in entry and not _is_nonnegative_number(entry[key]) for key in numeric_fields):
        raise MeasuredListenError("Invalid playback completion")
    if any(key in entry and not _is_nonnegative_number(entry[key]) for key in measurement_fields):
        raise MeasuredListenError("Invalid listen measurement")
    if "sequence" in entry and (
        type(entry["sequence"]) is not int
        or not 0 <= entry["sequence"] <= 2**63 - 1
    ):
        raise MeasuredListenError("Invalid playback completion")
    if any(key in entry and type(entry[key]) is not bool for key in boolean_fields):
        raise MeasuredListenError("Invalid playback completion")

    if "segments" in entry:
        segments = entry["segments"]
        if type(segments) is not list:
            raise MeasuredListenError("Invalid playback completion")
        for segment in segments:
            if type(segment) is not dict or set(segment) != {"start_seconds", "end_seconds"}:
                raise MeasuredListenError("Invalid playback completion")
            start = segment["start_seconds"]
            end = segment["end_seconds"]
            if (not _is_nonnegative_number(start) or not _is_nonnegative_number(end)
                    or end < start):
                raise MeasuredListenError("Invalid playback completion")

    if "continues" in entry:
        continues = entry["continues"]
        if (type(continues) is not dict or "session_id" not in continues
                or not set(continues) <= {"session_id", "handoff_id"}
                or any(type(value) is not str for value in continues.values())):
            raise MeasuredListenError("Invalid playback completion")

    if "request_origin" in entry:
        origin = entry["request_origin"]
        fields = {"client_kind", "origin_type", "origin_id"}
        if (type(origin) is not dict or set(origin) != fields
                or any(type(origin[key]) is not str for key in fields)):
            raise MeasuredListenError("Invalid playback completion")


def normalize_measurement(entry, *, account_id, library_id):
    if any(type(value) is not int or value <= 0 for value in (account_id, library_id)):
        raise MeasuredListenError("Authenticated listen scope is required")
    if not isinstance(entry, dict) or entry.get("measurement_version") != VERSION:
        raise MeasuredListenError("Unsupported listen measurement")
    item = dict(entry)
    for key in ("device_id", "session_id"):
        item[key] = _listen_id(item.get(key))
    if item.get("continues") is not None:
        item["continues"] = {key: _listen_id(value) for key, value in item["continues"].items()}
        if item["continues"]["session_id"] == item["session_id"]:
            raise MeasuredListenError("Invalid listen identity")
    for key in ("measured_listened_seconds", "max_measured_contiguous_seconds"):
        value = item.get(key)
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise MeasuredListenError("Invalid listen measurement")
        item[key] = float(value)
    if item["max_measured_contiguous_seconds"] > item["measured_listened_seconds"]:
        raise MeasuredListenError("Invalid contiguous listen measurement")
    if type(item.get("sequence")) is not int or item["sequence"] < 0:
        raise MeasuredListenError("Invalid listen sequence")
    if type(item.get("finalized")) is not bool:
        raise MeasuredListenError("Invalid listen finalization")
    try:
        start = datetime.fromisoformat(str(item["started_at"]).replace("Z", "+00:00"))
        if start.tzinfo is None:
            raise ValueError()
    except (ValueError, KeyError):
        raise MeasuredListenError("Invalid listen start time") from None
    item["started_at"] = start.astimezone(timezone.utc).isoformat()
    if item.get("source_provenance") != {"kind": "local_playback", "provider": "album_haven"}:
        raise MeasuredListenError("Invalid listen provenance")
    return item


def _listen_id(value):
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise MeasuredListenError("Invalid listen identity") from None


def seed_provider_state(entry):
    """A listen not yet scrobbled: an eligible one waits for its account's Last.fm session."""
    eligible = bool(entry["scrobble_eligible"])
    return {
        **entry,
        "scrobbled": False,
        "scrobble_error": CREDENTIAL_UNAVAILABLE if eligible else "",
        "scrobble_retryable": eligible,
        "sync_problem": {
            "provider": "lastfm",
            "kind": "scrobble",
            "status": "account_credential_unavailable",
            "message": CREDENTIAL_UNAVAILABLE,
        } if eligible else None,
    }


def playback_handoff_completion_digest(entry):
    """The fingerprint of a [normalize_measurement]-normalized handoff entry, or of none."""
    if entry is None:
        return NO_HANDOFF_COMPLETION_DIGEST
    submitted = {
        key: value for key, value in entry.items()
        if key not in _SERVER_FIELDS and not key.startswith("scrobble_")
    }
    canonical = json.dumps(
        submitted, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(_HANDOFF_FINGERPRINT_DOMAIN + canonical).digest()


def _submitted_fields(value):
    return {key: item for key, item in value.items()
            if key not in _SERVER_FIELDS and not key.startswith("scrobble_")}


def _lock_identity(connection, identity):
    # The transaction-scoped identity lock also serializes first-row creation.
    lock_key = int.from_bytes(hashlib.sha256(identity.encode()).digest()[:8], "big", signed=True)
    connection.execute("select pg_advisory_xact_lock(%s)", (lock_key,))


def _stored_listen(connection, *, account_id, library_id, device_id, session_id):
    return connection.execute("""select * from integration.listen_history
        where account_id=%s and library_id=%s and device_id=%s and session_id=%s
          and measurement_version=%s for update""",
        (account_id, library_id, device_id, session_id, VERSION)).fetchone()


def append_measured(adapter, entry, *, account_id, library_id, connection=None):
    """Stores one measured listen write; returns the stored listen, or None for a continuation that
    joins no listen and is too short to keep on its own."""
    from psycopg.types.json import Jsonb
    item = normalize_measurement(entry, account_id=account_id, library_id=library_id)
    identity = f"{account_id}:{library_id}:{item['device_id']}:{item['session_id']}"
    item["id"] = hashlib.sha256(identity.encode()).hexdigest()
    connection_scope = (nullcontext(connection) if connection is not None
                        else adapter.connect())
    with connection_scope as connection:
        _lock_identity(connection, identity)
        path = str(item.get("path") or item.get("track_ref") or "")
        claimed = str((item.get("canonical_match") or {}).get("library_track_id") or "")
        if claimed and not path:
            track = connection.execute("""select t.id,t.track_key from library.local_tracks t
                where t.library_id=%s and t.id=%s""", (library_id, claimed)).fetchone()
        else:
            track = connection.execute("""select t.id,t.track_key from library.local_tracks t
                join library.local_track_files f on f.track_id=t.id
                where t.library_id=%s and f.private_path=%s""", (library_id, path)).fetchone()
        if track is None or (claimed and claimed != str(track["id"])):
            raise MeasuredListenError("Listen track does not belong to the current library")
        current = _stored_listen(connection, account_id=account_id, library_id=library_id,
                                 device_id=item["device_id"], session_id=item["session_id"])
        if current is None and item.get("continues"):
            joined = _continued_listen(connection, item, track, account_id=account_id, library_id=library_id)
            if joined is not None:
                return _store_part(connection, joined, item, track)
            from music_app.services.listen_history import is_meaningful_listen_session
            if not is_meaningful_listen_session(item):
                return None
        if current is not None and current["metadata"]["source_payload"].get("listen_parts"):
            return _store_part(connection, current, item, track)
        if current is not None:
            previous = dict(current["metadata"]["source_payload"])
            if item["sequence"] < current["last_sequence"]:
                return previous
            if current["track_id"] != track["id"] or any(item.get(key) != previous.get(key)
                    for key in ("started_at", "source_provenance", "measurement_version")):
                raise MeasuredListenError("Listen identity changed", 409)
            if item["sequence"] == current["last_sequence"]:
                if _submitted_fields(item) != _submitted_fields(previous):
                    raise MeasuredListenError("Conflicting listen sequence", 409)
                return previous
            if (item["measured_listened_seconds"] < current["measured_listened_seconds"]
                    or item["max_measured_contiguous_seconds"] < current["max_measured_contiguous_seconds"]
                    or (current["finalized"] and not item["finalized"])):
                raise MeasuredListenError("Listen counters cannot regress", 409)
            # Provider state belongs to the server's exact-row update path.
            for key in _SERVER_FIELDS:
                if key in previous and not (key == "handoff_id" and item.get(key)):
                    item[key] = previous[key]
        item.setdefault("recorded_at", datetime.now(timezone.utc).isoformat())
        metadata = Jsonb({"source_payload": item})
        values = (item["measured_listened_seconds"], item["max_measured_contiguous_seconds"],
                  item["sequence"], item["finalized"], metadata)
        if current is not None:
            connection.execute("""update integration.listen_history set
                measured_listened_seconds=%s,max_measured_contiguous_seconds=%s,
                last_sequence=%s,finalized=%s,metadata=%s where id=%s""", (*values, current["id"]))
        else:
            connection.execute("""insert into integration.listen_history
                (account_id,library_id,track_id,track_key,played_at,source_family,source_entry_id,
                 device_id,session_id,measurement_version,measured_listened_seconds,
                 max_measured_contiguous_seconds,last_sequence,finalized,metadata)
                values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (account_id,library_id,track["id"],track["track_key"],item["started_at"],SOURCE,identity,
                 item["device_id"],item["session_id"],VERSION,*values))
    return item


def _listen_parts(view):
    """The parts a stored listen joined, first to last: its own write alone until one continued it."""
    return [dict(part) for part in view.get("listen_parts") or [_submitted_fields(view)]]


def _continued_listen(connection, item, track, *, account_id, library_id):
    """The stored listen [item] continues, or None. Reads that listen by its identity and the account's
    most recent listen, each one indexed row; never more of the history."""
    device_id, session_id = item["device_id"], item["continues"]["session_id"]
    _lock_identity(connection, f"{account_id}:{library_id}:{device_id}:{session_id}")
    row = _stored_listen(connection, account_id=account_id, library_id=library_id,
                         device_id=device_id, session_id=session_id)
    if row is None or row["track_id"] != track["id"]:
        return None
    view = row["metadata"]["source_payload"]
    parts = _listen_parts(view)
    if any(part["session_id"] == item["session_id"] for part in parts):
        return row
    latest = connection.execute("""select id from integration.listen_history where account_id=%s
        order by played_at desc limit 1""", (account_id,)).fetchone()
    if latest is None or latest["id"] != row["id"]:
        return None
    return row if _continues(parts[-1], view.get("handoff_id"), item) else None


def _continues(last, handoff_id, item):
    """Whether [item] starts where the [last] part stopped, after its handoff or soon after its end."""
    stopped = (last.get("segments") or [{}])[-1].get("end_seconds")
    started = (item.get("segments") or [{}])[0].get("start_seconds")
    if stopped is None or started is None or abs(started - stopped) > CONTINUATION_POSITION_TOLERANCE_SECONDS:
        return False
    if handoff_id and item["continues"].get("handoff_id") == handoff_id:
        return True
    try:
        gap = (datetime.fromisoformat(item["started_at"])
               - datetime.fromisoformat(str(last.get("ended_at") or "").replace("Z", "+00:00"))).total_seconds()
    except (ValueError, TypeError):
        return False
    return 0 <= gap <= CONTINUATION_GAP_SECONDS


def _store_part(connection, row, item, track):
    """Stores [item] as its part of the continued listen [row]: one row whose counters sum its parts."""
    from psycopg.types.json import Jsonb
    if row["track_id"] != track["id"]:
        raise MeasuredListenError("Listen identity changed", 409)
    view = dict(row["metadata"]["source_payload"])
    parts = _listen_parts(view)
    submitted = _submitted_fields(item)
    index = next((index for index, part in enumerate(parts) if part["session_id"] == item["session_id"]), None)
    if index is None:
        parts.append(submitted)
    else:
        part = parts[index]
        if item["sequence"] < part["sequence"]:
            return view
        if any(item.get(key) != part.get(key) for key in ("started_at", "source_provenance", "measurement_version")):
            raise MeasuredListenError("Listen identity changed", 409)
        if item["sequence"] == part["sequence"]:
            if submitted != part:
                raise MeasuredListenError("Conflicting listen sequence", 409)
            return view
        if (item["measured_listened_seconds"] < part["measured_listened_seconds"]
                or item["max_measured_contiguous_seconds"] < part["max_measured_contiguous_seconds"]
                or (part["finalized"] and not item["finalized"])):
            raise MeasuredListenError("Listen counters cannot regress", 409)
        parts[index] = submitted
    joined = _joined_listen(view, parts, handoff_id=item.get("handoff_id"))
    connection.execute("""update integration.listen_history set
        measured_listened_seconds=%s,max_measured_contiguous_seconds=%s,
        last_sequence=%s,finalized=%s,metadata=%s where id=%s""",
        (joined["measured_listened_seconds"], joined["max_measured_contiguous_seconds"],
         parts[0]["sequence"], joined["finalized"], Jsonb({"source_payload": joined}), row["id"]))
    return joined


def _joined_listen(view, parts, *, handoff_id):
    """One listen of [parts]: the first part's identity and start, every part's heard seconds, and
    the latest part's end. Its scrobble state is the stored listen's; it becomes eligible once the
    parts together reach Last.fm's point."""
    from music_app.services.lastfm_listen_sync import playback_scrobble_threshold_seconds
    first, last = parts[0], parts[-1]
    heard = sum(part["measured_listened_seconds"] for part in parts)
    joined = {**first, **{key: value for key, value in view.items()
                          if key in _SERVER_FIELDS or key.startswith("scrobble_")}}
    joined.update({
        "measured_listened_seconds": heard,
        "max_measured_contiguous_seconds": max(part["max_measured_contiguous_seconds"] for part in parts),
        "total_listened_seconds": sum(float(part.get("total_listened_seconds") or 0) for part in parts),
        "max_contiguous_seconds": max(float(part.get("max_contiguous_seconds") or 0) for part in parts),
        "segments": [segment for part in parts for segment in part.get("segments") or []],
        "ended_at": next((part["ended_at"] for part in reversed(parts) if part.get("ended_at")), ""),
        "finished_fully": bool(last.get("finished_fully")),
        "skipped": bool(last.get("skipped")),
        "completion_reason": str(last.get("completion_reason") or ""),
        # A finalized part stays counted while a later part plays on.
        "finalized": any(part["finalized"] for part in parts),
        "listen_parts": parts,
    })
    threshold = playback_scrobble_threshold_seconds(first.get("duration_seconds"))
    joined["scrobble_eligible"] = threshold > 0 and heard >= threshold
    if joined["scrobble_eligible"] and not view.get("scrobble_eligible") and not view.get("scrobbled"):
        joined = seed_provider_state(joined)
    if handoff_id:
        joined["handoff_id"] = handoff_id
    return joined


def load_measured(connection, *, account_id, library_id, device_id, session_id):
    row = connection.execute("""select metadata from integration.listen_history
        where account_id=%s and library_id=%s and device_id=%s and session_id=%s
          and measurement_version=%s""",
        (account_id, library_id, device_id, session_id, VERSION)).fetchone()
    if row is None:
        raise MeasuredListenError("Persisted listen completion is unavailable", 409)
    return dict(row["metadata"]["source_payload"])


def provider_lock_key(*, account_id, library_id, device_id, session_id):
    """The advisory lock that serializes Last.fm submission of one measured listen."""
    identity = f"provider:{account_id}:{library_id}:{device_id}:{session_id}"
    return int.from_bytes(hashlib.sha256(identity.encode()).digest()[:8], "big", signed=True)


@contextmanager
def measured_provider_guard(config, *, account_id, library_id, device_id, session_id):
    from music_app.services.listen_history_postgres import PostgresListenHistoryAdapter
    lock_key = provider_lock_key(account_id=account_id, library_id=library_id,
                                 device_id=device_id, session_id=session_id)
    with PostgresListenHistoryAdapter(config).connect() as connection:
        connection.execute("select pg_advisory_xact_lock(%s)", (lock_key,))
        yield connection
