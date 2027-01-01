"""The import and sync of an account's foobar2000 statistics, as a background job.

A run reads the chosen database and statistics file when they changed, and keeps a song that both of them name as one
record. It stores what changed, matches new records to library songs, and decides again, for the songs touched, which
plays another source also saw. Nothing read is shown or applied before the account accepts the preview. foobar2000's
files are only read here; `foobar_write_back` writes."""
from __future__ import annotations

import hashlib
import json
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timezone
from dataclasses import replace
from pathlib import Path, PureWindowsPath
from typing import Any
from zoneinfo import ZoneInfo

from music_app.services import foobar_store as store
from music_app.services import lastfm_history_store as lastfm_store
from music_app.services import saved_lists
from music_app.services.foobar_database import (
    read_custom_database, read_foobar_folder, read_index_file, read_song_files)
from music_app.services.foobar_exports import RECORD_ID, read_text_export, read_xml_export
from music_app.services.foobar_files import (
    DATABASE, DATABASE_FILES, EXPORT_KINDS, METADB, STATISTICS, FoobarSourceError, clear_uploads, database_kind,
    locate, save_part, statistics_kind, upload_folder, uploaded_file)
from music_app.services.foobar_play_times import find_hour_correction
from music_app.services.foobar_statistics import FoobarBusyError, FoobarFormatError, FoobarSource
from music_app.services.lastfm_play_matching import Play, PlayMatcher, name_key
from music_app.services.play_reconciliation import OtherPlay, RecordingPlays, reconcile

SYNC_JOB_KIND = "foobar.sync"
REMOVING = "removing"
# A synced source is looked at this often; it is read only when its files changed.
SYNC_SECONDS = 60
# foobar2000 saves in bursts: a source is read once it has been quiet this long.
QUIET_SECONDS = 20
BUSY_RETRY_SECONDS = 30
# A run that reads looks this often whether the account cancelled it or chose something else meanwhile.
CHOICE_CHECK_SECONDS = 1.0
# A removal takes the records away this many at a time, and says how far it is after each part.
REMOVE_BATCH = 5000
# The list of songs not found shows this many, the most played first.
MISSING_LIMIT = 2000
# Last.fm accepts a scrobble up to two weeks after the play.
LATE_SCROBBLE_SECONDS = 15 * 86400
# A song's foobar2000 numbers, in the order its row keeps them.
_TOTALS = ("foobar_plays", "undated", "only_foobar", "shared", "uncertain")
# The page shows these, never a path or the database's own error text.
SOURCE_UNREADABLE = "Album Haven could not read this foobar2000 source."
SOURCE_MISSING = "The chosen foobar2000 file was not found."
NAMELESS_STATISTICS = ("This statistics file names its songs by number only. Choose foobar2000's database "
                       "(metadb.sqlite) too: it knows which files they are.")
# The key of a record foo_customdb counts by its names; every other record is of foobar2000's own statistics.
NAMED_KEY = "names:"
# Where the source's row keeps each of its two files, the statistics first: where both rate a song, the database,
# read last, decides.
_INPUTS = ((STATISTICS, "statistics_kind", "statistics_location", "statistics_uploaded", "statistics_stamp"),
           (DATABASE, "kind", "location", "uploaded", "source_stamp"))
# So many different places of the music are looked in for a path the library writes another way.
_LIBRARY_ROOTS = 4
# A run's work is for these values of the source's row; the account may change them meanwhile.
_CHOICE = ("phase", "zone", "read_at", "imported_at", *(name for _role, *names, _stamp in _INPUTS for name in names))


class _AddedFileUnreadable(FoobarFormatError):
    """A file added to an accepted import cannot be read, or is gone. `role` says which."""

    def __init__(self, role: str, error: Exception) -> None:
        super().__init__(str(error) if isinstance(error, FoobarFormatError) else "")
        self.role = role


class _ChoiceChanged(Exception):
    """The account cancelled the read or chose something else while a run worked on it: the run ends there and
    what it read is dropped, so what was asked for next does not wait for a read nobody wants."""


def _watch_choice(connection: Any, source: dict[str, Any]) -> Callable[[], None]:
    """A check a run calls between the parts of its work: it ends the run once the source's row is no longer what
    the run began with. The row is read by its key, at most every CHOICE_CHECK_SECONDS."""
    looked = [time.monotonic()]

    def check() -> None:
        if time.monotonic() - looked[0] < CHOICE_CHECK_SECONDS:
            return
        looked[0] = time.monotonic()
        current = store.load_source(connection, source["account_id"])
        if current is None or any(current[name] != source[name] for name in _CHOICE):
            raise _ChoiceChanged

    return check


