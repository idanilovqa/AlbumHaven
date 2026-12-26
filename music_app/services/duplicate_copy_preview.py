"""Read-only, generation-bound previews for explicit duplicate-copy removal."""

import base64
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import stat

from music_app.services.album_local_membership import physical_album_root, physical_album_root_sql
from music_app.services.auth_tokens import keyed_bucket_digest
from music_app.services.duplicate_copy_retirement import stored_modified_at
from music_app.services.duplicate_copy_review import DuplicateCopyReferenceService
from music_app.services.folder_file_counts import (
    FolderFileCountStore,
    FolderReading,
    at_or_below_sql,
    backfill_progress,
)
from music_app.services.postgres_connections import pooled_connection
from music_app.services.rating_choice import copies_of_one_album


class DuplicateCopyPreviewConflict(ValueError):
    """The requested copy is unavailable or changed."""


@dataclass(frozen=True)
class PreparedDuplicateCopyPreview:
    payload: dict[str, object]
    selected_rows: tuple[dict[str, object], ...]
    survivor_rows: tuple[dict[str, object], ...]
    album_root: Path
    configured_root_id: str
    # The deleted copy's music files no remaining copy holds, and the remaining copy's folder they would go to.
    extra_paths: tuple[str, ...] = ()
    extra_target: Path | None = None
    # The listed copies as the rating choice compares them (``rated_copies``).
    rated_copies: tuple[dict[str, object], ...] = ()
    # The deleted copy among them.
    deleted_copy_ref: str = ""


def _conflict():
    raise DuplicateCopyPreviewConflict("The selected copy inventory changed. Refresh the copies before continuing.")


def _folder_name(private_path: str) -> str:
    """The album folder of a copy's file by its name as the library holds it (``physical_album_root`` folds its
    case), never by its full path."""
    parts = Path(private_path).parts
    return parts[max(len(Path(physical_album_root(private_path)).parts), 1) - 1]


def _folder_conflict(private_path: str):
    """The album folder of a copy's file no longer matches the library on disk: named."""
    name = _folder_name(private_path)
    raise DuplicateCopyPreviewConflict(
        f'The folder "{name}" changed on disk and no longer matches the library. '
        "Refresh the copies before continuing."
    )


