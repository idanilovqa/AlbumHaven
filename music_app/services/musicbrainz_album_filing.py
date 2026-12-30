"""Which artist's page lists an album whose release a person saved in MusicBrainz Info.

The gallery lists an album under the artist its owner credit names. A saved release of another band replaces the owner
credits the tags gave the album with one naming that band, marked ``filed_by_choice``; its value keeps the tags'
owners by name, for the way back: a band left without albums is retired meanwhile. A publication writes no owner
credit from the tags beside a marked one (``not_filed_sql``) and keeps the marked one, until a tag save renames the
album's artist. Tags, files, the album key and ``local_albums.artist_id`` stay.
"""
from __future__ import annotations

import json
from typing import Any

from music_app.services.library_inventory_postgres import local_inventory_identity_key
from music_app.services.musicbrainz_enrichment_postgres import _row_mapping

FILED = "filed_by_choice"


def not_filed_sql(album_id: str) -> str:
    """A condition: no saved choice files this album."""
    return f"""not exists (
            select 1 from library.local_album_featured_artists filed
            where filed.album_id = {album_id} and filed.featured_kind = 'owner' and filed.metadata ? '{FILED}')"""


def filed_sql(album_id: str) -> str:
    """A condition: a saved choice files this album."""
    return f"not ({not_filed_sql(album_id)})"


def album_artist_sql(albums: str) -> str:
    """The artist an album is listed under: a saved choice's, else the tags' own. One keyed read per album."""
    return f"""coalesce((
              select filed.artist_id from library.local_album_featured_artists filed
              where filed.album_id = {albums}.id and filed.featured_kind = 'owner' and filed.metadata ? '{FILED}'
              limit 1), {albums}.artist_id)"""


def file_album(connection: Any, album: Any, artist_mbid: str, artist_name: str, *, another_band: bool,
               owners: list[dict[str, Any]] | None = None) -> None:
    """In the transaction that saves the choice, with the album's row locked: its owner is ``artist_name``, or
    the tags' own where ``another_band`` is false or an owner credit names that artist already. ``owners``:
    ``album_owners``, where the transaction has read them."""
    owners = album_owners(connection, album["album_id"]) if owners is None else owners
    if any(owner["filed"] for owner in owners):
        unfile_album(connection, album["library_id"], album["album_key"])
        owners = album_owners(connection, album["album_id"])
    if not another_band:
        return
    params = {"library_id": album["library_id"], "album_id": album["album_id"], "artist_mbid": artist_mbid,
              "artist_name": " ".join(artist_name.split()), "artist_key": local_inventory_identity_key(artist_name)}
    found = _row_mapping(connection.execute(_FIND_ARTIST_SQL, params).fetchone())
    if not found:
        found = _row_mapping(connection.execute(_INSERT_ARTIST_SQL, params).fetchone())
    if any(owner["artist"]["id"] == found["id"] for owner in owners):
        return
    # The first owner row takes the band in place: a row deleted and one inserted would mark the album twice.
    params |= {"artist_id": found["id"], "kept": json.dumps([owner["artist"] for owner in owners]),
               "owner_ids": [owner["id"] for owner in owners]}
    if len(owners) > 1:
        connection.execute(_DROP_OTHER_OWNERS_SQL, params)
    connection.execute(_RENAME_OWNER_SQL if owners else _INSERT_OWNER_SQL, params)


def album_owners(connection: Any, album_id: int) -> list[dict[str, Any]]:
    """The album's owner credits: ``id``, the ``artist`` each names and whether a saved choice ``filed`` it."""
    return [_row_mapping(row) for row in connection.execute(_OWNERS_SQL, {"album_id": album_id}).fetchall()]


def unfile_album(connection: Any, library_id: int, album_key: str) -> None:
    """The album goes back to its tags' owners; nothing for an album no choice filed."""
    connection.execute(_UNFILE_SQL, {"library_id": library_id, "album_key": album_key})


