"""An artist's Discogs relationships: its members, the bands it is or was in, its aliases and its other
spellings (MusicBrainz Delivery 4, 0530).

``load_discogs_artist_relationships`` is the one way other features read them: Artist Family and the Artist
info panel. They are Discogs-derived facts, below the owner's choices and MusicBrainz; nothing here decides a
family or changes a tag."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from music_app.services.library_inventory_postgres import local_inventory_identity_key
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte, _bounded_text, _row_mapping
from music_app.services.postgres_connections import pooled_connection

# An orchestra lists hundreds of members; the first this many are kept, in Discogs' order.
RELATIONSHIPS_KEPT = 300
# The Artist info panel names this many of each list, and says how many more there are.
NAMES_SHOWN = 30

_REPLACE = """
    with removed as (
      delete from integration.discogs_artist_relationships stored
      where stored.discogs_artist_id = %(id)s
        and not exists (select 1 from unnest(%(kinds)s::text[], %(related)s::bigint[]) as kept(kind, related_id)
                        where kept.kind = stored.kind and kept.related_id = stored.related_discogs_artist_id)
    ), stored as (
      insert into integration.discogs_artist_relationships (
        discogs_artist_id, kind, related_discogs_artist_id, name, active, position)
      select %(id)s, listed.kind, listed.related_id, listed.name, listed.active, listed.position
      from unnest(%(kinds)s::text[], %(related)s::bigint[], %(names)s::text[], %(active)s::boolean[],
                  %(positions)s::smallint[]) as listed(kind, related_id, name, active, position)
      on conflict (discogs_artist_id, kind, related_discogs_artist_id) do update
      set name = excluded.name, active = excluded.active, position = excluded.position
    )
    update integration.discogs_artists set relationships_read_at = %(observed_at)s where id = %(id)s
"""


def store_discogs_relationships(connection, artist: Mapping[str, object], observed: datetime) -> None:
    """Replace what one Discogs artist's own page lists, in the caller's transaction."""
    rows = [(kind, int(item["id"]), _bounded_text(item["name"], 512), item.get("active"), position)
            for kind, field in (("member", "members"), ("group", "groups"))
            for position, item in enumerate((artist.get(field) or [])[:RELATIONSHIPS_KEPT], start=1)
            if int(item["id"]) != int(artist["id"])]
    kinds, related, names, active, positions = (list(column) for column in zip(*rows)) if rows else ([],) * 5
    connection.execute(_REPLACE, {"id": int(artist["id"]), "kinds": kinds, "related": related, "names": names,
                                  "active": active, "positions": positions, "observed_at": observed})


# For the given local artists only: each one's Discogs identity, what its page lists, what other artists' pages
# say of it (a band read before its member names it), and which local artists the related ones are.
_LOAD = """
    with identity as (
      select stored.local_artist_id, stored.discogs_artist_id, stored.source, stored.certainty_tier,
             artist.name, artist.real_name, artist.name_variations, artist.aliases, artist.relationships_read_at
      from library.local_artist_discogs_identities stored
      join integration.discogs_artists artist on artist.id = stored.discogs_artist_id
      where stored.library_id = %(library_id)s and stored.local_artist_id = any(%(local_artist_ids)s::bigint[])
        and stored.state = 'found'
    ), said as (
      select identity.local_artist_id, own.kind, own.related_discogs_artist_id as related_id, own.name, own.active,
             0 as side, own.position::integer as position
      from identity
      join integration.discogs_artist_relationships own on own.discogs_artist_id = identity.discogs_artist_id
      union all
      select identity.local_artist_id, case other.kind when 'member' then 'group' else 'member' end,
             other.discogs_artist_id, teller.name, other.active, 1, 0
      from identity
      join integration.discogs_artist_relationships other
        on other.related_discogs_artist_id = identity.discogs_artist_id
      join integration.discogs_artists teller on teller.id = other.discogs_artist_id
      union all
      select identity.local_artist_id, 'alias', (alias.value ->> 'id')::bigint, alias.value ->> 'name', null, 0,
             alias.position::integer
      from identity
      cross join lateral jsonb_array_elements(identity.aliases) with ordinality as alias(value, position)
      where alias.value ->> 'id' ~ '^[1-9][0-9]{0,17}$'
    ), related as (
      -- The artist's own page wins over what another page says of the same relationship.
      select distinct on (local_artist_id, kind, related_id) *
      from said order by local_artist_id, kind, related_id, side
    )
    select identity.*, coalesce(listed.related, '[]'::jsonb) as related
    from identity
    left join lateral (
      select jsonb_agg(jsonb_build_object(
               'kind', related.kind, 'discogs_artist_id', related.related_id, 'name', related.name,
               'active', related.active,
               'local_artist_ids', array(
                 select present.local_artist_id from library.local_artist_discogs_identities present
                 where present.library_id = %(library_id)s and present.discogs_artist_id = related.related_id
                   and present.state = 'found' order by present.local_artist_id))
             order by related.side, related.position, related.name, related.related_id) as related
      from related where related.local_artist_id = identity.local_artist_id
    ) listed on true
