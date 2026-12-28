"""The one-time comparison of a library's albums that the newest compare rules may change.

Rules 21 make small fixes automatic on every match, show an uncertain match's waiting values but for a name of
something else, and list an empty disc number apart from the track order; the app shows every waiting value of a certain
match, a named track's beside its place. All are stored as an album is compared (musicbrainz_corrections_postgres.refresh), so the
albums with a waiting change of a name, a year or a place are marked once per library, as a run (0456): the refresh
takes the marks ten albums at a time, counts them in the run, and compares an album that fails again by itself.
"""
from __future__ import annotations

from music_app.services.musicbrainz_correction_kinds import LOOKALIKE_MARKS

REASON = "rules-21"
_DUE_SQL = f"""
    select libraries.id from library.libraries
    where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                      where earlier.library_id = libraries.id and earlier.reason = '{REASON}')
"""
_ANY_DUE_SQL = _DUE_SQL + " limit 1;"
# A library with nothing to compare (every new one) is complete at once. Every change is read once per library.
_MARK_SQL = f"""
    with due as materialized ({_DUE_SQL}),
    waiting as materialized (
      select distinct correction.library_id, correction.album_key
      from library.local_album_musicbrainz_correction_rows correction
      where correction.library_id in (select id from due)
        and (correction.mode = 'review' and correction.field in
               ('album', 'album_artist', 'edition', 'year', 'title', 'artist', 'track_number', 'disc_number')
             or correction.field = 'disc_number' and correction.current_value in ('', '0')
             or correction.proposed_value ~ %(marks)s)
    ), albums as materialized (
      select albums.id, albums.library_id from waiting
      join library.local_albums albums on albums.library_id = waiting.library_id and albums.album_key = waiting.album_key
    ), runs as (
      insert into library.musicbrainz_correction_refresh_runs (library_id, reason, total_albums, completed_at)
      select due.id, '{REASON}', count(albums.id), case when count(albums.id) = 0 then now() end
      from due left join albums on albums.library_id = due.id
      group by due.id
      returning id, library_id
    )
    insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)
    select albums.id, runs.id from albums join runs on runs.library_id = albums.library_id;
"""


def libraries_due(connection: object) -> bool:
    """Whether a library's albums are still to be marked: its run's row alone is read."""
    return connection.execute(_ANY_DUE_SQL).fetchone() is not None


def mark_albums(connection: object) -> int:
    """Mark them, in the caller's transaction and under the corrections lock. Returns how many albums were marked."""
    return connection.execute(_MARK_SQL, {"marks": f"[{LOOKALIKE_MARKS}]"}).rowcount
