"""Remove only the disposable watcher's owned inventory after its writers drain."""

import os
import sys
from pathlib import Path

from music_app.services.folder_file_counts import _LIBRARY_SQL, at_or_below_sql, folder_key_sql
from tests.e2e.support import isolatedPostgres


class WatcherCleanupRefused(RuntimeError):
    """A cleanup check refused: a fixed reason code and counts, never a fixture path."""

    def __init__(self, reason: str, message: str, **counts: int | None) -> None:
        self.reason = reason
        self.counts = counts
        detail = ", ".join(f"{name}={value}" for name, value in sorted(counts.items()))
        super().__init__(f"{message} [{reason}: {detail}]")


def _remove_owned_folder_counts(connection, owned_root: Path) -> int:
    """The watcher's count rows of the owned directory, which the fixture has deleted. The fixture media has
    no ``cases`` folder either: the watcher fixtures create it, and the watcher counts it as a folder that
    appeared. Once no owned directory is left under it, the folder and its count rows go too, so the next
    case finds the image's folders. The old watcher has exited, so nothing records these removals twice,
    and the replacement app reads the counts afresh."""
    if owned_root.exists():
        return 0
    cases = owned_root.parent
    if cases.is_dir() and not any(cases.iterdir()):
        cases.rmdir()
    return connection.execute(f"""
        with library as materialized ({_LIBRARY_SQL}), removed as (select %s::text as path),
        folder as (select {folder_key_sql("removed.path")} as folder_key from removed)
        delete from library.local_folder_file_counts counts using library, folder
        where counts.library_id = library.id and {at_or_below_sql("counts.folder_key", "folder.folder_key")}
    """, (str(owned_root if cases.exists() else cases),)).rowcount


