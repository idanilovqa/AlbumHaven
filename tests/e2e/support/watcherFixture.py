"""Remove only the disposable watcher's owned inventory after its writers drain."""

import os
import sys
from pathlib import Path

from tests.e2e.support import isolatedPostgres


class WatcherCleanupRefused(RuntimeError):
    """A cleanup check that refused: its name and an observed count are reported, never a path."""

    def __init__(self, message: str, check: str, observed: int | None = None) -> None:
        super().__init__(message)
        self.check = check
        self.observed = observed


def remove_watched_inventory(owned_root: Path) -> dict[str, int]:
    owned_root = Path(owned_root).resolve()
    if (
        owned_root.name not in {"watcher-reconciliation", "watcher-artist-collation-curly", "watcher-grouped-feature-credit", "gallery-native-response-overlap", "generated-preview-storage", "disc-part-folder-duplicates", "problematic-files-missing-album", "watcher-problematic-live", "watcher-rule-gone", "auto-apply-first-cover", "problematic-files-owner-defects", "cue-structure-boundary", "missing-track-playback", "watcher-cover-shuffle", "watcher-full-size-art", "watcher-saved-covers", "watcher-release-save", "cue-sheet-without-album", "lossless-formats-playback", "lossy-formats-playback", "watcher-viewer-arrows", "watcher-viewer-steps"}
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
            return {"removed_albums": 0, "removed_loose_tracks": 0, "removed_files": 0}
        if any(Path(row["private_path"]).exists() for row in files):
            raise WatcherCleanupRefused("Watcher fixture media still exists; inventory retained.", "media-exists")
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
            raise WatcherCleanupRefused("Watcher fixture album contains outside files; inventory retained.", "outside-files")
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
                    "Watcher fixture loose track removal failed; transaction rolled back.",
                    "loose-track-removal", result["removed_track_count"] if result else None,
                )
        for album_key in album_keys:
            result = connection.execute(
                "select * from library.confirm_missing_album_removal(%s)", (album_key,),
            ).fetchone()
            if not result or result["removed_album_count"] != 1:
                raise WatcherCleanupRefused(
                    "Watcher fixture removal failed; transaction rolled back.",
                    "album-removal", result["removed_album_count"] if result else None,
                )
        return {"removed_albums": len(album_keys), "removed_loose_tracks": len(loose_track_ids), "removed_files": len(files)}


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser()
    parser.add_argument("--owned-root", type=Path, required=True)
    arguments = parser.parse_args()
    try:
        print(json.dumps(remove_watched_inventory(arguments.owned_root)))
    except Exception as error:
        # The runner reports this one line: the failure's kind, never a message that can carry fixture paths.
        print(json.dumps({
            "error": type(error).__name__, "sqlstate": getattr(error, "sqlstate", None),
            "check": getattr(error, "check", None), "observed": getattr(error, "observed", None),
        }), file=sys.stderr)
        raise SystemExit(1) from error
