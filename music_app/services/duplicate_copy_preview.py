"""Read-only, generation-bound previews for explicit duplicate-copy removal."""

import base64
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import stat

from music_app.services.album_local_membership import physical_album_root
from music_app.services.auth_tokens import keyed_bucket_digest
from music_app.services.duplicate_copy_review import DuplicateCopyReferenceService
from music_app.services.postgres_connections import pooled_connection


class DuplicateCopyPreviewConflict(ValueError):
    """The requested copy is unavailable or changed."""


@dataclass(frozen=True)
class PreparedDuplicateCopyPreview:
    payload: dict[str, object]
    selected_rows: tuple[dict[str, object], ...]
    survivor_rows: tuple[dict[str, object], ...]
    album_root: Path
    configured_root_id: str


def _conflict():
    raise DuplicateCopyPreviewConflict("The selected copy inventory changed. Refresh the copies before continuing.")


def problematic_duplicate_sources(config: Mapping[str, object], album_key: str) -> object:
    """The copies the Problematic Files detail lists, and issued copy references for."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    detail = PostgresLibraryBrowseRepository(config).build_problematic_file_detail_payload(album_key)
    return detail.get("duplicate_sources") if isinstance(detail, Mapping) else None


def _source_copies(sources):
    """Each listed copy's track paths, exactly as its reference was issued, and whether it is a
    guest's stray copy (a track of another album's folder, never a removable copy of this one)."""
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
        copies.append(([track["path"] for track in tracks], any(track.get("stray_copy") for track in tracks)))
    return copies


def _lstat(path: Path):
    try:
        result = path.lstat()
    except (OSError, ValueError):
        _conflict()
    if stat.S_ISLNK(result.st_mode) or getattr(result, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        _conflict()
    return result


class DuplicateCopyPreviewService:
    def __init__(self, config: Mapping[str, object], *, connect=None, load_duplicate_sources=None):
        self._database_url = config.get("ALBUM_HAVEN_APP_DATABASE_URL")
        self._connect = connect or pooled_connection
        self._load_duplicate_sources = load_duplicate_sources or (
            lambda album_key: problematic_duplicate_sources(config, album_key)
        )
        self._references = DuplicateCopyReferenceService(config)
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
        root = Path(row["root_path"])
        path = Path(row["private_path"])
        try:
            relative = path.relative_to(root)
            root_stat = _lstat(root)
            actual = _lstat(path)
            if (
                not root.is_absolute()
                or not relative.parts
                or ".." in relative.parts
                or not stat.S_ISDIR(root_stat.st_mode)
                or root.resolve(strict=True) != root
                or not stat.S_ISREG(actual.st_mode)
                or path.resolve(strict=True) != path
                or actual.st_size != row["file_size_bytes"]
                or datetime.fromtimestamp(actual.st_mtime, row["modified_at"].tzinfo) != row["modified_at"]
            ):
                _conflict()
        except (OSError, RuntimeError, ValueError):
            _conflict()

    def _confirmation_ref(self, library_id, album_key, selected, survivors):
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

        value = json.dumps(
            [library_id, album_key, *[generation("selected", row) for row in selected],
             *[generation("survivor", row) for row in survivors]],
            separators=(",", ":"),
        )
        digest = keyed_bucket_digest(
            secret=self._secret,
            key_version=self._version,
            domain="duplicate-copy-confirmation-v1",
            normalized_value=value,
        ).digest
        return f"dcc1.{self._version}.{base64.urlsafe_b64encode(digest).decode('ascii').rstrip('=')}"

    @staticmethod
    def _inventory(selected):
        root = Path(selected[0]["root_path"])
        album_root = Path(physical_album_root(selected[0]["private_path"]))
        try:
            album_relative = album_root.relative_to(root)
        except ValueError:
            _conflict()
        if (
            not album_relative.parts
            or not stat.S_ISDIR(_lstat(root).st_mode)
            or not stat.S_ISDIR(_lstat(album_root).st_mode)
        ):
            _conflict()
        indexed = {Path(row["private_path"]) for row in selected}
        seen_indexed = set()
        other_files = 0
        try:
            entries = album_root.rglob("*")
            for entry in entries:
                actual = _lstat(entry)
                if stat.S_ISREG(actual.st_mode):
                    if entry in indexed:
                        row = next(row for row in selected if Path(row["private_path"]) == entry)
                        if actual.st_size != row["file_size_bytes"] or datetime.fromtimestamp(
                            actual.st_mtime,
                            row["modified_at"].tzinfo,
                        ) != row["modified_at"]:
                            _conflict()
                        seen_indexed.add(entry)
                    else:
                        other_files += 1
                elif not stat.S_ISDIR(actual.st_mode):
                    _conflict()
        except (OSError, RuntimeError, StopIteration, ValueError):
            _conflict()
        if seen_indexed != indexed:
            _conflict()
        return other_files

    def prepare(self, *, library_id: int, album_key: str, copy_ref: str) -> PreparedDuplicateCopyPreview:
        if type(library_id) is not int or library_id < 1 or not isinstance(album_key, str) or not album_key:
            _conflict()
        # The copies are the ones the detail listed: they can span several album rows, and they leave
        # out the album's stale, inactive-root and non-member files, so the album's own rows are not them.
        copies = _source_copies(self._load_duplicate_sources(album_key))
        matches = [index for index, (paths, _stray) in enumerate(copies) if self._references.matches(
            copy_ref,
            library_id=library_id,
            album_key=album_key,
            paths=paths,
        )]
        if len(matches) != 1 or copies[matches[0]][1]:
            _conflict()
        selected_paths = set(copies[matches[0]][0])
        survivor_copies = [set(paths) for index, (paths, stray) in enumerate(copies) if index != matches[0] and not stray]
        wanted = selected_paths.union(*survivor_copies)
        if not survivor_copies or len(wanted) > 2000:
            _conflict()
        with self._connect(self._database_url) as connection:
            rows = [dict(row) for row in connection.execute(
                """select files.id, files.track_id, files.library_root_id, files.private_path,
                          files.modified_at, files.file_size_bytes, files.last_seen_at,
                          files.scan_cache_stale,
                          files.metadata #>> '{scan_cache,source}' as source,
                          roots.root_path, roots.is_active,
                          roots.metadata ->> 'root_id' as configured_root_id
                   from library.local_track_files files
                   join library.local_tracks tracks on tracks.id = files.track_id
                   join library.library_roots roots on roots.id = files.library_root_id
                     and roots.library_id = tracks.library_id
                   where tracks.library_id = %(library_id)s
                     and files.private_path = any(%(paths)s::text[])
                   order by files.id""",
                {"library_id": library_id, "paths": sorted(wanted)},
            ).fetchall()]
        if sorted(str(row.get("private_path")) for row in rows) != sorted(wanted):
            _conflict()
        groups = self._groups(rows)
        for row in rows:
            self._validate_indexed_file(row)
        selected = [row for row in rows if row["private_path"] in selected_paths]
        survivors = [row for row in rows if row["private_path"] not in selected_paths]
        selected_groups = {
            key for key, group in groups.items() if any(row["private_path"] in selected_paths for row in group)
        }
        # The selected copy is one whole folder that holds no surviving copy's file.
        if len(selected_groups) != 1 or len(groups[next(iter(selected_groups))]) != len(selected):
            _conflict()
        other_files = self._inventory(selected)
        payload = {
            "indexed_audio_file_count": len(selected),
            "other_file_count": other_files,
            "surviving_copy_count": len(survivor_copies),
            "confirmation_ref": self._confirmation_ref(library_id, album_key, selected, survivors),
        }
        return PreparedDuplicateCopyPreview(
            payload=payload,
            selected_rows=tuple(selected),
            survivor_rows=tuple(survivors),
            album_root=Path(physical_album_root(selected[0]["private_path"])),
            configured_root_id=str(selected[0]["configured_root_id"]),
        )

    def preview(self, *, library_id: int, album_key: str, copy_ref: str) -> dict[str, object]:
        return self.prepare(
            library_id=library_id,
            album_key=album_key,
            copy_ref=copy_ref,
        ).payload
