"""Tag exceptions: values the user confirmed against an album's MusicBrainz match (0271). The one
owner of the rule that keeps such a value out of Data Correction and the Edits Queue, in both
the Display only and the Write in tags setting. An exception covers only the confirmed value.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from music_app.services.musicbrainz_enrichment_postgres import _row_mapping

# One correction row (aliased ``correction``) that no exception covers. A track exception
# follows its track row, so renumbering keeps it.
NOT_EXCEPTED_SQL = """
    not exists (
      select 1 from library.local_album_tag_exceptions exception
      left join library.local_tracks excepted_track on excepted_track.id = exception.local_track_id
      where exception.library_id = correction.library_id and exception.album_key = correction.album_key
        and exception.field = correction.field and exception.user_value = correction.current_value
        and ((exception.local_track_id is null and correction.track_number = 0)
             or (coalesce(nullif(excepted_track.disc_number, 0), 1) = correction.disc_number
                 and excepted_track.track_number = correction.track_number)))
"""

_EXCEPTED_SQL = """
    select exception.album_key, exception.field,
           case when exception.local_track_id is null then 0
                else coalesce(nullif(track.disc_number, 0), 1) end as disc_number,
           coalesce(track.track_number, 0) as track_number, exception.user_value
    from library.local_album_tag_exceptions exception
    left join library.local_tracks track on track.id = exception.local_track_id
    where exception.library_id = %(library_id)s and exception.album_key = any(%(album_keys)s::text[]);
"""


def excepted_fields(connection: Any, library_id: int,
                    album_keys: Iterable[str]) -> set[tuple[str, str, int, int, str]]:
    """The confirmed (album_key, field, disc, track, value) of these albums, in one read: a
    writer's last check inside its own transaction."""
    keys = sorted({str(key) for key in album_keys})
    if not keys:
        return set()
    return {(row["album_key"], row["field"], int(row["disc_number"]), int(row["track_number"] or 0),
             row["user_value"])
            for row in map(_row_mapping, connection.execute(
                _EXCEPTED_SQL, {"library_id": library_id, "album_keys": keys}).fetchall())}
