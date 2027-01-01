from __future__ import annotations

from collections import Counter

from pathlib import Path

from music_app.services.album_local_membership import (
    current_membership_label,
    physical_album_folder,
    rejected_local_album_paths,
)
from music_app.services.cover_refresh_policy import automatic_cover_repair_minimum_edge
from music_app.services.covers import image_dimensions
from music_app.services.untagged_folder_albums import in_their_folders_albums

# Queue order: no cover, then tiny covers, then covers under the goal size.
_TINY_COVER_EDGE = 500


def _local_cover_edge(cover_path: Path, entry: dict[str, object], entry_cover_path: object) -> int:
    """Shorter side of the folder's cover, from the stored scan size when it describes this file."""
    if str(entry_cover_path or "").strip() == str(cover_path):
        width, height = entry.get("local_cover_width"), entry.get("local_cover_height")
        if type(width) is int and type(height) is int and width > 0 and height > 0:
            return min(width, height)
    if not cover_path.exists():
        return 0
    return min(image_dimensions(cover_path))


def _queue_priority(job: dict[str, object]) -> tuple[int, int]:
    edge = int(job.get("local_cover_edge") or 0)
    if edge <= 0:
        return 0, 0
    return (1 if edge < _TINY_COVER_EDGE else 2), edge


def _album_identity_resolver(file_cache, rejected_paths):
    """The job of an entry without an album id.

    It joins its folder's identified album of the same artist and album when there is exactly one. Otherwise entries
    of the same artist and album are one job unless they state different editions or years.
    """
    album_ids, editions, years = {}, {}, {}
    for raw_path, entry in file_cache.items():
        if raw_path in rejected_paths or current_membership_label(entry.get("local_album_membership_problem")):
            continue
        try:
            folder_key = str(Path(raw_path).parent)
        except Exception:
            continue  # the planner skips it too
        tags = (
            folder_key,
            str(entry.get("album_artist") or entry.get("artist") or "").strip().casefold(),
            str(entry.get("album") or "").strip().casefold(),
        )
        album_id = entry.get("album_id")
        if isinstance(album_id, int) and album_id > 0:
            album_ids.setdefault(tags, set()).add(album_id)
            continue
        if edition := str(entry.get("edition") or "").strip().casefold():
            editions.setdefault(tags, set()).add(edition)
        if isinstance(entry.get("year"), int):
            years.setdefault(tags, set()).add(entry["year"])

    def identity(folder_key, artist, album, edition, year):
        tags = (folder_key, artist.casefold(), album.casefold())
        identified = album_ids.get(tags, ())
        if artist and album and len(identified) == 1:
            return ("id", *identified)
        edition = edition.casefold()
        if not edition and len(stated := editions.get(tags, ())) == 1:
            edition, = stated
        if year is None and len(stated := years.get(tags, ())) == 1:
            year, = stated
        return ("tags", *tags[1:], edition, year)

    return identity


