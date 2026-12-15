"""Which album artists the stored Artist Family relates, for the duplicate rule.

Owner, 2026-12-07: two albums of one release under related album artists (a band and its side project, a band
and a member's solo name) can be one album copied twice. "Related" is the Gallery's Artist Family: a link in
either direction in either store it reads (``local_artist_family_links_current`` and the manual
``local_artist_family_links``), never the legacy folder-derived links it ignores, and never a name match.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

_FAMILY_LINK_TABLES = ("library.local_artist_family_links_current", "library.local_artist_family_links")
# artist_family_postgres._LEGACY_RELATIONSHIP_SOURCE: the Gallery reads no link of this source.
_LEGACY_SOURCE = "folder_derived_runtime"


def family_related_artist_ids_sql(artist_id: str) -> str:
    """The artists linked to ``artist_id`` (an SQL expression), one ``artist_id`` column. Each arm is one lookup
    on the stores' (artist_id) or (related_artist_id) index, so the rows follow that artist's family."""
    return "\n            union\n            ".join(
        f"select links.{other} as artist_id from {table} links where links.{own} = {artist_id} "
        f"and links.source_family <> '{_LEGACY_SOURCE}'"
        for table in _FAMILY_LINK_TABLES
        for own, other in (("artist_id", "related_artist_id"), ("related_artist_id", "artist_id"))
    )


def family_related_albums_sql(requested: str) -> str:
    """Joins giving ``related_albums.id``: the albums of the artists linked to the ``requested`` row's artist
    (its library_id, artist_id, title, release_year) with the same folded title and year (or no year), the
    duplicate rule's candidates. Keyed lookups: the links by artist id, then each related artist's albums by
    artist id (local_albums_artist_id_idx). Python's exact track-list check decides each candidate."""
    return f"""
          cross join lateral (
            {family_related_artist_ids_sql(f"{requested}.artist_id")}
          ) related
          cross join lateral (
            select albums.id
            from library.local_albums albums
            where albums.artist_id = related.artist_id and albums.library_id = {requested}.library_id
              and library.duplicate_identity_text(albums.title) = library.duplicate_identity_text({requested}.title)
              and (albums.release_year is null or {requested}.release_year is null
                   or albums.release_year = {requested}.release_year)
            offset 0
          ) related_albums"""


@dataclass(frozen=True)
class AlbumArtistFamily:
    """Each known album's artist id, and each artist's linked artist ids (both directions)."""

    album_artists: Mapping[int, int]
    related: Mapping[int, frozenset[int]]

    def related_identity_pairs(self, identities_by_album: Mapping[int, Iterable[str]]) -> frozenset[frozenset[str]]:
        """The pairs of album-artist identities (folded tag text) of ``identities_by_album`` whose albums' artists
        are linked: what the duplicate rule compares."""
        by_artist: dict[int, set[str]] = {}
        for album_id, identities in identities_by_album.items():
            if (artist_id := self.album_artists.get(album_id)) is not None:
                by_artist.setdefault(artist_id, set()).update(identities)
        return frozenset(
            frozenset((left, right))
            for artist_id, lefts in by_artist.items()
            for related_id in self.related.get(artist_id, ())
            for left in lefts
            for right in by_artist.get(related_id, ())
            if left and right and left != right
        )


NO_FAMILY = AlbumArtistFamily(album_artists={}, related={})


def _mapping(row: object) -> Mapping[str, Any]:
    return row if isinstance(row, Mapping) else dict(row)  # type: ignore[call-overload]


def _related(pairs: Iterable[tuple[int, int]]) -> dict[int, frozenset[int]]:
    related: dict[int, set[int]] = {}
    for left, right in pairs:
        related.setdefault(left, set()).add(right)
        related.setdefault(right, set()).add(left)
    return {artist_id: frozenset(others) for artist_id, others in related.items()}


_ALBUM_FAMILY_SQL = f"""
    with albums as materialized (
      select albums.id as album_id, albums.artist_id
      from unnest(%(album_ids)s::bigint[]) as wanted(album_id)
      cross join lateral (
        select albums.id, albums.artist_id from library.local_albums albums
        where albums.id = wanted.album_id offset 0
      ) albums
      where albums.artist_id is not null
    )
    select albums.album_id, albums.artist_id, array(
      select related.artist_id from (
            {family_related_artist_ids_sql("albums.artist_id")}
      ) related
      where related.artist_id in (select artist_id from albums)
    ) as related_artist_ids
    from albums
"""


def load_album_artist_family(connection: Any, album_ids: Iterable[int]) -> AlbumArtistFamily:
    """The family among ``album_ids``' own artists: one statement of keyed lookups (each album by primary key,
    its artist's links by index), bounded by the albums asked for. No read when fewer than two albums."""
    wanted = sorted({int(album_id) for album_id in album_ids if album_id})
    if len(wanted) < 2:
        return NO_FAMILY
    rows = [_mapping(row) for row in connection.execute(_ALBUM_FAMILY_SQL, {"album_ids": wanted}).fetchall()]
    return AlbumArtistFamily(
        album_artists={int(row["album_id"]): int(row["artist_id"]) for row in rows},
        related=_related(
            (int(row["artist_id"]), int(related)) for row in rows for related in row["related_artist_ids"] or ()
        ),
    )


_LIBRARY_LINKS_SQL = "\n    union all\n    ".join(
    f"select links.artist_id, links.related_artist_id from {table} links "
    f"where links.library_id = %(library_id)s and links.source_family <> '{_LEGACY_SOURCE}'"
    for table in _FAMILY_LINK_TABLES
)


def load_library_artist_family(
    connection: Any, library_id: int, album_artists: Mapping[int, int],
) -> AlbumArtistFamily:
    """Every family link of the library, read once by a whole-library pass (the duplicate results fill), with
    the album -> artist map that pass already read."""
    rows = connection.execute(_LIBRARY_LINKS_SQL, {"library_id": library_id}).fetchall()
    return AlbumArtistFamily(
        album_artists=album_artists,
        related=_related((int(_mapping(row)["artist_id"]), int(_mapping(row)["related_artist_id"])) for row in rows),
    )
