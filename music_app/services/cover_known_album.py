"""What is already known of an album when its cover is looked for by name: the MusicBrainz ids of its matched release, its
songs, and the web pages album research keeps for it. A free search then starts at the right artist and can tell the
album by its songs where a shop writes the title otherwise."""
from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from music_app.services.cover_release_fit import is_another_release, songs_of
from music_app.services.musicbrainz_one_file import WHOLE_RELEASE_SIGNAL
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL
from music_app.services.postgres_connections import pooled_connection

# Fewer songs than this tell no album from another.
_FEWEST_SONGS = 3


@dataclass(frozen=True)
class KnownAlbum:
    release_mbid: str | None = None
    release_group_mbid: str | None = None
    artist_mbids: tuple[str, ...] = ()
    songs: tuple[Mapping[str, object], ...] = ()  # As the matcher reads them: ``title`` and ``duration_seconds``.
    pages: tuple[str, ...] = ()

    @property
    def songs_tell(self) -> bool:
        return len(self.songs) >= _FEWEST_SONGS

    def has_songs_of(self, title: object, tracks: Collection[Mapping[str, object]]) -> bool | None:
        """Whether a page's songs (``title``, ``length`` in milliseconds) are the album's. None with too few to tell."""
        if not self.songs_tell or len(tracks) < _FEWEST_SONGS:
            return None
        return not is_another_release({"title": title, "tracks": list(self.songs)}, list(tracks))


# A key lookup by one of the album's files.
_SQL = f"""
    select decision.release_mbid::text as release_mbid,
           coalesce(decision.release_group_mbid, releases.release_group_mbid)::text as release_group_mbid,
           array(select credit ->> 'artist_mbid' from jsonb_array_elements(coalesce(releases.artist_credit, groups.artist_credit)) credit
                 where credit ->> 'artist_mbid' is not null) as artist_mbids,
           releases.media as release_media, coalesce('{WHOLE_RELEASE_SIGNAL}' = any(decision.signals), false) as whole_release_in_one_file,
           (select coalesce(json_agg(json_build_object('title', coalesce(songs.corrected_title, songs.title),
                      'duration_seconds', songs.duration_seconds, 'disc_number', nullif(songs.disc_number, 0), 'track_number', songs.track_number)
                      order by nullif(songs.disc_number, 0) nulls last, songs.track_number, songs.title), '[]'::json)
            from (select tracks.* from library.local_tracks tracks
                  where tracks.library_id = albums.library_id and tracks.album_id = albums.id and {COMPARED_TRACK_SQL}) songs) as tracks,
           array(select pages.url from library.web_release_pages pages
                 where pages.library_id = albums.library_id and pages.album_key = albums.album_key
                 order by pages.proves_album desc, pages.url limit 4) as pages
    from library.local_track_files files
    join library.local_tracks owned on owned.id = files.track_id
    join library.local_albums albums on albums.id = owned.album_id
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key and decision.state <> 'unresolved'
    left join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
    left join integration.musicbrainz_release_groups groups
      on groups.mbid = coalesce(decision.release_group_mbid, releases.release_group_mbid)
    where files.private_path = %(path)s
    limit 1
"""


def known_album(config: Mapping[str, object], track_paths: Collection[str]) -> KnownAlbum | None:
    url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if not track_paths or not url:
        return None
    with pooled_connection(url) as connection:
        row = connection.execute(_SQL, {"path": min(track_paths)}).fetchone()
    return None if row is None else KnownAlbum(
        row["release_mbid"], row["release_group_mbid"], tuple(row["artist_mbids"]), tuple(songs_of(row)), tuple(row["pages"]))