_FILE_COLUMNS = (
    "id", "track_id", "library_root_id", "private_path", "modified_at", "file_size_bytes", "last_seen_at",
    "scan_cache_stale", "source", "root_path", "is_active", "configured_root_id", "root_kind",
)
_YEAR_KEY = re.compile(r"::year::(\d{4})$")
# The copies the Problematic Files detail lists for an album are its stored duplicate result (migration 0268),
# which the save, watcher and scan paths keep current. One keyed statement reads that listing with each listed
# file's current row and the stored file counts of each copy's folder (migration 0362): the detail is not
# rebuilt and the disk is not touched to open the Delete dialog.
_LISTED_COPY_FILES_SQL = """
    with stored as materialized (
      select results.album_key, results.result
      from library.album_duplicate_results results
      where results.library_id = %(library_id)s and results.album_key = any(%(album_keys)s::text[])
    ), listed as materialized (
      select stored.album_key as listed_album_key, source.ordinality as source_index,
             track.ordinality as track_index, track.value ->> 'path' as listed_path,
             coalesce(track.value ->> 'stray_copy', '') = 'true' as listed_stray_copy,
             track.value ->> 'year' as listed_year, track.value ->> 'title' as listed_title,
             track.value ->> 'disc_number' as listed_disc_number
      from stored
      cross join lateral jsonb_array_elements(coalesce(stored.result -> 'duplicate_sources', '[]'::jsonb))
        with ordinality as source(value, ordinality)
      cross join lateral jsonb_array_elements(coalesce(source.value -> 'tracks', '[]'::jsonb))
        with ordinality as track(value, ordinality)
    ), copy_folders as materialized (
      -- A copy is one album folder (the delete refuses any other): the folder of its first listed file.
      select listed.listed_album_key, listed.source_index, """ + physical_album_root_sql("listed.listed_path") + """
               as folder_key
      from listed where listed.track_index = 1
    ), copy_folder_files as materialized (
      select copy_folders.listed_album_key, copy_folders.source_index, counts.folder_counted,
             counts.folder_audio_file_count, counts.folder_other_file_count
      from copy_folders cross join lateral (
        select coalesce(bool_or(stored.folder_key = copy_folders.folder_key), false) as folder_counted,
               coalesce(sum(stored.audio_file_count), 0)::integer as folder_audio_file_count,
               coalesce(sum(stored.other_file_count), 0)::integer as folder_other_file_count
        from library.local_folder_file_counts stored
        where stored.library_id = %(library_id)s
          and """ + at_or_below_sql("stored.folder_key", "copy_folders.folder_key") + """
      ) counts
    )
    select listed.listed_album_key, listed.source_index, listed.track_index, listed.listed_path,
           listed.listed_stray_copy, listed.listed_year, listed.listed_title, listed.listed_disc_number,
           folder_files.folder_counted, folder_files.folder_audio_file_count, folder_files.folder_other_file_count,
           files.id, files.track_id, files.library_root_id, files.private_path, files.modified_at,
           files.file_size_bytes, files.last_seen_at, files.scan_cache_stale, files.source,
           files.root_path, files.is_active, files.configured_root_id, files.root_kind
    from listed
    left join copy_folder_files folder_files
      on folder_files.listed_album_key = listed.listed_album_key and folder_files.source_index = listed.source_index
    left join lateral (
      select files.id, files.track_id, files.library_root_id, files.private_path,
             files.modified_at, files.file_size_bytes, files.last_seen_at, files.scan_cache_stale,
             files.metadata #>> '{scan_cache,source}' as source,
             roots.root_path, roots.is_active, roots.metadata ->> 'root_id' as configured_root_id,
             roots.root_kind
      from library.local_track_files files
      join library.local_tracks tracks on tracks.id = files.track_id
      join library.library_roots roots on roots.id = files.library_root_id
        and roots.library_id = tracks.library_id
      where tracks.library_id = %(library_id)s and files.private_path = listed.listed_path
      offset 0
    ) files on true
    order by listed.listed_album_key, listed.source_index, listed.track_index, files.id
"""
_COPY_FILES_SQL = """
    select files.id, files.track_id, files.library_root_id, files.private_path,
           files.modified_at, files.file_size_bytes, files.last_seen_at,
           files.scan_cache_stale,
           files.metadata #>> '{scan_cache,source}' as source,
           roots.root_path, roots.is_active,
           roots.metadata ->> 'root_id' as configured_root_id, roots.root_kind
    from library.local_track_files files
    join library.local_tracks tracks on tracks.id = files.track_id
    join library.library_roots roots on roots.id = files.library_root_id
      and roots.library_id = tracks.library_id
    where tracks.library_id = %(library_id)s
      and files.private_path = any(%(paths)s::text[])
    order by files.id
"""


def _year(value: object) -> int | None:
    text = str(value if value is not None else "").strip()
    return int(text) if text.isdigit() else None