"""
_FIELDS = {"member": "members", "group": "groups", "alias": "aliases"}


def load_discogs_artist_relationships(connection, *, library_id: int,
                                      local_artist_ids: Sequence[int]) -> dict[int, dict[str, object]]:
    """Each given local artist's Discogs identity and relationships, by local artist id; an artist without a
    Discogs identity is left out. One keyed statement, no provider.

    ``{"discogs_artist_id", "name", "real_name", "name_variations": [str], "source", "certain", "complete",
    "members", "groups", "aliases"}``; each related artist is ``{"discogs_artist_id", "name", "active",
    "local_artist_ids"}``.

    * ``groups`` are the bands this artist is or was in, ``members`` the people (or bands) in this one,
      ``aliases`` the same person or band under another name.
    * ``active`` is False for a former member or band, True for a current one, None when Discogs does not say
      (always None for an alias).
    * ``local_artist_ids`` are the artists of this library that Discogs artist is; empty when it has none.
    * ``source`` is "musicbrainz_relationship", "discogs_fallback" or "album_matches". ``certain`` is False for
      the last: its albums' credits alone name the identity, so treat what follows from it as a suggestion.
    * ``complete`` is False until the artist's own page was read for its members and bands; what other artists'
      pages say of it is listed meanwhile.
    """
    ids = sorted({int(artist_id) for artist_id in local_artist_ids})
    if not ids:
        return {}
    rows = connection.execute(_LOAD, {"library_id": int(library_id), "local_artist_ids": ids}).fetchall()
    return {int(row["local_artist_id"]): _relationships(row) for row in map(_row_mapping, rows)}


def _relationships(row: Mapping[str, object]) -> dict[str, object]:
    lists: dict[str, list[dict[str, object]]] = {field: [] for field in _FIELDS.values()}
    for item in row["related"]:
        lists[_FIELDS[item["kind"]]].append({key: item[key] for key in (
            "discogs_artist_id", "name", "active", "local_artist_ids")})
    return {"discogs_artist_id": int(row["discogs_artist_id"]), "name": row["name"], "real_name": row["real_name"],
            "name_variations": list(row["name_variations"] or []), "source": row["source"],
            "certain": row["certainty_tier"] is None, "complete": row["relationships_read_at"] is not None, **lists}


def read_artist_panel(config: Mapping[str, object], artist: str, *, connect=None) -> dict[str, object] | None:
    """The Artist info panel's Discogs facts of one gallery artist, by its name's key; None without a Discogs
    identity. ``lists``: [{"kind", "names", "more"}], only those that name someone."""
    with (connect or pooled_connection)(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()) as connection:
        row = _row_mapping(connection.execute(_active_library_cte() + """
            select artists.library_id, artists.id from active_library
            join library.local_artists artists
              on artists.library_id = active_library.library_id and artists.artist_key = %(artist_key)s;
        """, {"artist_key": local_inventory_identity_key(artist)}).fetchone())
        found = load_discogs_artist_relationships(
            connection, library_id=row["library_id"], local_artist_ids=[row["id"]]) if row else {}
    return _panel(found[int(row["id"])]) if found else None


def _panel(artist: Mapping[str, object]) -> dict[str, object]:
    def names(field: str, *, former: bool = False) -> list[str]:
        return [item["name"] for item in artist[field] if (item["active"] is False) == former]

    lists = (("members", names("members")), ("former_members", names("members", former=True)),
             ("groups", names("groups")), ("former_groups", names("groups", former=True)),
             ("aliases", names("aliases")), ("name_variations", artist["name_variations"]))
    return {"discogs_url": f"https://www.discogs.com/artist/{artist['discogs_artist_id']}", "name": artist["name"],
            "real_name": artist["real_name"], "certain": artist["certain"],
            "lists": [{"kind": kind, "names": listed[:NAMES_SHOWN], "more": max(0, len(listed) - NAMES_SHOWN)}
                      for kind, listed in lists if listed]}
