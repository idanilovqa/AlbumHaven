"""The import and sync of an account's foobar2000 statistics, as a background job.

A run reads the chosen folder or export when it changed, stores what changed, matches new records to library songs
and decides again, for the songs touched, which plays another source also saw. Nothing read is shown or applied
before the account accepts the preview. foobar2000's files are only read here; `foobar_write_back` writes."""
from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any
from zoneinfo import ZoneInfo

from music_app.services import foobar_store as store
from music_app.services import lastfm_history_store as lastfm_store
from music_app.services import saved_lists
from music_app.services.foobar_database import read_foobar_folder, read_song_files
from music_app.services.foobar_exports import read_text_export, read_xml_export
from music_app.services.foobar_play_times import find_hour_correction
from music_app.services.foobar_statistics import FoobarBusyError, FoobarFormatError, FoobarSong, FoobarSource
from music_app.services.lastfm_play_matching import Play, PlayMatcher
from music_app.services.play_reconciliation import OtherPlay, RecordingPlays, reconcile

SYNC_JOB_KIND = "foobar.sync"
REMOVING = "removing"
# A synced source is looked at this often; it is read only when its files changed.
SYNC_SECONDS = 60
# foobar2000 saves in bursts: a source is read once it has been quiet this long.
QUIET_SECONDS = 20
BUSY_RETRY_SECONDS = 30
# Last.fm accepts a scrobble up to two weeks after the play.
LATE_SCROBBLE_SECONDS = 15 * 86400
# A song's foobar2000 numbers, in the order its row keeps them.
_TOTALS = ("foobar_plays", "undated", "only_foobar", "shared", "uncertain")
# The page shows these, never a path or the database's own error text.
SOURCE_UNREADABLE = "Album Haven could not read this foobar2000 source."
SOURCE_MISSING = "The chosen foobar2000 folder or file was not found."
_DATABASE_FILES = ("metadb.sqlite", "customdb_sqlite.db")
_EXPORT_KINDS = {".xml": "xml", ".tsv": "text", ".txt": "text", ".csv": "text"}


class FoobarSourceError(ValueError):
    """The chosen source cannot be used; the message is for the page."""


def source_kind(location: Path) -> str:
    """What a chosen path is: a foobar2000 folder or one of its export files."""
    if location.is_dir():
        if not (location / _DATABASE_FILES[0]).is_file():
            raise FoobarSourceError("This folder holds no foobar2000 database (metadb.sqlite).")
        return "folder"
    if location.is_file() and location.suffix.lower() in _EXPORT_KINDS:
        return _EXPORT_KINDS[location.suffix.lower()]
    raise FoobarSourceError("Choose a foobar2000 profile folder, a Playback Statistics XML file or a text export.")


def choose_source(config: Any, account_id: int, library_id: int, location: str, zone: str) -> None:
    """Reads a source for its preview, in place of an earlier one that was not imported."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url, enqueue

    path = Path(location.strip().strip('"'))
    kind = source_kind(path)
    try:
        ZoneInfo(zone)
    except Exception as error:
        raise FoobarSourceError("This time zone is not known. Use a name like Europe/Riga.") from error
    with leased_connection(database_url(config), workload=DATABASE_WORKLOAD) as connection:
        if (store.load_source(connection, account_id) or {}).get("imported_at"):
            # Removing takes back what the import wrote; replacing it here would leave that behind unowned.
            raise FoobarSourceError("Remove the current import before choosing another source.")
        store.replace_source(connection, account_id, library_id, kind, str(path), zone)
        connection.commit()
    enqueue(config, SYNC_JOB_KIND, dedupe_key=str(account_id), payload={"account_id": account_id})


def change_source(config: Any, account_id: int, **fields: object) -> bool:
    """Accepts the preview or switches sync, and has the next run act on it. False when the source does not
    allow it: a preview is accepted once it is read, sync needs an accepted import, and backward sync needs sync
    and a foobar2000 folder."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url, enqueue

    with leased_connection(database_url(config), workload=DATABASE_WORKLOAD) as connection:
        source = store.load_source(connection, account_id)
        if source is None or (source["phase"] == REMOVING and fields.get("phase") != REMOVING) or (
                "imported_at" in fields and (source["read_at"] is None or source["imported_at"] is not None)) or (
                "sync_enabled" in fields and source["imported_at"] is None) or (
                fields.get("write_back_enabled") and not (
                    source["kind"] == "folder" and fields.get("sync_enabled", source["sync_enabled"]))):
            return False
        store.save_source(connection, account_id, **fields)
        connection.commit()
    enqueue(config, SYNC_JOB_KIND, dedupe_key=str(account_id), payload={"account_id": account_id})
    return True


