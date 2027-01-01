"""Tag exceptions: differences from an album's MusicBrainz match that the user chose to keep
(0271). The one owner of the rule, in both the Display only and the Write in tags setting. An
exception covers only its tag against its MusicBrainz value:
- confirmed_edit (the edit dialog's Continue): Data Correction leaves the difference out;
- removed_correction (the Edits Queue's Remove): the difference stays a suggestion that is never
  shown in place of the tag, queued or applied automatically, so the album keeps Data Correction
  Needed until the exception is removed in Rules or the row is approved.
Each exception marks its album (0271's trigger), so Data Correction compares it again.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from music_app.services.musicbrainz_enrichment_postgres import _aware_utc, _row_mapping

# A track's disc address (tracklist_sections.local_disc_number): its disc tag; without one, disc 0
# when another track of its album has a disc tag, else disc 1.
def _disc_sql(track: str) -> str:
    return (f"case when {track}.disc_number > 0 then {track}.disc_number"
            f" when exists (select 1 from library.local_tracks tagged"
            f" where tagged.album_id = {track}.album_id and tagged.disc_number > 0) then 0 else 1 end")


# Whether one correction row (aliased ``correction``) is a removed correction the user kept the
# tag for. A track exception follows its track row, so renumbering keeps it.
KEPT_SQL = f"""
    exists (
      select 1 from library.local_album_tag_exceptions exception
      left join library.local_tracks excepted_track on excepted_track.id = exception.local_track_id
      where exception.library_id = correction.library_id and exception.album_key = correction.album_key
        and exception.origin = 'removed_correction' and exception.field = correction.field
        and exception.user_value = correction.current_value
        and exception.musicbrainz_value = correction.proposed_value
        and ((exception.local_track_id is null and correction.track_number = 0)
             or (({_disc_sql("excepted_track")}) = correction.disc_number
                 and excepted_track.track_number = correction.track_number)))
"""

_EXCEPTED_SQL = f"""
    select exception.album_key, exception.field, exception.origin, exception.user_value,
           exception.musicbrainz_value,
           case when exception.local_track_id is null then 0
                else {_disc_sql("track")} end as disc_number,
           coalesce(track.track_number, 0) as track_number
    from library.local_album_tag_exceptions exception
    left join library.local_tracks track on track.id = exception.local_track_id
    where exception.library_id = %(library_id)s and exception.album_key = any(%(album_keys)s::text[]);
"""

# The Edits Queue's Remove: the tag stays, against the album's current match (its release, when it
# has one: a release group match's year has none). A track field follows the track at the row's
# position (copies at one position are one change).
_RECORD_REMOVED_SQL = f"""
    insert into library.local_album_tag_exceptions (
      library_id, album_key, field, local_track_id, user_value, musicbrainz_value, release_mbid, origin,
      created_by_account_id, created_at)
    select albums.library_id, albums.album_key, %(field)s, track.id, %(kept_value)s, %(refused_value)s,
           decision.release_mbid, 'removed_correction', %(account_id)s, %(now)s
    from library.local_albums albums
    join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
     and decision.state in ('release', 'release_group')
    left join lateral (
      select tracks.id from library.local_tracks tracks
      where %(track_number)s > 0 and tracks.album_id = albums.id
        and ({_disc_sql("tracks")}) = %(disc_number)s
        and tracks.track_number = %(track_number)s
      order by tracks.id limit 1
    ) track on true
    where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
      and (track.id is null) = (%(track_number)s = 0)
    on conflict (library_id, album_key, field, coalesce(local_track_id, 0)) do update
    set user_value = excluded.user_value, musicbrainz_value = excluded.musicbrainz_value,
        release_mbid = excluded.release_mbid, origin = excluded.origin,
        created_by_account_id = excluded.created_by_account_id, created_at = excluded.created_at
    returning 1;
"""


def excepted_fields(connection: Any, library_id: int,
                    album_keys: Iterable[str]) -> dict[str, dict[tuple[str, int, int, str, str], str]]:
    """Each album's kept changes, (field, disc, track, tag, MusicBrainz value) -> origin, in one
    read: what compare_album takes as ``exceptions``."""
    keys = sorted({str(key) for key in album_keys})
    found: dict[str, dict[tuple[str, int, int, str, str], str]] = {}
    if keys:
        for row in map(_row_mapping, connection.execute(
                _EXCEPTED_SQL, {"library_id": library_id, "album_keys": keys}).fetchall()):
            change = (row["field"], int(row["disc_number"]), int(row["track_number"]), row["user_value"],
                      row["musicbrainz_value"])
            found.setdefault(row["album_key"], {})[change] = row["origin"]
    return found


def record_removed_correction(connection: Any, library_id: int, album_key: str, *, field: str,
                              disc_number: int, track_number: int, kept_value: str, refused_value: str,
                              actor_account_id: int | None, now: datetime) -> bool:
    """Keep ``kept_value`` against ``refused_value``, from one correction row's own columns, in the
    caller's transaction. False when the album has no match to keep it against, or the row's track
    is gone."""
    return connection.execute(_RECORD_REMOVED_SQL, {
        "library_id": library_id, "album_key": str(album_key), "field": field, "disc_number": int(disc_number),
        "track_number": int(track_number), "kept_value": kept_value, "refused_value": refused_value,
        "account_id": actor_account_id, "now": _aware_utc(now),
    }).fetchone() is not None
