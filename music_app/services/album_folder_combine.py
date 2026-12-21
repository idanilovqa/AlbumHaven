"""Combine: one album in several album folders becomes one folder.

The user keeps one of the album's folders, as Problematic Files lists them (``folder_sources`` of the album's
detail, each signed by DuplicateCopyReferenceService like a copy). Every music file of the other folders moves
into the kept folder under the kept folder's own naming as one recorded relocation (the Edits Queue's
``relocate_many``, which repoints the files' rows and keeps their old links playing), the moved files' entries are
published for those files only, and each other folder that is left empty is removed. Nothing moves when a name is
taken, a folder holds a CUE sheet, or the album's folders changed since they were listed; a move that fails puts
the moved files back.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import os
from pathlib import Path
import re

from music_app.services.musicbrainz_file_steps import FileStepFailed
from music_app.services.save_tasks import acquire_structural_tag_edit_reservation, structural_tag_edit_resource_keys

_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
# A kept file's name: its number (with any disc prefix), a separator, then the rest ("07 - Title", "1-07. Title").
_NUMBERED = re.compile(r"^(?P<number>\d+(?:-\d+)?)(?P<separator>\s*(?:-|\.|_)\s*|\s+)")


_TRACK_IDS_SQL = """
    select private_path, track_id from library.local_track_files where private_path = any(%(paths)s::text[])
"""


# An edition's albums' playable files, by key, in path order: the stored paths only, no folder read.
_EDITION_TRACKS_SQL = """
    select albums.album_key, files.private_path as path, tracks.title,
           case when tracks.track_number > 0 then tracks.track_number end as track_number,
           coalesce(nullif(tracks.disc_number, 0), 1) as disc_number
    from library.local_albums albums
    join library.local_tracks tracks on tracks.library_id = albums.library_id and tracks.album_id = albums.id
    join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
    where albums.library_id = %(library_id)s and albums.album_key = any(%(album_keys)s::text[])
    order by files.private_path
