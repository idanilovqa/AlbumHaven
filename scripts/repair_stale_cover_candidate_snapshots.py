"""One-time repair: end cover candidate snapshots a stopped search left "running".

Status housekeeping only. A snapshot is ended (status "failed") only when it is still "pending" or "running",
has had no activity for the stale-lookup timeout (15 minutes), and no pending or running lookup task carries its
search generation. Candidates, the selected cover and every other choice are left unchanged. Each album is ended by
its own guarded keyed update, so a search that starts meanwhile is never touched.

Dry run by default; pass --apply to write. Run only with the owner's approval for the target database.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os

from music_app.services.album_cover_candidate_snapshots_postgres import AlbumCoverCandidateSnapshotRepository
from music_app.services.cover_lookup_tasks import STALE_COVER_LOOKUP_TIMEOUT


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="end the listed snapshots (default: list them only)")
    args = parser.parse_args()

    database_url = str(os.environ.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if not database_url:
        raise SystemExit("ALBUM_HAVEN_APP_DATABASE_URL is required")
    repository = AlbumCoverCandidateSnapshotRepository({"ALBUM_HAVEN_APP_DATABASE_URL": database_url})
    stale_before = datetime.now(timezone.utc) - STALE_COVER_LOOKUP_TIMEOUT
    album_ids = repository.stale_running_album_ids(stale_before=stale_before)
    print(f"Snapshots a stopped search left running: {len(album_ids)}")
    for album_id in album_ids:
        print(album_id)
    if not args.apply:
        print("Dry run only; pass --apply to end them.")
        return 0
    ended = 0
    for album_id in album_ids:
        snapshot = repository.get_for_album_context(album_id=album_id, finish_stale_before=stale_before)
        if snapshot and snapshot.get("status") == "failed":
            ended += 1
            print(f"ended\t{album_id}\t{snapshot.get('search_generation')}")
        else:
            print(f"left\t{album_id}\t{(snapshot or {}).get('status')}")
    print(f"Ended {ended} of {len(album_ids)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
