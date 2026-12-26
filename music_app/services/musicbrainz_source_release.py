"""The release an album's tags come from (``source_release``), for Tag Warnings' "track from a release you don't
have": the MusicBrainz release the album's decision names, else the release Discogs found for it (the per-album
lookup's, else the artist fallback's). The other provider's id is added when the two are known to be one release
(0446). Facts only, built per album by key from stored rows: nothing is copied, so a refreshed release is never
stale, and there is nothing to backfill. Tag Warnings decides in its own index whether the library holds it."""
from __future__ import annotations

_MUSICBRAINZ_PAGE = "'https://musicbrainz.org/release/'"
_DISCOGS_PAGE = "'https://www.discogs.com/release/'"

# MusicBrainz's credit as printed: each name and its join phrase, in credit order.
_MUSICBRAINZ_CREDIT = """(select string_agg(coalesce(nullif(credit ->> 'name', ''), credit ->> 'artist_name', '')
                                 || coalesce(credit ->> 'join_phrase', ''), '' order by place)
                          from jsonb_array_elements(case when jsonb_typeof(musicbrainz.artist_credit) = 'array'
                                                         then musicbrainz.artist_credit else '[]'::jsonb end)
                               with ordinality listed(credit, place))"""
# Discogs' credit: each name as credited (``anv``), joined by its ``join`` ("&", "feat."), a comma when it has none.
_DISCOGS_CREDIT = """(select string_agg(coalesce(nullif(artist ->> 'anv', ''), artist ->> 'name', '')
                              || case when place = jsonb_array_length(discogs.artists) then ''
                                      when coalesce(nullif(btrim(artist ->> 'join'), ''), ',') = ',' then ', '
                                      else ' ' || btrim(artist ->> 'join') || ' ' end, '' order by place)
                      from jsonb_array_elements(case when jsonb_typeof(discogs.artists) = 'array'
                                                     then discogs.artists else '[]'::jsonb end)
                           with ordinality listed(artist, place))"""


def source_release_sql(albums: str) -> str:
    """A jsonb expression for one row of ``library.local_albums`` aliased ``albums``: ``{title, year, album_artist,
    release_mbid, discogs_release_id, musicbrainz_url, discogs_url}``, or null when no release is known. Primary-key
    lookups only."""
    return f"""(
      select case
        when musicbrainz.mbid is not null then jsonb_build_object(
          'title', musicbrainz.title, 'year', left(musicbrainz.release_date, 4),
          'album_artist', nullif({_MUSICBRAINZ_CREDIT}, ''), 'release_mbid', musicbrainz.mbid::text,
          'discogs_release_id', same.discogs_release_id,
          'musicbrainz_url', {_MUSICBRAINZ_PAGE} || musicbrainz.mbid::text,
          'discogs_url', {_DISCOGS_PAGE} || same.discogs_release_id::text)
        when discogs.id is not null then jsonb_build_object(
          'title', discogs.title, 'year', discogs.release_year, 'album_artist', nullif({_DISCOGS_CREDIT}, ''),
          'release_mbid', link.release_mbid::text, 'discogs_release_id', discogs.id,
          'musicbrainz_url', {_MUSICBRAINZ_PAGE} || link.release_mbid::text,
          'discogs_url', {_DISCOGS_PAGE} || discogs.id::text)
      end
      from (select 1) source
      left join library.local_album_musicbrainz_releases decision
        on decision.library_id = {albums}.library_id and decision.album_key = {albums}.album_key
       and decision.state = 'release'
      left join integration.musicbrainz_releases musicbrainz on musicbrainz.mbid = decision.release_mbid
      left join library.local_album_discogs_lookups lookups
        on lookups.library_id = {albums}.library_id and lookups.album_key = {albums}.album_key and lookups.state = 'found'
      left join library.local_album_discogs_releases kept
        on kept.library_id = {albums}.library_id and kept.album_key = {albums}.album_key
      left join integration.discogs_releases discogs
        on discogs.id = coalesce(lookups.discogs_release_id, kept.discogs_release_id)
      left join integration.discogs_release_musicbrainz_releases link
        on link.discogs_release_id = discogs.id and link.state = 'found'
      left join lateral (select discogs.id as discogs_release_id
                         where link.release_mbid = musicbrainz.mbid) same on true
    )"""
