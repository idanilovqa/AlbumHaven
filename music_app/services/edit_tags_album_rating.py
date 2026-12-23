"""Edit Tags' Album Rating: this account's own app rating, never a file tag.

The field rates the album each edited track is in when the rating is written: the album it is in now for a save
that changes nothing else (written at once, no file and no save task), or the album it ends in for a save that also
changes tags (written last in that save's transaction, after any join carried ratings, so nothing overwrites it).
A cleared field keeps a cleared row (provenance ``user``, no rating): the scan's seed only fills albums without a
row, so it never brings a file's rating back. A save writes one Log History entry naming the ratings it changed; an
unchanged rating writes and logs nothing.
"""
from __future__ import annotations

from collections.abc import Mapping

USER_PROVENANCE = "user"
RATING_ERROR = "Album Rating must be a whole number from 1 to 10, or empty."

# One statement, bounded by the edited tracks: each one's album, the rating this account holds for it, and the
# write of every rating that changes.
_WRITE_SQL = """
    with typed as (
      select distinct on (albums.id) albums.library_id, albums.album_key, albums.title, typed.rating
      from jsonb_to_recordset(%(typed)s::jsonb) as typed(path text, rating smallint)
      join library.local_track_files files on files.private_path = typed.path and files.scan_cache_stale is false
      join library.local_tracks tracks on tracks.id = files.track_id
      join library.local_albums albums on albums.id = tracks.album_id
      order by albums.id, typed.path
    ), changed as (
      select typed.*, held.rating as held_rating from typed
      left join app.album_ratings held on held.account_id = %(account_id)s and held.library_id = typed.library_id
        and held.album_key = typed.album_key
      where held.id is null or held.rating is distinct from typed.rating
    ), written as (
      insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
      select %(account_id)s, library_id, album_key, rating, %(provenance)s from changed
      on conflict (account_id, library_id, album_key)
      do update set rating = excluded.rating, provenance = excluded.provenance, updated_at = now()
      returning album_key
    )
    select library_id, title, held_rating, rating from changed order by library_id, title
"""


def parse_album_rating(value: object) -> int | None:
    """The typed field: empty clears the rating; otherwise a whole number from 1 to 10. Raises ValueError."""
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    if not text.isdigit() or not 1 <= int(text) <= 10:
        raise ValueError(RATING_ERROR)
    return int(text)


def _shown(rating: object) -> str:
    return "not rated" if rating is None else str(rating)


class AlbumRatingWriter:
    """Writes the typed ratings of one account."""

    def __init__(self, config: Mapping[str, object], account_id: int, *, connect=None):
        from music_app.services.postgres_connections import pooled_connection

        self.account_id = int(account_id)
        self._url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or pooled_connection

    def write(self, ratings: Mapping[str, int | None], connection=None) -> list[dict[str, object]]:
        """Each typed rating (by track path) on the album that track is in, in ``connection``'s transaction or a
        transaction of its own. The ratings that changed, with the ones they replaced."""
        if not ratings:
            return []
        if connection is None:
            with self._connect(self._url) as owned, owned.transaction():
                return self.write(ratings, connection=owned)
        from psycopg.types.json import Jsonb

        from music_app.services.log_history_postgres import append_many

        changed = [dict(row) for row in connection.execute(_WRITE_SQL, {
            "account_id": self.account_id, "provenance": USER_PROVENANCE,
            "typed": Jsonb([{"path": str(path), "rating": rating} for path, rating in sorted(ratings.items())])})]
        by_library: dict[int, list[dict[str, object]]] = {}
        for row in changed:
            by_library.setdefault(int(row["library_id"]), []).append(row)
        for library_id, rows in by_library.items():
            listed = "; ".join(f"{row['title'] or 'Untitled'}: {_shown(row['held_rating'])} to {_shown(row['rating'])}"
                               for row in rows)
            append_many(connection, library_id, [{
                "action": "Rating set", "event_type": "album_rating_set", "source": "edit_tags", "level": "info",
                "album": str(rows[0]["title"] or ""), "message": f"Album rating changed: {listed}."}])
        return changed