def choose_source(config: Any, account_id: int, library_id: int, zone: str, *, database: str = "", statistics: str = "",
                  uploads: Sequence[str] = ()) -> None:
    """Reads a database, a statistics file or both for their preview, in place of files that were not imported. A
    file the import does not have yet can also be added to it. `uploads` names the files the browser sent."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url, enqueue

    folder = upload_folder(database_url(config), account_id)
    chosen = {DATABASE: _typed_path(database), STATISTICS: _typed_path(statistics)}
    sent = dict(uploaded_file(folder, name) for name in uploads)
    if DATABASE in sent:
        # One of the two databases sent for an earlier choice does not belong to this one.
        for name in set(DATABASE_FILES) - {name.lower() for name in uploads}:
            (folder / DATABASE / name).unlink(missing_ok=True)
    if (folder / DATABASE / METADB).is_file() and DATABASE in sent:
        sent[DATABASE] = folder / DATABASE / METADB  # customdb_sqlite.db came with it
    fields: dict[str, object] = {}
    for role, kind, location, uploaded, _stamp in _INPUTS:
        path = sent.get(role) or chosen[role]
        if path is not None:
            try:
                fields[kind], place = (database_kind if role == DATABASE else statistics_kind)(path)
            except FoobarSourceError:
                if role in sent:
                    clear_uploads(folder, role)
                raise
            if role not in sent:
                clear_uploads(folder, role)
            fields[location], fields[uploaded] = str(place), role in sent
    if not fields:
        raise FoobarSourceError("Choose foobar2000's database, a playback statistics file, or both.")
    try:
        ZoneInfo(zone)
    except Exception as error:
        raise FoobarSourceError("This time zone is not known. Use a name like Europe/Riga.") from error
    with leased_connection(database_url(config), workload=DATABASE_WORKLOAD) as connection:
        source = store.load_source(connection, account_id)
        if source and source["phase"] == REMOVING:
            raise FoobarSourceError("The foobar2000 history is still being removed.")
        if source and source["imported_at"]:
            # A file chosen in place of one the import read is read in its turn. What was imported stays: a read
            # only ever adds to it.
            for _role, kind, _location, _uploaded, stamp in _INPUTS:
                if kind in fields and source[kind]:
                    fields[stamp] = ""
            if source["phase"] == "failed":
                fields |= {"phase": "reading", "last_error": None}
            store.save_source(connection, account_id, **fields)
        else:
            store.replace_source(connection, account_id, library_id, zone, **fields)
        connection.commit()
    enqueue(config, SYNC_JOB_KIND, dedupe_key=str(account_id), payload={"account_id": account_id})


def locate_file(config: Any, account_id: int, name: str, size: int, samples: list[str]) -> str:
    """The path on this computer of the file the browser chose, or nothing."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url

    with leased_connection(database_url(config)) as connection:
        source = store.load_source(connection, account_id) or {}
    known = [Path(place) for place in (source.get("location"), source.get("statistics_location")) if place]
    found = locate(name, size, samples, [folder for place in known for folder in (place, place.parent)])
    return str(found or "")


def save_upload(config: Any, account_id: int, name: str, offset: int, part: bytes) -> None:
    from music_app.worker import database_url

    save_part(upload_folder(database_url(config), account_id), name, offset, part)


def _typed_path(text: str) -> Path | None:
    text = text.strip().strip('"')
    return Path(text) if text else None


def change_source(config: Any, account_id: int, **fields: object) -> bool:
    """Accepts the preview or switches sync, and has the next run act on it. False when the source does not
    allow it: a preview is accepted once it is read, sync needs an accepted import with a file on this computer, and
    backward sync needs sync and foobar2000's own database."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url, enqueue

    with leased_connection(database_url(config), workload=DATABASE_WORKLOAD) as connection:
        source = store.load_source(connection, account_id)
        if source is None:
            return False
        if fields.get("phase") != REMOVING and (source["phase"] == REMOVING or (
                "imported_at" in fields and (source["read_at"] is None or source["imported_at"] is not None)) or (
                "sync_enabled" in fields and (source["imported_at"] is None or fields["sync_enabled"] and not _followed(source))) or (
                fields.get("write_back_enabled") and not (
                    _writable(source) and fields.get("sync_enabled", source["sync_enabled"])))):
            return False
        store.save_source(connection, account_id, **fields)
        connection.commit()
    enqueue(config, SYNC_JOB_KIND, dedupe_key=str(account_id), payload={"account_id": account_id})
    return True


def _followed(source: dict[str, Any]) -> bool:
    """Whether any of the source's files is on this computer, where its changes can be seen."""
    return any(source[kind] and not source[uploaded] for _role, kind, _location, uploaded, _stamp in _INPUTS)


def _writable(source: dict[str, Any]) -> bool:
    return source["kind"] == "folder" and not source["uploaded"]


def remove_source(config: Any, account_id: int) -> None:
    """Has the worker remove the foobar2000 history from the library: its plays leave the counts, what it wrote on
    songs that nobody changed since is removed, and its rows go, the chosen files with them."""
    change_source(config, account_id, phase=REMOVING, sync_enabled=False, write_back_enabled=False)