def remove_source(config: Any, account_id: int) -> None:
    """Has the worker undo the import: what it wrote on songs that nobody changed since is taken back, and its
    rows go."""
    change_source(config, account_id, phase=REMOVING, sync_enabled=False, write_back_enabled=False)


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
        except FoobarBusyError:
            connection.rollback()
            delay = BUSY_RETRY_SECONDS
        except Exception as error:
            # Recorded for the page and tried again while sync is on; nothing half-read is kept.
            connection.rollback()
            missing = isinstance(error, FileNotFoundError)
            removing = source["phase"] == REMOVING
            if removing:
                delay = BUSY_RETRY_SECONDS
            store.save_source(connection, account_id, phase=REMOVING if removing else "failed", last_error=(
                SOURCE_MISSING if missing else f"{SOURCE_UNREADABLE} {error}"
                if isinstance(error, (FoobarFormatError, FoobarSourceError)) else SOURCE_UNREADABLE))
            connection.commit()
            if not isinstance(error, (FoobarFormatError, FoobarSourceError, OSError)):
                context.logger.exception("The foobar2000 sync of account %s failed.", account_id)
    if delay is not None:
        enqueue(context.config, SYNC_JOB_KIND, dedupe_key=str(account_id), payload={"account_id": account_id},
                delay_seconds=delay)


def _run(context, connection: Any, source: dict[str, Any]) -> float | None:
    """One run. Says after how many seconds to look again when that is sooner than usual."""
    from music_app.services import foobar_taste, foobar_write_back

    account_id, library_id = source["account_id"], source["library_id"]
    if source["phase"] == REMOVING:
        foobar_taste.undo(connection, account_id)
        _rematch_lastfm(connection, account_id, library_id, store.unsettle_lastfm_plays(connection, account_id))
        store.delete_source(connection, account_id)
        saved_lists.forget_covers(connection, account_id, None)
        connection.commit()
        return None
    imported = source["imported_at"] is not None
    writes_back = imported and source["write_back_enabled"] and source["kind"] == "folder"
    first = source["read_at"] is None
    if not first and _compare_with_lastfm(connection, source):
        # Kept whatever becomes of the source below.
        connection.commit()
        source = store.load_source(connection, account_id)
    if writes_back:
        foobar_write_back.settle_interrupted(connection, account_id, Path(source["location"]))
    known_seen, _, known_content = (source["source_stamp"] or "").rpartition("#")
    # Without sync the source is what was read for its preview; only Last.fm or the account changes it.
    file, seen, quiet = _source_file(source) if first or source["sync_enabled"] else (None, known_seen, True)
    changed_records: list[int] | None = []
    read_now = seen != known_seen
    content = ""
    if read_now and not quiet and not first:
        return QUIET_SECONDS
    if read_now and source["kind"] != "folder":
        # A rolling "latest" export and its dated copy hold the same bytes: the same content is not read again.
        content = hashlib.sha1(file.read_bytes()).hexdigest()
        if content == known_content:
            store.save_source(connection, account_id, source_stamp=f"{seen}#{content}")
            read_now = False
    if read_now:
        context.progress(phase="reading")
        read = _read(source, file)
        zone = ZoneInfo(source["zone"])
        correction = find_hour_correction(read.songs, zone)
        changed_records, held_before = _store_records(connection, account_id, read, correction)
        stored_records = changed_records
        foobar_write_back.store_echoes(connection, account_id)
        love_tracks = foobar_taste.save_loves(connection, account_id, read.loves)
        # Stored with everything below in one transaction: a run that stops is read again as a whole.
        store.save_source(
            connection, account_id, source_stamp=f"{seen}#{content}", read_at=datetime.now(timezone.utc))
        context.checkpoint()
        context.progress(phase="matching")
        _match_records(connection, source, first)
        if first:
            changed_records = None
    changed_tracks = None if changed_records is None else store.matched_track_ids(
        connection, account_id, changed_records) if changed_records else []
    if read_now:
        if first:
            counted_at, matched_at = store.lastfm_counted(connection, account_id)
            preview = {**_reconcile(connection, account_id, library_id, None, settle=imported),
                       **store.summary(connection, account_id)}
            store.save_source(connection, account_id, lastfm_counted_at=counted_at, lastfm_matched_at=matched_at)
        else:
            preview = _added(source["preview"], _reconcile(
                connection, account_id, library_id, changed_tracks, settle=imported))
            held = store.summary(connection, account_id, stored_records)
            preview = _added(preview, {name: held[name] - held_before[name] for name in held})
        store.save_source(connection, account_id, preview=preview)
        foobar_taste.observe(
            connection, account_id, library_id, None if changed_tracks is None else [*changed_tracks, *love_tracks])
    if imported and source["phase"] != "ready":
        # The preview was just accepted: the pairs found while it was a preview settle their Last.fm plays now.
        _rematch_lastfm(connection, account_id, library_id, store.settle_lastfm_plays(connection, account_id, None))
        saved_lists.forget_covers(connection, account_id, None)
    if imported and (read_now or source["phase"] != "ready"):
        # After a read, and once when the preview is accepted.
        foobar_taste.apply(connection, account_id, library_id)
    phase = "ready" if source["imported_at"] else "preview"
    if source["phase"] != phase or source["last_error"]:
        store.save_source(connection, account_id, phase=phase, last_error=None)
    connection.commit()
    if writes_back:
        foobar_write_back.run(context, connection, store.load_source(connection, account_id))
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


