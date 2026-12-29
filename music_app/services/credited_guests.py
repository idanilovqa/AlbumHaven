"""The albums whose shown track credits name an artist only through a MusicBrainz correction or a song's title.

A guest a tag names has a stored credit (``library.local_album_featured_artists``), and with it a place in the artist
tree and a gallery. A guest only a correction or a title ("Song (feat. …)") names has neither: opening the name reads,
each through its own index, the corrected artists the "feat." lines show (``local_tracks.corrected_artist``, 0198) and
the titles that name a guest (0092), when the gallery is opened. Nothing is stored for the guest, so what stores,
applies or undoes a correction, edits a title, unmatches an album or rescans it changes the line and the gallery
together, and the tree gains no names.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from music_app.services.library_inventory_postgres import local_inventory_identity_key

# The tracks whose corrected artist holds one of the names, one row per album and corrected artist, and those whose
# title holds one with a guest marker (every marker starts with "feat"), with the title and the artist tag. A library
# artist is looked for under its MusicBrainz name and aliases too in a corrected artist, each with the MusicBrainz
# artist the credit has to name. ``credits``: the matched release's track credits that may be that text, each once
# (``corrected_credit_parts`` compares them).
CREDITED_GUEST_TRACKS_SQL = """
    with active_library as materialized (
      select library.libraries.id as library_id
      from app.bootstrap_owners
      join library.libraries
        on library.libraries.owner_account_id = app.bootstrap_owners.account_id
       and library.libraries.name = 'Local Library' and library.libraries.library_kind = 'local'
      where app.bootstrap_owners.owner_key = 'local-bootstrap-owner' limit 1
    ), names as materialized (
      select requested.name as artist, requested.name as credited, null::uuid as artist_mbid
      from unnest(%(names)s::text[]) requested(name)
      union
      select artists.name, spelled.name, matches.artist_mbid
      from active_library
      join library.local_artists artists
        on artists.library_id = active_library.library_id and artists.artist_key = any(%(artist_keys)s::text[])
      join library.local_artist_musicbrainz_matches matches
        on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
       and matches.state = 'matched'
      cross join lateral (
        select musicbrainz.canonical_name as name from integration.musicbrainz_artists musicbrainz
        where musicbrainz.mbid = matches.artist_mbid
        union
        select aliases.alias_name from integration.musicbrainz_artist_aliases aliases
        where aliases.artist_mbid = matches.artist_mbid
      ) spelled
    ), credited as materialized (
      select distinct names.artist, names.credited, names.artist_mbid,
             tracks.library_id, tracks.album_id, tracks.corrected_artist, null::text as title, null::text as tag_artist
      from active_library
      cross join names
      cross join lateral (
        select keyed.library_id, keyed.album_id, keyed.corrected_artist from library.local_tracks keyed
        where keyed.corrected_artist is not null and keyed.library_id = active_library.library_id
          and library.search_utf8_hex(lower(btrim(coalesce(keyed.corrected_artist, ''))))
              like '%%' || library.search_utf8_hex(lower(names.credited)) || '%%'
        offset 0
      ) tracks
      where btrim(names.credited) <> ''
      union
      select names.artist, names.credited, names.artist_mbid,
             tracks.library_id, tracks.album_id, tracks.corrected_artist, tracks.title, tracks.tag_artist
      from active_library
      cross join names
      cross join lateral (
        select keyed.library_id, keyed.album_id, keyed.corrected_artist, keyed.title,
               (select files.metadata -> 'scan_cache' -> 'file_entry' ->> 'artist'
                from library.local_track_files files
                where files.track_id = keyed.id order by files.id limit 1) as tag_artist
        from library.local_tracks keyed
        where keyed.library_id = active_library.library_id
          and library.search_utf8_hex(lower(btrim(coalesce(keyed.title, ''))))
              like '%%' || library.search_utf8_hex('feat') || '%%'
          and library.search_utf8_hex(lower(btrim(coalesce(keyed.title, ''))))
              like '%%' || library.search_utf8_hex(lower(names.credited)) || '%%'
        offset 0
      ) tracks
      where btrim(names.credited) <> '' and names.artist_mbid is null
    )
    select credited.artist, credited.credited, credited.artist_mbid::text as artist_mbid, credited.album_id,
           credited.corrected_artist, credited.title, credited.tag_artist,
           coalesce(nullif(albums.metadata ->> 'album_artist', ''), (
             select owners.name from library.local_artists owners where owners.id = albums.artist_id)) as album_artist,
           (select jsonb_agg(distinct found.credit)
            from library.local_album_musicbrainz_releases decision
            join integration.musicbrainz_releases release on release.mbid = decision.release_mbid
            cross join lateral jsonb_array_elements(
              case when jsonb_typeof(release.media) = 'array' then release.media else '[]' end) medium
            cross join lateral jsonb_array_elements(
              case when jsonb_typeof(medium -> 'tracks') = 'array' then medium -> 'tracks' else '[]' end) track
            cross join lateral (values (track -> 'recording_artist_credit'), (track -> 'artist_credit')) found(credit)
            where decision.library_id = albums.library_id and decision.album_key = albums.album_key
              and jsonb_typeof(found.credit) = 'array'
              and not exists (
                select 1 from jsonb_array_elements(found.credit) part
                where position(lower(coalesce(part ->> 'name', part ->> 'artist_name', ''))
                               in lower(credited.corrected_artist)) = 0)) as credits
    from credited
    join library.local_albums albums on albums.id = credited.album_id and albums.library_id = credited.library_id
    -- An album their stored credits already bring is left out before its release is read: an artist's own albums.
    where not exists (
      select 1 from library.local_album_featured_artists stored
      join library.local_artists artists on artists.id = stored.artist_id
      where stored.album_id = credited.album_id and stored.library_id = credited.library_id
        and artists.artist_key = any(%(artist_keys)s::text[]) offset 0)
    order by credited.album_id, credited.corrected_artist, credited.title, credited.artist
