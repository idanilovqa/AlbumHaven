"""Works out what songs sound like, in the background, for the songs the matcher asked for
(lastfm_history_store.want_fingerprints): first a digest of the audio data, which shows copies of one file and takes a
fraction of a second, then a fingerprint, which shows other encodings of it too. One file at a time, a few seconds per run, resting as long as it worked.

Each finished file is one short transaction that also notes its artists as changed, so the next Last.fm refresh
matches their plays again; the artists' listens are divided anew at the end of the run."""
from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

from music_app.services.audio_digest import audio_digest
from music_app.services.audio_fingerprint import FINGERPRINT_VERSION, FingerprintUnavailable, fingerprint_file

FINGERPRINT_JOB_KIND = "lastfm.fingerprints"
# A run starts no further file after this long, or after this many.
RUN_SECONDS = 10
RUN_FILES = 25
# Digests come first, for at most this part of a run.
DIGEST_SECONDS = 6
DIGEST_FILES = 100
# With nothing to do, the next look is this much later.
IDLE_SECONDS = 10 * 60
MIN_REST_SECONDS = 1
# After scrobble, import and catalogue work.
PRIORITY = 300
# A file that could not be read (a drive that is away, a broken file) is tried again after these; the last repeats.
RETRY_AFTER = (timedelta(hours=1), timedelta(days=1), timedelta(days=7))
# Gives up before Postgres' deadlock check, so a library save it meets is never the one cancelled.
_LOCK_TIMEOUT = "set local lock_timeout = '500ms'"


class FingerprintStarter:
    """The worker process's owner of the work: starting it queues the first run."""

    def __init__(self, config: Any) -> None:
        self._config = config

    def start(self) -> None:
        _queue(self._config)

    def stop(self) -> None:
        """The queued run waits in Postgres for the next start; nothing to stop here."""


def _queue(config: Any, delay_seconds: float = 0.0) -> None:
    from music_app.worker import enqueue

    enqueue(config, FINGERPRINT_JOB_KIND, dedupe_key="all", priority=PRIORITY, delay_seconds=delay_seconds)


def run_fingerprint_job(context) -> None:
    from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable
    from music_app.worker import web_runs_background
    from music_app.worker.runner import JobStopped

    # Never in the process that serves pages. The next start of a worker process queues it again.
    if web_runs_background(context.config):
        return
    rest = IDLE_SECONDS
    started = time.monotonic()
    try:
        digests = _make_digests(context, started)
        executable = resolve_ffmpeg_executable()
        if executable is None:
            context.logger.warning("Songs cannot be compared by sound: ffmpeg was not found.")
        fingerprints = executable is not None and _work(context, executable, started)
        if digests or fingerprints:
            rest = max(MIN_REST_SECONDS, time.monotonic() - started)
    except JobStopped:
        raise
    except Exception:
        # A failed run never ends the work: the next one starts from the stored rows.
        context.logger.exception("Working out what songs sound like failed.")
    _queue(context.config, rest)


def _make_digests(context, started: float) -> int:
    """Makes the digests that are missing, within a run's limits; says how many files it finished."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url

    tried = done = 0
    with leased_connection(database_url(context.config), workload=DATABASE_WORKLOAD) as connection:
        files = files_without_digest(connection, DIGEST_FILES)
        connection.commit()
        for file in files:
            if tried and time.monotonic() - started >= DIGEST_SECONDS:
                break
            tried += 1
            context.checkpoint()
            try:
                digest = audio_digest(file["private_path"])
            except OSError:
                # The drive is away or another program holds the file: it waits behind the others.
                connection.execute("update integration.lastfm_track_fingerprints set updated_at = now() "
                                   "where track_file_id = %s", (file["track_file_id"],))
                connection.commit()
                continue
            save_digest(connection, file, digest)
            connection.commit()
            done += 1
    return done


def files_without_digest(connection: Any, limit: int) -> list[dict[str, Any]]:
    return connection.execute(_FILES_SQL.format(where="sound_hash is null", order="sound.updated_at, track_file_id"), (limit,)).fetchall()


def save_digest(connection: Any, file: dict[str, Any], digest: bytes) -> None:
    """Stores a file's digest, unless the file changed while it was read. When another file has the same one, the
    artist's plays are matched again. The caller commits."""
    connection.execute(_LOCK_TIMEOUT)
    copies = bool(digest) and connection.execute(
        "select 1 from integration.lastfm_track_fingerprints where sound_hash = %s limit 1", (digest,)).fetchone()
    connection.execute(
        """update integration.lastfm_track_fingerprints sound set sound_hash = %s, updated_at = now()
           from library.local_track_files files
           where sound.track_file_id = %s and files.id = sound.track_file_id
             and (files.file_size_bytes, files.modified_at) is not distinct from (%s::bigint, %s::timestamptz)""",
        (digest, file["track_file_id"], file["file_size_bytes"], file["modified_at"]))
    if copies:
        _note_changed_artists(connection, file)


