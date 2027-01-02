"""Whether an album or an artist has a genre from MusicBrainz, Discogs or its own files: conditions to put into a query,
each a few keyed reads for one album or artist. Values, not exists(): asked of a batch, Postgres may answer an exists()
inside "or" by reading its whole table."""
from __future__ import annotations

from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql

# Nothing, a number, or what taggers write where nobody chose a genre.
_SAYS_NOTHING = (r"^[][ ().?_-]*(other|unknown( genre)?|misc(ellaneous)?|music|none|undefined|default|genre|general|various"
                 r"|n/?a|[0-9]*)[][ ().?_-]*$")


def _files_sql(albums: str) -> str:
    """``albums``: which of ``held`` (local_albums) are meant."""
    return f"""coalesce((
        select true from library.local_albums held
        join library.local_tracks held_tracks on held_tracks.library_id = held.library_id and held_tracks.album_id = held.id
        join library.local_track_files held_files on held_files.track_id = held_tracks.id
        where {albums} and coalesce(held_files.metadata #>> '{{scan_cache,file_entry,genre}}', '') !~* '{_SAYS_NOTHING}'
        limit 1), false)"""


def album_has_genre_sql(album: str) -> str:
    """``album``: a local_albums alias."""
    return f"""(coalesce((
        select genre_group.genres <> '[]'::jsonb or exists (
            select 1 from jsonb_array_elements(coalesce(genre_group.tags, '[]'::jsonb)) as tag(value)
            join integration.musicbrainz_tag_classes classes on classes.tag_normalized = lower(btrim(tag.value ->> 'name'))
            where classes.tag_class = 'genre')
        from library.local_album_musicbrainz_releases genre_decision
        join integration.musicbrainz_release_groups genre_group on genre_group.mbid = genre_decision.release_group_mbid
        where genre_decision.library_id = {album}.library_id and genre_decision.album_key = {album}.album_key), false)
      or coalesce((select cardinality(genre_release.genres || genre_release.styles) > 0
                   from integration.discogs_releases genre_release
                   where genre_release.id = {discogs_release_id_sql(album)}), false)
      or {_files_sql(f"held.id = {album}.id")})"""


def artist_has_genre_sql(artist: str) -> str:
    """``artist``: a local_artists alias."""
    return f"""(coalesce((
        select true from library.local_artist_musicbrainz_matches genre_match
        -- By the artist (offset 0): joined, the view ranks the tags of every artist.
        cross join lateral (select 1 from integration.musicbrainz_artist_display_genres
                            where artist_mbid = genre_match.artist_mbid offset 0) display
        where genre_match.library_id = {artist}.library_id and genre_match.local_artist_id = {artist}.id
        limit 1), false)
      or coalesce((select cardinality(genre_identity.genres) > 0 from library.local_artist_discogs_identities genre_identity
                   where genre_identity.library_id = {artist}.library_id
                     and genre_identity.local_artist_id = {artist}.id), false)
      or {_files_sql(f"held.library_id = {artist}.library_id and held.artist_id = {artist}.id")})"""


__all__ = ["album_has_genre_sql", "artist_has_genre_sql"]
