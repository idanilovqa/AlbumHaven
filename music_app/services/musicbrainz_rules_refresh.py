"""The one-time comparison of a library's albums that the newest compare rules may change.

Rules 21 make small fixes automatic on every match, show an uncertain match's waiting values but for a name of
something else, and list an empty disc number apart from the track order; the app shows every waiting value of a certain
match, a named track's beside its place. All are stored as an album is compared (musicbrainz_corrections_postgres.refresh), so the
albums with a waiting change of a name, a year or a place are marked once per library, as a run (0456): the refresh
takes the marks ten albums at a time, counts them in the run, and compares an album that fails again by itself.

Rules 23 read letters of another script in a Latin word as the ones they look like, and let a symbol for a plain word
wait, and show a song titled with its number alone as "[dialogue]" where the release has a spoken bit: the albums with
a change to a value with such letters, or with such a mark, or with such a song are marked by a run of their own.

Rules 24 propose its release's Latin title for an album tagged in another script: the albums tagged so that have a
release titled in Latin letters alone are marked by a run of their own.
Rules 25 apply a change of capitals alone on every match: the albums where one waits are marked by a run of their own.

Rules 26 read a title written another way as the song it names, so titles on each other's songs are one track order: the
albums where two or more new titles wait, not all of them in such an order, are marked by a run of their own.

Another run marks the albums with an applied joined disc: their stored changes were made while the disc's songs were
read as the album's own, and numbered them after its last song.
"""
from __future__ import annotations

from music_app.services.musicbrainz_correction_kinds import LOOKALIKE_MARKS

REASON = "rules-21"
LETTERS_REASON = "rules-23"
OTHER_SCRIPT_TITLES_REASON = "rules-24"
CAPITALS_REASON = "rules-25"
CROSSED_TITLES_REASON = "rules-26"
JOINED_DISCS_REASON = "joined-disc-numbers"
_ANY_DUE_SQL = f"""
    select libraries.id from library.libraries
    cross join (values ('{REASON}'), ('{LETTERS_REASON}'), ('{OTHER_SCRIPT_TITLES_REASON}'), ('{CAPITALS_REASON}'),
                       ('{CROSSED_TITLES_REASON}'), ('{JOINED_DISCS_REASON}')) as wanted(reason)
    where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                      where earlier.library_id = libraries.id and earlier.reason = wanted.reason)
    limit 1;
"""
# The albums each run marks, of the libraries in ``due``. Every change is read once per library.
_WAITING_SQL = """
      select distinct correction.library_id, correction.album_key
      from library.local_album_musicbrainz_correction_rows correction
      where correction.library_id in (select id from due)
        and (correction.mode = 'review' and correction.field in
               ('album', 'album_artist', 'edition', 'year', 'title', 'artist', 'track_number', 'disc_number')
             or correction.field = 'disc_number' and correction.current_value in ('', '0')
             or correction.proposed_value ~ %(marks)s)
"""
# Letters from Greek up to the Japanese scripts: no Latin one, and none of a script that writes a word with one sign.
_LETTERS_SQL = """
      select distinct correction.library_id, correction.album_key
      from library.local_album_musicbrainz_correction_rows correction
      where correction.library_id in (select id from due)
        and correction.field in ('album', 'album_artist', 'title', 'artist')
        and (correction.proposed_value ~ %(marks)s or correction.proposed_value ~ '[\\u0370-\\u1cff]'
             and correction.current_value !~ '[\\u0370-\\u1cff]')
      union
      select albums.library_id, albums.album_key
      from library.local_tracks songs join library.local_albums albums on albums.id = songs.album_id
      where songs.library_id in (select id from due) and songs.title ~ '^\\[?[0-9]{1,3}\\]?$'
"""
# Letters from Greek on, the scripts that write a word with one sign included. Every decided release is read once.
_OTHER_SCRIPT = "[\\u0370-\\u1cff\\u3040-\\u9fff\\uac00-\\ud7af]"
_OTHER_SCRIPT_TITLES_SQL = f"""
      select decisions.library_id, decisions.album_key
      from library.local_album_musicbrainz_releases decisions
      join library.local_albums albums
        on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
      join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
      where decisions.library_id in (select id from due) and decisions.state = 'release'
        and albums.title ~ '{_OTHER_SCRIPT}' and releases.title !~ '{_OTHER_SCRIPT}'
"""
_CAPITALS_SQL = """
      select distinct correction.library_id, correction.album_key
      from library.local_album_musicbrainz_correction_rows correction
      where correction.library_id in (select id from due) and correction.mode = 'review'
        and correction.field in ('album', 'album_artist', 'title', 'artist') and correction.current_value <> ''
        and lower(correction.current_value) = lower(correction.proposed_value)
"""
_CROSSED_TITLES_SQL = """
      select correction.library_id, correction.album_key
      from library.local_album_musicbrainz_correction_rows correction
      where correction.library_id in (select id from due) and correction.mode = 'review' and correction.field = 'title'
        and correction.kind not in ('suite_part', 'part_number') and correction.current_value <> ''
        and lower(correction.current_value) <> lower(correction.proposed_value)
      group by correction.library_id, correction.album_key
      having count(*) > 1 and bool_or(correction.kind <> 'track_order')
"""
_JOINED_DISCS_SQL = """
      select distinct joins.library_id, joins.main_album_key as album_key
      from library.album_bonus_joins joins
      where joins.library_id in (select id from due)
        and joins.state = 'joined' and joins.applied_at is not null and joins.bonus_disc is not null
"""


def _mark_sql(picked: str) -> str:
    """Marks the ``picked`` albums as one run. A library with nothing to compare (every new one) is complete at once."""
    return f"""
    with due as materialized (
      select libraries.id from library.libraries
      where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                        where earlier.library_id = libraries.id and earlier.reason = %(reason)s)
    ), waiting as materialized ({picked}), albums as materialized (
      select albums.id, albums.library_id from waiting
      join library.local_albums albums on albums.library_id = waiting.library_id and albums.album_key = waiting.album_key
    ), runs as (
      insert into library.musicbrainz_correction_refresh_runs (library_id, reason, total_albums, completed_at)
      select due.id, %(reason)s, count(albums.id), case when count(albums.id) = 0 then now() end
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
    marks = {"marks": f"[{LOOKALIKE_MARKS}]"}
    runs = ((REASON, _WAITING_SQL, marks), (LETTERS_REASON, _LETTERS_SQL, marks),
            (OTHER_SCRIPT_TITLES_REASON, _OTHER_SCRIPT_TITLES_SQL, {}), (CAPITALS_REASON, _CAPITALS_SQL, {}),
            (CROSSED_TITLES_REASON, _CROSSED_TITLES_SQL, {}), (JOINED_DISCS_REASON, _JOINED_DISCS_SQL, {}))
    return sum(connection.execute(_mark_sql(picked), {"reason": reason, **values}).rowcount
               for reason, picked, values in runs)