"""


def credited_guest_albums(connection: Any, artists: Iterable[object]) -> dict[str, list[Any]]:
    """The albums a gallery of ``artists`` shows beside their stored credits, as the parameters the gallery's
    statement takes: for each album its id, the artist's key and the name to show. A name counts where the credit line
    shows it as a name of its own ("Rain" is not on a track by "Smith & Rain", one band to its release, nor on a song
    titled "Defeat the Rain"), and one of MusicBrainz's spellings only where the release credits that MusicBrainz
    artist, as the line's link does."""
    from music_app.services.library_browse_postgres import corrected_credit_parts
    from music_app.services.musicbrainz_corrections_postgres import _json
    from music_app.services.musicbrainz_enrichment_postgres import _row_mapping
    from music_app.services.track_rows import _track_row_display_values

    names = list(dict.fromkeys(name for artist in artists if (name := str(artist or "").strip())))
    found: dict[tuple[int, str], str] = {}
    for raw in connection.execute(CREDITED_GUEST_TRACKS_SQL, {
        "names": names, "artist_keys": [local_inventory_identity_key(name) for name in names],
    }).fetchall() if names else ():
        row: Mapping[str, Any] = _row_mapping(raw)
        credited = local_inventory_identity_key(row["credited"])
        album = {"album_artist": row["album_artist"] or ""}
        track = {"title": row["title"] or "", "artist": row["tag_artist"] or album["album_artist"]}
        parts = (corrected_credit_parts(str(row["corrected_artist"]), _json(row["credits"]) or [], album, track)
                 if row["corrected_artist"] else _track_row_display_values(track, album=album)[1])
        for part in parts:
            if (local_inventory_identity_key(part["name"]) == credited
                    and row["artist_mbid"] in (None, part.get("artist_mbid"))):
                found.setdefault((row["album_id"], local_inventory_identity_key(row["artist"])), part["name"])
    return {"guest_album_ids": [album_id for album_id, _key in found], "guest_keys": [key for _album_id, key in found],
            "guest_names": list(found.values())} if found else {}


# In a gallery statement, for the albums ``credited_guest_albums`` found: the requested artists with, for a name the
# library has no artist of, one of its own under a negative id no stored row has.
GUEST_TARGET_ARTISTS_SQL = """
          union all
          select -row_number() over (order by guest.key), bootstrap_context.library_id, guest.name, lower(guest.name),
                 guest.key
          from (
            select named.key, min(named.name) as name
            from unnest(%(guest_keys)s::text[], %(guest_names)s::text[]) named(key, name)
            group by named.key
          ) guest
          cross join bootstrap_context
          where not exists (
            select 1 from library.local_artists known
            where known.library_id = bootstrap_context.library_id and known.artist_key = guest.key)"""
# The requested artists' credits: the stored ones and those of the albums found, as a guest's from a tag. Read in
# place of library.local_album_featured_artists.
GUEST_CREDITS_CTE = """
        guest_credits as materialized (
          select target_artists.library_id, stored.album_id, target_artists.id as artist_id, stored.featured_kind
          from target_artists
          cross join lateral (
            select keyed.album_id, keyed.featured_kind from library.local_album_featured_artists keyed
            where keyed.library_id = target_artists.library_id and keyed.artist_id = target_artists.id
            offset 0
          ) stored
          union
          select target_artists.library_id, guest.album_id, target_artists.id, 'featured_track_artist'
          from unnest(%(guest_album_ids)s::bigint[], %(guest_keys)s::text[]) guest(album_id, key)
          join target_artists on target_artists.artist_key = guest.key
        ),"""