def disconnect_source(config: Any, account_id: int) -> None:
    """Forgets where foobar2000's files are and stops following them. Everything imported from them stays: plays,
    ratings and loved songs. A source that was never imported holds nothing of the account's, so it goes whole."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url, enqueue

    with leased_connection(database_url(config), workload=DATABASE_WORKLOAD) as connection:
        source = store.load_source(connection, account_id)
        if source is None or source["phase"] == REMOVING:
            return
        if source["imported_at"] is None:
            store.save_source(connection, account_id, phase=REMOVING, sync_enabled=False, write_back_enabled=False)
        else:
            store.save_source(
                connection, account_id, sync_enabled=False, write_back_enabled=False, last_error=None,
                # A run settles what a failed read left undone, and says so on the page meanwhile.
                phase="reading" if source["phase"] == "failed" else source["phase"],
                **{name: value for _role, kind, location, uploaded, stamp in _INPUTS
                   for name, value in ((kind, None), (location, None), (uploaded, False), (stamp, ""))})
        connection.commit()
    if source["imported_at"] is not None:
        clear_uploads(upload_folder(database_url(config), account_id))
    enqueue(config, SYNC_JOB_KIND, dedupe_key=str(account_id), payload={"account_id": account_id})


def compare_with_lastfm(connection: Any, account_id: int) -> None:
    """Has the foobar2000 plays stored so far compared with a Last.fm history that just changed, in the caller's
    transaction: whichever was imported first, no page counts a play of both twice. foobar2000's files are not
    read, so it works while they are gone or no longer followed."""
    source = store.load_source(connection, account_id)
    if source and source["read_at"] is not None and source["phase"] != REMOVING:
        _compare_with_lastfm(connection, source)


def run_sync_job(context) -> None:
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url, enqueue
    from music_app.worker.runner import JobStopped

    account_id = int(context.payload["account_id"])
    with leased_connection(database_url(context.config), workload=DATABASE_WORKLOAD) as connection:
        source = store.load_source(connection, account_id)
        if source is None:
            return
        delay: float | None = SYNC_SECONDS if source["sync_enabled"] and source["imported_at"] else None
        try:
            delay = _run(context, connection, source) or delay
        except JobStopped:
            raise
        except _ChoiceChanged:
            connection.rollback()
            delay = 1
        except FoobarBusyError:
            connection.rollback()
            delay = BUSY_RETRY_SECONDS
        except Exception as error:
            # Recorded for the page and tried again while sync is on; nothing half-read is kept.
            connection.rollback()
            missing = isinstance(error, FileNotFoundError) or isinstance(error.__cause__, FileNotFoundError)
            removing = source["phase"] == REMOVING
            dropped: dict[str, object] = {}
            if removing:
                delay = BUSY_RETRY_SECONDS
            elif isinstance(error, _AddedFileUnreadable):
                # The import goes on without the file that was to be added to it, and another can be chosen.
                dropped = {name: value for role, kind, location, uploaded, _stamp in _INPUTS if role == error.role
                           for name, value in ((kind, None), (location, None), (uploaded, False))}
                delay = SYNC_SECONDS
            if _is_as_chosen(connection, source):
                store.save_source(connection, account_id, phase=REMOVING if removing else "failed", last_error=(
                    SOURCE_MISSING if missing else f"{SOURCE_UNREADABLE} {error}".strip()
                    if isinstance(error, (FoobarFormatError, FoobarSourceError)) else SOURCE_UNREADABLE), **dropped)
            else:
                delay = 1
            connection.commit()
            if dropped:
                clear_uploads(upload_folder(database_url(context.config), account_id), error.role)
            if not isinstance(error, (FoobarFormatError, FoobarSourceError, OSError)):
                context.logger.exception("The foobar2000 sync of account %s failed.", account_id)
    if delay is not None:
        enqueue(context.config, SYNC_JOB_KIND, dedupe_key=str(account_id), payload={"account_id": account_id},
                delay_seconds=delay)


def _is_as_chosen(connection: Any, source: dict[str, Any]) -> bool:
    """Whether the source still is what this run began with; its row is then held until the run's commit."""
    current = store.load_source(connection, source["account_id"], lock=True)
    return current is not None and all(current[name] == source[name] for name in _CHOICE)


def _run(context, connection: Any, source: dict[str, Any]) -> float | None:
    """One run. Says after how many seconds to look again when that is sooner than usual."""
    from music_app.services import foobar_taste, foobar_write_back
    from music_app.worker import database_url

    account_id, library_id = source["account_id"], source["library_id"]
    if source["phase"] == REMOVING:
        # The page follows these steps as it follows a read's.
        context.show(step="removing_taste")
        foobar_taste.undo(connection, account_id)
        context.show(step="removing_lastfm")
        _rematch_lastfm(connection, account_id, library_id, store.unsettle_lastfm_plays(connection, account_id))
        total, done = store.count_records(connection, account_id), 0
        context.show(step="removing_plays", processed=done, total=total)
        while removed := store.delete_records(connection, account_id, REMOVE_BATCH):
            done += removed
            context.show(step="removing_plays", processed=done, total=total)
            context.checkpoint()
        store.delete_source(connection, account_id)
        saved_lists.forget_covers(connection, account_id, None)
        connection.commit()
        clear_uploads(upload_folder(database_url(context.config), account_id))
        return None
    imported = source["imported_at"] is not None
    writes_back = imported and source["write_back_enabled"] and _writable(source)
    first = source["read_at"] is None
    if not first and _compare_with_lastfm(connection, source):
        if not _is_as_chosen(connection, source):
            connection.rollback()
            return 1
        # Kept whatever becomes of the source below.
        source = store.load_source(connection, account_id)
        connection.commit()
    if writes_back:
        foobar_write_back.settle_interrupted(connection, account_id, Path(source["location"]))
    read_now = False
    changed_records: list[int] | None = []
    held_before: Counter[str] = Counter()
    files, waits = _changed_files(source)
    if waits and not first:
        return QUIET_SECONDS
    love_tracks: list[int] = []
    # Saved at the end, so the account's own choice never waits for the run and is never written over by it.
    changes: dict[str, object] = {}
    new_file = False
    still_chosen = _watch_choice(connection, source)

    def show(step: str, done: int, total: int) -> None:
        context.show(step=step, processed=done, total=total)
        still_chosen()

    for role, kind, file, seen, stamp in files:
        context.show(step=role)
        try:
            # A rolling "latest" export and its dated copy hold the same bytes: the same content is not read again.
            content = hashlib.sha1(file.read_bytes()).hexdigest() if role == STATISTICS else ""
            changes[stamp] = f"{seen}#{content}"
            if content and content == source[stamp].rpartition("#")[2]:
                continue
            read = _read(source, kind, file, lambda done, total: show(role, done, total))
        except (FoobarFormatError, OSError) as error:
            if _reads_on_without(source, role, stamp):
                continue
            if imported and not source[stamp]:
                raise _AddedFileUnreadable(role, error) from error
            raise
        new_file = new_file or not source[stamp]
        still_chosen()
        correction = find_hour_correction(read.songs, ZoneInfo(source["zone"]))
        context.show(step=role, saving=len(read.songs))
        ids, before = _store_records(connection, source, role, read, correction, changed_records)
        changed_records += ids
        held_before.update(before)
        if role == DATABASE:
            foobar_write_back.store_echoes(connection, account_id)
            love_tracks = foobar_taste.save_loves(connection, account_id, read.loves)
        read_now = True
        context.checkpoint()
    if read_now:
        changes["read_at"] = datetime.now(timezone.utc)
        stored_records = changed_records = list(dict.fromkeys(changed_records))
        still_chosen()
        context.show(step="matching", total=len(stored_records))
        _match_records(connection, source, new_file, lambda done, total: show("matching", done, total))
        if first:
            changed_records = None
    changed_tracks = None if changed_records is None else store.matched_track_ids(
        connection, account_id, changed_records) if changed_records else []
    if read_now:
        still_chosen()
        context.show(step="comparing")
        if first:
            counted_at, matched_at = store.lastfm_counted(connection, account_id)
            preview = {**_reconcile(connection, account_id, library_id, None, settle=imported),
                       **store.summary(connection, account_id)}
            changes |= {"lastfm_counted_at": counted_at, "lastfm_matched_at": matched_at}
        else:
            preview = _added(source["preview"], _reconcile(
                connection, account_id, library_id, changed_tracks, settle=imported))
            held = store.summary(connection, account_id, stored_records)
            preview = _added(preview, {name: held[name] - held_before[name] for name in held})
        changes["preview"] = preview
        foobar_taste.observe(
            connection, account_id, library_id, None if changed_tracks is None else [*changed_tracks, *love_tracks])
    if imported and source["phase"] != "ready":
        # The preview was just accepted: the pairs found while it was a preview settle their Last.fm plays now.
        _rematch_lastfm(connection, account_id, library_id, store.settle_lastfm_plays(connection, account_id, None))
        saved_lists.forget_covers(connection, account_id, None)
    if imported and (read_now or source["phase"] != "ready"):
        # After a read, and once when the preview is accepted.
        context.show(step="applying")
        foobar_taste.apply(connection, account_id, library_id)
    phase = "ready" if source["imported_at"] else "preview"
    if source["phase"] != phase or source["last_error"]:
        changes |= {"phase": phase, "last_error": None}
    if changes:
        if not _is_as_chosen(connection, source):
            connection.rollback()
            return 1
        store.save_source(connection, account_id, **changes)
    connection.commit()
    if imported and (source["phase"] != phase or read_now):
        for role, _kind, _location, uploaded, _stamp in _INPUTS:
            if source[uploaded]:
                clear_uploads(upload_folder(database_url(context.config), account_id), role)
    if writes_back:
        # It may have been switched off during the run.
        source = store.load_source(connection, account_id)
        if source and source["write_back_enabled"] and source["phase"] != REMOVING:
            foobar_write_back.run(context, connection, source)
    return None


