"""Whether the MusicBrainz matcher is done with an album: SQL any keyed reader can join in.

An album the matcher compares has at least one compared track (COMPARED_TRACK_SQL). The matcher is done with
it when its stored decision is a person's own choice, or was made by the current matcher and is a release, a
release group, or an unresolved album nothing more is asked for.

An unresolved album still waits while its artist's next job asks it again (``budget_exhausted``) or while the
per-album Discogs lookup has stored no answer for it. Whether the lookup will ask an album at all is decided
inside its job's own statement and is not a keyed condition, so an answer is read as a stored lookup row:
an unresolved album the lookup never asks, other than a copy of another album (``duplicate``), reads as not
done.
"""
from __future__ import annotations

from typing import Any

from music_app.services.musicbrainz_release_identity import RELEASE_MATCHER_SCOPES, RELEASE_MATCHER_VERSION
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL

# Decisions made before the last version that re-checks everything are made again.
_RECHECK_ALL_BEFORE = max(version for version, scope in RELEASE_MATCHER_SCOPES.items() if scope == "all")


def compared_album_sql(albums: str) -> str:
    """True for an album (a local_albums alias) the matcher compares. Keyed: the album's tracks and files."""
    return f"""exists (select 1 from library.local_tracks tracks
                 where tracks.library_id = {albums}.library_id and tracks.album_id = {albums}.id
                   and {COMPARED_TRACK_SQL})"""


def _older_matcher_sql(decision: str) -> str:
    """A decision the versions since can change: as the matcher's own enqueue reads it."""
    return f"""({decision}.matcher_version < {int(_RECHECK_ALL_BEFORE)}
         or ({decision}.matcher_version < {int(RELEASE_MATCHER_VERSION)}
             and not ({decision}.state = 'release' and {decision}.match_quality is not distinct from 'order_exact')))"""


def matching_done_sql(albums: str, decision: str) -> str:
    """True when the matcher is done with ``albums``; ``decision`` is its local_album_musicbrainz_releases row,
    left joined (no row is not done)."""
    return f"""({compared_album_sql(albums)}
        and {decision}.album_key is not null
        and ({decision}.decision_source = 'manual'
             or (not {_older_matcher_sql(decision)}
                 and ({decision}.state in ('release', 'release_group')
                      or ({decision}.diagnostic is distinct from 'budget_exhausted'
                          and ({decision}.diagnostic is not distinct from 'duplicate'
                               or exists (select 1 from library.local_album_discogs_lookups lookup
                                          where lookup.library_id = {albums}.library_id
                                            and lookup.album_key = {albums}.album_key)))))))"""


_DONE_SQL = f"""
    select albums.id
    from library.local_albums albums
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
    where albums.library_id = %(library_id)s and albums.id = any(%(album_ids)s::bigint[])
      and {matching_done_sql("albums", "decision")}"""


def matching_done(connection: Any, *, library_id: int, album_ids: list[int]) -> set[int]:
    """The albums of ``album_ids`` the matcher is done with: one keyed statement."""
    if not album_ids:
        return set()
    rows = connection.execute(_DONE_SQL, {"library_id": int(library_id), "album_ids": [int(i) for i in album_ids]})
    return {int(row["id"]) for row in rows.fetchall()}
