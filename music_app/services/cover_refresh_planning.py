from __future__ import annotations

from pathlib import Path
import re

from music_app.services.album_local_membership import rejected_local_album_paths
from music_app.services.cover_refresh_policy import automatic_cover_repair_minimum_edge
from music_app.services.covers import image_dimensions
from music_app.services.metadata import NON_ALBUM_EXCEPTION_VALUES, normalize_exception_value
from music_app.services.non_album_view_payloads import is_loose_track_album_value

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


# A folder whose songs carry this many different album names is a pile of songs,
# not one album (two can still be one release with differently named discs).
_NOT_AN_ALBUM_DISTINCT_ALBUM_NAMES = 3
_DISC_MARKER = re.compile(r"[(\[]?\s*\b(?:cd|disc|disk)\s*\d+\b\s*[)\]]?", re.IGNORECASE)


def _is_non_album_track(entry: dict[str, object]) -> bool:
    return (
        normalize_exception_value(entry.get("exception_type")) in NON_ALBUM_EXCEPTION_VALUES.values()
        or is_loose_track_album_value(entry.get("album"))
    )


def _album_name_key(album: object) -> str:
    return re.sub(r"[\W_]+", " ", _DISC_MARKER.sub(" ", str(album or ""))).strip().casefold()


def _queue_priority(job: dict[str, object]) -> tuple[int, int]:
    edge = int(job.get("local_cover_edge") or 0)
    if edge <= 0:
        return 0, 0
    return (1 if edge < _TINY_COVER_EDGE else 2), edge


def build_cover_refresh_jobs(
    file_cache: dict[str, dict[str, object]],
    *,
    require_missing_cover: bool = False,
    logger=None,
) -> list[dict[str, object]]:
    jobs_by_folder: dict[str, dict[str, object]] = {}
    album_ids_by_folder: dict[str, set[int]] = {}
    album_names_by_folder: dict[str, set[str]] = {}
    non_album_tracks_by_folder: dict[str, int] = {}
    skipped_folders: list[dict[str, object]] = []
    cover_edges: dict[str, int] = {}
    rejected_paths = rejected_local_album_paths(
        {**entry, "path": raw_path} for raw_path, entry in file_cache.items()
    )

    for raw_path, entry in file_cache.items():
        if raw_path in rejected_paths or entry.get("local_album_membership_problem"):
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
        job = jobs_by_folder.setdefault(
            folder_key,
            {
                "folder": folder,
                "track_paths": [],
                "artist": "",
                "album": "",
                "edition": "",
                "year": None,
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
        if _is_non_album_track(entry):
            non_album_tracks_by_folder[folder_key] = non_album_tracks_by_folder.get(folder_key, 0) + 1
        elif album_name := _album_name_key(entry.get("album")):
            album_names_by_folder.setdefault(folder_key, set()).add(album_name)
        if not job.get("artist"):
            job["artist"] = str(entry.get("album_artist") or entry.get("artist") or "").strip()
        if not job.get("album"):
            job["album"] = str(entry.get("album") or "").strip()
        if not job.get("edition"):
            job["edition"] = str(entry.get("edition") or "").strip()
        if job.get("year") is None and isinstance(entry.get("year"), int):
            job["year"] = entry.get("year")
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

    jobs: list[dict[str, object]] = []
    for folder_key, job in jobs_by_folder.items():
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
        # Marked for the automatic lookup to pass over; a lookup the owner starts
        # still covers the folder.
        if non_album_tracks_by_folder.get(folder_key, 0) >= len(job.get("track_paths") or ()):
            job["not_an_album"] = "non_album_tracks"
        elif len(album_names_by_folder.get(folder_key, ())) >= _NOT_AN_ALBUM_DISTINCT_ALBUM_NAMES:
            job["not_an_album"] = "many_album_names"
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