def build_cover_refresh_jobs(
    file_cache: dict[str, dict[str, object]],
    *,
    require_missing_cover: bool = False,
    logger=None,
) -> list[dict[str, object]]:
    # An album the library names from its folders is planned, and searched, by that name.
    file_cache = in_their_folders_albums(file_cache)
    jobs_by_folder: dict[tuple[object, ...], dict[str, object]] = {}
    album_ids_by_folder: dict[str, set[int]] = {}
    skipped_folders: list[dict[str, object]] = []
    cover_edges: dict[str, int] = {}
    rejected_paths = rejected_local_album_paths(
        {**entry, "path": raw_path} for raw_path, entry in file_cache.items()
    )

    album_identity_for = _album_identity_resolver(file_cache, rejected_paths)
    for raw_path, entry in file_cache.items():
        if raw_path in rejected_paths or current_membership_label(entry.get("local_album_membership_problem")):
            continue
        try:
            folder = Path(raw_path).parent
        except Exception:
            continue

        folder_key = str(folder)
        entry_album_id = (
            entry.get("album_id")
            if isinstance(entry.get("album_id"), int) and entry["album_id"] > 0
            else None
        )
        entry_artist = str(entry.get("album_artist") or entry.get("artist") or "").strip()
        entry_album = str(entry.get("album") or "").strip()
        entry_edition = str(entry.get("edition") or "").strip()
        entry_year = entry.get("year") if isinstance(entry.get("year"), int) else None
        album_identity = (
            ("id", entry_album_id)
            if entry_album_id is not None
            else album_identity_for(folder_key, entry_artist, entry_album, entry_edition, entry_year)
        )
        job = jobs_by_folder.setdefault(
            (folder_key, *album_identity),
            {
                "folder": folder,
                "track_paths": [],
                "artist": entry_artist,
                "album": entry_album,
                "edition": entry_edition,
                "year": entry_year,
                "album_id": entry_album_id,
                "cover_selection_origin": None,
                "cover_selection_provenance": None,
                "selected_cover_revision": entry.get("selected_cover_revision", entry.get("cover_revision")),
                "selected_remote_cover_url": entry.get("selected_remote_cover_url", entry.get("remote_cover_url")),
                "selected_remote_cover_width": entry.get("selected_remote_cover_width", entry.get("remote_cover_width")),
                "selected_remote_cover_height": entry.get("selected_remote_cover_height", entry.get("remote_cover_height")),
                "selected_cover_path": (
                    str(entry.get("selected_cover_path") or "").strip() or None
                ) if entry_album_id is not None else None,
                "selected_cover_path_conflict": False,
                "needs_cover_fetch": False,
                "local_cover_edge": None,
            },
        )
        track_paths = job.get("track_paths")
        if isinstance(track_paths, list):
            track_paths.append(raw_path)
        if entry_album_id is not None:
            album_ids_by_folder.setdefault(folder_key, set()).add(entry_album_id)
        if not job.get("edition"):
            job["edition"] = entry_edition
        if job.get("year") is None:
            job["year"] = entry_year
        if job.get("album_id") is None and entry_album_id is not None:
            for field in (
                "selected_cover_path",
                "selected_cover_revision",
                "selected_remote_cover_url",
                "selected_remote_cover_width",
                "selected_remote_cover_height",
                "cover_selection_origin",
                "cover_selection_provenance",
            ):
                job[field] = None
            job["album_id"] = entry_album_id
        entry_selected_cover_path = str(entry.get("selected_cover_path") or "").strip() or None
        if entry_album_id is not None and entry_album_id != job.get("album_id"):
            job["selected_cover_path_conflict"] = True
            for field in (
                "selected_cover_path",
                "selected_cover_revision",
                "selected_remote_cover_url",
                "selected_remote_cover_width",
                "selected_remote_cover_height",
                "cover_selection_origin",
                "cover_selection_provenance",
            ):
                job[field] = None
        elif (
            entry_album_id is not None
            and entry_selected_cover_path
            and not job.get("selected_cover_path_conflict")
        ):
            if job.get("selected_cover_path") not in {None, entry_selected_cover_path}:
                job["selected_cover_path"] = None
                job["selected_cover_path_conflict"] = True
            else:
                job["selected_cover_path"] = entry_selected_cover_path
        stored_origin = str(entry.get("selected_cover_origin", entry.get("cover_selection_origin")) or "").strip().casefold()
        selection_identity_matches = (
            entry_album_id == job.get("album_id")
            and not job.get("selected_cover_path_conflict")
        )
        if selection_identity_matches:
            if stored_origin == "user" or (
                stored_origin == "automatic" and job.get("cover_selection_origin") != "user"
            ):
                job["cover_selection_origin"] = stored_origin
            if entry.get("selected_cover_provenance", entry.get("cover_selection_provenance")) == "explicit":
                job["cover_selection_provenance"] = "explicit"

        if selection_identity_matches and (
            stored_origin == "user" or job.get("cover_selection_provenance") == "explicit"
        ):
            for field in (
                "selected_cover_revision",
                "selected_remote_cover_url",
                "selected_remote_cover_width",
                "selected_remote_cover_height",
            ):
                value = entry.get(field, entry.get(field.removeprefix("selected_")))
                if value not in {None, ""}:
                    job[field] = value

        entry_cover_path = entry.get("cover_path") if selection_identity_matches else None
        cover_value = str(job.get("selected_cover_path") or entry_cover_path or "").strip()
        cover_path = Path(cover_value) if cover_value else None
        minimum_edge = 1200 if job.get("cover_selection_provenance") == "explicit" else automatic_cover_repair_minimum_edge()
        if cover_path is None:
            if job.get("selected_remote_cover_url") and all(
                int(job.get(field) or 0) >= minimum_edge for field in ("selected_remote_cover_width", "selected_remote_cover_height")
            ):
                job["needs_cover_fetch"] = False
                continue
            job["needs_cover_fetch"] = True
            job["local_cover_edge"] = 0
            continue
        if cover_value not in cover_edges:
            cover_edges[cover_value] = _local_cover_edge(cover_path, entry, entry_cover_path)
        job["local_cover_edge"] = cover_edges[cover_value]
        if cover_edges[cover_value] < minimum_edge:
            job["needs_cover_fetch"] = True
        elif job.get("selected_cover_path"):
            job["needs_cover_fetch"] = False

    # A folder planned for several albums is shared; only a real multi-album folder (the owner's strict rule,
    # 2026-11-24) lets its automatic recovery re-apply the folder's image to each album.
    from music_app.services.multi_album_folders import strict_multi_album_folders

    albums_per_folder = Counter(folder_key for folder_key, *_identity in jobs_by_folder)
    strict_folders = (
        strict_multi_album_folders({**entry, "path": path} for path, entry in file_cache.items())
        if any(count > 1 for count in albums_per_folder.values()) else set()
    )
    jobs: list[dict[str, object]] = []
    for (folder_key, *_identity), job in jobs_by_folder.items():
        track_paths = job.get("track_paths") or []
        job["shared_album_folder"] = albums_per_folder[folder_key] > 1
        job["strict_album_folder"] = bool(track_paths) and physical_album_folder(track_paths[0]) in strict_folders
        job.pop("selected_cover_path_conflict", None)
        artist = str(job.get("artist") or "").strip()
        album = str(job.get("album") or "").strip()
        needs_cover_fetch = bool(job.get("needs_cover_fetch"))
        if len(album_ids_by_folder.get(folder_key, ())) > 1:
            # A loose-track folder holding songs of several albums has no single
            # cover to look up. Each of those albums keeps its own real folder job.
            skipped_folders.append(
                {
                    "folder": str(job.get("folder") or ""),
                    "artist": artist,
                    "album": album,
                    "track_count": len(job.get("track_paths") or []),
                    "reason": "mixed_album_folder",
                }
            )
            continue
        if artist and album:
            selected_user_cover = (
                job.get("cover_selection_origin") == "user"
                and bool(job.get("selected_cover_path") or job.get("selected_remote_cover_url"))
            )
            if (require_missing_cover or selected_user_cover) and not needs_cover_fetch:
                skipped_folders.append(
                    {
                        "folder": str(job.get("folder") or ""),
                        "artist": artist,
                        "album": album,
                        "track_count": len(job.get("track_paths") or []),
                        "reason": "cover_already_present",
                    }
                )
                continue
            jobs.append(job)
            continue
        skipped_folders.append(
            {
                "folder": str(job.get("folder") or ""),
                "artist": artist,
                "album": album,
                "track_count": len(job.get("track_paths") or []),
                "reason": "missing_artist_or_album",
            }
        )

    if logger is not None:
        logger.verbose(
            "Cover jobs built total_folders=%s queued=%s skipped=%s skipped_samples=%s",
            len(jobs_by_folder),
            len(jobs),
            len(skipped_folders),
            skipped_folders[:10],
        )
    # Worst covers first; the sort is stable, so equal covers keep folder order.
    jobs.sort(key=_queue_priority)
    return jobs
