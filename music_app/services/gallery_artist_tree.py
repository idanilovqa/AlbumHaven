"""Windowed reads of a scope's artist tree (migration 0374): an artist's rank, the artists from a rank, and a
window around an artist, each over the counted blocks, so the rows read do not grow with the scope's artists.

Ranks count from 0 in gallery order (artist_sort, artist_id). A scope whose tree is not built yet raises
GalleryProjectionPending: nothing reads the whole tree instead. Connections return rows as dicts."""
from __future__ import annotations

# The most artists one windowed read returns (the artist tree route's size cap and the sidebar's window).
ARTIST_TREE_WINDOW_LIMIT = 200
# The artists a page or header carries from rank 0. Smaller than a window, so the first page reads fewer rows; a
# sidebar that shows more reads its window once from the route after its first render.
ARTIST_TREE_FIRST_WINDOW = 100

_SCOPE = "library_id = %(library_id)s and scope_key = %(scope_key)s"

_HEADER_SQL = f"""
    select artist_count, artist_tree_ready, revision from library.gallery_membership_headers
    where {_SCOPE}
"""

# The rank of one artist: the upper blocks before its upper block, the blocks before its block in that upper
# block, and the artists before it in its block.
_RANK_SQL = """
    select rank, artist_id from library.gallery_artist_tree_rank(%(library_id)s, %(scope_key)s, %(artist_id)s)
"""

# Up to %(size)s artists in gallery order from the one at %(rank)s: walk the upper blocks' counts to the upper
# block holding the rank, its blocks' counts to the block, then step into the block.
_WINDOW_SQL = """
    select artist_id, artist_name, artist_display, occurrence_count
    from library.gallery_artist_tree_window(%(library_id)s, %(scope_key)s, %(rank)s, %(size)s)
"""

_ARTIST_BY_NAME_SQL = f"""
    select artist_id from library.gallery_membership_artists
    where {_SCOPE} and artist_name = %(artist_name)s
    order by artist_sort, artist_id collate "C" limit 1
"""


def _first(cursor):
    return cursor.fetchone()


def artist_tree_header(connection, library_id, scope_key):
    """The scope's artist count and revision; GalleryProjectionPending until its tree is built."""
    from music_app.services.library_browse_postgres import GalleryProjectionPending

    header = _first(connection.execute(_HEADER_SQL, {"library_id": library_id, "scope_key": scope_key}))
    if not header or not header.get("artist_tree_ready") or header.get("artist_count") is None:
        raise GalleryProjectionPending("Gallery is being updated.")
    return {"artist_count": int(header["artist_count"]), "revision": header["revision"]}


def artist_tree_rank(connection, library_id, scope_key, *, artist_id=None, artist_name=None):
    """The rank of the artist named by id or by name, or None when the scope has no such artist."""
    params = {"library_id": library_id, "scope_key": scope_key}
    if artist_id is None:
        row = _first(connection.execute(_ARTIST_BY_NAME_SQL, {**params, "artist_name": artist_name}))
        if not row:
            return None
        artist_id = row["artist_id"]
    row = _first(connection.execute(_RANK_SQL, {**params, "artist_id": artist_id}))
    if not row or row.get("artist_id") is None:
        return None
    return int(row["rank"])


def artist_tree_window(connection, library_id, scope_key, *, rank, size):
    """Up to ``size`` artists (id, name, display, entry count) in gallery order from ``rank``; [] past the end."""
    rank, size = int(rank), min(max(int(size), 1), ARTIST_TREE_WINDOW_LIMIT)
    if rank < 0:
        raise ValueError("An artist tree rank is never negative.")
    return [dict(row) for row in connection.execute(_WINDOW_SQL, {
        "library_id": library_id, "scope_key": scope_key, "rank": rank, "size": size}).fetchall()]
