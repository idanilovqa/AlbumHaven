"""The bands Discogs says a person belongs or belonged to, for Artist Family (Delivery 7).

Discogs lists a person's memberships on the person's own page and on the band's; both are stored (0530) and read by
key here, never from Discogs. A membership is family whatever the band's size; a guest is not listed as a member.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from music_app.services.musicbrainz_artist_family import ENSEMBLE_KINDS
from music_app.services.musicbrainz_enrichment_postgres import _row_mapping

# Discogs does not say that a group is an orchestra or a choir: without MusicBrainz's word only its name does.
_ENSEMBLE_NAME = re.compile(r"\b(?:orchest(?!ral)|orkest|orkiestr|orquest|оркестр|choir\b|chorus\b)"
                            r"|philharmon|filharmon|filarm[oó]n|филармон", re.IGNORECASE)


def is_ensemble(name: object, kinds: Sequence[object] = ()) -> bool:
    """An orchestra or a choir: playing in one makes no family. ``kinds``: what MusicBrainz says of the artists it
    links to the same Discogs page; a band that only calls itself an orchestra is a band."""
    known = {str(kind) for kind in kinds if kind}
    if known:
        return not known.isdisjoint(ENSEMBLE_KINDS)
    return bool(_ENSEMBLE_NAME.search(str(name or "")))


# The person's own page wins over what a band's page says of the same membership.
_BANDS = """
    with said as (
      select own.discogs_artist_id as person, own.related_discogs_artist_id as band, own.name, own.active, 0 as side,
             own.position::integer as position
      from integration.discogs_artist_relationships own
      where own.discogs_artist_id = any(%(people)s::bigint[]) and own.kind = 'group'
      union all
      select listed.related_discogs_artist_id, listed.discogs_artist_id, teller.name, listed.active, 1, 0
      from integration.discogs_artist_relationships listed
      join integration.discogs_artists teller on teller.id = listed.discogs_artist_id
      where listed.related_discogs_artist_id = any(%(people)s::bigint[]) and listed.kind = 'member'
    ), membership as (
      select distinct on (person, band) * from said order by person, band, side
    )
    select membership.person, membership.band as discogs_artist_id, membership.name, membership.active,
           array(select present.local_artist_id from library.local_artist_discogs_identities present
                 where present.library_id = %(library_id)s and present.discogs_artist_id = membership.band
                   and present.state = 'found' order by present.local_artist_id) as local_artist_ids,
           array(select known.artist_kind from integration.musicbrainz_family_artists known
                 where known.discogs_artist_id = membership.band and known.artist_kind is not null) as kinds
    from membership
    order by array_position(%(people)s::bigint[], membership.person), membership.side, membership.position,
             membership.name, membership.band
"""


def load_bands_of_people(connection, *, library_id: int, people: Sequence[int]) -> list[Mapping[str, object]]:
    """The memberships of the given Discogs persons, in the persons' order: ``{"person", "discogs_artist_id", "name",
    "active", "local_artist_ids"}``. ``active`` is False for a band the person left, None when Discogs does not say.
    Orchestras and choirs are left out."""
    if not people:
        return []
    rows = connection.execute(_BANDS, {"library_id": int(library_id), "people": list(people)}).fetchall()
    return [row for row in map(_row_mapping, rows) if not is_ensemble(row["name"], row["kinds"])]