def _added(preview: dict[str, int] | None, change: dict[str, int]) -> dict[str, int]:
    preview = preview or {}
    return {**preview, **{name: preview.get(name, 0) + value for name, value in change.items()}}


def _compare_with_lastfm(connection: Any, source: dict[str, Any]) -> bool:
    """Compares the stored foobar2000 plays with a Last.fm history that changed since; False when it did not."""
    account_id, library_id, settle = source["account_id"], source["library_id"], source["imported_at"] is not None
    counted_at, matched_at = store.lastfm_counted(connection, account_id)
    known_counted = source["lastfm_counted_at"]
    if counted_at == known_counted:
        return False
    if None in (counted_at, known_counted) or matched_at != source["lastfm_matched_at"]:
        # Last.fm's first import, or it matched its whole history again: every song foobar2000 knows is compared.
        preview = {**(source["preview"] or {}), **_reconcile(connection, account_id, library_id, None, settle=settle)}
    else:
        # A Last.fm update matches again the artists it heard since; a scrobble can arrive two weeks late.
        preview = _added(source["preview"], _reconcile(
            connection, account_id, library_id, store.tracks_of_artists_heard_since(
                connection, account_id, int(known_counted.timestamp()) - LATE_SCROBBLE_SECONDS), settle=settle))
    store.save_source(connection, account_id, lastfm_counted_at=counted_at, lastfm_matched_at=matched_at,
                      preview=preview)
    return True


def _changed_files(source: dict[str, Any]) -> tuple[list[tuple[str, str, Path, str, str]], bool]:
    """The source's files to read now, each as (role, kind, file, its names, sizes and times as one text, the column
    keeping that text), and whether one is still being written. A file is read once, and again after it changed
    while sync is on; an uploaded one only once."""
    found, waits = [], False
    for role, kind, location, uploaded, stamp in _INPUTS:
        if not source[kind] or source[stamp] and (source[uploaded] or not source["sync_enabled"]):
            continue
        try:
            file, files = _files_of(source, kind, Path(source[location]), watched=bool(source[stamp]))
            stats = [item.stat() for item in files]
        except OSError as error:
            if _reads_on_without(source, role, stamp):
                continue
            if source["imported_at"] and not source[stamp]:
                raise _AddedFileUnreadable(role, error) from error
            raise
        seen = "|".join(f"{item.name}:{stat.st_size}:{stat.st_mtime_ns}" for item, stat in zip(files, stats))
        if seen != source[stamp].rpartition("#")[0]:
            found.append((role, source[kind], file, seen, stamp))
            waits |= datetime.now().timestamp() - max(stat.st_mtime for stat in stats) < QUIET_SECONDS
    return found, waits


def _reads_on_without(source: dict[str, Any], role: str, stamp: str) -> bool:
    """Whether a file that cannot be read now is left as it was read before: a statistics file, beside a database."""
    return role == STATISTICS and bool(source["kind"] and source[stamp])


def _files_of(source: dict[str, Any], kind: str, file: Path, *, watched: bool) -> tuple[Path, list[Path]]:
    """What to read for a chosen file or folder, and the files whose change means reading it again."""
    if source[kind] == "folder":
        files = [file / name for name in DATABASE_FILES if (file / name).is_file()]
        if not files:
            raise FileNotFoundError(file)
        return file, files
    # An export that is synced on its own: the newest file of its kind in the folder stands for it, once it was read.
    if watched and source["sync_enabled"] and not source["kind"] and source[kind] in EXPORT_KINDS.values() and file.parent.is_dir():
        file = max((item for item in file.parent.iterdir()
                    if item.is_file() and EXPORT_KINDS.get(item.suffix.lower()) == source[kind]),
                   key=lambda item: item.stat().st_mtime_ns, default=file)
    return file, [file]