def _source_file(source: dict[str, Any]) -> tuple[Path, str, bool]:
    """The file to read, its name, size and time as one text, and whether it has been quiet."""
    location = Path(source["location"])
    if source["kind"] == "folder":
        files = [location / name for name in _DATABASE_FILES if (location / name).is_file()]
        if not files:
            raise FileNotFoundError(location)
    else:
        files = [location]
        if source["sync_enabled"] and location.parent.is_dir():
            # A watched export folder: the newest file of the same kind stands for the chosen one.
            same_kind = [item for item in location.parent.iterdir()
                         if item.is_file() and _EXPORT_KINDS.get(item.suffix.lower()) == source["kind"]]
            files = [max(same_kind, key=lambda item: item.stat().st_mtime_ns)] if same_kind else files
    stats = [item.stat() for item in files]
    stamp = "|".join(f"{item.name}:{stat.st_size}:{stat.st_mtime_ns}" for item, stat in zip(files, stats))
    quiet = datetime.now().timestamp() - max(stat.st_mtime for stat in stats) >= QUIET_SECONDS
    return (location if source["kind"] == "folder" else files[0]), stamp, quiet


def _read(source: dict[str, Any], file: Path) -> FoobarSource:
    if source["kind"] == "folder":
        return read_foobar_folder(file)
    if source["kind"] == "text":
        return read_text_export(file, ZoneInfo(source["zone"]))
    read = read_xml_export(file)
    # An XML export names songs by number only; the database beside it, when there is one, knows their files.
    if (file.parent / _DATABASE_FILES[0]).is_file():
        files = read_song_files(file.parent, [song.record_id for song in read.songs])
        return FoobarSource(tuple(
            FoobarSong(**{name: getattr(song, name) for name in song.__slots__ if name != "files"},
                       files=files.get(song.record_id, ())) for song in read.songs))
    return read


def _seconds(value: datetime | None) -> int | None:
    return None if value is None else int(value.timestamp())


def _store_records(connection: Any, account_id: int, read: FoobarSource, correction) -> tuple[list[int], dict[str, int]]:
    """Stores the records that changed since the last read; says their ids and what the preview counted of them
    before. Nothing is ever removed: an older or smaller export never takes plays away."""
    known = store.record_fingerprints(connection, account_id)
    records, plays = [], {}
    for song in read.songs:
        key = song.record_id or "|".join(f"{file.path}#{file.subsong}" for file in song.files)
        times = sorted(zip(map(_seconds, song.play_times), map(_seconds, correction.corrected(song))))
        files = sorted([file.path, file.subsong] for file in song.files)
        values = (song.play_count, _seconds(song.first_played), _seconds(song.last_played), song.rating, song.loved,
                  times, files, sorted(song.tags.items()))
        fingerprint = hashlib.md5(repr(values).encode()).hexdigest()
        if not key or known.get(key, (0, ""))[1] == fingerprint:
            continue
        records.append({
            "record_key": key, "fingerprint": fingerprint, "play_count": song.play_count,
            "first_played": values[1], "last_played": values[2], "rating": song.rating, "loved": song.loved,
            "files": files, "tags": dict(song.tags)})
        plays[key] = times
    before = store.summary(connection, account_id, [known[key][0] for key in plays if key in known])
    ids = store.save_records(connection, account_id, records)
    store.save_plays(connection, account_id, [
        (ids[key], stored, played) for key, times in plays.items() for stored, played in times])
    return list(ids.values()), before


def _path_key(path: str, parts: int = 3) -> str:
    """The end of a path as every system writes it: artist folder, album folder and file."""
    return "/".join(PureWindowsPath(path.replace("/", "\\")).parts[-parts:]).casefold()


def _match_records(connection: Any, source: dict[str, Any], every_file: bool) -> None:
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
    if every_file and any(_path_key(path, 99) not in by_path for path in paths):
        # The library names its files another way (another drive or mount): the ends of the paths decide.
        for path, track_id in store.every_track_path(connection, library_id):
            by_end[_path_key(path)].add(track_id)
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
            [match] = matcher.match_plays([Play(
                0, tags.get("artist") or tags.get("album_artist"), tags["title"], tags.get("album", ""))])
            matches[record["id"]] = (match.song_id, "names" if match.song_id else match.evidence)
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
            (record["play_count"], record["first_played"], record["last_played"],
             tuple(play["stored_at"] for play in times)), record)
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
        foobar_count=sum(record["play_count"] for record in counters[recording].values()),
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
    if source is None:
        return {"phase": "not_chosen"}
    return {
        "phase": source["phase"], "kind": source["kind"], "location": source["location"],
        "imported": source["imported_at"] is not None, "sync_enabled": source["sync_enabled"],
        "write_back_enabled": source["write_back_enabled"], "write_back_waiting": waiting,
        "preview": source["preview"] or {},
        "error": source["last_error"] or "", "write_back_error": source["write_back_error"] or ""}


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