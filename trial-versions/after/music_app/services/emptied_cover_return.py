"""The one-time look for covers that an earlier version emptied although the user had chosen them.

Such an album still records its choice (the user's origin and the bytes' revision) but no longer where the file
was. This pass looks once in the album's own folder, and in its disc folders, for a file that holds exactly those
bytes and shows it again. Nothing else counts: no such file leaves the album as it is.

It runs in the background after start-up, never on a request. It waits while a library scan runs, and before
each batch and album until no request is in flight (30 seconds at most). The disk is read with no database connection
held. An album is marked as looked at only when each of its folders answered; the others are tried again every hour
for a day, then at the next start. An album without a live song file has no folder to look in: it keeps no pass
going, and a start after its files came back looks once. When no emptied choice is left at all, the library records
that and no later start looks.
A cover chosen or given up in the meantime wins: every write requires the state that was read.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import json
import logging
import os
from pathlib import Path
import threading

from music_app.services import foreground_requests
from music_app.services.album_local_membership import physical_album_folder, physical_album_root

_LOGGER = logging.getLogger("music_app")

BATCH_SIZE = 100
FIRST_WAIT_SECONDS = 60.0
SCAN_WAIT_SECONDS = 30.0
RETRY_SECONDS = 3600.0
PASSES_PER_START = 25  # the first one and one an hour for a day

_LIBRARY_SQL = """
    select lib.id, lib.metadata ? 'emptied_covers_looked_for_at' as completed
    from library.libraries lib
    join app.bootstrap_owners owner on owner.account_id = lib.owner_account_id
    where owner.owner_key = 'local-bootstrap-owner' and lib.name = 'Local Library' and lib.library_kind = 'local'
