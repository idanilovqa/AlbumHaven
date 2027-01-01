"""The memberships Discogs states and MusicBrainz lacks, as Problematic Files entries (Delivery 7, 0635).

One entry per band and member. ``library.missing_artist_relationships`` decides which pairs are missing; the database
marks a pair when a page or a match changes it, and the Problematic Files index asks here for the marked ones.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.artist_family_discogs import is_ensemble
from music_app.services.musicbrainz_client import artist_url
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte, _row_mapping
from music_app.services.musicbrainz_problem_labels import MISSING_RELATIONSHIP_LABEL, RELATIONSHIP_ENTITY_KIND

# Holds back the entries and the edits prepared from them until 30 of the pairs have been checked by hand. Turning it
# on also needs a new
# ``problematic_index.BUILDER_VERSION``: its backfill lists the pairs there are by then.
LISTED = False
ITEM_KEY_PREFIX = "missing-relationship::"
# How 0635 marks a pair among the entries that are no album; the identity is "<band>:<member>", their Discogs ids.
SOURCE_KIND = "artist_relationship"

_MARKED_SQL = """
    select missing.* from library.missing_artist_relationships(%(bands)s::bigint[], %(members)s::bigint[]) missing
    where missing.library_id = %(library_id)s
"""
_ONE_SQL = _active_library_cte() + """
    select missing.* from active_library
    join library.missing_artist_relationships(%(bands)s::bigint[], %(members)s::bigint[]) missing
      on missing.library_id = active_library.library_id
"""
# The backfill's: every membership Discogs' stored pages state, read once.
_ALL_SQL = """
    with stated as (
      select array_agg(pair.band) as bands, array_agg(pair.member) as members from (
        select discogs_artist_id as band, related_discogs_artist_id as member
        from integration.discogs_artist_relationships where kind = 'member'
        union
        select related_discogs_artist_id, discogs_artist_id
        from integration.discogs_artist_relationships where kind = 'group'
      ) pair
    )
    select missing.* from stated
    cross join lateral library.missing_artist_relationships(stated.bands, stated.members) missing
    where missing.library_id = %(library_id)s
"""


def relationship_items(connection, library_id: int, identities: Iterable[str] | None = None) -> list[dict[str, object]]:
    """The entries of the marked pairs (``identities``) that are missing now; without them, of every pair."""
    if not LISTED:
        return []
    if identities is None:
        rows = connection.execute(_ALL_SQL, {"library_id": library_id}).fetchall()
    else:
        pairs = [tuple(map(int, identity.split(":"))) for identity in identities]
        if not pairs:
            return []
        bands, members = map(list, zip(*pairs))
        rows = connection.execute(
            _MARKED_SQL, {"library_id": library_id, "bands": bands, "members": members}).fetchall()
    return [_item(row) for row in _memberships(rows)]


def relationship(connection, band_discogs_id: int, member_discogs_id: int) -> dict[str, object] | None:
    """The one pair of the current library its edit is prepared from, read by key; None when it is missing no more,
    and while the label is held back."""
    if not LISTED:
        return None
    rows = connection.execute(_ONE_SQL, {"bands": [band_discogs_id], "members": [member_discogs_id]}).fetchall()
    return next(iter(_memberships(rows)), None)


def _memberships(rows: Iterable[object]) -> list[dict[str, object]]:
    """Playing in an orchestra or a choir is no membership here, as in Artist Family."""
    return [row for row in map(_row_mapping, rows) if not is_ensemble(row["band_name"], [row["band_kind"]])]


def _item(row: Mapping[str, object]) -> dict[str, object]:
    def artist(side: str) -> dict[str, object]:
        return {"name": row[f"{side}_name"], "musicbrainz_url": artist_url(row[f"{side}_mbid"]),
                "discogs_url": f"https://www.discogs.com/artist/{int(row[f'{side}_discogs_id'])}"}

    return {
        "key": f"{ITEM_KEY_PREFIX}{row['band_discogs_id']}:{row['member_discogs_id']}",
        "entity_kind": RELATIONSHIP_ENTITY_KIND,
        "name": row["band_name"],
        "album_artist": row["member_name"],
        "relationship": {"band": artist("band"), "member": artist("member"), "former": row["active"] is False},
        "track_count": 0,
        "track_paths": [],
        "problem_reasons": [MISSING_RELATIONSHIP_LABEL],
        # The entry is its own detail: there is no album to load.
        "detail_loaded": False,
    }