def _read(source: dict[str, Any], kind: str, file: Path, progress: Callable[[int, int], None]) -> FoobarSource:
    if kind == "folder":
        return read_foobar_folder(file, ZoneInfo(source["zone"]), progress)
    if kind == "customdb":
        return read_custom_database(file, ZoneInfo(source["zone"]))
    if kind == "text":
        return read_text_export(file, ZoneInfo(source["zone"]))
    # XML exports and index files name songs by number only: the chosen database, or one beside the file, knows them.
    database = next((folder for folder in (Path(source["location"] or ""), file.parent, file.parent.parent)
                     if (folder / METADB).is_file()), None)
    if database is None and source["kind"] != "folder":
        raise FoobarFormatError(NAMELESS_STATISTICS)
    read = read_index_file(file, database) if kind == "index" else read_xml_export(file)
    if database is None:
        return read
    files = read_song_files(database, [song.record_id for song in read.songs])
    return replace(read, songs=tuple(replace(song, files=files.get(song.record_id, ())) for song in read.songs))


def _seconds(value: datetime | None) -> int | None:
    return None if value is None else int(value.timestamp())


def _store_records(connection: Any, source: dict[str, Any], role: str, read: FoobarSource, correction,
                   already_changed: Sequence[int]) -> tuple[list[int], dict[str, int]]:
    """Stores the records that changed since the last read; says their ids and what the preview counted of them
    before, but for those this run has `already_changed`. Nothing is ever removed: an older or smaller export never takes plays away."""
    account_id = source["account_id"]
    known = store.record_fingerprints(connection, account_id)
    # With two files chosen, a song both name is one record holding what either knows of it.
    held = _HeldRecords(connection, account_id) if source["kind"] == "folder" and source["statistics_kind"] else None
    records: dict[str, dict[str, Any]] = {}
    plays: dict[str, set[tuple[int, int]]] = defaultdict(set)
    joined: dict[int, str] = {}
    timed: set[str] = set()
    for song in read.songs:
        named = not song.record_id and not song.files
        key = f"{NAMED_KEY}{json.dumps(dict(song.tags), sort_keys=True)}" if named else (
            song.record_id or "|".join(f"{file.path}#{file.subsong}" for file in song.files))
        times = sorted(zip(map(_seconds, song.play_times), map(_seconds, correction.corrected(song))))
        files = sorted((file.path, file.subsong) for file in song.files)
        record = {
            "play_count": song.play_count, "first_played": _seconds(song.first_played),
            "last_played": _seconds(song.last_played), "rating": song.rating, "loved": song.loved,
            "files": files, "tags": dict(song.tags)}
        replaced: list[int] = []
        if held and not named:
            key, record, replaced = held.join(key, record, stored_first=role == STATISTICS)
            joined.update(dict.fromkeys(replaced, key))
        if not key:
            continue
        if key in records:
            # foo_customdb counts each of a name's spellings on its own; an export lists one counter once per copy.
            plays_of_both = record["play_count"] + records[key]["play_count"]
            record = _one_record([records[key], record])
            if named:
                record["play_count"] = plays_of_both
        records[key] = record
        plays[key].update(times)
        if song.first_played or song.last_played:
            timed.add(key)
    replacing = set(joined.values())
    changed = []
    for key, record in records.items():
        values = (*(record[name] for name in ("play_count", "first_played", "last_played", "rating", "loved")),
                  sorted(plays[key]), record["files"], sorted(record["tags"].items()))
        fingerprint = hashlib.md5(repr(values).encode()).hexdigest()
        if known.get(key, (0, ""))[1] != fingerprint or key in replacing:
            changed.append({"record_key": key, "fingerprint": fingerprint, **record})
    before = store.summary(connection, account_id, sorted({
        *(known[record["record_key"]][0] for record in changed if record["record_key"] in known), *joined}
        - set(already_changed)))
    ids = store.save_records(connection, account_id, changed)
    for proven in (True, False):
        # A read without first or last plays cannot show a time stored an hour early: what is stored of it stays.
        store.save_plays(connection, account_id, [
            (ids[key], stored, played) for key in ids for stored, played in plays[key]
            if proven == (key in timed)], correct=proven)
    store.join_records(connection, account_id, {old: ids[key] for old, key in joined.items()})
    return list(ids.values()), before


class _HeldRecords:
    """An account's stored records, to find the one that is a read song: by foobar2000's number, or by its file."""

    def __init__(self, connection: Any, account_id: int) -> None:
        self.by_key, self.by_file = {}, {}
        for record in store.every_record(connection, account_id):
            self.by_key[record["record_key"]] = record
            for path, subsong in record["files"]:
                self.by_file.setdefault((path.casefold(), subsong), record)

    def join(self, key: str, read: dict[str, Any], *, stored_first: bool) -> tuple[str, dict[str, Any], list[int]]:
        """The song's key and values with what is stored of it, and the ids of records it takes the place of. The
        stored rating stays with `stored_first`, else the read one decides."""
        same = {record["id"]: record for record in (
            self.by_key.get(key), *(self.by_file.get((path.casefold(), subsong)) for path, subsong in read["files"]))
            if record}
        if not same:
            return key, read, []
        # foobar2000's own number stays the key; an export that names songs by file has none.
        numbered = [record["record_key"] for record in same.values() if RECORD_ID.fullmatch(record["record_key"])]
        if not RECORD_ID.fullmatch(key) and numbered:
            key = numbered[0]
        same = {record_id: record for record_id, record in same.items()
                if record["record_key"] == key or not RECORD_ID.fullmatch(record["record_key"])}
        song = _one_record([*same.values(), read] if stored_first else [read, *same.values()])
        if not stored_first:
            # The database is foobar2000 as it is now: stars taken away there are gone.
            song["rating"] = read["rating"]
        return key, song, [record_id for record_id, record in same.items() if record["record_key"] != key]


