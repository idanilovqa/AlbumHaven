"""Whether Discogs has an album or artist, by what it was asked (MusicBrainz Delivery 4, 0532).

The one way other features tell "Discogs was asked and lacks it" from "never asked" and "the check failed".
Stored answers only, read by key: no provider is asked and nothing is queued. Each answer is
``{"state", "observed_at", "asking"}``:

- ``has``: Discogs has it.
- ``absent``: Discogs answered, and lists nothing of that name. The only state that says Discogs lacks it.
- ``unclear``: Discogs answered, but lists something of that name that does not fit (other tracks, another artist's
  albums), or the check ended before everything was compared.
- ``failed``: no answer yet, and the last check got none from the provider.
- ``not_asked``: no answer yet, and none was tried.

``asking``: a check is queued or running, so the answer may change. After an edit the stored answer stands until
its new check has run. ``observed_at`` is when the answer was given, None without one.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from music_app.services.discogs_album_editions_postgres import JOB_KIND as EDITIONS_JOB
from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql
from music_app.services.discogs_artist_identity_postgres import JOB_KIND as IDENTITY_JOB
from music_app.services.musicbrainz_discogs_fallback_postgres import JOB_KIND as FALLBACK_JOB
from music_app.services.musicbrainz_enrichment_postgres import _row_mapping


def _jobs(states: str, target: str) -> str:
    return f"""exists (
        select 1 from ops.metadata_enrichment_jobs jobs
        where jobs.library_id = %(library_id)s and jobs.{target} and jobs.job_kind = any(%(job_kinds)s::text[])
          and jobs.state in ({states}))"""


_ACTIVE, _RETRIED, _EXHAUSTED = "'queued', 'leased', 'retry_wait'", "'retry_wait'", "'exhausted'"
_BY_ARTIST, _BY_ALBUM = "local_artist_id = albums.artist_id", "local_album_id = albums.id"

_ALBUMS = f"""
    select albums.album_key as key,
           case when {discogs_release_id_sql("albums")} is not null then 'has'
                when edition.state = 'matched' then 'has'
                when edition.state = 'not_found' and edition.reasons = '[]'::jsonb and not edition.search_outdated
                  then 'absent'
                when edition.state is not null then 'unclear'
                when {_jobs(_RETRIED, _BY_ARTIST)} or {_jobs(_EXHAUSTED, _BY_ARTIST)}
                  or {_jobs(_RETRIED, _BY_ALBUM)} or {_jobs(_EXHAUSTED, _BY_ALBUM)} then 'failed'
                else 'not_asked' end as state,
           edition.observed_at,
           {_jobs(_ACTIVE, _BY_ARTIST)} or {_jobs(_ACTIVE, _BY_ALBUM)} as asking
    from library.local_albums albums
    left join library.local_album_discogs_editions edition
      on edition.library_id = albums.library_id and edition.album_key = albums.album_key
    where albums.library_id = %(library_id)s and albums.album_key = any(%(keys)s::text[])
"""

_THIS_ARTIST = "local_artist_id = artists.id"
_ARTISTS = f"""
    select artists.id as key,
           case when identity.state = 'found' then 'has'
                when identity.state = 'not_found' and identity.name_on_discogs is false then 'absent'
                when identity.state is not null then 'unclear'
                when {_jobs(_RETRIED, _THIS_ARTIST)} or {_jobs(_EXHAUSTED, _THIS_ARTIST)} then 'failed'
                else 'not_asked' end as state,
           identity.observed_at,
           {_jobs(_ACTIVE, _THIS_ARTIST)} as asking
    from library.local_artists artists
    left join library.local_artist_discogs_identities identity
      on identity.library_id = artists.library_id and identity.local_artist_id = artists.id
    where artists.library_id = %(library_id)s and artists.id = any(%(keys)s::bigint[])
"""


def load_album_discogs_answers(connection, *, library_id: int,
                               album_keys: Sequence[str]) -> dict[str, dict[str, object]]:
    """Each given album's answer, by album key; a key the library does not have is left out. An album lookup's
    or the artist fallback's miss alone is no answer: only the edition check searches in full."""
    return _load(connection, _ALBUMS, library_id, sorted({str(key) for key in album_keys}), [EDITIONS_JOB])


def load_artist_discogs_answers(connection, *, library_id: int,
                                local_artist_ids: Sequence[int]) -> dict[int, dict[str, object]]:
    """Each given local artist's answer, by local artist id. Discogs is asked for an artist by name only when
    MusicBrainz lacks it, so an artist MusicBrainz has, without a Discogs identity, is ``not_asked``."""
    return _load(connection, _ARTISTS, library_id, sorted({int(artist_id) for artist_id in local_artist_ids}),
                 [FALLBACK_JOB, IDENTITY_JOB])


def _load(connection, sql: str, library_id: int, keys: list, job_kinds: list[str]) -> dict:
    if not keys:
        return {}
    rows = connection.execute(sql, {"library_id": int(library_id), "keys": keys, "job_kinds": job_kinds}).fetchall()
    return {row["key"]: _answer(row) for row in map(_row_mapping, rows)}


def _answer(row: Mapping[str, object]) -> dict[str, object]:
    return {"state": row["state"], "observed_at": row["observed_at"], "asking": bool(row["asking"])}