def remove_watched_inventory(owned_root: Path) -> dict[str, int]:
    owned_root = Path(owned_root).resolve()
    if (
        owned_root.name not in {"watcher-reconciliation", "watcher-artist-collation-curly", "watcher-grouped-feature-credit", "gallery-native-response-overlap", "generated-preview-storage", "disc-part-folder-duplicates", "problematic-files-missing-album", "watcher-problematic-live", "watcher-rule-gone", "auto-apply-first-cover", "problematic-files-owner-defects", "cue-structure-boundary", "missing-track-playback", "watcher-cover-shuffle", "watcher-full-size-art", "watcher-saved-covers", "watcher-release-save", "cue-sheet-without-album", "lossless-formats-playback", "lossy-formats-playback", "watcher-viewer-arrows", "watcher-viewer-steps", "damaged-audio-files", "files-missing", "problematic-gone-entry", "loose-entry-supposed-artist"}
        or owned_root.parent.name != "cases"
    ):
        raise ValueError("Watcher cleanup requires its exact owned directory.")
    setup_url, _ = isolatedPostgres.resolve_isolated_database_urls()
    prefix = owned_root.as_posix() + "/"
    path_expression = "replace(file.private_path, chr(92), '/')"
    if os.name == "nt":
        prefix = prefix.lower()
        path_expression = f"lower({path_expression})"
    with isolatedPostgres._connect(setup_url) as connection:
        isolatedPostgres._assert_connected_role(connection, isolatedPostgres.SETUP_ROLE)
        connection.execute("select pg_advisory_xact_lock(hashtext('album-haven:local-inventory-publication'))")
        files = connection.execute(f"""
            select file.id, file.private_path, file.track_id, track.album_id
            from library.local_track_files file
            join library.local_tracks track on track.id = file.track_id
            where left({path_expression}, length(%s)) = %s
            for update of file
        """, (prefix, prefix)).fetchall()
        if not files:
            return {"removed_albums": 0, "removed_loose_tracks": 0, "removed_files": 0,
                    "removed_folder_counts": _remove_owned_folder_counts(connection, owned_root)}
        present_files = sum(1 for row in files if Path(row["private_path"]).exists())
        if present_files:
            raise WatcherCleanupRefused(
                "media_still_present", "Watcher fixture media still exists; inventory retained.",
                owned_files=len(files), present_files=present_files,
            )
        # Files without album tags are loose tracks (no album row); the rest belong to albums.
        loose_track_ids = sorted({row["track_id"] for row in files if row["album_id"] is None})
        album_ids = sorted({row["album_id"] for row in files if row["album_id"] is not None})
        outside = connection.execute(f"""
            select file.id from library.local_track_files file
            join library.local_tracks track on track.id = file.track_id
            where track.album_id = any(%s)
              and left({path_expression}, length(%s)) <> %s
            limit 1
        """, (album_ids, prefix, prefix)).fetchone()
        if outside:
            raise WatcherCleanupRefused(
                "album_has_outside_files", "Watcher fixture album contains outside files; inventory retained.",
                owned_files=len(files), owned_albums=len(album_ids),
            )
        album_keys = [row["album_key"] for row in connection.execute(
            "select album_key from library.local_albums where id = any(%s) order by id for update", (album_ids,),
        ).fetchall()]
        # The old watcher has exited and every owned physical file is absent: record them as deleted, as a
        # scan would, and reuse the product removal transactions' cascades and revision contracts.
        connection.execute("""
            update library.local_track_files
            set metadata = jsonb_set(
              jsonb_set(metadata, '{scan_cache,stale}', 'true'::jsonb, true),
              '{scan_cache,missing_reason}', '"deleted"'::jsonb, true)
            where id = any(%s)
        """, ([row["id"] for row in files],))
        for track_id in loose_track_ids:
            result = connection.execute(
                "select * from library.remove_deleted_loose_track(%s)", (track_id,),
            ).fetchone()
            if not result or result["removed_track_count"] != 1:
                raise WatcherCleanupRefused(
                    "loose_track_removal_mismatch",
                    "Watcher fixture loose track removal failed; transaction rolled back.",
                    removed_track_count=result["removed_track_count"] if result else None,
                    owned_loose_tracks=len(loose_track_ids),
                )
        for album_key in album_keys:
            result = connection.execute(
                "select * from library.confirm_missing_album_removal(%s)", (album_key,),
            ).fetchone()
            if not result or result["removed_album_count"] != 1:
                raise WatcherCleanupRefused(
                    "album_removal_mismatch", "Watcher fixture removal failed; transaction rolled back.",
                    removed_album_count=result["removed_album_count"] if result else None,
                    # The two reasons the function keeps an album: a file still active, a root marked unhealthy.
                    active_file_count=result["active_file_count"] if result else None,
                    unhealthy_root_count=result["unhealthy_root_count"] if result else None,
                    owned_albums=len(album_ids), locked_album_rows=len(album_keys),
                    owned_files=len(files),
                )
        return {"removed_albums": len(album_keys), "removed_loose_tracks": len(loose_track_ids), "removed_files": len(files),
                "removed_folder_counts": _remove_owned_folder_counts(connection, owned_root)}


def cleanup_failure_report(error: BaseException) -> dict[str, object]:
    """The one line the runner reports: the refused check's reason code (or the failure's kind) and its
    counts, never a message that can carry fixture paths. The runner prints `error` and `sqlstate`."""
    if isinstance(error, WatcherCleanupRefused):
        return {"error": error.reason, "kind": type(error).__name__, "counts": error.counts, "sqlstate": None}
    return {"error": type(error).__name__, "sqlstate": getattr(error, "sqlstate", None)}


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser()
    parser.add_argument("--owned-root", type=Path, required=True)
    arguments = parser.parse_args()
    try:
        print(json.dumps(remove_watched_inventory(arguments.owned_root)))
    except Exception as error:
        print(json.dumps(cleanup_failure_report(error)), file=sys.stderr)
        raise SystemExit(1) from error