def _stored_listing(rows: list[dict[str, object]], album_key: str):
    """The copies listed for ``album_key`` by its stored duplicate result, and their files' rows; None when no
    stored result names it. A year-split album (``<key>::year::YYYY``) lists the copies of its year from its
    album's result, as the detail does."""
    by_key: dict[str, list[dict[str, object]]] = {}
    for row in rows:
        if row.get("listed_path"):
            by_key.setdefault(str(row.get("listed_album_key")), []).append(row)
    year = None
    listed = by_key.get(album_key)
    if listed is None and (match := _YEAR_KEY.search(album_key)):
        listed, year = by_key.get(album_key[:match.start()]), int(match.group(1))
    if listed is None:
        return None
    sources: dict[object, dict[object, dict[str, object]]] = {}
    for row in listed:
        sources.setdefault(row.get("source_index"), {}).setdefault(row.get("track_index"), row)
    copies = [[tracks[index] for index in sorted(tracks)] for _source, tracks in sorted(sources.items())]
    if year is not None:
        copies = [copy for copy in copies if all(_year(row.get("listed_year")) == year for row in copy)]
    files = {
        row["id"]: {column: row.get(column) for column in _FILE_COLUMNS}
        for row in listed if row.get("id") is not None
    }
    return (
        [{"tracks": [{"path": row["listed_path"], "stray_copy": row.get("listed_stray_copy") is True,
                      "title": row.get("listed_title"), "disc_number": row.get("listed_disc_number")} for row in copy],
          "folder_files": _stored_folder_files(copy[0])}
         for copy in copies],
        [files[file_id] for file_id in sorted(files)],
    )


def _stored_folder_files(row: Mapping[str, object]) -> tuple[int, int] | None:
    """The stored (audio, other) file counts of a copy's folder; None until its folder was counted."""
    if row.get("folder_counted") is not True:
        return None
    audio, other = row.get("folder_audio_file_count"), row.get("folder_other_file_count")
    return (audio, other) if type(audio) is int and type(other) is int and min(audio, other) >= 0 else None


