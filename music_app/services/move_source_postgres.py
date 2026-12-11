"""The album a move request names, read by key from the Postgres inventory (audit 2026-12-09, H24).

A move touches one album: its rows are read by album key, or through the albums holding the requested track
paths, and its file entries by those paths. The in-memory library is never walked or copied.
"""
from __future__ import annotations

from collections.abc import Mapping

from music_app.services.library import build_albums_from_group_entries
from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
from music_app.services.move_executor import AlbumMoveError


def _detail_track_paths(detail: object) -> set[str]:
    tracks = detail.get("tracks") if isinstance(detail, Mapping) else None
    return {
        path
        for track in tracks or ()
        if isinstance(track, Mapping) and (path := str(track.get("path") or "").strip())
    }


def load_move_source_album(
    config: Mapping[str, object],
    *,
    album_key: str | None,
    requested_track_paths: set[str] | None,
    separate_release_keys: set[str],
) -> tuple[object | None, dict[str, dict[str, object]]]:
    """The album to move and its file entries, or `(None, {})`. Several albums under the key are ambiguous;
    for track paths an album holding exactly those paths wins over one that holds them among others."""
    repository = PostgresLibraryBrowseRepository(config)
    normalized_key = str(album_key or "").strip()
    if normalized_key:
        paths = _detail_track_paths(repository.build_album_detail_payload(normalized_key))
    else:
        requested = {str(path) for path in requested_track_paths or () if str(path)}
        album_ids = {
            entry.get("album_id")
            for entry in repository.build_track_file_entries_by_paths(requested).values()
            if entry.get("album_id") is not None
        }
        paths = {
            path
            for album_id in album_ids
            for path in _detail_track_paths(repository.build_album_detail_payload_by_id(album_id))
        }
    entries = repository.build_track_file_entries_by_paths(paths) if paths else {}
    albums = build_albums_from_group_entries(entries, separate_release_keys)
    if normalized_key:
        album = _single_album_with_key(albums, normalized_key)
    else:
        album = _album_for_track_paths(albums, requested)
    if album is None:
        return None, {}
    return album, {path: entries[path] for path in _album_paths(album) if path in entries}


def _album_paths(album: object) -> set[str]:
    return {str(getattr(track, "path", "") or "") for track in getattr(album, "tracks", ()) or ()} - {""}


def _single_album_with_key(albums: list[object], album_key: str) -> object | None:
    matches = [album for album in albums if str(getattr(album, "key", "") or "") == album_key]
    if len(matches) > 1:
        raise AlbumMoveError("Album no longer resolves to one concrete source folder", status_code=409)
    return matches[0] if matches else None


def _album_for_track_paths(albums: list[object], requested: set[str]) -> object | None:
    partial = None
    for album in albums:
        paths = _album_paths(album)
        if paths and paths == requested:
            return album
        if requested and requested <= paths:
            partial = album
    return partial