def _one_record(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """What several records of one counter say together; the first that knows a rating or a tag decides it."""
    return {
        "play_count": max(record["play_count"] for record in records),
        "first_played": min((record["first_played"] for record in records if record["first_played"]), default=None),
        "last_played": max((record["last_played"] for record in records if record["last_played"]), default=None),
        "rating": next((record["rating"] for record in records if record["rating"] is not None), None),
        "loved": any(record["loved"] for record in records),
        "files": sorted({tuple(file) for record in records for file in record["files"]}),
        "tags": {name: value for record in reversed(records) for name, value in record["tags"].items()}}


def _counted_once(records: Iterable[dict[str, Any]], echoes: int) -> int:
    """A recording's plays by its records. foobar2000's statistics (by number), an export that names files its
    database spells another way, and foo_customdb (by names) each count the same plays, every play in one record of
    theirs, and each can lack some: the largest sum is the number. Only the statistics hold the plays Album Haven
    wrote back (`echoes`)."""
    counts: Counter[str] = Counter()
    for record in records:
        counts["names" if record["named"] else "numbers" if RECORD_ID.fullmatch(record["record_key"]) else "files"] += (
            record["play_count"])
    return max(counts["numbers"], *(counts[name] + echoes for name in ("files", "names") if counts[name]), 0)


def _path_key(path: str, parts: int = 3) -> str:
    """The end of a path as every system writes it: artist folder, album folder and file."""
    return "/".join(PureWindowsPath(path.replace("/", "\\")).parts[-parts:]).casefold()


def _under_library_roots(connection: Any, account_id: int, library_id: int, paths: Iterable[str]) -> dict[str, int]:
    """The library songs of paths the library writes another way (another drive or mount), told by how it writes
    the files of songs matched before. Reads those paths alone, never the whole library."""
    roots: Counter[tuple[tuple[str, ...], tuple[str, ...]]] = Counter()
    for theirs, ours in store.matched_paths(connection, account_id):
        theirs, ours = _parts(theirs), _parts(ours)
        while theirs and ours and theirs[-1] == ours[-1]:
            theirs, ours = theirs[:-1], ours[:-1]
        roots[tuple(part.casefold() for part in theirs), tuple(ours)] += 1
    wanted: dict[str, str] = {}
    for path in paths:
        parts = _parts(path)
        for (theirs, ours), _count in roots.most_common(_LIBRARY_ROOTS):
            if tuple(part.casefold() for part in parts[:len(theirs)]) == theirs:
                for slash in "/\\":
                    wanted.setdefault(slash.join((*ours, *parts[len(theirs):])), path)
    return {_path_key(wanted[path], 99): track_id
            for path, track_id in store.tracks_by_path(connection, library_id, sorted(wanted)).items()}


def _parts(path: str) -> list[str]:
    return path.replace("\\", "/").split("/")


def _match_records(connection: Any, source: dict[str, Any], every_file: bool,
                   progress: Callable[[int, int], None] | None = None) -> None:
    """Gives each new record its library song: by its file's path, else by its names."""
    account_id, library_id = source["account_id"], source["library_id"]
    records = store.unmatched_records(connection, account_id)
    if not records:
        return
    paths = {path for record in records for path, subsong in record["files"] if not subsong}
    by_path = store.tracks_by_path(connection, library_id, sorted(
        {variant for path in paths for variant in (path, path.replace("\\", "/"), path.replace("/", "\\"))}))
    by_path = {_path_key(path, 99): track_id for path, track_id in by_path.items()}
    by_end: dict[str, set[int]] = defaultdict(set)
    elsewhere = [path for path in paths if _path_key(path, 99) not in by_path]
    if elsewhere and every_file:
        # The library names its files another way (another drive or mount): the ends of the paths decide.
        for path, track_id in store.every_track_path(connection, library_id):
            by_end[_path_key(path)].add(track_id)
    elif elsewhere:
        by_path |= _under_library_roots(connection, account_id, library_id, elsewhere)
    matches: dict[int, tuple[int | None, str]] = {}
    unnamed = []
    for record in records:
        found = []
        for path, subsong in record["files"]:
            if subsong:
                continue
            track_id = by_path.get(_path_key(path, 99))
            if track_id is None and len(by_end.get(_path_key(path), ())) == 1:
                [track_id] = by_end[_path_key(path)]
            if track_id is not None:
                found.append(track_id)
        if found:
            matches[record["id"]] = (found[0], "path" if len(set(found)) == 1 else "shared_files")
        elif record["tags"].get("title") and (record["tags"].get("artist") or record["tags"].get("album_artist")):
            unnamed.append(record)
        else:
            matches[record["id"]] = (None, "not_in_library")
    if unnamed:
        songs, _artists = lastfm_store.read_songs(connection, library_id)
        matcher = PlayMatcher(songs)
        for record in unnamed:
            tags = record["tags"]
            if progress and len(matches) % 500 == 0:
                progress(len(matches), len(records))
            [match] = matcher.match_plays([Play(
                0, tags.get("artist") or tags.get("album_artist"), tags["title"], tags.get("album", ""))])
            matches[record["id"]] = (match.song_id, "names" if match.song_id else match.evidence)
    # A deleted song is known by its file and again by its names: it is missing once.
    missing = [record for record in records if matches[record["id"]] == (None, "not_in_library")]
    folders_of: dict[str, set[str]] = defaultdict(set)
    for record in missing:
        for path, _subsong in record["files"]:
            file = PureWindowsPath(path.replace("/", "\\"))
            words = name_key(file.stem).split()
            for start in range(len(words)):  # "07 artist title" ends with the title
                folders_of[" ".join(words[start:])].update(map(name_key, file.parts[-4:-1]))
    for record in missing:
        tags = record["tags"]
        if not record["files"] and name_key(tags.get("artist") or tags.get("album")) in folders_of.get(
                name_key(tags.get("title")), ()):
            matches[record["id"]] = (None, store.MISSING_BY_FILE)
    store.write_record_matches(connection, [(record_id, *match) for record_id, match in matches.items()])


def _rematch_lastfm(connection: Any, account_id: int, library_id: int, artist_keys: Sequence[str]) -> None:
    """Has the Last.fm history count these artists' plays again after foobar2000 settled or returned some."""
    if artist_keys:
        from music_app.services.lastfm_history_import import rematch_artists

        rematch_artists(connection, account_id, library_id, artist_keys)


def _reconcile(connection: Any, account_id: int, library_id: int, track_ids: Sequence[int] | None, *,
               settle: bool = False) -> dict[str, int]:
    """Decides again which plays of these songs (or of every song) other sources also saw, and stores each
    song's foobar2000 plays. Copies of one recording are counted together and carry the same numbers. Says the
    totals of every song, or for some songs by how much their totals changed. With `settle` (an accepted
    import), a Last.fm play left undecided between songs takes the song of the foobar2000 play it pairs with."""
    if track_ids is None:
        songs, song_artists = lastfm_store.read_songs(connection, library_id)
        artist_keys = None
    else:
        if not track_ids:
            return {}
        artist_ids = store.artists_of_tracks(connection, track_ids)
        artist_keys, artist_ids = lastfm_store.linked_artists(connection, account_id, artist_ids=artist_ids)
        songs, song_artists = lastfm_store.read_songs(connection, library_id, artist_ids)
    matcher = PlayMatcher(songs)
    known = store.matched_track_ids(connection, account_id) if track_ids is None else list(track_ids)
    recordings = {matcher.recording(track_id) for track_id in known if track_id in song_artists}
    members: dict[int, list[int]] = defaultdict(list)
    durations: dict[int, float] = {}
    for song in songs:
        recording = matcher.recording(song.id)
        if recording in recordings:
            members[recording].append(song.id)
            if song.duration:
                durations.setdefault(recording, song.duration)
    recording_of = {track_id: recording for recording, track_ids_ in members.items() for track_id in track_ids_}
    every_track = sorted(recording_of)
    records = store.records_of_tracks(connection, account_id, every_track)
    plays_by_record: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for play in store.plays_of_records(connection, [record["id"] for record in records]):
        plays_by_record[play["record_id"]].append(play)
    foobar: dict[int, dict[tuple[int, int], int]] = defaultdict(dict)
    echoes: dict[int, set] = defaultdict(set)
    kept: dict[int, dict[tuple[int, int], tuple[int, int]]] = defaultdict(dict)
    counters: dict[int, dict[tuple, dict[str, Any]]] = defaultdict(dict)
    for record in records:
        recording = recording_of[record["track_id"]]
        times = plays_by_record[record["id"]]
        # Copies listed one by one by a text export repeat the same counter and times: they are one counter.
        counters[recording].setdefault(
            (record["named"], record["play_count"], record["first_played"], record["last_played"],
             record["record_key"] if record["named"] else "", tuple(play["stored_at"] for play in times)), record)
        seen = set(foobar[recording].values())
        for play in times:
            key = (record["id"], play["stored_at"])
            if play["written_back"]:
                echoes[recording].add(key)
            elif play["played_at"] in seen:
                continue
            foobar[recording][key] = play["played_at"]
            if track_ids is not None and play["lastfm_name_id"] is not None:
                kept[recording][key] = (play["lastfm_played_at"], play["lastfm_name_id"])
    lastfm: dict[int, list[OtherPlay]] = defaultdict(list)
    for play in store.lastfm_plays_of_tracks(connection, account_id, every_track):
        lastfm[recording_of[play["track_id"]]].append(OtherPlay((play["played_at"], play["name_id"]), play["played_at"]))
    unplaced: dict[int, list[OtherPlay]] = defaultdict(list)
    if artist_keys is None:
        artist_keys = sorted({lastfm_store.sent_artist_key(song.artists[0]) for song in songs
                              if song.artists and song.id in recording_of})
    for play in store.unplaced_lastfm_plays(connection, account_id, artist_keys) if artist_keys else ():
        for recording in {recording_of.get(song.id) for song in matcher.candidates(play["artist"], play["title"])}:
            if recording is not None:
                unplaced[recording].append(OtherPlay((play["played_at"], play["name_id"]), play["played_at"]))
    counted_at, _matched_at = store.lastfm_counted(connection, account_id)
    counted_from = None if counted_at is None else counted_at.timestamp()
    listens: dict[int, list[OtherPlay]] = defaultdict(list)
    counted: dict[int, set[int]] = defaultdict(set)
    for listen in store.listens_of_tracks(connection, account_id, every_track):
        recording = recording_of[listen["track_id"]]
        listens[recording].append(OtherPlay(listen["id"], listen["played_at"]))
        # With an imported Last.fm history, older listens already count there as scrobbles.
        if counted_from is None or listen["played_at"] > counted_from:
            counted[recording].add(listen["id"])
    results = reconcile({recording: RecordingPlays(
        duration=durations.get(recording), foobar=foobar[recording], echoes=frozenset(echoes[recording]),
        foobar_count=_counted_once(counters[recording].values(), len(echoes[recording])),
        first_played=min((record["first_played"] for record in counters[recording].values()
                          if record["first_played"] is not None), default=None),
        last_played=max((record["last_played"] for record in counters[recording].values()
                         if record["last_played"] is not None), default=None),
        lastfm=lastfm[recording], unplaced=unplaced[recording], listens=listens[recording],
        counted_listens=frozenset(counted[recording]), kept=kept[recording]) for recording in members})
    pairs = []
    for recording, result in results.items():
        for record_id, stored_at in foobar[recording]:
            scrobble = result.lastfm.get((record_id, stored_at))
            listen = result.listens.get((record_id, stored_at))
            pairs.append((record_id, stored_at, *(scrobble.other if scrobble else (None, None)),
                          listen.other if listen else None, bool((scrobble or listen) and (scrobble or listen).uncertain)))
    store.write_pairs(connection, pairs)
    if settle:
        _rematch_lastfm(connection, account_id, library_id, store.settle_lastfm_plays(
            connection, account_id, None if track_ids is None else every_track))
    totals = {name: sum(getattr(result, name) for result in results.values()) for name in _TOTALS}
    if track_ids is not None:
        before = store.track_plays(connection, account_id, every_track)
        for recording, copies in members.items():
            # Copies carry the same numbers: one of them stands for the recording.
            for name, value in zip(_TOTALS, next((before[copy] for copy in copies if copy in before), ())):
                totals[name] -= value
    store.replace_track_plays(connection, account_id, None if track_ids is None else every_track, [
        tuple([track_id, *(getattr(result, name) for name in _TOTALS)])
        for recording, result in results.items() if result.foobar_plays for track_id in members[recording]])
    if settle:
        saved_lists.forget_covers(connection, account_id, None if track_ids is None else every_track)
    return totals


def source_status(config: Any, account_id: int) -> dict[str, object]:
    """The account's foobar2000 source for the settings page, from its row (one read by key)."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url

    with leased_connection(database_url(config)) as connection:
        source = store.load_source(connection, account_id)
        waiting = 0 if source is None else connection.execute(
            "select count(*) as waiting from integration.foobar_write_back where account_id = %s and state = 'waiting'",
            (account_id,)).fetchone()["waiting"]
        # A run commits its numbers only at its end; how far it is stands on its job.
        job = None if source is None else connection.execute(
            """select progress from ops.background_jobs
               where kind = %s and dedupe_key = %s and state = 'running'""", (SYNC_JOB_KIND, str(account_id))).fetchone()
    if source is None:
        return {"phase": "not_chosen"}
    stamps = [stamp for _role, kind, _location, _uploaded, stamp in _INPUTS if source[kind]]
    return {
        "phase": source["phase"], "kind": source["kind"], "zone": source["zone"],
        **{role: _shown_file(source[kind], source[location], source[uploaded])
           for role, kind, location, uploaded, _stamp in _INPUTS if source[kind]},
        "reading": not source["last_error"] and not all(source[stamp] for stamp in stamps),
        "progress": (job["progress"] or {}) if job else {},
        "can_sync": _followed(source), "can_write_back": _writable(source),
        "imported": source["imported_at"] is not None, "sync_enabled": source["sync_enabled"],
        "write_back_enabled": source["write_back_enabled"], "write_back_waiting": waiting,
        "has_lastfm": source["lastfm_counted_at"] is not None, "preview": source["preview"] or {},
        "error": source["last_error"] or "", "write_back_error": source["write_back_error"] or ""}


def _shown_file(kind: str, location: str, uploaded: bool) -> dict[str, object]:
    file = Path(location) / METADB if kind == "folder" else Path(location)
    return {"name": file.name, "location": "" if uploaded else str(file), "uploaded": uploaded}


def combined_track_plays(config: Any, account_id: int, library_id: int, track_refs: Sequence[str],
                         ) -> dict[str, dict[str, object]]:
    """The listed songs' imported numbers, by file path, for rows whose own query did not carry them (two
    reads by the songs' keys).

    `lastfm`: the song's plays from an imported Last.fm history, and whether part of them is an estimate.
    `foobar`: the song's foobar2000 numbers. `taste`: where foobar2000's rating or love differs from the song's.
    """
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url

    with leased_connection(database_url(config)) as connection:
        lastfm = lastfm_store.read_track_plays(connection, account_id, library_id, track_refs)
        foobar, taste = store.read_track_numbers(connection, account_id, library_id, track_refs)
    return {path: {"lastfm": lastfm.get(path), "foobar": foobar.get(path), "taste": taste.get(path)}
            for path in {*lastfm, *foobar, *taste}}


def missing_songs(config: Any, account_id: int) -> list[dict[str, object]]:
    """The foobar2000 songs the library does not have, by their names or else the end of their file's path."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url

    songs = []
    with leased_connection(database_url(config)) as connection:
        rows = store.missing_songs(connection, account_id, MISSING_LIMIT)
    for row in rows:
        tags, parts = row["tags"], PureWindowsPath(row["files"][0][0]).parts if row["files"] else ()
        title = tags.get("title") or (parts[-1] if parts else "Unknown song")
        detail = " • ".join(filter(None, (tags.get("artist"), tags.get("album")))) or " • ".join(parts[-3:-1])
        songs.append({"title": title, "detail": detail, "plays": row["play_count"], "rating": row["rating"]})
    return songs


def missing_item(config: Any, account_id: int) -> dict[str, object] | None:
    """The one Problematic Files entry that stands for those songs, from the numbers kept on the source's row."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url

    with leased_connection(database_url(config)) as connection:
        preview = (store.load_source(connection, account_id) or {}).get("preview") or {}
    count = preview.get("songs", 0) - preview.get("matched", 0)
    return None if count <= 0 else {
        "key": "foobar-missing", "entity_kind": "foobar_missing", "name": "foobar2000 songs not found", "album_artist": "",
        "song_count": count, "problem_reasons": ["Not in your library"], "detail_loaded": False}
