"""The entries in the notification panel for covers that look wrong, were not replaced and have another one suggested in
Cover Look Up: one for each cover chosen in the app, and one for all others, which opens their list in Problematic Files."""
from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import datetime, timezone

from music_app.services.album_cover_candidate_snapshots_postgres import AlbumCoverCandidateSnapshotRepository
from music_app.services.cover_lookup_notifications import upsert_cover_lookup_notifications
from music_app.services.musicbrainz_problem_labels import WRONG_COVER_LABEL
from music_app.services.postgres_connections import pooled_connection
from music_app.services.problematic_index import filter_reason_album_count

WRONG_COVER = "wrong-cover"


def covers_that_look_wrong(config: Mapping[str, object]) -> int:
    """How many albums the list holds that the shared entry opens; at 0 there is no entry."""
    with pooled_connection(str(config["ALBUM_HAVEN_APP_DATABASE_URL"])) as connection:
        return filter_reason_album_count(connection, WRONG_COVER_LABEL)


def tell_of_suggestion(config: dict[str, object], album: Mapping[str, object], cover: Mapping[str, object], *, because: str,
                       key: str, generation: str) -> None:
    """``generation``: that of the album's found covers, so Cover Look Up opens on them: the entry names only the suggested
    one, and no time for it, or it would count as the newer list. Told again before it was noted as told (``key``), it is
    the same entry."""
    context = AlbumCoverCandidateSnapshotRepository(config).resolve_album_track_context(album_id=int(album["album_id"]), album_key=None)
    if context is None:
        return
    paths = sorted(str(path) for path in context["track_paths"])
    now = datetime.now(timezone.utc).isoformat()
    year = album["corrected_year"] or album["release_year"] or album["group_year"]
    upsert_cover_lookup_notifications(config, [({
        "id": hashlib.md5(f"{album['album_id']}|{key}".encode(), usedforsecurity=False).hexdigest(),
        "status": "completed", "type": "cover-art-lookup", "result_kind": WRONG_COVER, "message": because,
        "artist": album["artist"], "album": album["title"], "year": year,
        "album_payload": {"id": album["album_id"], "album_id": album["album_id"], "key": album["album_key"], "name": album["title"],
                          "album_artist": album["artist"], "year": year, "tracks": [{"path": path} for path in paths]},
        "track_paths": paths, "progress": 100, "possible_matches": [dict(cover)], "best_candidate_id": cover["id"],
        "search_generation": generation, "notification_action_taken": False,
        "created_at": now, "finished_at": now, "notification_order_at": now,
    }, None)])
