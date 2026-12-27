"""Small account/library-scoped Home projection from persisted listening history."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from music_app.services.client_layout_preferences import _owner
from music_app.services.postgres_connections import pooled_connection as _connect

# The Home period choices: the plays read are bounded by the period through (account_id, played_at).
RECENT_PERIOD_DAYS = {"week": 7, "month": 30, "half_year": 182, "year": 365}
RECENT_ALBUM_LIMIT = 200

# A play imported from Last.fm is the same listen as one kept here when it names the same track at the same time
# (within the track's length and two minutes: one source stamps the start, the other may stamp the end).
_LASTFM_PLAYS_SQL = """
    union all
    select t.album_id, to_timestamp(p.played_at)
    from integration.lastfm_plays p
    join library.local_tracks t on t.id = p.track_id and t.library_id = %(library_id)s
    where p.account_id = %(account_id)s and t.album_id is not null
      and p.played_at >= extract(epoch from now() - make_interval(days => %(days)s))::bigint
      and not exists (
        select 1 from integration.listen_history h
        where h.track_id = p.track_id and h.account_id = p.account_id and h.library_id = t.library_id
          and (h.measured_listened_seconds is null or h.measured_listened_seconds > 0)
          and h.played_at between to_timestamp(p.played_at) - make_interval(secs => coalesce(t.duration_seconds, 0) + 120)
                              and to_timestamp(p.played_at) + make_interval(secs => coalesce(t.duration_seconds, 0) + 120)
      )
"""

_RECENT_ALBUMS_SQL = """
with plays as (
    select t.album_id, h.played_at
    from integration.listen_history h
    join library.local_tracks t on t.id = h.track_id and t.library_id = h.library_id
    where h.account_id = %(account_id)s and h.library_id = %(library_id)s and t.album_id is not null
      and h.played_at >= now() - make_interval(days => %(days)s)
      and (h.measured_listened_seconds is null or h.measured_listened_seconds > 0)
    {lastfm_plays}
), recent as (
    select album_id, max(played_at) as last_played_at, count(*) as play_count
    from plays
    group by album_id
    order by last_played_at desc, album_id
    limit %(limit)s
)
select a.album_key, a.title, a.release_year, a.cover_path, a.metadata,
       ar.name as artist_name, r.last_played_at, r.play_count, rating.rating,
       totals.track_count, totals.total_duration_seconds
from recent r
join library.local_albums a on a.id = r.album_id and a.library_id = %(library_id)s
left join library.local_artists ar on ar.id = a.artist_id and ar.library_id = a.library_id
left join library.libraries l on l.id = a.library_id
left join app.album_ratings rating
  on rating.account_id = l.owner_account_id and rating.library_id = a.library_id and rating.album_key = a.album_key
cross join lateral (
    select count(*) as track_count, coalesce(sum(t.duration_seconds), 0) as total_duration_seconds
    from library.local_tracks t where t.album_id = a.id and t.library_id = a.library_id
) totals
order by r.last_played_at desc, a.album_key
"""


class PostgresRecentAlbums:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None):
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or _connect

    def load(self, *, account_id: int, library_id: int, limit: int = 24, period: str = "week") -> list[dict[str, object]]:
        account_id, library_id = _owner(account_id), _owner(library_id)
        if type(limit) is not int or not 1 <= limit <= RECENT_ALBUM_LIMIT:
            raise ValueError("Invalid recent album limit.")
        if period not in RECENT_PERIOD_DAYS:
            raise ValueError("Invalid recent album period.")
        if not self._database_url:
            raise RuntimeError("An application database is required.")
        with self._connect(self._database_url) as connection:
            # The Last.fm history is its own feature: without its table, Recent counts the plays kept here.
            imported = connection.execute("select to_regclass('integration.lastfm_plays') is not null as present").fetchone()
            sql = _RECENT_ALBUMS_SQL.format(lastfm_plays=_LASTFM_PLAYS_SQL if imported["present"] else "")
            rows = connection.execute(sql, {
                "account_id": account_id, "library_id": library_id, "days": RECENT_PERIOD_DAYS[period], "limit": limit,
            }).fetchall()
        result = []
        for row in rows:
            metadata = row["metadata"] if isinstance(row["metadata"], Mapping) else {}
            seconds = float(row["total_duration_seconds"] or 0)
            minutes, remaining = divmod(round(seconds), 60)
            result.append({
                "key": str(row["album_key"]), "name": str(row["title"]),
                "album_artist": str(metadata.get("album_artist") or row["artist_name"] or "Unknown artist"),
                "year": row["release_year"], "cover_path": str(row["cover_path"] or ""),
                "cover_revision": str(metadata.get("cover_revision") or ""),
                "edition": str(metadata.get("edition") or ""),
                "preview_only": True, "track_count_preview": int(row["track_count"]),
                "total_duration_seconds": seconds, "total_duration_display": f"{minutes}:{remaining:02d}",
                "last_played_at": row["last_played_at"].isoformat(),
                "play_count": int(row["play_count"]), "rating": row["rating"],
                "library_root_category": str(metadata.get("library_root_category") or "main_library"),
                "release_type": str(metadata.get("release_type") or "studio"),
            })
        return result
