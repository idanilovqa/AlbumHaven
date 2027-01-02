"""Small account/library-scoped Home projection from persisted listening history."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from music_app.services.client_layout_preferences import _owner
from music_app.services.postgres_connections import pooled_connection as _connect
from music_app.services.release_catalog import _folded

# The Home period choices: the plays read are bounded by the period through (account_id, played_at).
RECENT_PERIOD_DAYS = {"week": 7, "month": 30, "half_year": 182, "year": 365}
RECENT_ALBUM_LIMIT = 200
# The orders Recent offers, and each turned round (owner, 2027-01-01); the most played first unless another is chosen.
RECENT_ORDERS = {
    "plays": ("play_count desc, last_played_at desc", "play_count, last_played_at desc"),
    "last": ("last_played_at desc", "last_played_at"),
    "time": ("play_seconds desc, last_played_at desc", "play_seconds, last_played_at desc"),
    "artist": ("lower(artist_sort), release_year nulls last, lower(title)", "lower(artist_sort) desc, release_year nulls last, lower(title)"),
    "year": ("release_year desc nulls last, lower(artist_sort), lower(title)", "release_year nulls last, lower(artist_sort), lower(title)"),
}

# A play imported from Last.fm is the same listen as one kept here when it names the same track at the same time
# (within the track's length and two minutes: one source stamps the start, the other may stamp the end).
# {plays}: the Last.fm history's plays, or those Recent reads itself while that feature is absent (recent_lastfm.py).
_LASTFM_PLAYS_SQL = """
    union all
    select t.album_id, to_timestamp(p.played_at), coalesce(t.duration_seconds, 0)
    from integration.{plays} p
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
    select t.album_id, h.played_at, coalesce(h.measured_listened_seconds, t.duration_seconds, 0) as seconds
    from integration.listen_history h
    join library.local_tracks t on t.id = h.track_id and t.library_id = h.library_id
    where h.account_id = %(account_id)s and h.library_id = %(library_id)s and t.album_id is not null
      and h.played_at >= now() - make_interval(days => %(days)s)
      and (h.measured_listened_seconds is null or h.measured_listened_seconds > 0)
    {lastfm_plays}
), heard as (
    select album_id, max(played_at) as last_played_at, count(*) as play_count, sum(seconds) as play_seconds
    from plays
    group by album_id
), found as (
    select a.id, a.library_id, a.artist_id, a.album_key, a.title, a.release_year, a.cover_path, a.metadata,
           ar.name as artist_name, coalesce(nullif(ar.sort_name, ''), ar.name, '') as artist_sort,
           heard.last_played_at, heard.play_count, heard.play_seconds
    from heard
    join library.local_albums a on a.id = heard.album_id and a.library_id = %(library_id)s
    left join library.local_artists ar on ar.id = a.artist_id and ar.library_id = a.library_id
    {filters}
), shown as (
    select * from found order by {order}, album_key limit %(limit)s
)
select a.album_key, a.title, a.release_year, a.cover_path, a.metadata, a.artist_name,
       a.last_played_at, a.play_count, a.play_seconds, rating.rating,
       totals.track_count, totals.total_duration_seconds,
       (select count(*) from found) as albums_found, (select count(distinct artist_id) from found) as artists_found
from shown a
left join library.libraries l on l.id = a.library_id
left join app.album_ratings rating
  on rating.account_id = l.owner_account_id and rating.library_id = a.library_id and rating.album_key = a.album_key
cross join lateral (
    select count(*) as track_count, coalesce(sum(t.duration_seconds), 0) as total_duration_seconds
    from library.local_tracks t where t.album_id = a.id and t.library_id = a.library_id
) totals
order by {order}, a.album_key
"""


# Until the worker has read the year's older plays from Last.fm: the day it has come back to, when that is inside the period.
_UNREAD_PLAYS_SQL = """
select to_timestamp(coalesce(read_from, read_to - 30 * 86400))::date as plays_from
from integration.recent_lastfm_reads
where account_id = %(account_id)s and library_id = %(library_id)s and read_to > 0
  and coalesce(read_from, read_to - 30 * 86400) > extract(epoch from now() - make_interval(days => %(days)s)) + 86400
"""


def _named(query: str) -> tuple[str, dict[str, str]]:
    """Every word typed has to be in the artist's or the album's name."""
    words = {}
    for word in query.split()[:6]:
        escaped = _folded(word).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        words[f"word{len(words)}"] = f"%{escaped}%"
    names = "library.fold_search_accents(coalesce(a.metadata->>'album_artist', '') || ' ' || coalesce(ar.name, '') || ' ' || a.title)"
    return ("where " + " and ".join(f"{names} like %({word})s" for word in words) if words else ""), words


class PostgresRecentAlbums:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None):
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or _connect

    def load(self, *, account_id: int, library_id: int, limit: int = 24, period: str = "week",
             order: str = "plays", turned: bool = False, query: str = "") -> dict[str, object]:
        """The albums played in the period, in the chosen order, with how many albums and artists there are in all."""
        account_id, library_id = _owner(account_id), _owner(library_id)
        if type(limit) is not int or not 1 <= limit <= RECENT_ALBUM_LIMIT:
            raise ValueError("Invalid recent album limit.")
        if period not in RECENT_PERIOD_DAYS:
            raise ValueError("Invalid recent album period.")
        if order not in RECENT_ORDERS:
            raise ValueError("Invalid recent album order.")
        if not self._database_url:
            raise RuntimeError("An application database is required.")
        with self._connect(self._database_url) as connection:
            imported = connection.execute("select to_regclass('integration.lastfm_plays') is not null as present").fetchone()
            filters, words = _named(query)
            sql = _RECENT_ALBUMS_SQL.format(
                lastfm_plays=_LASTFM_PLAYS_SQL.format(
                    plays="lastfm_plays" if imported["present"] else "recent_lastfm_plays"),
                filters=filters, order=RECENT_ORDERS[order][turned])
            scope = {"account_id": account_id, "library_id": library_id, "days": RECENT_PERIOD_DAYS[period]}
            rows = connection.execute(sql, {**scope, "limit": limit, **words}).fetchall()
            unread = None if imported["present"] else connection.execute(_UNREAD_PLAYS_SQL, scope).fetchone()
        result = []
        for row in rows:
            metadata = row["metadata"] if isinstance(row["metadata"], Mapping) else {}
            seconds = float(row["total_duration_seconds"] or 0)
            result.append({
                "key": str(row["album_key"]), "name": str(row["title"]),
                "album_artist": str(metadata.get("album_artist") or row["artist_name"] or "Unknown artist"),
                "year": row["release_year"], "cover_path": str(row["cover_path"] or ""),
                "cover_revision": str(metadata.get("cover_revision") or ""),
                "edition": str(metadata.get("edition") or ""),
                "preview_only": True, "track_count_preview": int(row["track_count"]),
                "total_duration_seconds": seconds,
                "last_played_at": row["last_played_at"].isoformat(),
                "play_count": int(row["play_count"]), "play_seconds": float(row["play_seconds"] or 0), "rating": row["rating"],
                "library_root_category": str(metadata.get("library_root_category") or "main_library"),
                "release_type": str(metadata.get("release_type") or "studio"),
            })
        return {
            "albums": result,
            "album_count": int(rows[0]["albums_found"]) if rows else 0,
            "artist_count": int(rows[0]["artists_found"]) if rows else 0,
            "plays_from": unread["plays_from"].isoformat() if unread else "",
        }