"""


def folder_sources(tracks: Iterable[Mapping[str, object]], groups: list[list[str]] | None = None) -> list[dict]:
    """The tracks' album folders as Combine lists them ({folder_path, tracks}), in path order: one per group of
    ``groups`` (the folder rule's album folders), or by default one per album folder, its disc and nested
    folders included. Each folder is named in its files' own letter case. Decided from the paths, nothing read."""
    from music_app.services.album_local_membership import physical_album_folder
    from music_app.services.album_separation import album_folder_groups

    keyed = [(physical_album_folder(track["path"]), track) for track in tracks if track.get("path")]
    if groups is None:
        folders = sorted({folder for folder, _track in keyed})
        groups = album_folder_groups({**track, "folder": folder} for folder, track in keyed) or [[f] for f in folders]
    sources = []
    for group in groups:
        members = set(group)
        group_tracks = [track for folder, track in keyed if folder in members]
        if not group_tracks:
            continue
        # The deepest folder every one of the group's files is in.
        split = [re.split(r"[\\/]", str(track["path"]))[:-1] for track in group_tracks]
        common = []
        for names in zip(*split):
            if len(set(names)) != 1:
                break
            common.append(names[0])
        separator = "\\" if "\\" in str(group_tracks[0]["path"]) else "/"
        sources.append({"folder_path": separator.join(common), "tracks": group_tracks})
    return sources


def folder_review_for(connection, library_id: int, discs: Iterable[Mapping[str, object]]) -> list[dict]:
    """An edition's albums' folders for review, in the edition's disc order (``discs``: edition_parts' ``discs``,
    [{album_key, disc_number}]): each of folder_sources' folders with its ``album_key`` and that album's
    ``disc_number`` in the edition. One keyed read of the stored track paths; no folder is read. The route
    signs each folder like a copy, under its own album key, and only path readers see the paths."""
    discs = [(str(disc["album_key"]), int(disc["disc_number"])) for disc in discs]
    if not discs:
        return []
    by_album: dict[str, list[dict]] = {key: [] for key, _disc in discs}
    for row in connection.execute(_EDITION_TRACKS_SQL, {"library_id": int(library_id),
                                                        "album_keys": list(by_album)}).fetchall():
        if (key := str(row["album_key"])) in by_album:
            by_album[key].append({name: row[name] for name in ("path", "track_number", "disc_number", "title")})
    return [{**source, "album_key": key, "disc_number": disc}
            for key, disc in sorted(discs, key=lambda part: part[1]) for source in folder_sources(by_album[key])]


class AlbumCombineConflict(ValueError):
    """Nothing was moved: the request no longer matches the album, or a move would overwrite a file."""


def _changed():
    raise AlbumCombineConflict("The album's folders changed. Refresh Problematic Files before combining.")


def _naming(kept_names: Iterable[str]) -> tuple[int, str]:
    """The kept folder's number width and separator, the most common among its numbered files; "NN - " else."""
    widths: dict[tuple[int, str], int] = {}
    for name in kept_names:
        if match := _NUMBERED.match(name):
            number = match["number"].rsplit("-", 1)[-1]
            key = (len(number), match["separator"])
            widths[key] = widths.get(key, 0) + 1
    return max(widths, key=widths.get) if widths else (2, " - ")


def combined_file_name(track: Mapping[str, object], naming: tuple[int, str], *, multi_disc: bool) -> str:
    """A moved file's name in the kept folder: its number padded like the kept files, the kept files'
    separator, its title; a disc prefix ("2-07") on a multi-disc album. A file with no number or title keeps
    its own name."""
    path = str(track.get("path") or "")
    suffix = Path(path.replace("\\", "/")).suffix
    title = " ".join(_INVALID.sub(" ", str(track.get("title") or "")).split()).rstrip(". ")
    try:
        number = int(track.get("track_number") or 0)
        disc = int(track.get("disc_number") or 1)
    except (TypeError, ValueError):
        number = 0
    if number <= 0 or not title:
        return Path(path.replace("\\", "/")).name
    width, separator = naming
    position = f"{number:0{width}d}"
    if multi_disc:
        position = f"{disc or 1}-{position}"
    return f"{position}{separator}{title}{suffix}"


def plan_combine(folder_sources: list[Mapping[str, object]], keep_index: int) -> list[tuple[str, str]]:
    """(source, destination) for every music file of the folders not kept; refuses a destination that is taken
    on disk or by another moved file before anything moves."""
    kept = folder_sources[keep_index]
    kept_folder = Path(str(kept["folder_path"]))
    kept_names = [Path(str(track.get("path") or "").replace("\\", "/")).name for track in kept["tracks"]]
    naming = _naming(kept_names)
    discs = {int(track.get("disc_number") or 1) for source in folder_sources for track in source["tracks"]
             if str(track.get("disc_number") or "").isdigit()}
    taken = {name.casefold() for name in kept_names}
    plan = []
    for index, source in enumerate(folder_sources):
        if index == keep_index:
            continue
        for track in source["tracks"]:
            name = combined_file_name(track, naming, multi_disc=len(discs) > 1)
            destination = kept_folder / name
            if name.casefold() in taken or destination.exists():
                raise AlbumCombineConflict(
                    f'"{name}" is already in the folder "{kept_folder.name}". Nothing was moved.')
            taken.add(name.casefold())
            plan.append((str(track["path"]), str(destination)))
    return plan


def remove_if_empty(folder: Path, stop: Path) -> bool:
    """Removes the folder and its empty subfolders when no file is left in them; True when it is gone."""
    for directory, _subfolders, files in os.walk(folder, topdown=False):
        if files:
            return False
        if Path(directory) != stop:
            try:
                Path(directory).rmdir()
            except OSError:
                return False
    return not folder.exists()


class AlbumFolderCombineService:
    def __init__(self, config, *, load_detail: Callable[[str], Mapping[str, object] | None], references,
                 publish: Callable[..., Mapping[str, object]], refresh_entries: Callable[[dict[str, str]], dict],
                 root_for_path: Callable[[str], str | None], relocate: Callable[..., None],
                 track_ids: Callable[[list[str]], Mapping[str, int]], reservation_acquirer=None):
        self._config = config
        self._load_detail = load_detail
        self._references = references
        self._publish = publish
        self._refresh_entries = refresh_entries
        self._root_for_path = root_for_path
        self._reserve = reservation_acquirer or acquire_structural_tag_edit_reservation
        self._relocate = relocate
        self._track_ids = track_ids

    def _sources(self, library_id: int, album_key: str, keep_ref: object) -> tuple[list, int]:
        detail = self._load_detail(album_key) or {}
        sources = [source for source in detail.get("folder_sources") or () if isinstance(source, Mapping)]
        keep = next((index for index, source in enumerate(sources) if self._references.matches(
            keep_ref, library_id=library_id, album_key=album_key,
            paths=[track.get("path") for track in source.get("tracks") or ()])), None)
        if len(sources) < 2 or keep is None:
            _changed()
        return sources, keep

    def combine(self, *, library_id: int, album_key: str, keep_ref: object) -> dict[str, object]:
        sources, keep = self._sources(library_id, album_key, keep_ref)
        paths = {str(track["path"]) for source in sources for track in source["tracks"]}
        reservation = self._reserve(structural_tag_edit_resource_keys(album_key, paths))
        if reservation is None:
            _changed()
        try:
            # Read again under the reservation: the listing the user chose from is the one combined.
            sources, keep = self._sources(library_id, album_key, keep_ref)
            others = [Path(str(source["folder_path"])) for index, source in enumerate(sources) if index != keep]
            if any(next(folder.glob("*.cue"), None) is not None for folder in others):
                raise AlbumCombineConflict("A folder holds a CUE sheet; combine it by hand. Nothing was moved.")
            plan = plan_combine(sources, keep)
            track_ids = self._track_ids([source for source, _destination in plan])
            try:
                self._relocate(library_id=library_id, album_key=album_key, reserved=True, moves=[
                    {"source": source, "target": destination, "track_id": track_ids.get(source)}
                    for source, destination in plan])
            except FileStepFailed as error:
                reason = str(error)
                raise AlbumCombineConflict(
                    reason if "nothing was moved" in reason.casefold() else f"{reason} Nothing was moved.") from error
            # The relocation repointed the rows and released the publication lock; this publishes the moved
            # files' reread tags and covers only, so it never repoints them again.
            result = self._publish(root_id=self._root_for_path(str(sources[keep]["folder_path"])),
                                   active_file_entries=self._refresh_entries(dict(plan)), moves=())
            kept_folders = [str(folder) for folder in others if not remove_if_empty(folder, folder.parent)]
            return {"moved": len(plan), "kept_folders": kept_folders, "publication": dict(result or {})}
        finally:
            reservation.release()


def album_combine_service(config, auth_policy_config) -> AlbumFolderCombineService:
    """The service as the route runs it: the album's Problematic Files detail read by key, the copy reference
    signer, the Edits Queue's recorded relocation, the moved files' track ids read by path, the moved-file
    publication of the album move, and its tag and cover reread of the moved files."""
    from music_app.services.cache import persist_moved_album_inventory_for_config
    from music_app.services.duplicate_copy_review import DuplicateCopyReferenceService
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.services.library_roots import get_library_roots, root_definition_for_path
    from music_app.services.move_executor import _refresh_cache_after_move
    from music_app.services.musicbrainz_file_steps import FileStepsPostgres
    from music_app.services.postgres_connections import leased_connection

    roots = get_library_roots(config)

    def root_for_path(path: str) -> str | None:
        root = root_definition_for_path(roots, Path(path))
        return str(root.get("id") or "").strip() or None if isinstance(root, dict) else None

    def refresh_entries(moves: dict[str, str]) -> dict:
        entries, new_paths = _refresh_cache_after_move(config=config, previous_file_cache={}, track_path_map=moves)
        return {path: entries[path] for path in new_paths}

    def track_ids(paths: list[str]) -> dict[str, int]:
        """The tracks of these files, one keyed read by path."""
        if not paths:
            return {}
        with leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()) as connection:
            rows = connection.execute(_TRACK_IDS_SQL, {"paths": list(paths)}).fetchall()
        return {str(row["private_path"]): int(row["track_id"]) for row in rows if row["track_id"] is not None}

    return AlbumFolderCombineService(
        config,
        load_detail=PostgresLibraryBrowseRepository(config).build_problematic_file_detail_payload,
        references=DuplicateCopyReferenceService(auth_policy_config),
        publish=lambda **values: persist_moved_album_inventory_for_config(config, **values),
        refresh_entries=refresh_entries,
        root_for_path=root_for_path,
        relocate=FileStepsPostgres(config, roots=roots).relocate_many,
        track_ids=track_ids,
    )
