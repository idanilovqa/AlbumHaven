"""The Discogs release an album certainly is, whichever job found it (0405): the artist fallback
(``library.local_album_discogs_releases``) or an album lookup (``library.local_album_discogs_lookups``).
One order everywhere: the fallback's release, else the lookup's found one. The Edits Queue compares it,
Album Details shows it and the Gallery header's Discogs genres count it (``discogs_release_id_sql``).
One shape for both, read per album key.

Each match: ``source`` ("lookup" or "fallback"), ``discogs_release_id``, ``disc_position`` (None
for the whole release), ``signals``, ``match_quality`` ("order_exact", "reordered", "ambiguous",
or None until the release is fetched again), ``track_pairing`` ([{"disc_number", "track_number",
"release_disc", "release_position", "position"}], every pair), ``observed_at`` and ``release``:
the stored release (id, master_id, title, release_year, released, country, genres, styles,
labels, formats, barcodes, artists, extraartists, tracks, details_version).
"""
from __future__ import annotations

from collections.abc import Sequence

from music_app.services.musicbrainz_enrichment_postgres import _row_mapping


def discogs_release_id_sql(album: str) -> str:
    """The Discogs release id of ``album`` (a local_albums alias), in the one order: the artist fallback's,
    else a per-album lookup's found one. Two primary-key reads."""
    return f"""coalesce(
          (select fallback.discogs_release_id from library.local_album_discogs_releases fallback
           where fallback.library_id = {album}.library_id and fallback.album_key = {album}.album_key),
          (select lookup.discogs_release_id from library.local_album_discogs_lookups lookup
           where lookup.library_id = {album}.library_id and lookup.album_key = {album}.album_key
             and lookup.state = 'found'))"""


def discogs_edition_sql(album: str, column: str) -> str:
    """``column`` (0777: ``edition_placement`` or ``edition_own_tracks``) of ``album``'s Discogs match, in the same
    order; for an album without a MusicBrainz release, whose edition only Discogs knows. Two primary-key reads."""
    return f"""(select matched.{column}
          from (select 0 as rank, kept.{column} from library.local_album_discogs_releases kept
                where kept.library_id = {album}.library_id and kept.album_key = {album}.album_key
                union all
                select 1, lookup.{column} from library.local_album_discogs_lookups lookup
                where lookup.library_id = {album}.library_id and lookup.album_key = {album}.album_key
                  and lookup.state = 'found') matched
          order by matched.rank limit 1)"""


# An album has one row in each table at most; the fallback's comes first (discogs_release_id_sql).
_MATCHES = """
    select distinct on (found.album_key) found.album_key, found.source, found.discogs_release_id,
           found.disc_position, found.signals, found.match_quality, found.track_pairing, found.observed_at,
           json_build_object(
             'id', releases.id, 'master_id', releases.master_id, 'title', releases.title,
             'release_year', releases.release_year, 'released', releases.released, 'country', releases.country,
             'genres', releases.genres, 'styles', releases.styles, 'labels', releases.labels,
             'formats', releases.formats, 'barcodes', releases.barcodes, 'artists', releases.artists,
             'extraartists', releases.extraartists, 'tracks', releases.tracks,
             'details_version', releases.details_version) as release
    from (
      select lookups.album_key, 'lookup' as source, 1 as rank, lookups.discogs_release_id, lookups.disc_position,
             lookups.signals, lookups.match_quality, lookups.track_pairing, lookups.observed_at
      from library.local_album_discogs_lookups lookups
      where lookups.library_id = %(library_id)s and lookups.album_key = any(%(album_keys)s::text[])
        and lookups.state = 'found'
      union all
      select stored.album_key, 'fallback', 0, stored.discogs_release_id, stored.disc_position, stored.signals,
             stored.match_quality, stored.track_pairing, stored.observed_at
      from library.local_album_discogs_releases stored
      where stored.library_id = %(library_id)s and stored.album_key = any(%(album_keys)s::text[])
    ) found
    join integration.discogs_releases releases on releases.id = found.discogs_release_id
    order by found.album_key, found.rank
"""


def load_discogs_album_matches(connection, *, library_id: int,
                               album_keys: Sequence[str]) -> dict[str, dict[str, object]]:
    """Each given album's Discogs match, keyed by album key; albums without one are left out.
    Both reads are primary-key lookups on the given keys."""
    keys = sorted({str(key) for key in album_keys if key})
    if not keys:
        return {}
    rows = connection.execute(_MATCHES, {"library_id": int(library_id), "album_keys": keys}).fetchall()
    return {row["album_key"]: row for row in map(_row_mapping, rows)}