def problematic_duplicate_sources(config: Mapping[str, object], album_key: str) -> object:
    """The copies the Problematic Files detail lists, and issued copy references for: only for a key no stored
    duplicate result names (``_stored_listing``)."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    detail = PostgresLibraryBrowseRepository(config).build_problematic_file_detail_payload(album_key)
    return detail.get("duplicate_sources") if isinstance(detail, Mapping) else None


def _song(track: Mapping[str, object]) -> tuple[int, str] | None:
    """A listed track's song as the duplicates check compares copies: its disc and folded title; None when it
    has no title, so it is never taken for a song another copy lacks."""
    from music_app.services.library import _normalized_duplicate_card_text

    title = _normalized_duplicate_card_text(track.get("title"))
    if not title or title == "unknown track":
        return None
    disc = str(track.get("disc_number") or "").strip()
    return (int(disc) if disc.isdigit() and int(disc) > 0 else 1, title)


def _source_copies(sources):
    """Each listed copy's track paths, exactly as its reference was issued, whether it is a guest's stray
    copy (a track of another album's folder, never a removable copy of this one), its folder's stored
    (audio, other) file counts when known, and each path's song (``_song``)."""
    if not isinstance(sources, list):
        _conflict()
    copies = []
    for source in sources:
        tracks = source.get("tracks") if isinstance(source, Mapping) else None
        if not isinstance(tracks, list):
            _conflict()
        tracks = [track for track in tracks if isinstance(track, dict)]
        if not tracks or any(not isinstance(track.get("path"), str) or not track["path"] for track in tracks):
            _conflict()
        copies.append((
            [track["path"] for track in tracks], any(track.get("stray_copy") for track in tracks),
            source.get("folder_files"), {track["path"]: _song(track) for track in tracks},
        ))
    return copies


def _plain(path: Path):
    """The lstat of ``path``; ValueError for a link or reparse point."""
    result = path.lstat()
    if stat.S_ISLNK(result.st_mode) or getattr(result, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("A copy's file is a link.")
    return result


class DuplicateCopyPreviewService:
    def __init__(self, config: Mapping[str, object], *, connect=None, load_duplicate_sources=None):
        self._database_url = config.get("ALBUM_HAVEN_APP_DATABASE_URL")
        self._connect = connect or pooled_connection
        self._load_duplicate_sources = load_duplicate_sources or (
            lambda album_key: problematic_duplicate_sources(config, album_key)
        )
        self._references = DuplicateCopyReferenceService(config)
        self._config = config
        self._folder_files = FolderFileCountStore(config, connect=self._connect)
        policy = config.get("hmac")
        self._secret = policy["secret"].encode("utf-8")
        self._version = policy["key_version"]

    @staticmethod
    def _groups(rows):
        groups = {}
        for row in rows:
            try:
                if (
                    type(row["id"]) is not int
                    or type(row["track_id"]) is not int
                    or type(row["library_root_id"]) is not int
                    or not isinstance(row["private_path"], str)
                    or not isinstance(row["root_path"], str)
                    or not isinstance(row["modified_at"], datetime)
                    or not isinstance(row["last_seen_at"], datetime)
                    or row["modified_at"].utcoffset() is None
                    or row["last_seen_at"].utcoffset() is None
                    or type(row["file_size_bytes"]) is not int
                    or row["file_size_bytes"] < 0
                    or min(row["id"], row["track_id"], row["library_root_id"]) < 1
                    or row["is_active"] is not True
                    or row["scan_cache_stale"] is not False
                    or row["source"] != "runtime_scan_cache"
                    or not row["configured_root_id"]
                ):
                    _conflict()
                root = Path(row["root_path"])
                path = Path(row["private_path"])
                relative = path.relative_to(root)
                if not root.is_absolute() or not relative.parts or ".." in relative.parts:
                    _conflict()
                key = (row["library_root_id"], physical_album_root(row["private_path"]))
                groups.setdefault(key, []).append(row)
            except (KeyError, TypeError, ValueError):
                _conflict()
        return groups

    @staticmethod
    def _validate_indexed_file(row):
        """On confirm: the indexed file is on disk as the library last saw it, or its folder is named."""
        root = Path(row["root_path"])
        path = Path(row["private_path"])
        try:
            relative = path.relative_to(root)
            root_stat = _plain(root)
            actual = _plain(path)
            matches = (
                root.is_absolute()
                and bool(relative.parts)
                and ".." not in relative.parts
                and stat.S_ISDIR(root_stat.st_mode)
                and root.resolve(strict=True) == root
                and stat.S_ISREG(actual.st_mode)
                and path.resolve(strict=True) == path
                and actual.st_size == row["file_size_bytes"]
                and stored_modified_at(actual.st_mtime) == row["modified_at"]
            )
        except (OSError, RuntimeError, ValueError):
            matches = False
        if not matches:
            _folder_conflict(row["private_path"])

    def _confirmation_ref(self, library_id, album_key, selected, survivors, folder_files):
        def generation(role, row):
            return [
                role,
                row["id"],
                row["track_id"],
                row["library_root_id"],
                row["modified_at"].isoformat(),
                row["file_size_bytes"],
                row["last_seen_at"].isoformat(),
            ]

        # The folder's file counts the dialog stated: a confirmation is for exactly what it showed.
        value = json.dumps(
            [library_id, album_key, *[generation("selected", row) for row in selected],
             *[generation("survivor", row) for row in survivors],
             *([["folder_files", *folder_files]] if folder_files is not None else [])],
            separators=(",", ":"),
        )
        digest = keyed_bucket_digest(
            secret=self._secret,
            key_version=self._version,
            domain="duplicate-copy-confirmation-v1",
            normalized_value=value,
        ).digest
        return f"dcc1.{self._version}.{base64.urlsafe_b64encode(digest).decode('ascii').rstrip('=')}"

    def _inventory(self, selected, album_root, stored_folder_files):
        """On confirm: one walk of the selected copy's folder, which must hold its indexed files unchanged and,
        when the dialog stated them, exactly the audio and other files it stated; the count of its files that
        are not the copy's indexed ones. A folder that no longer matches is named; its stated counts are then
        replaced by what the walk read, so the refreshed dialog states them."""
        root = Path(selected[0]["root_path"])
        indexed = {Path(row["private_path"]): row for row in selected}
        audio_extensions = self._folder_files.audio_extensions
        seen_indexed = set()
        other_files = 0
        reading = FolderReading()
        walked_at = datetime.now(timezone.utc)
        reading.counts[str(album_root)] = (0, 0, walked_at)
        try:
            if not stat.S_ISDIR(_plain(root).st_mode) or not stat.S_ISDIR(_plain(album_root).st_mode):
                raise ValueError("A copy's folder is not a folder.")
            for entry in album_root.rglob("*"):
                actual = _plain(entry)
                if stat.S_ISDIR(actual.st_mode):
                    reading.counts.setdefault(str(entry), (0, 0, walked_at))
                if stat.S_ISREG(actual.st_mode):
                    audio, other, _at = reading.counts.get(str(entry.parent)) or (0, 0, walked_at)
                    is_audio = entry.suffix.casefold() in audio_extensions
                    reading.counts[str(entry.parent)] = (audio + is_audio, other + (not is_audio), walked_at)
                    row = indexed.get(entry)
                    if row is None:
                        other_files += 1
                        continue
                    if (actual.st_size != row["file_size_bytes"]
                            or stored_modified_at(actual.st_mtime) != row["modified_at"]):
                        raise ValueError("An indexed file changed.")
                    seen_indexed.add(entry)
                elif not stat.S_ISDIR(actual.st_mode):
                    raise ValueError("A copy's folder holds a link.")
        except (OSError, RuntimeError, ValueError):
            _folder_conflict(selected[0]["private_path"])
        if seen_indexed != set(indexed):
            _folder_conflict(selected[0]["private_path"])
        if stored_folder_files is not None and reading.totals() != tuple(stored_folder_files):
            reading.replaced[str(album_root)] = walked_at
            try:
                self._folder_files.write(reading)
            finally:
                _folder_conflict(selected[0]["private_path"])
        return other_files

    def _listed_copies(self, library_id: int, album_key: str):
        """The copies the detail lists for ``album_key`` and their files' current rows: one keyed read of the
        stored duplicate result. Only a key no stored result names (a year-split album filed under another
        key, or results still being prepared) asks the detail itself, then reads the files by path."""
        album_keys = sorted({album_key, _YEAR_KEY.sub("", album_key)})
        with self._connect(self._database_url) as connection:
            rows = [dict(row) for row in connection.execute(
                _LISTED_COPY_FILES_SQL, {"library_id": library_id, "album_keys": album_keys},
            ).fetchall()]
        listing = _stored_listing(rows, album_key)
        if listing is not None:
            return listing
        sources = self._load_duplicate_sources(album_key)
        paths = sorted({path for paths, _stray, _files, _songs in _source_copies(sources) for path in paths})
        if not paths or len(paths) > 2000:
            _conflict()
        with self._connect(self._database_url) as connection:
            files = [dict(row) for row in connection.execute(
                _COPY_FILES_SQL, {"library_id": library_id, "paths": paths},
            ).fetchall()]
        return sources, files

    def prepare(
        self, *, library_id: int, album_key: str, copy_ref: str, on_disk: bool = True,
    ) -> PreparedDuplicateCopyPreview:
        """The selected copy, its surviving copies and their files' generations, from the library's rows.
        ``on_disk`` (the confirmed delete) also checks every file and walks the selected copy's folder; the
        Delete dialog opens without touching the disk."""
        if type(library_id) is not int or library_id < 1 or not isinstance(album_key, str) or not album_key:
            _conflict()
        # The copies are the ones the detail listed: they can span several album rows, and they leave
        # out the album's stale, inactive-root and non-member files, so the album's own rows are not them.
        sources, files = self._listed_copies(library_id, album_key)
        copies = _source_copies(sources)
        matches = [index for index, (paths, _stray, _files, _songs) in enumerate(copies) if self._references.matches(
            copy_ref,
            library_id=library_id,
            album_key=album_key,
            paths=paths,
        )]
        if len(matches) != 1 or copies[matches[0]][1]:
            _conflict()
        selected_paths = set(copies[matches[0]][0])
        folder_files = copies[matches[0]][2]
        survivor_copies = [
            set(paths) for index, (paths, stray, _files, _songs) in enumerate(copies)
            if index != matches[0] and not stray
        ]
        # The deleted copy's songs no remaining copy holds: offered for copying into the first remaining copy.
        kept_songs = {song for index, (_paths, stray, _files, songs) in enumerate(copies)
                      if index != matches[0] and not stray for song in songs.values() if song}
        selected_songs = copies[matches[0]][3]
        extra_paths = tuple(path for path in copies[matches[0]][0]
                            if selected_songs[path] and selected_songs[path] not in kept_songs)
        first_survivor = next(paths for index, (paths, stray, _files, _songs) in enumerate(copies)
                              if index != matches[0] and not stray) if survivor_copies else []
        wanted = selected_paths.union(*survivor_copies)
        if not survivor_copies or len(wanted) > 2000:
            _conflict()
        rows = [row for row in files if row.get("private_path") in wanted]
        if sorted(str(row.get("private_path")) for row in rows) != sorted(wanted):
            _conflict()
        groups = self._groups(rows)
        selected = [row for row in rows if row["private_path"] in selected_paths]
        survivors = [row for row in rows if row["private_path"] not in selected_paths]
        selected_groups = {
            key for key, group in groups.items() if any(row["private_path"] in selected_paths for row in group)
        }
        # The selected copy is one whole folder that holds no surviving copy's file, and never a whole root.
        if len(selected_groups) != 1 or len(groups[next(iter(selected_groups))]) != len(selected):
            _conflict()
        album_root = Path(physical_album_root(selected[0]["private_path"]))
        try:
            if not album_root.relative_to(Path(selected[0]["root_path"])).parts:
                _conflict()
        except ValueError:
            _conflict()
        payload = {
            "folder_name": _folder_name(selected[0]["private_path"]),
            "indexed_audio_file_count": len(selected),
            "surviving_copy_count": len(survivor_copies),
            "confirmation_ref": self._confirmation_ref(library_id, album_key, selected, survivors, folder_files),
        }
        extra_target = Path(physical_album_root(first_survivor[0])) if extra_paths else None
        if extra_paths:
            payload["extra_files"] = [Path(path).name for path in extra_paths]
            payload["extra_target_folder"] = _folder_name(first_survivor[0])
        if folder_files is not None:
            # What the folder deletion removes, as the library last read the folder (migration 0362).
            payload["folder_audio_file_count"], payload["folder_other_file_count"] = folder_files
        elif (progress := backfill_progress(self._config)) is not None:
            payload["folder_counting"] = progress
        if on_disk:
            for row in rows:
                self._validate_indexed_file(row)
            payload["other_file_count"] = self._inventory(selected, album_root, folder_files)
        return PreparedDuplicateCopyPreview(
            payload=payload,
            selected_rows=tuple(selected),
            survivor_rows=tuple(survivors),
            album_root=album_root,
            configured_root_id=str(selected[0]["configured_root_id"]),
            extra_paths=extra_paths,
            extra_target=extra_target,
            deleted_copy_ref=f"copy-{matches[0]}",
            # The copies' roots as their files' rows name them: no other read.
            rated_copies=copies_of_one_album(sources, [
                {"path": root_path, "category": kind}
                for root_path, kind in {(row["root_path"], row.get("root_kind")) for row in rows}]),
        )

    def preview(self, *, library_id: int, album_key: str, copy_ref: str) -> dict[str, object]:
        """What the Delete dialog shows, from the library's rows only."""
        return self.prepare(
            library_id=library_id,
            album_key=album_key,
            copy_ref=copy_ref,
            on_disk=False,
        ).payload