"""

# The emptied choices nobody looked for yet, by primary key from the cursor. The first condition is that of the
# index of user cover choices (0290). A choice this version found gone keeps its place (absent_cover) and
# returns by itself; a remote choice and one given up have no local file or no recorded bytes.
_EMPTIED = """
    album.metadata ->> 'cover_selection_origin' = 'user'
    and nullif(album.cover_path, '') is null
    and nullif(album.metadata ->> 'cover_revision', '') is not null
    and nullif(album.metadata ->> 'remote_cover_url', '') is null
    and not album.metadata ?| array['absent_cover', 'emptied_cover_looked_for_at']
    and coalesce(album.metadata #>> '{selected_covers,0,kind}', 'local') = 'local'
"""

_ALBUMS_SQL = f"""
    select album.id, album.cover_path, album.metadata ->> 'cover_revision' as cover_revision,
           album.metadata -> 'selected_covers' as selected_covers,
           album.metadata ->> 'selected_local_cover_source_path' as source_path,
           array(
             select files.private_path
             from library.local_tracks tracks
             join library.local_track_files files on files.track_id = tracks.id
             where tracks.album_id = album.id and files.scan_cache_stale is false
           ) as track_paths
    from library.local_albums album
    where album.library_id = %(library_id)s and album.id > %(after)s and {_EMPTIED}
      and exists (
        select 1
        from library.local_tracks tracks
        join library.local_track_files files on files.track_id = tracks.id
        where tracks.album_id = album.id and files.scan_cache_stale is false
      )
    order by album.id
    limit %(limit)s
"""

_LOOKED_SQL = f"""
    update library.local_albums album
    set metadata = album.metadata || jsonb_build_object('emptied_cover_looked_for_at', now())
    from jsonb_to_recordset(%(albums)s::jsonb) as looked(album_id bigint, cover_revision text)
    where album.id = looked.album_id and album.metadata ->> 'cover_revision' = looked.cover_revision and {_EMPTIED}
"""

_COMPLETE_SQL = f"""
    update library.libraries lib
    set metadata = lib.metadata || jsonb_build_object('emptied_covers_looked_for_at', now())
    where lib.id = %(library_id)s
      and not exists (select 1 from library.local_albums album where album.library_id = lib.id and {_EMPTIED})
"""


def _own_folders(track_paths: Iterable[str]) -> dict[Path, set[str]]:
    """The album's folders (its songs' and those above its disc folders), each with names it must hold: a folder
    that lists none of them did not answer, as a sleeping drive that lists empty."""
    folders: dict[Path, set[str]] = {}
    for track_path in track_paths:
        path = Path(track_path)
        folders.setdefault(path.parent, set()).add(os.path.normcase(path.name))
        if physical_album_root(track_path) != physical_album_folder(track_path):
            folders.setdefault(path.parent.parent, set()).add(os.path.normcase(path.parent.name))
    return folders


def find_chosen_file(
    track_paths: Iterable[str], revision: str, extensions: Iterable[str], *, not_these: Iterable[str] = (),
) -> tuple[tuple[Path, tuple[int, int]] | None, bool]:
    """The file with exactly the chosen bytes in the album's own folders, with the date and size it was read under,
    and whether all of the folders answered."""
    from music_app.services.cover_workflow import cover_revision_and_stamp

    folders, kinds = _own_folders(track_paths), {str(extension).lower() for extension in extensions}
    refused, answered = {os.path.normcase(path) for path in not_these}, bool(folders)
    for folder, expected in sorted(folders.items()):
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            names = []
        if expected.isdisjoint(map(os.path.normcase, names)):
            answered = False
            continue
        for name in names:
            path = folder / name
            if path.suffix.lower() not in kinds or os.path.normcase(path) in refused:
                continue
            try:
                found, stamp = cover_revision_and_stamp(path)
                if found == revision:
                    return (path, stamp), True
            except OSError:
                answered = False  # an image that cannot be read may be the one
    return None, answered


class EmptiedCoverReturn:
    """The background owner of the one-time look."""

    def __init__(
        self,
        config: Mapping[str, object],
        *,
        scan_running: Callable[[], bool],
        logger: logging.Logger | None = None,
    ) -> None:
        self._config = config
        self._scan_running = scan_running
        self._logger = logger or _LOGGER
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._passes = self._brought_back = self._left_alone = 0

    def _connection(self):
        from music_app.services.postgres_connections import leased_connection

        return leased_connection(str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""), workload="background")

    def step(self) -> float | None:
        """One pass over the albums still to look at: seconds until the next one, or None when this start is done."""
        if self._scan_running():
            return SCAN_WAIT_SECONDS
        foreground_requests.wait_between_requests(self._stop)
        self._passes += 1
        with self._connection() as connection:
            library = connection.execute(_LIBRARY_SQL).fetchone()
        if library is None or library["completed"]:
            return None
        silent = after = 0
        while True:
            foreground_requests.wait_between_requests(self._stop)
            with self._connection() as connection:
                albums = connection.execute(
                    _ALBUMS_SQL, {"library_id": library["id"], "after": after, "limit": BATCH_SIZE},
                ).fetchall()
            found, missing = [], []
            for album in albums:
                foreground_requests.wait_between_requests(self._stop)
                if self._stop.is_set():
                    break
                settled, answered = self._look(album)
                if settled is not None:
                    found.append((album, *settled))
                elif answered:
                    missing.append({"album_id": album["id"], "cover_revision": album["cover_revision"]})
                else:
                    silent += 1
            self._record(found, missing)
            if self._stop.is_set():
                return None
            if len(albums) < BATCH_SIZE:
                break
            after = albums[-1]["id"]
        with self._connection() as connection:
            connection.execute(_COMPLETE_SQL, {"library_id": library["id"]})
            connection.commit()
        if silent and self._passes < PASSES_PER_START:
            return RETRY_SECONDS
        self._logger.info(
            "The look for emptied covers ended: %s albums looked at, %s brought back, %s left alone, %s not answering",
            self._brought_back + self._left_alone, self._brought_back, self._left_alone, silent,
        )
        return None

    def _look(self, album: Mapping[str, object]) -> tuple[tuple[dict[str, object], tuple[int, int]] | None, bool]:
        """What shows the album's cover again with the proven file's date and size, or None, and whether the album's
        folders answered. Reads only the disk."""
        from music_app.services.covers import image_dimensions

        ordered = album["selected_covers"] if isinstance(album["selected_covers"], list) else []
        found, answered = find_chosen_file(
            album["track_paths"], str(album["cover_revision"]), self._config.get("IMAGE_EXTENSIONS") or (),
            not_these=[str(cover.get("path") or "") for cover in ordered[1:]],
        )
        if found is None:
            return None, answered
        cover, stamp = found
        width, height = image_dimensions(cover) or (None, None)
        return ({
            "album_id": album["id"], "shown_path": album["cover_path"],
            "recorded_path": str(ordered[0].get("path") or "") if ordered else str(album["source_path"] or ""),
            "cover_path": str(cover), "cover_revision": album["cover_revision"],
            "local_cover_width": width or None, "local_cover_height": height or None,
        }, stamp), True

    def _record(
        self, found: list[tuple[Mapping[str, object], dict[str, object], tuple[int, int]]],
        missing: list[dict[str, object]],
    ) -> None:
        """Writes one batch's answers on one connection. Each cover shown again commits by itself, so a save of the
        user's waits for one album at most."""
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
        from music_app.services.library_browse_postgres import record_cover_change_in_utility_projections
        from music_app.services.scan_cache_persistence import return_user_cover

        if not found and not missing:
            return
        shown_paths: set[str] = set()
        try:
            with self._connection() as connection:
                if missing:
                    connection.execute(_LOOKED_SQL, {"albums": json.dumps(missing)})
                    connection.commit()
                    self._left_alone += len(missing)
                for album, settled, stamp in found:
                    shown = return_user_cover(connection, settled, stamp)
                    connection.commit()
                    self._brought_back += shown
                    self._left_alone += not shown
                    if shown:
                        shown_paths.update(album["track_paths"])
        finally:  # a later album's failure does not hide those already shown again
            if shown_paths:
                record_cover_change_in_utility_projections(
                    database_url=self._config.get("ALBUM_HAVEN_APP_DATABASE_URL"), track_paths=shown_paths,
                )
                queue_journaled_relation_drain(self._config)

    def _run(self) -> None:
        wait: float | None = FIRST_WAIT_SECONDS
        while wait is not None and not self._stop.wait(wait):
            try:
                wait = self.step()
            except Exception:  # noqa: BLE001 - what was done is committed album by album; the rest is tried again
                self._logger.exception("The look for emptied covers failed; what is left is tried again.")
                wait = RETRY_SECONDS if self._passes < PASSES_PER_START else None

    def start(self) -> None:
        if (
            self._config.get("SHARED_LIBRARY_BROWSE_ONLY") or self._thread is not None
            or not str(self._config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        ):
            return
        self._thread = threading.Thread(target=self._run, name="albumhaven-emptied-covers", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 30.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