# The library's artist matched to this MusicBrainz artist, one spelled alike first; else the one of that name.
_FIND_ARTIST_SQL = """
    select found.id
    from (
      select artists.id, artists.artist_key, 0 as rank from library.local_artist_musicbrainz_matches matches
      join library.local_artists artists on artists.id = matches.local_artist_id
      where matches.library_id = %(library_id)s and matches.artist_mbid = %(artist_mbid)s::uuid
        and matches.state = 'matched'
      union all
      select named.id, named.artist_key, 1 from library.local_artists named
      where named.library_id = %(library_id)s and named.artist_key = %(artist_key)s
    ) found
    order by found.rank, found.artist_key <> %(artist_key)s, found.id
    limit 1;
"""

_INSERT_ARTIST_SQL = """
    insert into library.local_artists (library_id, artist_key, name, sort_name, metadata)
    values (%(library_id)s, %(artist_key)s, %(artist_name)s, lower(%(artist_name)s),
            '{"source": "runtime_scan_cache"}'::jsonb)
    on conflict (library_id, artist_key) do update set last_seen_at = now()
    returning id;
"""

# The album's owner credits, each with its artist as a filed credit keeps it. The artist is looked up by its key, not
# joined: planning a join reads both ends of the artists' index on top.
_OWNERS_SQL = f"""
    select credits.id, credits.metadata ? '{FILED}' as filed,
           (select jsonb_build_object('id', artists.id, 'artist_key', artists.artist_key, 'name', artists.name,
                                      'sort_name', artists.sort_name)
            from library.local_artists artists where artists.id = credits.artist_id) as artist
    from library.local_album_featured_artists credits
    where credits.album_id = %(album_id)s and credits.featured_kind = 'owner'
    order by credits.artist_id;
"""

_FILED_METADATA_SQL = f"jsonb_build_object('source', 'runtime_scan_cache', '{FILED}', %(kept)s::jsonb)"

_RENAME_OWNER_SQL = f"""
    update library.local_album_featured_artists
    set artist_id = %(artist_id)s, metadata = {_FILED_METADATA_SQL}, last_seen_at = now()
    where id = (%(owner_ids)s::bigint[])[1];
"""

_DROP_OTHER_OWNERS_SQL = """
    delete from library.local_album_featured_artists where id = any((%(owner_ids)s::bigint[])[2:]);
"""

_INSERT_OWNER_SQL = f"""
    insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind, metadata)
    values (%(library_id)s, %(album_id)s, %(artist_id)s, 'owner', {_FILED_METADATA_SQL})
    on conflict (library_id, album_id, artist_id, featured_kind) do nothing;
"""

# The tags may name another artist since: the owners kept with the choice then no longer hold, but the tags' does.
_UNFILE_SQL = f"""
    with left_choice as (
      delete from library.local_album_featured_artists credits
      using library.local_albums albums
      where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
        and credits.album_id = albums.id and credits.featured_kind = 'owner' and credits.metadata ? '{FILED}'
      returning albums.library_id, albums.id as album_id, albums.artist_id, credits.metadata -> '{FILED}' as owners
    ), kept as (
      select left_choice.library_id, owner.artist_key, owner.name, owner.sort_name
      from left_choice
      cross join lateral jsonb_to_recordset(left_choice.owners) as owner(artist_key text, name text, sort_name text)
      where left_choice.artist_id is null
         or left_choice.owners @> jsonb_build_array(jsonb_build_object('id', left_choice.artist_id))
    ), returned as (
      insert into library.local_artists (library_id, artist_key, name, sort_name, metadata)
      select library_id, artist_key, name, sort_name, '{{"source": "runtime_scan_cache"}}'::jsonb from kept
      on conflict (library_id, artist_key) do update set last_seen_at = now()
      returning id
    )
    insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind, metadata)
    select left_choice.library_id, left_choice.album_id, owner.id, 'owner', '{{"source": "runtime_scan_cache"}}'::jsonb
    from left_choice
    cross join lateral (
      select left_choice.artist_id as id
      union
      select returned.id from returned
    ) owner
    where owner.id is not null
    on conflict (library_id, album_id, artist_id, featured_kind) do nothing;
"""