def _work(context, executable: str, started: float) -> int:
    """Finishes the files that are due, within a run's limits; says how many it tried."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url

    tried, artist_ids = 0, set()
    with leased_connection(database_url(context.config), workload=DATABASE_WORKLOAD) as connection:
        due = due_files(connection, RUN_FILES)
        # No transaction is open while a file is decoded.
        connection.commit()
        for file in due:
            if tried and time.monotonic() - started >= RUN_SECONDS:
                break
            context.checkpoint()
            try:
                fingerprint = fingerprint_file(file["private_path"], executable, context.checkpoint)
            except (FingerprintUnavailable, OSError) as failure:
                save_failure(connection, file, str(failure) if isinstance(failure, FingerprintUnavailable)
                             else type(failure).__name__)
            else:
                artist_ids.update(save_fingerprint(connection, file, fingerprint))
            connection.commit()
            tried += 1
            context.progress(phase="fingerprints", files_done=tried)
        _divide_listens(context, connection, sorted(artist_ids))
    return tried


_FILES_SQL = """
    select sound.track_file_id, sound.attempts, files.private_path, files.file_size_bytes, files.modified_at,
           tracks.library_id, tracks.artist_id, albums.artist_id as album_artist_id
    from (select * from integration.lastfm_track_fingerprints sound where {where} order by {order} limit %s) sound
    join library.local_track_files files on files.id = sound.track_file_id
    join library.local_tracks tracks on tracks.id = files.track_id
    left join library.local_albums albums on albums.id = tracks.album_id
    order by {order}"""


def due_files(connection: Any, limit: int) -> list[dict[str, Any]]:
    """The files to work on, each with the size and time the library knows it by."""
    return connection.execute(
        _FILES_SQL.format(where="due_at <= now()", order="due_at, track_file_id"), (limit,)).fetchall()


def save_fingerprint(connection: Any, file: dict[str, Any], fingerprint: bytes) -> set[int]:
    """Stores a file's fingerprint and notes its artists as changed; says which they are. The caller commits."""
    connection.execute(_LOCK_TIMEOUT)
    artist_ids = _note_changed_artists(connection, file)
    _save(connection, file, fingerprint=fingerprint, attempts=0, error=None, retry=None)
    return artist_ids


def _note_changed_artists(connection: Any, file: dict[str, Any]) -> set[int]:
    artist_ids = {file["artist_id"], file["album_artist_id"]} - {None}
    connection.execute(
        """insert into integration.lastfm_changed_artists (library_id, artist_id)
           select %s, artist_id from unnest(%s::bigint[]) artist_id
           on conflict (library_id, artist_id) do update set changed_at = now()""",
        (file["library_id"], sorted(artist_ids)))
    return artist_ids


def save_failure(connection: Any, file: dict[str, Any], error: str) -> None:
    connection.execute(_LOCK_TIMEOUT)
    attempts = file["attempts"] + 1
    _save(connection, file, fingerprint=None, attempts=attempts, error=error,
          retry=RETRY_AFTER[min(attempts, len(RETRY_AFTER)) - 1])


def _save(connection: Any, file: dict[str, Any], *, fingerprint: bytes | None, attempts: int, error: str | None,
          retry: timedelta | None) -> None:
    """Under the size and time the file had when it was read; if they changed meanwhile, it stays due."""
    connection.execute(
        """update integration.lastfm_track_fingerprints sound
           set version = %s, file_size_bytes = %s, modified_at = %s, fingerprint = %s, attempts = %s, last_error = %s,
               due_at = now() + %s::interval, updated_at = now()
           from library.local_track_files files
           where sound.track_file_id = %s and files.id = sound.track_file_id
             and (files.file_size_bytes, files.modified_at) is not distinct from (%s::bigint, %s::timestamptz)""",
        (FINGERPRINT_VERSION, file["file_size_bytes"], file["modified_at"], fingerprint, attempts, error, retry,
         file["track_file_id"], file["file_size_bytes"], file["modified_at"]))


def _divide_listens(context, connection: Any, artist_ids: list[int]) -> None:
    """Everyone's listens of these artists' songs, for those Last.fm pages were read for."""
    from music_app.services.lastfm_popularity import recalculate_artist

    for row in connection.execute(
            "select distinct artist_id from integration.lastfm_artist_page_links where artist_id = any(%s) "
            "order by artist_id", (artist_ids,)).fetchall():
        context.checkpoint()
        recalculate_artist(connection, row["artist_id"])
        connection.commit()
